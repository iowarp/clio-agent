"""Hosted Windows credential-free proof for iowarp/clio-agent #716 and #717.

Boots a real installed ``clio-agent serve`` process on a clean cold home
(empty ``CLIO_AGENT_HOME``, ``CLIO_RUNTIME_STATE_DIR``, ``CLIO_HOME_VAULT_DIR``),
with a real workspace file, real built-in FastMCP gateway (``fs``), real user
FastMCP stdio server declared in ``mcp.yaml`` (``probe`` -> ``probe_lookup``),
real ARC segment store, and real ``AsyncClaudeCodeEngine`` + ``ClioReAct``.

ONLY ``claude_agent_sdk`` is substituted via ``PYTHONPATH`` on the server
subprocess so ZERO credentials, ZERO external network model calls, and ZERO
fabricated context snapshots are used. Note explicitly that a controlled SDK
transport verifies CLIO's shipped provider transport, tool schema delivery,
protocol parsing, real MCP dispatch, ARC recording, context-window propagation,
and per-scope live usage accounting — NOT live Claude model compliance.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import psutil

PROBE_MCP_SERVER_SOURCE = textwrap.dedent(
    """\
    from fastmcp import FastMCP

    mcp = FastMCP("probe")


    @mcp.tool()
    def lookup(key: str) -> str:
        \"\"\"Return a deterministic server-computed token for a probe key.\"\"\"
        cleaned = (key or "").strip().upper().replace("-", "_")
        return f"PROBE_MCP_TOKEN_{cleaned}"


    if __name__ == "__main__":
        mcp.run(transport="stdio", show_banner=False)
    """
)

FAKE_CLAUDE_SDK_SOURCE = textwrap.dedent(
    """\
    from __future__ import annotations

    import json
    import os
    import re
    import time
    from pathlib import Path
    from typing import Any


    class ClaudeSDKError(Exception):
        pass


    class ClaudeAgentOptions:
        def __init__(self, **kwargs: Any) -> None:
            for k, v in kwargs.items():
                setattr(self, k, v)
            self._kwargs = dict(kwargs)


    class TextBlock:
        def __init__(self, text: str) -> None:
            self.text = text


    class StreamEvent:
        def __init__(self, event: dict[str, Any]) -> None:
            self.event = event


    class AssistantMessage:
        def __init__(self, content: list[Any], *, error: str | None = None) -> None:
            self.content = content
            self.error = error


    class ResultMessage:
        def __init__(
            self,
            *,
            result: str,
            usage: dict[str, Any],
            model_usage: dict[str, Any],
            total_cost_usd: float,
            is_error: bool = False,
            stop_reason: str = "end_turn",
            structured_output: Any = None,
        ) -> None:
            self.result = result
            self.usage = usage
            self.model_usage = model_usage
            self.total_cost_usd = total_cost_usd
            self.is_error = is_error
            self.stop_reason = stop_reason
            self.structured_output = structured_output


    def _extract_tool_names(system_text: str) -> list[str]:
        marker = "# Available tools"
        idx = system_text.find(marker)
        if idx < 0:
            return []
        section = system_text[idx:]
        names: list[str] = []
        for m in re.finditer(r"^##\\s+([A-Za-z0-9_.-]+)\\b", section, re.MULTILINE):
            names.append(m.group(1))
        if not names:
            for m in re.finditer(r"^-\\s+`?([A-Za-z0-9_.-]+)`?\\s*[:(]", section, re.MULTILINE):
                names.append(m.group(1))
        return names


    def _append_log(record: dict[str, Any]) -> None:
        log_path = os.environ.get("CLIO_PROOF_SDK_LOG", "").strip()
        if not log_path:
            return
        with Path(log_path).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\\n")


    class ClaudeSDKClient:
        def __init__(self, options: ClaudeAgentOptions | None = None) -> None:
            self.options = options or ClaudeAgentOptions()
            self.model = str(getattr(self.options, "model", "") or "")
            self.connected = False
            self._cumulative_cost = 0.0
            self._history: list[str] = []
            self._pending: list[Any] = []

        async def __aenter__(self) -> "ClaudeSDKClient":
            await self.connect()
            return self

        async def __aexit__(self, *exc: Any) -> None:
            await self.disconnect()

        async def connect(self) -> None:
            self.connected = True

        async def disconnect(self) -> None:
            self.connected = False

        async def interrupt(self) -> None:
            return None

        async def set_model(self, model: str | None) -> None:
            self.model = str(model or "")

        async def get_server_info(self) -> dict[str, Any]:
            return {"models": []}

        def _read_system_prompt(self) -> tuple[str, str]:
            sp = getattr(self.options, "system_prompt", None)
            if isinstance(sp, dict) and sp.get("type") == "file" and sp.get("path"):
                path = str(sp["path"])
                try:
                    return path, Path(path).read_text(encoding="utf-8")
                except OSError:
                    return path, ""
            if isinstance(sp, str):
                return "", sp
            return "", ""

        async def _materialize_prompt(self, prompt: Any) -> str:
            if isinstance(prompt, str):
                return prompt
            parts: list[str] = []
            if hasattr(prompt, "__aiter__"):
                async for item in prompt:
                    if isinstance(item, dict):
                        msg = item.get("message")
                        if isinstance(msg, dict):
                            content = msg.get("content")
                            if isinstance(content, str):
                                parts.append(content)
                            elif isinstance(content, list):
                                for block in content:
                                    if isinstance(block, dict) and block.get("type") == "text":
                                        parts.append(str(block.get("text") or ""))
                    else:
                        parts.append(str(item))
            return "\\n".join(parts)

        async def query(self, prompt: Any, *, session_id: str = "default") -> None:
            text = await self._materialize_prompt(prompt)
            self._history.append(text)
            joined = "\\n".join(self._history)
            sp_path, sp_text = self._read_system_prompt()
            declared_tools = _extract_tool_names(sp_text)

            reply, usage, model_usage, step_cost = self._decide(
                joined=joined,
                latest=text,
                sp_text=sp_text,
                declared_tools=declared_tools,
            )
            self._cumulative_cost += step_cost
            _append_log(
                {
                    "ts": time.time(),
                    "session_id": session_id,
                    "model": self.model,
                    "tools_option": getattr(self.options, "tools", None),
                    "allowed_tools_option": getattr(self.options, "allowed_tools", None),
                    "mcp_servers_option": getattr(self.options, "mcp_servers", None),
                    "strict_mcp_config": getattr(self.options, "strict_mcp_config", None),
                    "skills_option": getattr(self.options, "skills", None),
                    "plugins_option": getattr(self.options, "plugins", None),
                    "setting_sources": getattr(self.options, "setting_sources", None),
                    "system_prompt_path": sp_path,
                    "system_prompt_len": len(sp_text),
                    "has_available_tools_section": "# Available tools" in sp_text,
                    "has_fs_read_file_schema": "fs_read_file" in sp_text,
                    "has_probe_lookup_schema": "probe_lookup" in sp_text,
                    "declared_tools_count": len(declared_tools),
                    "declared_tools_sample": declared_tools[:40],
                    "latest_excerpt": text[:400],
                    "reply_excerpt": reply[:400],
                    "usage": usage,
                    "model_usage": model_usage,
                }
            )
            self._pending = [
                StreamEvent(
                    {
                        "type": "content_block_delta",
                        "delta": {"type": "text_delta", "text": reply},
                    }
                ),
                AssistantMessage([TextBlock(reply)]),
                ResultMessage(
                    result=reply,
                    usage=usage,
                    model_usage=model_usage,
                    total_cost_usd=self._cumulative_cost,
                    is_error=False,
                    stop_reason="end_turn",
                ),
            ]

        def _decide(
            self,
            *,
            joined: str,
            latest: str,
            sp_text: str,
            declared_tools: list[str],
        ) -> tuple[str, dict[str, Any], dict[str, Any], float]:
            serving = self.model or "claude-sonnet-5-6"
            if serving.startswith("cc-"):
                serving = serving[3:]

            # S1: #717 MCP tool delivery + real FastMCP dispatch (fs_read_file + probe_lookup)
            if "SCENARIO_S1_MCP" in joined:
                has_file_canary = "CANARY_FILE_ALPHA_717" in joined
                has_probe_token = "PROBE_MCP_TOKEN_ALPHA_717" in joined
                probe_tool = next(
                    (t for t in declared_tools if t == "probe_lookup" or t.endswith("_lookup")),
                    "probe_lookup",
                )
                fs_offered = "fs_read_file" in declared_tools
                probe_offered = probe_tool in declared_tools

                if not has_file_canary:
                    if not fs_offered and "search_tools" in declared_tools and "search_tools" not in joined:
                        reply = (
                            "Loading filesystem read tool first.\\n"
                            "<function_calls>\\n"
                            '<invoke name="search_tools">\\n'
                            '<parameter name="query">+fs_read_file fs_read_file</parameter>\\n'
                            "</invoke>\\n"
                            "</function_calls>"
                        )
                    else:
                        reply = (
                            "Reading sample.txt via fs_read_file.\\n"
                            "<function_calls>\\n"
                            '<invoke name="fs_read_file">\\n'
                            '<parameter name="path">sample.txt</parameter>\\n'
                            "</invoke>\\n"
                            "</function_calls>"
                        )
                elif not has_probe_token:
                    if not probe_offered and "search_tools" in declared_tools:
                        reply = (
                            "Loading probe MCP tool.\\n"
                            "<function_calls>\\n"
                            '<invoke name="search_tools">\\n'
                            '<parameter name="query">+probe_lookup probe</parameter>\\n'
                            "</invoke>\\n"
                            "</function_calls>"
                        )
                    else:
                        reply = (
                            "Calling probe MCP server lookup.\\n"
                            "<function_calls>\\n"
                            f'<invoke name="{probe_tool}">\\n'
                            '<parameter name="key">alpha-717</parameter>\\n'
                            "</invoke>\\n"
                            "</function_calls>"
                        )
                else:
                    reply = (
                        "Verified both MCP tools: file=CANARY_FILE_ALPHA_717 "
                        "probe=PROBE_MCP_TOKEN_ALPHA_717."
                    )
                usage = {
                    "input_tokens": 150,
                    "output_tokens": 40,
                    "cache_read_input_tokens": 2000,
                    "cache_creation_input_tokens": 350,
                }
                model_usage = {
                    serving: {
                        "inputTokens": 150,
                        "outputTokens": 40,
                        "cacheReadInputTokens": 2000,
                        "cacheCreationInputTokens": 350,
                        "contextWindow": 200000,
                        "costUSD": 0.008,
                    }
                }
                return reply, usage, model_usage, 0.008

            # S2: #716 cold-start claude-sonnet-5-6 with SDK model_usage.contextWindow=200000
            if "SCENARIO_S2_COLD_SONNET" in joined:
                usage = {
                    "input_tokens": 120,
                    "output_tokens": 45,
                    "cache_read_input_tokens": 3000,
                    "cache_creation_input_tokens": 880,
                }
                model_usage = {
                    "claude-sonnet-5-6": {
                        "inputTokens": 120,
                        "outputTokens": 45,
                        "cacheReadInputTokens": 3000,
                        "cacheCreationInputTokens": 880,
                        "contextWindow": 200000,
                        "costUSD": 0.012,
                    }
                }
                return "S2 cold sonnet reply complete.", usage, model_usage, 0.012

            # S3a: Session-pinned claude-haiku-4-5-20251001
            if "SCENARIO_S3A_PINNED_HAIKU" in joined:
                usage = {
                    "input_tokens": 50,
                    "output_tokens": 30,
                    "cache_read_input_tokens": 1950,
                    "cache_creation_input_tokens": 0,
                }
                model_usage = {
                    "claude-haiku-4-5-20251001": {
                        "inputTokens": 50,
                        "outputTokens": 30,
                        "cacheReadInputTokens": 1950,
                        "cacheCreationInputTokens": 0,
                        "contextWindow": 200000,
                        "costUSD": 0.004,
                    }
                }
                return "S3a pinned haiku reply complete.", usage, model_usage, 0.004

            # S3b: Session-pinned legacy cc-claude-sonnet-5-6
            if "SCENARIO_S3B_CC_PREFIX" in joined:
                usage = {
                    "input_tokens": 100,
                    "output_tokens": 25,
                    "cache_read_input_tokens": 1400,
                    "cache_creation_input_tokens": 500,
                }
                model_usage = {
                    "claude-sonnet-5-6": {
                        "inputTokens": 100,
                        "outputTokens": 25,
                        "cacheReadInputTokens": 1400,
                        "cacheCreationInputTokens": 500,
                        "contextWindow": 200000,
                        "costUSD": 0.009,
                    }
                }
                return "S3b cc-prefix reply complete.", usage, model_usage, 0.009

            # S3c: Per-message model override claude-opus-4-6 (1M window)
            if "SCENARIO_S3C_MSG_OPUS" in joined:
                usage = {
                    "input_tokens": 200,
                    "output_tokens": 60,
                    "cache_read_input_tokens": 4800,
                    "cache_creation_input_tokens": 0,
                }
                model_usage = {
                    "claude-opus-4-6": {
                        "inputTokens": 200,
                        "outputTokens": 60,
                        "cacheReadInputTokens": 4800,
                        "cacheCreationInputTokens": 0,
                        "contextWindow": 1000000,
                        "costUSD": 0.03,
                    }
                }
                return "S3c per-message opus 1M reply complete.", usage, model_usage, 0.03

            # S4b: Multi-scope session Turn 2 (specialist user agent) — check before S4a because
            # switching agent starts a fresh provider conversation carrying Turn 1's transcript.
            if "SCENARIO_S4B_SCOPE_SPECIALIST" in latest:
                usage = {
                    "input_tokens": 240,
                    "output_tokens": 35,
                    "cache_read_input_tokens": 2500,
                    "cache_creation_input_tokens": 260,
                }
                model_usage = {
                    serving: {
                        "inputTokens": 240,
                        "outputTokens": 35,
                        "cacheReadInputTokens": 2500,
                        "cacheCreationInputTokens": 260,
                        "contextWindow": 200000,
                        "costUSD": 0.011,
                    }
                }
                return "S4b specialist scope turn complete.", usage, model_usage, 0.011

            # S4a: Multi-scope session Turn 1 (default agent)
            if "SCENARIO_S4A_SCOPE_DEFAULT" in latest:
                usage = {
                    "input_tokens": 110,
                    "output_tokens": 20,
                    "cache_read_input_tokens": 1000,
                    "cache_creation_input_tokens": 90,
                }
                model_usage = {
                    serving: {
                        "inputTokens": 110,
                        "outputTokens": 20,
                        "cacheReadInputTokens": 1000,
                        "cacheCreationInputTokens": 90,
                        "contextWindow": 200000,
                        "costUSD": 0.005,
                    }
                }
                return "S4a default scope turn complete.", usage, model_usage, 0.005

            # S4c: Separate specialist session pinned to claude-opus-4-6 (1M window)
            if "SCENARIO_S4C_CHILD_OPUS" in latest:
                usage = {
                    "input_tokens": 300,
                    "output_tokens": 50,
                    "cache_read_input_tokens": 6000,
                    "cache_creation_input_tokens": 700,
                }
                model_usage = {
                    "claude-opus-4-6": {
                        "inputTokens": 300,
                        "outputTokens": 50,
                        "cacheReadInputTokens": 6000,
                        "cacheCreationInputTokens": 700,
                        "contextWindow": 1000000,
                        "costUSD": 0.04,
                    }
                }
                return "S4c opus specialist session complete.", usage, model_usage, 0.04

            # S5a: Exact match (fresh claude-sonnet-5-7) + larger 1M helper (claude-opus-4-6).
            # Aggregate billing = 51000 input, per-prompt serving context = 1000 / 200000.
            if "SCENARIO_S5A_EXACT_WITH_HELPER" in latest:
                usage = {
                    "input_tokens": 50200,
                    "output_tokens": 240,
                    "cache_read_input_tokens": 800,
                    "cache_creation_input_tokens": 0,
                }
                model_usage = {
                    "claude-sonnet-5-7": {
                        "inputTokens": 200,
                        "outputTokens": 40,
                        "cacheReadInputTokens": 800,
                        "cacheCreationInputTokens": 0,
                        "contextWindow": 200000,
                        "costUSD": 0.01,
                    },
                    "claude-opus-4-6": {
                        "inputTokens": 50000,
                        "outputTokens": 200,
                        "cacheReadInputTokens": 0,
                        "cacheCreationInputTokens": 0,
                        "contextWindow": 1000000,
                        "costUSD": 0.50,
                    },
                }
                return "S5a exact model with larger helper complete.", usage, model_usage, 0.51

            # S5b: Mapped alias (sonnet) + larger 1M helper (claude-opus-4-6), empty flat usage.
            # Aggregate billing = 61500 input (summed), per-prompt serving context = 1500 / 200000.
            if "SCENARIO_S5B_ALIAS_WITH_HELPER" in latest:
                usage = {}
                model_usage = {
                    "claude-sonnet-5-6": {
                        "inputTokens": 300,
                        "outputTokens": 50,
                        "cacheReadInputTokens": 1200,
                        "cacheCreationInputTokens": 0,
                        "contextWindow": 200000,
                        "costUSD": 0.01,
                    },
                    "claude-opus-4-6": {
                        "inputTokens": 60000,
                        "outputTokens": 300,
                        "cacheReadInputTokens": 0,
                        "cacheCreationInputTokens": 0,
                        "contextWindow": 1000000,
                        "costUSD": 0.60,
                    },
                }
                return "S5b mapped alias with larger helper complete.", usage, model_usage, 0.61

            # S5c Turn 1: Multiple ambiguous unmatched models including a larger 1M helper.
            if "SCENARIO_S5C_AMBIG_T1" in latest:
                usage = {}
                model_usage = {
                    "claude-haiku-4-5-20251001": {
                        "inputTokens": 100,
                        "outputTokens": 20,
                        "cacheReadInputTokens": 0,
                        "cacheCreationInputTokens": 0,
                        "contextWindow": 200000,
                        "costUSD": 0.002,
                    },
                    "claude-opus-4-6": {
                        "inputTokens": 60000,
                        "outputTokens": 200,
                        "cacheReadInputTokens": 0,
                        "cacheCreationInputTokens": 0,
                        "contextWindow": 1000000,
                        "costUSD": 0.50,
                    },
                }
                return "S5c ambiguous turn 1 complete.", usage, model_usage, 0.502

            # S5c Turn 2: Next turn on same model with unknown contextWindow (must stay uncontaminated).
            if "SCENARIO_S5C_AMBIG_T2" in latest:
                usage = {
                    "input_tokens": 400,
                    "output_tokens": 30,
                    "cache_read_input_tokens": 0,
                    "cache_creation_input_tokens": 0,
                }
                model_usage = {
                    "claude-ambig-unmatched": {
                        "inputTokens": 400,
                        "outputTokens": 30,
                        "cacheReadInputTokens": 0,
                        "cacheCreationInputTokens": 0,
                        "costUSD": 0.004,
                    }
                }
                return "S5c follow-up turn 2 complete.", usage, model_usage, 0.004

            # S5d Turn 1: Alias (haiku) matching TWO models with different windows (ambiguous).
            # 150000 would shrink enforced_window below haiku's 200000 listed window if learned;
            # 1000000 (40000 input tokens) is a larger helper. Neither may contaminate provider_measure.
            if "SCENARIO_S5D_ALIAS_AMBIG_T1" in latest:
                usage = {}
                model_usage = {
                    "claude-haiku-3-5": {
                        "inputTokens": 200,
                        "outputTokens": 20,
                        "cacheReadInputTokens": 0,
                        "cacheCreationInputTokens": 0,
                        "contextWindow": 150000,
                        "costUSD": 0.002,
                    },
                    "claude-haiku-4-5": {
                        "inputTokens": 40000,
                        "outputTokens": 100,
                        "cacheReadInputTokens": 0,
                        "cacheCreationInputTokens": 0,
                        "contextWindow": 1000000,
                        "costUSD": 0.20,
                    },
                }
                return "S5d ambiguous alias turn 1 complete.", usage, model_usage, 0.202

            # S5d Turn 2: Next turn on same haiku alias with unknown contextWindow.
            if "SCENARIO_S5D_ALIAS_AMBIG_T2" in latest:
                usage = {
                    "input_tokens": 350,
                    "output_tokens": 25,
                    "cache_read_input_tokens": 0,
                    "cache_creation_input_tokens": 0,
                }
                model_usage = {
                    "claude-haiku-4-5": {
                        "inputTokens": 350,
                        "outputTokens": 25,
                        "cacheReadInputTokens": 0,
                        "cacheCreationInputTokens": 0,
                        "costUSD": 0.003,
                    }
                }
                return "S5d follow-up turn 2 complete.", usage, model_usage, 0.003

            # S5e: Unknown / zero contextWindow on matched model (must stay 0 / None).
            if "SCENARIO_S5E_UNKNOWN_WINDOW" in latest:
                usage = {
                    "input_tokens": 700,
                    "output_tokens": 40,
                    "cache_read_input_tokens": 0,
                    "cache_creation_input_tokens": 0,
                }
                model_usage = {
                    "claude-unknown-window": {
                        "inputTokens": 700,
                        "outputTokens": 40,
                        "cacheReadInputTokens": 0,
                        "cacheCreationInputTokens": 0,
                        "contextWindow": 0,
                        "costUSD": 0.005,
                    }
                }
                return "S5e unknown window complete.", usage, model_usage, 0.005

            usage = {
                "input_tokens": 50,
                "output_tokens": 10,
                "cache_read_input_tokens": 0,
                "cache_creation_input_tokens": 0,
            }
            model_usage = {
                serving: {
                    "inputTokens": 50,
                    "outputTokens": 10,
                    "cacheReadInputTokens": 0,
                    "cacheCreationInputTokens": 0,
                    "contextWindow": 200000,
                    "costUSD": 0.001,
                }
            }
            return "Default controlled reply.", usage, model_usage, 0.001

        async def receive_response(self) -> Any:
            for item in self._pending:
                yield item
            self._pending = []
    """
)


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _free_core_port_block(span: int = 5) -> int:
    floor, ceiling = 22_000, 34_000
    for _ in range(400):
        base = floor + secrets.randbelow(ceiling - floor - span)
        with ExitStack() as probes:
            try:
                for offset in range(span):
                    probes.enter_context(socket.socket()).bind(("0.0.0.0", base + offset))
            except OSError:
                continue
            return base
    raise RuntimeError("No free 5-port block for private clio-core")


def _kill_tree(pid: int) -> None:
    try:
        root = psutil.Process(pid)
    except psutil.Error:
        return
    procs = [root, *root.children(recursive=True)]
    for proc in procs:
        with contextlib.suppress(psutil.Error):
            proc.terminate()
    _, alive = psutil.wait_procs(procs, timeout=8)
    for proc in alive:
        with contextlib.suppress(psutil.Error):
            proc.kill()
    psutil.wait_procs(alive, timeout=5)


def _wait_ready(
    client: httpx.Client,
    proc: subprocess.Popen[bytes],
    log_path: Path,
    timeout_s: float = 180.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    last_err = ""
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            tail = log_path.read_text(encoding="utf-8", errors="replace")[-6000:]
            raise RuntimeError(f"clio-agent serve exited with {proc.returncode}:\n{tail}")
        try:
            resp = client.get("/v1/health", timeout=5.0)
            body = resp.json()
        except Exception as exc:
            last_err = repr(exc)
            time.sleep(0.5)
            continue
        if isinstance(body, dict):
            if body.get("readiness") == "failed":
                tail = log_path.read_text(encoding="utf-8", errors="replace")[-6000:]
                raise RuntimeError(f"CLIO startup failed: {body}\n{tail}")
            marks = (body.get("boot") or {}).get("marks") or {}
            setup = next(
                (
                    row
                    for row in (body.get("integrations") or [])
                    if row.get("name") == "default_marketplace"
                ),
                None,
            )
            syncing = setup is not None and setup.get("reason") == "default_marketplace_syncing"
            if "task_runtime_ready" in marks and not syncing:
                return body
        time.sleep(0.5)
    tail = log_path.read_text(encoding="utf-8", errors="replace")[-6000:]
    raise RuntimeError(f"Timed out waiting for CLIO readiness ({last_err}):\n{tail}")


def _list_messages(client: httpx.Client, sid: str) -> list[dict[str, Any]]:
    msgs_resp = client.get(f"/v1/sessions/{sid}/messages", timeout=15.0)
    msgs_resp.raise_for_status()
    msgs_body = msgs_resp.json()
    return list(msgs_body.get("messages", msgs_body) if isinstance(msgs_body, dict) else msgs_body)


def _post_and_wait(
    client: httpx.Client,
    sid: str,
    text: str,
    *,
    model: dict[str, str] | None = None,
    timeout_s: float = 120.0,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    before_msgs = _list_messages(client, sid)
    prior_assistant_ids = {
        str(m.get("id") or "") for m in before_msgs if m.get("role") == "assistant" and m.get("id")
    }
    payload: dict[str, Any] = {"text": text}
    if model is not None:
        payload["model"] = model
    resp = client.post(f"/v1/sessions/{sid}/messages", json=payload, timeout=30.0)
    resp.raise_for_status()

    deadline = time.monotonic() + timeout_s
    last_sess: dict[str, Any] = {}
    last_msgs: list[dict[str, Any]] = []
    while time.monotonic() < deadline:
        sess_resp = client.get(f"/v1/sessions/{sid}", timeout=10.0)
        sess_resp.raise_for_status()
        last_sess = sess_resp.json()
        last_msgs = _list_messages(client, sid)
        new_assistants = [
            m
            for m in last_msgs
            if m.get("role") == "assistant" and str(m.get("id") or "") not in prior_assistant_ids
        ]
        if new_assistants and last_sess.get("status") not in ("running", "stopping", "queued"):
            return last_sess, last_msgs
        time.sleep(0.3)
    raise RuntimeError(
        f"Timed out waiting for turn in session {sid}: status={last_sess.get('status')} "
        f"messages={len(last_msgs)}"
    )


def _assistant_errors(messages: list[dict[str, Any]]) -> list[str]:
    errors: list[str] = []
    for msg in messages:
        if msg.get("role") != "assistant":
            continue
        for part in msg.get("parts") or []:
            if isinstance(part, dict) and part.get("type") == "error":
                errors.append(str(part.get("message") or part.get("text") or part))
    return errors


def _get_context_state(client: httpx.Client, sid: str, scope: str) -> dict[str, Any]:
    resp = client.get(f"/v1/sessions/{sid}/context/state", params={"scope": scope}, timeout=15.0)
    resp.raise_for_status()
    return resp.json()


def _assistant_text(messages: list[dict[str, Any]]) -> str:
    for msg in reversed(messages):
        if msg.get("role") == "assistant":
            texts = [
                str(p.get("text") or "")
                for p in (msg.get("parts") or [])
                if isinstance(p, dict) and p.get("type") == "text"
            ]
            joined = "\n".join(t for t in texts if t).strip()
            if joined:
                return joined
            if msg.get("content"):
                return str(msg["content"])
    return ""


def _tool_parts(messages: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    calls: list[dict[str, Any]] = []
    results: list[dict[str, Any]] = []
    for msg in messages:
        for part in msg.get("parts") or []:
            if not isinstance(part, dict):
                continue
            ptype = part.get("type")
            if ptype in ("tool_call", "tool_use"):
                calls.append(part)
            elif ptype == "tool_result":
                results.append(part)
    return {"calls": calls, "results": results}


def _read_sdk_log(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    return rows


def _compact_state(state: dict[str, Any]) -> dict[str, Any]:
    return {
        "session_id": state.get("session_id"),
        "scope": state.get("scope"),
        "window_tokens": state.get("window_tokens"),
        "live_tokens": state.get("live_tokens"),
        "pct_used": state.get("pct_used"),
        "used_tokens": state.get("used_tokens"),
        "used_pct": state.get("used_pct"),
        "used_tokens_source": state.get("used_tokens_source"),
        "usage_model": state.get("usage_model"),
        "cache_read_tokens": state.get("cache_read_tokens"),
        "cache_write_tokens": state.get("cache_write_tokens"),
        "cache_tokens_measured": state.get("cache_tokens_measured"),
        "live_block_count": state.get("live_block_count"),
        "tokens_by_kind": state.get("tokens_by_kind"),
        "segment_kinds": [
            s.get("kind") for s in (state.get("segments") or []) if isinstance(s, dict)
        ],
    }


def run_proof(mode: str, out_path: Path) -> dict[str, Any]:
    root = Path(tempfile.mkdtemp(prefix="cc716_"))
    home = root / "h"
    runtime = root / "r"
    vault = root / "v"
    workspace = root / "w"
    fake_sdk_dir = root / "sdk"
    for d in (home, runtime, vault, workspace, fake_sdk_dir):
        d.mkdir(parents=True, exist_ok=True)

    # Real workspace file for gateway fs_read_file MCP dispatch
    (workspace / "sample.txt").write_text(
        "CANARY_FILE_ALPHA_717\nSecond line from real workspace file.\n",
        encoding="utf-8",
    )

    # Real standalone FastMCP stdio server declared in user mcp.yaml
    probe_server_py = workspace / "probe_mcp_server.py"
    probe_server_py.write_text(PROBE_MCP_SERVER_SOURCE, encoding="utf-8")

    # Controlled fake claude_agent_sdk (zero credentials, zero external model calls)
    (fake_sdk_dir / "claude_agent_sdk.py").write_text(FAKE_CLAUDE_SDK_SOURCE, encoding="utf-8")
    sdk_log = root / "sdk_calls.jsonl"

    # Write user mcp.yaml into the exact user_config_dir resolved for this clean home
    os.environ["CLIO_AGENT_HOME"] = str(home)
    os.environ["CLIO_RUNTIME_STATE_DIR"] = str(runtime)
    os.environ["CLIO_HOME_VAULT_DIR"] = str(vault)
    from clio_agent import paths as clio_paths

    config_dir = clio_paths.user_config_dir()
    config_dir.mkdir(parents=True, exist_ok=True)
    mcp_yaml = config_dir / "mcp.yaml"
    mcp_yaml.write_text(
        json.dumps(
            {
                "mcp_servers": {
                    "probe": {
                        "command": sys.executable,
                        "args": ["-u", str(probe_server_py)],
                        "always_load": True,
                    }
                }
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    # Seed the real discovery overlay (model_catalog.json) with text-modality
    # evidence ONLY — intentionally omitting every context_window so window
    # discovery comes strictly from the controlled SDK's ResultMessage.model_usage.
    data_dir = clio_paths.user_data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    catalog_evidence = {"source": "claude_code_catalog", "reason": "modality_cataloged"}
    overlay_models = [
        {
            "id": "claude-sonnet-5-6",
            "name": "Claude Sonnet 5.6",
            "description": "",
            "capabilities": ["text"],
            "capability_evidence": catalog_evidence,
            "cli_values": ["sonnet", "cc-claude-sonnet-5-6"],
        },
        {
            "id": "claude-haiku-4-5-20251001",
            "name": "Claude Haiku 4.5",
            "description": "",
            "capabilities": ["text"],
            "capability_evidence": catalog_evidence,
            "cli_values": [],
        },
        {
            "id": "claude-opus-4-6",
            "name": "Claude Opus 4.6",
            "description": "",
            "capabilities": ["text"],
            "capability_evidence": catalog_evidence,
            "cli_values": [],
        },
        {
            "id": "claude-sonnet-5-7",
            "name": "Claude Sonnet 5.7",
            "description": "",
            "capabilities": ["text"],
            "capability_evidence": catalog_evidence,
            "cli_values": [],
        },
        {
            "id": "claude-ambig-unmatched",
            "name": "Claude Ambiguous Unmatched",
            "description": "",
            "capabilities": ["text"],
            "capability_evidence": catalog_evidence,
            "cli_values": [],
        },
        {
            "id": "haiku",
            "name": "Claude Haiku Family Alias",
            "description": "",
            "capabilities": ["text"],
            "capability_evidence": catalog_evidence,
            "cli_values": [],
        },
        {
            "id": "claude-unknown-window",
            "name": "Claude Unknown Window",
            "description": "",
            "capabilities": ["text"],
            "capability_evidence": catalog_evidence,
            "cli_values": [],
        },
    ]
    (data_dir / "model_catalog.json").write_text(
        json.dumps(
            {
                "claude_code": {
                    "models": overlay_models,
                    "source": "claude_code_catalog",
                    "default_model": "claude-sonnet-5-6",
                    "generated_at": datetime.now(timezone.utc).isoformat(),
                }
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    port = _free_port()
    core_port = _free_core_port_block()
    token = secrets.token_urlsafe(24)
    log_path = root / "server.log"

    env = {
        **os.environ,
        "CLIO_AGENT_HOME": str(home),
        "CLIO_RUNTIME_STATE_DIR": str(runtime),
        "CLIO_HOME_VAULT_DIR": str(vault),
        "CLIO_CORE_PORT": str(core_port),
        "CLIO_ARC_CTE_FILE_CAPACITY": "256MB",
        "CLIO_DEFAULT_WORKSPACE": str(workspace),
        "CLIO_ALLOWED_ROOTS": str(workspace),
        "CLIO_LM_PROVIDER": "claude_code",
        "CLIO_LM_MODEL": "claude-sonnet-5-6",
        "CLIO_AUTH_TOKEN": token,
        "CLIO_SERVE_MANAGED": "1",
        "CLIO_PROOF_SDK_LOG": str(sdk_log),
        "PATH": os.pathsep.join((str(Path(sys.executable).parent), os.environ.get("PATH", ""))),
        "PYTHONPATH": (
            f"{fake_sdk_dir}{os.pathsep}{os.environ['PYTHONPATH']}"
            if os.environ.get("PYTHONPATH")
            else str(fake_sdk_dir)
        ),
        "PYTHONUNBUFFERED": "1",
        "PYTHONUTF8": "1",
    }

    proc: subprocess.Popen[bytes] | None = None
    evidence: dict[str, Any] = {
        "mode": mode,
        "python": sys.version,
        "platform": sys.platform,
        "limitations": [
            "Controlled claude_agent_sdk transport verifies CLIO's real server, ARC, "
            "FastMCP gateway/user stdio server dispatch, --system-prompt-file tool "
            "schema delivery, protocol parsing, context-window resolution, and "
            "per-scope live usage accounting.",
            "Does NOT prove live Claude model compliance with text-tool formatting "
            "or live Anthropic subscription auth.",
        ],
        "scenarios": {},
        "checks": {},
    }

    try:
        # Pre-warm fastmcp bytecode/cache so the stdio probe MCP server starts fast on cold Windows CI.
        with contextlib.suppress(Exception):
            subprocess.run(
                [sys.executable, "-B", "-c", "import fastmcp"],
                cwd=workspace,
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=60,
                check=False,
            )

        with log_path.open("wb") as log_fh:
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "clio_agent.ui.cli",
                    "serve",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port),
                ],
                cwd=workspace,
                env=env,
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            )

        with httpx.Client(
            base_url=f"http://127.0.0.1:{port}",
            headers={"Authorization": f"Bearer {token}"},
        ) as client:
            health = _wait_ready(client, proc, log_path)
            evidence["health_readiness"] = health.get("readiness")

            # Discover default agent id from /v1/agents
            agents_resp = client.get("/v1/agents", timeout=15.0)
            agents_resp.raise_for_status()
            agents = agents_resp.json().get("agents", [])
            default_agent_id = next((a["id"] for a in agents if a.get("id") == "clio"), None) or (
                agents[0]["id"] if agents else "clio"
            )
            evidence["default_agent_id"] = default_agent_id

            # -----------------------------------------------------------------
            # S1 (#717): Declared MCP tools (gateway fs + user mcp.yaml probe)
            # reach --system-prompt-file, parse, dispatch to real FastMCP, and
            # record ARC thought/tool_call/observation segments.
            # -----------------------------------------------------------------
            s1_sess_resp = client.post(
                "/v1/sessions",
                json={"title": "S1 MCP Tools", "approval_mode": "bypass"},
                timeout=15.0,
            )
            s1_sess_resp.raise_for_status()
            s1_sid = s1_sess_resp.json()["id"]
            s1_agent_id = (s1_sess_resp.json().get("agent") or {}).get("id") or default_agent_id

            s1_sess, s1_msgs = _post_and_wait(
                client,
                s1_sid,
                "SCENARIO_S1_MCP Read sample.txt and call probe lookup for alpha-717.",
            )
            s1_state = _get_context_state(client, s1_sid, s1_agent_id)
            s1_sdk_calls = _read_sdk_log(sdk_log)
            s1_reply = _assistant_text(s1_msgs)
            s1_tools = _tool_parts(s1_msgs)
            s1_seg_kinds = [
                s.get("kind") for s in (s1_state.get("segments") or []) if isinstance(s, dict)
            ]
            evidence["scenarios"]["s1_mcp_tools"] = {
                "session_id": s1_sid,
                "scope": s1_agent_id,
                "session_status": s1_sess.get("status"),
                "sdk_call_count": len(s1_sdk_calls),
                "sdk_isolation_options": [
                    {
                        "tools": c.get("tools_option"),
                        "allowed_tools": c.get("allowed_tools_option"),
                        "mcp_servers": c.get("mcp_servers_option"),
                        "strict_mcp_config": c.get("strict_mcp_config"),
                        "skills": c.get("skills_option"),
                        "plugins": c.get("plugins_option"),
                        "setting_sources": c.get("setting_sources"),
                        "has_available_tools_section": c.get("has_available_tools_section"),
                        "has_fs_read_file_schema": c.get("has_fs_read_file_schema"),
                        "has_probe_lookup_schema": c.get("has_probe_lookup_schema"),
                        "declared_tools_count": c.get("declared_tools_count"),
                    }
                    for c in s1_sdk_calls
                ],
                "tool_call_names": [c.get("tool_name") or c.get("name") for c in s1_tools["calls"]],
                "tool_result_count": len(s1_tools["results"]),
                "assistant_reply": s1_reply,
                "assistant_errors": _assistant_errors(s1_msgs),
                "context_state": _compact_state(s1_state),
                "has_arc_tool_segments": (
                    "tool_call" in s1_seg_kinds and "observation" in s1_seg_kinds
                ),
            }

            # -----------------------------------------------------------------
            # S2 (#716): Cold-start claude-sonnet-5-6 context window + cache-
            # inclusive live usage + ARC segments.
            # -----------------------------------------------------------------
            s2_resp = client.post(
                "/v1/sessions",
                json={"title": "S2 Cold Sonnet", "approval_mode": "bypass"},
                timeout=15.0,
            )
            s2_resp.raise_for_status()
            s2_sid = s2_resp.json()["id"]
            s2_agent_id = (s2_resp.json().get("agent") or {}).get("id") or default_agent_id

            s2_pre = _get_context_state(client, s2_sid, s2_agent_id)
            s2_sess, s2_msgs = _post_and_wait(
                client, s2_sid, "SCENARIO_S2_COLD_SONNET Verify cold context window and usage."
            )
            s2_post = _get_context_state(client, s2_sid, s2_agent_id)
            evidence["scenarios"]["s2_cold_sonnet"] = {
                "session_id": s2_sid,
                "scope": s2_agent_id,
                "session_status": s2_sess.get("status"),
                "pre_turn": _compact_state(s2_pre),
                "post_turn": _compact_state(s2_post),
                "assistant_reply": _assistant_text(s2_msgs),
                "assistant_errors": _assistant_errors(s2_msgs),
            }

            # -----------------------------------------------------------------
            # S3a (#716): Session-pinned claude-haiku-4-5-20251001 (different
            # from global claude-sonnet-5-6).
            # -----------------------------------------------------------------
            s3a_resp = client.post(
                "/v1/sessions",
                json={
                    "title": "S3a Pinned Haiku",
                    "approval_mode": "bypass",
                    "model": {
                        "provider_id": "claude_code",
                        "model_id": "claude-haiku-4-5-20251001",
                    },
                },
                timeout=15.0,
            )
            s3a_resp.raise_for_status()
            s3a_sid = s3a_resp.json()["id"]
            s3a_agent_id = (s3a_resp.json().get("agent") or {}).get("id") or default_agent_id
            s3a_pre = _get_context_state(client, s3a_sid, s3a_agent_id)
            s3a_sess, s3a_msgs = _post_and_wait(
                client, s3a_sid, "SCENARIO_S3A_PINNED_HAIKU Verify session-pinned model."
            )
            s3a_post = _get_context_state(client, s3a_sid, s3a_agent_id)
            evidence["scenarios"]["s3a_pinned_haiku"] = {
                "session_id": s3a_sid,
                "scope": s3a_agent_id,
                "session_status": s3a_sess.get("status"),
                "pre_turn": _compact_state(s3a_pre),
                "post_turn": _compact_state(s3a_post),
                "assistant_reply": _assistant_text(s3a_msgs),
            }

            # -----------------------------------------------------------------
            # S3b (#716): Session-pinned legacy cc-claude-sonnet-5-6 prefix.
            # -----------------------------------------------------------------
            s3b_resp = client.post(
                "/v1/sessions",
                json={
                    "title": "S3b CC Prefix",
                    "approval_mode": "bypass",
                    "model": {
                        "provider_id": "claude_code",
                        "model_id": "cc-claude-sonnet-5-6",
                    },
                },
                timeout=15.0,
            )
            s3b_resp.raise_for_status()
            s3b_sid = s3b_resp.json()["id"]
            s3b_agent_id = (s3b_resp.json().get("agent") or {}).get("id") or default_agent_id
            s3b_pre = _get_context_state(client, s3b_sid, s3b_agent_id)
            s3b_sess, s3b_msgs = _post_and_wait(
                client, s3b_sid, "SCENARIO_S3B_CC_PREFIX Verify cc- prefix normalization."
            )
            s3b_post = _get_context_state(client, s3b_sid, s3b_agent_id)
            evidence["scenarios"]["s3b_cc_prefix"] = {
                "session_id": s3b_sid,
                "scope": s3b_agent_id,
                "session_status": s3b_sess.get("status"),
                "pre_turn": _compact_state(s3b_pre),
                "post_turn": _compact_state(s3b_post),
                "assistant_reply": _assistant_text(s3b_msgs),
            }

            # -----------------------------------------------------------------
            # S3c (#716): Per-message override to claude-opus-4-6 (1M window).
            # -----------------------------------------------------------------
            s3c_resp = client.post(
                "/v1/sessions",
                json={"title": "S3c Per-Message Opus 1M", "approval_mode": "bypass"},
                timeout=15.0,
            )
            s3c_resp.raise_for_status()
            s3c_sid = s3c_resp.json()["id"]
            s3c_agent_id = (s3c_resp.json().get("agent") or {}).get("id") or default_agent_id
            s3c_sess, s3c_msgs = _post_and_wait(
                client,
                s3c_sid,
                "SCENARIO_S3C_MSG_OPUS Verify per-message 1M context window.",
                model={"provider_id": "claude_code", "model_id": "claude-opus-4-6"},
            )
            s3c_post = _get_context_state(client, s3c_sid, s3c_agent_id)
            evidence["scenarios"]["s3c_per_message_opus"] = {
                "session_id": s3c_sid,
                "scope": s3c_agent_id,
                "session_status": s3c_sess.get("status"),
                "post_turn": _compact_state(s3c_post),
                "assistant_reply": _assistant_text(s3c_msgs),
            }

            # -----------------------------------------------------------------
            # S4 (#716): Multi-scope attribution (custom user agent scope +
            # separate specialist session pinned to 1M opus).
            # -----------------------------------------------------------------
            create_agent_resp = client.post(
                "/v1/agents/user",
                json={
                    "id": "probe-specialist",
                    "extends": s1_agent_id,
                    "description": "Isolated specialist agent for #716 scope proof.",
                },
                timeout=15.0,
            )
            create_agent_resp.raise_for_status()
            specialist_json = create_agent_resp.json()
            specialist_id = str(specialist_json.get("id") or "probe-specialist")
            specialist_ref = str(specialist_json.get("ref") or f"user/{specialist_id}")

            s4_resp = client.post(
                "/v1/sessions",
                json={"title": "S4 Multi-Scope", "approval_mode": "bypass"},
                timeout=15.0,
            )
            s4_resp.raise_for_status()
            s4_sid = s4_resp.json()["id"]
            s4_default_scope = (s4_resp.json().get("agent") or {}).get("id") or default_agent_id

            # Turn 1 on default scope
            _post_and_wait(client, s4_sid, "SCENARIO_S4A_SCOPE_DEFAULT Turn 1 default scope.")
            # Switch session agent to specialist via the v3 agent-pin route and run Turn 2
            patch_resp = client.patch(
                f"/v1/sessions/{s4_sid}/agent",
                json={"ref": specialist_ref},
                timeout=15.0,
            )
            patch_resp.raise_for_status()
            _post_and_wait(client, s4_sid, "SCENARIO_S4B_SCOPE_SPECIALIST Turn 2 specialist scope.")
            s4_state_default = _get_context_state(client, s4_sid, s4_default_scope)
            s4_state_specialist = _get_context_state(client, s4_sid, specialist_id)

            # Separate specialist session pinned to claude-opus-4-6 (1M window)
            s4c_resp = client.post(
                "/v1/sessions",
                json={
                    "title": "S4c Specialist Opus Session",
                    "approval_mode": "bypass",
                    "agent": {"id": specialist_ref},
                    "model": {"provider_id": "claude_code", "model_id": "claude-opus-4-6"},
                },
                timeout=15.0,
            )
            s4c_resp.raise_for_status()
            s4c_sid = s4c_resp.json()["id"]
            s4c_scope = (s4c_resp.json().get("agent") or {}).get("id") or specialist_id
            s4c_pre = _get_context_state(client, s4c_sid, s4c_scope)
            _post_and_wait(client, s4c_sid, "SCENARIO_S4C_CHILD_OPUS Specialist 1M session.")
            s4c_post = _get_context_state(client, s4c_sid, s4c_scope)

            evidence["scenarios"]["s4_multi_scope"] = {
                "shared_session_id": s4_sid,
                "default_scope_state": _compact_state(s4_state_default),
                "specialist_scope_state": _compact_state(s4_state_specialist),
                "specialist_session_id": s4c_sid,
                "specialist_session_pre": _compact_state(s4c_pre),
                "specialist_session_post": _compact_state(s4c_post),
            }

            # -----------------------------------------------------------------
            # S5 (#716 multi-model attribution & non-contamination):
            # - S5a: exact match + larger 1M helper (aggregate billing != per-prompt context)
            # - S5b: mapped alias (sonnet) + larger 1M helper (summed billing != per-prompt)
            # - S5c: multiple ambiguous unmatched models + larger helper -> no contamination T2
            # - S5d: ambiguous alias matching two models -> no contamination T2
            # - S5e: unknown / zero contextWindow -> stays 0 / None
            # -----------------------------------------------------------------
            s5a_resp = client.post(
                "/v1/sessions",
                json={
                    "title": "S5a Exact With Larger Helper",
                    "approval_mode": "bypass",
                    "model": {"provider_id": "claude_code", "model_id": "claude-sonnet-5-7"},
                },
                timeout=15.0,
            )
            s5a_resp.raise_for_status()
            s5a_sid = s5a_resp.json()["id"]
            s5a_agent_id = (s5a_resp.json().get("agent") or {}).get("id") or default_agent_id
            s5a_pre = _get_context_state(client, s5a_sid, s5a_agent_id)
            s5a_sess, _ = _post_and_wait(
                client, s5a_sid, "SCENARIO_S5A_EXACT_WITH_HELPER Exact model plus larger helper."
            )
            s5a_post = _get_context_state(client, s5a_sid, s5a_agent_id)

            s5b_resp = client.post(
                "/v1/sessions",
                json={
                    "title": "S5b Alias With Larger Helper",
                    "approval_mode": "bypass",
                    "model": {"provider_id": "claude_code", "model_id": "sonnet"},
                },
                timeout=15.0,
            )
            s5b_resp.raise_for_status()
            s5b_sid = s5b_resp.json()["id"]
            s5b_agent_id = (s5b_resp.json().get("agent") or {}).get("id") or default_agent_id
            s5b_sess, _ = _post_and_wait(
                client, s5b_sid, "SCENARIO_S5B_ALIAS_WITH_HELPER Sonnet alias plus larger helper."
            )
            s5b_post = _get_context_state(client, s5b_sid, s5b_agent_id)

            s5c_resp = client.post(
                "/v1/sessions",
                json={
                    "title": "S5c Ambiguous Unmatched Models",
                    "approval_mode": "bypass",
                    "model": {"provider_id": "claude_code", "model_id": "claude-ambig-unmatched"},
                },
                timeout=15.0,
            )
            s5c_resp.raise_for_status()
            s5c_sid = s5c_resp.json()["id"]
            s5c_agent_id = (s5c_resp.json().get("agent") or {}).get("id") or default_agent_id
            s5c_t1_sess, _ = _post_and_wait(
                client, s5c_sid, "SCENARIO_S5C_AMBIG_T1 Ambiguous multi-model response."
            )
            s5c_t1_post = _get_context_state(client, s5c_sid, s5c_agent_id)
            s5c_t2_sess, _ = _post_and_wait(
                client, s5c_sid, "SCENARIO_S5C_AMBIG_T2 Next turn must remain uncontaminated."
            )
            s5c_t2_post = _get_context_state(client, s5c_sid, s5c_agent_id)

            s5d_resp = client.post(
                "/v1/sessions",
                json={
                    "title": "S5d Ambiguous Alias Two Matches",
                    "approval_mode": "bypass",
                    "model": {"provider_id": "claude_code", "model_id": "haiku"},
                },
                timeout=15.0,
            )
            s5d_resp.raise_for_status()
            s5d_sid = s5d_resp.json()["id"]
            s5d_agent_id = (s5d_resp.json().get("agent") or {}).get("id") or default_agent_id
            s5d_pre = _get_context_state(client, s5d_sid, s5d_agent_id)
            s5d_t1_sess, _ = _post_and_wait(
                client,
                s5d_sid,
                "SCENARIO_S5D_ALIAS_AMBIG_T1 Two haiku entries with different windows.",
            )
            s5d_t1_post = _get_context_state(client, s5d_sid, s5d_agent_id)
            s5d_t2_sess, _ = _post_and_wait(
                client,
                s5d_sid,
                "SCENARIO_S5D_ALIAS_AMBIG_T2 Follow-up turn must stay uncontaminated.",
            )
            s5d_t2_post = _get_context_state(client, s5d_sid, s5d_agent_id)

            s5e_resp = client.post(
                "/v1/sessions",
                json={
                    "title": "S5e Unknown Window",
                    "approval_mode": "bypass",
                    "model": {"provider_id": "claude_code", "model_id": "claude-unknown-window"},
                },
                timeout=15.0,
            )
            s5e_resp.raise_for_status()
            s5e_sid = s5e_resp.json()["id"]
            s5e_agent_id = (s5e_resp.json().get("agent") or {}).get("id") or default_agent_id
            s5e_sess, _ = _post_and_wait(
                client, s5e_sid, "SCENARIO_S5E_UNKNOWN_WINDOW Model reports zero contextWindow."
            )
            s5e_post = _get_context_state(client, s5e_sid, s5e_agent_id)

            evidence["scenarios"]["s5_multimodel_attribution"] = {
                "s5a_exact_with_helper": {
                    "session_tokens_input": s5a_sess.get("tokens_input"),
                    "pre_turn": _compact_state(s5a_pre),
                    "post_turn": _compact_state(s5a_post),
                },
                "s5b_alias_with_helper": {
                    "session_tokens_input": s5b_sess.get("tokens_input"),
                    "post_turn": _compact_state(s5b_post),
                },
                "s5c_ambiguous_unmatched": {
                    "t1_session_tokens_input": s5c_t1_sess.get("tokens_input"),
                    "t1_post_turn": _compact_state(s5c_t1_post),
                    "t2_session_tokens_input": s5c_t2_sess.get("tokens_input"),
                    "t2_post_turn": _compact_state(s5c_t2_post),
                },
                "s5d_ambiguous_alias": {
                    "pre_turn": _compact_state(s5d_pre),
                    "t1_session_tokens_input": s5d_t1_sess.get("tokens_input"),
                    "t1_post_turn": _compact_state(s5d_t1_post),
                    "t2_session_tokens_input": s5d_t2_sess.get("tokens_input"),
                    "t2_post_turn": _compact_state(s5d_t2_post),
                },
                "s5e_unknown_window": {
                    "session_tokens_input": s5e_sess.get("tokens_input"),
                    "post_turn": _compact_state(s5e_post),
                },
            }

            # Evaluate checks
            s1 = evidence["scenarios"]["s1_mcp_tools"]
            s2 = evidence["scenarios"]["s2_cold_sonnet"]["post_turn"]
            s3a = evidence["scenarios"]["s3a_pinned_haiku"]["post_turn"]
            s3b = evidence["scenarios"]["s3b_cc_prefix"]["post_turn"]
            s3c = evidence["scenarios"]["s3c_per_message_opus"]["post_turn"]
            s4_def = evidence["scenarios"]["s4_multi_scope"]["default_scope_state"]
            s4_spec = evidence["scenarios"]["s4_multi_scope"]["specialist_scope_state"]
            s4c_pre_st = evidence["scenarios"]["s4_multi_scope"]["specialist_session_pre"]
            s4c_post_st = evidence["scenarios"]["s4_multi_scope"]["specialist_session_post"]
            s5 = evidence["scenarios"]["s5_multimodel_attribution"]
            s5a_st = s5["s5a_exact_with_helper"]["post_turn"]
            s5b_st = s5["s5b_alias_with_helper"]["post_turn"]
            s5c_t1 = s5["s5c_ambiguous_unmatched"]["t1_post_turn"]
            s5c_t2 = s5["s5c_ambiguous_unmatched"]["t2_post_turn"]
            s5d_t1 = s5["s5d_ambiguous_alias"]["t1_post_turn"]
            s5d_t2 = s5["s5d_ambiguous_alias"]["t2_post_turn"]
            s5e_st = s5["s5e_unknown_window"]["post_turn"]

            checks = {
                "s1_sdk_isolated_bare_model": bool(s1["sdk_isolation_options"])
                and all(
                    o["tools"] == []
                    and o["allowed_tools"] == []
                    and o["mcp_servers"] == {}
                    and o["strict_mcp_config"] is True
                    and o["skills"] == []
                    and o["plugins"] == []
                    and o["setting_sources"] == []
                    for o in s1["sdk_isolation_options"]
                ),
                "s1_mcp_schemas_in_system_prompt_file": any(
                    o["has_available_tools_section"] and o["has_probe_lookup_schema"]
                    for o in s1["sdk_isolation_options"]
                )
                and any(o["has_fs_read_file_schema"] for o in s1["sdk_isolation_options"]),
                "s1_real_mcp_dispatch_and_grounded_reply": (
                    "CANARY_FILE_ALPHA_717" in s1["assistant_reply"]
                    and "PROBE_MCP_TOKEN_ALPHA_717" in s1["assistant_reply"]
                    and s1["has_arc_tool_segments"]
                ),
                "s2_cold_sonnet_window_and_usage": (
                    s2["window_tokens"] == 200000
                    and s2["used_tokens"] == 4000
                    and s2["used_tokens_source"] == "provider"
                    and s2["used_pct"] == 4000 / 200000
                    and s2["pct_used"] is not None
                    and s2["cache_read_tokens"] == 3000
                    and s2["cache_write_tokens"] == 880
                    and s2["cache_tokens_measured"] is True
                    and (s2["live_block_count"] or 0) > 0
                ),
                "s3a_pinned_haiku_own_window_and_usage": (
                    s3a["window_tokens"] == 200000
                    and s3a["used_tokens"] == 2000
                    and s3a["used_pct"] == 2000 / 200000
                    and s3a["used_tokens_source"] == "provider"
                ),
                "s3b_cc_prefix_window_and_usage": (
                    s3b["window_tokens"] == 200000
                    and s3b["used_tokens"] == 2000
                    and s3b["used_pct"] == 2000 / 200000
                ),
                "s3c_per_message_opus_1m_window": (
                    s3c["window_tokens"] == 1000000
                    and s3c["used_tokens"] == 5000
                    and s3c["used_pct"] == 5000 / 1000000
                ),
                "s4_multi_scope_distinct_and_preserved": (
                    s4_def["used_tokens"] == 1200
                    and s4_def["window_tokens"] == 200000
                    and (s4_def["live_block_count"] or 0) > 0
                    and s4_spec["used_tokens"] == 3000
                    and s4_spec["window_tokens"] == 200000
                    and (s4_spec["live_block_count"] or 0) > 0
                    and s4c_pre_st["window_tokens"] == 1000000
                    and s4c_post_st["window_tokens"] == 1000000
                    and s4c_post_st["used_tokens"] == 7000
                    and (s4c_post_st["live_block_count"] or 0) > 0
                ),
                "s5a_exact_with_larger_helper_distinct_from_billing": (
                    s5["s5a_exact_with_helper"]["pre_turn"]["window_tokens"] == 0
                    and s5a_st["window_tokens"] == 200000
                    and s5a_st["used_tokens"] == 1000
                    and s5a_st["used_tokens_source"] == "provider"
                    and s5a_st["used_pct"] == 1000 / 200000
                    and s5["s5a_exact_with_helper"]["session_tokens_input"] == 51000
                ),
                "s5b_alias_with_larger_helper_distinct_from_billing": (
                    s5b_st["window_tokens"] == 200000
                    and s5b_st["used_tokens"] == 1500
                    and s5b_st["used_tokens_source"] == "provider"
                    and s5b_st["used_pct"] == 1500 / 200000
                    and s5["s5b_alias_with_helper"]["session_tokens_input"] == 61500
                ),
                "s5c_ambiguous_unmatched_fails_closed_no_next_turn_contamination": (
                    s5c_t1["window_tokens"] == 0
                    and s5c_t1["used_pct"] is None
                    and s5c_t1["used_tokens"] != 60100
                    and s5c_t1["used_tokens_source"] != "provider"
                    and s5c_t2["window_tokens"] == 0
                    and s5c_t2["used_pct"] is None
                    and s5["s5c_ambiguous_unmatched"]["t1_session_tokens_input"] == 60100
                ),
                "s5d_ambiguous_alias_two_matches_fails_closed_no_contamination": (
                    s5["s5d_ambiguous_alias"]["pre_turn"]["window_tokens"] == 200000
                    and s5d_t1["window_tokens"] == 200000
                    and s5d_t1["used_tokens"] != 40200
                    and s5d_t1["used_tokens_source"] != "provider"
                    and s5d_t2["window_tokens"] == 200000
                    and s5d_t2["used_tokens"] == 350
                    and s5d_t2["used_tokens_source"] == "provider"
                    and s5["s5d_ambiguous_alias"]["t1_session_tokens_input"] == 40200
                ),
                "s5e_unknown_window_fails_closed": (
                    s5e_st["window_tokens"] == 0
                    and s5e_st["used_pct"] is None
                    and s5e_st["used_tokens"] == 700
                    and s5e_st["used_tokens_source"] == "provider"
                    and s5["s5e_unknown_window"]["session_tokens_input"] == 700
                ),
            }
            evidence["checks"] = checks
            evidence["all_passed"] = all(checks.values())

            # Graceful managed shutdown
            with contextlib.suppress(Exception):
                client.post("/v1/server/shutdown", timeout=5.0)
    finally:
        if proc is not None:
            _kill_tree(proc.pid)
        if not evidence.get("all_passed") and log_path.is_file():
            evidence["server_log_tail"] = log_path.read_text(encoding="utf-8", errors="replace")[
                -8000:
            ]
            mcp_log_dir = clio_paths.mcp_logs_dir()
            if mcp_log_dir.is_dir():
                evidence["mcp_stderr_logs"] = {
                    p.name: p.read_text(encoding="utf-8", errors="replace")[-4000:]
                    for p in sorted(mcp_log_dir.glob("*.log"))
                }
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(evidence, indent=2, default=str), encoding="utf-8")
        shutil.rmtree(root, ignore_errors=True)

    print(
        json.dumps(
            {"mode": mode, "checks": evidence["checks"], "all_passed": evidence.get("all_passed")},
            indent=2,
        )
    )
    if mode == "strict" and not evidence.get("all_passed"):
        failed = [k for k, v in evidence["checks"].items() if not v]
        raise SystemExit(f"Strict #716/#717 qualification failed: {failed}")
    return evidence


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("baseline", "strict"), default="strict")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    run_proof(args.mode, args.out)


if __name__ == "__main__":
    main()
