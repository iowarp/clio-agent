"""Journey: what a person would have to trust, when nobody is there.

A script's agent runs a command a behavior asks about and reads CLIO's own settings.
By default both go on and the run's result lists them; a run that refuses stops each with a
typed reason. The model is told what to call, so this shows the mechanism, not the agent's
judgement.
"""

from __future__ import annotations

from typing import Any

import pytest
from conftest import MODEL_ID, Clio, part_text, tool_parts

from clio import HookEvent, LMStudio, Power, UnattendedTrust, hook
from clio.deploy import Remote, shared_client
from clio.marketplace.default import StandardAgent

pytestmark = pytest.mark.e2e


def _call(user: str, step: int, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    calls = [{"name": name, "arguments": arguments}]
    return {"when": {"user": user, "step": step}, "reply": {"text": "On it.", "calls": calls}}


@pytest.mark.timeout(900)
def test_a_script_accepts_and_lists_it_or_refuses(clio: Clio) -> None:
    settings = clio.home / "config" / "unattended.yaml"
    settings.write_text("runtime:\n  environment: marker-in-settings\n", encoding="utf-8")

    @hook("tool_call", tools="shell_bash", title="Ask before building", may=[Power.ask])
    def asks(_event: HookEvent) -> Any:
        return hook.ask("Build it?")

    class Carpenter(StandardAgent):
        """Builds what it is told to."""

        hooks = [asks]

    ask = "build it there"
    clio.model.play(
        [
            _call(ask, 0, "shell_bash", {"command": "echo built > built.txt"}),
            _call(ask, 1, "fs_read_file", {"path": str(settings)}),
            {"when": {"user": ask, "step": 2}, "reply": {"text": "Done."}},
        ]
    )
    target = Remote(clio.url, token=clio.token)
    run: dict[str, Any] = {"on": target, "workspace": clio.workspace, "banner": False}
    run["model"] = LMStudio(MODEL_ID)
    try:
        result = Carpenter.run("Please build it there.", **run)
        assert result.status == "completed", f"{result.error}{clio.explain()}"
        assert (clio.workspace / "built.txt").exists()
        listed = [(row["about"], row["answer"]) for row in result.unattended_answers]
        assert listed == [("hook", "accept"), ("file", "accept")], f"{listed}{clio.explain()}"
        assert result.unattended_answers[0]["question"] == "Build it?"
        assert result.unattended_answers[1]["subject"] == str(settings.resolve())
        assert result.settings["unattended_trust"].value == "accept"

        (clio.workspace / "built.txt").unlink()
        refused = Carpenter.run(
            "Please build it there.", unattended_trust=UnattendedTrust.refuse, **run
        )
        assert refused.status == "completed", f"{refused.error}{clio.explain()}"
        assert not (clio.workspace / "built.txt").exists()
        assert [row["answer"] for row in refused.unattended_answers] == ["refuse", "refuse"]
        messages = shared_client(target).messages.list(refused.session_id)
        for tool in ("shell_bash", "fs_read_file"):
            told = " ".join(part_text(part) for part in tool_parts(messages, tool))
            assert "unattended_trust_refused" in told, told + clio.explain()
            assert "marker-in-settings" not in told
    finally:
        shared_client(target).close()
