"""Validate and submit a local plugin as a PR to the public CLIO marketplace.

Every submission uses the person's own GitHub sign-in from CLIO's token vault (no
``gh`` CLI fallback), checks that the plugin stands on its own and satisfies
``iowarp/clio-agent-marketplace``'s static CI rules, drafts a PR description the
person can review and edit, and opens the PR only after explicit approval.
"""

from __future__ import annotations

import ast
import base64
import json
import os
import re
import secrets
import tempfile
import time
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI

from clio.agent import CORE_PLUGIN
from clio.versions import valid_plugin_id
from clio_agent.gact.agents.resolution import plugin_service
from clio_agent.gact.github_vault import github_vault_account, github_vault_token
from clio_agent.gact.local_publish import PublishError
from clio_agent.gact.local_publish_routes import publish_error
from clio_agent.gact.storage.github_oauth import account_url
from clio_agent.plugins.builtin_records import BUILTIN_MARKETPLACE
from clio_agent.plugins.check import check as check_plugin_tree
from clio_agent.plugins.class_reader import PluginClassReader
from clio_agent.plugins.findings import Finding, ManifestError
from clio_agent.plugins.loader import PluginLoadError, load_plugin
from clio_agent.plugins.local import PRIVATE_MARKETPLACE
from clio_agent.plugins.manifest import _EXTENSION_FIELDS, NAMESPACE
from clio_agent.plugins.marketplace import detect_format
from clio_agent.plugins.package_files import outside_link
from clio_agent.plugins.packager import PackageFiles, Packed, pack, write_file
from clio_agent.plugins.service import PluginService
from clio_agent.plugins.source import PluginSource, SourceForm, SourceProblem
from clio_agent.plugins.store import PluginStore

PUBLIC_MARKETPLACE_REPO = "iowarp/clio-agent-marketplace"
PUBLIC_MARKETPLACE_BASE_BRANCH = "develop"
PUBLIC_MARKETPLACE_NAME = "clio"
SUBMISSION_RECORD_FILE = "submissions.json"

_API = "https://api.github.com"
_API_VERSION = "2022-11-28"
_TIMEOUT_S = 30.0
_FORK_READY_TIMEOUT_S = 25.0
_MAX_PLUGIN_BYTES = 10 * 1024 * 1024
_MAX_PLUGIN_FILES = 500
_SKIPPED_DIR_NAMES = frozenset({"__pycache__", ".git", ".pytest_cache", ".mypy_cache"})

_SEMVER = re.compile(r"^\d+\.\d+\.\d+$")
_SKILL_NAME = re.compile(r"^[a-z0-9](?:[a-z0-9]|-(?=[a-z0-9]))*$")
_SERVER_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]*$")
_PINNED_FIELDS = ("model", "provider")
_JUSTIFICATION_PATTERN = re.compile(r"#\s*model-pin-justification\s*:\s*\S", re.IGNORECASE)
_LOAD_SKILL_CALL = re.compile(r"""\bload_skill\s*\(\s*["']([a-z0-9][a-z0-9-]*)["']""")
_BACKTICK_TOKEN = re.compile(r"`([a-z0-9][a-z0-9-]*)`")
_BUILTIN_ALLOWED_REQUIRES = frozenset({CORE_PLUGIN, "orchestration"})
_UNTRUSTED_CHECK_CODES = frozenset({"plugin_untrusted", "marketplace_untrusted"})
_DEPENDENCY_ERROR_CODES = frozenset(
    {"undeclared_skill_dependency", "private_dependency", "unknown_dependency"}
)
_MANIFEST_BLOCKER_CODES = frozenset({"manifest_missing", "manifest_invalid", "plugin_invalid"})

# Mirrors iowarp/clio-agent-marketplace/scripts/check_skill_literals.py
_DENYLIST_FILE = "lint-denylist.txt"
_STRICT_MARKER = ".lint-l3"
_ALLOW_MARKER = "lint: allow-literal"
_LITERAL_SKIPPED_DIRS = frozenset({"tests", "evals", "fixtures", "fixture", "__pycache__"})
_ISO_DATE = re.compile(r"\b(?:19|20)\d{2}-\d{2}-\d{2}\b")
_NUM = r"\d[\d.,]*"
_RANGE = rf"{_NUM}\s*(?:[–—-]\s*{_NUM}\s*)?"
_MAGNITUDE = re.compile(
    rf"~\s*{_RANGE}[x×X](?![0-9A-Za-z])"
    rf"|(?<![\w.,]){_RANGE}×"
    rf"|(?<![\w.,]){_RANGE}[xX]\s+(?:too|larger|smaller|bigger|higher|lower|"
    r"greater|more|less|off)\b"
)
_SAMPLE_KEY = re.compile(r"\b\d{2,}__\d{3,}__\d{3,}")
_DATA_FILE = re.compile(
    r"[A-Za-z0-9_<>{}*$~./-]+\.(?:parquet|csv|h5|nc|zarr)(?![A-Za-z0-9_])",
    re.IGNORECASE,
)
_TEMPLATE_CHARS = frozenset("<>{}*$")


@dataclass(frozen=True)
class ValidationIssue:
    """One validator finding surfaced verbatim to the person."""

    code: str
    severity: str
    path: str
    message: str


@dataclass(frozen=True)
class ValidationResult:
    """Full standalone and marketplace-CI validation result for one plugin."""

    ok: bool
    errors: tuple[ValidationIssue, ...]
    warnings: tuple[ValidationIssue, ...]
    own_skills: tuple[str, ...]
    declared_requires: tuple[str, ...]
    missing_skills: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "errors": [asdict(item) for item in self.errors],
            "warnings": [asdict(item) for item in self.warnings],
            "own_skills": list(self.own_skills),
            "declared_requires": list(self.declared_requires),
            "missing_skills": list(self.missing_skills),
        }


def _target_repo() -> str:
    return os.environ.get("CLIO_PUBLIC_MARKETPLACE_REPO", PUBLIC_MARKETPLACE_REPO).strip()


def _target_branch() -> str:
    return os.environ.get("CLIO_PUBLIC_MARKETPLACE_BRANCH", PUBLIC_MARKETPLACE_BASE_BRANCH).strip()


def _headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": _API_VERSION,
        "User-Agent": "clio-agent",
    }


def _github_message(response: httpx.Response) -> str:
    """Extract GitHub's own error text (message plus validation error details)."""
    try:
        payload = response.json()
    except ValueError:
        text = response.text.strip()
        return text or f"GitHub returned HTTP {response.status_code}."
    if not isinstance(payload, dict):
        return f"GitHub returned HTTP {response.status_code}."
    message = str(payload.get("message") or "").strip()
    details: list[str] = []
    raw_errors = payload.get("errors")
    if isinstance(raw_errors, list):
        for item in raw_errors:
            if isinstance(item, str) and item.strip():
                details.append(item.strip())
            elif isinstance(item, dict):
                detail = str(item.get("message") or item.get("code") or "").strip()
                field = str(item.get("field") or "").strip()
                if detail:
                    details.append(f"{field}: {detail}" if field else detail)
    if message and details:
        return f"{message} ({'; '.join(details)})"
    if message:
        return message
    if details:
        return "; ".join(details)
    return f"GitHub returned HTTP {response.status_code}."


def _local_root(store: PluginStore) -> Path:
    return store.root / "local" / PRIVATE_MARKETPLACE


def _plugin_dir(store: PluginStore, name: str) -> Path:
    cleaned = name.strip()
    if not valid_plugin_id(cleaned):
        raise PublishError(422, "plugin_name_invalid", f"Plugin name {name!r} is not valid.")
    base = (_local_root(store) / "plugins").resolve()
    candidate = (base / cleaned).resolve()
    if candidate.parent != base or not candidate.is_dir():
        raise PublishError(
            404,
            "plugin_not_found",
            f"Private plugin {cleaned!r} was not found in your private marketplace.",
        )
    return candidate


def _read_frontmatter(path: Path) -> tuple[dict[str, Any], int]:
    """Return ``(frontmatter_dict, body_start_line_index)`` for a Markdown file."""
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, 0
    end_idx = -1
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx < 0:
        return {}, 0
    meta: dict[str, Any] = {}
    current_list_key = ""
    for raw in lines[1:end_idx]:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if raw.startswith((" ", "\t")) and stripped.startswith("-") and current_list_key:
            item = stripped[1:].strip().strip("'\"")
            if item:
                meta.setdefault(current_list_key, []).append(item)
            continue
        if ":" not in raw:
            current_list_key = ""
            continue
        key, value = raw.split(":", 1)
        key = key.strip()
        val = value.strip()
        if not val:
            current_list_key = key
            meta[key] = []
        elif val.startswith("[") and val.endswith("]"):
            current_list_key = ""
            inner = val[1:-1].strip()
            meta[key] = [
                part.strip().strip("'\"") for part in inner.split(",") if part.strip().strip("'\"")
            ]
        else:
            current_list_key = ""
            meta[key] = val.strip("'\"")
    return meta, end_idx + 1


def _python_model_pins(plugin_dir: Path) -> list[ValidationIssue]:
    """Mirror ``scripts/check_model_pins.py`` for a plugin's Python files."""
    issues: list[ValidationIssue] = []
    clio_dir = plugin_dir / NAMESPACE
    if not clio_dir.is_dir():
        return issues

    def named_prefers(node: ast.expr) -> bool:
        label = node.id if isinstance(node, ast.Name) else getattr(node, "attr", "")
        return label == "Prefers"

    def is_set(value: ast.expr) -> bool:
        return not (isinstance(value, ast.Constant) and not value.value)

    def dict_pins(node: ast.expr) -> list[ast.expr] | None:
        if not isinstance(node, ast.Dict):
            return None
        pins: list[ast.expr] = []
        for k, v in zip(node.keys, node.values, strict=True):
            if k is None:
                return None
            if isinstance(k, ast.Constant) and k.value in _PINNED_FIELDS and is_set(v):
                pins.append(v)
        return pins

    def call_pins(call: ast.Call) -> list[ast.expr]:
        if named_prefers(call.func):
            pins = [arg for arg in call.args[: len(_PINNED_FIELDS)] if is_set(arg)]
            for kw in call.keywords:
                if kw.arg in _PINNED_FIELDS and is_set(kw.value):
                    pins.append(kw.value)
                elif kw.arg is None:
                    read = dict_pins(kw.value)
                    pins.extend(read if read is not None else [kw.value])
            return pins
        if (
            isinstance(call.func, ast.Attribute)
            and call.func.attr == "from_dict"
            and named_prefers(call.func.value)
            and call.args
        ):
            read = dict_pins(call.args[0])
            return read if read is not None else [call.args[0]]
        kw_pins: list[ast.expr] = []
        for kw in call.keywords:
            if kw.arg == "prefers" and isinstance(kw.value, ast.Dict):
                kw_pins.extend(dict_pins(kw.value) or [])
        return kw_pins

    for py_path in sorted(clio_dir.rglob("*.py")):
        if "__pycache__" in py_path.parts or not py_path.is_file():
            continue
        rel = py_path.relative_to(plugin_dir).as_posix()
        try:
            text = py_path.read_text(encoding="utf-8")
            tree = ast.parse(text, filename=rel)
        except (OSError, SyntaxError):
            continue
        lines = text.splitlines()
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            pins = call_pins(node)
            if not pins:
                continue
            first = node.lineno - 1
            last = (node.end_lineno or node.lineno) - 1
            window = lines[max(first - 1, 0) : last + 1]
            if any(_JUSTIFICATION_PATTERN.search(line) for line in window):
                continue
            val = pins[0]
            label = str(val.value) if isinstance(val, ast.Constant) else ast.unparse(val)
            issues.append(
                ValidationIssue(
                    code="model_pin",
                    severity="error",
                    path=f"{rel}:{node.lineno}",
                    message=(
                        f"Undocumented model/provider pin {label!r}. Remove it or add "
                        "`# model-pin-justification: <reason>`."
                    ),
                )
            )
    return issues


def _literal_lint_issues(plugin_dir: Path) -> list[ValidationIssue]:
    """Mirror ``scripts/check_skill_literals.py`` for denylist and optional ``.lint-l3``."""
    denylist_path = plugin_dir / _DENYLIST_FILE
    denylist: list[str] = []
    if denylist_path.is_file():
        for raw in denylist_path.read_text(encoding="utf-8", errors="replace").splitlines():
            item = raw.strip()
            if item and not item.startswith("#"):
                denylist.append(item)
    strict = (plugin_dir / _STRICT_MARKER).is_file()
    if not denylist and not strict:
        return []

    files: list[Path] = []
    prompt_dir = plugin_dir / NAMESPACE / "prompt"
    if prompt_dir.is_dir():
        files.extend(sorted(p for p in prompt_dir.rglob("*.md") if p.is_file()))
    skills_dir = plugin_dir / "skills"
    if skills_dir.is_dir():
        for p in sorted(skills_dir.rglob("*")):
            if not p.is_file() or p.name.startswith("."):
                continue
            parts = p.relative_to(plugin_dir).parts[:-1]
            if any(part.startswith(".") or part in _LITERAL_SKIPPED_DIRS for part in parts):
                continue
            files.append(p)

    issues: list[ValidationIssue] = []
    for path in files:
        raw_bytes = path.read_bytes()
        if b"\0" in raw_bytes[:8192]:
            continue
        try:
            text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            continue
        rel = path.relative_to(plugin_dir).as_posix()
        lines = text.splitlines()
        _, start = _read_frontmatter(path) if path.suffix == ".md" else ({}, 0)
        for line_no, line in enumerate(lines[start:], start=start + 1):
            if _ALLOW_MARKER in line:
                continue
            for literal in denylist:
                if literal in line:
                    issues.append(
                        ValidationIssue(
                            code="skill_literal_denylist",
                            severity="error",
                            path=f"{rel}:{line_no}",
                            message=f"Denylisted literal {literal!r} appears in {rel}:{line_no}.",
                        )
                    )
            if not strict:
                continue
            for rule, pattern in (
                ("iso-date", _ISO_DATE),
                ("magnitude", _MAGNITUDE),
                ("sample-key", _SAMPLE_KEY),
            ):
                match = pattern.search(line)
                if match:
                    issues.append(
                        ValidationIssue(
                            code="skill_literal_strict",
                            severity="error",
                            path=f"{rel}:{line_no}",
                            message=f"Dataset-specific literal ({rule}: {match.group(0)!r}) in {rel}:{line_no}.",
                        )
                    )
            for match in _DATA_FILE.finditer(line):
                token = match.group(0)
                if not any(ch in _TEMPLATE_CHARS for ch in token):
                    issues.append(
                        ValidationIssue(
                            code="skill_literal_strict",
                            severity="error",
                            path=f"{rel}:{line_no}",
                            message=f"Concrete dataset file literal ({token!r}) in {rel}:{line_no}.",
                        )
                    )
    return issues


def _collect_marketplace_catalog(
    store: PluginStore, *, exclude_ref: str
) -> tuple[
    set[str],
    dict[str, set[str]],
    dict[str, list[str]],
    dict[str, list[str]],
    dict[str, str],
]:
    """Read installed plugins to resolve public dependencies, skill owners and collisions.

    Returns ``(public_plugin_ids, skills_by_plugin_id, requires_by_plugin_id,
    all_skill_owners, public_skill_owner)``.
    """
    public_plugin_ids: set[str] = set()
    skills_by_plugin_id: dict[str, set[str]] = {}
    requires_by_plugin_id: dict[str, list[str]] = {}
    all_skill_owners: dict[str, list[str]] = {}
    public_skill_owner: dict[str, str] = {}

    for record in store.records():
        ref = f"{record.marketplace}/{record.id}"
        skill_ids = {skill.id for skill in record.skills}
        if record.marketplace == PUBLIC_MARKETPLACE_NAME:
            public_plugin_ids.add(record.id)
            skills_by_plugin_id.setdefault(record.id, set()).update(skill_ids)
            requires_by_plugin_id[record.id] = [
                req.split("@", 1)[0].split("/", 1)[-1] for req in record.requires
            ]
            for sid in skill_ids:
                public_skill_owner.setdefault(sid, record.id)
        elif record.marketplace == BUILTIN_MARKETPLACE:
            skills_by_plugin_id.setdefault(record.id, set()).update(skill_ids)
            requires_by_plugin_id[record.id] = [
                req.split("@", 1)[0].split("/", 1)[-1] for req in record.requires
            ]
        if ref != exclude_ref:
            for sid in skill_ids:
                all_skill_owners.setdefault(sid, []).append(ref)

    return (
        public_plugin_ids,
        skills_by_plugin_id,
        requires_by_plugin_id,
        all_skill_owners,
        public_skill_owner,
    )


def _transitive_skills(
    roots: Iterable[str],
    skills_by_plugin: Mapping[str, set[str]],
    requires_by_plugin: Mapping[str, list[str]],
) -> set[str]:
    allowed: set[str] = set()
    seen: set[str] = set()
    stack = list(roots)
    while stack:
        plugin_id = stack.pop()
        if plugin_id in seen:
            continue
        seen.add(plugin_id)
        allowed.update(skills_by_plugin.get(plugin_id, ()))
        for dep in requires_by_plugin.get(plugin_id, ()):
            if dep not in seen:
                stack.append(dep)
    return allowed


def _iter_plugin_text_files(plugin_dir: Path) -> Iterator[Path]:
    for root_name in ("skills", NAMESPACE, "agents", "commands"):
        sub = plugin_dir / root_name
        if not sub.is_dir():
            continue
        for path in sorted(sub.rglob("*")):
            if not path.is_file():
                continue
            if any(part in _SKIPPED_DIR_NAMES for part in path.parts):
                continue
            if path.suffix.lower() in {".md", ".py", ".txt", ".json"}:
                yield path


def _plugin_is_trusted(plugin_dir: Path, *, store: PluginStore) -> bool:
    """Return whether ``plugin_dir`` matches an explicitly trusted private-local digest.

    Reads the folder without importing its Python so untrusted code is never executed.
    """
    resolved = plugin_dir.resolve()
    if outside_link(resolved) is not None:
        return False
    if detect_format(resolved) != "plugin":
        return False
    try:
        record = load_plugin(resolved, marketplace=PRIVATE_MARKETPLACE, trusted=False)
    except (PluginLoadError, OSError, ValueError):
        return False
    if record.id != resolved.name:
        return False
    return store.trusted(record)


def validate_plugin_for_marketplace(
    plugin_dir: Path,
    *,
    store: PluginStore,
    service: PluginService | None = None,
) -> ValidationResult:
    """Validate that ``plugin_dir`` stands on its own and meets public marketplace CI checks."""
    errors: list[ValidationIssue] = []
    warnings: list[ValidationIssue] = []
    plugin_name = plugin_dir.name
    exclude_ref = f"{PRIVATE_MARKETPLACE}/{plugin_name}"

    # 1. Core CLIO plugin check (manifest, skills, commands, hooks, MCP, flows).
    # Respect existing CLIO plugin trust: never import Python from an untrusted tree.
    trusted = _plugin_is_trusted(plugin_dir, store=store)
    check_service = service or PluginService(store, default_marketplace=False)
    report = check_plugin_tree(plugin_dir, service=check_service, trusted=trusted)
    report_diagnostics = [
        *report.diagnostics,
        *(diag for target in report.targets for diag in target.diagnostics),
    ]
    for diag in report_diagnostics:
        message = diag.message
        if diag.code in _UNTRUSTED_CHECK_CODES:
            message = (
                f"{diag.message}; only static and Python syntax checks ran. "
                "Trust the plugin in CLIO to run full Python import and declaration checks."
            )
        issue = ValidationIssue(
            code=diag.code,
            severity="error"
            if diag.severity == "error" or diag.code == "skill_invalid"
            else "warning",
            path=diag.plugin or "plugin.json",
            message=message,
        )
        if issue.severity == "error":
            errors.append(issue)
        else:
            warnings.append(issue)

    # 2. Manifest & marketplace static CI rules (tests/static/test_static.py).
    manifest_path = plugin_dir / "plugin.json"
    manifest: dict[str, Any] = {}
    if not manifest_path.is_file():
        errors.append(
            ValidationIssue(
                code="manifest_missing",
                severity="error",
                path="plugin.json",
                message="plugin.json is required for public marketplace plugins.",
            )
        )
    else:
        try:
            loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                manifest = loaded
            else:
                errors.append(
                    ValidationIssue(
                        code="manifest_invalid",
                        severity="error",
                        path="plugin.json",
                        message="plugin.json must be a JSON object.",
                    )
                )
        except (OSError, ValueError) as exc:
            errors.append(
                ValidationIssue(
                    code="manifest_invalid",
                    severity="error",
                    path="plugin.json",
                    message=f"plugin.json could not be parsed: {exc}",
                )
            )

    declared_requires: list[str] = []
    if manifest:
        if manifest.get("name") != plugin_name:
            errors.append(
                ValidationIssue(
                    code="name_mismatch",
                    severity="error",
                    path="plugin.json",
                    message=(
                        f"plugin.json name {manifest.get('name')!r} must match the plugin folder "
                        f"{plugin_name!r}."
                    ),
                )
            )
        version = str(manifest.get("version") or "")
        if not _SEMVER.match(version):
            errors.append(
                ValidationIssue(
                    code="version_invalid",
                    severity="error",
                    path="plugin.json",
                    message=f"plugin.json version {version!r} must be strict semver (X.Y.Z).",
                )
            )
        if not str(manifest.get("description") or "").strip():
            errors.append(
                ValidationIssue(
                    code="description_missing",
                    severity="error",
                    path="plugin.json",
                    message="plugin.json must include a non-empty description.",
                )
            )

        ext = (manifest.get("extensions") or {}).get(NAMESPACE)
        if isinstance(ext, dict):
            unknown_keys = sorted(set(ext) - set(_EXTENSION_FIELDS))
            if unknown_keys:
                errors.append(
                    ValidationIssue(
                        code="extension_unknown_keys",
                        severity="error",
                        path="plugin.json",
                        message=(f"Unknown {NAMESPACE} extension keys: {', '.join(unknown_keys)}."),
                    )
                )
            prefers = ext.get("prefers")
            if isinstance(prefers, dict):
                for field in _PINNED_FIELDS:
                    if prefers.get(field):
                        errors.append(
                            ValidationIssue(
                                code="model_pin",
                                severity="error",
                                path="plugin.json",
                                message=(
                                    f"plugin.json pins prefers.{field}={prefers[field]!r}. "
                                    "Marketplace plugins inherit the session's model and provider."
                                ),
                            )
                        )
            if ext.get("kind") == "pack":
                if not ext.get("members"):
                    errors.append(
                        ValidationIssue(
                            code="pack_empty",
                            severity="error",
                            path="plugin.json",
                            message="A pack plugin must list non-empty members.",
                        )
                    )
                if (plugin_dir / "skills").exists() or (plugin_dir / "mcp.json").exists():
                    errors.append(
                        ValidationIssue(
                            code="pack_has_content",
                            severity="error",
                            path="plugin.json",
                            message="A pack plugin must not ship skills/ or mcp.json.",
                        )
                    )
            for key in ("requires", "members"):
                raw_refs = ext.get(key)
                if isinstance(raw_refs, list):
                    for raw_ref in raw_refs:
                        ref_str = str(raw_ref).strip()
                        if key == "requires" and ref_str:
                            declared_requires.append(ref_str)

    (
        public_plugin_ids,
        skills_by_plugin_id,
        requires_by_plugin_id,
        all_skill_owners,
        public_skill_owner,
    ) = _collect_marketplace_catalog(store, exclude_ref=exclude_ref)

    allowed_public_targets = public_plugin_ids | set(_BUILTIN_ALLOWED_REQUIRES)
    resolved_require_ids: list[str] = []
    if manifest:
        ext = (manifest.get("extensions") or {}).get(NAMESPACE) or {}
        if isinstance(ext, dict):
            for key in ("requires", "members"):
                for raw_ref in ext.get(key) or []:
                    ref_str = str(raw_ref).strip()
                    base = ref_str.split("@", 1)[0]
                    if "/" in base:
                        mkt, pid = base.split("/", 1)
                        if mkt == PRIVATE_MARKETPLACE:
                            errors.append(
                                ValidationIssue(
                                    code="private_dependency",
                                    severity="error",
                                    path="plugin.json",
                                    message=(
                                        f"{key} entry {ref_str!r} depends on your private-local "
                                        "marketplace, which other people do not have."
                                    ),
                                )
                            )
                            continue
                        if not (
                            (mkt == PUBLIC_MARKETPLACE_NAME and pid in public_plugin_ids)
                            or (mkt == BUILTIN_MARKETPLACE and pid in _BUILTIN_ALLOWED_REQUIRES)
                        ):
                            errors.append(
                                ValidationIssue(
                                    code="unknown_dependency",
                                    severity="error",
                                    path="plugin.json",
                                    message=(
                                        f"{key} entry {ref_str!r} is not a plugin in the public "
                                        "marketplace or allowed built-in plugins."
                                    ),
                                )
                            )
                            continue
                        if key == "requires":
                            resolved_require_ids.append(pid)
                    else:
                        if allowed_public_targets and base not in allowed_public_targets:
                            errors.append(
                                ValidationIssue(
                                    code="unknown_dependency",
                                    severity="error",
                                    path="plugin.json",
                                    message=(
                                        f"{key} entry {ref_str!r} is not in the public "
                                        "marketplace or built-in plugins."
                                    ),
                                )
                            )
                            continue
                        if key == "requires":
                            resolved_require_ids.append(base)

    # 3. MCP & tools.json checks (tests/static/test_static.py).
    mcp_path = plugin_dir / "mcp.json"
    if mcp_path.is_file():
        try:
            mcp_data = json.loads(mcp_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            mcp_data = {}
        servers = mcp_data.get("mcpServers") if isinstance(mcp_data, dict) else None
        has_stdio = False
        if isinstance(servers, dict):
            for srv_name, srv in servers.items():
                if not _SERVER_NAME.match(str(srv_name)):
                    errors.append(
                        ValidationIssue(
                            code="mcp_server_name",
                            severity="error",
                            path="mcp.json",
                            message=f"MCP server name {srv_name!r} must match [A-Za-z0-9][A-Za-z0-9-]*.",
                        )
                    )
                if isinstance(srv, dict):
                    if srv.get("type") == "stdio":
                        has_stdio = True
                    args = srv.get("args") or []
                    if (
                        srv.get("command") == "uv"
                        and isinstance(args, list)
                        and "--project" in args
                    ):
                        if not ({"--locked", "--frozen"} & set(map(str, args))):
                            errors.append(
                                ValidationIssue(
                                    code="mcp_uv_unlocked",
                                    severity="error",
                                    path="mcp.json",
                                    message=(
                                        f"MCP server {srv_name!r} runs `uv --project` without "
                                        "`--locked` or `--frozen`."
                                    ),
                                )
                            )
                        idx = args.index("--project")
                        if idx + 1 < len(args):
                            proj = str(args[idx + 1]).replace("${PLUGIN_ROOT}", str(plugin_dir))
                            if not (Path(proj) / "uv.lock").is_file():
                                errors.append(
                                    ValidationIssue(
                                        code="mcp_uv_lock_missing",
                                        severity="error",
                                        path="mcp.json",
                                        message=(
                                            f"MCP server {srv_name!r} project is missing uv.lock."
                                        ),
                                    )
                                )
        if has_stdio:
            tools_path = plugin_dir / "tools.json"
            if not tools_path.is_file():
                errors.append(
                    ValidationIssue(
                        code="tools_manifest_missing",
                        severity="error",
                        path="tools.json",
                        message="Every stdio MCP plugin must ship a tools.json manifest.",
                    )
                )
            else:
                try:
                    tools_data = json.loads(tools_path.read_text(encoding="utf-8"))
                except (OSError, ValueError) as exc:
                    errors.append(
                        ValidationIssue(
                            code="tools_manifest_invalid",
                            severity="error",
                            path="tools.json",
                            message=f"tools.json could not be parsed: {exc}",
                        )
                    )
                else:
                    if manifest and tools_data.get("plugin_version") != manifest.get("version"):
                        errors.append(
                            ValidationIssue(
                                code="tools_version_mismatch",
                                severity="error",
                                path="tools.json",
                                message=(
                                    f"tools.json plugin_version ({tools_data.get('plugin_version')!r}) "
                                    f"must match plugin.json version ({manifest.get('version')!r})."
                                ),
                            )
                        )
                    tool_rows = tools_data.get("tools")
                    tool_names = (
                        [row.get("name") for row in tool_rows if isinstance(row, dict)]
                        if isinstance(tool_rows, list)
                        else []
                    )
                    if not tool_names or len(tool_names) != len(set(tool_names)):
                        errors.append(
                            ValidationIssue(
                                code="tools_manifest_invalid",
                                severity="error",
                                path="tools.json",
                                message="tools.json must declare non-empty, unique tool names.",
                            )
                        )

    # 4. Skills layout, frontmatter & collision checks.
    own_skills: list[str] = []
    skills_dir = plugin_dir / "skills"
    if skills_dir.is_dir():
        for skill_md in sorted(skills_dir.glob("*/SKILL.md")):
            folder_name = skill_md.parent.name
            rel = skill_md.relative_to(plugin_dir).as_posix()
            meta, _ = _read_frontmatter(skill_md)
            if not _SKILL_NAME.match(folder_name):
                errors.append(
                    ValidationIssue(
                        code="skill_name_invalid",
                        severity="error",
                        path=rel,
                        message=(
                            f"Skill folder {folder_name!r} must use lowercase letters, digits, "
                            "and single hyphens."
                        ),
                    )
                )
            elif meta.get("name") != folder_name:
                errors.append(
                    ValidationIssue(
                        code="skill_name_mismatch",
                        severity="error",
                        path=rel,
                        message=(
                            f"Skill frontmatter name {meta.get('name')!r} must match folder "
                            f"{folder_name!r}."
                        ),
                    )
                )
            elif not str(meta.get("description") or "").strip():
                errors.append(
                    ValidationIssue(
                        code="skill_description_missing",
                        severity="error",
                        path=rel,
                        message=f"Skill {folder_name!r} must declare a non-empty description.",
                    )
                )
            else:
                own_skills.append(folder_name)
                existing_owner = public_skill_owner.get(folder_name)
                if existing_owner and existing_owner != plugin_name:
                    errors.append(
                        ValidationIssue(
                            code="skill_collision",
                            severity="error",
                            path=rel,
                            message=(
                                f"Skill {folder_name!r} is already shipped by public marketplace "
                                f"plugin {existing_owner!r}."
                            ),
                        )
                    )

    # 5. Standalone skill-dependency check: every skill named by this plugin must come
    #    from the plugin itself or a dependency declared in `requires` (or always-on core).
    allowed_skills = set(own_skills) | _transitive_skills(
        [*resolved_require_ids, CORE_PLUGIN],
        skills_by_plugin_id,
        requires_by_plugin_id,
    )
    missing_skills_seen: dict[tuple[str, str], dict[str, Any]] = {}

    def record_missing(skill_id: str, rel_path: str, owners: Sequence[str]) -> None:
        key = (skill_id, rel_path)
        if key in missing_skills_seen:
            return
        owner_list = sorted(set(owners))
        if owner_list:
            owner_text = ", ".join(owner_list)
            msg = (
                f"{rel_path} names skill {skill_id!r} (from {owner_text}), which is not part "
                "of this plugin or declared in extensions['ai.iowarp.clio'].requires."
            )
        else:
            msg = (
                f"{rel_path} loads skill {skill_id!r}, which is not part of this plugin or "
                "declared in extensions['ai.iowarp.clio'].requires."
            )
        missing_skills_seen[key] = {
            "skill": skill_id,
            "path": rel_path,
            "owners": owner_list,
        }
        errors.append(
            ValidationIssue(
                code="undeclared_skill_dependency",
                severity="error",
                path=rel_path,
                message=msg,
            )
        )

    for text_path in _iter_plugin_text_files(plugin_dir):
        rel = text_path.relative_to(plugin_dir).as_posix()
        try:
            content = text_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        # Explicit load_skill("...") references.
        for match in _LOAD_SKILL_CALL.finditer(content):
            sid = match.group(1)
            if sid not in allowed_skills:
                record_missing(sid, rel, all_skill_owners.get(sid, ()))
        # YAML frontmatter skills: [...] lists (agents, subagents, prompts, commands).
        if text_path.suffix.lower() == ".md":
            meta, body_start = _read_frontmatter(text_path)
            fm_skills = meta.get("skills")
            if isinstance(fm_skills, list):
                for item in fm_skills:
                    sid = str(item).strip()
                    if sid and sid not in allowed_skills:
                        record_missing(sid, rel, all_skill_owners.get(sid, ()))
            elif isinstance(fm_skills, str) and fm_skills.strip():
                sid = fm_skills.strip()
                if sid not in allowed_skills:
                    record_missing(sid, rel, all_skill_owners.get(sid, ()))
            # Backticked known skill names in Markdown body (catches skills like
            # `pore-statistics`, `read-ct-volume`, `planning` from other plugins).
            body = "\n".join(content.splitlines()[body_start:])
            for match in _BACKTICK_TOKEN.finditer(body):
                token = match.group(1)
                if token in allowed_skills:
                    continue
                owners = all_skill_owners.get(token)
                if owners:
                    record_missing(token, rel, owners)

    # 6. Python model-pin and literal lint checks.
    errors.extend(_python_model_pins(plugin_dir))
    errors.extend(_literal_lint_issues(plugin_dir))

    # Deduplicate identical issues while preserving order.
    dedup_errors: list[ValidationIssue] = []
    seen_errors: set[tuple[str, str, str]] = set()
    for err in errors:
        sig = (err.code, err.path, err.message)
        if sig not in seen_errors:
            seen_errors.add(sig)
            dedup_errors.append(err)

    dedup_warnings: list[ValidationIssue] = []
    seen_warnings: set[tuple[str, str, str]] = set()
    for warn in warnings:
        sig = (warn.code, warn.path, warn.message)
        if sig not in seen_warnings:
            seen_warnings.add(sig)
            dedup_warnings.append(warn)

    return ValidationResult(
        ok=not dedup_errors,
        errors=tuple(dedup_errors),
        warnings=tuple(dedup_warnings),
        own_skills=tuple(own_skills),
        declared_requires=tuple(declared_requires),
        missing_skills=tuple(sorted({str(item["skill"]) for item in missing_skills_seen.values()})),
    )


@dataclass(frozen=True)
class _Submission:
    """What a submission of one plugin sends, and what is said of it before it is approved."""

    packed: Packed
    validation: ValidationResult
    draft: dict[str, str]
    manifest: dict[str, Any]


def _submission(plugin_dir: Path, store: PluginStore, service: PluginService) -> _Submission:
    """Make the package of a private plugin and check it, without changing the plugin.

    What it sends is what ``clio-agent plugin export`` writes
    (:func:`clio_agent.plugins.packager.pack`). What is wrong with the plugin, a credential it
    names included, is among the errors of the validation.
    """
    found: tuple[Finding, ...] = ()
    released = True
    try:
        source = PluginSource.at(plugin_dir)
        released = source.form is SourceForm.released
        declaration = PluginClassReader().read(source)
        packed = pack(declaration, source)
        found = packed.findings if released else (*declaration.findings, *packed.findings)
    except (SourceProblem, ManifestError) as problem:
        packed = Packed({}, findings=(problem.finding,))
        found = packed.findings
    with tempfile.TemporaryDirectory(prefix="clio-submission-") as folder:
        package_dir = plugin_dir
        if packed.files and not released:
            package_dir = Path(folder).resolve() / plugin_dir.name
            for path, file in packed.files.items():
                write_file(package_dir / path, file)
        validation = validate_plugin_for_marketplace(package_dir, store=store, service=service)
        if found:
            issues = [
                ValidationIssue(
                    code=finding.code.value,
                    severity="error",
                    path=finding.file or "plugin.json",
                    message=f"{finding.message} {finding.fix}".strip(),
                )
                for finding in dict.fromkeys(found)
            ]
            validation = replace(validation, ok=False, errors=(*issues, *validation.errors))
        draft = draft_pull_request(package_dir, validation, packed.files)
    manifest = packed.files.get("plugin.json")
    return _Submission(
        packed, validation, draft, dict(json.loads(manifest.data)) if manifest else {}
    )


def _files_to_send(plugin: str, files: PackageFiles) -> PackageFiles:
    """The files of the package by their path in the marketplace, within its limits."""
    if len(files) > _MAX_PLUGIN_FILES:
        raise PublishError(
            422,
            "plugin_too_many_files",
            f"Plugin exceeds the {_MAX_PLUGIN_FILES}-file submission limit.",
        )
    if sum(len(file.data) for file in files.values()) > _MAX_PLUGIN_BYTES:
        raise PublishError(
            422,
            "plugin_too_large",
            "Plugin exceeds the 10 MiB submission size limit.",
        )
    return {f"plugins/{plugin}/{path}": file for path, file in files.items()}


def draft_pull_request(
    plugin_dir: Path, validation: ValidationResult, files: Iterable[str]
) -> dict[str, str]:
    """Draft a clear PR title and Markdown description that the person can edit.

    ``files`` are the ones the submission sends.
    """
    manifest_path = plugin_dir / "plugin.json"
    manifest: dict[str, Any] = {}
    if manifest_path.is_file():
        try:
            loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                manifest = loaded
        except (OSError, ValueError):
            manifest = {}

    name = str(manifest.get("name") or plugin_dir.name)
    version = str(manifest.get("version") or "0.1.0")
    description = str(manifest.get("description") or "").strip()

    files = sorted(files)

    lines = [
        "## Summary",
        "",
        f"Submit the `{name}` plugin (`{version}`) under `plugins/{name}/`.",
    ]
    if description:
        lines.extend(["", description])

    lines.extend(["", "## Included parts", ""])
    if validation.own_skills:
        lines.append(f"- **Skills**: {', '.join(f'`{s}`' for s in validation.own_skills)}")
    if validation.declared_requires:
        lines.append(
            f"- **Declared dependencies (`requires`)**: "
            f"{', '.join(f'`{r}`' for r in validation.declared_requires)}"
        )
    else:
        lines.append("- **Declared dependencies (`requires`)**: none (standalone)")
    if (plugin_dir / "mcp.json").is_file():
        lines.append("- **MCP configuration**: `mcp.json`")
    lines.append(
        f"- **Files ({len(files)})**: {', '.join(f'`{f}`' for f in files[:12])}"
        + (f", and {len(files) - 12} more" if len(files) > 12 else "")
    )

    dep_errors = [err for err in validation.errors if err.code in _DEPENDENCY_ERROR_CODES]
    other_errors = [err for err in validation.errors if err.code not in _DEPENDENCY_ERROR_CODES]
    manifest_blocked = any(err.code in _MANIFEST_BLOCKER_CODES for err in other_errors)
    dep_ok = not dep_errors and not validation.missing_skills and not manifest_blocked

    checks: list[str] = []
    if validation.ok:
        checks.append(
            "- [x] `plugin.json` and Agent Plugins 1.0.0 pre-submission validation passed"
        )
    elif other_errors:
        checks.append(
            "- [ ] `plugin.json` and Agent Plugins 1.0.0 pre-submission validation failed "
            f"({len(other_errors)} error(s))"
        )
    else:
        checks.append(
            "- [ ] Pre-submission validation failed (resolve dependency errors before submitting)"
        )

    if dep_ok:
        checks.append("- [x] Standalone skill dependency check passed")
    elif manifest_blocked:
        checks.append(
            "- [ ] Standalone skill dependency check incomplete (fix manifest errors first)"
        )
    else:
        issue_count = len(dep_errors) or len(validation.missing_skills)
        checks.append(f"- [ ] Standalone skill dependency check failed ({issue_count} issue(s))")

    if validation.ok:
        checks.append(
            "- [ ] Reviewed and approved for submission from CLIO's Extensions UI "
            "(not yet submitted)"
        )
    else:
        checks.append(
            "- [ ] Not ready for submission from CLIO's Extensions UI (fix validation errors first)"
        )

    if any(warn.code in _UNTRUSTED_CHECK_CODES for warn in validation.warnings):
        checks.append(
            "- [ ] Full Python validation did not run locally "
            "(plugin is untrusted; static and Python syntax checks ran only)"
        )
    lines.extend(["", "## Pre-submission checks", "", *checks])

    return {
        "title": f"feat({name}): add {name} plugin ({version})",
        "body": "\n".join(lines) + "\n",
    }


def _records_path(store: PluginStore) -> Path:
    return _local_root(store) / SUBMISSION_RECORD_FILE


def _read_records(store: PluginStore) -> dict[str, dict[str, Any]]:
    path = _records_path(store)
    if not path.is_file():
        return {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_record(store: PluginStore, plugin_name: str, record: dict[str, Any]) -> None:
    path = _records_path(store)
    path.parent.mkdir(parents=True, exist_ok=True)
    records = _read_records(store)
    records[plugin_name] = record
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(records, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def _check_upstream_name(
    client: httpx.Client,
    token: str,
    name: str,
    *,
    target_repo: str,
    target_branch: str,
) -> tuple[bool | None, str]:
    """Check whether ``plugins/<name>`` already exists on the public marketplace base branch."""
    url = f"{_API}/repos/{target_repo}/contents/plugins/{name}"
    response = client.get(url, headers=_headers(token), params={"ref": target_branch})
    if response.status_code == 404:
        return True, ""
    if response.status_code == 200:
        return (
            False,
            f"The plugin name '{name}' is already taken in {target_repo} "
            f"(plugins/{name} already exists on {target_branch}).",
        )
    return None, _github_message(response)


def _refresh_pr_state(
    client: httpx.Client,
    token: str,
    record: dict[str, Any],
) -> dict[str, Any]:
    """Refresh a saved PR record's live state from GitHub."""
    pr_number = record.get("pr_number")
    repo = str(record.get("target_repo") or _target_repo())
    if not isinstance(pr_number, int) or pr_number <= 0:
        return record
    response = client.get(f"{_API}/repos/{repo}/pulls/{pr_number}", headers=_headers(token))
    if response.status_code != 200:
        return {
            **record,
            "refresh_error": _github_message(response),
        }
    data = response.json()
    merged = bool(data.get("merged"))
    raw_state = str(data.get("state") or record.get("state") or "open")
    effective_state = "merged" if merged else raw_state
    return {
        **record,
        "pr_url": str(data.get("html_url") or record.get("pr_url") or ""),
        "title": str(data.get("title") or record.get("title") or ""),
        "state": effective_state,
        "merged": merged,
        "draft": bool(data.get("draft")),
        "refreshed_at": datetime.now(UTC).isoformat(),
        "refresh_error": "",
    }


def _ensure_fork(
    client: httpx.Client,
    token: str,
    login: str,
    *,
    target_repo: str,
    target_branch: str,
    upstream_sha: str,
) -> tuple[str, str, str]:
    """Ensure a fork exists under ``login`` and return ``(fork_full_name, base_sha, base_tree_sha)``."""
    headers = _headers(token)
    repo_name = target_repo.split("/", 1)[1]
    fork_full_name = ""

    # Check if the user already has a fork at <login>/<repo_name> first.
    existing = client.get(f"{_API}/repos/{login}/{repo_name}", headers=headers)
    if existing.status_code == 200:
        info = existing.json()
        parent_name = str((info.get("parent") or {}).get("full_name") or "")
        if info.get("fork") and parent_name.lower() == target_repo.lower():
            fork_full_name = str(info.get("full_name") or f"{login}/{repo_name}")

    if not fork_full_name:
        fork_resp = client.post(
            f"{_API}/repos/{target_repo}/forks",
            headers=headers,
            json={"default_branch_only": False},
        )
        if fork_resp.status_code not in (200, 201, 202):
            raise PublishError(
                fork_resp.status_code if 400 <= fork_resp.status_code < 600 else 502,
                "fork_failed",
                _github_message(fork_resp),
            )
        fork_data = fork_resp.json()
        fork_full_name = str(fork_data.get("full_name") or f"{login}/{repo_name}")

    # Wait until the fork's Git database and target branch are accessible.
    deadline = time.monotonic() + _FORK_READY_TIMEOUT_S
    base_sha = ""
    last_error = ""
    while time.monotonic() < deadline:
        ref_resp = client.get(
            f"{_API}/repos/{fork_full_name}/git/ref/heads/{target_branch}",
            headers=headers,
        )
        if ref_resp.status_code == 200:
            base_sha = str((ref_resp.json().get("object") or {}).get("sha") or "")
            break
        if ref_resp.status_code in (404, 409):
            # Try creating the branch ref from upstream_sha if default_branch_only fork missed it.
            create_ref = client.post(
                f"{_API}/repos/{fork_full_name}/git/refs",
                headers=headers,
                json={"ref": f"refs/heads/{target_branch}", "sha": upstream_sha},
            )
            if create_ref.status_code in (200, 201):
                base_sha = upstream_sha
                break
            last_error = _github_message(ref_resp)
            time.sleep(1.5)
            continue
        last_error = _github_message(ref_resp)
        break

    if not base_sha:
        raise PublishError(
            502,
            "fork_not_ready",
            last_error
            or f"Fork {fork_full_name} did not become ready with branch {target_branch}.",
        )

    # Sync the fork's target branch with upstream so the PR diff contains only the new plugin.
    sync_resp = client.post(
        f"{_API}/repos/{fork_full_name}/merge-upstream",
        headers=headers,
        json={"branch": target_branch},
    )
    if sync_resp.status_code == 200:
        refreshed = client.get(
            f"{_API}/repos/{fork_full_name}/git/ref/heads/{target_branch}",
            headers=headers,
        )
        if refreshed.status_code == 200:
            base_sha = str((refreshed.json().get("object") or {}).get("sha") or base_sha)

    commit_resp = client.get(
        f"{_API}/repos/{fork_full_name}/git/commits/{base_sha}",
        headers=headers,
    )
    if commit_resp.status_code != 200:
        raise PublishError(
            commit_resp.status_code if 400 <= commit_resp.status_code < 600 else 502,
            "fork_commit_unreadable",
            _github_message(commit_resp),
        )
    tree_sha = str((commit_resp.json().get("tree") or {}).get("sha") or "")
    if not tree_sha:
        raise PublishError(502, "fork_commit_unreadable", "Fork base commit has no tree SHA.")
    return fork_full_name, base_sha, tree_sha


def _commit_plugin_to_fork_branch(
    client: httpx.Client,
    token: str,
    *,
    fork_full_name: str,
    base_sha: str,
    base_tree_sha: str,
    branch_prefix: str,
    files: PackageFiles,
    commit_message: str,
) -> tuple[str, str]:
    """Create blobs, an additive tree over ``base_tree_sha``, a commit, and a new branch ref."""
    headers = _headers(token)
    tree_entries: list[dict[str, str]] = []
    for rel_path, file in sorted(files.items()):
        blob_resp = client.post(
            f"{_API}/repos/{fork_full_name}/git/blobs",
            headers=headers,
            json={
                "content": base64.b64encode(file.data).decode("ascii"),
                "encoding": "base64",
            },
        )
        if blob_resp.status_code not in (200, 201):
            raise PublishError(
                blob_resp.status_code if 400 <= blob_resp.status_code < 600 else 502,
                "github_blob_failed",
                _github_message(blob_resp),
            )
        blob_sha = str(blob_resp.json().get("sha") or "")
        tree_entries.append(
            {
                "path": rel_path,
                "mode": "100755" if file.executable else "100644",
                "type": "blob",
                "sha": blob_sha,
            }
        )

    tree_resp = client.post(
        f"{_API}/repos/{fork_full_name}/git/trees",
        headers=headers,
        json={"base_tree": base_tree_sha, "tree": tree_entries},
    )
    if tree_resp.status_code not in (200, 201):
        raise PublishError(
            tree_resp.status_code if 400 <= tree_resp.status_code < 600 else 502,
            "github_tree_failed",
            _github_message(tree_resp),
        )
    new_tree_sha = str(tree_resp.json().get("sha") or "")

    commit_resp = client.post(
        f"{_API}/repos/{fork_full_name}/git/commits",
        headers=headers,
        json={
            "message": commit_message,
            "tree": new_tree_sha,
            "parents": [base_sha],
        },
    )
    if commit_resp.status_code not in (200, 201):
        raise PublishError(
            commit_resp.status_code if 400 <= commit_resp.status_code < 600 else 502,
            "github_commit_failed",
            _github_message(commit_resp),
        )
    new_commit_sha = str(commit_resp.json().get("sha") or "")

    # Try clean branch name first; append a short suffix if the fork already has it.
    branch = branch_prefix
    for attempt in range(3):
        if attempt > 0:
            branch = f"{branch_prefix}-{secrets.token_hex(3)}"
        ref_resp = client.post(
            f"{_API}/repos/{fork_full_name}/git/refs",
            headers=headers,
            json={"ref": f"refs/heads/{branch}", "sha": new_commit_sha},
        )
        if ref_resp.status_code in (200, 201):
            return branch, new_commit_sha
        if ref_resp.status_code == 422 and "already exists" in _github_message(ref_resp).lower():
            continue
        raise PublishError(
            ref_resp.status_code if 400 <= ref_resp.status_code < 600 else 502,
            "github_branch_failed",
            _github_message(ref_resp),
        )
    raise PublishError(409, "github_branch_failed", f"Could not create branch {branch!r} on fork.")


def _left_out(packed: Packed) -> list[dict[str, str]]:
    """What of the plugin's folder is not sent, and why, for the person who approves."""
    return [{"path": row.path, "reason": row.reason.value} for row in packed.left_out]


def submission_status(app: FastAPI, plugin_name: str, *, refresh: bool = True) -> dict[str, Any]:
    """Return validation, name availability, CLIO's PR draft, and any recorded PR state."""
    service = plugin_service(app)
    service.ready()
    store = service.store
    try:
        plugin_dir = _plugin_dir(store, plugin_name)
    except PublishError as exc:
        raise publish_error(exc) from exc

    prepared = _submission(plugin_dir, store, service)
    manifest = prepared.manifest
    signed_in, account_name = github_vault_account(app)
    target_repo = _target_repo()
    target_branch = _target_branch()

    name_available: bool | None = None
    name_check_error = ""
    saved = _read_records(store).get(plugin_dir.name)
    submission = dict(saved) if isinstance(saved, dict) else None

    if signed_in:
        try:
            token = github_vault_token(app)
            with httpx.Client(timeout=_TIMEOUT_S) as client:
                if not account_name:
                    user_resp = client.get(f"{_API}/user", headers=_headers(token))
                    if user_resp.status_code == 200:
                        account_name = str(user_resp.json().get("login") or "")
                name_available, name_check_error = _check_upstream_name(
                    client,
                    token,
                    plugin_dir.name,
                    target_repo=target_repo,
                    target_branch=target_branch,
                )
                if submission is not None and refresh:
                    refreshed = _refresh_pr_state(client, token, submission)
                    if refreshed != submission:
                        _write_record(store, plugin_dir.name, refreshed)
                    submission = refreshed
        except (PermissionError, httpx.HTTPError) as exc:
            name_check_error = str(exc)

    return {
        "plugin": {
            "name": plugin_dir.name,
            "ref": f"{PRIVATE_MARKETPLACE}/{plugin_dir.name}",
            "version": str(manifest.get("version") or ""),
            "description": str(manifest.get("description") or ""),
        },
        "target_repo": target_repo,
        "target_branch": target_branch,
        "github": {
            "signed_in": signed_in,
            "account_name": account_name,
            "account_url": account_url(),
        },
        "validation": prepared.validation.to_dict(),
        "files": list(prepared.packed.files),
        "left_out": _left_out(prepared.packed),
        "name_available": name_available,
        "name_check_error": name_check_error,
        "draft": prepared.draft,
        "submission": submission,
    }


def submit_to_marketplace(
    app: FastAPI,
    plugin_name: str,
    *,
    title: str,
    body: str,
    approved: bool,
) -> dict[str, Any]:
    """Fork (if needed), push ``plugins/<name>/`` on a branch, and open a PR after approval."""
    if not approved:
        raise publish_error(
            PublishError(
                422,
                "approval_required",
                "Confirm and approve the pull request before submitting to the public marketplace.",
            )
        )
    cleaned_title = title.strip()
    cleaned_body = body.strip()
    if not cleaned_title:
        raise publish_error(
            PublishError(422, "title_required", "Enter a pull request title before submitting.")
        )
    if not cleaned_body:
        raise publish_error(
            PublishError(
                422, "body_required", "Enter a pull request description before submitting."
            )
        )

    service = plugin_service(app)
    service.ready()
    store = service.store
    try:
        plugin_dir = _plugin_dir(store, plugin_name)
    except PublishError as exc:
        raise publish_error(exc) from exc

    prepared = _submission(plugin_dir, store, service)
    validation = prepared.validation
    if not validation.ok:
        summary = "; ".join(err.message for err in validation.errors[:3])
        if len(validation.errors) > 3:
            summary += f" (+{len(validation.errors) - 3} more)"
        raise publish_error(
            PublishError(
                422,
                "validation_failed",
                summary,
                details={
                    "errors": [asdict(err) for err in validation.errors],
                    "validation": validation.to_dict(),
                },
            )
        )

    try:
        token = github_vault_token(app)
    except PermissionError as exc:
        raise publish_error(
            PublishError(
                409,
                "github_sign_in_required",
                "Sign in to GitHub in CLIO to submit a plugin to the public marketplace.",
            )
        ) from exc

    target_repo = _target_repo()
    target_branch = _target_branch()

    try:
        files = _files_to_send(plugin_dir.name, prepared.packed.files)
        version = str(prepared.manifest.get("version") or "0.1.0")

        with httpx.Client(timeout=_TIMEOUT_S) as client:
            headers = _headers(token)
            user_resp = client.get(f"{_API}/user", headers=headers)
            if user_resp.status_code != 200:
                raise PublishError(
                    user_resp.status_code if 400 <= user_resp.status_code < 600 else 502,
                    "github_auth_failed",
                    _github_message(user_resp),
                )
            login = str(user_resp.json().get("login") or "").strip()
            if not login:
                raise PublishError(
                    502, "github_auth_failed", "GitHub did not return an account login."
                )

            available, name_err = _check_upstream_name(
                client,
                token,
                plugin_dir.name,
                target_repo=target_repo,
                target_branch=target_branch,
            )
            if available is False:
                raise PublishError(409, "name_taken", name_err)
            if available is None and name_err:
                raise PublishError(502, "upstream_check_failed", name_err)

            upstream_ref = client.get(
                f"{_API}/repos/{target_repo}/git/ref/heads/{target_branch}",
                headers=headers,
            )
            if upstream_ref.status_code != 200:
                raise PublishError(
                    upstream_ref.status_code if 400 <= upstream_ref.status_code < 600 else 502,
                    "upstream_branch_failed",
                    _github_message(upstream_ref),
                )
            upstream_sha = str((upstream_ref.json().get("object") or {}).get("sha") or "")

            fork_full_name, base_sha, base_tree_sha = _ensure_fork(
                client,
                token,
                login,
                target_repo=target_repo,
                target_branch=target_branch,
                upstream_sha=upstream_sha,
            )
            fork_owner = fork_full_name.split("/", 1)[0]
            target_owner = target_repo.split("/", 1)[0]

            branch_prefix = f"submit-plugin/{plugin_dir.name}-{version}"
            branch, commit_sha = _commit_plugin_to_fork_branch(
                client,
                token,
                fork_full_name=fork_full_name,
                base_sha=base_sha,
                base_tree_sha=base_tree_sha,
                branch_prefix=branch_prefix,
                files=files,
                commit_message=f"feat({plugin_dir.name}): submit {plugin_dir.name} plugin ({version})",
            )

            pr_head = (
                branch if fork_owner.lower() == target_owner.lower() else f"{fork_owner}:{branch}"
            )
            pr_resp = client.post(
                f"{_API}/repos/{target_repo}/pulls",
                headers=headers,
                json={
                    "title": cleaned_title,
                    "body": cleaned_body,
                    "head": pr_head,
                    "base": target_branch,
                    "maintainer_can_modify": True,
                },
            )
            if pr_resp.status_code not in (200, 201):
                raise PublishError(
                    pr_resp.status_code if 400 <= pr_resp.status_code < 600 else 502,
                    "pull_request_failed",
                    _github_message(pr_resp),
                )
            pr_data = pr_resp.json()
            now_iso = datetime.now(UTC).isoformat()
            record = {
                "plugin": plugin_dir.name,
                "version": version,
                "target_repo": target_repo,
                "base_branch": target_branch,
                "fork_repo": fork_full_name,
                "head_branch": branch,
                "commit": commit_sha,
                "pr_number": int(pr_data["number"]),
                "pr_url": str(pr_data.get("html_url") or ""),
                "title": str(pr_data.get("title") or cleaned_title),
                "state": "merged" if pr_data.get("merged") else str(pr_data.get("state") or "open"),
                "merged": bool(pr_data.get("merged")),
                "draft": bool(pr_data.get("draft")),
                "submitted_by": login,
                "submitted_at": now_iso,
                "refreshed_at": now_iso,
                "refresh_error": "",
            }
            _write_record(store, plugin_dir.name, record)
    except PublishError as exc:
        raise publish_error(exc) from exc
    except httpx.HTTPError as exc:
        raise publish_error(
            PublishError(502, "github_unavailable", f"GitHub could not be reached: {exc}")
        ) from exc

    return {
        "submission": record,
        "validation": validation.to_dict(),
        "left_out": _left_out(prepared.packed),
    }
