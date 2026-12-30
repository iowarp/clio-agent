"""How long a plugin's own process takes to start and to answer, and what memory it holds.

It installs the plugin of ``tests/fixtures/plugins/probe`` in a server on a home of its own,
removed afterwards, and prints one JSON object. No model is asked. The times to the first call
are those a person meets: ``first_ever`` also makes the plugin's environment (once for each
version of a plugin on a computer), ``new_process`` is every later first use in a conversation.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PROBE = ROOT / "tests" / "fixtures" / "plugins" / "probe"
HEADERS = {"X-GACT-Version": "0.3"}
CALLS = 200


def _memory(pid: int) -> dict[str, float]:
    """The memory of the process and of what it runs in, in MB."""

    import psutil  # noqa: PLC0415 - after the home is set

    top = psutil.Process(pid)
    found: dict[str, float] = {}
    for process in (top, *top.children(recursive=True)):
        try:
            line, used = " ".join(process.cmdline()), process.memory_info().rss / 1e6
        except psutil.Error:
            continue
        part = "worker" if process.name().startswith("python") and "codex" not in line else "fence"
        found[part] = round(found.get(part, 0) + used, 1)
    return found


def _times(samples: list[float]) -> dict[str, float]:
    ordered = sorted(samples)
    return {
        "median_ms": round(statistics.median(ordered) * 1000, 2),
        "p95_ms": round(ordered[int(len(ordered) * 0.95)] * 1000, 2),
    }


async def _measure(app: Any, conversations: list[str]) -> dict[str, Any]:
    from clio_agent.hooks._worker_messages import PartKind  # noqa: PLC0415
    from clio_agent.hooks._workers import run_in_worker, workers  # noqa: PLC0415
    from clio_agent.plugin_host import host_for  # noqa: PLC0415
    from clio_agent.plugins.code import load_attribute  # noqa: PLC0415

    async def call(session: str, name: str, **arguments: Any) -> float:
        began = time.perf_counter()
        host = await asyncio.to_thread(host_for, "probe", None, session, app=app)
        await run_in_worker(host, PartKind.tool, name, arguments, module="plugin.py", attr=name)
        return time.perf_counter() - began

    nothing: dict[str, Any] = {"read": [], "write": []}
    starts = [await call(session, "try_out", **nothing) for session in conversations]
    first, *_ = conversations
    away = [await call(first, "try_out", **nothing) for _ in range(CALLS)]
    records = [await call(first, "count") for _ in range(20)]
    began = time.perf_counter()
    await asyncio.gather(*(call(first, "try_out", **nothing) for _ in range(CALLS)))
    together = (time.perf_counter() - began) / CALLS
    root = host_for("probe", None, first, app=app).scope.root
    assert root is not None
    function = load_attribute(root, "plugin.py", "try_out").function
    here = []
    for _ in range(CALLS):
        began = time.perf_counter()
        await asyncio.to_thread(host_for, "probe", None, first, app=app)
        with contextlib.redirect_stdout(sys.stderr):
            function([], [])
        here.append(time.perf_counter() - began)
    return {
        "first_ever_s": round(starts[0], 2),
        "new_process_s": [round(taken, 2) for taken in starts[1:]],
        "call": _times(away),
        "call_beside_others_ms": round(together * 1000, 2),
        "call_with_two_uses_of_the_host": _times(records),
        "same_function_in_the_server": _times(here),
        "memory_mb": _memory(workers()[0].pid),
    }


def main() -> None:
    """Measure and print."""

    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    with tempfile.TemporaryDirectory(prefix="clio-worker-", ignore_cleanup_errors=True) as folder:
        home = Path(folder)
        os.environ.update(
            {
                "CLIO_AGENT_HOME": str(home / "home"),
                "CLIO_RUNTIME_STATE_DIR": str(home / "runtime"),
                "CLIO_SECRET_STORE": "memory",
                "CLIO_SKIP_BACKGROUND_PACKAGE_PREP": "1",
                "CLIO_BROWSER_PREPARE_AT_START": "0",
                "CLIO_GACT_ALLOWED_HOSTS": "testserver",
                "CLIO_DEFAULT_MARKETPLACE": str(ROOT / "tests" / "fixtures" / "plugin_marketplace"),
            }
        )
        from fastapi.testclient import TestClient  # noqa: PLC0415

        from clio_agent.gact.app import build_app  # noqa: PLC0415
        from clio_agent.plugins.own_access import can_confine  # noqa: PLC0415
        from clio_agent.runtime import sandbox  # noqa: PLC0415

        bench = home / "bench"
        bench.mkdir()
        app = build_app(sessions_path=home / "sessions.json", agent=None)
        with TestClient(app, headers=HEADERS) as client:
            workspace = client.post(
                "/v1/workspaces", json={"name": "bench", "root_path": str(bench)}
            ).json()["id"]
            market = client.post("/v1/plugins/marketplaces", json={"source": str(PROBE)}).json()[
                "marketplace"
            ]
            client.post(f"/v1/plugins/marketplaces/{market}/trust").raise_for_status()
            conversations = []
            for _ in range(4):
                made = app.state.sessions.create(workspace_id=workspace, title="Measure")
                client.patch(
                    f"/v1/sessions/{made.id}/agent", json={"add": ["probe"]}
                ).raise_for_status()
                conversations.append(str(made.id))
            state = sandbox.current_state()
            found = asyncio.run(_measure(app, conversations))
            confined = {
                "mechanism": state.mechanism if state else "none",
                "can_confine": can_confine(),
                "load": os.getloadavg()[0] if hasattr(os, "getloadavg") else None,
            }
    print(json.dumps({**confined, **found}, indent=2))


if __name__ == "__main__":
    main()
