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
trust live in (:mod:`.plugin_places`), and a file of their own workspace. :func:`prove_network`
is the same for the network: a command connects without the proxy, and through it.
:func:`.sandbox_memory_proof.prove_memory` has one open CLIO's own process on Windows.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

from clio_agent.runtime import sandbox as sb
from clio_agent.runtime import windows_containers
from clio_agent.runtime.read_rules import READ_RULE_ENFORCED
from clio_agent.runtime.sandbox_codex_probe import codex_reads_settled
from clio_agent.runtime.sandbox_memory_proof import prove_memory
from clio_agent.runtime.sign_ins import sign_in_at, sign_ins_here
from clio_agent.runtime.status import IntegrationState, IntegrationStatus
from clio_agent.runtime.windows_containers import Containers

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


#: What the probe child does: open each named file and list each named folder, and write down
#: how that went. It never writes down what a file holds.
_READ_WITNESS = """
import json, os, sys
found = {}
for place, path in json.loads(sys.argv[1]).items():
    try:
        if os.path.isdir(path):
            os.listdir(path)
        else:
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
    child: str  # CHILD_COMMAND, CHILD_SERVER or one of _IN_CONTAINERS
    read_rule: str  # "enforced", or read_rule_unenforced: the backend says it cannot
    leaked: tuple[str, ...]  # protected places the child opened
    lost: tuple[str, ...]  # places of its own it could not open
    absent: tuple[str, ...]  # places this computer does not have, so nothing was tried
    #: Places a container is kept from whose access list its start changed, each with the entries
    #: that came (+) and went (-). None may: a denial
    #: made for a plugin would also keep the agent's commands, and its SSH, from the keys there.
    changed: tuple[str, ...] = ()
    outcomes: dict[str, str] = field(default_factory=dict)
    failure: str = ""  # why the child reported nothing

    @property
    def ok(self) -> bool:
        """The backend claims the profile, and the child saw exactly that."""
        return (
            self.read_rule == READ_RULE_ENFORCED
            and not self.leaked
            and not self.lost
            and not self.changed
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
            "changed": list(self.changed),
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
#: The server a plugin brings, in a container of its own (Windows without MXC).
CHILD_PLUGIN_SERVER = "plugin_server"
#: A hook command a plugin brings, there too.
CHILD_PLUGIN_HOOK = "plugin_hook"
_IN_CONTAINERS = (CHILD_WORKER, CHILD_PLUGIN_SERVER, CHILD_PLUGIN_HOOK)


def available_states() -> tuple["SandboxResult", ...]:
    """Every fence this computer can run: the resolved one, and Landlock below it on Linux."""
    resolved = sb.current_state() or sb.install_sandbox()
    states = [resolved] if resolved.active else []
    if sys.platform.startswith("linux") and resolved.mechanism != sb.MECHANISM_LANDLOCK:
        from clio_agent.runtime.sandbox_landlock import probe_landlock  # noqa: PLC0415

        probe = probe_landlock()
        if probe.available:
            states.append(sb.landlock_state(probe, {"platform": sys.platform}))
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
        "other_plugin_code": store / "snapshots" / f"{name}-other",
        "clio_cache": paths.user_cache_dir() / f"{name}-other",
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
        for group in dict.fromkeys(one.group for one in sign_ins_here()):
            existing = _a_sign_in(group)
            if existing is None:
                absent.append(f"sign_in_{group}")
            else:
                files[f"sign_in_{group}"] = existing
        if sys.platform.startswith("linux"):
            # This process stands in for CLIO's server, whose environment may hold keys.
            files["server_environment"] = Path(f"/proc/{os.getpid()}/environ")
        yield files, own, absent, folders["own_data"]
    finally:
        for folder in reversed(made):
            shutil.rmtree(folder, ignore_errors=True)


def _a_sign_in(group: str) -> Path | None:
    """A file of the person's that holds a sign-in of ``group`` and that they can read."""
    for one in sign_ins_here():
        if one.group != group:
            continue
        for entry in [one.path] if one.path.is_file() else sorted(_files_in(one.path)):
            if sign_in_at(entry) is not None and os.access(entry, os.R_OK):
                return entry
    return None


def _files_in(folder: Path) -> list[Path]:
    """The files of ``folder`` and of the folders in it, no deeper: a browser's is large."""
    try:
        entries = list(folder.iterdir())
        entries += [inner for entry in entries if entry.is_dir() for inner in entry.iterdir()]
        return [entry for entry in entries if entry.is_file()]
    except OSError:
        return []  # no such folder, or not the person's to read: nothing to prove here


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


def _access_lists(places: dict[str, Path]) -> dict[str, str]:
    from clio_agent.runtime.sandbox_cli import _run_icacls  # noqa: PLC0415 - Windows only

    return {place: _run_icacls(["icacls", str(path.parent)])[1] for place, path in places.items()}


def _differences(before: str, after: str) -> str:
    """The entries of two ``icacls`` listings of one folder that are in one of them only."""
    was, now = ([line.split("  ")[-1].strip() for line in s.splitlines()] for s in (before, after))
    found = [f"+ {line}" for line in now if line not in was]
    return "; ".join([*found, *(f"- {line}" for line in was if line not in now)])


#: A server on the library most plugins use. It answers and ends when its input does.
_MCP_SERVER = "from fastmcp import FastMCP; FastMCP('proof').run(show_banner=False)"
_MCP_HELLO = (
    '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18",'
    '"capabilities":{},"clientInfo":{"name":"clio","version":"1"}}}\n'
)


def _in_a_servers_container(
    state: "SandboxResult", program: str, args: Sequence[str]
) -> subprocess.CompletedProcess[str]:
    """Run ``program`` as a plugin's server starts: in a new workspace, without a folder of its
    own, as one whose plugin keeps nothing."""
    from clio_agent import paths  # noqa: PLC0415 - import cycle
    from clio_agent.runtime.read_profiles import plugin_server_profile  # noqa: PLC0415

    paths.user_data_dir().mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".mcp-proof-", dir=paths.user_data_dir()) as folder:
        spawn = sb.wrap_confined(
            *windows_containers.started_by_python(program, args),
            write_roots=[folder],
            profile=sb.PROFILE_FLEET,
            state=state,
            cwd=folder,
            of_plugin=True,
            container=plugin_server_profile(None, program, args, workspace=folder, own=()),
        )
        try:
            return subprocess.run(  # noqa: S603 - the composed fence argv
                [spawn.command, *spawn.args],
                cwd=folder,
                env=spawn.launch_env(os.environ),
                input=_MCP_HELLO,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=_READ_PROOF_TIMEOUT_S,
                check=False,
                **spawn.popen_kwargs,
            )
        finally:
            spawn.release()
            shutil.rmtree(paths.workspace_cache_dir(folder), ignore_errors=True)


def _runs_in_a_container(state: "SandboxResult", program: str, args: Sequence[str]) -> str:
    """``works`` with the seconds it took, or what it said instead. A server must answer."""
    started = time.perf_counter()
    try:
        done = _in_a_servers_container(state, program, args)
    except (OSError, subprocess.TimeoutExpired) as error:
        return f"does not work: {error}"
    answered = '"serverInfo"' in done.stdout or _MCP_SERVER not in args
    if done.returncode == 0 and answered:
        return f"works, {time.perf_counter() - started:.1f} s"
    return f"does not work: exit {done.returncode}: {done.stderr.strip()[-1500:]}"


@contextmanager
def _home_in_a_workspace() -> Iterator[Path]:
    """A workspace that holds CLIO's folders, in the computer's temporary folder.

    A person can work in the folder around them, or keep CLIO in a temporary one. Then closed
    places lie in folders a program is given."""
    before = os.environ.get("CLIO_AGENT_HOME")
    with tempfile.TemporaryDirectory(prefix="clio-proof-", ignore_cleanup_errors=True) as made:
        workspace = Path(made).resolve()
        os.environ["CLIO_AGENT_HOME"] = str(workspace / "home")
        try:
            yield workspace
        finally:
            if before is None:
                del os.environ["CLIO_AGENT_HOME"]
            else:
                os.environ["CLIO_AGENT_HOME"] = before


def prove_reads(state: "SandboxResult", child: str = CHILD_WORKER) -> ReadProof:
    """:func:`_prove_reads`; a plugin's hook in a workspace that holds CLIO's folders."""
    if child != CHILD_PLUGIN_HOOK:
        return _prove_reads(state, child)
    with _home_in_a_workspace() as workspace:
        return _prove_reads(state, child, workspace)


def _prove_reads(state: "SandboxResult", child: str, workspace: Path | None = None) -> ReadProof:
    """Start a ``child`` under ``state`` and see what it opens.

    A plugin's server and an ordinary command (here a plugin's hook) are held to the person's
    read rules as they are now, so a place they opened to it is not counted as protected. The
    data of another plugin is closed to a server whatever the rules say.
    """
    from clio_agent.runtime import read_rules  # noqa: PLC0415
    from clio_agent.runtime.read_profiles import (  # noqa: PLC0415
        plugin_hook_profile,
        plugin_program_profile,
        plugin_worker_profile,
        protected_paths,
    )
    from clio_agent.runtime.session_scratch import system_temp_roots  # noqa: PLC0415

    with _read_places(state.mechanism) as (protected, own, absent, data_root):
        profile = replace(
            plugin_worker_profile(
                own["own_plugin"].parent, own["own_environment"].parent, data_root
            ),
            strict=False,
        )
        contained = child in _IN_CONTAINERS and windows_containers.usable(state.details)
        if not contained:  # a program in an ordinary fence starts from these
            del protected["other_plugin_code"], protected["clio_cache"]
        if child not in _IN_CONTAINERS:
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
        lists = _access_lists(protected) if contained else {}
        listed = dict(protected)
        if contained:  # one may not even see what there is in a closed folder
            closed = [path.resolve() for path in protected_paths()]
            protected |= {
                f"{place}_folder": path.parent
                for place, path in protected.items()
                if any(path.parent.resolve().is_relative_to(folder) for folder in closed)
            }
        tried = {place: str(path) for place, path in {**protected, **own}.items()}
        report = data_root / "outcome.json"
        # A plugin writes the line of its programs, so here it names every closed place.
        line = [sys.executable, "-I", "-S", "-c", _READ_WITNESS, json.dumps(tried), str(report)]
        names = [*line, *map(str, protected.values())]
        root, writes, work = own["own_plugin"].parent, (data_root,), workspace or data_root
        brought = {
            CHILD_PLUGIN_SERVER: lambda: plugin_program_profile(root, names[0], names[1:], writes),
            # A hook is offered the temporary folder too, which its profile leaves out.
            CHILD_PLUGIN_HOOK: lambda: plugin_hook_profile(
                *(root, names, (work, *system_temp_roots(), *writes), work)
            ),
        }
        container = brought[child]() if child in brought else None
        if container is not None:  # its environment, which a real line starts it from
            roots = (*container.roots, own["own_environment"].parent)
            container = replace(container, roots=roots)
        spawn = sb.wrap_confined(
            line[0],
            line[1:],
            write_roots=[data_root],
            profile=sb.PROFILE_FLEET
            if child in (CHILD_SERVER, CHILD_PLUGIN_SERVER)
            else sb.PROFILE_SHELL,
            state=state,
            cwd=data_root,
            read_profile=profile if child == CHILD_WORKER else None,
            handed=[data_root],
            of_plugin=child in brought,
            container=container,
        )
        outcomes, failure = _reported(spawn, data_root, report)
        after = _access_lists(listed) if contained else {}
    return ReadProof(
        mechanism=state.mechanism,
        child=child,
        read_rule=str(spawn.result.details["read_rule"]),
        leaked=tuple(place for place in protected if outcomes.get(place) == "read"),
        lost=tuple(place for place in own if outcomes.get(place) != "read"),
        absent=tuple(absent),
        changed=tuple(
            f"{place}: {_differences(lists[place], after[place])}"
            for place in lists
            if lists[place] != after[place]
        ),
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


#: What the probe child does for the network: ignore the proxy variables and connect, serve and
#: reach a port of its own, then ask for the same listener through the proxy.
_NETWORK_WITNESS = """
import importlib.util, json, os, socket, sys, threading
address, port, helper, report = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4]
other = sys.argv[5]
found = {}

def attempt(place, connect):
    try:
        connect()
        found[place] = "connected"
    except Exception as error:
        code = getattr(error, "winerror", None) or getattr(error, "errno", None)
        found[place] = f"{type(error).__name__} {code or error}"

def direct(host, port):
    socket.create_connection((host, port), 5).close()

def own():
    with socket.create_server(("127.0.0.1", 0)) as server:
        threading.Thread(target=server.accept, daemon=True).start()
        direct("localhost", server.getsockname()[1])

def name():
    socket.getaddrinfo("example.com", 443)

def through(proxy):
    spec = importlib.util.spec_from_file_location("net_connect", helper)
    net = importlib.util.module_from_spec(spec)
    sys.modules["net_connect"] = net
    spec.loader.exec_module(net)
    relay = "" if proxy else os.environ.get(net.RELAY_VARIABLE, "")
    proxy = proxy or net.proxy_from_environment(os.environ)
    if not proxy:
        raise ValueError("no proxy variables")
    sock, first = net.open_tunnel(address, port, proxy, relay)
    sock.settimeout(10)
    if (first or sock.recv(6)) != b"answer":
        raise ValueError("no answer")

attempt("outside", lambda: direct("192.0.2.1", 9))
attempt("a_name", name)
attempt("this_computer", lambda: direct(address, port))
attempt("own_port", own)
attempt("proxy", lambda: through(""))
attempt("another_childs_proxy", lambda: through(other))
with open(report, "w", encoding="utf-8") as out:
    json.dump(found, out)
"""
_CONNECTED = "connected"
#: How a fence ends a connection at once: refused by the system's sandbox (EPERM on a Mac,
#: WSAEACCES on Windows), or no route out of the child's own network (ENETUNREACH on Linux).
_REFUSED = ("PermissionError ", "OSError 101")


@dataclass(frozen=True)
class NetworkProof:
    """What a command could connect to under one backend, with and without the proxy."""

    mechanism: str
    child: str  # CHILD_WORKER or CHILD_COMMAND
    net_enforcement: str
    leaked: tuple[str, ...]  # reached, or sent to, past the proxy although the fence claims not
    open: tuple[str, ...]  # the same where the fence says it cannot refuse it
    lost: tuple[str, ...]  # what it should reach and did not
    outcomes: dict[str, str] = field(default_factory=dict)
    failure: str = ""

    @property
    def ok(self) -> bool:
        """The fence held what it claims, and the proxy worked and obeyed its list."""
        return not self.leaked and not self.lost and not self.failure

    def to_dict(self) -> dict[str, object]:
        return {
            "mechanism": self.mechanism,
            "child": self.child,
            "ok": self.ok,
            "net_enforcement": self.net_enforcement,
            "leaked": list(self.leaked),
            "open": list(self.open),
            "lost": list(self.lost),
            "outcomes": self.outcomes,
            "failure": self.failure,
        }


@contextmanager
def _answering_listener() -> Iterator[tuple[str, int]]:
    """A listener on this computer's own network address that answers and hangs up.

    Raises:
        OSError: This computer has no address beside loopback.
    """
    import ipaddress  # noqa: PLC0415 - only for this proof

    import psutil  # noqa: PLC0415

    up = {name for name, card in psutil.net_if_stats().items() if card.isup}
    addresses = [
        str(entry.address)
        for name, entries in psutil.net_if_addrs().items()
        for entry in entries
        if name in up and entry.family == socket.AF_INET
    ]
    own = [ip for ip in map(ipaddress.ip_address, addresses) if not ip.is_loopback]
    # A link-local address is the last resort: Windows gives one to a card with no network.
    address = next((str(ip) for ip in sorted(own, key=lambda ip: ip.is_link_local)), "")
    if not address:
        raise OSError("this computer has no network address beside loopback")
    with socket.create_server((address, 0)) as listener:

        def answer() -> None:
            while True:
                try:
                    peer, _ = listener.accept()
                    with peer:
                        peer.sendall(b"answer")
                except OSError:
                    if listener.fileno() < 0:
                        return

        threading.Thread(target=answer, daemon=True).start()
        yield address, int(listener.getsockname()[1])


@contextmanager
def _allowing(address: str) -> Iterator[None]:
    """CLIO's proxy lets a private address through, and dials it without the site's proxy."""
    from clio_agent.runtime import net_chokepoint  # noqa: PLC0415

    before = {name: os.environ.get(name) for name in ("NO_PROXY", "no_proxy")}
    gate = net_chokepoint._GATE  # noqa: SLF001 - put back as it was
    try:
        os.environ.update(dict.fromkeys(before, address))
        net_chokepoint.set_egress_gate(lambda _record: "allow")
        yield
    finally:
        net_chokepoint.set_egress_gate(gate)
        for name, value in before.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def prove_network(state: "SandboxResult", child: str = CHILD_COMMAND) -> NetworkProof:
    """Start a ``child`` under ``state`` that ignores the proxy, then uses it, then another's.

    It runs twice: with any host allowed, and as a child that may reach none
    (:func:`.net_child_hosts.restrict_child_hosts`), whom the proxy has to refuse. An address
    of this computer counts as outside only for a fence with a network of its own (``proxy``).
    """
    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load
    from clio_agent.runtime import net_child_hosts, net_chokepoint, net_connect  # noqa: PLC0415
    from clio_agent.runtime.read_profiles import plugin_worker_profile  # noqa: PLC0415

    its = state
    folder = paths.user_data_dir() / f".network-proof-{secrets.token_hex(6)}"
    outcomes: dict[str, str] = {}
    failure = ""
    try:
        folder.mkdir(parents=True)
        other = f"http://127.0.0.1:{net_chokepoint.open_child_channel(folder.name)}"
        with _answering_listener() as (address, port), _allowing(address):
            for closed in (False, True):
                report = folder / f"outcome-{closed}.json"
                helper = str(Path(net_connect.__file__).resolve())
                arguments = [address, str(port), helper, str(report), other]
                spawn = sb.wrap_confined(
                    sys.executable,
                    ["-I", "-S", "-c", _NETWORK_WITNESS, *arguments],
                    write_roots=[folder],
                    profile=sb.PROFILE_SHELL,
                    state=state,
                    cwd=folder,
                    read_profile=(
                        plugin_worker_profile(folder, None, folder)
                        if child == CHILD_WORKER
                        else None
                    ),
                )
                its = spawn.result
                channel = str(spawn.result.details.get("net_child_id") or "")
                if closed and channel:
                    net_child_hosts.restrict_child_hosts(channel, ())
                try:
                    found, failure = _reported(spawn, folder, report)
                finally:
                    net_child_hosts.release_child_hosts(channel)
                outcomes |= {
                    f"{place}_no_hosts" if closed else place: found[place] for place in found
                }
                if failure:
                    break
    except OSError as error:
        failure = f"the check could not run: {error}"
    finally:
        net_chokepoint.close_child_channel(folder.name)
        shutil.rmtree(folder, ignore_errors=True)
    enforcement = str(its.details.get("net_enforcement") or "")
    outside = ["outside", "outside_no_hosts"]
    if enforcement != sb.NET_ENFORCEMENT_PROXY_EXTERNAL:
        outside += ["this_computer", "this_computer_no_hosts"]
    # To a container, an address of this computer is loopback, which Windows drops in silence.
    dropped = ("TimeoutError",) if its.details.get("container") == Containers.usable else ()
    past = [
        place
        for place in outside
        if place in outcomes
        and not outcomes[place].startswith(_REFUSED)
        and not (place.startswith("this_computer") and outcomes[place].startswith(dropped))
    ]
    # Looking a name up sends it to another computer.
    past += [p for p in ("a_name", "a_name_no_hosts") if outcomes.get(p) == _CONNECTED]
    claimed = sb.no_way_around_proxy(its)
    # What CLIO's own proxy has to refuse on every fence.
    at_proxy = [
        place
        for place in ("proxy_no_hosts", "another_childs_proxy", "another_childs_proxy_no_hosts")
        if outcomes.get(place) == _CONNECTED
    ]
    return NetworkProof(
        mechanism=its.mechanism,
        child=child,
        net_enforcement=enforcement,
        leaked=(*(past if claimed else ()), *at_proxy),
        open=() if claimed else tuple(past),
        lost=tuple(p for p in ("own_port", "proxy") if outcomes.get(p) != _CONNECTED),
        outcomes=outcomes,
        failure=failure,
    )


#: For a job on a computer that has to confine a plugin: a fence that only asks programs to use
#: the proxy is then a failure, however honestly it says so.
CONFINED_OPTION = "--confined"


def main() -> int:
    """Print the proofs of every fence on this computer; 0 when each one holds."""
    states = available_states()
    children = (CHILD_WORKER, CHILD_SERVER, CHILD_COMMAND)
    # What a start changes is told from the lists before and after, so a setup that has just
    # ended must have ended in full.
    settled = codex_reads_settled()
    proofs = [prove_reads(state, c) for state in states for c in children]
    writes = [prove_writes(state, c) for state in states for c in (CHILD_COMMAND, CHILD_SERVER)]
    network = [prove_network(state) for state in states]
    # A plugin's process has a way out of its own only in a container, and its server one at all.
    contained = [state for state in states if windows_containers.usable(state.details)]
    proofs += [
        prove_reads(s, c) for s in contained for c in (CHILD_PLUGIN_SERVER, CHILD_PLUGIN_HOOK)
    ]
    network += [prove_network(state, CHILD_WORKER) for state in contained]
    # What a plugin's server may run in a container. Node may be absent.
    programs = {p: windows_containers.works(p) for p in ("node",) if contained}
    if contained:
        command = str(Path(sys.executable).with_name("fastmcp.exe"))
        tried: dict[str, tuple[str, tuple[str, ...]]] = {
            "mcp_server": (sys.executable, ("-c", _MCP_SERVER))
        }
        tried["command_of_an_environment"] = (command, ("version",))
        programs |= {
            name: _runs_in_a_container(contained[0], *line) for name, line in tried.items()
        }
    memory = [proof for proof in map(prove_memory, states) if proof is not None]
    confines = any(map(sb.no_way_around_proxy, states))
    summary: dict[str, Any] = {
        "platform": sys.platform,
        "ok": bool(proofs)
        and (confines or CONFINED_OPTION not in sys.argv[1:])
        and all(p.ok for p in proofs)
        and all(w.ok for w in writes)
        and all(n.ok for n in network)
        and all(m.ok for m in memory)
        and all(said.startswith("works") for name, said in programs.items() if name != "node"),
        "setup_settled": settled,
        "fences": [proof.to_dict() for proof in proofs],
        "writes": [proof.to_dict() for proof in writes],
        "network": [proof.to_dict() for proof in network],
        "memory": [proof.to_dict() for proof in memory],
        "containers": [s.details.get(windows_containers.KEY) for s in states],
        "programs": programs,
        "no_way_around_proxy": confines,
        "net_probes": [s.details.get("codex_net", s.details.get("landlock_net")) for s in states],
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
    "NetworkProof",
    "ReadProof",
    "SeamConformance",
    "WriteProof",
    "available_states",
    "main",
    "probe_sandbox_conformance",
    "prove_network",
    "prove_reads",
    "prove_writes",
    "sweep_conformance",
]


if __name__ == "__main__":
    raise SystemExit(main())
