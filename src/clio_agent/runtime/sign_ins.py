"""The person's own keys and sign-ins in files: where they are, and what each is called.

One list for every reader. A plugin's worker reads none of them
(:mod:`.read_profiles`). The agent's tools and commands read one only after the person said
yes, by the read rule whose subject is :data:`.read_rules.SIGN_INS`; until then every fence
closes them. A folder is closed whole but for what in it is no secret, such as
``~/.ssh/config`` and ``known_hosts`` (:data:`_OPEN`).

A program that misses its sign-in rarely says which file it wanted. :func:`missed` works that
out from what the program printed: a Git host that refused has to be one the closed file has a
sign-in for, and what a cloud tool prints without one is in :data:`_SAID`. It gives the file's
place and never what the file holds.
"""

from __future__ import annotations

import contextlib
import os
import re
import sys
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit


@dataclass(frozen=True)
class SignIn:
    """One file or folder of the person's that signs in as them."""

    #: What it is, after "your": ``SSH keys``.
    what: str
    path: Path
    #: The group it is of: what the sweep proves one of.
    group: str


_SSH = "SSH keys"
_GIT = "Git sign-ins for other hosts"
_NETRC = "saved sign-ins for other hosts"
_AGENTS = "sign-in of a coding agent"
_BROWSER = "browser profile"
_PASSWORDS = "saved passwords"

#: ``(group, what it is, its names in the home folder)``, on every system.
_HOME: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("ssh", _SSH, (".ssh",)),
    ("git", _GIT, (".git-credentials", ".gitcookies", ".gcm", ".git-credential-cache")),
    ("git", _GIT, (".cache/git/credential",)),
    ("netrc", _NETRC, (".netrc", "_netrc", ".netrc.gpg", ".authinfo", ".authinfo.gpg")),
    ("gnupg", "GnuPG keys", (".gnupg",)),
    ("aws", "AWS sign-in", (".aws",)),
    ("azure", "Azure sign-in", (".azure",)),
    ("gcloud", "Google Cloud sign-in", (".boto",)),
    ("oracle", "Oracle Cloud sign-in", (".oci",)),
    ("kubernetes", "Kubernetes sign-in", (".kube",)),
    ("docker", "Docker sign-in", (".docker",)),
    ("globus", "Globus sign-in", (".globus", ".globusonline")),
    ("storage", "storage sign-in", (".s3cfg", ".rclone.conf")),
    ("infrastructure", "Terraform or Vault sign-in", (".terraform.d", ".vault-token")),
    ("databases", "database sign-in", (".databrickscfg", ".snowflake", ".pgpass")),
    ("kaggle", "Kaggle sign-in", (".kaggle",)),
    (
        "huggingface",
        "Hugging Face sign-in",
        (".huggingface", ".cache/huggingface/token", ".cache/huggingface/stored_tokens"),
    ),
    ("python", "sign-in for Python packages", (".pypirc",)),
    ("npm", "sign-in for npm packages", (".npmrc",)),
    (
        "cargo",
        "sign-in for Rust packages",
        (".cargo/credentials", ".cargo/credentials.toml"),
    ),
    ("passwords", _PASSWORDS, (".password-store",)),
    ("certificates", "certificates and their keys", (".pki",)),
    ("agents", _AGENTS, (".codex", ".claude", ".claude.json", ".gemini")),
    ("browser", _BROWSER, (".mozilla", ".thunderbird")),
)
#: The same under ``$XDG_CONFIG_HOME`` (``~/.config``), which macOS command-line tools use too.
_CONFIG: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("git", _GIT, ("git/credentials",)),
    ("github", "GitHub sign-in", ("gh", "hub", "glab-cli")),
    ("gcloud", "Google Cloud sign-in", ("gcloud",)),
    ("cloud", "cloud sign-in", ("doctl", "openstack")),
    ("docker", "container registry sign-in", ("containers/auth.json",)),
    ("storage", "storage sign-in", ("rclone",)),
    ("passwords", _PASSWORDS, ("sops", "op", "1Password", "Bitwarden", "keepassxc")),
    ("agents", _AGENTS, ("github-copilot",)),
    (
        "browser",
        _BROWSER,
        (
            "google-chrome",
            "google-chrome-beta",
            "google-chrome-unstable",
            "chromium",
            "BraveSoftware",
            "microsoft-edge",
            "vivaldi",
            "opera",
        ),
    ),
)
_LINUX: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "passwords",
        _PASSWORDS,
        (".local/share/keyrings", ".local/share/kwalletd", ".config/kwalletrc"),
    ),
    (
        "browser",
        _BROWSER,
        (
            "snap/firefox",
            "snap/chromium",
            ".var/app/org.mozilla.firefox",
            ".var/app/com.google.Chrome",
            ".var/app/org.chromium.Chromium",
            ".var/app/com.brave.Browser",
            ".var/app/com.microsoft.Edge",
        ),
    ),
)
_MAC: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "passwords",
        _PASSWORDS,
        (
            "Library/Keychains",
            "Library/Application Support/1Password",
            "Library/Application Support/Bitwarden",
        ),
    ),
    (
        "browser",
        _BROWSER,
        (
            "Library/Cookies",
            "Library/Safari",
            "Library/Containers/com.apple.Safari",
            "Library/Application Support/Google/Chrome",
            "Library/Application Support/Chromium",
            "Library/Application Support/Firefox",
            "Library/Application Support/BraveSoftware",
            "Library/Application Support/Microsoft Edge",
            "Library/Application Support/Vivaldi",
            "Library/Application Support/Arc",
            "Library/Application Support/com.operasoftware.Opera",
        ),
    ),
)
#: Under ``%APPDATA%``.
_WINDOWS_ROAMING: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("gnupg", "GnuPG keys", ("gnupg",)),
    ("gcloud", "Google Cloud sign-in", ("gcloud",)),
    ("github", "GitHub sign-in", ("GitHub CLI",)),
    ("storage", "storage sign-in", ("rclone",)),
    ("python", "sign-in for Python packages", ("python_keyring",)),
    (
        "passwords",
        _PASSWORDS,
        (
            "Microsoft/Credentials",
            "Microsoft/Crypto",
            "Microsoft/Protect",
            "Microsoft/SystemCertificates",
            "Microsoft/Vault",
            "Bitwarden",
        ),
    ),
    ("browser", _BROWSER, ("Mozilla", "Opera Software")),
)
#: Under ``%LOCALAPPDATA%``.
_WINDOWS_LOCAL: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("passwords", _PASSWORDS, ("Microsoft/Credentials", "Microsoft/Vault", "1Password")),
    (
        "browser",
        _BROWSER,
        (
            "Google/Chrome/User Data",
            "Chromium/User Data",
            "BraveSoftware",
            "Microsoft/Edge/User Data",
            "Vivaldi/User Data",
        ),
    ),
)
#: Variables that move one of the above, and the name it has where none is set. ``KUBECONFIG``
#: may name several files.
MOVED_BY = {
    "AWS_CONFIG_FILE": ".aws",
    "AWS_SHARED_CREDENTIALS_FILE": ".aws",
    "AZURE_CONFIG_DIR": ".azure",
    "CLAUDE_CONFIG_DIR": ".claude",
    "CLOUDSDK_CONFIG": "gcloud",
    "CODEX_HOME": ".codex",
    "DOCKER_CONFIG": ".docker",
    "GH_CONFIG_DIR": "gh",
    "GNUPGHOME": ".gnupg",
    "GOOGLE_APPLICATION_CREDENTIALS": "gcloud",
    "HF_TOKEN_PATH": ".huggingface",
    "KUBECONFIG": ".kube",
    "NETRC": ".netrc",
    "NPM_CONFIG_USERCONFIG": ".npmrc",
    "PASSWORD_STORE_DIR": ".password-store",
    "PGPASSFILE": ".pgpass",
    "RCLONE_CONFIG": "rclone",
}
#: The variable that says where the person's Kerberos tickets are: ``FILE:`` or ``DIR:`` and a
#: path, or a path alone. ``KCM:`` is a service's, reached by its socket, and ``KEYRING:`` the
#: kernel's (:data:`KERNEL_KEYS`). Any other kind (``API:``, ``MEMORY:``) is in no place of these.
KERBEROS_VARIABLE = "KRB5CCNAME"
_TICKET_PLACE = re.compile(r"(?:(?:FILE|DIR|WRFILE):{1,2})?((?:[A-Za-z]:)?[^:]+)", re.IGNORECASE)
_TICKET = "Kerberos ticket"
#: The kernel's keyring, by the file that lists it. What reads a key is a system call, which a
#: fence on Linux refuses where this place is closed (:data:`.landlock_exec.Reads.no_keys`).
KERNEL_KEYS = Path("/proc/keys")
_TICKET_SERVICE = "/run/.heim_org.h5l.kcm-socket"
_SERVICE_SETTING = re.compile(r"^\s*kcm_socket\s*=\s*(\S+)", re.MULTILINE)
#: The variables beside :data:`clio_tls.SETTINGS` in which a program is told its certificates.
_CERTIFICATE_VARIABLES = (
    *("GIT_SSL_CAINFO", "GIT_SSL_CAPATH", "NODE_EXTRA_CA_CERTS", "PIP_CERT", "AWS_CA_BUNDLE"),
    *("CARGO_HTTP_CAINFO", "NIX_SSL_CERT_FILE", "DENO_CERT", "GRPC_DEFAULT_SSL_ROOTS_FILE_PATH"),
    *("HTTPLIB2_CA_CERTS", "CLOUDSDK_CORE_CUSTOM_CA_CERTS_FILE", "X509_CERT_DIR"),
)
#: Where Kerberos' own settings say the same for the computer, and the setting.
_KERBEROS_SETTINGS = ("/etc/krb5.conf", "/Library/Preferences/edu.mit.Kerberos")
_DEFAULT_TICKET = re.compile(r"^\s*default_ccache_name\s*=\s*(\S+)", re.MULTILINE)
#: What in a closed folder is no secret, by the folder's own name: what programs look up
#: before they sign in, and what is installed there to be run.
_OPEN = {
    ".ssh": (
        "config",
        "config.d",
        "known_hosts",
        "known_hosts.old",
        "known_hosts2",
        "authorized_keys",
        "allowed_signers",
        "*.pub",
    ),
    ".docker": ("cli-plugins", "contexts/meta"),
    ".terraform.d": ("plugins", "plugin-cache"),
    ".claude": ("skills", "agents", "commands", "plugins", "local"),
    ".codex": ("skills", "prompts", "packages", "worktrees"),
}
#: Where Git's settings may name another file for what ``git-credential-store`` keeps.
_GIT_SETTINGS = (".gitconfig", ".config/git/config")
_STORE_FILE = re.compile(r"helper\s*=.*?\bstore\b.*?--file[= ]\s*['\"\\]*([^'\"\\\n]+)")

_KEPT: tuple[tuple[object, ...], tuple[SignIn, ...], tuple[Path, ...]] | None = None


def _real(path: Path | str) -> Path:
    try:
        return Path(path).expanduser().resolve(strict=False)
    except (OSError, RuntimeError):
        return Path(path).expanduser()


def _within(path: Path, root: Path) -> bool:
    target, base = os.path.normcase(str(path)), os.path.normcase(str(root))
    return target == base or target.startswith(base.rstrip("\\/") + os.sep)


def homes() -> tuple[Path, ...]:
    """The home folder the environment names, and the account's own when they differ."""
    found: list[Path] = []
    try:
        found.append(Path.home())
    except RuntimeError:
        pass
    if sys.platform != "win32":
        import pwd  # noqa: PLC0415 - POSIX only

        try:
            found.append(Path(pwd.getpwuid(os.getuid()).pw_dir))
        except (KeyError, OSError):
            pass  # an account without an entry has only the home its environment names
    return tuple(dict.fromkeys(found))


def _tables() -> Iterator[tuple[Path, tuple[tuple[str, str, tuple[str, ...]], ...]]]:
    for home in homes():
        yield home, _HOME
        yield home / ".config", _CONFIG
        if sys.platform == "darwin":
            yield home, _MAC
        elif sys.platform == "win32":
            roaming = os.environ.get("APPDATA") or home / "AppData" / "Roaming"
            yield Path(roaming), _WINDOWS_ROAMING
            yield (
                Path(os.environ.get("LOCALAPPDATA") or home / "AppData" / "Local"),
                _WINDOWS_LOCAL,
            )
        else:
            yield home, _LINUX
    if config := os.environ.get("XDG_CONFIG_HOME", "").strip():
        yield Path(config), _CONFIG


def _listed() -> tuple[SignIn, ...]:
    found: dict[Path, SignIn] = {}

    def add(path: Path | str, what: str, group: str) -> None:
        real = _real(path)
        # A setting that names a folder around the home folder is a mistake, not a sign-in.
        if not any(_within(_real(home), real) for home in homes()):
            found.setdefault(real, SignIn(what, real, group))

    named: dict[str, tuple[str, str]] = {}
    for base, table in _tables():
        for group, what, names in table:
            for name in names:
                named.setdefault(name, (what, group))
                add(base / name, what, group)
    for variable, name in MOVED_BY.items():
        for part in os.environ.get(variable, "").split(os.pathsep):
            if part.strip():
                add(part, *named[name])
    for home in homes():
        for settings in _GIT_SETTINGS:
            for file in _STORE_FILE.findall(_text(home / settings)):
                add(file.strip(), _GIT, "git")
        for entry in _links(home / ".ssh"):
            add(entry, _SSH, "ssh")
    for place in _ticket_places():
        add(place, _TICKET, "kerberos")
    return tuple(found.values())


def _ticket_places() -> Iterator[Path]:
    """Where Kerberos keeps the person's tickets, when it does in files: its default, what the
    computer's settings say, and what the environment says, which is what a program here finds.

    The default is on macOS and Linux alone. Windows has them in the logon session."""
    named: list[str] = []
    if sys.platform != "win32":
        uid = str(os.getuid())
        named += [f"/tmp/krb5cc_{uid}", f"/run/user/{uid}/krb5cc"]  # noqa: S108 - Kerberos' own
        for settings in map(_text, map(Path, _KERBEROS_SETTINGS)):
            for place in _DEFAULT_TICKET.findall(settings):
                named.append(re.sub(r"%\{(?:uid|euid|USERID)\}", uid, place))
            named += _SERVICE_SETTING.findall(settings)
        named.append(_TICKET_SERVICE)
    named.append(os.environ.get(KERBEROS_VARIABLE, "").strip())
    if sys.platform.startswith("linux") and any(n.upper().startswith("KEYRING:") for n in named):
        yield KERNEL_KEYS
    for place in named:
        found = _TICKET_PLACE.fullmatch(place)
        path = Path(found.group(1)) if found and "%{" not in place else None
        # A setting that names a folder for everybody's temporary files names no ticket.
        if path is not None and path.is_absolute() and path not in _SHARED:
            yield path


#: The computer's folders for temporary files.
_SHARED = tuple(map(Path, ("/tmp", "/var/tmp", "/private/tmp", "/run", "/dev/shm")))  # noqa: S108


def _tickets_beside() -> tuple[SignIn, ...]:
    """The tickets other logins of the person have: ``krb5cc_<uid>_<letters>`` beside the
    default one. Looked for each time, since each login makes one."""
    if sys.platform == "win32":
        return ()
    try:
        names = [n for n in os.listdir(_SHARED[0]) if n.startswith("krb5cc_")]
    except OSError:
        return ()
    return tuple(
        SignIn(_TICKET, _real(_SHARED[0] / name), "kerberos")
        for name in names
        if _named_ticket(name)
    )


def _named_ticket(name: str) -> bool:
    return sys.platform != "win32" and name.startswith(f"krb5cc_{os.getuid()}_")


def _links(folder: Path) -> list[Path]:
    """Where the links in ``folder`` lead, without the ones to what is open in it."""
    try:
        entries = [entry for entry in folder.iterdir() if entry.is_symlink()]
    except OSError:
        return []
    return [e for e in entries if not any(e.match(name) for name in _OPEN[".ssh"])]


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[:1_000_000]
    except OSError:
        return ""


def _opened(listed: Iterable[SignIn]) -> tuple[Path, ...]:
    names = {_real(home / name): patterns for home in homes() for name, patterns in _OPEN.items()}
    for variable, name in MOVED_BY.items():
        if name in _OPEN and (moved := os.environ.get(variable, "").strip()):
            names[_real(moved)] = _OPEN[name]
    trusted = [_real(path) for path in certificate_places()]
    found: list[Path] = []
    for sign_in in listed:
        found += [path for path in trusted if _within(path, sign_in.path)]
        for pattern in names.get(sign_in.path, ()):
            if "*" in pattern:
                found += sorted(sign_in.path.glob(pattern))
            else:
                found.append(sign_in.path / pattern)
    return tuple(dict.fromkeys(_real(path) for path in found))


def certificate_places() -> tuple[Path, ...]:
    """The files and folders of certificate authorities programs here are told to trust: the
    ones a variable names, then the system's. They are no secret, and a network that inspects
    HTTPS works for no program without them, so every fence keeps them open, in a folder of
    sign-ins too."""
    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load
    from clio_tls import LINUX_CA_BUNDLES  # noqa: PLC0415

    named = (part.strip() for v in certificate_variables().values() for part in v.split(os.pathsep))
    copies: tuple[Path, ...] = ()
    with contextlib.suppress(paths.HomeDirectoryUnavailable, ValueError):
        copies = (paths.user_data_dir() / "certificates",)  # :mod:`.kept_copies`
    return tuple(dict.fromkeys((*map(Path, (*filter(None, named), *LINUX_CA_BUNDLES)), *copies)))


def certificate_variables() -> dict[str, str]:
    """The variables that are set here in which a program is told its certificates."""
    from clio_tls import SETTINGS  # noqa: PLC0415

    values = {name: os.environ.get(name, "") for name in (*SETTINGS, *_CERTIFICATE_VARIABLES)}
    return {name: value for name, value in values.items() if value}


def _worked_out() -> tuple[tuple[SignIn, ...], tuple[Path, ...]]:
    """The list and what is open in it, kept while nothing it is made from changed: a search
    asks about every file it opens."""
    from clio_tls import SETTINGS  # noqa: PLC0415

    global _KEPT  # noqa: PLW0603 - one for the process
    variables = (
        *("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME"),
        *(*MOVED_BY, KERBEROS_VARIABLE, *SETTINGS, *_CERTIFICATE_VARIABLES),
    )
    seen = [
        os.stat(path).st_mtime_ns if os.path.exists(path) else 0
        for home in homes()
        for path in (home / ".ssh", *(home / settings for settings in _GIT_SETTINGS))
    ]
    key = (tuple(map(os.environ.get, variables)), tuple(seen))
    if _KEPT is None or _KEPT[0] != key:
        listed = _listed()
        _KEPT = (key, listed, _opened(listed))
    return _KEPT[1], _KEPT[2]


def sign_ins() -> tuple[SignIn, ...]:
    """Every place of the person's keys and sign-ins, whether or not each one exists."""
    return tuple({one.path: one for one in (*_tickets_beside(), *_worked_out()[0])}.values())


def sign_ins_here() -> tuple[SignIn, ...]:
    """Those a program finds where it runs: not the ones in the account's home folder when the
    environment names another, which may be a folder inside it."""
    here, *others = map(_real, homes())
    return tuple(
        one
        for one in sign_ins()
        if _within(one.path, here) or not any(_within(one.path, home) for home in others)
    )


def person_folders() -> tuple[Path, ...]:
    """What no plugin's worker reads of the person's: those places, and the folders
    ``sandbox.protected_folders`` adds (an organization sets it in a managed policy)."""
    from clio_agent import conf  # noqa: PLC0415 - avoid import cycle at module load

    nothing_added: list[str] = []
    added = conf.resolve(
        "sandbox.protected_folders",
        env="CLIO_SANDBOX_PROTECTED_FOLDERS",
        default=nothing_added,
        cast=conf.as_csv,
    )
    return tuple(dict.fromkeys((*map(_real, added), *(one.path for one in sign_ins()))))


def sign_ins_closed() -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    """``(closed, open)``: what a fence denies of them, and what in it stays readable."""
    return tuple(one.path for one in sign_ins()), _worked_out()[1]


def sign_in_at(path: Path | str) -> SignIn | None:
    """The sign-in ``path`` is or is in; ``None`` for anything else, ``~/.ssh/config`` too."""
    listed, opened = _worked_out()
    target = _real(path)
    found = next((one for one in listed if _within(target, one.path)), None)
    if found is None and _named_ticket(target.name) and target.parent == _real(_SHARED[0]):
        return SignIn(_TICKET, target, "kerberos")
    if found is None or any(_within(target, one) for one in opened):
        return None
    return found


def coding_agents() -> tuple[Path, ...]:
    """The sign-ins coding agents have: an external agent the person added reads its own."""
    return tuple(one.path for one in sign_ins() if one.group == "agents")


def ssh_keys() -> Path:
    """The folder of the person's SSH keys."""
    return _real(Path.home() / ".ssh")


def ssh_sign_ins() -> tuple[Path, ...]:
    """That folder and where the links in it lead: what a server that signs in with them reads."""
    return tuple(one.path for one in sign_ins_here() if one.group == "ssh")


def git_sign_ins() -> Path:
    """The file to name for what the person's Git signs in with, kept there or in a keyring."""
    stored = [one.path for one in sign_ins_here() if one.group == "git" and one.path.is_file()]
    return stored[0] if stored else _real(Path.home() / ".git-credentials")


def kerberos_tickets() -> tuple[Path, ...]:
    """Where the ticket is that ``KRB5CCNAME`` names: what a server that signs in with it is
    given. A file, a folder, the service's socket or the kernel's keyring; empty without one."""
    named = os.environ.get(KERBEROS_VARIABLE, "").strip()
    if not named:
        return ()
    if named.upper().startswith("KEYRING:"):
        return (KERNEL_KEYS,)
    if named.upper().startswith("KCM:"):
        listed = (one.path for one in sign_ins() if one.group == "kerberos")
        return tuple(path for path in listed if path.is_socket())
    found = _TICKET_PLACE.fullmatch(named)
    path = _real(found.group(1)) if found else None
    return (path,) if path is not None and sign_in_at(path) is not None else ()


def ssh_agent() -> Path | None:
    """The socket of the person's SSH agent, which signs in with their keys; ``None`` without."""
    named = os.environ.get("SSH_AUTH_SOCK", "").strip()
    return _real(named) if named and sys.platform != "win32" else None


def spoken(path: Path | str, whose: str = "your") -> str:
    """``path`` in plain words: ``your SSH keys (~/.ssh)``; ``""`` when it is no sign-in."""
    found = sign_in_at(path)
    if found is None:
        return ""
    target = _real(path)
    for home in homes():
        if _within(target, _real(home)):
            return f"{whose} {found.what} ({Path('~') / target.relative_to(_real(home))})"
    return f"{whose} {found.what} ({target})"


# --------------------------------------------------------------------------- #
# Which sign-in a program missed.                                              #
# --------------------------------------------------------------------------- #

#: What a program prints without its sign-in, the programs that do, and the names of what it
#: wanted. Each reads its file without a word when it may not.
_SAID: tuple[tuple[re.Pattern[str], tuple[str, ...], tuple[str, ...]], ...] = (
    (
        re.compile(r"Permission denied \([\w,@.-]*publickey"),
        ("ssh", "scp", "sftp", "git", "rsync"),
        ("ssh",),
    ),
    (
        re.compile(r"Permission denied \([\w,@.-]*gssapi"),
        ("ssh", "scp", "sftp", "git", "rsync"),
        ("kerberos",),
    ),
    (
        re.compile(
            r"Unable to locate credentials|NoCredentialsError|NoCredentialProviders"
            r"|no valid credential sources|The config profile \(.*\) could not be found"
        ),
        ("aws",),
        ("aws",),
    ),
    (
        re.compile(
            r"do not currently have an active account|[Dd]efault [Cc]redentials were not found"
            r"|could not find default credentials"
        ),
        ("gcloud", "gsutil", "bq"),
        ("gcloud",),
    ),
    (re.compile(r"\baz login\b"), ("az",), ("azure",)),
    (
        re.compile(
            r"localhost:8080 was refused|Kubernetes cluster unreachable"
            r"|current-context is not set|no configuration has been provided"
        ),
        ("kubectl", "helm", "k9s"),
        ("kubernetes",),
    ),
    (
        re.compile(
            r"no basic auth credentials|denied: requested access to the resource"
            r"|unauthorized: authentication required|\bdocker login\b"
        ),
        ("docker", "podman", "buildah", "skopeo"),
        ("docker",),
    ),
    (
        re.compile(r"\bENEEDAUTH\b|npm (?:error|ERR!) code E40[13]"),
        ("npm", "npx", "pnpm", "yarn"),
        ("npm",),
    ),
    (re.compile(r"Enter your (?:API token|username|password)"), ("twine",), ("python",)),
    (re.compile(r"\bcargo login\b|no token found"), ("cargo",), ("cargo",)),
    (
        re.compile(r"(?:huggingface-cli|hf auth) login|LocalTokenNotFoundError"),
        ("hf", "huggingface-cli"),
        ("huggingface",),
    ),
    (re.compile(r"Could not find kaggle\.json"), ("kaggle",), ("kaggle",)),
    (
        re.compile(r"gpg failed to sign the data|[Nn]o (?:default )?secret key"),
        ("git", "gpg"),
        ("gnupg",),
    ),
    (re.compile(r"no password supplied"), ("psql", "pg_dump"), ("databases",)),
    (
        re.compile(
            r"[Nn]o (?:Kerberos )?credentials cache found|[Cc]redentials cache [^\n]*not found"
            r"|Credentials cache [^\n]*[Pp]ermission|No Kerberos credentials available"
            r"|Failed to find any Kerberos tgt"
            r"|while (?:resolving|getting default|opening|retrieving) (?:the )?(?:ccache|cache)"
        ),
        ("klist", "kinit", "kvno", "ssh", "curl", "git", "hdfs", "hadoop", "psql", "smbclient"),
        ("kerberos",),
    ),
)
#: A host that wants a sign-in, over HTTP: by Git, curl, pip and the programs that read
#: ``.netrc``. A host that hides what it refuses answers "not found".
_REFUSED = re.compile(
    r"could not read (?:Username|Password) for|Authentication failed for|\b401\b|\bUnauthorized\b"
    r"|HTTP Basic: Access denied|repository '[^']+' not found"
)
#: The reason CLIO gives Git where GitHub needs the person's own Git sign-in
#: (:mod:`.github_forward`).
OWN_GIT_ASKS = "github_own_git_sign_in_asks"
_ADDRESS = re.compile(r"https?://[^\s'\"<>|;)]+")
_LOGIN = re.compile(r"(?:^|\s)(?:machine\s+(\S+)|(default))(?=\s)")


def _hosts(sign_in: SignIn) -> set[str]:
    """The hosts a plain file has sign-ins for; ``*`` for any. Nothing else of it is kept."""
    text = _text(sign_in.path) if sign_in.path.is_file() else ""
    if sign_in.group == "netrc":
        return {name.lower() or "*" for name, _any in _LOGIN.findall(text)}
    return {
        host.lower()
        for line in text.splitlines()
        if (host := urlsplit(unquote(line.strip())).hostname or "")
    }


def missed(
    text: str, command: str, closed: Callable[[Path], bool], *, failed: bool
) -> tuple[Path, ...]:
    """The closed sign-ins that ``command`` went without, by the ``text`` its programs printed.

    ``closed`` says whether the person would be asked about a path now. A command that did not
    fail counts only when it names a program of the kind: another may have printed a log.
    """
    words = set(re.findall(r"[\w.-]+", command))
    found: list[Path] = [git_sign_ins()] if OWN_GIT_ASKS in text else []
    for pattern, programs, groups in _SAID:
        if pattern.search(text) and (failed or words.intersection(programs)):
            found += [one.path for one in sign_ins_here() if one.group in groups and _there(one)]
    if _REFUSED.search(text) and (failed or words.intersection(("git", "curl", "pip", "uv"))):
        asked = {
            (urlsplit(address).hostname or "").lower()
            for address in _ADDRESS.findall(f"{text}\n{command}")
        } - {""}
        stores = [one for one in sign_ins_here() if one.group in ("git", "netrc")]
        known = [one.path for one in stores if asked and _hosts(one) & (asked | {"*"})]
        if not known and "git" in words and sys.platform == "darwin":
            # Git keeps them in the keychain there, which says nothing of its hosts.
            known = [one.path for one in sign_ins_here() if one.path.name == "Keychains"]
        found += known
    return tuple(path for path in dict.fromkeys(found) if closed(path))


def _there(sign_in: SignIn) -> bool:
    agent = ssh_agent() if sign_in.group == "ssh" else None
    return sign_in.path.exists() or (agent is not None and agent.exists())


__all__ = [
    "KERBEROS_VARIABLE",
    "KERNEL_KEYS",
    "MOVED_BY",
    "OWN_GIT_ASKS",
    "SignIn",
    "certificate_places",
    "certificate_variables",
    "coding_agents",
    "git_sign_ins",
    "homes",
    "kerberos_tickets",
    "missed",
    "person_folders",
    "sign_in_at",
    "sign_ins",
    "sign_ins_closed",
    "sign_ins_here",
    "spoken",
    "ssh_agent",
    "ssh_keys",
    "ssh_sign_ins",
]
