"""The remote steps of a CLIO deployment: claim, install, status, teardown.

A remote host can already run a CLIO the user did not mention: a leftover
from an earlier deploy, or another install on a shared login node holding the
API port. Starting beside it on another port leaves two servers behind;
failing against it leaves the user stuck. Before installing, the deploy
therefore *claims* the port:

* nothing listens: proceed;
* a recognized CLIO server listens, including the same root and version:
  **found** -- nothing is touched or installed; the caller must explicitly
  choose reconnect, update, replace, another installation, or cancel;
* the same case, but the caller passed ``replace=1`` (the person chose
  "Replace it" after being shown the found version): **stop** it and report
  ``Stopped an old CLIO (pid N, path)``;
* anything that is not a CLIO server listens: fail with a typed line naming
  it. Unrelated processes are never touched.

A CLIO is never stopped just because its version differs. Only an explicit
update or replace answer sets ``replace=1``; the process must still have the
confirmed PID and belong to the SSH account. Reconnect adopts it without
acquiring Desktop shutdown ownership.

A CLIO server is recognized only by what CLIO's own launcher leaves: the
command line ``<prefix>/clio-agent/.venv/bin/clio-agent serve`` confirmed by
that prefix's pidfile for this host (``clio-server.<host>.pid``; older
launchers wrote ``clio-server.pid``) or the process's working directory
``<prefix>/clio-agent``. The port alone never identifies a process.

Health checks of this node pass ``--noproxy``: cluster nodes often export
``http_proxy``, and a proxied check of ``127.0.0.1`` is answered by the proxy.

The install is exactly this CLIO's own clio-agent version, from PyPI
(:func:`install_command`), so the desktop and the remote always run the same
release. A version PyPI does not have (a development build) fails at once
with one plain line instead of installing something else. Everything the
install writes (the launcher, uv, its cache, Python and tools) stays under
the install root.

A server's state is read from a real answer: :func:`status_command` asks the
server's own ``/v1/health`` on this node and reports ``running`` only when
the CLIO API answered.

When the deploy then fails or is cancelled, :func:`teardown_command` removes
what this deploy started: the server (stopped gracefully, so it releases the
machine's shared clio-core daemon, which stops when its last client leaves),
its pid file, and the install root itself when this deploy created it.

Every step carries a ``# clio-deploy:<step>`` tag so the desktop can show it
as its own stage; the claim ends with one ``clio-deploy result=...`` line
that :func:`parse_claim` reads.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from clio_agent.gact.infrastructure.models import CommandSpec
from clio_agent.gact.infrastructure.release_tag import release_tag
from clio_agent.gact.infrastructure.remote_install_guard import INSTALL_GUARD
from clio_agent.gact.infrastructure.reuse import SHELL_FUNCTIONS

# Shared by both scripts: resolve the install root the same way the install
# and start commands do, find a TCP listener's pid, and recognize a CLIO
# server process.
_ROOT = r"""
root="$1"
if [ -z "$root" ]; then
  data="${CLIO_AGENT_DATA_DIR:-${CLIO_AGENT_HOME:+$CLIO_AGENT_HOME/data}}"
  data="${data:-${CLIO_USER_DIR:+$CLIO_USER_DIR/data}}"
  if [ -z "$data" ]; then
    if [ "$(uname -s)" = Darwin ]; then
      data="$HOME/Library/Application Support/clio-agent/data"
    else
      xdg_data="${XDG_DATA_HOME:-}"
      case "$xdg_data" in /*) ;; *) xdg_data="$HOME/.local/share" ;; esac
      data="$xdg_data/clio-agent"
    fi
  fi
  root="$data/app"
  if [ -z "${CLIO_AGENT_HOME:-}${CLIO_AGENT_DATA_DIR:-}${CLIO_USER_DIR:-}" ] && [ ! -d "$root/clio-agent/.venv" ] && [ -d "$HOME/.local/share/clio/clio-agent/.venv" ]; then
    root="$HOME/.local/share/clio"
  fi
fi
case "$root" in /*) ;; *) printf 'The CLIO installation path must be absolute.\n'; exit 75 ;; esac
root="${root%/}"
[ -n "$root" ] && [ "$root" != "$HOME" ] || { printf 'Choose a dedicated CLIO installation directory.\n'; exit 75; }
"""

# The helpers every deploy script shares, without resolving the root. A script
# that starts with LAUNCHER_PRELUDE has already resolved it, and resolving it
# again after the prelude exported CLIO_AGENT_HOME lands on a different path.
_HELPERS = r"""
port="$2"
host_id="$(hostname -s 2>/dev/null || hostname 2>/dev/null || echo localhost)"
say() { printf '==> %s\n' "$*"; }
fail() { printf 'xx %s\n' "$*"; exit 75; }
listener_pid() {
  local p=""
  if command -v ss >/dev/null 2>&1; then
    p="$(ss -Hltnp "sport = :$1" 2>/dev/null | sed -n 's/.*pid=\([0-9][0-9]*\).*/\1/p' | head -n1)"
  fi
  if [ -z "$p" ] && command -v lsof >/dev/null 2>&1; then
    p="$(lsof -nP -ti "tcp:$1" -sTCP:LISTEN 2>/dev/null | head -n1)"
  fi
  printf '%s' "$p"
}
port_busy() { (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; }
cmdline_of() { tr '\0' ' ' <"/proc/$1/cmdline" 2>/dev/null; }
# A process exists and has not exited (a zombie awaiting its parent is gone).
alive() {
  kill -0 "$1" 2>/dev/null || return 1
  ! grep -q '^State:[[:space:]]*Z' "/proc/$1/status" 2>/dev/null
}
pidfile_for() {
  local prefix="$1" candidate
  for candidate in "$prefix/user/state/clio-server.$host_id.pid" "$prefix/clio-server.$host_id.pid" "$prefix/clio-server.pid"; do
    if [ -f "$candidate" ]; then printf '%s' "$candidate"; return; fi
  done
  printf '%s' "$prefix/user/state/clio-server.$host_id.pid"
}
# Echo the install prefix of a CLIO server process, or fail (return 1).
clio_prefix_of() {
  local pid="$1" line script prefix recorded cwd
  line="$(cmdline_of "$pid")"
  script="$(printf '%s\n' "$line" | grep -oE '[^ ]*/clio-agent/\.venv/bin/clio-agent serve( |$)' | head -n1)"
  [ -n "$script" ] || return 1
  script="${script% serve*}"
  prefix="${script%/clio-agent/.venv/bin/clio-agent}"
  recorded="$(cat "$(pidfile_for "$prefix")" 2>/dev/null || true)"
  cwd="$(readlink "/proc/$pid/cwd" 2>/dev/null || true)"
  if [ "$recorded" = "$pid" ] || [ "$cwd" = "$prefix/clio-agent" ]; then
    printf '%s' "$prefix"
    return 0
  fi
  return 1
}
# Stop a CLIO server: a graceful window so it releases clio-core, then a hard kill of
# its process group (the launcher starts it with setsid).
stop_clio_server() {
  local pid="$1" i
  # The server alone: it ends its own children, and one that is stopping already runs the
  # helper that has clio-core write out what it holds, which a signal to the group would kill.
  kill -TERM "$pid" 2>/dev/null || true
  for i in $(seq 1 120); do
    alive "$pid" || return 0
    sleep 0.25
  done
  kill -KILL -- "-$pid" 2>/dev/null || kill -KILL "$pid" 2>/dev/null || true
  for i in $(seq 1 20); do
    alive "$pid" || return 0
    sleep 0.25
  done
  return 1
}
real() { (cd "$1" 2>/dev/null && pwd -P) || printf '%s' "$1"; }
# The clio-agent installed under a root, as "<version>" for a release or
# "<version>+g<commit>" for a source checkout (which shares a release's number).
installed_of() {
  local v c
  v="$("$1/clio-agent/.venv/bin/python" -c 'import importlib.metadata as m; print(m.version("clio-agent"))' 2>/dev/null || true)"
  [ -n "$v" ] || return 0
  if [ -e "$1/clio-agent/.git" ] && command -v git >/dev/null 2>&1; then
    c="$(git -C "$1/clio-agent" rev-parse HEAD 2>/dev/null | cut -c1-12)"
    [ -n "$c" ] && v="$v+g$c"
  fi
  printf '%s' "$v"
}
# The API's health state -- "healthy" (200/503), "unresponsive" (asked and
# got neither), or "unknown" (no curl/python3/wget on this node to ask with).
# NEVER used to decide whether to stop anything: only to name what was
# found, so an unanswering-but-maybe-still-starting CLIO is reported (found)
# rather than killed the way a hung server used to be.
check_health_state() {
  local url="$1" code
  if command -v curl >/dev/null 2>&1; then
    code="$(curl --noproxy '*' -sS -m 3 -o /dev/null -w '%{http_code}' "$url" 2>/dev/null || true)"
  elif command -v python3 >/dev/null 2>&1; then
    code="$(python3 -c '
import sys, urllib.request, urllib.error
try:
    print(urllib.request.urlopen(sys.argv[1], timeout=3).getcode())
except urllib.error.HTTPError as exc:
    print(exc.code)
except Exception:
    print("")
' "$url" 2>/dev/null || true)"
  elif command -v wget >/dev/null 2>&1; then
    if wget -q -T 3 --server-response -O /dev/null "$url" 2>&1 | grep -qE 'HTTP/[0-9.]+ +(200|503)'; then
      code=200
    else
      code=""
    fi
  else
    printf 'unknown'
    return 0
  fi
  case "$code" in
    200|503) printf 'healthy' ;;
    *) printf 'unresponsive' ;;
  esac
}
"""

_COMMON = _ROOT + _HELPERS

_CLAIM = (
    "# clio-deploy:claim\n"
    + _COMMON
    + r"""
version="$3"
replace="${4:-0}"
answered="${6:-0}"
existing_root=0; [ -d "$root" ] && existing_root=1
recorded="$(cat "$(pidfile_for "$root")" 2>/dev/null || true)"
if ! port_busy "$port"; then
  if [ -n "$recorded" ] && alive "$recorded"; then
    fail "This installation already has a running process. Choose a separate installation directory for another port."
  fi
  installed="$(installed_of "$root")"
  if [ -n "$installed" ] && [ "$answered" != "1" ]; then
    # An agent is installed here but not running: ask before starting or updating it.
    say "CLIO $installed is installed in $root but not running"
    printf 'clio-deploy result=installed existing_root=1 installed=%s state=stopped owner=%s\n' \
      "$installed" "$root"
    exit 0
  fi
  say "Port $port is free"
  printf 'clio-deploy result=free existing_root=%s installed=%s\n' "$existing_root" "${installed:-none}"
  exit 0
fi
pid="$(listener_pid "$port")"
if [ -z "$pid" ]; then
  fail "Port $port is used by a process this account cannot inspect (another user's program)"
fi
owner="$(clio_prefix_of "$pid")" || fail "Port $port is used by another program (pid $pid: $(cmdline_of "$pid" | cut -c1-160))"
uid="$(stat -c %u "/proc/$pid" 2>/dev/null || true)"
[ "$uid" = "$(id -u)" ] || fail "Port $port belongs to another user. Leave it running and choose another port."
installed="$(installed_of "$owner")"
health_state="$(check_health_state "http://127.0.0.1:$port/v1/health")"
if [ "$replace" != "1" ]; then
  if [ "$health_state" = "healthy" ]; then
    say "CLIO ${installed:-(unknown version)} is already running (pid $pid, $owner)"
  else
    say "A CLIO-looking process on port $port isn't answering (pid $pid, $owner, health=$health_state)"
  fi
  printf 'clio-deploy result=found existing_root=%s pid=%s installed=%s state=%s owner=%s\n' \
    "$existing_root" "$pid" "${installed:-unknown}" "$health_state" "$owner"
  exit 0
fi
# A response authorizes this particular process, not a new occupant of its port.
[ -n "${5:-}" ] && [ "$pid" != "$5" ] && fail "The process on port $port changed. Inspect it again before replacing it."
stop_clio_server "$pid" || fail "An old CLIO (pid $pid, $owner) did not stop"
for i in $(seq 1 20); do
  port_busy "$port" || break
  sleep 0.25
done
port_busy "$port" && fail "Port $port is still in use after stopping an old CLIO (pid $pid, $owner)"
say "Stopped an old CLIO (pid $pid, $owner)"
printf 'clio-deploy result=stopped existing_root=%s pid=%s owner=%s\n' "$existing_root" "$pid" "$owner"
"""
)

_TEARDOWN = (
    "# clio-deploy:teardown\n"
    + _COMMON
    + r"""
purge_root="$3"
did=0
pidfile="$(pidfile_for "$root")"
pid="$(cat "$pidfile" 2>/dev/null || true)"
if [ -n "$pid" ] && alive "$pid"; then
  owner="$(clio_prefix_of "$pid" || true)"
  if [ -n "$owner" ] && [ "$(real "$owner")" = "$(real "$root")" ]; then
    [ "$(stat -c %u "/proc/$pid" 2>/dev/null)" = "$(id -u)" ] || fail "Leaving another user's process running"
    if [ -n "${4:-}" ]; then
      tr '\0' '\n' <"/proc/$pid/environ" | grep -Fxq "CLIO_DESKTOP_LAUNCH=$4" || fail "Leaving a process from another launch running"
    fi
    # Graceful first: the server releases this machine's shared clio-core
    # daemon, which stops once its last client has gone.
    stop_clio_server "$pid" || fail "The CLIO this deploy started (pid $pid) did not stop"
    say "Stopped the CLIO this deploy started (pid $pid)"
    did=1
  elif [ -n "${4:-}" ]; then
    fail "Leaving a replaced or shared process and its installation untouched"
  fi
fi
rm -f "$pidfile"
if [ "$purge_root" = "1" ] && [ -f "$root/.clio-managed-install" ]; then
  rm -rf -- "$root"
  say "Removed the install this deploy created ($root)"
  did=1
fi
[ "$did" = "1" ] || say "Nothing to clean up"
printf 'clio-deploy result=cleaned\n'
"""
)


@dataclass(frozen=True)
class ClaimResult:
    """What the claim step found on the API port.

    ``installed`` means nothing is on the port but an agent is installed under
    ``root`` (``owner``) at ``installed_version``, stopped; the caller asks
    whether to start it, update it or start a new one.
    ``found`` means a process is on the port but the claim did not touch it
    (a different root or version, an unresponsive server, or ``replace``
    unset): ``installed_version``, ``pid`` and ``owner`` (the process's own
    install root, from its cmdline/pidfile -- not necessarily this claim's
    ``root``) name what is running, so the caller can ask before a follow-up
    claim with ``replace=True`` stops it, or record the real root a
    ``connect`` answer adopted. ``health`` is only meaningful for ``found``:
    ``healthy`` (answered 200/503), ``unresponsive`` (asked and got neither),
    or ``unknown`` (no curl/python3/wget on that node to ask with) -- never a
    reason to stop it on its own.
    """

    result: Literal["free", "installed", "stopped", "found"]
    existing_root: bool
    installed_version: str | None = None
    pid: str | None = None
    owner: str | None = None
    health: Literal["healthy", "unresponsive", "unknown", "stopped"] | None = None


_RESULT_LINE = re.compile(r"clio-deploy result=(\w+)((?: \w+=\S+)*)")


def claim_command(
    root: str,
    port: int,
    version: str,
    *,
    replace: bool = False,
    expected_pid: str = "",
    answered: bool = False,
) -> CommandSpec:
    """The adopt-or-stop step that runs before installing.

    Args:
        root: The install root this deploy would use.
        port: CLIO's conventional API port.
        version: The version this deploy would install.
        replace: When ``True``, a healthy but non-matching CLIO found on the
            port is stopped (the person chose "Replace it"). When ``False``
            (default), such a CLIO is left running and reported as ``found``
            instead -- claiming the port is never destructive on its own.
        answered: The person already chose what to do with an agent found here,
            so an installed but stopped agent under ``root`` is reported as
            ``free`` (with its version) instead of ``installed``.
    """

    return CommandSpec(
        program="bash",
        args=[
            "-lc",
            _CLAIM,
            "clio",
            root,
            str(port),
            version,
            "1" if replace else "0",
            expected_pid,
            "1" if answered else "0",
        ],
        timeout_seconds=90,
    )


def teardown_command(
    root: str, port: int, *, purge_root: bool, launch_token: str = ""
) -> CommandSpec:
    """Undo what a failed or cancelled deploy started."""

    return CommandSpec(
        program="bash",
        args=["-lc", _TEARDOWN, "clio", root, str(port), "1" if purge_root else "0", launch_token],
        timeout_seconds=90,
    )


# Resolve the install root the same way every step does, and keep the
# launcher and agent data inside it, so removing the root removes the install.
LAUNCHER_PRELUDE = (
    _ROOT + 'bin="$root/bin"; '
    'export CLIO_PREFIX="$root" CLIO_BIN_DIR="$bin" CLIO_AGENT_HOME="$root/user"; '
)

# Run the deployed launcher on the deployment's port ($CLIO_PORT, exported by the caller).
# A launcher that knows ``--port`` gets it explicitly, so a gact.port in that account's
# config.yaml cannot move the server; one from an older release reads CLIO_PORT.
CLIO_LAUNCHER = (
    "clio_launcher() { "
    'if grep -q "clio-launcher-feature: port-flag" "$bin/clio" 2>/dev/null; then '
    '"$bin/clio" --port "$CLIO_PORT" "$@"; else "$bin/clio" "$@"; fi; }; '
)

PYPI_RELEASE_URL = "https://pypi.org/pypi/clio-agent/{version}/json"
INSTALLER_URL = "https://raw.githubusercontent.com/iowarp/clio-agent/{tag}/install/install.sh"

_INSTALL = (
    "# clio-deploy:install\n"
    + LAUNCHER_PRELUDE
    + r"""
set -o pipefail
version="$2"
export UV_INSTALL_DIR="$bin" UV_PYTHON_INSTALL_DIR="$root/uv-python" UV_CACHE_DIR="$root/uv-cache"
export UV_TOOL_DIR="$root/uv-tools" UV_TOOL_BIN_DIR="$bin" UV_NO_MODIFY_PATH=1
export PATH="$bin:$PATH"
mkdir -p "$bin" || exit 75
touch "$root/.clio-managed-install"
"""
    + SHELL_FUNCTIONS
    + r"""
# A CLIO built from a commit that is not a release deploys that commit from source
# ($7); a release deploys its version from PyPI.
commit="${7:-}"
if [ -n "$commit" ]; then
  # Reuse: this exact commit is already installed here (unless from scratch).
  head="$(git -C "$root/clio-agent" rev-parse HEAD 2>/dev/null || true)"
  if [ "${6:-0}" != 1 ] && [ "$head" = "$commit" ] && [ -x "$bin/clio" ]; then
    size="$(du -sk "$root/clio-agent" 2>/dev/null | cut -f1)"
    clio_reuse clio_agent "CLIO $version ($commit)" "clio-agent@$commit" "$root/clio-agent" "$(( ${size:-0} * 1024 ))" ""
    exit 0
  fi
  command -v git >/dev/null 2>&1 || { printf 'Deploying this CLIO (built from %s) needs git on the remote host.\n' "$commit"; exit 75; }
else
# Reuse: this exact version is already installed here (unless from scratch).
installed="$("$root/clio-agent/.venv/bin/python" -c 'import importlib.metadata as m; print(m.version("clio-agent"))' 2>/dev/null || true)"
if [ "${6:-0}" != 1 ] && [ -n "$installed" ] && [ "$installed" = "$version" ] && [ -x "$bin/clio" ]; then
  size="$(du -sk "$root/clio-agent" 2>/dev/null | cut -f1)"
  clio_reuse clio_agent "CLIO $version" "clio-agent==$version" "$root/clio-agent" "$(( ${size:-0} * 1024 ))" ""
  exit 0
fi
# The remote runs exactly this CLIO's version; nothing else is installed.
code="$(curl -sS -m 30 -o /dev/null -w '%{http_code}' "$3" 2>/dev/null || true)"
case "$code" in
  200) ;;
  404)
    printf "CLIO %s isn't published; deploy from a released CLIO.\n" "$version"
    exit 78
    ;;
  *)
    printf 'Could not reach PyPI to check CLIO %s (HTTP %s).\n' "$version" "${code:-none}"
    exit 75
    ;;
esac
fi
if ! command -v uv >/dev/null 2>&1; then
  printf '==> Installing uv into %s\n' "$bin"
  curl -LsSf https://astral.sh/uv/install.sh | sh || { printf 'Could not install uv.\n'; exit 75; }
fi
if [ -n "$commit" ]; then
  installer_args=(--source --ref "$commit")
else
  installer_args=()
  export CLIO_VERSION="$version" CLIO_INSTALLER_REF="$5" GACT_VERSION="$5"
fi
"""
    + INSTALL_GUARD
    + r"""
# The person reads only the last line of a failed step, so it names the cause:
# the installer's own last error line, kept from its output.
install_log="$(mktemp 2>/dev/null || printf '%s' "$root/.install-output.log")"
curl -fsSL "$4" | bash -s -- "${installer_args[@]}" 2>&1 | tee "$install_log"
code=$?
if [ "$code" != 0 ]; then
  cause="$(grep -E '(Error|error|ERROR|failed|denied|not found)' "$install_log" | grep -vE '^[[:space:]]*(File |\^|~)' | tail -n 1 | cut -c1-400)"
  rm -f -- "$install_log"
  printf 'Could not install CLIO %s from GitHub release %s: %s\n' "$version" "$5" "${cause:-the installer stopped without an error line; see Details}"
  exit "$code"
fi
rm -f -- "$install_log"
install_ok=1
"""
)


def install_command(
    root: str, version: str, *, fresh: bool = False, source_commit: str | None = None
) -> CommandSpec:
    """Install exactly ``version`` of clio-agent from PyPI under ``root``.

    With ``source_commit`` (this CLIO was built from a commit that is not a
    release, see controller_source), install that commit from source instead,
    with that commit's own installer (``--source --ref <commit>``).

    An install of this exact version already under ``root`` is reused
    (reported through the shared reuse helper) unless ``fresh``.

    Checks PyPI first: a version it does not have fails the step with one
    plain line (``CLIO 0.9.4.99 isn't published; deploy from a released
    CLIO.``). Then runs that release's own installer (its tag on GitHub)
    with the version pinned; any failure fails the step.
    """

    return CommandSpec(
        program="bash",
        args=[
            "-lc",
            _INSTALL,
            "clio",
            root,
            version,
            PYPI_RELEASE_URL.format(version=version),
            INSTALLER_URL.format(tag=source_commit or release_tag(version)),
            source_commit or release_tag(version),
            "1" if fresh else "0",
            source_commit or "",
        ],
        timeout_seconds=900,
    )


_STATUS = (
    "# clio-deploy:status\n"
    + LAUNCHER_PRELUDE
    + r"""
code="$(curl --noproxy '*' -sS -m 5 -o /dev/null -w '%{http_code}' "http://127.0.0.1:$2/v1/health" 2>/dev/null || true)"
case "$code" in
  200|503) echo running ;;
  *) echo stopped ;;
esac
"""
)


def status_command(root: str, port: int) -> CommandSpec:
    """``running`` when this node's CLIO API answers ``/v1/health``, else ``stopped``.

    A 503 is a CLIO that answered while a dependency is still coming up; any
    other outcome (nothing listening, a timeout) is ``stopped``.
    """

    return CommandSpec(
        program="bash",
        args=["-lc", _STATUS, "clio", root, str(port)],
        timeout_seconds=30,
    )


_TOKEN = (
    "# clio-deploy:token\n"
    + LAUNCHER_PRELUDE
    + r"""
python="$root/clio-agent/.venv/bin/python"
[ -x "$python" ] || exit 0
# A release that asked for no key has no such command, and needs none.
key="$(cd / && "$python" -I -m clio_agent.local_api token --port "$2" 2>/dev/null)" || exit 0
printf 'clio-key %s\n' "$key"
"""
)


def token_command(root: str, port: int) -> CommandSpec:
    """Read the access key of the CLIO on ``port``, as the account that runs it."""

    return CommandSpec(
        program="bash", args=["-lc", _TOKEN, "clio", root, str(port)], timeout_seconds=30
    )


def parse_token(stdout: str) -> str | None:
    """The key :func:`token_command` printed, or ``None`` when that CLIO asks for none."""

    found = re.search(r"^clio-key (\S+)$", stdout, re.MULTILINE)
    return found.group(1) if found else None


def parse_claim(stdout: str) -> ClaimResult | None:
    """Read the claim step's result line, or None when it has none."""

    for line in reversed(stdout.splitlines()):
        match = _RESULT_LINE.search(line)
        if match and match.group(1) in {"free", "installed", "stopped", "found"}:
            fields = dict(item.split("=", 1) for item in match.group(2).split())
            health = fields.get("state")
            installed = fields.get("installed")
            return ClaimResult(
                result=match.group(1),  # type: ignore[arg-type]
                existing_root=fields.get("existing_root") == "1",
                installed_version=None if installed in {None, "none"} else installed,
                pid=fields.get("pid"),
                owner=fields.get("owner"),
                health=health  # type: ignore[arg-type]
                if health in {"healthy", "unresponsive", "unknown", "stopped"}
                else None,
            )
    return None
