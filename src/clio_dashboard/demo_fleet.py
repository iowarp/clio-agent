"""QA / Demo Fleet OTLP Generator for the CLIO Organization Console.

**QA / DEMO TOOL ONLY.** The product never invents data on its own. This
script sends genuine OTLP/HTTP 1.3 JSON payloads (``resourceSpans`` and
``resourceMetrics``) through the exact same ``/v1/otel/v1/{traces,metrics}``
ingest endpoints that an organization's OTel Collector forwards to. It never
writes to Hub storage directly.

Default profile:
- 64 pseudonymous seats across 7 generic teams over 30 days
- 4 models across 4 providers (copilot, anthropic, openai, local)
- 8 capabilities (tools + compute adapters)
- Realistic tool, model, timeout, and sandbox failures
- Mixed CLIO versions (0.9.7.8, 0.9.7.7, 0.9.7.5) and release groups
- Policy drift and degraded secret-store / sandbox hosts
- 2 teams over monthly budget (when ``--configure-budgets`` is enabled)
- 2 defense-in-depth probe spans carrying forbidden keys (stripped by Hub)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import time
import urllib.request
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class TeamSpec:
    org_unit: str
    active_seats: int
    licensed_seats: int
    monthly_budget_usd: float
    turns_per_seat_30d: int
    primary_model_idx: int


TEAMS: tuple[TeamSpec, ...] = (
    TeamSpec("ml-research", 12, 14, 24.0, 26, 0),  # intentionally over budget
    TeamSpec("platform-eng", 14, 18, 32.0, 18, 1),  # healthy
    TeamSpec("data-science", 10, 12, 20.0, 24, 0),  # intentionally over budget
    TeamSpec("applied-physics", 8, 10, 16.0, 15, 1),  # approaching threshold
    TeamSpec("bio-compute", 8, 11, 12.0, 14, 2),  # healthy
    TeamSpec("infra-sre", 7, 9, 10.0, 16, 2),  # healthy
    TeamSpec("security-ops", 5, 8, 8.0, 11, 3),  # healthy
)

MODELS: tuple[dict[str, Any], ...] = (
    {
        "provider_id": "copilot",
        "model_id": "gpt-6.2-sol",
        "in_rate": 2.5e-6,
        "out_rate": 10.0e-6,
        "cache_ratio": 0.44,
        "base_lat_ms": 3200,
    },
    {
        "provider_id": "anthropic",
        "model_id": "claude-sonnet-4.5",
        "in_rate": 3.0e-6,
        "out_rate": 15.0e-6,
        "cache_ratio": 0.52,
        "base_lat_ms": 2800,
    },
    {
        "provider_id": "openai",
        "model_id": "gpt-5.2-mini",
        "in_rate": 0.6e-6,
        "out_rate": 2.4e-6,
        "cache_ratio": 0.36,
        "base_lat_ms": 1450,
    },
    {
        "provider_id": "local",
        "model_id": "qwen-3-32b",
        "in_rate": 0.0,
        "out_rate": 0.0,
        "cache_ratio": 0.28,
        "base_lat_ms": 4600,
    },
)

CAPABILITIES: tuple[tuple[str, str, str, int], ...] = (
    ("fs_read_file", "tool", "filesystem", 320),
    ("fs_edit_file", "tool", "filesystem", 410),
    ("code_search", "tool", "search", 260),
    ("shell_exec", "tool", "shell", 1250),
    ("web_search", "tool", "web", 1850),
    ("slurm-batch", "compute_adapter", "hpc", 2400),
    ("ray-cluster", "compute_adapter", "distributed", 1900),
    ("local-gpu", "compute_adapter", "accelerator", 1100),
)


def _kv(key: str, value: Any) -> dict[str, Any]:
    if isinstance(value, bool):
        return {"key": key, "value": {"boolValue": value}}
    if isinstance(value, int):
        return {"key": key, "value": {"intValue": str(value)}}
    if isinstance(value, float):
        return {"key": key, "value": {"doubleValue": value}}
    return {"key": key, "value": {"stringValue": str(value)}}


def _post_json(
    url: str,
    payload: dict[str, Any],
    *,
    token: str = "",
    collector_name: str = "demo-otel-collector",
    method: str = "POST",
) -> dict[str, Any]:
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "otel-collector-contrib/0.120.0 (clio-demo-fleet)",
        "X-CLIO-Collector": collector_name,
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method=method,
    )
    with urllib.request.urlopen(req, timeout=30.0) as resp:
        return json.loads(resp.read().decode("utf-8"))


def generate_and_send(
    *,
    otlp_base: str,
    days: int = 30,
    seed: int = 42,
    token: str = "",
    configure_budgets: bool = True,
) -> dict[str, Any]:
    rng = random.Random(seed)
    base = otlp_base.rstrip("/")
    traces_url = f"{base}/v1/traces"
    metrics_url = f"{base}/v1/metrics"
    now = time.time()

    total_spans = 0
    total_metrics = 0
    total_stripped = 0
    seats_created = 0

    for team in TEAMS:
        for seat_idx in range(team.active_seats):
            seats_created += 1
            raw_id = f"{team.org_unit}-seat-{seat_idx:02d}"
            seat_id = "seat_" + hashlib.sha256(raw_id.encode()).hexdigest()[:12]
            ring = "canary" if seat_idx == 0 else ("pilot" if seat_idx <= 2 else "general")
            if ring == "canary":
                version = "0.9.7.8"
            elif ring == "pilot":
                version = "0.9.7.8" if seat_idx % 2 == 0 else "0.9.7.7"
            else:
                version = rng.choices(["0.9.7.8", "0.9.7.7", "0.9.7.5"], weights=[60, 26, 14])[0]
            os_type = rng.choices(["linux", "darwin", "windows"], weights=[52, 30, 18])[0]
            arch = "arm64" if os_type == "darwin" else "x86_64"
            policy_version = "2026.07.1" if rng.random() > 0.11 else "2026.06.4"

            res_attrs = [
                _kv("service.name", "clio-agent"),
                _kv("service.version", version),
                _kv("os.type", os_type),
                _kv("host.arch", arch),
                _kv("clio.seat.id", seat_id),
                _kv("clio.org.unit", team.org_unit),
                _kv("clio.rollout.ring", ring),
                _kv("clio.policy.profile_id", "org-standard"),
                _kv("clio.policy.version", policy_version),
            ]

            spans: list[dict[str, Any]] = []
            turn_count = max(
                4, int(team.turns_per_seat_30d * (days / 30.0) * rng.uniform(0.75, 1.25))
            )
            for t_idx in range(turn_count):
                # Spread turns smoothly across the window with mild recency growth (no last-day spike)
                u = rng.random() ** 1.15
                age_s = 300.0 + u * (days * 86_400.0 - 300.0)
                turn_end = now - age_s
                model = (
                    MODELS[team.primary_model_idx] if rng.random() < 0.65 else rng.choice(MODELS)
                )
                session_id = f"sess_{seat_id[-6:]}_{t_idx // 3}"
                llm_calls = rng.randint(2, 4)
                turn_cost = 0.0
                turn_tokens = 0
                turn_dur_ms = 0.0
                turn_failed = rng.random() < 0.032
                turn_err = (
                    "rate_limit"
                    if turn_failed and rng.random() < 0.5
                    else ("timeout" if turn_failed else "")
                )

                for c_idx in range(llm_calls):
                    in_tok = rng.randint(4500, 28000)
                    cache_read = int(in_tok * model["cache_ratio"] * rng.uniform(0.6, 1.15))
                    cache_write = int(in_tok * 0.12)
                    out_tok = rng.randint(180, 1450)
                    reason_tok = rng.randint(0, 600)
                    cost = (
                        (in_tok - cache_read) * model["in_rate"]
                        + cache_read * model["in_rate"] * 0.25
                        + out_tok * model["out_rate"]
                    )
                    dur_ms = model["base_lat_ms"] * rng.uniform(0.55, 2.1)
                    is_llm_err = turn_failed and c_idx == llm_calls - 1
                    llm_err_type = turn_err if is_llm_err else ""
                    c_end = turn_end - (llm_calls - 1 - c_idx) * (dur_ms / 1000.0 + 0.4)
                    c_start = c_end - dur_ms / 1000.0
                    turn_cost += cost
                    turn_tokens += in_tok + out_tok
                    turn_dur_ms += dur_ms

                    spans.append(
                        {
                            "name": f"chat {model['model_id']}",
                            "startTimeUnixNano": str(int(c_start * 1e9)),
                            "endTimeUnixNano": str(int(c_end * 1e9)),
                            "status": {"code": 2 if is_llm_err else 1},
                            "attributes": [
                                _kv("gen_ai.operation.name", "chat"),
                                _kv("gen_ai.provider.name", model["provider_id"]),
                                _kv("gen_ai.request.model", model["model_id"]),
                                _kv("gen_ai.conversation.id", session_id),
                                _kv("gen_ai.usage.input_tokens", in_tok),
                                _kv("gen_ai.usage.output_tokens", out_tok),
                                _kv("gen_ai.usage.cache_read.input_tokens", cache_read),
                                _kv("gen_ai.usage.cache_creation.input_tokens", cache_write),
                                _kv("clio.usage.reasoning_tokens", reason_tok),
                                _kv("clio.usage.cost_usd", round(cost, 6)),
                                *([_kv("error.type", llm_err_type)] if llm_err_type else []),
                            ],
                        }
                    )

                # Tool / compute adapter spans
                for _ in range(rng.randint(1, 3)):
                    cap_name, cap_kind, family, cap_lat = rng.choice(CAPABILITIES)
                    cap_dur = cap_lat * rng.uniform(0.4, 2.4)
                    cap_err = rng.random() < (
                        0.08 if cap_name in ("fs_read_file", "shell_exec") else 0.025
                    )
                    cap_err_type = (
                        "sandbox_denied"
                        if cap_err and cap_name == "shell_exec" and rng.random() < 0.45
                        else ("tool_error" if cap_err else "")
                    )
                    t_end = turn_end - rng.uniform(0.1, 1.2)
                    t_start = t_end - cap_dur / 1000.0
                    tool_attrs = [
                        _kv("gen_ai.operation.name", "execute_tool"),
                        _kv("gen_ai.tool.name", cap_name),
                        _kv("clio.tool.family", family),
                        _kv("gen_ai.provider.name", model["provider_id"]),
                        _kv("gen_ai.request.model", model["model_id"]),
                    ]
                    if cap_kind == "compute_adapter":
                        tool_attrs.append(_kv("clio.compute.adapter", cap_name))
                    if cap_err_type:
                        tool_attrs.append(_kv("error.type", cap_err_type))
                    spans.append(
                        {
                            "name": f"execute_tool {cap_name}",
                            "startTimeUnixNano": str(int(t_start * 1e9)),
                            "endTimeUnixNano": str(int(t_end * 1e9)),
                            "status": {"code": 2 if cap_err else 1},
                            "attributes": tool_attrs,
                        }
                    )

                turn_start = turn_end - max(0.5, turn_dur_ms / 1000.0)
                turn_attrs = [
                    _kv("gen_ai.conversation.id", session_id),
                    _kv("clio.rollout.ring", ring),
                    _kv("clio.turn.status", "failed" if turn_failed else "ok"),
                    _kv("clio.usage.total_tokens", turn_tokens),
                    _kv("clio.usage.cost_usd", round(turn_cost, 6)),
                ]
                if turn_err:
                    turn_attrs.append(_kv("error.type", turn_err))
                spans.append(
                    {
                        "name": "clio.turn",
                        "startTimeUnixNano": str(int(turn_start * 1e9)),
                        "endTimeUnixNano": str(int(turn_end * 1e9)),
                        "status": {"code": 2 if turn_failed else 1},
                        "attributes": turn_attrs,
                    }
                )

            # Send 2 defense-in-depth probe attributes on the first seat to prove Hub strips them
            if seats_created == 1 and spans:
                spans[0]["attributes"].append(_kv("prompt", "probe-must-be-stripped"))
                spans[0]["attributes"].append(_kv("file.path", "/probe/must/be/stripped"))

            collector_id = f"otel-gw-{team.org_unit}"
            res = _post_json(
                traces_url,
                {
                    "resourceSpans": [
                        {"resource": {"attributes": res_attrs}, "scopeSpans": [{"spans": spans}]}
                    ]
                },
                token=token,
                collector_name=collector_id,
            )
            total_spans += int(res.get("accepted_spans") or 0)
            total_stripped += int(res.get("stripped_forbidden_attributes") or 0)

            # Host health & spool metrics
            secret_posture = "degraded" if seats_created in (5, 29, 51) else "healthy"
            sandbox_posture = "degraded" if seats_created in (14, 42) else "healthy"
            spool_bytes = (
                rng.randint(64_000, 420_000)
                if secret_posture == "degraded"
                else rng.randint(0, 8192)
            )
            mres = _post_json(
                metrics_url,
                {
                    "resourceMetrics": [
                        {
                            "resource": {"attributes": res_attrs},
                            "scopeMetrics": [
                                {
                                    "metrics": [
                                        {
                                            "name": "clio.runtime.health",
                                            "gauge": {
                                                "dataPoints": [
                                                    {
                                                        "asInt": "1",
                                                        "attributes": [
                                                            _kv("clio.subsystem", "secret_store"),
                                                            _kv("clio.posture", secret_posture),
                                                        ],
                                                    },
                                                    {
                                                        "asInt": "1",
                                                        "attributes": [
                                                            _kv("clio.subsystem", "sandbox"),
                                                            _kv("clio.posture", sandbox_posture),
                                                        ],
                                                    },
                                                    {
                                                        "asInt": "1",
                                                        "attributes": [
                                                            _kv("clio.subsystem", "clio_core"),
                                                            _kv("clio.posture", "healthy"),
                                                        ],
                                                    },
                                                ]
                                            },
                                        },
                                        {
                                            "name": "clio.telemetry.spool.bytes",
                                            "gauge": {
                                                "dataPoints": [
                                                    {
                                                        "asInt": str(spool_bytes),
                                                        "attributes": [
                                                            _kv("clio.spool.state", "queued")
                                                        ],
                                                    }
                                                ]
                                            },
                                        },
                                    ]
                                }
                            ],
                        }
                    ]
                },
                token=token,
                collector_name=collector_id,
            )
            total_metrics += int(mres.get("accepted_metrics") or 0)

    if configure_budgets:
        console_root = base.removesuffix("/v1/otel")
        _post_json(
            f"{console_root}/v1/org/console/budgets",
            {
                "default_alert_threshold_pct": 85,
                "teams": [
                    {
                        "org_unit": t.org_unit,
                        "monthly_budget_usd": t.monthly_budget_usd,
                        "licensed_seats": t.licensed_seats,
                        "alert_threshold_pct": 85,
                    }
                    for t in TEAMS
                ],
            },
            token=token,
            method="PUT",
        )

    return {
        "seats": seats_created,
        "teams": len(TEAMS),
        "days": days,
        "accepted_spans": total_spans,
        "accepted_metrics": total_metrics,
        "stripped_forbidden_attributes": total_stripped,
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="clio-demo-fleet",
        description="QA/Demo OTLP generator for CLIO Organization Console (sends real OTLP HTTP JSON).",
    )
    parser.add_argument(
        "--endpoint",
        default="http://127.0.0.1:18400/v1/otel",
        help="Target OTLP base URL (default: http://127.0.0.1:18400/v1/otel)",
    )
    parser.add_argument(
        "--days", type=int, default=30, help="Historical days to generate (default: 30)"
    )
    parser.add_argument("--seed", type=int, default=42, help="Deterministic RNG seed (default: 42)")
    parser.add_argument("--token", default="", help="Optional Bearer ingest token")
    parser.add_argument(
        "--no-budgets",
        action="store_true",
        help="Skip configuring team budgets on /v1/org/console/budgets",
    )
    args = parser.parse_args(argv)
    result = generate_and_send(
        otlp_base=args.endpoint,
        days=args.days,
        seed=args.seed,
        token=args.token,
        configure_budgets=not args.no_budgets,
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
