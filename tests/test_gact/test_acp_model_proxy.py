"""Deterministic offline tests for AcpModelProxy loopback server and metering."""

from __future__ import annotations

import json
import signal
from functools import partialmethod
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from clio_agent.gact.acp import proxy_session, proxy_wire
from clio_agent.gact.acp.model_proxy import AcpModelProxy
from clio_agent.gact.acp.types import AcpUsage, merge_usage_by_model
from clio_agent.gact.fleet.spend import session_spend
from clio_agent.gact.sessions import SessionStore
from clio_agent.gact.unattended import RUN_LIMITS_KEY
from clio_agent.providers import http_wire
from clio_agent.providers.http_wire import WireRoute


def _make_mock_transport() -> httpx.MockTransport:
    def _handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content.decode("utf-8")) if request.content else {}
        stream = bool(body.get("stream"))

        if path.endswith("/chat/completions"):
            if stream:
                sse = (
                    'data: {"id":"cmpl_1","choices":[{"delta":{"content":"hi"}}]}\n\n'
                    'data: {"id":"cmpl_1","choices":[],"usage":{"prompt_tokens":30,"completion_tokens":12,"prompt_tokens_details":{"cached_tokens":8},"cost_usd":0.005}}\n\n'
                    "data: [DONE]\n\n"
                )
                return httpx.Response(
                    200,
                    content=sse.encode("utf-8"),
                    headers={"content-type": "text/event-stream"},
                )
            return httpx.Response(
                200,
                json={
                    "id": "cmpl_1",
                    "choices": [{"message": {"role": "assistant", "content": "hello"}}],
                    "usage": {
                        "prompt_tokens": 100,
                        "completion_tokens": 25,
                        "cost_usd": 0.01,
                    },
                },
            )

        if path.endswith("/responses"):
            return httpx.Response(
                200,
                json={
                    "id": "resp_1",
                    "output_text": "ok",
                    "usage": {"input_tokens": 40, "output_tokens": 10, "cost_usd": 0.004},
                },
            )

        if path.endswith("/messages"):
            if stream:
                sse = (
                    "event: message_start\n"
                    'data: {"type":"message_start","message":{"id":"msg_1","usage":{"input_tokens":60,"cache_read_input_tokens":5,"output_tokens":1}}}\n\n'
                    "event: message_delta\n"
                    'data: {"type":"message_delta","delta":{"stop_reason":"end_turn"},"usage":{"output_tokens":19,"cost_usd":0.007}}\n\n'
                )
                return httpx.Response(
                    200,
                    content=sse.encode("utf-8"),
                    headers={"content-type": "text/event-stream"},
                )
            return httpx.Response(
                200,
                json={
                    "id": "msg_1",
                    "content": [{"type": "text", "text": "anthropic ok"}],
                    "usage": {"input_tokens": 50, "output_tokens": 15, "cost_usd": 0.006},
                },
            )

        return httpx.Response(404, json={"error": "not found"})

    return httpx.MockTransport(_handler)


@pytest.mark.asyncio
async def test_proxy_auth_endpoints_streaming_and_spend_rollup() -> None:
    session_state = SimpleNamespace(usage_by_model={})

    def _on_usage(model_ref: str, delta: AcpUsage) -> None:
        session_state.usage_by_model = merge_usage_by_model(
            session_state.usage_by_model, model_ref, delta
        )

    proxy = AcpModelProxy(
        provider_id="openai",
        model_id="gpt-4o-mini",
        upstream_resolver=lambda p: WireRoute(
            "https://mock.upstream/v1",
            "openai-chat-completions",
            {"authorization": "Bearer sk-mock"},
        ),
        upstream_transport=_make_mock_transport(),
        on_usage=_on_usage,
    )
    base_url = await proxy.start()
    try:
        async with httpx.AsyncClient(base_url=base_url, trust_env=False) as client:
            # Missing / bad token -> 401
            r_missing = await client.get("/models")
            assert r_missing.status_code == 401
            r_bad = await client.post(
                "/chat/completions",
                headers={"Authorization": "Bearer wrong-token"},
                json={"model": "gpt-4o-mini", "messages": []},
            )
            assert r_bad.status_code == 401

            # /v1/models with Bearer and x-api-key -> 200
            r_models_bearer = await client.get(
                "/models", headers={"Authorization": f"Bearer {proxy.token}"}
            )
            assert r_models_bearer.status_code == 200
            assert r_models_bearer.json()["data"][0]["id"] == "gpt-4o-mini"

            r_models_apikey = await client.get("/models", headers={"x-api-key": proxy.token})
            assert r_models_apikey.status_code == 200

            auth_bearer = {"Authorization": f"Bearer {proxy.token}"}
            auth_apikey = {"x-api-key": proxy.token}

            # OpenAI /v1/chat/completions non-streaming
            r_chat = await client.post(
                "/chat/completions",
                headers=auth_bearer,
                json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]},
            )
            assert r_chat.status_code == 200

            # OpenAI /v1/chat/completions streaming SSE
            r_chat_stream = await client.post(
                "/chat/completions",
                headers=auth_bearer,
                json={"model": "gpt-4o-mini", "stream": True, "messages": []},
            )
            assert r_chat_stream.status_code == 200
            assert "[DONE]" in r_chat_stream.text

            # OpenAI /v1/responses
            r_resp = await client.post(
                "/responses",
                headers=auth_bearer,
                json={"model": "gpt-4o-mini", "input": "hi"},
            )
            assert r_resp.status_code == 200

            # Anthropic /v1/messages non-streaming (via x-api-key)
            r_anth = await client.post(
                "/messages",
                headers=auth_apikey,
                json={"model": "claude-3-5-sonnet", "messages": []},
            )
            assert r_anth.status_code == 200

            # Anthropic /v1/messages streaming SSE
            r_anth_stream = await client.post(
                "/messages",
                headers=auth_apikey,
                json={"model": "claude-3-5-sonnet", "stream": True, "messages": []},
            )
            assert r_anth_stream.status_code == 200
            assert "message_delta" in r_anth_stream.text
    finally:
        await proxy.aclose()

    # Each response counts once; Anthropic's message_delta repeats the cumulative
    # output count message_start began, so the stream's output is 19.
    # input: 100 + (30 - 8 cached) + 40 + 50 + 60 = 272; cached 8 + 5 read
    # output: 25 + 12 + 10 + 15 + 19 = 81
    assert proxy.usage.input_tokens == 272
    assert proxy.usage.cache_read_tokens == 13
    assert proxy.usage.output_tokens == 81
    assert proxy.usage.cost_usd == pytest.approx(0.032)

    by_model, estimated = session_spend(session_state)
    assert estimated is False
    spend = by_model["openai/gpt-4o-mini"]
    assert spend.tokens_input == 272
    assert spend.tokens_output == 81
    assert spend.cost_usd == pytest.approx(0.032)


def _proxy(handler: Any, protocol: Any = "openai-chat-completions", **kw: Any) -> AcpModelProxy:
    return AcpModelProxy(
        provider_id="openai",
        model_id="gpt-4o-mini",
        upstream_resolver=lambda p: WireRoute("https://mock.upstream/v1", protocol),
        upstream_transport=httpx.MockTransport(handler),
        **kw,
    )


async def _post(proxy: AcpModelProxy, path: str = "/chat/completions") -> httpx.Response:
    async with httpx.AsyncClient(base_url=proxy.base_url, trust_env=False) as client:
        return await client.post(path, headers={"x-api-key": proxy.token}, json={})


@pytest.mark.asyncio
async def test_failures_reach_the_engine_in_its_protocol_and_the_trace_typed() -> None:
    def _upstream(request: httpx.Request) -> httpx.Response:
        kind = json.loads(request.content).get("case", "")
        if kind == "plan":
            return httpx.Response(
                429, json={"error": {"type": "usage_limit_reached", "message": "plan spent"}}
            )
        if kind == "down":
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(
            503, json={"error": {"message": "overloaded"}}, headers={"retry-after": "17"}
        )

    seen: list[dict[str, Any]] = []
    proxy = _proxy(_upstream, "anthropic-messages", on_failure=seen.append, transient_budget=2)
    await proxy.start()
    try:
        async with httpx.AsyncClient(base_url=proxy.base_url, trust_env=False) as client:

            async def post(case: str = "") -> httpx.Response:
                headers = {"x-api-key": proxy.token}
                return await client.post("/messages", headers=headers, json={"case": case})

            statuses = [(await post()).status_code for _ in range(3)]
            plan = await post("plan")
            down = await post("down")
    finally:
        await proxy.aclose()

    # Two resends pass through; the third ends the turn non-retryably.
    assert statuses == [503, 503, 424]
    assert plan.status_code == 429
    assert plan.json() == {
        "type": "error",
        "error": {"type": "insufficient_quota", "message": "plan spent"},
    }
    assert down.status_code == 502 and down.json()["type"] == "error"
    assert [f["reason"] for f in seen] == [
        "upstream_server_error",
        "upstream_server_error",
        "upstream_server_error",
        "upstream_retry_budget_exhausted",
        "upstream_plan_limit",
        "upstream_unreachable",
    ]
    # fx shows a refusal as its raw body, so each failure that ends the turn gets a line in
    # words; the ones fx resends do not.
    ended = [proxy_session.failure_notice(f)["title"] for f in seen if not f.get("transient")]
    assert ended == [
        "openai failed the request (overloaded); the turn stopped after 2 resends. Retry in 17 s",
        "openai reports the account's plan limit is reached (usage_limit_reached: plan spent)",
    ]


@pytest.mark.asyncio
async def test_an_error_inside_a_200_stream_is_typed_with_its_retry_after() -> None:
    # The Codex backend reports an overload mid-response: HTTP 200, then error events.
    error = {"code": "server_is_overloaded", "message": "Overloaded. Try again in 318s."}
    sse = (
        'event: response.created\ndata: {"type":"response.created"}\n\n'
        f"event: error\ndata: {json.dumps({'type': 'error', **error})}\n\n"
        "event: response.failed\ndata: "
        f"{json.dumps({'type': 'response.failed', 'response': {'error': error}})}\n\n"
    )

    def _upstream(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})

    seen: list[dict[str, Any]] = []
    proxy = _proxy(_upstream, "openai-responses", on_failure=seen.append)
    await proxy.start()
    try:
        async with httpx.AsyncClient(base_url=proxy.base_url, trust_env=False) as client:
            res = await client.post(
                "/responses", headers={"x-api-key": proxy.token}, json={"stream": True}
            )
    finally:
        await proxy.aclose()

    assert res.status_code == 200 and "response.failed" in res.text  # the engine sees it as sent
    assert len(seen) == 1  # one failure, though the stream names it twice
    failure = seen[0]
    assert (failure["reason"], failure["upstream_code"], failure["retry_after_s"]) == (
        "upstream_overloaded",
        "server_is_overloaded",
        318.0,
    )
    assert proxy.failure_count == 1
    notice = proxy_session.failure_notice(failure)
    assert notice["title"] == (
        "openai is overloaded (server_is_overloaded: Overloaded. Try again in 318s). Retry in 318 s"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("protocol", "path", "events", "broke_off"),
    [
        ("openai-chat-completions", "/chat/completions", ['{"choices":[{"delta":{}}]}'], True),
        ("openai-chat-completions", "/chat/completions", ['{"choices":[]}', "[DONE]"], False),
        (
            "openai-chat-completions",
            "/chat/completions",
            ['{"choices":[{"delta":{},"finish_reason":"stop"}]}'],
            False,
        ),
        ("openai-responses", "/responses", ['{"type":"response.created"}'], True),
        ("openai-responses", "/responses", ['{"type":"response.completed"}'], False),
        ("anthropic-messages", "/messages", ['{"type":"content_block_delta"}'], True),
        ("anthropic-messages", "/messages", ['{"type":"message_stop"}'], False),
    ],
)
async def test_a_stream_that_closes_before_its_last_event_is_named_as_broken_off(
    protocol: Any, path: str, events: list[str], broke_off: bool
) -> None:
    sse = "".join(f"data: {event}\n\n" for event in events)

    def _upstream(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})

    seen: list[dict[str, Any]] = []
    proxy = _proxy(_upstream, protocol, on_failure=seen.append)
    await proxy.start()
    try:
        async with httpx.AsyncClient(base_url=proxy.base_url, trust_env=False) as client:
            res = await client.post(path, headers={"x-api-key": proxy.token}, json={"stream": True})
    finally:
        await proxy.aclose()

    assert res.status_code == 200 and res.text.strip() == sse.strip()  # passed through as sent
    titles = [proxy_session.failure_notice(f)["title"] for f in seen]
    expected = "openai's response broke off (the connection closed before the response finished)"
    assert titles == ([expected] if broke_off else [])


@pytest.mark.asyncio
async def test_a_reasoning_item_reencrypted_for_the_final_event_reaches_the_engine_once() -> None:
    """Copilot's response.completed carries a new ciphertext for a reasoning item that
    output_item.done already delivered; fx refuses the turn when the two differ."""
    done = {"type": "reasoning", "id": "rs_1", "encrypted_content": "first"}
    events = [
        {"type": "response.output_item.done", "output_index": 0, "item": done},
        {
            "type": "response.completed",
            "response": {
                "status": "completed",
                "output": [
                    {**done, "encrypted_content": "again"},
                    {"type": "message", "id": "msg_1", "content": []},
                ],
            },
        },
    ]
    sse = "".join(f"data: {json.dumps(event)}\n\n" for event in events)

    def _upstream(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})

    proxy = _proxy(_upstream, "openai-responses")
    await proxy.start()
    try:
        async with httpx.AsyncClient(base_url=proxy.base_url, trust_env=False) as client:
            res = await client.post(
                "/responses", headers={"x-api-key": proxy.token}, json={"stream": True}
            )
    finally:
        await proxy.aclose()

    data = [json.loads(line[5:]) for line in res.text.splitlines() if line.startswith("data:")]
    assert data[1]["response"]["output"] == [done, events[1]["response"]["output"][1]]


@pytest.mark.parametrize(
    ("data", "header", "expected"),
    [
        (
            '{"type":"error","error":{"type":"overloaded_error","message":"Overloaded"}}',
            None,
            ("upstream_overloaded", "overloaded_error", None),
        ),
        (
            '{"error":{"code":"rate_limit_exceeded","message":"slow down"}}',
            "12",
            ("upstream_rate_limited", "rate_limit_exceeded", 12.0),
        ),
        (
            '{"type":"response.failed","response":{"error":{"code":"usage_limit_reached",'
            '"message":"spent","resets_in_seconds":60}}}',
            None,
            ("upstream_plan_limit", "usage_limit_reached", 60.0),
        ),
        ('{"type":"response.output_text.delta","delta":"no \\"error\\" here"}', None, None),
    ],
)
def test_stream_failure_reads_each_protocols_error_event(
    data: str, header: str | None, expected: tuple[str, str, float | None] | None
) -> None:
    failure = proxy_wire.stream_failure(data, header)
    got = None if failure is None else (failure.reason, failure.code, failure.retry_after_s)
    assert got == expected


@pytest.mark.asyncio
async def test_a_credential_that_lapses_mid_session_is_a_non_retryable_401() -> None:
    def _lapsed(_pid: str) -> WireRoute:
        raise http_wire.WireRouteError("no key", reason="credential_missing", provider_id="x")

    proxy = AcpModelProxy(provider_id="openai", model_id="m", upstream_resolver=_lapsed)
    await proxy.start()
    try:
        r = await _post(proxy)
    finally:
        await proxy.aclose()
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "credential_missing"
    assert proxy.failures[0]["reason"] == "credential_missing"


@pytest.mark.asyncio
async def test_a_running_proxy_leaves_the_servers_stop_signal_to_the_server() -> None:
    """The server's SIGTERM marks the server stopping, so a turn whose engine died of
    the same process-group signal reads ``server_shutdown`` (not ``process_exited``)."""
    before = signal.getsignal(signal.SIGTERM)
    proxy = AcpModelProxy(provider_id="openai", model_id="m", upstream_resolver=lambda _p: None)
    await proxy.start()
    try:
        assert signal.getsignal(signal.SIGTERM) is before
    finally:
        await proxy.aclose()
    assert signal.getsignal(signal.SIGTERM) is before


@pytest.mark.asyncio
async def test_the_run_budget_ends_a_code_turn_between_model_calls(monkeypatch: Any) -> None:
    sessions = SessionStore()
    root = sessions.create(
        workspace_id="ws_default", metadata={RUN_LIMITS_KEY: {"max_budget_usd": 0.015}}
    )
    code = sessions.create(workspace_id="ws_default", parent_session_id=root.id)
    app = SimpleNamespace(state=SimpleNamespace(sessions=sessions, bus=None))
    monkeypatch.setattr(proxy_session, "_guard_delegation", _no_guard)
    monkeypatch.setattr(
        proxy_session,
        "session_route",
        lambda *a: WireRoute("https://mock.upstream/v1", "openai-chat-completions"),
    )
    monkeypatch.setattr(
        proxy_session.AcpModelProxy,
        "__init__",
        partialmethod(AcpModelProxy.__init__, upstream_transport=_make_mock_transport()),
    )
    proxy, _route = await proxy_session.open_session_proxy(app, code, "openai", "gpt-4o-mini")
    try:
        first, second = await _post(proxy), await _post(proxy)
        third = await _post(proxy)
    finally:
        await proxy.aclose()
    assert (first.status_code, second.status_code) == (200, 200)
    assert third.status_code == 429
    assert third.json()["error"]["code"] == "insufficient_quota"
    assert proxy.failures[-1]["reason"] == "run_limit_reached"
    assert proxy_session.failure_notice(proxy.failures[-1])["title"].startswith(
        "The run reached its max_budget_usd limit"
    )


@pytest.mark.asyncio
async def test_the_token_budget_ends_a_code_turn_between_model_calls(monkeypatch: Any) -> None:
    sessions = SessionStore()
    code = sessions.create(
        workspace_id="ws_default", metadata={RUN_LIMITS_KEY: {"max_budget_tokens": 200}}
    )
    app = SimpleNamespace(state=SimpleNamespace(sessions=sessions, bus=None))
    monkeypatch.setattr(proxy_session, "_guard_delegation", _no_guard)
    monkeypatch.setattr(
        proxy_session,
        "session_route",
        lambda *a: WireRoute("https://mock.upstream/v1", "openai-chat-completions"),
    )
    monkeypatch.setattr(
        proxy_session.AcpModelProxy,
        "__init__",
        partialmethod(AcpModelProxy.__init__, upstream_transport=_make_mock_transport()),
    )
    proxy, _route = await proxy_session.open_session_proxy(app, code, "openai", "gpt-4o-mini")
    try:
        statuses = [(await _post(proxy)).status_code for _ in range(3)]
    finally:
        await proxy.aclose()
    # Each call spends 125 tokens: the third would start past the 200-token cap.
    assert statuses == [200, 200, 429]
    reached = sessions.get(code.id).metadata["run_limit_reached"]
    assert reached["limit"] == "max_budget_tokens"


async def _no_guard(*_a: Any) -> None:
    return None


@pytest.mark.asyncio
async def test_codex_subscription_is_forwarded_as_a_responses_stream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[httpx.Request] = []

    def _codex_backend(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        sse = 'data: {"type":"response.completed","response":{"usage":{"input_tokens":7,"output_tokens":3}}}\n\n'
        return httpx.Response(
            200, content=sse.encode(), headers={"content-type": "text/event-stream"}
        )

    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    (tmp_path / "auth.json").write_text(
        json.dumps({"tokens": {"access_token": "oauth", "account_id": "acct"}}),
        encoding="utf-8",
    )
    proxy = AcpModelProxy(
        provider_id="codex",
        model_id="gpt-6.2-sol",
        upstream_transport=httpx.MockTransport(_codex_backend),
    )
    base_url = await proxy.start()
    try:
        async with httpx.AsyncClient(base_url=base_url, trust_env=False) as client:
            r = await client.post(
                "/responses",
                headers={"Authorization": f"Bearer {proxy.token}"},
                json={"model": "gpt-6.2-sol", "input": [], "store": True, "max_output_tokens": 9},
            )
            assert r.status_code == 200
    finally:
        await proxy.aclose()

    (request,) = seen
    assert str(request.url) == "https://chatgpt.com/backend-api/codex/responses"
    assert request.headers["authorization"] == "Bearer oauth"
    assert request.headers["chatgpt-account-id"] == "acct"
    assert request.headers["openai-beta"] == "responses=experimental"
    body = json.loads(request.content)
    assert body["store"] is False and body["stream"] is True
    assert "max_output_tokens" not in body and body["instructions"]
    assert proxy.usage.total_tokens == 10


@pytest.mark.parametrize(
    ("provider_id", "reason"),
    [
        ("claude_code", "provider_has_no_http_wire"),
        ("openai", "credential_missing"),
        ("bedrock", "provider_needs_request_signing"),
        ("no_such_provider", "unknown_provider"),
    ],
)
def test_an_unreachable_provider_is_refused_at_turn_start(
    provider_id: str, reason: str, monkeypatch: Any
) -> None:
    for env in (
        "OPENAI_API_KEY",
        "AZURE_API_KEY",
        "AZURE_OPENAI_API_KEY",
        "AWS_BEARER_TOKEN_BEDROCK",
    ):
        monkeypatch.delenv(env, raising=False)
    monkeypatch.setattr(http_wire._credentials, "resolve", lambda *a, **k: "")
    with pytest.raises(http_wire.WireRouteError) as refused:
        http_wire.wire_route(provider_id, model_id="m")
    assert refused.value.reason == reason


def test_cloud_routes_keep_configured_service_bases_and_apply_regions_only_to_defaults(
    monkeypatch: Any,
) -> None:
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", "test-only")
    options = {"aws_region_name": "eu-central-1"}
    regional = http_wire.wire_route("bedrock", provider_options=options)
    assert regional.api_base == "https://bedrock-runtime.eu-central-1.amazonaws.com/openai/v1"
    custom = "https://bedrock-runtime-fips.us-west-2.amazonaws.com/openai/v1"
    route = http_wire.wire_route("bedrock", api_base=custom, provider_options=options)
    assert route.api_base == custom
    with pytest.raises(http_wire.WireRouteError) as refused:
        http_wire.wire_route("bedrock", api_base="https://unrelated.example.org")
    assert refused.value.reason == "provider_endpoint_untrusted"

    monkeypatch.setattr(http_wire, "_google_token", lambda _: "test-only")
    vertex = http_wire.wire_route(
        "vertex_ai",
        api_base="https://us-east1-aiplatform.googleapis.com/v1",
        provider_options={"vertex_project": "sample", "vertex_location": "global"},
    )
    assert vertex.api_base == (
        "https://us-east1-aiplatform.googleapis.com/v1/projects/sample/locations/global/endpoints/openapi"
    )


def test_local_and_keyed_providers_route_to_their_openai_compatible_paths(
    monkeypatch: Any,
) -> None:
    monkeypatch.setenv("GOOGLE_API_KEY", "g-key")
    gemini = http_wire.wire_route("gemini", model_id="gemini-2.5-flash")
    assert gemini.api_base.endswith("/openai")
    assert gemini.headers["authorization"] == "Bearer g-key"
    ollama = http_wire.wire_route("ollama", model_id="llama3")
    assert ollama.api_base.endswith("/v1") and ollama.billing == "free"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "a-key")
    anthropic = http_wire.wire_route("anthropic", model_id="claude-sonnet-4-5")
    assert anthropic.protocol == "anthropic-messages"
    assert anthropic.headers["x-api-key"] == "a-key"
    monkeypatch.setenv("AZURE_API_KEY", "z-key")
    with pytest.raises(http_wire.WireRouteError) as azure:
        http_wire.wire_route("azure_openai", model_id="gpt-4o")
    assert azure.value.reason == "provider_endpoint_unconfigured"
