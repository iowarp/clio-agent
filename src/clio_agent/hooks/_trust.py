"""Whether an entry of ``hooks.json`` is still what was trusted.

An entry is code. A project's may be rewritten by a ``git pull``, and new behaviour must not
run under an old approval. So each entry has a fingerprint of its declaration and of the files
its command names, kept by id in a small file beside the hooks file:

* the same fingerprint: it runs;
* another one: it does not, until the new content is approved, and
  ``hook_untrusted_content_changed`` is recorded;
* an id never seen: it is trusted, and its fingerprint kept.

A plugin's hooks are trusted with their plugin, and an administrator's always run: neither is
kept here.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path
from typing import Any

from clio_agent.hooks._hook import TRUSTED, Hook
from clio_agent.hooks._reasons import record_hook_reason

logger = logging.getLogger(__name__)

UNTRUSTED = "untrusted"
CONTENT_CHANGED = "hook_untrusted_content_changed"


def evaluate_trust(hooks: Iterable[Hook], *, store: Path) -> list[Hook]:
    """``hooks`` with their fingerprint and whether they are trusted, by the file ``store``."""

    known = _read(store)
    before = dict(known)
    result: list[Hook] = []
    for hook in hooks:
        fingerprint = fingerprint_of(hook)
        if hook.administrators:
            # Theirs to change: a person's own record does not hold it back.
            result.append(replace(hook, fingerprint=fingerprint, trust=TRUSTED))
            continue
        trusted = known.setdefault(hook.id, fingerprint) == fingerprint
        if not trusted:
            record_hook_reason(CONTENT_CHANGED, hook_id=hook.id, event="", scope=hook.scope)
        trust = TRUSTED if trusted else UNTRUSTED
        result.append(replace(hook, fingerprint=fingerprint, trust=trust))
    if known != before:
        _write(store, known)
    return result


def fingerprint_of(hook: Hook) -> str:
    """The digest of what ``hook`` declares and of the files its command names."""

    digest = hashlib.sha256()
    digest.update(json.dumps(_declared(hook), sort_keys=True).encode("utf-8"))
    digest.update(b"\x1e")
    for blob in _files(hook):
        digest.update(blob)
        digest.update(b"\x1e")
    return digest.hexdigest()


def _declared(hook: Hook) -> dict[str, Any]:
    """What decides what the hook does and when. ``enabled`` is not in it: switching an entry
    on or off changes nothing about it."""

    match = hook.match
    return {
        "id": hook.id,
        "on": sorted(hook.on),
        "scope": hook.scope,
        "match": {
            "tool": match.tool.pattern if match.tool is not None else None,
            "annotations": dict(sorted(match.annotations.items())),
            "args_pattern": match.args_pattern.pattern if match.args_pattern is not None else None,
        },
        # ``url`` and ``prompt`` are always empty; without them entries that were trusted
        # before would all have a new fingerprint.
        "run": {
            "type": str(hook.run.kind),
            "command": hook.run.command,
            "args": list(hook.run.args),
            "url": "",
            "prompt": "",
        },
        "timeout_ms": round((hook.timeout or 0) * 1000),
        "fail_closed": hook.fail_closed,
        "loop_limit": hook.loop_limit,
        **({"env": sorted(hook.env)} if hook.env else {}),
    }


def _files(hook: Hook) -> Iterable[bytes]:
    """The content of each file the command line names; a mark for a word that is no file."""

    for word in filter(None, (hook.run.command, *hook.run.args)):
        name = word.encode("utf-8", "replace")
        try:
            path = Path(word)
            yield path.read_bytes() if path.is_file() else b"\x00missing:" + name
        except OSError:
            yield b"\x00unreadable:" + name


def _read(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("[clio-hooks] the hook trust file %s cannot be read: %r", path, exc)
        return {}
    if not isinstance(data, dict):
        logger.warning("[clio-hooks] the hook trust file %s holds no object", path)
        return {}
    return {str(key): value for key, value in data.items() if isinstance(value, str)}


def _write(path: Path, known: dict[str, str]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(known, indent=2, sort_keys=True), encoding="utf-8")
    except OSError as exc:
        # The next start then cannot tell a changed entry from a new one.
        logger.warning("[clio-hooks] the hook trust file %s cannot be written: %r", path, exc)


__all__ = ["UNTRUSTED", "evaluate_trust", "fingerprint_of"]
