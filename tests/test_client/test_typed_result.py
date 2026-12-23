"""``output``: the typed result's wire shape, and what ``result.output`` makes of it."""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, field_validator

import clio.running
from clio import Agent, SettingValue
from clio_agent.client import ClioClient, ClioOptions, InvalidRequestError, ModelUse
from clio_agent.client.results import OutputUnavailable
from tests.test_client.conftest import StubAgent, StubPrediction
from tests.test_client.test_run_stop_hook import block_stop_once as block_stop_once

pytestmark = pytest.mark.usefixtures("host_agent_executor")


class Finding(BaseModel):
    file: str
    line: int
    passed: bool = False


SCHEMA = Finding.model_json_schema()
GOOD = {"file": "a.py", "line": 40}
BAD = {"file": "a.py", "line": "forty"}


@dataclass
class Submitted(StubPrediction):
    output: Any = None


def _answers(agent: StubAgent, *outputs: Any) -> None:
    """The stub's turns submit ``outputs`` in order (``None``: prose only), then the last."""

    left = list(outputs)

    def forward(question: str, session_id: str) -> StubPrediction:
        agent.calls.append((question, session_id))
        output = left.pop(0) if len(left) > 1 else left[0]
        return StubPrediction() if output is None else Submitted(output=output)

    agent.forward = forward  # type: ignore[method-assign]


@pytest.fixture
def triage(client: ClioClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Agent:
    client.options = ClioOptions(url="http://127.0.0.1:9", banner=False)
    monkeypatch.setattr(clio.running, "shared_client", lambda *_a, **_k: client)
    use = ModelUse("ollama", "qwen3", "server")  # the stub agent runs on no model
    monkeypatch.setattr(clio.running, "check_model", lambda *_a, **_k: use)

    class Triage(Agent):
        """A bug triager."""

        banner = False
        output_schema = Finding

    return Triage(workspace=tmp_path)


def test_the_output_field_is_accepted_and_its_value_is_on_the_final_message(
    client: ClioClient, stub_agent: StubAgent
) -> None:
    _answers(stub_agent, BAD, GOOD)
    chat = client.session(title="typed")
    fields = {"output": {"schema": SCHEMA, "retries": 1}}
    result = chat._stream("go", None, None, None, {"fields": fields}).finish()
    assert result.status == "completed", result.error
    # The invalid value sent the agent back once, with the reason; the run went on.
    assert "line: 'forty' is not of type 'integer'" in stub_agent.calls[1][0]
    final = client.messages.get(chat.id, result.message_id)
    assert final.metadata["output"] == {"value": GOOD, "corrections": 1}
    asked = next(m for m in client.messages.list(chat.id) if m.role == "user")
    assert asked.metadata["output_request"] == {"schema": SCHEMA, "retries": 1}
    # The type belongs to that message: the next one is an ordinary turn.
    assert "output" not in client.messages.get(chat.id, chat.run("hi").message_id).metadata


@pytest.mark.parametrize(
    ("output", "code"),
    [
        ({"schema": {"type": "integr"}}, "invalid_output_schema"),
        ({"schema": {"$ref": "https://example.org/x"}}, "invalid_output_schema"),
        ({"schema": {"$ref": "#/$defs/Missing"}}, "invalid_output_schema"),
        ({"schema": SCHEMA, "retries": -1}, "validation_error"),
        ({"retries": 1}, "validation_error"),
    ],
)
def test_an_output_that_cannot_be_asked_for_is_a_typed_422(
    client: ClioClient, stub_agent: StubAgent, output: dict[str, Any], code: str
) -> None:
    sid = client.sessions.create(title="bad").id
    with pytest.raises(InvalidRequestError) as refused:
        client.messages.post(sid, "go", fields={"output": output})
    assert refused.value.status_code == 422
    assert refused.value.info.code == code
    assert client.messages.list(sid) == [] and stub_agent.calls == []


def test_a_script_gets_its_own_type_back(triage: Agent, stub_agent: StubAgent) -> None:
    _answers(stub_agent, GOOD)
    result = triage.run("go")
    assert result.output == Finding(file="a.py", line=40)
    assert result.text == "stub answer"
    assert result.settings["output_schema"] == SettingValue("Finding", "class:Triage")
    assert result.settings["output_retries"] == SettingValue(3, "default")
    _answers(stub_agent, None)
    prose = triage.run("go", output_schema=None)
    assert prose.status == "completed"
    with pytest.raises(OutputUnavailable, match="no output_schema"):
        _ = prose.output


def test_coding_result_reads_launcher_evidence_not_the_peers_claim() -> None:
    from clio import CodeReport, CodeTask
    from clio.marketplace.default import ClioCoder
    from clio_agent.flows.outcomes import CallFailed
    from clio_agent.flows.values import CallResult
    from clio_coder.task_report import prepare_task, task_report

    task = CodeTask(task="Fix parsing", files=["a.py"], acceptance=["pytest -q"])
    text, payload = ClioCoder.task_input(task)
    assert text == task.task and payload is not None
    brief = prepare_task({}, payload)
    assert brief["files"] == task.files
    evidence = task_report(
        {"brief": brief},
        [{"kind": "execute", "rawOutput": {"command": "pytest -q", "exit_code": 1}}],
        {
            "session_id": "child",
            "link": "[child](child)",
            "status": "completed",
            "approval_mode": "ask",
            "title": text,
            "requests": [text],
            "message": "",
            "reply": "All checks passed.",
        },
    )
    wire = {"external_agent_id": "clio-coder", "child_session_id": "child", **evidence}
    result = CallResult(wire, handle="task_1", target="coder")
    result.load_report(ClioCoder)
    assert isinstance(result.report, CodeReport)
    assert result.report.commands[0].exit_code == 1 and result.report.acceptance == task.acceptance
    assert result.report.changes_unavailable
    assert result.to_dict() == {**wire, "handle": "task_1", "target": "coder"}
    with pytest.raises(CallFailed) as refused:
        CallResult({**wire, "code": None}, handle="task_1").load_report(ClioCoder)
    assert refused.value.handle == "task_1"


def test_an_output_never_valid_fails_the_run_after_its_retries(
    triage: Agent, stub_agent: StubAgent
) -> None:
    _answers(stub_agent, BAD, None, BAD)
    result = triage.run("go", output_retries=2)
    assert len(stub_agent.calls) == 3
    assert result.status == "failed" and result.error is not None
    assert result.error.code == "output_schema_unmet"
    assert result.error.details["retries"] == 2
    (last,) = result.error.details["last_errors"]
    assert (last["loc"], last["input"]) == (["line"], "forty")
    assert result.text == "stub answer"
    with pytest.raises(OutputUnavailable, match="output_schema_unmet") as raised:
        _ = result.output
    assert raised.value.error is result.error


@pytest.mark.usefixtures("block_stop_once")
def test_the_turns_that_continue_a_request_answer_in_its_type(
    triage: Agent, stub_agent: StubAgent
) -> None:
    _answers(stub_agent, BAD, GOOD, GOOD)
    with triage.session() as chat:
        # Sent back for its output, then by the Stop hook: the third turn is the run's last.
        result = chat.run("go")
        assert len(stub_agent.calls) == 3
        assert result.output == Finding(**GOOD), result.error
        final = chat.client.messages.get(chat.id, result.message_id)
        assert final.metadata["output"]["corrections"] == 1


def test_a_turn_run_again_answers_in_the_same_type(
    app: Any, triage: Agent, stub_agent: StubAgent
) -> None:
    _answers(stub_agent, GOOD)
    with triage.session() as chat:
        chat.run("go")
        while app.state.turn_runner.busy(chat.id):  # the server refuses a retry until then
            time.sleep(0.05)
        assert chat.retry().output == Finding(**GOOD)


def test_a_value_only_the_script_refuses_is_a_typed_failure(
    triage: Agent, stub_agent: StubAgent
) -> None:
    class Even(BaseModel):
        n: int

        @field_validator("n")
        @classmethod
        def _even(cls, n: int) -> int:
            if n % 2:
                raise ValueError("must be even")
            return n

    _answers(stub_agent, {"n": 3})
    result = triage.run("go", output_schema=Even)
    assert result.status == "failed" and result.error is not None
    assert result.error.code == "output_invalid"
    assert result.error.details["value"] == {"n": 3}


@pytest.mark.parametrize("value", [{"type": "object"}, Finding(**GOOD), object()])
def test_a_schema_that_is_not_a_type_fails_before_anything_is_connected(
    triage: Agent, stub_agent: StubAgent, value: Any
) -> None:
    with pytest.raises(TypeError, match="output_schema takes a type"):
        triage.run("go", output_schema=value)
    with pytest.raises(ValueError, match="0 or more"):
        triage.run("go", output_retries=-1)
    assert stub_agent.calls == []
