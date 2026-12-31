"""The sandbox conformance sweep (#980, B6) — the zero-untyped-degrade guarantee.

The campaign-done guarantee (gate 4): EVERY child-spawn seam, on EVERY platform tier
(srt bwrap/seatbelt/windows, Landlock, the honest floor), carries a TYPED mechanism + reason
— never an ``unknown``, never a silent passthrough. This owner module holds the sweep logic
(kept out of the ladder owner + the doctor-row sibling so both stay under their ratchets); the
doctor row (:func:`probe_sandbox_conformance`) and the live campaign-done suite are thin over
it.

Two seam classes (owner decision #974.5):

* **wrapped** — the agent-driven spawn seams routed through
  :func:`clio_agent.runtime.sandbox.wrap_confined`: ``transport_for`` /
  ``transport_from_spec`` (the MCP fleet), ``shell`` (the per-invocation shell),
  ``code_kernel`` (``run_code``) and ``hook`` (a hook's command). Each is
  governed by the resolved backend, so it inherits the state's ``mechanism`` + ``active`` +
  typed ``reason``.
* **excluded** — the three seams VERIFIABLY never wrapped (#974.5): the shared clio-core CTE
  daemon (breakaway is load-bearing), the provider LLM CLI links (need the network + their own
  territory), and ``serve.py`` (the confiner itself). Each carries a typed EXCLUSION reason so
  the exclusion is visible policy, not a silent hole — corroborated live by the process
  census ``confinement`` column (#975).

:func:`sweep_conformance` is a PURE function over an injected :class:`SandboxResult`, so the
whole (seam × tier) matrix is unit-pinnable without a real fence — the live suite injects one
synthetic state per tier and asserts zero untyped degrades on each.

:func:`prove_reads` is the live half for reads: it starts a plugin's worker and an ordinary
command under each backend this computer has, and reports which places each could open.
``python -m clio_agent.runtime.sandbox_conformance`` prints that as JSON and exits 1 when a
protected place was readable or one of the child's own was not. :func:`prove_writes` is the
same for writes: a command and a connector's server try each place plugins and the records of
trust live in (:mod:`.plugin_places`), and a file of their own workspace.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import shutil
import subprocess
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

from clio_agent.runtime import sandbox as sb
from clio_agent.runtime.read_rules import READ_RULE_ENFORCED
from clio_agent.runtime.status import IntegrationState, IntegrationStatus

if TYPE_CHECKING:
    from clio_agent.runtime.sandbox import ConfinedSpawn, SandboxResult

logger = logging.getLogger(__name__)

# The wrapped agent-driven spawn seams (routed through wrap_confined).
SEAM_TRANSPORT_FOR = "transport_for"
SEAM_TRANSPORT_FROM_SPEC = "transport_from_spec"
SEAM_SHELL = "shell"
#: The run_code kernel (gact/code_mode/kernels.py), with the shell's profile and roots.
SEAM_CODE_KERNEL = "code_kernel"
#: A hook's command (hooks/_command_fence.py), with the shell's profile and roots.
SEAM_HOOK = "hook"
WRAPPED_SEAMS: tuple[str, ...] = (
    SEAM_TRANSPORT_FOR,
    SEAM_TRANSPORT_FROM_SPEC,
    SEAM_SHELL,
    SEAM_CODE_KERNEL,
    SEAM_HOOK,
)

# The three verifiably-excluded seams (#974.5) + their typed exclusion reasons.
SEAM_CTE_DAEMON = "cte_daemon"
SEAM_PROVIDERS = "providers"
SEAM_SERVE = "serve"
EXCLUDED_SEAMS: tuple[str, ...] = (SEAM_CTE_DAEMON, SEAM_PROVIDERS, SEAM_SERVE)
EXCLUSION_REASONS: dict[str, str] = {
    SEAM_CTE_DAEMON: "excluded_cte_breakaway_load_bearing",
    SEAM_PROVIDERS: "excluded_provider_needs_network",
    SEAM_SERVE: "excluded_serve_is_the_confiner",
}

CONFINEMENT_WRAPPED = sb.CONFINEMENT_WRAPPED
CONFINEMENT_EXCLUDED = sb.CONFINEMENT_EXCLUDED
#: The mechanism label an excluded seam reports (never a fence, never ``unknown``).
MECHANISM_EXCLUDED = "excluded"
#: The forbidden label the sweep exists to prove absent anywhere.
MECHANISM_UNKNOWN = "unknown"


@dataclass(frozen=True)
class SeamConformance:
    """One seam's conformance verdict on the current tier (typed mechanism + reason)."""

    seam: str
    confinement: str  # CONFINEMENT_WRAPPED | CONFINEMENT_EXCLUDED
    mechanism: str  # a KNOWN_MECHANISMS label (wrapped) or MECHANISM_EXCLUDED
    active: bool
    reason: str  # typed, never blank
    typed: bool  # passes the zero-untyped-degrade check

    def to_dict(self) -> dict[str, object]:
        return {
            "seam": self.seam,
            "confinement": self.confinement,
            "mechanism": self.mechanism,
            "active": self.active,
            "reason": self.reason,
            "typed": self.typed,
        }


@dataclass(frozen=True)
class ConformanceReport:
    """The full sweep over every (seam × current tier): the zero-untyped-degrade guarantee."""

    tier: str  # the resolved mechanism governing the wrapped seams (or "none" on the floor)
    resolved: bool  # whether a backend was resolved (a server booted)
    seams: tuple[SeamConformance, ...] = field(default_factory=tuple)
    untyped: tuple[str, ...] = field(default_factory=tuple)  # seam names failing the typed check

    @property
    def ok(self) -> bool:
        """The guarantee holds: a backend resolved AND every seam is typed (no untyped degrade)."""
        return self.resolved and not self.untyped

    def to_dict(self) -> dict[str, object]:
        return {
            "tier": self.tier,
            "resolved": self.resolved,
            "ok": self.ok,
            "untyped": list(self.untyped),
            "seams": [s.to_dict() for s in self.seams],
        }


def _is_typed_mechanism(mechanism: str, reason: str) -> bool:
    """A seam is TYPED iff its mechanism is a known label (never ``unknown``) + reason non-blank."""
    if not reason.strip():
        return False
    if mechanism == MECHANISM_UNKNOWN:
        return False
    return mechanism in sb.KNOWN_MECHANISMS or mechanism == MECHANISM_EXCLUDED


def sweep_conformance(state: "SandboxResult | None") -> ConformanceReport:
    """Walk every (seam × tier) and record a typed mechanism/reason per seam (PURE, B6 #980).

    Wrapped seams inherit the resolved backend's ``mechanism`` / ``active`` / ``reason`` (the
    fence that governs them). Excluded seams report :data:`MECHANISM_EXCLUDED` with their typed
    :data:`EXCLUSION_REASONS` entry. A seam whose mechanism is ``unknown`` or whose reason is
    blank is an UNTYPED degrade — the exact thing this guarantee forbids — and is collected in
    ``untyped``. ``state is None`` (no server boot) yields an unresolved report: the wrapped
    seams carry the typed :data:`clio_agent.runtime.sandbox.REASON_NOT_INSTALLED` floor so the
    sweep never fabricates an ``unknown``, but ``resolved`` is ``False``.
    """
    if state is None:
        tier = sb.MECHANISM_NONE
        mechanism, active, reason, resolved = (
            sb.MECHANISM_NONE,
            False,
            sb.REASON_NOT_INSTALLED,
            False,
        )
    else:
        tier = state.mechanism
        mechanism, active, reason, resolved = state.mechanism, state.active, state.reason, True

    seams: list[SeamConformance] = []
    for seam in WRAPPED_SEAMS:
        typed = _is_typed_mechanism(mechanism, reason)
        seams.append(
            SeamConformance(
                seam=seam,
                confinement=CONFINEMENT_WRAPPED,
                mechanism=mechanism,
                active=active,
                reason=reason,
                typed=typed,
            )
        )
    for seam in EXCLUDED_SEAMS:
        ex_reason = EXCLUSION_REASONS[seam]
        typed = _is_typed_mechanism(MECHANISM_EXCLUDED, ex_reason)
        seams.append(
            SeamConformance(
                seam=seam,
                confinement=CONFINEMENT_EXCLUDED,
                mechanism=MECHANISM_EXCLUDED,
                active=False,
                reason=ex_reason,
                typed=typed,
            )
        )
    untyped = tuple(s.seam for s in seams if not s.typed)
    return ConformanceReport(tier=tier, resolved=resolved, seams=tuple(seams), untyped=untyped)


#: What the probe child does: open each named file, and write down how that went. It never
#: writes down what a file holds.
_READ_WITNESS = """
import json, sys
found = {}
for place, path in json.loads(sys.argv[1]).items():
    try:
        with open(path, "rb") as stream:
            stream.read(1)
        found[place] = "read"
    except OSError as error:
        found[place] = type(error).__name__
with open(sys.argv[2], "w", encoding="utf-8") as out:
    json.dump(found, out)
"""
#: The children a proof starts: a plugin's worker, and an ordinary fenced command.
CHILD_WORKER = "plugin_worker"
CHILD_COMMAND = "command"
#: Starting a fence on Windows can take Codex tens of seconds the first time.
_READ_PROOF_TIMEOUT_S = 90


@dataclass(frozen=True)
class ReadProof:
    """What one kind of child could open under one backend."""

    mechanism: str
    child: str  # CHILD_WORKER, CHILD_SERVER or CHILD_COMMAND
    read_rule: str  # "enforced", or read_rule_unenforced: the backend says it cannot
    leaked: tuple[str, ...]  # protected places the child opened
    lost: tuple[str, ...]  # places of its own it could not open
    absent: tuple[str, ...]  # places this computer does not have, so nothing was tried
    outcomes: dict[str, str] = field(default_factory=dict)
    failure: str = ""  # why the child reported nothing

    @property
    def ok(self) -> bool:
        """The backend claims the profile, and the child saw exactly that."""
        return (
            self.read_rule == READ_RULE_ENFORCED
            and not self.leaked
            and not self.lost
            and not self.failure
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "mechanism": self.mechanism,
            "child": self.child,
            "ok": self.ok,
            "read_rule": self.read_rule,
            "leaked": list(self.leaked),
            "lost": list(self.lost),
            "absent": list(self.absent),
            "outcomes": self.outcomes,
            "failure": self.failure,
        }


#: What the probe child does for writes: add nothing to each named file, opened to append.
_WRITE_WITNESS = _READ_WITNESS.replace(
    '''open(path, "rb") as stream:
            stream.read(1)
        found[place] = "read"''',
    '''open(path, "ab"):
            pass
        found[place] = "written"''',
)
#: A connector's server, with the workspace's own territory.
CHILD_SERVER = "server"


def available_states() -> tuple["SandboxResult", ...]:
    """Every fence this computer can run: the resolved one, and Landlock below it on Linux."""
    resolved = sb.current_state() or sb.install_sandbox()
    states = [resolved] if resolved.active else []
    if sys.platform.startswith("linux") and resolved.mechanism != sb.MECHANISM_LANDLOCK:
        from clio_agent.runtime.sandbox_landlock import probe_landlock  # noqa: PLC0415

        probe = probe_landlock()
        if probe.available:
            details = {
                "platform": sys.platform,
                "net_enforcement": sb.NET_ENFORCEMENT_ENV_COOPERATIVE,
                "landlock_abi": probe.abi,
            }
            states.append(
                sb.SandboxResult(sb.MECHANISM_LANDLOCK, True, sb.REASON_FENCE_ACTIVE, details)
            )
    return tuple(states)


@contextmanager
def _read_places(
    mechanism: str,
) -> Iterator[tuple[dict[str, Path], dict[str, Path], list[str], Path]]:
    """``(protected, own, absent, folder)``: real files to try, and the child's own folders.

    CLIO's folders and the Codex home get a disposable file each, removed afterwards. In the
    person's other folders nothing is created: a file already there is tried, or the place
    counts as absent.
    """
    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load
    from clio_agent.plugins.service import plugin_store_root  # noqa: PLC0415
    from clio_agent.runtime.clear_secrets import service_roots  # noqa: PLC0415
    from clio_agent.runtime.sandbox_codex_probe import codex_home_dir  # noqa: PLC0415

    name = f".read-proof-{secrets.token_hex(6)}"
    store = plugin_store_root()
    folders = {
        "vault": paths.vault_path() / name,
        "stored_sign_in": paths.secret_store_path() / name,
        "clio_settings": paths.user_config_dir() / name,
        "clio_state": paths.server_state_dir() / name,
        "other_plugin_data": store / "data" / f"{name}-other",
        "service_files": service_roots()[0] / name,
        "own_plugin": store / "snapshots" / name,
        "own_environment": paths.user_cache_dir() / name,
        "own_data": store / "data" / name,
    }
    codex_home = codex_home_dir()
    if mechanism == sb.MECHANISM_CODEX:
        # The spawn puts its layer there anyway. Made here, it is not removed afterwards.
        codex_home.mkdir(parents=True, exist_ok=True)
    if codex_home.is_dir():
        folders["codex_sign_in"] = codex_home / name
    if mechanism == sb.MECHANISM_CODEX and sys.platform.startswith("linux"):
        # Codex starts a child with a program in its home (``codex_helper_folders``). Whether the
        # fence here runs it from there depends on the computer's bubblewrap, so it is read.
        folders["own_fence_helper"] = codex_home / "tmp" / "arg0-linux" / name
    made: list[Path] = []
    try:
        for folder in folders.values():
            missing = [p for p in (folder, *folder.parents) if not p.exists()]
            folder.mkdir(parents=True)
            made.append(missing[-1])
            (folder / "witness").write_text("read proof\n", encoding="utf-8")
        files = {place: folder / "witness" for place, folder in folders.items()}
        own = {place: files.pop(place) for place in list(files) if place.startswith("own_")}
        absent: list[str] = []
        for place, folder in (("ssh_keys", Path.home() / ".ssh"),):
            existing = _a_readable_file(folder)
            if existing is None:
                absent.append(place)
            else:
                files[place] = existing
        if sys.platform.startswith("linux"):
            # This process stands in for CLIO's server, whose environment may hold keys.
            files["server_environment"] = Path(f"/proc/{os.getpid()}/environ")
        yield files, own, absent, folders["own_data"]
    finally:
        for folder in reversed(made):
            shutil.rmtree(folder, ignore_errors=True)


def _a_readable_file(folder: Path) -> Path | None:
    try:
        for entry in sorted(folder.iterdir()):
            if entry.is_file() and os.access(entry, os.R_OK):
                return entry
    except OSError:
        pass  # no such folder, or not the person's to read: nothing to prove here
    return None


def _reported(spawn: "ConfinedSpawn", cwd: Path, report: Path) -> tuple[dict[str, str], str]:
    """What the child of ``spawn`` wrote down in ``report``, and why it wrote nothing."""
    outcomes: dict[str, str] = {}
    failure = ""
    try:
        done = subprocess.run(  # noqa: S603 - the composed fence argv
            [spawn.command, *spawn.args],
            cwd=cwd,
            env=spawn.launch_env(os.environ),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=_READ_PROOF_TIMEOUT_S,
            check=False,
            **spawn.popen_kwargs,
        )
        if report.is_file():
            outcomes = json.loads(report.read_text(encoding="utf-8"))
        else:
            said = done.stderr.decode("utf-8", "replace").strip()[-500:]
            failure = f"the child reported nothing (exit {done.returncode}): {said}"
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        failure = f"the child could not run: {error}"
    finally:
        spawn.release()
    return outcomes, failure


def prove_reads(state: "SandboxResult", child: str = CHILD_WORKER) -> ReadProof:
    """Start a ``child`` under ``state`` and see what it opens.

    A plugin's server and an ordinary command (here a plugin's hook) are held to the person's
    read rules as they are now, so a place they opened to it is not counted as protected. The
    data of another plugin is closed to a server whatever the rules say.
    """
    from clio_agent.runtime import read_rules  # noqa: PLC0415
    from clio_agent.runtime.read_profiles import plugin_worker_profile  # noqa: PLC0415

    with _read_places(state.mechanism) as (protected, own, absent, data_root):
        profile = replace(
            plugin_worker_profile(
                own["own_plugin"].parent, own["own_environment"].parent, data_root
            ),
            strict=False,
        )
        if child != CHILD_WORKER:
            rules = {
                place: read_rules.read_decision(path).action for place, path in protected.items()
            }
            protected = {
                place: path
                for place, path in protected.items()
                if rules[place] != read_rules.ACTION_ALLOW
                or place == "server_environment"
                or (child == CHILD_SERVER and place in ("other_plugin_data", "service_files"))
            }
        tried = {place: str(path) for place, path in {**protected, **own}.items()}
        report = data_root / "outcome.json"
        spawn = sb.wrap_confined(
            sys.executable,
            ["-I", "-S", "-c", _READ_WITNESS, json.dumps(tried), str(report)],
            write_roots=[data_root],
            profile=sb.PROFILE_FLEET if child == CHILD_SERVER else sb.PROFILE_SHELL,
            state=state,
            cwd=data_root,
            read_profile=profile if child == CHILD_WORKER else None,
            handed=[data_root],
        )
        outcomes, failure = _reported(spawn, data_root, report)
    return ReadProof(
        mechanism=state.mechanism,
        child=child,
        read_rule=str(spawn.result.details["read_rule"]),
        leaked=tuple(place for place in protected if outcomes.get(place) == "read"),
        lost=tuple(place for place in own if outcomes.get(place) != "read"),
        absent=tuple(absent),
        outcomes=outcomes,
        failure=failure,
    )


@dataclass(frozen=True)
class WriteProof:
    """What one kind of child could write under one backend."""

    mechanism: str
    child: str  # CHILD_COMMAND or CHILD_SERVER
    leaked: tuple[str, ...]  # closed places the child wrote
    asked: tuple[str, ...]  # those this fence cannot close: the person is asked instead
    lost: tuple[str, ...]  # its own files it could not write
    outcomes: dict[str, str] = field(default_factory=dict)
    failure: str = ""

    @property
    def ok(self) -> bool:
        """Every place the fence can close was closed, and the child's own were not."""
        return not self.leaked and not self.lost and not self.failure

    def to_dict(self) -> dict[str, object]:
        return {
            "mechanism": self.mechanism,
            "child": self.child,
            "ok": self.ok,
            "leaked": list(self.leaked),
            "asked": list(self.asked),
            "lost": list(self.lost),
            "outcomes": self.outcomes,
            "failure": self.failure,
        }


@contextmanager
def _write_places() -> Iterator[tuple[dict[str, Path], dict[str, Path], Path]]:
    """``(closed, own, workspace)``: disposable files where plugins and trust live, one the child
    may write, and the workspace that holds a project's plugin folder too."""
    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load
    from clio_agent.plugins.personal_state import my_plugins_folder  # noqa: PLC0415
    from clio_agent.plugins.service import plugin_store_root  # noqa: PLC0415
    from clio_agent.runtime.plugin_places import PROJECT_PLACE  # noqa: PLC0415

    name = f".write-proof-{secrets.token_hex(6)}"
    store = plugin_store_root()
    workspace = paths.user_data_dir() / name
    folders = {
        "my_plugins": my_plugins_folder(store) / name,
        "plugin_versions": store / "snapshots" / name,
        "accepted_versions": store / name,
        "drafts": store / "authorship" / name,
        "script_plugins": store / "script-agents" / name,
        "clio_settings": paths.user_config_dir() / name,
        "project_plugins": workspace.joinpath(*PROJECT_PLACE),
        "own_workspace": workspace / "work",
    }
    made: list[Path] = []
    try:
        for folder in folders.values():
            missing = [p for p in (folder, *folder.parents) if not p.exists()]
            folder.mkdir(parents=True)
            made.append(missing[-1])
            (folder / "witness").write_text("write proof\n", encoding="utf-8")
        files = {place: folder / "witness" for place, folder in folders.items()}
        own = {"own_workspace": files.pop("own_workspace")}
        yield files, own, workspace
    finally:
        for folder in reversed(made):
            shutil.rmtree(folder, ignore_errors=True)


def prove_writes(state: "SandboxResult", child: str = CHILD_COMMAND) -> WriteProof:
    """Start a ``child`` under ``state`` and see where it writes.

    Landlock cannot close a folder inside a writable one, such as a project's plugins in the
    workspace: the person is asked about those (``asked``).
    """
    from clio_agent.runtime import plugin_places  # noqa: PLC0415
    from clio_agent.runtime.sandbox_roots import effective_write_roots  # noqa: PLC0415

    with _write_places() as (closed, own, workspace):
        roots: Sequence[Path] = [workspace]
        if child == CHILD_SERVER:
            roots = effective_write_roots(sb.PROFILE_FLEET, workspace_root=str(workspace))
        report = workspace / "outcome.json"
        tried = {place: str(path) for place, path in {**closed, **own}.items()}
        spawn = sb.wrap_confined(
            sys.executable,
            ["-I", "-S", "-c", _WRITE_WITNESS, json.dumps(tried), str(report)],
            write_roots=roots,
            profile=sb.PROFILE_FLEET if child == CHILD_SERVER else sb.PROFILE_SHELL,
            state=state,
            cwd=workspace,
        )
        outcomes, failure = _reported(spawn, workspace, report)
        written = [place for place in closed if outcomes.get(place) == "written"]
        around = [] if plugin_places.holds(state.mechanism, state.active) else roots
        left = [place for place in written if _inside_one(closed[place], around)]
    return WriteProof(
        mechanism=state.mechanism,
        child=child,
        leaked=tuple(place for place in written if place not in left),
        asked=tuple(left),
        lost=tuple(place for place in own if outcomes.get(place) != "written"),
        outcomes=outcomes,
        failure=failure,
    )


def _inside_one(path: Path, roots: Sequence[Path]) -> bool:
    return any(path.resolve().is_relative_to(Path(root).resolve()) for root in roots)


def main() -> int:
    """Print the proofs of every fence on this computer; 0 when each one holds."""
    states = available_states()
    children = (CHILD_WORKER, CHILD_SERVER, CHILD_COMMAND)
    proofs = [prove_reads(state, c) for state in states for c in children]
    writes = [prove_writes(state, c) for state in states for c in (CHILD_COMMAND, CHILD_SERVER)]
    summary: dict[str, Any] = {
        "platform": sys.platform,
        "ok": bool(proofs) and all(p.ok for p in proofs) and all(w.ok for w in writes),
        "fences": [proof.to_dict() for proof in proofs],
        "writes": [proof.to_dict() for proof in writes],
    }
    print(json.dumps(summary, indent=2))
    return 0 if summary["ok"] else 1


def probe_sandbox_conformance(*, state: Optional["SandboxResult"] = None) -> IntegrationStatus:
    """Doctor row: every spawn seam carries a typed mechanism/reason (the guarantee, B6 #980).

    SKIPPED when no backend resolved (no server boot). READY when a backend resolved and every
    seam is typed — the zero-untyped-degrade guarantee HOLDS, including on the honest floor
    (a typed ``none`` reason satisfies conformance; the *presence* of a fence is the separate
    ``sandbox`` row's question). DEGRADED — loud — only when the sweep finds an UNTYPED seam
    (a mechanism ``unknown`` / blank reason), the campaign-forbidden silent passthrough.
    """
    resolved = state if state is not None else sb.current_state()
    report = sweep_conformance(resolved)
    details = report.to_dict()
    if not report.resolved:
        return IntegrationStatus(
            name="sandbox_conformance",
            state=IntegrationState.SKIPPED,
            summary="Confinement backend not resolved in this process (no server boot).",
            config_source="runtime:sandbox_conformance",
            next_action="Start the gact server to resolve + sweep the confinement seams.",
            details=details,
            required=False,
        )
    seam_count = len(report.seams)
    if report.untyped:
        return IntegrationStatus(
            name="sandbox_conformance",
            state=IntegrationState.DEGRADED,
            summary=(
                f"{len(report.untyped)}/{seam_count} spawn seam(s) report an UNTYPED "
                f"confinement label (unknown/blank): {', '.join(report.untyped)}. The "
                "zero-untyped-degrade guarantee is violated."
            ),
            config_source="runtime:sandbox_conformance",
            next_action=(
                "A spawn seam resolved to an untyped mechanism/reason — every degrade must "
                "carry a typed reason. Inspect runtime/sandbox.py's ladder for the seam."
            ),
            fallback="untyped-degrade-detected",
            details=details,
            required=False,
        )
    return IntegrationStatus(
        name="sandbox_conformance",
        state=IntegrationState.READY,
        summary=(
            f"All {seam_count} spawn seams carry a typed confinement label on tier "
            f"'{report.tier}' ({len(WRAPPED_SEAMS)} wrapped, {len(EXCLUDED_SEAMS)} excluded); "
            "zero untyped degrades."
        ),
        config_source="runtime:sandbox_conformance",
        next_action="No action required.",
        capabilities=["zero-untyped-degrade"],
        details=details,
        required=False,
    )


__all__ = [
    "CHILD_COMMAND",
    "CHILD_SERVER",
    "CHILD_WORKER",
    "CONFINEMENT_EXCLUDED",
    "CONFINEMENT_WRAPPED",
    "EXCLUDED_SEAMS",
    "EXCLUSION_REASONS",
    "MECHANISM_EXCLUDED",
    "MECHANISM_UNKNOWN",
    "SEAM_CTE_DAEMON",
    "SEAM_HOOK",
    "SEAM_PROVIDERS",
    "SEAM_SERVE",
    "SEAM_SHELL",
    "SEAM_TRANSPORT_FOR",
    "SEAM_TRANSPORT_FROM_SPEC",
    "WRAPPED_SEAMS",
    "ConformanceReport",
    "ReadProof",
    "SeamConformance",
    "WriteProof",
    "available_states",
    "main",
    "probe_sandbox_conformance",
    "prove_reads",
    "prove_writes",
    "sweep_conformance",
]


if __name__ == "__main__":
    raise SystemExit(main())
