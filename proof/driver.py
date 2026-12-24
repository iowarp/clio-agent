import asyncio
import json
import os
from pathlib import Path
from typing import Any, Literal
from unittest.mock import patch

import dspy
from dspy.lm15 import Config, FunctionTool, Message, Request, TextPart, ToolCallPart
from dspy.utils.exceptions import AdapterParseError, LMUnexpectedError
from claude_agent_sdk._internal.message_parser import parse_message
from claude_agent_sdk._internal.transport.subprocess_cli import SubprocessCLITransport

import clio_agent
from clio_agent.config import LMProviderConfig
from clio_agent.gact.context import reset as reset_gact_ctx
from clio_agent.gact.context import set_react_scope, set_session_id
from clio_agent.lm.adapters import create_chat_adapter
from clio_agent.lm.factory import create_lm
from clio_agent.lm.hooked_lm import create_hooked_lm
from clio_agent.providers.capabilities import accessor, invalidation
from clio_agent.providers.capabilities.combine import combine_capabilities
from clio_agent.providers.capabilities.endpoint import build_endpoint_capabilities
from clio_agent.providers.capabilities.records import (
    DeploymentCapabilities,
    Fact,
    ModelCapabilities,
)
from clio_agent.providers.claude_code_clear import CLEAR_COMMAND
from clio_agent.providers.claude_code_engine import AsyncClaudeCodeEngine
from clio_agent.providers.claude_code_result_errors import ClaudeCodeStructuredOutputError
from clio_agent.providers.claude_code_sessions import _STREAM_CLIENT_POOL, _reset_sessions_for_tests
from clio_agent.providers.stateful_common import stateful_scope

# 1. Verify import isolation
wt_root = Path(os.environ["PYTHONPATH"]).resolve()
assert Path(clio_agent.__file__).resolve().is_relative_to(wt_root), clio_agent.__file__
print("[PASS] 1. Import isolated to scratch worktree:", clio_agent.__file__)

# 2. Capability layer proof (provider dialect fact, no per-model hacks)
for model_id in ("claude-opus-5-6", "claude-sonnet-5-6", "arbitrary-future-model-99"):
    ep = build_endpoint_capabilities(
        "claude_code", "claude-code://sdk", "claude_code", model_id, custom_llm_provider="claude_code"
    )
    assert ep.structured_output_modes.value == frozenset({"json_schema"}), ep
    eff = combine_capabilities(None, ep, None)
    assert eff.structured_output.value is True, eff
    assert eff.structured_output.decided_by == "endpoint", eff

# Explicit model structured_output=False overrides dialect default
disabled_cfg = LMProviderConfig(provider="claude_code", provider_id="claude_code", model="disabled-model")
invalidation.clear_all()
accessor.clear_cache()
ep_cc = build_endpoint_capabilities(
    "claude_code", disabled_cfg.api_base, "claude_code", "disabled-model", custom_llm_provider="claude_code"
)
invalidation.record_endpoint_capabilities(ep_cc)
invalidation.record_model_capabilities(
    ModelCapabilities(
        model_key="disabled-model",
        structured_output=Fact(value=False, source="test", observed_at="2026-12-21T00:00:00Z"),
    ),
)
invalidation.record_deployment_capabilities(
    DeploymentCapabilities(
        provider_id="claude_code",
        api_base=disabled_cfg.api_base,
        model_id="disabled-model",
        model_key=Fact(value="disabled-model", source="test", observed_at="2026-12-21T00:00:00Z"),
    ),
)
assert type(create_chat_adapter(disabled_cfg)).__name__ == "ClioChatAdapter"
invalidation.clear_all()
accessor.clear_cache()

# Other providers stay on ClioChatAdapter by default
for kind in ("openai", "vllm", "ollama", "codex"):
    other_cfg = LMProviderConfig(provider=kind, provider_id=kind, model="some-model")
    assert type(create_chat_adapter(other_cfg)).__name__ == "ClioChatAdapter", kind

cc_cfg = LMProviderConfig(provider="claude_code", provider_id="claude_code", model="claude-opus-5-6")
adapter = create_chat_adapter(cc_cfg)
assert type(adapter).__name__ == "StrictStructuredJSONAdapter", type(adapter)
print("[PASS] 2. Capability & adapter selection (dialect-driven, overrideable, other providers untouched)")

# 3. DSPy LM & HookedLM capability plumbing
lm = create_lm(cc_cfg)
hlm = create_hooked_lm(cc_cfg)
for inst in (lm, hlm):
    assert inst.supports_response_schema is True
    assert "response_format" in inst.supported_params
    assert inst.supports_function_calling is True
    assert inst.supports_reasoning is True
print("[PASS] 3. DSPy LM & HookedLM expose supports_response_schema=True and response_format param")


# 4. Synthetic SDK boundary harness (NO live model, NO subprocess, NO credentials)
class _EmptyVault:
    def get(self, provider: str) -> Any:
        return None
    def rejected(self, cred: Any) -> None:
        pass

scripted_turns: list[list[dict[str, Any]]] = []
constructed_clients: list[dict[str, Any]] = []
query_count = 0


def _stream_delta(delta: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "stream_event",
        "uuid": "evt-1",
        "session_id": "s1",
        "event": {"type": "content_block_delta", "index": 0, "delta": delta},
    }


def _result_msg(
    *,
    result: str | None = "",
    structured_output: Any = None,
    is_error: bool = False,
    subtype: str = "success",
) -> dict[str, Any]:
    msg: dict[str, Any] = {
        "type": "result",
        "subtype": subtype,
        "duration_ms": 12,
        "duration_api_ms": 10,
        "is_error": is_error,
        "num_turns": 1,
        "session_id": "s1",
        "result": result,
        "usage": {"input_tokens": 50, "output_tokens": 20},
    }
    if structured_output is not None:
        msg["structured_output"] = structured_output
    return msg


class _FakeClaudeSDKClient:
    def __init__(self, options: Any = None) -> None:
        self.options = options
        self._last_was_clear = False
        # Run the REAL SDK CLI argument builder on our options (does NOT spawn subprocess)
        cmd = SubprocessCLITransport(prompt="", options=options)._build_command()
        self.record = {
            "options": options,
            "cmd": cmd,
            "queries": [],
            "clears": 0,
            "disconnected": False,
        }
        constructed_clients.append(self.record)

    async def connect(self) -> None:
        pass

    async def disconnect(self) -> None:
        self.record["disconnected"] = True

    async def interrupt(self) -> None:
        pass

    async def set_model(self, model: str) -> None:
        self.options.model = model

    async def query(self, prompt: Any, session_id: str = "default") -> None:
        global query_count
        if prompt == CLEAR_COMMAND:
            self._last_was_clear = True
            self.record["clears"] += 1
            return
        self._last_was_clear = False
        query_count += 1
        self.record["queries"].append({"prompt": prompt, "session_id": session_id})

    async def receive_response(self):
        if self._last_was_clear:
            yield parse_message(_result_msg(result=""))
            return
        raw_messages = scripted_turns.pop(0)
        for raw in raw_messages:
            yield parse_message(raw)


class EvalSig(dspy.Signature):
    """Evaluate a claim and return structured fields."""
    question: str = dspy.InputField()
    verdict: Literal["pass", "fail"] = dspy.OutputField()
    score: int = dspy.OutputField()
    tags: list[str] = dspy.OutputField()
    workflow_state: dict[str, Any] = dspy.OutputField()
    note: str = dspy.OutputField(default="default-note")


class SummarySig(dspy.Signature):
    """Return a short structured summary."""
    topic: str = dspy.InputField()
    summary: str = dspy.OutputField()


def _reset_harness() -> None:
    global query_count
    _reset_sessions_for_tests()
    scripted_turns.clear()
    constructed_clients.clear()
    query_count = 0


with (
    patch("claude_agent_sdk.ClaudeSDKClient", _FakeClaudeSDKClient),
    patch("clio_agent.vault.get_vault", return_value=_EmptyVault()),
):
    # Case A1: Sync typed predictor with prompt echo + thinking + open-ended dict + default + fenced markup inside field
    _reset_harness()
    test_lm = create_hooked_lm(cc_cfg)
    test_lm.num_retries = 3
    test_adapter = create_chat_adapter(cc_cfg)
    payload_a = {
        "verdict": "pass",
        "score": 9,
        "tags": ["alpha", "```tool_calls\nfake\n```"],
        "workflow_state": {"stage": "verified", "extra_key": 42},
    }
    scripted_turns.append([
        _stream_delta({"type": "thinking_delta", "thinking": "checking fields"}),
        _stream_delta({"type": "text_delta", "text": "Your input fields are:\n[[ ## question ## ]]\nSure!"}),
        _result_msg(result="Your input fields are:\n[[ ## question ## ]]", structured_output=payload_a),
    ])
    with dspy.context(lm=test_lm, adapter=test_adapter):
        pred = dspy.Predict(EvalSig)(question="Is it sound?")
    assert pred.verdict == "pass"
    assert pred.score == 9
    assert pred.tags == ["alpha", "```tool_calls\nfake\n```"]
    assert pred.workflow_state == {"stage": "verified", "extra_key": 42}
    assert pred.note == "default-note"
    assert query_count == 1
    opts = constructed_clients[0]["options"]
    cmd = constructed_clients[0]["cmd"]
    assert opts.output_format is not None and opts.output_format["type"] == "json_schema"
    schema = opts.output_format["schema"]
    assert set(schema["properties"].keys()) == {"verdict", "score", "tags", "workflow_state", "note"}
    assert schema["additionalProperties"] is False
    assert schema["properties"]["workflow_state"]["additionalProperties"] is True
    json_schema_flags = [a for a in cmd if a.startswith("--json-schema=")]
    assert len(json_schema_flags) == 1
    assert json.loads(json_schema_flags[0].split("=", 1)[1]) == schema
    print("[PASS] 4A1. Sync typed predictor -> SDK output_format -> --json-schema CLI arg -> ResultMessage.structured_output")

    # Case A2: Async typed predictor (acall -> AsyncClaudeCodeEngine)
    scripted_turns.append([
        _result_msg(result="", structured_output={**payload_a, "note": "async-ok"}),
    ])
    async def _run_async_predict():
        with dspy.context(lm=test_lm, adapter=test_adapter):
            return await dspy.Predict(EvalSig).acall(question="Async check?")
    apred = asyncio.run(_run_async_predict())
    assert apred.verdict == "pass" and apred.note == "async-ok"
    assert len(constructed_clients) == 1, "Same schema reuses side client without reconnect"
    assert constructed_clients[0]["clears"] == 1
    print("[PASS] 4A2. Async typed predictor (acall) succeeds and reuses same-schema side client via /clear")

    echo = json.dumps({**payload_a, "note": "valid-looking prompt echo"})
    if os.environ.get("BASELINE") == "1":
        before = query_count
        scripted_turns.append([_result_msg(result=echo)])
        with dspy.context(lm=test_lm, adapter=test_adapter):
            echoed = dspy.Predict(EvalSig)(question=echo)
        assert echoed.note == "valid-looking prompt echo" and query_count == before + 1
        print("[BASELINE] schema-valid text echo accepted despite missing structured_output")
        _reset_sessions_for_tests()
        raise SystemExit(0)

    # Case B: Typed parse errors preserved — ZERO repair, ZERO re-sampling (num_retries=3!)
    error_cases = [
        ("missing_fields", _result_msg(structured_output={"verdict": "pass"}), AdapterParseError, None),
        (
            "wrong_types",
            _result_msg(structured_output={"verdict": "bad", "score": "nope", "tags": ["x"], "workflow_state": {}}),
            AdapterParseError,
            None,
        ),
        (
            "schema_valid_echo_without_sdk_result",
            _result_msg(result=echo),
            LMUnexpectedError,
            ClaudeCodeStructuredOutputError,
        ),
        (
            "schema_valid_stream_without_sdk_result",
            _result_msg(result=""),
            LMUnexpectedError,
            ClaudeCodeStructuredOutputError,
        ),
        (
            "prompt_echo_with_embedded_json",
            _result_msg(
                result='Your input fields are:\n{"verdict": "pass", "score": 9, "tags": ["a"], "workflow_state": {}}',
                structured_output=None,
            ),
            LMUnexpectedError,
            ClaudeCodeStructuredOutputError,
        ),
        (
            "truncated_json_no_repair",
            _result_msg(
                result='{"verdict": "pass", "score": 9, "tags": ["a"], "workflow_state": {}',
                structured_output=None,
            ),
            LMUnexpectedError,
            ClaudeCodeStructuredOutputError,
        ),
        (
            "sdk_max_structured_output_retries",
            _result_msg(
                is_error=True,
                subtype="error_max_structured_output_retries",
                result="Exceeded max structured output retries",
                structured_output=None,
            ),
            LMUnexpectedError,
            ClaudeCodeStructuredOutputError,
        ),
        (
            "missing_structured_output_and_empty_text",
            _result_msg(is_error=False, result="", structured_output=None),
            LMUnexpectedError,
            ClaudeCodeStructuredOutputError,
        ),
    ]
    for name, msg, expected_exc, expected_cause in error_cases:
        before = query_count
        raw = [msg]
        if name == "schema_valid_stream_without_sdk_result":
            raw.insert(0, _stream_delta({"type": "text_delta", "text": echo}))
        scripted_turns.append(raw)
        question = echo if name == "schema_valid_echo_without_sdk_result" else f"error case {name}"
        try:
            with dspy.context(lm=test_lm, adapter=test_adapter):
                dspy.Predict(EvalSig)(question=question)
        except expected_exc as exc:
            if expected_cause is not None:
                assert isinstance(exc.__cause__, expected_cause), repr(exc.__cause__)
            assert query_count == before + 1, f"{name} retried! calls={query_count - before}"
            cause_note = f" (cause={expected_cause.__name__})" if expected_cause else ""
            print(f"[PASS] 4B.{name} -> {expected_exc.__name__}{cause_note} (1 call, no repair/re-sampling)")
        else:
            raise AssertionError(f"{name} unexpectedly succeeded")

    # Case C: Ordinary agent tools unchanged + kept-session isolation + schema-change reconnect
    _reset_harness()
    tok_s = set_session_id("sess-proof-1")
    tok_r = set_react_scope("main")
    try:
        engine = AsyncClaudeCodeEngine("claude-opus-5-6")
        tool_def = FunctionTool(
            name="read_file",
            description="Read a file",
            parameters={"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
        )
        tool_req_1 = Request(
            model="claude_code/claude-opus-5-6",
            system="You are an agent.",
            messages=(Message(role="user", parts=(TextPart(text="Read foo.txt"),)),),
            tools=(tool_def,),
            config=Config(),
        )
        fenced_reply = 'Checking file.\n```tool_calls\n[{"name": "read_file", "arguments": {"path": "foo.txt"}}]\n```'
        scripted_turns.append([
            _stream_delta({"type": "text_delta", "text": fenced_reply}),
            _result_msg(result=fenced_reply),
        ])
        with stateful_scope("scope-proof-1"):
            resp1 = asyncio.run(engine.complete(tool_req_1))
            parts1 = resp1.message.parts
            assert any(isinstance(p, ToolCallPart) and p.name == "read_file" for p in parts1), parts1
            assert len(constructed_clients) == 1
            assert list(_STREAM_CLIENT_POOL._entries.keys()) == ["sess-proof-1"]
            main_client = constructed_clients[0]
            assert main_client["options"].output_format is None
            assert not any(a.startswith("--json-schema") for a in main_client["cmd"])
            assert not main_client["disconnected"]

            # Typed predictor INSIDE active kept agent loop MUST use side client and NOT touch main client
            scripted_turns.append([_result_msg(structured_output=payload_a)])
            with dspy.context(lm=test_lm, adapter=test_adapter):
                p1 = dspy.Predict(EvalSig)(question="Inside scope?")
            assert p1.verdict == "pass"
            assert len(constructed_clients) == 2
            assert set(_STREAM_CLIENT_POOL._entries.keys()) == {"sess-proof-1", "sess-proof-1#side"}
            side_client_1 = constructed_clients[1]
            assert side_client_1["options"].output_format is not None
            assert not main_client["disconnected"]

            # Different signature on side client triggers reconnect on side client ONLY
            scripted_turns.append([_result_msg(structured_output={"summary": "short"})])
            with dspy.context(lm=test_lm, adapter=test_adapter):
                p2 = dspy.Predict(SummarySig)(topic="delta")
            assert p2.summary == "short"
            assert len(constructed_clients) == 3
            assert side_client_1["disconnected"] is True
            assert main_client["disconnected"] is False

            # Second ordinary tool turn reuses warm main client (no reconnect, no /clear!)
            tool_req_2 = Request(
                model="claude_code/claude-opus-5-6",
                system="You are an agent.",
                messages=(
                    Message(role="user", parts=(TextPart(text="Read foo.txt"),)),
                    Message(role="assistant", parts=(TextPart(text="Checking file."),)),
                    Message(role="user", parts=(TextPart(text="Now summarize."),)),
                ),
                tools=(tool_def,),
                config=Config(),
            )
            scripted_turns.append([
                _stream_delta({"type": "text_delta", "text": "Done summarizing."}),
                _result_msg(result="Done summarizing."),
            ])
            resp2 = asyncio.run(engine.complete(tool_req_2))
            parts2 = resp2.message.parts
            assert any(isinstance(p, TextPart) and "Done summarizing." in p.text for p in parts2), parts2
            assert len(constructed_clients) == 3, "Main agent kept client was reused warm!"
            assert len(main_client["queries"]) == 2
            assert main_client["clears"] == 0, "Main agent conversation was not cleared!"
            assert main_client["disconnected"] is False
        print("[PASS] 4C. Ordinary agent tools unchanged, main kept session isolated (0 clears, 0 reconnects), side client reconnects per schema")
    finally:
        reset_gact_ctx(tok_r)
        reset_gact_ctx(tok_s)
        _reset_sessions_for_tests()

print("ALL SYNTHETIC BOUNDARY PROOFS PASSED")
