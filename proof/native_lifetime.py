"""Disposable hosted-only native lifetime diagnostic."""

import asyncio
import gc
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import weakref
from concurrent.futures import Future, ThreadPoolExecutor
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace

import psutil


def record(**fields):
    print("OBS", json.dumps(fields), flush=True)


def sample(stage, daemon=None):
    from clio_agent.arc.memory import ARCMemory
    from clio_agent.arc.storage import ClioCoreStore

    gc.collect()
    stores = list(ClioCoreStore._instances)
    gc_objects = gc.get_objects()
    record(
        stage=stage,
        private_kb=psutil.Process().memory_info().private // 1024,
        core_kb=daemon.memory_info().private // 1024 if daemon else None,
        stores=len(stores),
        clients=len({id(s._client) for s in stores if s._client is not None}),
        cached_tags=sum(len(s._tag_ids._ids) for s in stores),
        arcs=sum(type(obj) is ARCMemory for obj in gc_objects),
        tracked=len(gc_objects),
        pools=[t.name for t in threading.enumerate() if t.name in ("arc-rpc", "arc-native")],
    )


def session(arc, i):
    from clio_agent.arc.schema import Invocation

    key = f"trace-{i}"
    sid = f"s-{i}"
    inv = Invocation(
        trace_id=key,
        session_id=sid,
        parent_trace_id=None,
        agent_id="synthetic",
        tier=1,
        source="native",
        duration_ms=1,
        status="success",
        input={},
        output={},
    )
    arc.store_invocation(inv)
    counts = arc.release_session(sid)
    assert counts["index"] == 1 and counts["aborted"] == counts["inflight_pending"] == 0
    assert arc._store.get("invocations", key)


def one_namespace(i):
    from clio_agent.arc import storage

    store = storage.make_arc_store(namespace=f"scratch-{i}")
    store.put("invocations", "record", b"synthetic")
    assert store.get("invocations", "record") == b"synthetic"
    store.clear()
    assert store.get("invocations", "record") is None
    return weakref.ref(store)


def displace_workers():
    from clio_agent.arc import native_threads, rpc_liveness

    with ThreadPoolExecutor(1) as executor:
        executor.submit(native_threads.run_on_native_thread, lambda: None).result()
    fut = Future()
    rpc_liveness._submit_stall_watch(lambda: None, fut)
    fut.result(timeout=5)


def run(mode):
    if mode == "import":
        import iowarp_core  # isort: skip
        import clio_cte_core_ext  # isort: skip

        assert iowarp_core and clio_cte_core_ext
        assert not any(name.startswith("clio_agent.") for name in sys.modules)
        record(stage="binding-only", version=version("iowarp-core"))
        return

    from clio_agent.arc import storage
    from clio_agent.arc.memory import ARCMemory
    from clio_agent.gact.desktop_lifecycle import release_runtime_after_drain
    from tests._cte_isolation import private_daemon_identity

    logging.basicConfig(level=logging.INFO)
    state = Path(os.environ["CLIO_RUNTIME_STATE_DIR"])
    if mode == "peer":
        peer = storage.make_arc_store(namespace="peer")
        peer.put("invocations", "one", b"other process")
        storage.release_runtime_client()
        assert private_daemon_identity(state) is not None
        record(stage="peer-released")
        return
    if mode == "attach":
        storage.ClioCoreStore._ensure_runtime(os.environ["CLIO_SERVER_CONF"], "error", 0.5)
        sample("init-without-store")
        storage.release_runtime_client()
        assert private_daemon_identity(state) is None
        return
    with ThreadPoolExecutor(1) as worker:
        arc = ARCMemory() if mode == "main" else worker.submit(ARCMemory).result()
        app = SimpleNamespace(state=SimpleNamespace(arc=arc))
        pid, birth = private_daemon_identity(state)
        daemon = psutil.Process(pid)
        assert daemon.create_time() == birth and storage._client_registered
        record(stage="attached", pid=pid, birth=birth)
        ref = weakref.ref(arc._store)
        if mode == "main":
            session(arc, 0)
        else:
            worker.submit(session, arc, 0).result()
        if mode == "normal":
            assert asyncio.run(release_runtime_after_drain(app)) == "released"
            assert not storage._client_registered and not daemon.is_running()
            record(stage="no-manual-gc")
            return
        if mode == "shared":
            subprocess.run([sys.executable, "-B", __file__, "peer"], check=True)
            assert private_daemon_identity(state) == (pid, birth)
            assert (
                storage.make_arc_store(namespace="peer").get("invocations", "one")
                == b"other process"
            )
            worker.submit(session, arc, 1).result()
            record(stage="surviving-client-read-and-write")
        sample("one", daemon)
        if mode in ("sessions", "namespaces", "rotate", "explicit"):
            for i in range(1, 97):
                if mode == "sessions":
                    worker.submit(session, arc, i).result()
                else:
                    last = worker.submit(one_namespace, i).result()
                if i in (8, 32, 64, 96):
                    sample(i, daemon)
            if mode != "sessions":
                record(stage="last-temporary-after-gc", alive=last() is not None)
        if mode == "clear":
            arc.clear_all()
        assert private_daemon_identity(state) == (pid, birth)
        assert asyncio.run(release_runtime_after_drain(app)) == "released"
        assert not storage._client_registered and not daemon.is_running()
        assert private_daemon_identity(state) is None
        sample("released")
        if mode == "retained":
            globals()["retained_app"] = app
        del arc, app
    sample("owners-gone")
    record(stage="primary", alive=ref() is not None)
    if mode == "rotate":
        displace_workers()
        sample("after-unrelated-work")
        record(stage="last-temporary-rotated", alive=last() is not None)
    if mode == "explicit":
        storage.ClioCoreStore.drop_native_handles()
        sample("explicit-drop")


def supervise():
    from tests._cte_isolation import (
        isolate_cte_env,
        private_daemon_identity,
        remove_private_cte_root,
    )

    assert sys.platform == "win32" and sys.version_info[:2] == (3, 12)
    record(python=sys.version, core=version("iowarp-core"))
    for mode in (
        "import",
        "attach",
        "main",
        "worker",
        "normal",
        "shared",
        "retained",
        "clear",
        "sessions",
        "namespaces",
        "rotate",
        "explicit",
    ):
        root = Path(tempfile.mkdtemp(prefix=f"clio-agent-cte-{os.getpid()}-", dir=Path.cwd()))
        home = root / "home"
        home.mkdir()
        env = dict(
            os.environ,
            CLIO_AGENT_HOME=str(home),
            USERPROFILE=str(home),
            HOME=str(home),
            CLIO_HOME_VAULT_DIR=str(home / "vault"),
            TMP=str(root),
            TEMP=str(root),
        )
        iso = isolate_cte_env(root, env)
        record(mode=mode, root=root.name, port=iso.port)
        child = subprocess.run(
            [sys.executable, "-B", __file__, mode],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        print(child.stdout, flush=True)
        print(child.stderr, flush=True)
        assert child.returncode == 0 and "OBS " in child.stdout
        assert private_daemon_identity(iso.state_dir) is None
        assert not list((iso.state_dir / "clio-runtime.clients").glob("*"))
        text = child.stdout + child.stderr
        record(
            mode=mode,
            exit=child.returncode,
            diagnostics=re.findall(r"nanobind: leaked \d+ \w+", text),
            types=sorted(set(re.findall(r'leaked type "([^"]+)"', text))),
        )
        remove_private_cte_root(root)
        assert not root.exists()


if __name__ == "__main__":
    if len(sys.argv) == 1:
        supervise()
    else:
        run(sys.argv[1])
