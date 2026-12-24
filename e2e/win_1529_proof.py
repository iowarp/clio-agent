"""Hosted Windows synthetic proof for iowarp/clio-agent #1529 against the single candidate bundle.

Exercises rate-limit / quota failures and switching to a functioning provider in the
SAME conversation across:
  1. Composer model switch -> follow-up Turn 2 (+ Turn 3 model persistence + page reload)
  2. Composer model switch -> Web UI "Retry" button on the failed Turn 1
  3. Direct cross-model retry API (the exact payload TurnModelExhausted sends)
  4. Global provider switch (PUT /v1/providers/lm) -> Retry + follow-up Turn 2
  5. Negative contract check: retry with a genuinely unknown/unevidenced model refuses cleanly
     without mutating session selection or calling either provider
  6. Long multi-sentence (>160-char) 429 provider message regression: first sentence with reason
     and reset time renders inline with Technical details closed, technical second-sentence
     boilerplate stays out of the inline reason (preserved in Technical details), and switching
     to Provider B + reloading retains the exact single inline error without duplicate alerts

Enforces both provider recovery and safe inline provider wording (reason + reset time with
Technical details closed, no generic fallback or technical boilerplate inline, retention without
duplicate alerts after switch/reload) while reporting provider_recovery_passed and
inline_wording_passed distinguishably.

Consumes ONE ``iowarp/clio-agent`` ``clio-windows-candidate-bundle`` artifact containing
schema 1 ``artifact-manifest.json``, exact ``pins.clio_agent.commit`` (product, not proof)
and ``pins.gact_tui.commit``, ``artifacts.{runtime_archive,web_dist}.{file,sha256,size_bytes}``,
and ``artifacts.pack_manifest.{file,sha256,content}``. Verifies every pin, SHA-256 digest,
byte size, and ``pack_manifest`` cross-check, unpacks the shipped Web ZIP (``web-dist/index.html``)
and runtime ``.tar.zst`` (``python\\python.exe -I -B``), and runs the synthetic scenarios
with zero rebuilds, zero source imports, no credentials, and loopback-only traffic.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib.util
import json
import os
import re
import secrets
import socket
import subprocess
import tarfile
import threading
import time
import uuid
import zipfile
from collections.abc import Callable
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import psutil
from compression import zstd
from playwright.sync_api import Page, sync_playwright

V3_HEADERS = {"X-GACT-Version": "0.3"}
READY_TIMEOUT_S = float(os.environ.get("CLIO_E2E_READY_TIMEOUT", "300"))
MARKETPLACE_ROW = "default_marketplace"

PROVIDER_A_MODEL = "rate-limited-a"
PROVIDER_B_MODEL = "healthy-b"
PROVIDER_A_REASON_PHRASE = "Provider A five-hour usage limit reached"
PROVIDER_A_RESET_TIME = "2026-07-01T18:00:00Z"
PROVIDER_A_QUOTA_TEXT = f"{PROVIDER_A_REASON_PHRASE}; quota resets at {PROVIDER_A_RESET_TIME}."
PROVIDER_A_EXPECTED_INLINE = f"LM Studio: {PROVIDER_A_QUOTA_TEXT}"
PROVIDER_A_LONG_FIRST_SENTENCE = (
    f"{PROVIDER_A_REASON_PHRASE} for this workspace account after sustained generation; "
    f"standard quota resets at {PROVIDER_A_RESET_TIME} while existing history stays intact."
)
PROVIDER_A_LONG_SECOND_SENTENCE = (
    "Developers should enable exponential backoff and inspect status 429 headers at "
    "https://status.example.invalid/limits before retrying."
)
PROVIDER_A_LONG_QUOTA_TEXT = f"{PROVIDER_A_LONG_FIRST_SENTENCE} {PROVIDER_A_LONG_SECOND_SENTENCE}"
PROVIDER_A_LONG_EXPECTED_INLINE = f"LM Studio: {PROVIDER_A_LONG_FIRST_SENTENCE}"
_GENERIC_INLINE_REASONS = frozenset(
    {
        "",
        "provider error",
        "provider error.",
        "the service hit an error",
        "the service hit an error.",
    }
)
_TECHNICAL_INLINE_MARKERS = (
    "To fix:",
    "lm15",
    "(HTTP 429)",
    "HTTP 429",
    "status 429",
    "Traceback",
    "ExceptionGroup",
    "rate_limit_exceeded",
    "https://",
    "http://",
    "{",
    "}",
    "At refusal,",
)
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_COMMIT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")


def _proof_paths() -> tuple[Path, Path, Path]:
    root = Path(os.environ["RUNNER_TEMP"]) / "proof-1529"
    shots = root / "shots"
    shots.mkdir(parents=True, exist_ok=True)
    return root, shots, root / "1529-evidence.json"


def _require_mapping(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise RuntimeError(f"Expected JSON object for {label}, got {type(value).__name__}")
    return value


def _require_commit_sha(value: Any, label: str) -> str:
    if not isinstance(value, str):
        raise RuntimeError(
            f"Expected 40-char hex commit SHA for {label}, got {type(value).__name__}"
        )
    normalized = value.strip().lower()
    if not _COMMIT_SHA_RE.fullmatch(normalized):
        raise RuntimeError(f"Expected full 40-char hex commit SHA for {label}, got {value!r}")
    return normalized


def _require_sha256_hex(value: Any, label: str) -> str:
    if not isinstance(value, str):
        raise RuntimeError(f"Expected 64-char hex SHA-256 for {label}, got {type(value).__name__}")
    normalized = value.strip().lower()
    if not _SHA256_RE.fullmatch(normalized):
        raise RuntimeError(f"Expected 64-char hex SHA-256 for {label}, got {value!r}")
    return normalized


def _require_positive_int(value: Any, label: str) -> int:
    if type(value) is not int or value <= 0:
        raise RuntimeError(f"Expected positive integer for {label}, got {value!r}")
    return value


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().lower()


def _resolve_bundle_file(bundle_dir: Path, rel_name: Any, label: str) -> Path:
    if not isinstance(rel_name, str) or not rel_name.strip():
        raise RuntimeError(f"Missing non-empty relative path for {label}")
    rel = Path(rel_name)
    if rel.is_absolute():
        raise RuntimeError(f"Refusing absolute path for {label}: {rel_name!r}")
    base = bundle_dir.resolve()
    target = (base / rel).resolve()
    if not target.is_relative_to(base):
        raise RuntimeError(f"Refusing path outside candidate bundle for {label}: {rel_name!r}")
    if not target.is_file():
        raise RuntimeError(f"Missing file for {label}: {target}")
    return target


def _unpack_zip_safely(zip_path: Path, dest_dir: Path) -> None:
    dst = dest_dir.resolve()
    dst.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            member_target = (dst / info.filename).resolve()
            if not member_target.is_relative_to(dst):
                raise RuntimeError(f"Unsafe zip member path in {zip_path.name}: {info.filename}")
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise RuntimeError(f"Refusing symlink in {zip_path.name}: {info.filename}")
        zf.extractall(dst)


def _unpack_tar_zst_safely(archive_path: Path, dest_dir: Path) -> None:
    dst = dest_dir.resolve()
    dst.mkdir(parents=True, exist_ok=True)
    with zstd.open(archive_path, "rb") as stream:
        with tarfile.open(fileobj=stream, mode="r|") as tf:
            for member in tf:
                target = (dst / member.name).resolve()
                if not target.is_relative_to(dst):
                    raise RuntimeError(
                        f"Unsafe tar member path in {archive_path.name}: {member.name}"
                    )
                tf.extract(member, dst, filter="data")


def _assert_not_in_workspace(path: Path, label: str) -> None:
    workspace = os.environ.get("GITHUB_WORKSPACE", "").strip()
    if not workspace:
        return
    ws_path = Path(workspace).resolve()
    resolved = path.resolve()
    if resolved.is_relative_to(ws_path):
        raise RuntimeError(f"{label} must not live inside source checkout {ws_path}: {resolved}")


def prepare_and_verify_candidate_bundle(
    *,
    bundle_dir: Path,
    runtime_out: Path,
    web_out: Path,
    expected_agent_sha: str,
    expected_web_sha: str,
    artifact_ref: str,
    verification_out: Path | None = None,
    github_env: Path | None = None,
) -> dict[str, Any]:
    """Verify schema-1 ``artifact-manifest.json``, hashes/sizes/pins, and unpack runtime + Web."""
    want_agent_sha = _require_commit_sha(expected_agent_sha, "expected_agent_sha")
    want_web_sha = _require_commit_sha(expected_web_sha, "expected_web_sha")

    bundle_base = bundle_dir.resolve()
    manifest_path = bundle_base / "artifact-manifest.json"
    if not manifest_path.is_file():
        candidates = [p for p in bundle_base.rglob("artifact-manifest.json") if p.is_file()]
        if len(candidates) != 1:
            raise RuntimeError(
                f"Expected exactly one artifact-manifest.json in candidate bundle {bundle_base}, "
                f"found {len(candidates)}: {[str(p) for p in candidates]}"
            )
        manifest_path = candidates[0].resolve()
    manifest_root = manifest_path.parent.resolve()
    manifest = _require_mapping(
        json.loads(manifest_path.read_text(encoding="utf-8")), "artifact-manifest.json"
    )

    has_schema = "schema" in manifest
    has_schema_version = "schema_version" in manifest
    if not has_schema and not has_schema_version:
        raise RuntimeError("artifact-manifest.json missing schema field (expected schema 1)")
    if has_schema and (type(manifest["schema"]) is not int or manifest["schema"] != 1):
        raise RuntimeError(
            f"Unsupported artifact-manifest.json schema: {manifest['schema']!r} (expected 1)"
        )
    if has_schema_version and (
        type(manifest["schema_version"]) is not int or manifest["schema_version"] != 1
    ):
        raise RuntimeError(
            f"Unsupported artifact-manifest.json schema_version: "
            f"{manifest['schema_version']!r} (expected 1)"
        )

    pins = _require_mapping(manifest.get("pins"), "artifact-manifest.json:pins")
    agent_pin = _require_mapping(pins.get("clio_agent"), "artifact-manifest.json:pins.clio_agent")
    web_pin = _require_mapping(pins.get("gact_tui"), "artifact-manifest.json:pins.gact_tui")
    actual_agent_sha = _require_commit_sha(
        agent_pin.get("commit"), "artifact-manifest.json:pins.clio_agent.commit"
    )
    actual_web_sha = _require_commit_sha(
        web_pin.get("commit"), "artifact-manifest.json:pins.gact_tui.commit"
    )
    if actual_agent_sha != want_agent_sha:
        raise RuntimeError(
            "Product clio_agent pin mismatch: "
            f"manifest pins.clio_agent.commit={actual_agent_sha} != expected={want_agent_sha}"
        )
    if actual_web_sha != want_web_sha:
        raise RuntimeError(
            "Web gact_tui pin mismatch: "
            f"manifest pins.gact_tui.commit={actual_web_sha} != expected={want_web_sha}"
        )

    artifacts = _require_mapping(manifest.get("artifacts"), "artifact-manifest.json:artifacts")
    rt_entry = _require_mapping(
        artifacts.get("runtime_archive"), "artifact-manifest.json:artifacts.runtime_archive"
    )
    web_entry = _require_mapping(
        artifacts.get("web_dist"), "artifact-manifest.json:artifacts.web_dist"
    )
    pack_entry = _require_mapping(
        artifacts.get("pack_manifest"), "artifact-manifest.json:artifacts.pack_manifest"
    )

    rt_path = _resolve_bundle_file(
        manifest_root, rt_entry.get("file"), "artifacts.runtime_archive.file"
    )
    if not rt_path.name.endswith(".tar.zst"):
        raise RuntimeError(f"Expected .tar.zst runtime archive, got {rt_path.name!r}")
    rt_expected_sha = _require_sha256_hex(
        rt_entry.get("sha256"), "artifacts.runtime_archive.sha256"
    )
    rt_expected_size = _require_positive_int(
        rt_entry.get("size_bytes"), "artifacts.runtime_archive.size_bytes"
    )
    rt_actual_size = rt_path.stat().st_size
    if rt_actual_size != rt_expected_size:
        raise RuntimeError(
            f"runtime_archive size mismatch for {rt_path.name}: "
            f"actual={rt_actual_size} expected={rt_expected_size}"
        )
    rt_actual_sha = _sha256_file(rt_path)
    if rt_actual_sha != rt_expected_sha:
        raise RuntimeError(
            f"runtime_archive SHA-256 mismatch for {rt_path.name}: "
            f"actual={rt_actual_sha} expected={rt_expected_sha}"
        )

    web_zip_path = _resolve_bundle_file(
        manifest_root, web_entry.get("file"), "artifacts.web_dist.file"
    )
    if not web_zip_path.name.endswith(".zip"):
        raise RuntimeError(f"Expected .zip Web bundle, got {web_zip_path.name!r}")
    web_expected_sha = _require_sha256_hex(web_entry.get("sha256"), "artifacts.web_dist.sha256")
    web_expected_size = _require_positive_int(
        web_entry.get("size_bytes"), "artifacts.web_dist.size_bytes"
    )
    web_actual_size = web_zip_path.stat().st_size
    if web_actual_size != web_expected_size:
        raise RuntimeError(
            f"web_dist size mismatch for {web_zip_path.name}: "
            f"actual={web_actual_size} expected={web_expected_size}"
        )
    web_actual_sha = _sha256_file(web_zip_path)
    if web_actual_sha != web_expected_sha:
        raise RuntimeError(
            f"web_dist SHA-256 mismatch for {web_zip_path.name}: "
            f"actual={web_actual_sha} expected={web_expected_sha}"
        )

    pack_path = _resolve_bundle_file(
        manifest_root, pack_entry.get("file"), "artifacts.pack_manifest.file"
    )
    pack_expected_sha = _require_sha256_hex(
        pack_entry.get("sha256"), "artifacts.pack_manifest.sha256"
    )
    pack_actual_size = pack_path.stat().st_size
    if "size_bytes" in pack_entry and pack_entry["size_bytes"] is not None:
        pack_expected_size = _require_positive_int(
            pack_entry["size_bytes"], "artifacts.pack_manifest.size_bytes"
        )
        if pack_actual_size != pack_expected_size:
            raise RuntimeError(
                f"pack_manifest size mismatch for {pack_path.name}: "
                f"actual={pack_actual_size} expected={pack_expected_size}"
            )
    pack_actual_sha = _sha256_file(pack_path)
    if pack_actual_sha != pack_expected_sha:
        raise RuntimeError(
            f"pack_manifest SHA-256 mismatch for {pack_path.name}: "
            f"actual={pack_actual_sha} expected={pack_expected_sha}"
        )
    manifest_pack_content = _require_mapping(
        pack_entry.get("content"), "artifacts.pack_manifest.content"
    )
    disk_pack = _require_mapping(json.loads(pack_path.read_text(encoding="utf-8")), pack_path.name)
    if disk_pack != manifest_pack_content:
        raise RuntimeError(
            f"pack_manifest content mismatch between {pack_path.name} and artifact-manifest.json"
        )
    if type(disk_pack.get("schema")) is not int or disk_pack.get("schema") != 1:
        raise RuntimeError(
            f"Unsupported pack manifest schema in {pack_path.name}: {disk_pack.get('schema')!r}"
        )
    pack_asset = disk_pack.get("asset")
    if not isinstance(pack_asset, str) or not pack_asset.strip():
        raise RuntimeError(f"Missing non-empty pack.asset in {pack_path.name}")
    if pack_asset != rt_path.name:
        raise RuntimeError(
            f"runtime archive filename {rt_path.name!r} does not match pack.asset {pack_asset!r}"
        )
    pack_rt_sha = _require_sha256_hex(disk_pack.get("sha256"), f"{pack_path.name}:sha256")
    if pack_rt_sha != rt_actual_sha:
        raise RuntimeError(
            f"runtime archive SHA-256 mismatch vs {pack_path.name}: "
            f"actual={rt_actual_sha} pack={pack_rt_sha}"
        )
    pack_rt_bytes = _require_positive_int(
        disk_pack.get("archive_bytes"), f"{pack_path.name}:archive_bytes"
    )
    if pack_rt_bytes != rt_actual_size:
        raise RuntimeError(
            f"runtime archive size mismatch vs {pack_path.name}: "
            f"actual={rt_actual_size} pack={pack_rt_bytes}"
        )

    # Unpack shipped Web ZIP and verify web-dist/index.html.
    _unpack_zip_safely(web_zip_path, web_out)
    web_dir = (web_out.resolve() / "web-dist").resolve()
    web_index = web_dir / "index.html"
    if not web_index.is_file():
        raise RuntimeError(
            f"Shipped Web ZIP {web_zip_path.name} missing required web-dist/index.html at {web_index}"
        )
    _assert_not_in_workspace(web_dir, "CLIO_WEB_DIR")

    # Unpack shipped runtime .tar.zst and verify bundled python\python.exe + runtime.json.
    _unpack_tar_zst_safely(rt_path, runtime_out)
    runtime_py_candidates = [
        p
        for p in runtime_out.resolve().rglob("python.exe")
        if p.is_file() and p.parent.name.lower() == "python"
    ]
    if not runtime_py_candidates:
        raise RuntimeError(f"Could not locate python\\python.exe in unpacked runtime {runtime_out}")
    runtime_python = runtime_py_candidates[0].resolve()
    runtime_root = runtime_python.parent.parent.resolve()
    if not (runtime_root / "runtime.json").is_file():
        raise RuntimeError(f"Missing runtime.json in unpacked runtime root {runtime_root}")
    _assert_not_in_workspace(runtime_root, "CLIO_RUNTIME_ROOT")

    # Verify harness venv cannot import clio_agent and bundled runtime imports strictly from itself.
    if importlib.util.find_spec("clio_agent") is not None:
        raise RuntimeError("Harness venv must not have clio_agent installed")
    runtime_probe = _probe_bundled_runtime(runtime_python, runtime_root)
    _assert_not_in_workspace(Path(runtime_probe["clio_agent_file"]), "Bundled clio_agent")

    verification: dict[str, Any] = {
        "schema": 1,
        "artifact_ref": artifact_ref,
        "pins": {
            "clio_agent": {
                "commit": actual_agent_sha,
                "expected": want_agent_sha,
                "verified": True,
            },
            "gact_tui": {"commit": actual_web_sha, "expected": want_web_sha, "verified": True},
        },
        "artifacts": {
            "runtime_archive": {
                "file": rt_entry["file"],
                "sha256": rt_actual_sha,
                "size_bytes": rt_actual_size,
                "pack_asset": pack_asset,
                "verified": True,
            },
            "pack_manifest": {
                "file": pack_entry["file"],
                "sha256": pack_actual_sha,
                "size_bytes": pack_actual_size,
                "content_matches_disk": True,
                "verified": True,
            },
            "web_dist": {
                "file": web_entry["file"],
                "sha256": web_actual_sha,
                "size_bytes": web_actual_size,
                "index_html": str(web_index),
                "verified": True,
            },
        },
        "runtime_root": str(runtime_root),
        "runtime_python": str(runtime_python),
        "web_dir": str(web_dir),
        "runtime_probe": runtime_probe,
    }

    if verification_out is not None:
        verification_out.parent.mkdir(parents=True, exist_ok=True)
        verification_out.write_text(json.dumps(verification, indent=2), encoding="utf-8")

    if github_env is not None:
        env_lines = [
            f"CLIO_RUNTIME_PYTHON={runtime_python}",
            f"CLIO_RUNTIME_ROOT={runtime_root}",
            f"CLIO_RUNTIME_PACK_JSON={pack_path}",
            f"CLIO_WEB_DIR={web_dir}",
            f"CANDIDATE_ARTIFACT_REF={artifact_ref}",
            f"EXPECTED_AGENT_SHA={want_agent_sha}",
            f"EXPECTED_WEB_SHA={want_web_sha}",
        ]
        if verification_out is not None:
            env_lines.append(f"CLIO_BUNDLE_VERIFICATION_JSON={verification_out.resolve()}")
        with github_env.open("a", encoding="utf-8") as fh:
            for line in env_lines:
                fh.write(line + "\n")

    print(
        "Verified single candidate bundle: "
        f"agent={actual_agent_sha} web={actual_web_sha} "
        f"runtime={rt_path.name} ({rt_actual_size} bytes) "
        f"web_dist={web_zip_path.name} ({web_actual_size} bytes)"
    )
    return verification


def wait_for(predicate: Callable[[], Any], timeout: float, what: str, step: float = 0.5) -> Any:
    """Poll ``predicate`` until it returns a truthy value; raise TimeoutError naming ``what``."""
    deadline = time.monotonic() + timeout
    while True:
        value = predicate()
        if value:
            return value
        if time.monotonic() > deadline:
            raise TimeoutError(f"timed out after {timeout:.0f}s waiting for {what}")
        time.sleep(step)


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _free_core_port_block(span: int = 5) -> int:
    """Five adjacent free ports below the ephemeral range for a private clio-core."""
    floor, ceiling = 20_000, 32_000
    for _ in range(400):
        base = floor + secrets.randbelow(ceiling - floor - span)
        with ExitStack() as probes:
            try:
                for offset in range(span):
                    probes.enter_context(socket.socket()).bind(("0.0.0.0", base + offset))  # noqa: S104
            except OSError:
                continue
            return base
    raise RuntimeError("no free five-port block for the private clio-core")


def _probe_bundled_runtime(runtime_python: Path, runtime_root: Path) -> dict[str, Any]:
    """Verify ``python\\python.exe -I -B`` resolves ``clio_agent`` inside ``runtime_root``."""
    probe_code = (
        "import clio_agent, json, pathlib, sys; "
        "print(json.dumps({"
        "'clio_agent_file': str(pathlib.Path(clio_agent.__file__).resolve()), "
        "'clio_agent_version': str(getattr(clio_agent, '__version__', '')), "
        "'sys_executable': str(pathlib.Path(sys.executable).resolve()), "
        "'sys_prefix': str(pathlib.Path(sys.prefix).resolve())"
        "}))"
    )
    clean_env = {k: v for k, v in os.environ.items() if k.upper() != "PYTHONPATH"}
    proc = subprocess.run(  # noqa: S603 - fixed argv
        [str(runtime_python), "-I", "-B", "-c", probe_code],
        cwd=str(runtime_root),
        env=clean_env,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    info = json.loads(proc.stdout.strip())
    resolved_root = runtime_root.resolve()
    resolved_agent = Path(info["clio_agent_file"]).resolve()
    resolved_exe = Path(info["sys_executable"]).resolve()
    if not resolved_agent.is_relative_to(resolved_root):
        raise RuntimeError(
            f"Expected bundled clio_agent under {resolved_root}, got {resolved_agent}"
        )
    if resolved_exe != runtime_python.resolve():
        raise RuntimeError(
            f"Expected bundled python {runtime_python.resolve()}, got {resolved_exe}"
        )
    return info


class BundledClioServer:
    """One CLIO server launched exclusively from the unpacked bundled Python runtime."""

    def __init__(
        self,
        root: Path,
        *,
        runtime_python: Path,
        workspace: Path,
        extra_env: dict[str, str] | None = None,
    ) -> None:
        self.root = root
        self.runtime_python = runtime_python
        self.workspace = workspace
        self.extra_env = dict(extra_env or {})
        self.home = root / "home"
        self.runtime = root / "runtime"
        for folder in (self.home, self.runtime, self.workspace):
            folder.mkdir(parents=True, exist_ok=True)
        self.port = _free_port()
        self.token = secrets.token_urlsafe(24)
        self.core_port = _free_core_port_block()
        self.process: subprocess.Popen[bytes] | None = None
        self.starts = 0
        self._known: dict[int, float] = {}

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def env(self) -> dict[str, str]:
        base = {k: v for k, v in os.environ.items() if k.upper() != "PYTHONPATH"}
        return {
            **base,
            "CLIO_AGENT_HOME": str(self.home),
            "CLIO_RUNTIME_STATE_DIR": str(self.runtime),
            "CLIO_CORE_PORT": str(self.core_port),
            "CLIO_ARC_CTE_FILE_CAPACITY": "256MB",
            "CLIO_DEFAULT_WORKSPACE": str(self.workspace),
            "CLIO_AUTH_TOKEN": self.token,
            "CLIO_SERVE_MANAGED": "1",
            "PYTHONUNBUFFERED": "1",
            **self.extra_env,
        }

    def log_path(self) -> Path:
        return self.root / f"server-{self.starts:02d}.log"

    def log_tail(self, chars: int = 6000) -> str:
        try:
            text = self.log_path().read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        rows = [row for row in text.splitlines() if "/v1/health" not in row]
        return "\n".join(rows)[-chars:]

    def start(self) -> None:
        assert self.process is None, "already running"
        self.starts += 1
        with self.log_path().open("wb") as log:
            process = subprocess.Popen(  # noqa: S603 - fixed argv
                [
                    str(self.runtime_python),
                    "-I",
                    "-B",
                    "-m",
                    "clio_agent.ui.cli",
                    "serve",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(self.port),
                ],
                cwd=self.workspace,
                env=self.env(),
                stdout=log,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
                start_new_session=os.name != "nt",
            )
        self.process = process
        self._remember(process.pid)
        deadline = time.monotonic() + READY_TIMEOUT_S
        boot: Any = None
        setup: Any = None
        last_error = ""
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError(
                    f"CLIO exited with {process.returncode} before it was ready:\n"
                    + self.log_tail()
                )
            try:
                response = httpx.get(self.url + "/v1/health", headers=self._headers(), timeout=5.0)
                body = response.json()
            except (httpx.HTTPError, ValueError) as exc:
                last_error = repr(exc)
                time.sleep(0.5)
                continue
            if not isinstance(body, dict):
                last_error = f"HTTP {response.status_code}: {str(body)[:300]}"
                time.sleep(0.5)
                continue
            if body.get("readiness") == "failed":
                failure = body.get("failure") or body.get("startup_failure")
                raise RuntimeError(
                    f"CLIO startup failed: {json.dumps(failure, default=str)}\n" + self.log_tail()
                )
            boot = body.get("boot") or {}
            setup = next(
                (r for r in body.get("integrations") or [] if r.get("name") == MARKETPLACE_ROW),
                None,
            )
            syncing = setup is not None and setup.get("reason") == "default_marketplace_syncing"
            if "task_runtime_ready" in (boot.get("marks") or {}) and not syncing:
                if setup is not None and setup.get("status") != "ready":
                    raise RuntimeError(
                        "CLIO skills/tools setup failed: "
                        f"{setup.get('summary')} (reason {setup.get('reason')})\n"
                        f"{setup.get('detail')}\n{self.log_tail()}"
                    )
                self._remember_tree()
                return
            time.sleep(0.5)
        raise TimeoutError(
            f"CLIO was not ready within {READY_TIMEOUT_S:.0f}s\n"
            f"last_error={last_error}\nsetup={json.dumps(setup, default=str)}\n"
            f"boot={json.dumps(boot, default=str)[-2000:]}\n{self.log_tail()}"
        )

    def stop(self) -> None:
        if self.process is None:
            return
        self._remember_tree()
        with contextlib.suppress(httpx.HTTPError):
            httpx.post(self.url + "/v1/server/shutdown", headers=self._headers(), timeout=10.0)
        try:
            self.process.wait(timeout=90)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.process = None
        self._end_leftovers(grace_s=30.0)

    def close(self) -> None:
        if self.process is not None:
            self.stop()
        self._end_leftovers(grace_s=0.0)

    def core_pid(self) -> int | None:
        try:
            return int((self.runtime / "clio-runtime.pid").read_text(encoding="utf-8").split()[0])
        except (OSError, ValueError, IndexError):
            return None

    def _remember(self, pid: int) -> None:
        with contextlib.suppress(psutil.Error):
            self._known[pid] = psutil.Process(pid).create_time()

    def _remember_tree(self) -> None:
        server = self.process.pid if self.process is not None else None
        for pid in (server, self.core_pid()):
            if not pid:
                continue
            self._remember(pid)
            with contextlib.suppress(psutil.Error):
                for child in psutil.Process(pid).children(recursive=True):
                    self._remember(child.pid)

    def _end_leftovers(self, grace_s: float) -> None:
        alive: list[psutil.Process] = []
        for pid, created in list(self._known.items()):
            with contextlib.suppress(psutil.Error):
                process = psutil.Process(pid)
                if abs(process.create_time() - created) < 0.01 and process.is_running():
                    alive.append(process)
        if grace_s and alive:
            _, alive = psutil.wait_procs(alive, timeout=grace_s)
        for process in alive:
            with contextlib.suppress(psutil.Error):
                process.kill()
        psutil.wait_procs(alive, timeout=15)
        self._known = {}


class SyntheticOpenAIServer:
    """Loopback OpenAI-compatible model server supporting 429 errors and SSE replies."""

    def __init__(
        self,
        *,
        name: str,
        model_id: str,
        mode: str = "ok",
        error_status: int = 429,
        error_message: str = PROVIDER_A_QUOTA_TEXT,
    ) -> None:
        self.name = name
        self.model_id = model_id
        self.mode = mode
        self.error_status = error_status
        self.error_message = error_message
        self.lock = threading.Lock()
        self.chat_requests: list[dict[str, Any]] = []
        self.model_probes: int = 0
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: object) -> None:
                return

            def _send_json(
                self,
                status: int,
                payload: dict[str, Any],
                extra_headers: dict[str, str] | None = None,
            ) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                for k, v in (extra_headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                path = urlsplit(self.path).path
                if path in {"/v1/models", "/models", "/api/v0/models"}:
                    with owner.lock:
                        owner.model_probes += 1
                    item = {
                        "id": owner.model_id,
                        "object": "model",
                        "owned_by": owner.name,
                        "max_context_length": 131072,
                        "context_length": 131072,
                        "state": "loaded",
                        "type": "llm",
                    }
                    self._send_json(200, {"object": "list", "data": [item]})
                    return
                if path == "/health":
                    self._send_json(200, {"status": "ok", "provider": owner.name})
                    return
                self._send_json(404, {"error": {"message": f"unknown path: {path}"}})

            def do_POST(self) -> None:
                path = urlsplit(self.path).path
                length = int(self.headers.get("Content-Length") or "0")
                raw = self.rfile.read(length) if length else b"{}"
                try:
                    req = json.loads(raw.decode("utf-8"))
                except ValueError:
                    req = {}
                if not path.endswith("/chat/completions"):
                    self._send_json(404, {"error": {"message": f"unknown path: {path}"}})
                    return

                raw_messages = req.get("messages")
                messages: list[Any] = raw_messages if isinstance(raw_messages, list) else []
                user_texts: list[str] = []
                assistant_texts: list[str] = []
                for msg in messages:
                    if not isinstance(msg, dict):
                        continue
                    role = msg.get("role")
                    content = msg.get("content")
                    if isinstance(content, list):
                        text = "".join(
                            str(p.get("text", ""))
                            for p in content
                            if isinstance(p, dict) and p.get("type") == "text"
                        )
                    else:
                        text = str(content or "")
                    if role == "user":
                        user_texts.append(text)
                    elif role == "assistant":
                        assistant_texts.append(text)

                entry = {
                    "ts": time.time(),
                    "path": path,
                    "model": req.get("model"),
                    "stream": bool(req.get("stream", False)),
                    "user_count": len(user_texts),
                    "user_texts": user_texts,
                    "assistant_count": len(assistant_texts),
                    "assistant_texts": assistant_texts,
                }
                with owner.lock:
                    owner.chat_requests.append(entry)
                    mode = owner.mode
                    err_status = owner.error_status
                    err_message = owner.error_message
                    call_num = len(owner.chat_requests)

                if mode == "error":
                    self._send_json(
                        err_status,
                        {
                            "error": {
                                "message": err_message,
                                "type": "rate_limit_error",
                                "code": "rate_limit_exceeded",
                            }
                        },
                        extra_headers={"Retry-After": "0"},
                    )
                    return

                latest_user = user_texts[-1].strip() if user_texts else "(empty)"
                reply_text = (
                    f"Healthy reply from {owner.name}/{owner.model_id} "
                    f"(call #{call_num}, prior_users={len(user_texts)}): "
                    f"acknowledged '{latest_user[:80]}'."
                )
                req_model = str(req.get("model") or owner.model_id)
                completion_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"
                created = int(time.time())

                if req.get("stream"):
                    chunks = [
                        {
                            "id": completion_id,
                            "object": "chat.completion.chunk",
                            "created": created,
                            "model": req_model,
                            "choices": [
                                {
                                    "index": 0,
                                    "delta": {"role": "assistant", "content": reply_text},
                                    "finish_reason": None,
                                }
                            ],
                        },
                        {
                            "id": completion_id,
                            "object": "chat.completion.chunk",
                            "created": created,
                            "model": req_model,
                            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                            "usage": {
                                "prompt_tokens": 32,
                                "completion_tokens": 16,
                                "total_tokens": 48,
                            },
                        },
                    ]
                    payload = (
                        "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                else:
                    self._send_json(
                        200,
                        {
                            "id": completion_id,
                            "object": "chat.completion",
                            "created": created,
                            "model": req_model,
                            "choices": [
                                {
                                    "index": 0,
                                    "message": {"role": "assistant", "content": reply_text},
                                    "finish_reason": "stop",
                                }
                            ],
                            "usage": {
                                "prompt_tokens": 32,
                                "completion_tokens": 16,
                                "total_tokens": 48,
                            },
                        },
                    )

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def chat_count(self) -> int:
        with self.lock:
            return len(self.chat_requests)

    def snapshot_requests(self) -> list[dict[str, Any]]:
        with self.lock:
            return list(self.chat_requests)

    def set_error_message(self, message: str) -> None:
        with self.lock:
            self.error_message = message

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def _api(clio: BundledClioServer, method: str, path: str, **kwargs: Any) -> httpx.Response:
    headers = {"Authorization": f"Bearer {clio.token}", **V3_HEADERS}
    extra = kwargs.pop("headers", None)
    if extra:
        headers.update(extra)
    return httpx.request(method, f"{clio.url}{path}", headers=headers, timeout=30.0, **kwargs)


def _create_session(clio: BundledClioServer, workspace_id: str, title: str) -> str:
    resp = _api(
        clio,
        "POST",
        "/v1/sessions",
        json={"workspace_id": workspace_id, "title": title},
    )
    resp.raise_for_status()
    return str(resp.json()["id"])


def _get_session(clio: BundledClioServer, sid: str) -> dict[str, Any]:
    resp = _api(clio, "GET", f"/v1/sessions/{sid}")
    resp.raise_for_status()
    return resp.json()


def _get_messages(clio: BundledClioServer, sid: str) -> list[dict[str, Any]]:
    resp = _api(clio, "GET", f"/v1/sessions/{sid}/messages")
    resp.raise_for_status()
    data = resp.json()
    return data.get("messages", []) if isinstance(data, dict) else list(data)


def _session_summary(sess: dict[str, Any]) -> dict[str, Any]:
    return {
        "state": sess.get("state"),
        "provider_id": sess.get("provider_id"),
        "model_id": sess.get("model_id"),
    }


def _wait_assistant_count(
    clio: BundledClioServer, sid: str, expected_assistants: int, timeout: float = 45.0
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    def _ready() -> tuple[dict[str, Any], list[dict[str, Any]]] | None:
        sess = _get_session(clio, sid)
        msgs = _get_messages(clio, sid)
        assistants = [m for m in msgs if m.get("role") == "assistant"]
        if len(assistants) >= expected_assistants and sess.get("state") not in {
            "running",
            "stopping",
        }:
            return sess, msgs
        return None

    return wait_for(_ready, timeout=timeout, what=f"{expected_assistants} assistant(s) on {sid}")


def _msg_summary(msg: dict[str, Any]) -> dict[str, Any]:
    blocks = msg.get("blocks") or msg.get("parts") or []
    text = "".join(
        str(p.get("text", "")) for p in blocks if isinstance(p, dict) and p.get("type") == "text"
    )
    meta = msg.get("metadata") or {}
    return {
        "id": msg.get("id"),
        "role": msg.get("role"),
        "stop_reason": msg.get("stop_reason"),
        "text": text[:300],
        "model": msg.get("model"),
        "error_info": msg.get("error_info"),
        "effective_model": meta.get("effective_model"),
        "model_selection_source": meta.get("model_selection_source"),
        "retry_attempt_id": meta.get("retry_attempt_id"),
    }


def _open_web_session(page: Page, clio: BundledClioServer, workspace_id: str, sid: str) -> None:
    target = f"{clio.url}/workspaces/{workspace_id}/sessions/{sid}"
    page.goto(target, wait_until="domcontentloaded", timeout=30_000)
    endpoint = page.locator("#endpoint")
    transcript = page.locator('[data-slot="session-transcript"]')
    endpoint.or_(transcript).first.wait_for(timeout=45_000)
    if endpoint.is_visible():
        endpoint.fill(clio.url)
        if page.locator("#service-name").is_visible():
            page.locator("#service-name").fill("CLIO")
        page.get_by_role("button", name="Connect", exact=True).click()
        endpoint.wait_for(state="hidden", timeout=20_000)
        page.goto(target, wait_until="domcontentloaded", timeout=30_000)
        transcript.wait_for(timeout=30_000)
    page.wait_for_timeout(1200)


def _select_composer_model(page: Page, provider_label: str, target_model_id: str) -> bool:
    picker = page.locator('[data-tour="model-picker"]').first
    picker.wait_for(state="visible", timeout=15_000)
    picker.click()
    page.wait_for_timeout(600)
    provider_row = page.get_by_text(provider_label, exact=False).first
    if provider_row.count() > 0:
        provider_row.wait_for(state="visible", timeout=10_000)
        provider_row.click()
        page.wait_for_timeout(500)
    option = page.get_by_text(target_model_id, exact=False).first
    if option.count() == 0:
        page.keyboard.press("Escape")
        return False
    option.wait_for(state="visible", timeout=10_000)
    option.click()
    shield = page.locator('[data-slot="modal-shield"]')
    if shield.count() > 0:
        shield.first.wait_for(state="hidden", timeout=10_000)
    page.wait_for_timeout(500)
    return True


def _collect_ui_alerts(page: Page) -> dict[str, Any]:
    return page.evaluate(
        """() => {
          const alerts = Array.from(document.querySelectorAll('[role="alert"]')).map(el => ({
            slot: el.getAttribute('data-slot') || '',
            inTranscript: Boolean(el.closest('[data-slot="session-transcript"]')),
            text: (el.innerText || '').trim(),
          }));
          const replyErrorBlocks = Array.from(
            document.querySelectorAll('[data-slot="session-transcript"] [data-slot="reply-error"]')
          ).map(el => {
            const titleEl = el.querySelector('[role="alert"]');
            const reasonEl = el.querySelector('[data-slot="reply-error-reason"]');
            const collapsibleEl = el.querySelector('[data-slot="collapsible"]');
            const preEl = collapsibleEl ? collapsibleEl.querySelector('pre') : null;
            const reasonVisible = Boolean(
              reasonEl &&
                reasonEl.offsetParent !== null &&
                getComputedStyle(reasonEl).display !== 'none'
            );
            const preVisible = Boolean(
              preEl &&
                preEl.offsetParent !== null &&
                getComputedStyle(preEl).display !== 'none'
            );
            return {
              title: (titleEl?.innerText || '').trim(),
              reason: (reasonEl?.innerText || '').trim(),
              reasonVisible,
              hasTechnicalDetails: Boolean(collapsibleEl),
              technicalDetailsState: collapsibleEl?.getAttribute('data-state') || '',
              technicalDetailsVisible:
                preVisible || collapsibleEl?.getAttribute('data-state') === 'open',
            };
          });
          const replyErrors = alerts
            .filter(a => a.inTranscript)
            .map(a => a.text);
          const composerModel = (document.querySelector('[data-tour="model-picker"]')?.innerText || '').trim();
          const bodyText = (document.body.innerText || '');
          return {
            alerts,
            replyErrors,
            replyErrorBlocks,
            composerModel,
            hasTraceback: bodyText.includes('Traceback') || bodyText.includes('ExceptionGroup'),
          };
        }"""
    )


def _msg_text(msg: dict[str, Any]) -> str:
    blocks = msg.get("blocks") or msg.get("parts") or []
    return "".join(
        str(p.get("text", "")) for p in blocks if isinstance(p, dict) and p.get("type") == "text"
    )


def _error_history_preserved(
    msgs: list[dict[str, Any]],
    original_failed_id: Any,
    expected_error_text: str = PROVIDER_A_QUOTA_TEXT,
) -> dict[str, Any]:
    """Verify original Turn 1 error is preserved once and never reissued on later turns."""
    assistants = [m for m in msgs if m.get("role") == "assistant"]
    error_assistants = [
        m for m in assistants if m.get("stop_reason") == "error" or m.get("error_info") is not None
    ]
    original_ok = (
        len(assistants) >= 2
        and len(error_assistants) == 1
        and error_assistants[0].get("id") == original_failed_id
        and assistants[0].get("id") == original_failed_id
        and expected_error_text
        in str((error_assistants[0].get("error_info") or {}).get("message", ""))
    )
    later = assistants[1:]
    no_reissued_error = bool(later) and all(
        m.get("stop_reason") == "end_turn"
        and m.get("error_info") is None
        and expected_error_text not in _msg_text(m)
        and PROVIDER_A_REASON_PHRASE not in _msg_text(m)
        for m in later
    )
    return {
        "passed": original_ok and no_reissued_error,
        "original_error_preserved": original_ok,
        "no_reissued_error": no_reissued_error,
        "assistant_count": len(assistants),
        "error_assistant_ids": [m.get("id") for m in error_assistants],
    }


def _ui_has_only_original_error(ui: dict[str, Any]) -> bool:
    """Provider-recovery UI guard: exactly one transcript alert, no crash, no stale popup."""
    reply_errors = ui.get("replyErrors") or []
    reply_blocks = ui.get("replyErrorBlocks") or []
    alerts = ui.get("alerts") or []
    return (
        len(reply_errors) == 1
        and len(reply_blocks) == 1
        and not ui.get("hasTraceback")
        and not any(
            not a.get("inTranscript")
            and (
                PROVIDER_A_REASON_PHRASE in str(a.get("text", ""))
                or PROVIDER_A_RESET_TIME in str(a.get("text", ""))
            )
            for a in alerts
        )
    )


def _audit_inline_reply_error(
    ui: dict[str, Any],
    *,
    expected_inline: str,
    expected_reason_phrase: str = PROVIDER_A_REASON_PHRASE,
    expected_reset_time: str = PROVIDER_A_RESET_TIME,
    forbidden_inline_fragments: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Enforce safe inline provider wording with Technical details closed and zero duplicates."""
    reply_blocks = ui.get("replyErrorBlocks") or []
    reply_errors = ui.get("replyErrors") or []
    alerts = ui.get("alerts") or []
    non_transcript_quota_alerts = [
        str(a.get("text", ""))
        for a in alerts
        if not a.get("inTranscript")
        and (
            expected_reason_phrase in str(a.get("text", ""))
            or expected_reset_time in str(a.get("text", ""))
        )
    ]
    single_block = len(reply_blocks) == 1
    single_transcript_alert = len(reply_errors) == 1
    no_duplicate_alerts = (
        single_block
        and single_transcript_alert
        and not non_transcript_quota_alerts
        and not ui.get("hasTraceback")
    )
    block = reply_blocks[0] if single_block else {}
    observed_reason = str(block.get("reason", "")).strip()
    reason_visible = bool(block.get("reasonVisible"))
    details_closed = (
        bool(block.get("hasTechnicalDetails"))
        and block.get("technicalDetailsState") == "closed"
        and not bool(block.get("technicalDetailsVisible"))
    )
    reason_not_generic = observed_reason.lower() not in _GENERIC_INLINE_REASONS
    reason_has_phrase = expected_reason_phrase in observed_reason
    reason_has_reset_time = expected_reset_time in observed_reason
    reason_matches_expected = observed_reason == expected_inline
    leaked_markers = [
        marker
        for marker in (*_TECHNICAL_INLINE_MARKERS, *forbidden_inline_fragments)
        if marker in observed_reason
    ]
    reason_no_technical_boilerplate = not leaked_markers
    passed = (
        no_duplicate_alerts
        and details_closed
        and reason_visible
        and reason_not_generic
        and reason_has_phrase
        and reason_has_reset_time
        and reason_matches_expected
        and reason_no_technical_boilerplate
    )
    return {
        "passed": passed,
        "expected_inline": expected_inline,
        "observed_reason": observed_reason,
        "observed_reason_length": len(observed_reason),
        "reason_visible": reason_visible,
        "details_closed": details_closed,
        "technical_details_state": block.get("technicalDetailsState", ""),
        "reply_error_count": len(reply_blocks),
        "transcript_alert_count": len(reply_errors),
        "non_transcript_quota_alerts": non_transcript_quota_alerts,
        "no_duplicate_alerts": no_duplicate_alerts,
        "reason_not_generic": reason_not_generic,
        "reason_has_phrase": reason_has_phrase,
        "reason_has_reset_time": reason_has_reset_time,
        "reason_matches_expected": reason_matches_expected,
        "reason_no_technical_boilerplate": reason_no_technical_boilerplate,
        "leaked_technical_markers": leaked_markers,
    }


def _inspect_technical_details(
    page: Page,
    shot_path: Path,
    *,
    required_fragments: tuple[str, ...],
) -> dict[str, Any]:
    """Expand Technical details, capture evidence, and collapse it back to closed."""
    tech_toggle = (
        page.locator('[data-slot="session-transcript"]')
        .get_by_text("Technical details", exact=False)
        .first
    )
    if tech_toggle.count() == 0:
        return {
            "passed": False,
            "toggle_found": False,
            "expanded_state": "",
            "reclosed_state": "",
            "missing_fragments": list(required_fragments),
        }
    tech_toggle.click()
    page.wait_for_timeout(400)
    ui_expanded = _collect_ui_alerts(page)
    expanded_text = page.locator('[data-slot="session-transcript"]').inner_text() or ""
    page.screenshot(path=str(shot_path), full_page=True)
    tech_toggle.click()
    page.wait_for_timeout(300)
    ui_reclosed = _collect_ui_alerts(page)
    expanded_blocks = ui_expanded.get("replyErrorBlocks") or []
    reclosed_blocks = ui_reclosed.get("replyErrorBlocks") or []
    expanded_state = (
        str(expanded_blocks[0].get("technicalDetailsState", "")) if expanded_blocks else ""
    )
    reclosed_state = (
        str(reclosed_blocks[0].get("technicalDetailsState", "")) if reclosed_blocks else ""
    )
    missing = [frag for frag in required_fragments if frag not in expanded_text]
    return {
        "passed": expanded_state == "open" and reclosed_state == "closed" and not missing,
        "toggle_found": True,
        "expanded_state": expanded_state,
        "reclosed_state": reclosed_state,
        "missing_fragments": missing,
    }


def run_proof() -> int:
    root, shots, evidence_path = _proof_paths()
    runtime_python = Path(os.environ["CLIO_RUNTIME_PYTHON"]).resolve()
    runtime_root = Path(os.environ["CLIO_RUNTIME_ROOT"]).resolve()
    web_dir_env = os.environ.get("CLIO_WEB_DIR", "").strip()
    if not web_dir_env:
        raise RuntimeError("CLIO_WEB_DIR must be set to the unpacked candidate web-dist directory")
    web_dir = Path(web_dir_env).resolve()
    if not (web_dir / "index.html").is_file():
        raise RuntimeError(f"CLIO_WEB_DIR missing index.html: {web_dir}")
    _assert_not_in_workspace(runtime_root, "CLIO_RUNTIME_ROOT")
    _assert_not_in_workspace(web_dir, "CLIO_WEB_DIR")

    runtime_probe = _probe_bundled_runtime(runtime_python, runtime_root)
    _assert_not_in_workspace(Path(runtime_probe["clio_agent_file"]), "Bundled clio_agent")
    pack_manifest_path = os.environ.get("CLIO_RUNTIME_PACK_JSON", "")
    pack_manifest: dict[str, Any] | None = None
    if pack_manifest_path and Path(pack_manifest_path).is_file():
        pack_manifest = json.loads(Path(pack_manifest_path).read_text(encoding="utf-8"))
    bundle_verification_path = os.environ.get("CLIO_BUNDLE_VERIFICATION_JSON", "")
    bundle_verification: dict[str, Any] | None = None
    if bundle_verification_path and Path(bundle_verification_path).is_file():
        bundle_verification = json.loads(Path(bundle_verification_path).read_text(encoding="utf-8"))

    evidence: dict[str, Any] = {
        "bundle_verification": bundle_verification,
        "runtime_probe": runtime_probe,
        "runtime_pack_manifest": pack_manifest,
        "candidate_artifact": os.environ.get("CANDIDATE_ARTIFACT_REF", ""),
        "proof_harness_sha": os.environ.get("PROOF_HARNESS_SHA", ""),
        "expected_agent_sha": os.environ.get("EXPECTED_AGENT_SHA", ""),
        "expected_web_sha": os.environ.get("EXPECTED_WEB_SHA", ""),
        "web_dir": str(web_dir),
        "provider_recovery_passed": False,
        "inline_wording_passed": False,
        "scenarios": {},
        "provider_recovery_defects": [],
        "inline_wording_defects": [],
        "defects_found": [],
    }
    provider_a = SyntheticOpenAIServer(
        name="synthetic-provider-a",
        model_id=PROVIDER_A_MODEL,
        mode="error",
        error_status=429,
        error_message=PROVIDER_A_QUOTA_TEXT,
    )
    provider_b = SyntheticOpenAIServer(
        name="synthetic-provider-b",
        model_id=PROVIDER_B_MODEL,
        mode="ok",
    )
    clio = BundledClioServer(
        root / "server",
        runtime_python=runtime_python,
        workspace=root / "workspace",
        extra_env={
            "CLIO_WEB_DIR": str(web_dir),
            "CLIO_LM_PROVIDER": "lm_studio",
            "CLIO_LM_API_BASE": provider_a.base_url,
            "CLIO_LM_MODEL": PROVIDER_A_MODEL,
            "CLIO_LM_TRANSIENT_RETRIES": "0",
        },
    )

    try:
        clio.start()

        # Register Provider B (llama_cpp) via POST /v1/providers/servers so it has live discovery evidence.
        reg = _api(
            clio,
            "POST",
            "/v1/providers/servers",
            json={
                "preset_id": "llama_cpp",
                "address": provider_b.base_url,
                "label": "Synthetic Healthy Provider B",
            },
        )
        evidence["provider_b_registration"] = {
            "status_code": reg.status_code,
            "body": reg.json()
            if reg.headers.get("content-type", "").startswith("application/json")
            else reg.text[:500],
        }
        reg.raise_for_status()

        # Refresh provider catalog so both lm_studio/rate-limited-a and llama_cpp/healthy-b appear in Web picker.
        refresh = _api(clio, "POST", "/v1/providers/models/refresh")
        evidence["catalog_refresh_status"] = refresh.status_code
        lm_info = _api(clio, "GET", "/v1/providers/lm").json()
        evidence["initial_active_lm"] = {
            "provider_id": lm_info.get("provider_id"),
            "model": lm_info.get("model"),
            "presets_with_models": [
                {"id": p.get("id"), "models": p.get("models")}
                for p in (lm_info.get("presets") or [])
                if p.get("id") in {"lm_studio", "llama_cpp"}
            ],
        }

        ws_resp = _api(clio, "GET", "/v1/workspaces")
        ws_resp.raise_for_status()
        ws_data = ws_resp.json()
        workspaces = ws_data.get("workspaces", ws_data) if isinstance(ws_data, dict) else ws_data
        workspace_id = str(workspaces[0]["id"])
        evidence["workspace_id"] = workspace_id

        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                channel="chrome",
                chromium_sandbox=True,
                args=[
                    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1"
                ],
            )
            context = browser.new_context(
                viewport={"width": 1366, "height": 900},
                locale="en-US",
                service_workers="block",
            )
            context.route(
                "**/*",
                lambda route: (
                    route.continue_()
                    if urlsplit(route.request.url).hostname in {"127.0.0.1", "localhost"}
                    else route.abort()
                ),
            )
            page = context.new_page()
            console_errors: list[str] = []
            page.on(
                "console",
                lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
            )

            # ================================================================
            # SCENARIO 1: Turn 1 HTTP 429 on Provider A -> switch composer to
            # Provider B -> send Turn 2 (+ Turn 3 persistence + reload)
            # ================================================================
            s1_id = _create_session(clio, workspace_id, "Issue 1529 Composer Switch")
            a_before_s1 = provider_a.chat_count()
            post_t1 = _api(
                clio,
                "POST",
                f"/v1/sessions/{s1_id}/messages",
                json={"text": "Scenario 1 Turn 1: trigger provider A rate limit"},
            )
            post_t1.raise_for_status()
            s1_after_t1, msgs_t1 = _wait_assistant_count(clio, s1_id, 1)
            a_after_t1 = provider_a.chat_count()

            _open_web_session(page, clio, workspace_id, s1_id)
            ui_t1 = _collect_ui_alerts(page)
            page.screenshot(path=str(shots / "s1-01-after-rate-limit.png"), full_page=True)
            s1_technical = _inspect_technical_details(
                page,
                shots / "s1-01b-technical-details.png",
                required_fragments=(PROVIDER_A_QUOTA_TEXT, "HTTP 429"),
            )

            picked_s1 = _select_composer_model(page, "llama.cpp server", PROVIDER_B_MODEL)
            page.screenshot(path=str(shots / "s1-02-picked-provider-b.png"), full_page=True)

            # Send Turn 2 from Web UI composer after picking Provider B
            editor = page.locator('[contenteditable="true"], textarea').first
            editor.click()
            editor.fill("Scenario 1 Turn 2: continue on healthy Provider B")
            editor.press("Enter")
            s1_after_t2, msgs_t2 = _wait_assistant_count(clio, s1_id, 2)
            page.wait_for_timeout(1200)
            ui_t2 = _collect_ui_alerts(page)
            page.screenshot(path=str(shots / "s1-03-after-turn2-provider-b.png"), full_page=True)
            a_after_t2 = provider_a.chat_count()

            # Reload page to verify no stale error banner/popup returns
            page.reload(wait_until="domcontentloaded", timeout=30_000)
            page.wait_for_selector('[data-slot="session-transcript"]', timeout=25_000)
            page.wait_for_timeout(1200)
            ui_t2_reload = _collect_ui_alerts(page)
            page.screenshot(path=str(shots / "s1-04-after-reload.png"), full_page=True)

            # Send Turn 3 WITHOUT changing model to confirm session.model stayed on Provider B
            post_t3 = _api(
                clio,
                "POST",
                f"/v1/sessions/{s1_id}/messages",
                json={"text": "Scenario 1 Turn 3: verify session stays on Provider B"},
            )
            post_t3.raise_for_status()
            s1_after_t3, msgs_t3 = _wait_assistant_count(clio, s1_id, 3)
            a_after_t3 = provider_a.chat_count()

            t1_asst = [m for m in msgs_t1 if m.get("role") == "assistant"][0]
            t2_asst = [m for m in msgs_t2 if m.get("role") == "assistant"][1]
            t3_asst = [m for m in msgs_t3 if m.get("role") == "assistant"][2]
            b_reqs_s1 = provider_b.snapshot_requests()
            s1_error_audit = _error_history_preserved(msgs_t3, t1_asst.get("id"))
            t1_backend_error_msg = str((t1_asst.get("error_info") or {}).get("message", ""))
            s1_inline_t1 = _audit_inline_reply_error(
                ui_t1,
                expected_inline=PROVIDER_A_EXPECTED_INLINE,
            )
            s1_inline_t2 = _audit_inline_reply_error(
                ui_t2,
                expected_inline=PROVIDER_A_EXPECTED_INLINE,
            )
            s1_inline_reload = _audit_inline_reply_error(
                ui_t2_reload,
                expected_inline=PROVIDER_A_EXPECTED_INLINE,
            )

            s1_recovery_ok = (
                s1_error_audit["passed"]
                and picked_s1
                and a_after_t2 == a_after_t1
                and a_after_t3 == a_after_t1
                and t2_asst.get("stop_reason") == "end_turn"
                and t2_asst.get("error_info") is None
                and s1_after_t2.get("state") == "completed"
                and s1_after_t2.get("provider_id") == "llama_cpp"
                and s1_after_t2.get("model_id") == PROVIDER_B_MODEL
                and t3_asst.get("stop_reason") == "end_turn"
                and t3_asst.get("error_info") is None
                and s1_after_t3.get("state") == "completed"
                and _ui_has_only_original_error(ui_t2)
                and _ui_has_only_original_error(ui_t2_reload)
            )
            s1_inline_ok = (
                len(t1_backend_error_msg) > 160
                and s1_inline_t1["passed"]
                and s1_technical["passed"]
                and s1_inline_t2["passed"]
                and s1_inline_reload["passed"]
            )
            s1_ok = s1_recovery_ok and s1_inline_ok
            evidence["scenarios"]["s1_composer_switch_followup"] = {
                "passed": s1_ok,
                "provider_recovery_passed": s1_recovery_ok,
                "inline_wording_passed": s1_inline_ok,
                "error_audit": s1_error_audit,
                "inline_audit": {
                    "backend_error_length": len(t1_backend_error_msg),
                    "backend_exceeds_160_chars": len(t1_backend_error_msg) > 160,
                    "after_t1_details_closed": s1_inline_t1,
                    "technical_details_expanded": s1_technical,
                    "after_t2_switch": s1_inline_t2,
                    "after_reload": s1_inline_reload,
                },
                "provider_a_calls": {
                    "before": a_before_s1,
                    "after_t1": a_after_t1,
                    "after_t2": a_after_t2,
                    "after_t3": a_after_t3,
                },
                "picked_provider_b_in_ui": picked_s1,
                "session_after_t1": _session_summary(s1_after_t1),
                "session_after_t2": _session_summary(s1_after_t2),
                "session_after_t3": _session_summary(s1_after_t3),
                "messages": [_msg_summary(m) for m in msgs_t3],
                "ui_after_t1": ui_t1,
                "ui_after_t2": ui_t2,
                "ui_after_reload": ui_t2_reload,
                "provider_b_first_request": b_reqs_s1[0] if b_reqs_s1 else None,
            }
            if not s1_recovery_ok:
                evidence["provider_recovery_defects"].append("s1_provider_recovery_failed")
            if not s1_inline_ok:
                evidence["inline_wording_defects"].append("s1_inline_wording_failed")

            # ================================================================
            # SCENARIO 2: Turn 1 HTTP 429 on Provider A -> switch composer to
            # Provider B -> click Web UI "Retry" button on failed Turn 1
            # ================================================================
            s2_id = _create_session(clio, workspace_id, "Issue 1529 Composer Switch + UI Retry")
            post_s2 = _api(
                clio,
                "POST",
                f"/v1/sessions/{s2_id}/messages",
                json={"text": "Scenario 2 Turn 1: retry me after switching to Provider B"},
            )
            post_s2.raise_for_status()
            s2_after_t1, s2_msgs_t1 = _wait_assistant_count(clio, s2_id, 1)
            s2_failed_asst_id = [m for m in s2_msgs_t1 if m.get("role") == "assistant"][0]["id"]
            a_before_s2_retry = provider_a.chat_count()
            b_before_s2_retry = provider_b.chat_count()

            _open_web_session(page, clio, workspace_id, s2_id)
            ui_s2_before_retry = _collect_ui_alerts(page)
            picked_s2 = _select_composer_model(page, "llama.cpp server", PROVIDER_B_MODEL)

            retry_responses: list[dict[str, Any]] = []

            def _capture_retry(resp: Any) -> None:
                if "/retry" in resp.url:
                    try:
                        body = resp.json()
                    except Exception:
                        body = resp.text()
                    retry_responses.append({"url": resp.url, "status": resp.status, "body": body})

            page.on("response", _capture_retry)
            retry_btn = (
                page.locator('[data-slot="session-transcript"]')
                .get_by_role("button", name="Retry", exact=True)
                .first
            )
            retry_btn.wait_for(state="visible", timeout=10_000)
            retry_btn.click()
            page.wait_for_timeout(2500)
            page.remove_listener("response", _capture_retry)

            s2_recovery_ok = False
            s2_after_retry = _get_session(clio, s2_id)
            s2_msgs_after_retry = _get_messages(clio, s2_id)
            if retry_responses and retry_responses[0]["status"] == 202:
                s2_after_retry, s2_msgs_after_retry = _wait_assistant_count(clio, s2_id, 2)
                page.wait_for_timeout(1200)
            ui_s2_after_retry = _collect_ui_alerts(page)
            s2_error_audit = _error_history_preserved(s2_msgs_after_retry, s2_failed_asst_id)
            s2_inline_before = _audit_inline_reply_error(
                ui_s2_before_retry,
                expected_inline=PROVIDER_A_EXPECTED_INLINE,
            )
            s2_inline_after = _audit_inline_reply_error(
                ui_s2_after_retry,
                expected_inline=PROVIDER_A_EXPECTED_INLINE,
            )
            if retry_responses and retry_responses[0]["status"] == 202:
                s2_recovery_ok = (
                    s2_error_audit["passed"]
                    and _ui_has_only_original_error(ui_s2_after_retry)
                    and s2_after_retry.get("state") == "completed"
                    and s2_after_retry.get("provider_id") == "llama_cpp"
                    and s2_after_retry.get("model_id") == PROVIDER_B_MODEL
                    and provider_a.chat_count() == a_before_s2_retry
                    and provider_b.chat_count() > b_before_s2_retry
                )
            s2_inline_ok = s2_inline_before["passed"] and s2_inline_after["passed"]
            s2_ok = s2_recovery_ok and s2_inline_ok

            page.screenshot(path=str(shots / "s2-after-ui-retry.png"), full_page=True)
            evidence["scenarios"]["s2_composer_switch_ui_retry"] = {
                "passed": s2_ok,
                "provider_recovery_passed": s2_recovery_ok,
                "inline_wording_passed": s2_inline_ok,
                "error_audit": s2_error_audit,
                "inline_audit": {
                    "before_retry_details_closed": s2_inline_before,
                    "after_retry_details_closed": s2_inline_after,
                },
                "picked_provider_b_in_ui": picked_s2,
                "retry_http_responses": retry_responses,
                "provider_a_calls_delta": provider_a.chat_count() - a_before_s2_retry,
                "provider_b_calls_delta": provider_b.chat_count() - b_before_s2_retry,
                "session_after_retry": _session_summary(s2_after_retry),
                "messages": [_msg_summary(m) for m in s2_msgs_after_retry],
                "ui_before_retry": ui_s2_before_retry,
                "ui_after_retry": ui_s2_after_retry,
            }
            if not s2_recovery_ok:
                evidence["provider_recovery_defects"].append(
                    f"s2_provider_recovery_failed:status={retry_responses[0]['status'] if retry_responses else 'none'}"
                )
            if not s2_inline_ok:
                evidence["inline_wording_defects"].append("s2_inline_wording_failed")

            # ================================================================
            # SCENARIO 3: Direct cross-model retry API (exact TurnModelExhausted
            # payload: execute=true, provider_id=llama_cpp, model_id=healthy-b)
            # ================================================================
            s3_id = _create_session(clio, workspace_id, "Issue 1529 Cross-Model Retry API")
            _api(
                clio,
                "POST",
                f"/v1/sessions/{s3_id}/messages",
                json={"text": "Scenario 3 Turn 1: fail on Provider A then retry on Provider B"},
            ).raise_for_status()
            _, s3_msgs_t1 = _wait_assistant_count(clio, s3_id, 1)
            s3_failed_asst_id = [m for m in s3_msgs_t1 if m.get("role") == "assistant"][0]["id"]
            a_before_s3 = provider_a.chat_count()
            b_before_s3 = provider_b.chat_count()

            s3_retry_resp = _api(
                clio,
                "POST",
                f"/v1/sessions/{s3_id}/messages/{s3_failed_asst_id}/retry",
                json={
                    "execute": True,
                    "provider_id": "llama_cpp",
                    "model_id": PROVIDER_B_MODEL,
                },
            )
            s3_retry_body = (
                s3_retry_resp.json()
                if s3_retry_resp.headers.get("content-type", "").startswith("application/json")
                else s3_retry_resp.text[:500]
            )
            s3_ok = False
            s3_after = _get_session(clio, s3_id)
            s3_msgs_final = s3_msgs_t1
            if s3_retry_resp.status_code == 202:
                s3_after, s3_msgs_final = _wait_assistant_count(clio, s3_id, 2)
            s3_error_audit = _error_history_preserved(s3_msgs_final, s3_failed_asst_id)
            if s3_retry_resp.status_code == 202:
                s3_ok = (
                    s3_error_audit["passed"]
                    and s3_after.get("state") == "completed"
                    and provider_a.chat_count() == a_before_s3
                    and provider_b.chat_count() > b_before_s3
                    and s3_after.get("provider_id") == "llama_cpp"
                    and s3_after.get("model_id") == PROVIDER_B_MODEL
                )

            evidence["scenarios"]["s3_cross_model_retry_api"] = {
                "passed": s3_ok,
                "provider_recovery_passed": s3_ok,
                "inline_wording_passed": None,
                "error_audit": s3_error_audit,
                "http_status": s3_retry_resp.status_code,
                "response_body": s3_retry_body,
                "provider_a_calls_delta": provider_a.chat_count() - a_before_s3,
                "provider_b_calls_delta": provider_b.chat_count() - b_before_s3,
                "session_after": _session_summary(s3_after),
                "messages": [_msg_summary(m) for m in s3_msgs_final],
            }
            if not s3_ok:
                evidence["provider_recovery_defects"].append(
                    f"s3_provider_recovery_failed:status={s3_retry_resp.status_code}"
                )

            # ================================================================
            # SCENARIO 5 (before global switch): Retry with genuinely unknown
            # model must refuse cleanly without mutating session or calling LMs
            # ================================================================
            s5_before_session = _session_summary(_get_session(clio, s3_id))
            s5_before_msgs = _get_messages(clio, s3_id)
            a_before_s5 = provider_a.chat_count()
            b_before_s5 = provider_b.chat_count()
            s5_resp = _api(
                clio,
                "POST",
                f"/v1/sessions/{s3_id}/messages/{s3_failed_asst_id}/retry",
                json={
                    "execute": True,
                    "provider_id": "llama_cpp",
                    "model_id": "nonexistent-model-999",
                },
            )
            s5_after_session = _session_summary(_get_session(clio, s3_id))
            s5_after_msgs = _get_messages(clio, s3_id)
            s5_error_audit = _error_history_preserved(s5_after_msgs, s3_failed_asst_id)
            s5_ok = (
                s5_resp.status_code in {400, 422, 501}
                and provider_a.chat_count() == a_before_s5
                and provider_b.chat_count() == b_before_s5
                and s5_after_session == s5_before_session
                and len(s5_after_msgs) == len(s5_before_msgs)
                and s5_error_audit["passed"]
            )
            evidence["scenarios"]["s5_unknown_model_retry_refused"] = {
                "passed": s5_ok,
                "provider_recovery_passed": s5_ok,
                "inline_wording_passed": None,
                "error_audit": s5_error_audit,
                "http_status": s5_resp.status_code,
                "provider_a_calls_delta": provider_a.chat_count() - a_before_s5,
                "provider_b_calls_delta": provider_b.chat_count() - b_before_s5,
                "message_count_before": len(s5_before_msgs),
                "message_count_after": len(s5_after_msgs),
                "session_before": s5_before_session,
                "session_after": s5_after_session,
                "response_body": s5_resp.json()
                if s5_resp.headers.get("content-type", "").startswith("application/json")
                else s5_resp.text[:500],
            }
            if not s5_ok:
                evidence["provider_recovery_defects"].append(
                    f"s5_provider_recovery_failed:status={s5_resp.status_code}"
                )

            # ================================================================
            # SCENARIO 6 (before global switch): Long multi-sentence (>160-char)
            # provider 429 regression — safe first sentence renders verbatim
            # inline with Technical details closed while developer boilerplate
            # stays inside Technical details, and survives switch + reload
            # ================================================================
            s6_id = _create_session(clio, workspace_id, "Issue 1529 Long Provider Message")
            provider_a.set_error_message(PROVIDER_A_LONG_QUOTA_TEXT)
            try:
                _api(
                    clio,
                    "POST",
                    f"/v1/sessions/{s6_id}/messages",
                    json={"text": "Scenario 6 Turn 1: trigger long multi-sentence 429"},
                ).raise_for_status()
                s6_after_t1, s6_msgs_t1 = _wait_assistant_count(clio, s6_id, 1)
            finally:
                provider_a.set_error_message(PROVIDER_A_QUOTA_TEXT)

            s6_t1_asst = [m for m in s6_msgs_t1 if m.get("role") == "assistant"][0]
            s6_failed_asst_id = s6_t1_asst["id"]
            s6_backend_error_msg = str((s6_t1_asst.get("error_info") or {}).get("message", ""))
            a_after_s6_t1 = provider_a.chat_count()
            b_before_s6_t2 = provider_b.chat_count()

            _open_web_session(page, clio, workspace_id, s6_id)
            ui_s6_t1 = _collect_ui_alerts(page)
            page.screenshot(path=str(shots / "s6-01-long-rate-limit.png"), full_page=True)
            s6_technical = _inspect_technical_details(
                page,
                shots / "s6-01b-long-technical-details.png",
                required_fragments=(
                    PROVIDER_A_LONG_FIRST_SENTENCE,
                    PROVIDER_A_LONG_SECOND_SENTENCE,
                    "HTTP 429",
                ),
            )

            picked_s6 = _select_composer_model(page, "llama.cpp server", PROVIDER_B_MODEL)
            editor = page.locator('[contenteditable="true"], textarea').first
            editor.click()
            editor.fill("Scenario 6 Turn 2: continue on healthy Provider B after long 429")
            editor.press("Enter")
            s6_after_t2, s6_msgs_t2 = _wait_assistant_count(clio, s6_id, 2)
            page.wait_for_timeout(1200)
            ui_s6_t2 = _collect_ui_alerts(page)
            page.screenshot(path=str(shots / "s6-02-after-switch.png"), full_page=True)

            page.reload(wait_until="domcontentloaded", timeout=30_000)
            page.wait_for_selector('[data-slot="session-transcript"]', timeout=25_000)
            page.wait_for_timeout(1200)
            ui_s6_reload = _collect_ui_alerts(page)
            page.screenshot(path=str(shots / "s6-03-after-reload.png"), full_page=True)

            s6_error_audit = _error_history_preserved(
                s6_msgs_t2,
                s6_failed_asst_id,
                expected_error_text=PROVIDER_A_LONG_QUOTA_TEXT,
            )
            s6_forbidden = (
                "Developers should enable exponential backoff",
                "status.example.invalid",
            )
            s6_inline_t1 = _audit_inline_reply_error(
                ui_s6_t1,
                expected_inline=PROVIDER_A_LONG_EXPECTED_INLINE,
                forbidden_inline_fragments=s6_forbidden,
            )
            s6_inline_t2 = _audit_inline_reply_error(
                ui_s6_t2,
                expected_inline=PROVIDER_A_LONG_EXPECTED_INLINE,
                forbidden_inline_fragments=s6_forbidden,
            )
            s6_inline_reload = _audit_inline_reply_error(
                ui_s6_reload,
                expected_inline=PROVIDER_A_LONG_EXPECTED_INLINE,
                forbidden_inline_fragments=s6_forbidden,
            )
            s6_recovery_ok = (
                s6_error_audit["passed"]
                and picked_s6
                and provider_a.chat_count() == a_after_s6_t1
                and provider_b.chat_count() > b_before_s6_t2
                and s6_after_t2.get("state") == "completed"
                and s6_after_t2.get("provider_id") == "llama_cpp"
                and s6_after_t2.get("model_id") == PROVIDER_B_MODEL
                and _ui_has_only_original_error(ui_s6_t2)
                and _ui_has_only_original_error(ui_s6_reload)
            )
            s6_inline_ok = (
                len(PROVIDER_A_LONG_EXPECTED_INLINE) > 160
                and len(s6_backend_error_msg) > 300
                and s6_inline_t1["passed"]
                and s6_technical["passed"]
                and s6_inline_t2["passed"]
                and s6_inline_reload["passed"]
            )
            s6_ok = s6_recovery_ok and s6_inline_ok
            evidence["scenarios"]["s6_long_provider_message_regression"] = {
                "passed": s6_ok,
                "provider_recovery_passed": s6_recovery_ok,
                "inline_wording_passed": s6_inline_ok,
                "error_audit": s6_error_audit,
                "inline_audit": {
                    "expected_inline_length": len(PROVIDER_A_LONG_EXPECTED_INLINE),
                    "expected_inline_exceeds_160_chars": len(PROVIDER_A_LONG_EXPECTED_INLINE) > 160,
                    "backend_error_length": len(s6_backend_error_msg),
                    "after_t1_details_closed": s6_inline_t1,
                    "technical_details_expanded": s6_technical,
                    "after_t2_switch": s6_inline_t2,
                    "after_reload": s6_inline_reload,
                },
                "picked_provider_b_in_ui": picked_s6,
                "provider_a_calls_delta": provider_a.chat_count() - a_after_s6_t1,
                "provider_b_calls_delta": provider_b.chat_count() - b_before_s6_t2,
                "session_after_t1": _session_summary(s6_after_t1),
                "session_after_t2": _session_summary(s6_after_t2),
                "messages": [_msg_summary(m) for m in s6_msgs_t2],
                "ui_after_t1": ui_s6_t1,
                "ui_after_t2": ui_s6_t2,
                "ui_after_reload": ui_s6_reload,
            }
            if not s6_recovery_ok:
                evidence["provider_recovery_defects"].append("s6_provider_recovery_failed")
            if not s6_inline_ok:
                evidence["inline_wording_defects"].append("s6_inline_wording_failed")

            # ================================================================
            # SCENARIO 4: Global provider switch (PUT /v1/providers/lm) to
            # Provider B -> Retry failed Turn 1 AND send Turn 2 in same session
            # ================================================================
            s4_id = _create_session(clio, workspace_id, "Issue 1529 Global Provider Switch")
            _api(
                clio,
                "POST",
                f"/v1/sessions/{s4_id}/messages",
                json={"text": "Scenario 4 Turn 1: fail on Provider A before global switch"},
            ).raise_for_status()
            _, s4_msgs_t1 = _wait_assistant_count(clio, s4_id, 1)
            s4_failed_asst_id = [m for m in s4_msgs_t1 if m.get("role") == "assistant"][0]["id"]

            put_lm = _api(
                clio,
                "PUT",
                "/v1/providers/lm",
                json={
                    "provider": "llama_cpp",
                    "provider_id": "llama_cpp",
                    "model": PROVIDER_B_MODEL,
                    "api_base": provider_b.base_url,
                },
            )
            put_lm.raise_for_status()
            wait_lm = _api(clio, "GET", "/v1/providers/lm/wait?timeout=30")
            wait_lm.raise_for_status()

            s4_after_global_switch = _get_session(clio, s4_id)
            a_before_s4 = provider_a.chat_count()
            b_before_s4 = provider_b.chat_count()

            s4_retry = _api(
                clio,
                "POST",
                f"/v1/sessions/{s4_id}/messages/{s4_failed_asst_id}/retry",
                json={"execute": True},
            )
            s4_retry_ok = False
            s4_msgs_after_retry = s4_msgs_t1
            if s4_retry.status_code == 202:
                _, s4_msgs_after_retry = _wait_assistant_count(clio, s4_id, 2)
                s4_assts = [m for m in s4_msgs_after_retry if m.get("role") == "assistant"]
                s4_retry_ok = (
                    s4_assts[-1].get("stop_reason") == "end_turn"
                    and s4_assts[-1].get("error_info") is None
                )

            _api(
                clio,
                "POST",
                f"/v1/sessions/{s4_id}/messages",
                json={"text": "Scenario 4 Turn 2: continue after global switch"},
            ).raise_for_status()
            s4_final, s4_msgs_final = _wait_assistant_count(clio, s4_id, 3 if s4_retry_ok else 2)
            _open_web_session(page, clio, workspace_id, s4_id)
            ui_s4 = _collect_ui_alerts(page)
            page.screenshot(path=str(shots / "s4-after-global-switch.png"), full_page=True)

            s4_error_audit = _error_history_preserved(s4_msgs_final, s4_failed_asst_id)
            s4_inline_final = _audit_inline_reply_error(
                ui_s4,
                expected_inline=PROVIDER_A_EXPECTED_INLINE,
            )
            s4_recovery_ok = (
                s4_retry_ok
                and s4_error_audit["passed"]
                and s4_final.get("state") == "completed"
                and provider_a.chat_count() == a_before_s4
                and provider_b.chat_count() >= b_before_s4 + 2
                and _ui_has_only_original_error(ui_s4)
            )
            s4_inline_ok = s4_inline_final["passed"]
            s4_ok = s4_recovery_ok and s4_inline_ok
            evidence["scenarios"]["s4_global_provider_switch"] = {
                "passed": s4_ok,
                "provider_recovery_passed": s4_recovery_ok,
                "inline_wording_passed": s4_inline_ok,
                "error_audit": s4_error_audit,
                "inline_audit": {"final_details_closed": s4_inline_final},
                "session_after_global_switch": _session_summary(s4_after_global_switch),
                "retry_http_status": s4_retry.status_code,
                "provider_a_calls_delta": provider_a.chat_count() - a_before_s4,
                "provider_b_calls_delta": provider_b.chat_count() - b_before_s4,
                "session_final": _session_summary(s4_final),
                "messages": [_msg_summary(m) for m in s4_msgs_final],
                "ui_final": ui_s4,
            }
            if not s4_recovery_ok:
                evidence["provider_recovery_defects"].append("s4_provider_recovery_failed")
            if not s4_inline_ok:
                evidence["inline_wording_defects"].append("s4_inline_wording_failed")

            evidence["provider_recovery_passed"] = not evidence["provider_recovery_defects"]
            evidence["inline_wording_passed"] = not evidence["inline_wording_defects"]
            evidence["defects_found"] = [
                *evidence["provider_recovery_defects"],
                *evidence["inline_wording_defects"],
            ]
            evidence["console_errors"] = console_errors[:30]
            browser.close()
    finally:
        evidence_path.write_text(json.dumps(evidence, indent=2, default=str), encoding="utf-8")
        clio.close()
        provider_a.close()
        provider_b.close()

    summary = {
        "provider_recovery_passed": evidence["provider_recovery_passed"],
        "inline_wording_passed": evidence["inline_wording_passed"],
        "scenarios": {
            k: {
                "passed": v.get("passed"),
                "provider_recovery_passed": v.get("provider_recovery_passed"),
                "inline_wording_passed": v.get("inline_wording_passed"),
                **{
                    sk: v[sk]
                    for sk in (
                        "http_status",
                        "retry_http_status",
                        "provider_a_calls_delta",
                        "provider_b_calls_delta",
                    )
                    if sk in v
                },
            }
            for k, v in evidence["scenarios"].items()
        },
    }
    print("::notice title=1529-summary::" + json.dumps(summary, separators=(",", ":")))
    print(
        "::notice title=1529-defects::"
        + json.dumps(
            {
                "provider_recovery": evidence["provider_recovery_defects"],
                "inline_wording": evidence["inline_wording_defects"],
            },
            separators=(",", ":"),
        )
    )
    print(json.dumps(evidence, indent=2, default=str))

    return 0 if not evidence["defects_found"] else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Hosted Windows #1529 candidate-bundle proof")
    parser.add_argument(
        "--prepare-bundle",
        action="store_true",
        help="Verify schema-1 artifact-manifest.json, pins, hashes/sizes, and unpack runtime + Web",
    )
    parser.add_argument("--bundle-dir", type=Path)
    parser.add_argument("--runtime-out", type=Path)
    parser.add_argument("--web-out", type=Path)
    parser.add_argument("--expected-agent-sha", type=str)
    parser.add_argument("--expected-web-sha", type=str)
    parser.add_argument("--artifact-ref", type=str, default="")
    parser.add_argument("--verification-out", type=Path)
    parser.add_argument("--github-env", type=Path)
    args = parser.parse_args(argv)

    if args.prepare_bundle:
        missing = [
            flag
            for flag, val in (
                ("--bundle-dir", args.bundle_dir),
                ("--runtime-out", args.runtime_out),
                ("--web-out", args.web_out),
                ("--expected-agent-sha", args.expected_agent_sha),
                ("--expected-web-sha", args.expected_web_sha),
            )
            if not val
        ]
        if missing:
            parser.error(f"--prepare-bundle requires: {', '.join(missing)}")
        prepare_and_verify_candidate_bundle(
            bundle_dir=args.bundle_dir,
            runtime_out=args.runtime_out,
            web_out=args.web_out,
            expected_agent_sha=args.expected_agent_sha,
            expected_web_sha=args.expected_web_sha,
            artifact_ref=args.artifact_ref,
            verification_out=args.verification_out,
            github_env=args.github_env,
        )
        return 0

    return run_proof()


if __name__ == "__main__":
    raise SystemExit(main())
