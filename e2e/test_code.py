"""Journey: approve a Code edit in isolation, review it, and land it on main.

Only the model is scripted. The server launches the real fx ACP engine, either the
development build named by CLIO_FX_BIN or the verified release in a private cache.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import MODEL_ID, Clio, tool_turn, wait_for

pytestmark = pytest.mark.e2e


def _prepare_code_repo(
    own_clio: Callable[..., Clio], monkeypatch: pytest.MonkeyPatch
) -> tuple[Clio, Path, Path, str]:
    """Start a private server config with fx and an initialized calculator git repo."""
    for key in list(os.environ):
        if key.startswith("GIT_"):
            monkeypatch.delenv(key)
    clio = own_clio(extra_env={"GIT_CONFIG_GLOBAL": os.devnull})
    fx = (
        os.environ.get("CLIO_FX_BIN")
        or subprocess.check_output(
            [sys.executable, "-m", "clio_agent.gact.acp", "--cache-root", str(clio.root)],
            env=clio.env(),
            text=True,
        ).strip()
    )
    clio.extra_env["CLIO_FX_BIN"] = str(Path(fx).expanduser().resolve(strict=True))

    repo = clio.workspace / "calculator"
    repo.mkdir()
    original = "def add(a, b):\n    return a - b\n"
    source = repo / "calc.py"
    source.write_text(original, encoding="utf-8")
    for args in (
        ["init", "-b", "main"],
        ["config", "user.name", "CLIO Tester"],
        ["config", "user.email", "tester@example.org"],
        ["add", "calc.py"],
        ["commit", "-m", "Add calculator"],
    ):
        subprocess.run(["git", *args], cwd=repo, env=clio.env(), check=True)
    return clio, repo, source, original


# Boots a private server and clio-core, and provisions fx on a cold runner.
@pytest.mark.timeout(600)
@pytest.mark.skipif(sys.platform == "win32", reason="fx needs a Linux worktree under WSL2")
def test_approve_review_and_land(
    own_clio: Callable[..., Clio], monkeypatch: pytest.MonkeyPatch
) -> None:
    clio, repo, source, original = _prepare_code_repo(own_clio, monkeypatch)
    corrected = original.replace("a - b", "a + b")

    clio.model.play(
        tool_turn(
            "addition",
            "edit_file",
            {"path": "calc.py", "old_string": "return a - b", "new_string": "return a + b"},
            say="Fixing the operator.",
            then="{{tool_result}}",
        )
    )
    clio.start()
    thread = clio.post(
        "/v1/code/sessions",
        {
            "repo_path": str(repo),
            "create_worktree": True,
            "engine_id": "fx",
            "model": {"provider_id": "lm_studio", "model_id": MODEL_ID},
            "approval_mode": "ask",
        },
    )
    sid = thread["id"]
    code = f"/v1/code/sessions/{sid}"
    interactions = f"/v1/sessions/{sid}/interactions"
    edited = Path(thread["metadata"]["code"]["worktree_path"]) / "calc.py"
    clio.post(f"{code}/turns", {"prompt": "Fix addition in calc.py.", "wait": False})

    [card] = wait_for(lambda: clio.get(interactions)["interactions"], 60, "the edit approval")
    assert card["kind"] == "permission" and card["status"] == "pending"
    assert card["payload"]["tool_call"]["input"]["path"] == "calc.py"
    assert edited.read_text(encoding="utf-8") == original
    clio.post(f"{interactions}/{card['id']}/respond", {"action": "allow"})
    wait_for(lambda: clio.get(f"/v1/sessions/{sid}")["status"] == "idle", 60, "the Code turn")

    assert edited.read_text(encoding="utf-8") == corrected, clio.explain()
    diff = clio.get(f"{code}/git/diff")["diff_text"]
    assert "-    return a - b" in diff and "+    return a + b" in diff
    commit = clio.post(f"{code}/git/commit", {"message": "Fix addition"})
    assert commit["files_changed"] == ["calc.py"]
    assert source.read_text(encoding="utf-8") == original

    land = clio.post(f"{code}/git/land", {})
    assert land["landed"] and land["base_branch"] == "main", land
    assert source.read_text(encoding="utf-8") == corrected
    assert not clio.get(f"{code}/git/status")["files"]


# Boots a private server and exercises the headless CLI over real SSE and fx.
@pytest.mark.timeout(600)
@pytest.mark.skipif(sys.platform == "win32", reason="fx needs a Linux worktree under WSL2")
def test_headless_cli_stream_resume_and_jsonl(
    own_clio: Callable[..., Clio], monkeypatch: pytest.MonkeyPatch
) -> None:
    clio, repo, source, original = _prepare_code_repo(own_clio, monkeypatch)
    corrected = original.replace("a - b", "a + b")
    with_mul = corrected + "\ndef mul(a, b):\n    return a * b\n"

    clio.model.play(
        tool_turn(
            "addition",
            "edit_file",
            {"path": "calc.py", "old_string": "return a - b", "new_string": "return a + b"},
            say="Fixing addition.",
            then="Fixed addition.",
        )
    )
    clio.start()

    cli_env = {**clio.env(), "CLIO_GACT_BEARER_TOKEN": clio.token, "NO_COLOR": "1"}

    def run_cli(*argv: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-P", "-m", "clio_agent.ui.code_cli", *argv],
            cwd=repo,
            env=cli_env,
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )

    # 1. One-shot streamed run with --json (JSONL) in the cwd repository.
    first = run_cli(
        "--url",
        clio.url,
        "--model",
        f"lm_studio/{MODEL_ID}",
        "--engine",
        "fx",
        "--json",
        "Fix addition in calc.py.",
    )
    assert first.returncode == 0, first.stdout + "\n" + first.stderr + clio.explain()
    events = [json.loads(line) for line in first.stdout.splitlines() if line.strip()]
    types = [ev["type"] for ev in events]
    assert "thread" in types and "text.delta" in types and "tool" in types and types[-1] == "result"
    streamed_text = "".join(ev["text"] for ev in events if ev["type"] == "text.delta")
    assert "Fixed addition." in streamed_text, events
    tool_events = [ev for ev in events if ev["type"] == "tool"]
    assert any(ev["state"] == "succeeded" and "calc.py" in ev["target"] for ev in tool_events), (
        tool_events
    )
    final = events[-1]["result"]
    assert (final["schema"], final["version"], final["outcome"], final["exit_code"]) == (
        "clio.code.run",
        1,
        "succeeded",
        0,
    )
    sid = final["thread"]["session_id"]
    worktree_calc = Path(final["thread"]["worktree_path"]) / "calc.py"
    assert worktree_calc.read_text(encoding="utf-8") == corrected
    assert source.read_text(encoding="utf-8") == original

    # 2. Thread listing and prefix-resolved diff.
    listed = run_cli("ls", "--url", clio.url, "--output-format", "json")
    assert listed.returncode == 0, listed.stderr
    assert any(row["id"] == sid for row in json.loads(listed.stdout)["sessions"])
    diff = run_cli("diff", sid[:10], "--url", clio.url)
    assert diff.returncode == 0, diff.stderr
    assert "-    return a - b" in diff.stdout and "+    return a + b" in diff.stdout

    # 3. Follow-up turn via resume (human streamed text output).
    clio.model.play(
        tool_turn(
            "multiply",
            "edit_file",
            {
                "path": "calc.py",
                "old_string": "return a + b\n",
                "new_string": "return a + b\n\ndef mul(a, b):\n    return a * b\n",
            },
            say="Adding multiply.",
            then="Added multiply.",
        )
    )
    follow = run_cli("resume", sid, "Add multiply to calc.py.", "--url", clio.url)
    assert follow.returncode == 0, follow.stdout + "\n" + follow.stderr + clio.explain()
    assert "Added multiply." in follow.stdout
    assert "calc.py" in follow.stdout
    assert sid in follow.stdout
    assert worktree_calc.read_text(encoding="utf-8") == with_mul

    # 4. Land the worktree branch onto main through the CLI.
    landed = run_cli("land", sid, "--commit", "-m", "Fix add and add mul", "--url", clio.url)
    assert landed.returncode == 0, landed.stdout + "\n" + landed.stderr
    assert source.read_text(encoding="utf-8") == with_mul
