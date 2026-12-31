"""Skill catalog for the GACT server (#916 / #917).

Single owner of SKILL.md **discovery and typed resolution** across the three
skill scopes, in deterministic precedence order:

1. ``plugin`` — the ``skills/`` folders of the agent's resolved plugins;
2. ``workspace`` — ``<cwd>/.claude|.codex|.agents/skills/``;
3. ``global`` — ``~/.claude|.codex|.agents/skills/``.

A skill is a directory with a ``SKILL.md`` (Agent Skills open-standard shape:
YAML frontmatter with ``name``/``description``, markdown body = the procedure)
or a flat ``<id>.md`` directly under a skill root. Discovery reads frontmatter
only — bodies stay on disk until a consumer explicitly asks
(:func:`read_skill_body`), which is what makes progressive disclosure (#919)
possible.

Resolution of a declared skill id returns a typed :class:`SkillResolution` —
``resolved`` / ``missing`` / ``ambiguous`` / ``unreadable`` — never a silent
skip. ``ambiguous`` means two different definitions of the same id inside one
scope tier; cross-tier duplicates are not ambiguous (the higher-precedence
tier shadows). :meth:`SkillResolution.to_metadata` renders the
``skill_resolution`` agent-row diagnostic (same family as
``prompt_resolution`` in :mod:`clio_agent.gact.agents.composition`).

This module is a pure leaf: stdlib + no gact imports, so every gact layer
(catalog, plugin resolution, builders) can depend on it without cycles. The one
exception is the ``catalog`` scope (S4, docs/design/a2ui-compat-campaign-
2026-09.md): a generated skill per installed A2UI catalog, sourced from
:mod:`clio_agent.gact.a2ui_catalogs.skills` through a DEFERRED import inside
:meth:`SkillCatalog._catalog_refs` only -- the same "import at call time, not
module scope" idiom the rest of gact uses to keep leaf/owner modules acyclic
despite a real dependency (``a2ui_catalogs.skills`` imports this module at its
own top level).
"""

from __future__ import annotations

import functools
import hashlib
import os
import os.path
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Literal, Optional

SkillScope = Literal["plugin", "catalog", "workspace", "global"]
SkillStatus = Literal["resolved", "missing", "ambiguous", "unreadable"]

#: Precedence order for :meth:`SkillCatalog.resolve`. ``plugin`` (the agent's
#: resolved plugins) leads; ``catalog`` follows so a plugin-authored skill of the
#: same id shadows a generated A2UI catalog skill; the user's own workspace and
#: global skill folders come last.
_SCOPE_ORDER: tuple[SkillScope, ...] = ("plugin", "catalog", "workspace", "global")


class SkillBodyUnreadableError(RuntimeError):
    """A resolved skill's SKILL.md could not be read back for loading."""

    def __init__(self, skill_id: str, path: str, cause: str) -> None:
        super().__init__(f"skill {skill_id!r} body at {path} is unreadable: {cause}")
        self.skill_id = skill_id
        self.path = path
        self.cause = cause


@dataclass(frozen=True)
class SkillRef:
    """A discovered skill definition.

    ``body`` and ``checksum`` are captured in the same single read as the
    frontmatter, so consumers that need scan-time consistency (e.g. skill
    command derivation) never race a second read. Consumers that want
    load-time freshness (the #919 ``load_skill`` tool) use
    :func:`read_skill_body` instead, which re-reads from disk.

    ``body_provider``, when set, makes this a GENERATED skill (S4): its body
    is produced by calling the provider rather than reading ``path`` from
    disk -- ``path``/``dir`` still name a real bundled-file root (so
    ``load_skill(id, file=...)`` path-locking and reads work unchanged), but
    the ``SKILL.md`` itself is synthesized, never written out. Set by
    :mod:`clio_agent.gact.a2ui_catalogs.skills` for the ``catalog`` scope.

    ``extra_dirs``, when set, names ADDITIONAL bundled-file roots
    ``load_skill(id, file=...)`` may resolve ``file`` against, tried in
    order AFTER ``dir`` (path-locked to each in turn, same as ``dir``). A
    generated catalog skill's real files are not always all under one
    directory (the vendored Basic catalog's ``catalog.json`` lives outside
    its sidecar directory -- ``a2ui_catalogs/builtin.py``'s module
    docstring); this is how one skill discloses more than one real root
    without inventing a second path-locking mechanism.
    """

    id: str
    title: str
    description: str
    path: str
    dir: str
    scope: SkillScope
    source: str
    layout: str
    meta: dict[str, Any]
    body: str = ""
    checksum: str = ""
    body_provider: Optional[Callable[[], str]] = None
    extra_dirs: tuple[str, ...] = ()


@dataclass(frozen=True)
class SkillResolution:
    """Typed outcome of resolving one declared skill id."""

    skill_id: str
    status: SkillStatus
    skill: Optional[SkillRef] = None
    candidates: tuple[str, ...] = ()
    detail: str = ""

    def to_metadata(self) -> dict[str, Any]:
        """Render the ``skill_resolution`` diagnostic entry for an agent row."""

        payload: dict[str, Any] = {"id": self.skill_id, "status": self.status}
        if self.skill is not None:
            payload["path"] = self.skill.path
            payload["scope"] = self.skill.scope
            payload["source"] = self.skill.source
            if self.skill.checksum:
                payload["checksum"] = self.skill.checksum
        if self.candidates:
            payload["candidates"] = list(self.candidates)
        if self.detail:
            payload["detail"] = self.detail
        return payload


def read_skill_body(ref: SkillRef) -> str:
    """Return the SKILL.md body (markdown after frontmatter) for a resolved ref.

    A generated ref (``ref.body_provider`` set) calls the provider instead of
    reading disk. Raises :class:`SkillBodyUnreadableError` — a typed error,
    never ``''`` — when the file vanished/is undecodable, or the provider
    itself raises.
    """

    if ref.body_provider is not None:
        try:
            return ref.body_provider()
        except Exception as exc:  # noqa: BLE001 - typed, never silent
            raise SkillBodyUnreadableError(ref.id, ref.path, str(exc)) from exc
    try:
        text = Path(ref.path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise SkillBodyUnreadableError(ref.id, ref.path, str(exc)) from exc
    _, body = _parse_skill_frontmatter(text)
    return body


class SkillCatalog:
    """Discovery + resolution over the three skill scopes.

    One instance is one consistent scan: per-root scans are cached on the
    instance, so :meth:`resolve_declared` over N ids reads each skill root
    once. Build a fresh catalog to observe disk changes.
    """

    def __init__(
        self,
        *,
        home: Path | None = None,
        cwd: Path | None = None,
        app: Any | None = None,
        session_id: str = "",
        plugin_skills: Sequence[tuple[str, str]] = (),
    ) -> None:
        self._home = home or Path.home()
        # ``(plugin id, SKILL.md)`` of every skill the resolved plugins give.
        self._plugin_skills = tuple(plugin_skills)
        self._cwd = cwd or Path(os.getcwd())
        self._root_cache: dict[str, list[SkillRef]] = {}
        self.scan_errors: list[dict[str, str]] = []
        # ``app``/``session_id`` (both optional): used ONLY to resolve this
        # SESSION's producible A2UI catalogs for the ``catalog`` scope (S4) --
        # via the existing producibility/resolution seam
        # (``a2ui_catalogs.activation``), never a fresh registry construction
        # (that would reintroduce the per-message plugin-discovery cost
        # the registry's own cache doctrine exists to avoid). Both are
        # required together: a session's plugin catalog (one
        # the app-level registry's own ``installed()`` never sees) only
        # resolves through the session-scoped resolver, so ``app`` alone is
        # not enough. Either missing means "no catalog skills this scan" --
        # typed omission (empty list), not a crash.
        self._app = app
        self._session_id = session_id
        self._catalog_cache: list[SkillRef] | None = None

    # ---- discovery -----------------------------------------------------

    def discover(self) -> list[SkillRef]:
        """All plugin + global + workspace + catalog skills (no id dedup).

        Callers that need one-ref-per-id apply their own precedence;
        :meth:`resolve` is the canonical way to get "the" skill for an id.
        """

        refs: list[SkillRef] = self.discover_plugins()
        for root, source, scope in _skill_search_roots(self._home, self._cwd):
            refs.extend(self._scan_root(root, scope=scope, source=source))
        refs.extend(self._catalog_refs())
        return refs

    def _catalog_refs(self) -> list[SkillRef]:
        """Return the generated A2UI-catalog skills (S4), cached per instance.

        Discloses exactly this SESSION's resolved catalogs -- the agent's own
        declared allowlist, in declared order (v15 S8; no builtin is
        implicit) -- from the same resolution producibility uses
        (:func:`~clio_agent.gact.a2ui_catalogs.activation.
        resolve_session_catalogs`), so a catalog is disclosed as a skill
        exactly when it is actually producible. Deferred import
        (see the module docstring): this is the one place
        :mod:`clio_agent.gact.skills` reaches into ``a2ui_catalogs``.

        Two DIFFERENT "nothing to disclose" cases, told apart (adversarial-
        review fix -- both used to return ``[]`` silently):

        * ``self._app is None`` -- the APP-LESS unit case (a bare
          ``SkillCatalog()`` in a unit test, or an app-less rebuild). There
          is no session to scope producibility to, so an empty catalog
          scope is structurally correct, not a degradation -- documented
          here as the ONE case this method stays silent for.
        * ``self._app`` is set but there is no session id, or the app
          carries no ``a2ui_catalogs`` registry -- a REAL request/session
          context exists, so resolving nothing is a typed, queryable
          degradation: recorded to ``self.scan_errors`` (the same list
          :meth:`_scan_root` already uses for a skill-file read failure),
          never silent.
        """

        if self._catalog_cache is not None:
            return self._catalog_cache
        if self._app is None:
            self._catalog_cache = []
            return self._catalog_cache
        has_registry = getattr(getattr(self._app, "state", None), "a2ui_catalogs", None) is not None
        if not self._session_id or not has_registry:
            self.scan_errors.append(
                {"scope": "catalog", "error": "a2ui_catalog_registry_unavailable"}
            )
            self._catalog_cache = []
            return self._catalog_cache
        from clio_agent.gact.a2ui_capability_selection import (  # noqa: PLC0415
            select_catalog,
        )
        from clio_agent.gact.a2ui_catalogs.activation import (  # noqa: PLC0415
            resolve_session_catalogs,
        )
        from clio_agent.gact.a2ui_catalogs.skills import (  # noqa: PLC0415
            discover_catalog_skill_refs,
        )

        resolved = resolve_session_catalogs(self._app, self._session_id)
        selection = select_catalog(self._app, self._session_id, record=False)
        if not selection.ok:
            self._catalog_cache = []
            return self._catalog_cache
        supported = set(selection.client_supported_catalog_ids)
        compatible_entries = [entry for entry in resolved.entries if entry.catalog_id in supported]
        self._catalog_cache = discover_catalog_skill_refs(
            compatible_entries,
            selection=functools.partial(select_catalog, self._app, self._session_id, record=False),
        )
        return self._catalog_cache

    def discover_plugins(self) -> list[SkillRef]:
        """The skills the agent's plugins resolved to: these files, and no other copy of one that
        lies beside them, such as in the plugin's source or in an example."""

        refs: list[SkillRef] = []
        for plugin_id, file in self._plugin_skills:
            refs.extend(self._read([Path(file)], None, scope="plugin", source=plugin_id))
        return refs

    # ---- resolution ----------------------------------------------------

    def resolve(self, skill_id: str) -> SkillResolution:
        """Resolve one declared skill id with plugin → catalog → workspace → global precedence.

        The walk STOPS at the first tier containing any candidate for the id —
        including an unreadable one. A corrupt higher-tier definition surfaces
        as ``unreadable`` rather than silently falling through to a
        lower-tier definition that may say something entirely different
        (surfacing over fallback, per the no-silent-fallback ground rule).
        """

        skill_id = (skill_id or "").strip()
        if not skill_id:
            return SkillResolution(skill_id, "missing", detail="empty skill id")
        for scope in _SCOPE_ORDER:
            candidates = self._tier_candidates(scope, skill_id)
            if not candidates:
                continue
            readable = [ref for ref in candidates if ref.layout != "unreadable"]
            if len(readable) == 1:
                return SkillResolution(skill_id, "resolved", skill=readable[0])
            if len(readable) > 1:
                return SkillResolution(
                    skill_id,
                    "ambiguous",
                    candidates=tuple(ref.path for ref in readable),
                    detail=f"{len(readable)} definitions of {skill_id!r} in the {scope} scope",
                )
            return SkillResolution(
                skill_id,
                "unreadable",
                candidates=tuple(ref.path for ref in candidates),
                detail="skill file exists but could not be read",
            )
        return SkillResolution(
            skill_id, "missing", detail=f"no skill named {skill_id!r} in any scope"
        )

    def resolve_declared(self, skill_ids: list[str]) -> dict[str, SkillResolution]:
        """Resolve every declared id; one entry per id, order preserved."""

        out: dict[str, SkillResolution] = {}
        for skill_id in skill_ids:
            key = (skill_id or "").strip()
            if key in out:
                continue
            out[key] = self.resolve(skill_id)
        return out

    def resolve_declared_metadata(self, skill_ids: list[str]) -> dict[str, dict[str, Any]]:
        """The ``skill_resolution`` agent-row diagnostic for declared skills."""

        return {
            skill_id: resolution.to_metadata()
            for skill_id, resolution in self.resolve_declared(skill_ids).items()
        }

    # ---- internals -----------------------------------------------------

    def _tier_candidates(self, scope: SkillScope, skill_id: str) -> list[SkillRef]:
        refs: list[SkillRef] = []
        if scope == "plugin":
            refs = self.discover_plugins()
        elif scope == "catalog":
            refs = self._catalog_refs()
        else:
            for root, source, root_scope in _skill_search_roots(self._home, self._cwd):
                if root_scope != scope:
                    continue
                refs.extend(self._scan_root(root, scope=scope, source=source))
        matches: dict[str, SkillRef] = {}
        for ref in refs:
            if ref.id == skill_id:
                matches.setdefault(_dedup_key(ref.path), ref)
        return list(matches.values())

    def _scan_root(self, root: Path, *, scope: SkillScope, source: str) -> list[SkillRef]:
        cached = self._root_cache.get(f"{scope}|{source}|{root}")
        if cached is not None:
            return cached
        files = _skill_markdown_files(root) if root.is_dir() else []
        return self._read(files, root, scope=scope, source=source)

    def _read(
        self, files: list[Path], root: Path | None, *, scope: SkillScope, source: str
    ) -> list[SkillRef]:
        """The skills in ``files``, each read once by this catalog; ``root``: their skills folder."""

        cache_key = f"{scope}|{source}|{root or files}"
        cached = self._root_cache.get(cache_key)
        if cached is not None:
            return cached
        refs: list[SkillRef] = []
        for md in files:
            layout = "skill_md" if md.name.upper() == "SKILL.MD" else "flat_md"
            skill_dir = str(md.parent if layout == "skill_md" else root or md.parent)
            # ONE read per file: frontmatter, body, and checksum all come
            # from the same bytes, so a ref can never be internally
            # inconsistent under concurrent edits.
            try:
                raw = md.read_bytes()
                text = raw.decode("utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                # Surfaced, never silent: an unreadable file still yields a
                # ref (layout="unreadable") so resolution of its id reports
                # `unreadable` instead of `missing`, and the scan error is
                # queryable on the catalog instance.
                self.scan_errors.append({"path": str(md), "scope": scope, "error": str(exc)})
                refs.append(
                    SkillRef(
                        id=_default_skill_id(md),
                        title=_default_skill_id(md),
                        description="",
                        path=str(md),
                        dir=skill_dir,
                        scope=scope,
                        source=source,
                        layout="unreadable",
                        meta={},
                    )
                )
                continue
            meta, body = _parse_skill_frontmatter(text)
            raw_name = meta.get("name")
            if raw_name is not None and not isinstance(raw_name, str):
                # A list/mapping `name:` is a typed scan error, not a
                # str()-coerced garbage id.
                self.scan_errors.append(
                    {
                        "path": str(md),
                        "scope": scope,
                        "error": f"non-string frontmatter name: {raw_name!r}",
                    }
                )
                continue
            sid = str(raw_name or _default_skill_id(md)).strip()
            if not sid:
                self.scan_errors.append(
                    {"path": str(md), "scope": scope, "error": "empty skill id"}
                )
                continue
            description = str(meta.get("description") or "").strip()
            if not description and body:
                for line in body.splitlines():
                    line = line.strip()
                    if line:
                        description = line[:240]
                        break
            refs.append(
                SkillRef(
                    id=sid,
                    title=str(meta.get("title") or sid).strip(),
                    description=description,
                    path=str(md),
                    dir=skill_dir,
                    scope=scope,
                    source=source,
                    layout=layout,
                    meta=meta,
                    body=body,
                    checksum=hashlib.sha256(raw).hexdigest(),
                )
            )
        self._root_cache[cache_key] = refs
        return refs


# ---- shared parsing helpers (moved from gact/catalog.py — single scanner) ----


def _skill_search_roots(home: Path, cwd: Path) -> list[tuple[Path, str, SkillScope]]:
    """Return (root, source, scope) the user's own skill roots in scan order — global
    first, then workspace LAST so a project skill with the same id overrides a global
    one for consumers that fold by id in scan order.
    Scope is EXPLICIT, never inferred from path containment (cwd==home or symlinked roots
    would misclassify)."""

    return [
        (home / ".claude" / "skills", "claude", "global"),
        (home / ".codex" / "skills", "codex", "global"),
        (home / ".agents" / "skills", "agents", "global"),
        (cwd / ".claude" / "skills", "claude", "workspace"),
        (cwd / ".codex" / "skills", "codex", "workspace"),
        (cwd / ".agents" / "skills", "agents", "workspace"),
    ]


def _skill_markdown_files(root: Path) -> list[Path]:
    """Return candidate skill markdown files under a known skill root."""

    candidates: dict[str, Path] = {}
    for pattern in ("*.md", "**/SKILL.md"):
        for path in root.glob(pattern):
            if path.is_file():
                candidates[_dedup_key(path)] = path
    return sorted(candidates.values(), key=lambda path: str(path).lower())


def _dedup_key(path: Path | str) -> str:
    """Platform-correct identity key for a path: `normcase` folds case only on
    case-insensitive filesystems (Windows) — lowercasing everywhere would
    silently merge distinct POSIX files."""

    return os.path.normcase(str(Path(path).resolve(strict=False)))


def _default_skill_id(path: Path) -> str:
    """Return a stable skill id when frontmatter does not specify one."""

    if path.name.upper() == "SKILL.MD":
        return path.parent.name
    return path.stem


def _skill_list_field(meta: dict[str, Any], *keys: str) -> list[str]:
    """Coerce comma-separated or frontmatter-list fields into strings."""

    value: Any = None
    for key in keys:
        if key in meta:
            value = meta[key]
            break
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return []


def _fallback_skill_keywords(skill_id: str) -> list[str]:
    """Return search keywords for minimal skill files without frontmatter tags."""

    return [
        part for part in skill_id.replace("-", " ").replace("_", " ").split() if part.strip()
    ] or [skill_id]


def _block_scalar(style: str, rows: list[str]) -> str:
    """A YAML block scalar's text: ``|`` keeps line breaks, ``>`` folds lines into
    spaces (a blank line stays a break). Indentation and trailing blank lines are
    dropped; this is format-only reading, no value is changed."""

    lines = [row.strip() for row in rows]
    while lines and not lines[-1]:
        lines.pop()
    if style == "|":
        return "\n".join(lines)
    paragraphs: list[str] = []
    current: list[str] = []
    for line in lines:
        if line:
            current.append(line)
        elif current:
            paragraphs.append(" ".join(current))
            current = []
    if current:
        paragraphs.append(" ".join(current))
    return "\n".join(paragraphs)


def _parse_skill_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Return (frontmatter_dict, body) for a SKILL.md.

    Recognises the standard ``---``-delimited block at the head of the
    file. Falls back to ({}, text) when no frontmatter is present.
    Uses a tiny line-by-line parser instead of pulling PyYAML in as a
    dependency: frontmatter shapes we care about are flat key:value plus
    optional ``- item`` lists, well within hand-rolling distance, and YAML block
    scalars (``description: >`` with indented lines), which upstream skills use for a
    long description (PL-F1: read as ">" before, so the agent saw no description).
    """

    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text
    end = -1
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end = i
            break
    if end < 0:
        return {}, text
    meta: dict[str, Any] = {}
    cur_key: Optional[str] = None
    block: Optional[tuple[str, str, list[str]]] = None  # (key, style, lines)

    def close_block() -> None:
        if block is not None:
            key, style, rows = block
            meta[key] = _block_scalar(style, rows)

    for raw in lines[1:end]:
        if block is not None:
            # A block scalar (``key: >`` or ``key: |``) runs while lines are indented
            # or blank; the first line back at column 0 ends it.
            if not raw.strip() or raw[:1] in (" ", "\t"):
                block[2].append(raw)
                continue
            close_block()
            block = None
        if raw.startswith("- "):
            if cur_key and isinstance(meta.get(cur_key), list):
                meta[cur_key].append(raw[2:].strip())
            continue
        if ":" not in raw:
            continue
        key, _, value = raw.partition(":")
        key = key.strip()
        value = value.strip()
        if not key:
            continue
        if value[:1] in (">", "|") and value.rstrip("+-0123456789") in (">", "|"):
            block = (key, value[0], [])
            cur_key = None
        elif not value:
            meta[key] = []
            cur_key = key
        else:
            meta[key] = value.strip("\"'")
            cur_key = None
    close_block()
    body = "\n".join(lines[end + 1 :]).strip()
    return meta, body
