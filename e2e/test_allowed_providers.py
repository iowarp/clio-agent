"""Journey: an organization allows one model provider, and nothing runs on another.

A real server under a managed policy file, with the scripted model behind the provider the
policy allows (LM Studio). The subagent case proves the mechanism with a model told to start
the subagent; it says nothing about the agent's own choices.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import MODEL_ID, Clio, tool_turn, wait_for

from clio import Conversation, LMStudio, Ollama
from clio.deploy import Remote, shared_client
from clio.marketplace.default import Standard, delegation
from clio_agent.client.model_check import ProviderNotAllowed

pytestmark = pytest.mark.e2e


class Worker(Standard):
    """Does what the script asks."""

    conversation = Conversation.coding


def _allow(path: Path, *providers: str) -> None:
    models = {"require_approved_providers": True, "allowed_providers": list(providers)}
    profile = {"profile_id": "lab", "name": "Lab", "version": "1", "reason": "Set by IT"}
    path.write_text(json.dumps({**profile, "models": models}), encoding="utf-8")


# Boots one real server (clio-core daemon included) and runs three turns.
@pytest.mark.timeout(900)
def test_only_the_allowed_provider_runs(own_clio: Callable[..., Clio], tmp_path: Path) -> None:
    policy = tmp_path / "policy.json"
    _allow(policy, "lm_studio")
    explore = delegation.subagents.explore
    clio = own_clio(
        extra_env={
            "CLIO_MANAGED_POLICY_PATH": str(policy),
            # Chosen before the policy came: the explore subagent's own model.
            "CLIO_FLEET_JUDGES": json.dumps(
                {explore.name: {"provider_id": "ollama", "model_id": "small"}}
            ),
        }
    )
    clio.start()
    target = Remote(clio.url, token=clio.token)
    client = shared_client(target)
    spawn = ("spawn_agent_task", {"agent": explore.name, "task": "List the files."})
    say = "Asking a subagent."
    rules = tool_turn("look around", *spawn, say=say, then="It looked around.")
    clio.model.play(rules, default={"text": "Done."})
    with Worker(on=target, workspace=clio.workspace) as worker:
        result = worker.run("Please look around.", model=LMStudio(MODEL_ID))
        assert (result.status, result.text) == ("completed", "It looked around."), clio.explain()
        path = f"/v1/sessions?parent_session_id={result.session_id}&include_all_workspaces=true"
        child = client.sessions.get(clio.get(path)["sessions"][0]["id"])
        choice = child.metadata["model_choice"]
        assert choice["ran"]["provider_id"] == "lm_studio", choice
        assert any("provider_not_allowed" in reason for reason in choice["reasons"]), choice

        before = len(clio.model.requests())
        with pytest.raises(ProviderNotAllowed, match="Set by IT") as refused:
            worker.run("Hello there.", model=Ollama("small"))
        assert refused.value.allowed == ("lm_studio",)

        # The policy changes while a turn runs: the turn is finished, and what it starts
        # from then on is refused. Its model is off the list, and no other takes its place.
        rules = tool_turn("look slowly", *spawn, say=say, then="It said: {{tool_result}}")
        for rule in rules[:2]:
            rule["reply"]["delay_s"] = 8
        clio.model.play(rules, default={"text": "Done."})
        chat = worker.session(model=LMStudio(MODEL_ID))
        running = chat.start("Please look slowly.")
        wait_for(
            lambda: [r for r in clio.model.requests() if "look slowly" in r["user"]],
            60,
            "the running turn",
        )
        _allow(policy, "ollama")
        assert clio.get("/v1/policy/effective?reload=true")["managed"]
        result = running.result(timeout=120)
        assert result.status == "completed", f"{result.error}{clio.explain()}"
        assert "provider_not_allowed" in result.text, clio.explain()

        lm = clio.get("/v1/providers/lm")
        assert (lm["configured"], lm["refused"]["reason"]) == (False, "provider_not_allowed")
        for model in (LMStudio(MODEL_ID), None):
            with pytest.raises(ProviderNotAllowed):
                worker.run("Hello again.", model=model)
        # The conversation that ran on it goes no further, and is told why.
        with pytest.raises(ProviderNotAllowed), worker.session(id=result.session_id) as chat:
            chat.run("And now?")
        assert not [r for r in clio.model.requests()[before:] if "Hello" in r["user"]]
