"""Test helper: the person's read rules with reading anywhere turned off."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from clio_agent.runtime import read_rules


def turn_off_read_anywhere(monkeypatch: pytest.MonkeyPatch, folder: Path) -> Path:
    """Remove the shipped "read anywhere" rule, as a person does in Settings > Permissions.

    Reading anywhere is on by default, so a read outside the permitted folders asks for its
    folder only once that rule is gone. The stored-secrets Block rule stays, and both shipped
    rules are recorded as seeded so the defaults do not come back.
    """
    path = folder / "read-rules-permission-policies.json"
    secrets = {
        "kind": read_rules.KIND_FS_READ,
        "path_pattern": read_rules.STORED_SECRETS,
        "action": "deny",
        "metadata": {
            "default_id": read_rules.READ_SECRETS_ID,
            "reason": read_rules.SECRETS_REASON,
        },
    }
    seeded = {rule.rule_id: "test" for rule in read_rules.DEFAULT_READ_RULES}
    path.write_text(
        json.dumps({"policies": [secrets], "seeded_default_rules": seeded}), encoding="utf-8"
    )
    monkeypatch.setenv(read_rules.POLICIES_ENV, str(path))
    assert not read_rules.reads_anywhere()
    return path
