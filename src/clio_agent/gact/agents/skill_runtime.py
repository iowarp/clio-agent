"""Skill runtime for dynamic experts — progressive disclosure (#916 S3 / #919).

Owner of the two tiers an expert actually experiences:

* **Tier 1 — the metadata block** (:func:`skills_prompt_block`): an expert that
  declares ``skills:`` gets a compiled block of skill *names + descriptions*
  (~100 tokens per skill) in its system prompt — never bodies (RULE 6:
  context is compiled, not concatenated). ReAct experts load bodies on
  demand; the model decides, via a tool call (⚑ #1).
* **Tier 2 — the ``load_skill`` tool** (:func:`build_load_skill_tool`):
  auto-attached runtime infrastructure (like the generated child-delegation
  tools — NOT part of the 5-7 curated domain-tool budget). Returns the
  SKILL.md body (read fresh from disk at load time) plus a listing of bundled
  files; ``load_skill(skill_id, file=...)`` reads a bundled file, path-locked
  to the skill directory. The returned text is a normal tool observation, so
  it flows into the ARC live plane / working-set fold like any other
  observation — no special context plumbing (RULE 4).

**Predict / chain-of-thought experts** have no tool loop, so metadata-only
disclosure would be a dead end for them: they get the resolved skill *bodies*
compiled into their prompt (:func:`skill_bodies_context`) — the declaration is
explicit and per-expert, so the cost is opted into (declaration-only, §3.6).

An agent's skills are exactly the skills its resolved plugins ship
(``AgentDef.skills``, with each plugin's ``skills/`` folder in
``metadata["skill_folders"]``), plus the generated A2UI catalog skills when the
agent can produce surfaces. Nothing else is declared implicitly.
"""

from __future__ import annotations

import contextvars
import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

from clio_agent.gact import context as _ctx
from clio_agent.gact.agents.skill_json_fragment import (
    resolve_json_pointer_fragment,
    resolve_json_pointer_fragments_shared,
)
from clio_agent.gact.skills import (
    SkillBodyUnreadableError,
    SkillCatalog,
    SkillRef,
    SkillResolution,
    read_skill_body,
)
from clio_agent.runtime import trace

if TYPE_CHECKING:
    from fastapi import FastAPI

    from clio_agent.gact.types import AgentDef

#: An agent with any of these tools gets this session's producible A2UI catalog
#: skills (S4), so a plugin never spells out ``a2ui-catalog-...`` skill ids.
_A2UI_PRODUCER_TOOL_NAMES = frozenset(
    {
        "create_a2ui_surface",
        "update_a2ui_components",
        "update_a2ui_data_model",
        "delete_a2ui_surface",
        "publish_dashboard_report",
    }
)


#: Set while a person's ``/<skill>`` command loads the skill: the load is theirs.
LOADED_BY_PERSON: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "clio_skill_loaded_by_person", default=False
)


@dataclass
class SkillRuntime:
    """One expert's resolved skill surface for a single build."""

    resolutions: dict[str, SkillResolution] = field(default_factory=dict)
    prompt_block: str = ""
    bodies_block: str = ""
    #: The part the prompt lists; ``None`` when it lists them all. A plugin change applied
    #: as a note leaves the skills it added out (:mod:`.prompt_basis`).
    listed: "SkillRuntime | None" = None

    @property
    def resolved(self) -> dict[str, SkillResolution]:
        return {
            skill_id: res
            for skill_id, res in self.resolutions.items()
            if res.status == "resolved" and res.skill is not None
        }


def skill_runtime_spawns_subagents(runtime: SkillRuntime) -> bool:
    """Return whether any resolved skill can create a temporary child task.

    Effect parsing remains authoritative and typed. A malformed effect therefore
    fails module construction instead of quietly producing a launch-only runtime
    that cannot collect the child it creates.
    """

    from clio_agent.gact.agents.skill_effects import (  # noqa: PLC0415
        EFFECT_SPAWN_SUBAGENT,
        parse_skill_effect,
    )

    for resolution in runtime.resolved.values():
        assert resolution.skill is not None
        effect = parse_skill_effect(resolution.skill.meta)
        if effect is not None and effect.kind == EFFECT_SPAWN_SUBAGENT:
            return True
    return False


def plugin_skill_folders(agent_def: "AgentDef") -> list[tuple[str, str]]:
    """``(plugin id, skills folder)`` pairs recorded on a resolved agent."""

    meta = agent_def.metadata if isinstance(agent_def.metadata, dict) else {}
    return [(str(plugin), str(folder)) for plugin, folder in meta.get("skill_folders") or []]


def _declares_a2ui_producer_tool(agent_def: "AgentDef") -> bool:
    declared_tools = {str(name).strip() for name in (getattr(agent_def, "tools", None) or [])}
    return bool(declared_tools & _A2UI_PRODUCER_TOOL_NAMES)


def _producible_a2ui_catalog_skill_ids(catalog: SkillCatalog) -> list[str]:
    """This session's producible A2UI catalogs, as their generated skill ids.

    Reads ``catalog``'s OWN ``catalog`` scope (:meth:`SkillCatalog.
    _catalog_refs`) rather than re-deriving producibility here -- that is
    already the session-correct set (the agent's declared allowlist, from
    ``activation.resolve_session_catalogs``), computed once and cached on the
    SAME catalog instance :func:`effective_declared_skills` goes on to
    ``resolve_declared`` against. Kept in the agent's declared preference
    order (v15 S8), so the index lists the preferred catalog first; an agent
    that declares no catalogs gets no catalog index lines at all.
    """

    return [ref.id for ref in catalog._catalog_refs()]


def effective_declared_skills(
    agent_def: "AgentDef",
    catalog: SkillCatalog,
    *,
    app: "FastAPI | None" = None,
    session_id: str = "",
) -> list[str]:
    """The agent's plugin skills, plus this session's producible A2UI catalog
    skills when the agent can produce surfaces (S4). An app-less rebuild
    contributes no catalog skills."""

    declared = [str(s).strip() for s in agent_def.skills if str(s).strip()]
    if app is not None and session_id and _declares_a2ui_producer_tool(agent_def):
        for skill_id in _producible_a2ui_catalog_skill_ids(catalog):
            if skill_id not in declared:
                declared.append(skill_id)
    return declared


def skill_runtime_for_agent(
    app: "FastAPI | None", agent_def: "AgentDef", *, session_id: str = ""
) -> SkillRuntime:
    """Resolve the expert's skill surface against the session workspace."""

    from clio_agent.gact.runtime.app_state import per_app_dict  # noqa: PLC0415

    aid = str(getattr(agent_def, "id", "") or "")
    has_state = app is not None and getattr(app, "state", None) is not None
    if not has_state:
        # App-less rebuild (the sync fallback build): reuse the surface computed
        # on a context-bearing build of THIS app — same pattern as the
        # orchestrator briefing — so the react prompt prefix stays byte-stable
        # across build paths. per_app_dict resolves the live turn's app.
        cached = per_app_dict("skill_runtime_cache", app=app).get(aid)
        if cached is not None:
            return cached
    cwd: Path | None = None
    if app is not None and has_state:
        from clio_agent.gact.agents import resolution as _resolution  # noqa: PLC0415

        cwd = _resolution._runtime_workspace_catalog_cwd(app, session_id=session_id)
    elif getattr(agent_def, "skills", None):
        # No app, no cache: resolution falls back to the process cwd — typed,
        # never silent (workspace-tier skills may differ on this basis).
        trace.event("SKILLS", "app-less skill resolution for %s uses process cwd", aid or "?")
    catalog_app = app if has_state else None
    catalog_session_id = session_id if has_state else ""
    catalog = SkillCatalog(
        cwd=cwd,
        app=catalog_app,
        session_id=catalog_session_id,
        plugin_skills=plugin_skill_folders(agent_def),
    )
    declared = effective_declared_skills(
        agent_def, catalog, app=catalog_app, session_id=catalog_session_id
    )
    if not declared:
        return SkillRuntime()
    resolutions = catalog.resolve_declared(declared)
    runtime = SkillRuntime(resolutions=resolutions)
    # After a plugin change applied as a note, the prompt keeps listing the skills
    # the model's cached prompt has (``prompt_skills``); the added ones still load.
    shown = agent_def.metadata.get("prompt_skills")
    listed = (
        runtime
        if shown is None
        # In the prompt's own order: a skill the change moved must not move there.
        else SkillRuntime(resolutions={k: resolutions[k] for k in shown if k in resolutions})
    )
    runtime.listed = None if shown is None else listed
    runtime.prompt_block = skills_prompt_block(listed)
    runtime.bodies_block = skill_bodies_context(listed)
    if aid:
        per_app_dict("skill_runtime_cache", app=app)[aid] = runtime
    for skill_id, res in resolutions.items():
        if res.status != "resolved":
            # Structured reason (no-silent-fallback): the block silently omits
            # nothing — every unresolved declaration is queryable.
            trace.event(
                "SKILLS",
                "declared skill %r unresolved for agent %s: %s (%s)",
                skill_id,
                getattr(agent_def, "id", "?"),
                res.status,
                res.detail,
            )
    return runtime


def skills_prompt_block(runtime: SkillRuntime) -> str:
    """Tier-1 metadata block: names + descriptions, never bodies (RULE 6)."""

    resolved = runtime.resolved
    if not resolved:
        return ""
    lines = [
        "## Skills available to you",
        "Each skill is a procedure for the tasks its description covers. Choose the "
        "relevant ones yourself (the user need not name them): load an ordinary skill with "
        "load_skill when you use it, and run one marked child-task with spawn_skill_task, "
        "which keeps that delegation visible.",
    ]
    from clio_agent.gact.agents.skill_effects import (  # noqa: PLC0415
        EFFECT_SPAWN_SUBAGENT,
        parse_skill_effect,
    )
    from clio_agent.gact.memory.turn_use import note_skill  # noqa: PLC0415

    for skill_id, res in resolved.items():
        note_skill(
            "loaded", skill_id, str(res.skill.source or res.skill.scope) if res.skill else ""
        )
        if res.skill is None:
            continue
        effect = parse_skill_effect(res.skill.meta)
        marker = (
            " [child-task: use spawn_skill_task]"
            if effect is not None and effect.kind == EFFECT_SPAWN_SUBAGENT
            else ""
        )
        description = f": {res.skill.description}" if res.skill.description else ""
        lines.append(f"- {skill_id}{marker}{description}")
    return "\n".join(lines)


def skill_bodies_context(runtime: SkillRuntime) -> str:
    """Full bodies for tool-less (predict/CoT) experts — their only tier."""

    resolved = runtime.resolved
    if not resolved:
        return ""
    parts: list[str] = ["## Skills declared by this expert (follow these procedures)"]
    for skill_id, res in resolved.items():
        if res.skill is None:
            continue
        try:
            body = read_skill_body(res.skill)
        except SkillBodyUnreadableError as exc:
            trace.event("SKILLS", "skill body unreadable at prompt build: %s", exc)
            continue
        parts.append(f"### Skill: {skill_id}\n{body}")
    return "\n\n".join(parts) if len(parts) > 1 else ""


def _declare_load_skill_structured_content(
    *,
    skill_id: str,
    scope: str,
    path: str,
    text: str,
    file: str = "",
    files: list[str] | None = None,
    bundled_files: list[str] | None = None,
    skill_title: str = "",
    skill_description: str = "",
    skill_directory: str = "",
    file_paths: dict[str, str] | None = None,
) -> None:
    """Declare ``load_skill``'s typed wire payload (P5 wire semantics — the
    ``wait_agent_tasks`` treatment): a ``message`` naming what loaded + its
    line count FIRST, then the id/scope/path facts. The model-facing return also
    names the resolved skill directory so executable helpers are addressable
    without guessing an installation path; this payload curates the UI wire."""

    from clio_agent.gact.agents.tool_instrumentation import (  # noqa: PLC0415
        declare_structured_content,
    )

    lines = len(text.splitlines())
    if files:
        label = f"{len(files)} files from skill {skill_id!r}"
    elif file:
        label = f"file {file!r} from skill {skill_id!r}"
    else:
        label = f"skill {skill_id!r}"
    payload: dict[str, Any] = {
        "message": f"loaded {label} ({lines} line{'' if lines == 1 else 's'})",
        "skill_id": skill_id,
        "scope": scope,
        "path": path,
        "lines": lines,
        "bytes": len(text.encode("utf-8")),
        "skill_title": skill_title,
        "skill_description": skill_description,
        "skill_directory": skill_directory,
    }
    if file:
        payload["file"] = file
    if files:
        payload["files"] = files
    if bundled_files:
        payload["bundled_files"] = bundled_files
    if file_paths:
        payload["file_paths"] = file_paths
    declare_structured_content(payload)


def _resolve_bundled_file(
    skill_id: str, primary_dir: Path, extra_dirs: tuple[str, ...], file_path: str
) -> Path:
    """Resolve ``file_path`` against ``primary_dir``, then each of ``extra_dirs``.

    Each candidate root is path-locked independently (a traversal outside
    ANY given root is never tolerated just because it lands inside a
    different one). The first root where the resolved path both stays
    within bounds AND the file actually exists wins; a path that is within
    bounds in at least one root but exists in none of them is reported as
    unreadable, never silently swallowed into "outside."
    """

    roots = [primary_dir, *(Path(extra) for extra in extra_dirs)]
    within_any_root = False
    for root in roots:
        candidate = (root / file_path).resolve(strict=False)
        try:
            candidate.relative_to(root.resolve(strict=False))
        except ValueError:
            continue
        within_any_root = True
        if candidate.is_file():
            return candidate
    if not within_any_root:
        raise ValueError(f"file {file_path!r} is outside the {skill_id!r} skill directory")
    raise ValueError(f"bundled file {file_path!r} unreadable: not found")


def whole_skill_read(skill_id: str, ref: SkillRef) -> tuple[str, list[str], str]:
    """What a whole-skill ``load_skill`` reads now: the SKILL.md body (read fresh, so
    edits since the scan are honored), the bundled files it lists, and the text it
    returns. The model's context shows an earlier read as this text
    (:func:`~clio_agent.gact.agents.context_reader.model_context_segments`)."""

    body = read_skill_body(ref)
    skill_dir = Path(ref.dir)
    bundled: list[str] = []
    if ref.layout == "skill_md":
        skill_md = Path(ref.path).resolve(strict=False)
        roots = [skill_dir, *(Path(extra) for extra in ref.extra_dirs)]
        capped = False
        for root in roots:
            if capped or not root.is_dir():
                continue
            for p in sorted(root.rglob("*")):
                rel = str(p.relative_to(root)).replace("\\", "/")
                if not p.is_file() or p.resolve(strict=False) == skill_md:
                    continue
                parts = rel.split("/")
                if any(part.startswith(".") or part == "__pycache__" for part in parts):
                    continue  # private envs, VCS files, and bytecode caches are not skill assets
                if p.suffix in {".pyc", ".pyo"}:
                    continue
                if rel in bundled:
                    continue  # already listed from a higher-precedence root
                bundled.append(rel)
                if len(bundled) >= 50:
                    bundled.append("... (listing capped at 50 files)")
                    capped = True
                    break
    listing = (
        "\n\nBundled files (use file=... for one or files=[...] for a batch):\n"
        + "\n".join(f"- {name}" for name in bundled)
        if bundled
        else ""
    )
    text = f"{whole_skill_header(skill_id, ref)}{body}{listing}"
    return body, bundled, text


def whole_skill_header(skill_id: str, ref: SkillRef) -> str:
    """The first lines of a whole-skill ``load_skill`` result."""

    return f"# Skill: {skill_id}\nSkill directory (use as SKILL_ROOT): {Path(ref.dir)}\n"


def current_skill_text(agent_id: str, skill_id: str) -> str:
    """What a whole-skill read of ``skill_id`` returns now on ``agent_id``'s skill
    surface for this turn ("" when it no longer resolves, cannot be read, or performs
    an effect instead of returning its text)."""

    from clio_agent.gact.agents.skill_effects import parse_skill_effect  # noqa: PLC0415
    from clio_agent.gact.runtime.app_state import per_app_dict  # noqa: PLC0415

    runtime = per_app_dict("skill_runtime_cache").get(agent_id) if agent_id else None
    resolution = runtime.resolved.get(skill_id) if isinstance(runtime, SkillRuntime) else None
    ref = resolution.skill if resolution is not None else None
    if ref is None or parse_skill_effect(ref.meta) is not None:
        return ""
    try:
        return whole_skill_read(skill_id, ref)[2]
    except (SkillBodyUnreadableError, OSError):
        return ""


def _skill_already_live_in_context(skill_id: str) -> bool:
    """True when ``skill_id``'s full body is already live in the active ARC working set."""
    app, sid, scope = (
        _ctx.active_app(),
        _ctx.active_react_session() or _ctx.active_session_id(),
        _ctx.active_react_scope(),
    )
    arc = getattr(getattr(app, "state", None), "arc", None) if app is not None else None
    if arc is None or not sid or not scope:
        return False
    marker = f"# Skill: {skill_id}\n"
    try:
        segments = arc.render_working_set(sid, scope)
    except Exception:  # noqa: BLE001 - advisory dedup check; fall back to full read
        return False
    return any(
        getattr(seg, "kind", "") == "observation"
        and isinstance(getattr(seg, "content", None), Mapping)
        and str(seg.content.get("text") or "").startswith(marker)
        for seg in segments
    )


def build_load_skill_tool(agent_def: "AgentDef", runtime: SkillRuntime) -> Any:
    """The tier-2 ``load_skill`` DSPy tool (auto-attached infrastructure)."""

    from clio_agent.gact.agents.tool_instrumentation import native_tool  # noqa: PLC0415

    agent_id = getattr(agent_def, "id", "?")

    def load_skill(skill_id: str, file: str = "", files: Optional[list[str]] = None) -> str:
        from clio_agent.gact.agents.skill_join import joined_skill  # noqa: PLC0415

        skill_id = (skill_id or "").strip()
        # Read at call time: a plugin added during the turn brings skills (CF-D6).
        resolved = runtime.resolved
        res = resolved.get(skill_id) or joined_skill(runtime, skill_id)
        if res is None or res.skill is None:
            raise ValueError(
                f"unknown skill {skill_id!r} — this expert declares: "
                + (", ".join(sorted(resolved)) or "(none)")
            )
        ref = res.skill
        skill_dir = Path(ref.dir)
        loaded_paths: dict[str, str] = {}

        def _read_one_bundled_file(requested_file: str) -> str:
            """Resolve + read ONE bundled file spec (``path`` or ``path#/fragment``)."""

            file_path, has_fragment, fragment = requested_file.partition("#")
            target = _resolve_bundled_file(skill_id, skill_dir, ref.extra_dirs, file_path)
            loaded_paths[requested_file] = str(target)
            try:
                content = target.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                raise ValueError(f"bundled file {file_path!r} unreadable: {exc}") from exc
            if has_fragment:
                content = resolve_json_pointer_fragment(file_path, content, fragment)
            return content

        requested_files = [str(f).strip() for f in files if str(f).strip()] if files else []
        if file:
            requested_files.insert(0, file)
        duplicates_collapsed = 0
        if len(requested_files) > 1:
            # A repeated request (e.g. two components both cited by id) is
            # read/resolved once, not once per occurrence (#1533 S4).
            deduped = list(dict.fromkeys(requested_files))
            duplicates_collapsed = len(requested_files) - len(deduped)
            requested_files = deduped

        def _emit_loaded(content: str, bundled_file: str = "") -> None:
            # skill.loaded (#920): typed provenance for every load, on the
            # highway (durable trace + ARC + the served UI wire). Correlated to
            # the turn like every in-loop emitter, and GUARDED: capture must
            # never fail a load that already succeeded (the react-step pattern).
            from clio_agent.gact.runtime.globals import (  # noqa: PLC0415
                _active_semantic_trace_id,
                _active_semantic_turn_id,
                _emit_semantic_event,
            )

            app = _ctx.active_app()
            sid = _ctx.active_session_id()
            if app is None or not sid:
                trace.event("SKILLS", "skill.loaded outside app/session: %s %s", skill_id, ref.path)
                return
            from clio_agent.gact.memory.turn_use import note_skill  # noqa: PLC0415

            note_skill("read", skill_id, str(ref.source or ref.scope))
            payload: dict[str, Any] = {
                "skill_id": skill_id,
                "scope": ref.scope,
                "path": ref.path,
                "checksum": ref.checksum,
                "size": len(content.encode("utf-8")),
                "content": content,
                "content_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
                "agent_id": agent_id,
                "skill_title": ref.title,
                "skill_description": ref.description,
                "skill_directory": ref.dir,
            }
            if bundled_file:
                payload["file"] = bundled_file
            try:
                _emit_semantic_event(
                    app,
                    sid,
                    "skill.loaded",
                    turn_id=_active_semantic_turn_id(),
                    trace_id=_active_semantic_trace_id(),
                    status="completed",
                    summary=(
                        f"{'the person' if LOADED_BY_PERSON.get() else agent_id} loaded skill "
                        f"{skill_id}" + (f" file {bundled_file}" if bundled_file else "")
                    ),
                    actor=(
                        {"role": "person"}
                        if LOADED_BY_PERSON.get()
                        else {"agent_id": agent_id, "role": "expert"}
                    ),
                    subject={"skill_id": skill_id, "scope": ref.scope},
                    payload=payload,
                )
            except Exception as exc:  # noqa: BLE001 - capture never breaks the load
                trace.event("SKILLS", "skill.loaded emit failed for %s: %s", skill_id, exc)

        if ref.layout != "skill_md":
            if requested_files:
                raise ValueError(
                    f"skill {skill_id!r} is a flat .md skill with no bundled directory"
                )
        elif len(requested_files) > 1:
            # Progressive disclosure, batched: several component schemas (or
            # any other bundled files) in ONE call, clearly separated and
            # labelled. Fragments that share ONE catalog document also share
            # ONE copy of every $defs entry they reach (#1533 S4 adversarial
            # review) — grouped below by their (bundled) file_path so the
            # result stays proportional to what was actually requested,
            # never requested-files times shared-defs. A whole-file request
            # (no "#" fragment, or a non-JSON file) is read on its own, same
            # as a lone file= call.
            bodies: dict[int, str] = {}
            grouped_by_document: dict[str, list[tuple[int, str]]] = {}
            document_text_cache: dict[str, str] = {}
            document_paths: dict[str, str] = {}
            for index, requested_file in enumerate(requested_files):
                file_path, has_fragment, fragment = requested_file.partition("#")
                if not has_fragment or not file_path.lower().endswith(".json"):
                    bodies[index] = _read_one_bundled_file(requested_file)
                    continue
                if file_path not in document_text_cache:
                    target = _resolve_bundled_file(skill_id, skill_dir, ref.extra_dirs, file_path)
                    document_paths[file_path] = str(target)
                    try:
                        document_text_cache[file_path] = target.read_text(encoding="utf-8")
                    except (OSError, UnicodeDecodeError) as exc:
                        raise ValueError(f"bundled file {file_path!r} unreadable: {exc}") from exc
                loaded_paths[requested_file] = document_paths[file_path]
                grouped_by_document.setdefault(file_path, []).append((index, fragment))

            definitions_blocks: list[str] = []
            for file_path in sorted(grouped_by_document):
                entries = grouped_by_document[file_path]
                fragment_bodies, shared_block = resolve_json_pointer_fragments_shared(
                    file_path, document_text_cache[file_path], [f for _, f in entries]
                )
                for (index, _fragment), body in zip(entries, fragment_bodies, strict=True):
                    bodies[index] = body
                if shared_block:
                    definitions_blocks.append(f"### Shared by {file_path}\n{shared_block}")

            sections: list[str] = []
            for index, requested_file in enumerate(requested_files, start=1):
                content = bodies[index - 1]
                trace.event(
                    "SKILLS", "agent %s loaded %s file %s", agent_id, skill_id, requested_file
                )
                _emit_loaded(content, bundled_file=requested_file)
                sections.append(
                    f"=== File {index}/{len(requested_files)}: {requested_file} ===\n{content}"
                )
            if definitions_blocks:
                sections.append("\n\n".join(definitions_blocks))
            combined = "\n\n".join(sections)
            if duplicates_collapsed:
                combined += (
                    f"\n\n({duplicates_collapsed} duplicate file request"
                    f"{'' if duplicates_collapsed == 1 else 's'} collapsed to a single read each.)"
                )
            _declare_load_skill_structured_content(
                skill_id=skill_id,
                scope=ref.scope,
                path=ref.path,
                text=combined,
                files=requested_files,
                file_paths=loaded_paths,
                skill_title=ref.title,
                skill_description=ref.description,
                skill_directory=ref.dir,
            )
            return combined
        elif requested_files:
            requested_file = requested_files[0]
            content = _read_one_bundled_file(requested_file)
            trace.event("SKILLS", "agent %s loaded %s file %s", agent_id, skill_id, requested_file)
            _emit_loaded(content, bundled_file=requested_file)
            if duplicates_collapsed:
                content += (
                    f"\n\n({duplicates_collapsed} duplicate file request"
                    f"{'' if duplicates_collapsed == 1 else 's'} for this same file collapsed "
                    "to a single read.)"
                )
            _declare_load_skill_structured_content(
                skill_id=skill_id,
                scope=ref.scope,
                path=ref.path,
                text=content,
                file=requested_file,
                file_paths=loaded_paths,
                skill_title=ref.title,
                skill_description=ref.description,
                skill_directory=ref.dir,
            )
            return content
        # P1.0 (#1062): a skill may declare a PRIVILEGED runtime EFFECT in its
        # frontmatter (enter_mode / spawn_subagent_with_skill). Invoking the skill
        # (no bundled ``file=``) PERFORMS the effect via the runtime — never parsed
        # from the body/model output (injection-safe). enter_mode returns a
        # confirmation + the body; spawn returns the task handle (body NOT inlined).
        from clio_agent.gact.agents.skill_effects import (  # noqa: PLC0415
            maybe_apply_skill_effect,
        )

        effect_output = maybe_apply_skill_effect(ref, agent_id=agent_id)
        if effect_output is not None:
            return effect_output
        body, bundled, text = whole_skill_read(skill_id, ref)
        if _skill_already_live_in_context(skill_id):
            trace.event("SKILLS", "agent %s reused live skill %s", agent_id, skill_id)
            bundled_note = f" Bundled files: {', '.join(bundled)}." if bundled else ""
            short = (
                f"Skill `{skill_id}` is already loaded in your active context above "
                f"(SKILL_ROOT: {ref.dir}).{bundled_note} Reuse the loaded procedure directly "
                "or pass `file=` to read a specific bundled file."
            )
            _declare_load_skill_structured_content(
                skill_id=skill_id,
                scope=ref.scope,
                path=ref.path,
                text=short,
                bundled_files=bundled,
                skill_title=ref.title,
                skill_description=ref.description,
                skill_directory=ref.dir,
            )
            return short
        trace.event("SKILLS", "agent %s loaded skill %s (%s)", agent_id, skill_id, ref.path)
        _emit_loaded(body)
        _declare_load_skill_structured_content(
            skill_id=skill_id,
            scope=ref.scope,
            path=ref.path,
            text=body,
            bundled_files=bundled,
            skill_title=ref.title,
            skill_description=ref.description,
            skill_directory=ref.dir,
        )
        return text

    from clio_agent.gact.agents.skill_presentation import skill_presentation

    def present_skill(args: Mapping[str, Any], result: Any, structured: Any) -> dict[str, Any]:
        """Present the procedure or the actual reference files read by this call."""
        return skill_presentation(args, result, structured)

    def starting_skill(args: Mapping[str, Any]) -> dict[str, Any]:
        """Name the requested material without reading it or claiming completion."""
        resolution = runtime.resolved.get(str(args.get("skill_id") or ""))
        ref = resolution.skill if resolution else None
        return skill_presentation(
            args,
            "",
            {
                "skill_title": ref.title if ref else "",
                "skill_description": ref.description if ref else "",
            },
        )

    return native_tool(
        load_skill,
        name="load_skill",
        callers="direct",
        read_only=True,
        presentation=present_skill,
        presentation_start=starting_skill,
        domain="skills",
        title="Load skill",
        desc=(
            "Load the full procedure of one of this expert's declared skills "
            "(see 'Skills available to you') when its description covers the task, "
            "then follow it. Progressive disclosure: for a generated catalog "
            "skill, call with no file first (its index names every component "
            "plus a compact signature); then, only if the index alone is not "
            "enough, load one or several component schemas in one call with "
            "file=<bundled path> or files=[<bundled path>, ...]. For a batch, "
            "put all paths in files; an additional file is included in the same batch. Each JSON "
            "fragment (file=...#/components/<Name>) comes back with the "
            "catalog's own $defs inlined, so it fully explains that component."
        ),
        args={
            "skill_id": {"type": "string", "description": "Declared skill id to load."},
            "file": {
                "type": "string",
                "description": (
                    "Optional bundled file path inside the skill directory. "
                    "When files is also supplied, included first in the same batch."
                ),
            },
            "files": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Optional: several bundled file paths to load in one call, "
                    "each returned clearly separated and labelled. Any file argument "
                    "is included first; repeated paths are read only once."
                ),
            },
        },
    )


def build_spawn_skill_task_tool(agent_def: "AgentDef", runtime: SkillRuntime) -> Any:
    """Build the explicit child-task launcher for spawn-effect skills."""

    from clio_agent.gact.agents.skill_effects import (  # noqa: PLC0415
        EFFECT_SPAWN_SUBAGENT,
        apply_spawn_skill_effect,
        parse_skill_effect,
    )
    from clio_agent.gact.agents.tool_instrumentation import native_tool  # noqa: PLC0415

    spawnable: dict[str, Any] = {}
    for skill_id, resolution in runtime.resolved.items():
        ref = resolution.skill
        if ref is None:
            continue
        effect = parse_skill_effect(ref.meta)
        if effect is not None and effect.kind == EFFECT_SPAWN_SUBAGENT:
            spawnable[skill_id] = ref
    agent_id = str(getattr(agent_def, "id", "") or "")

    async def spawn_skill_task(skill_id: str, task: str) -> dict[str, Any]:
        wanted = str(skill_id or "").strip()
        ref = spawnable.get(wanted)
        if ref is None:
            raise ValueError(
                f"skill {wanted!r} is not a declared child-task skill; "
                f"available: {sorted(spawnable)}"
            )
        return await apply_spawn_skill_effect(ref, agent_id=agent_id, task=str(task or ""))

    return native_tool(
        spawn_skill_task,
        name="spawn_skill_task",
        callers="direct",
        presentation="specialized",
        # The skill-effect child launcher: gated on a declared skill's own
        # frontmatter, so "skills" fits better than the generic spawn/wait/
        # observe "agents" family (#1350).
        domain="skills",
        title="Start child agent",
        representation="handoff",
        desc=(
            "Run one declared child-task skill in a fresh background agent. "
            "Provide a concrete assignment; acceptance immediately returns a Subagent task handle. "
            "Continue independent work, inspect with query_tasks/observe_tasks, collect with "
            "wait_tasks or get_task_result, or cancel with cancel_tasks. Results arrive at the "
            "next model iteration or wake you when idle; Conversation Stop leaves the task running."
        ),
        args={
            "skill_id": {"type": "string", "description": "Declared child-task skill id."},
            "task": {"type": "string", "description": "Concrete assignment for the child."},
        },
    )
