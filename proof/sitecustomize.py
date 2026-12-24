import _winapi
import ctypes
from ctypes import wintypes

kernel = ctypes.WinDLL("kernel32", use_last_error=True)
times = kernel.GetProcessTimes
times.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(ctypes.c_ulonglong)] * 4
times.restype = wintypes.BOOL


def timing(handle):
    values = [ctypes.c_ulonglong() for _ in range(4)]
    if not times(handle, *map(ctypes.byref, values)):
        raise ctypes.WinError(ctypes.get_last_error())
    return [n.value for n in values]


def sample(number, frame, marks):
    data = frame.f_locals
    now = time.monotonic()
    if number == 423:
        state["handle"] = _winapi.OpenProcess(0x101000, False, data["daemon_pid"])
        state["base"] = timing(state["handle"])
        state["origin"] = now
        marks.append((now, "daemon_pid", data["daemon_pid"]))
    if number == 450:
        state["helper"] = int(data["stop_process"]._handle)
        marks.append((now, "helper_pid", data["stop_process"].pid))
    if number == 454:
        handle = state["handle"]
        cpu = sum(timing(handle)[2:]) - sum(state["base"][2:])
        marks.append((now, "poll_listener_daemon_helper_cpuMs", "%s/%s/%s/%d" % (
            data["alive"] if not data["probe_reason"] else "unknown",
            _winapi.GetExitCodeProcess(handle), _winapi.GetExitCodeProcess(state["helper"]), cpu / 10000)))
    if number == 531:
        marks.append((now, "agent_helper_terminate", 1))
    if number == 553:
        for name in ("handle", "helper"):
            handle = state[name]
            created, exited, kernel_ticks, user_ticks = timing(handle)
            origin = time.monotonic() - time.time_ns() / 1e9
            if name == "helper":
                marks.append((origin + (created - 116444736000000000) / 1e7, "helper_birth", 0))
            if exited:
                marks.append((origin + (exited - 116444736000000000) / 1e7, name + "_exit", _winapi.GetExitCodeProcess(handle)))
            else:
                marks.append((now, name + "_still_active", _winapi.GetExitCodeProcess(handle)))
        _winapi.CloseHandle(state.pop("handle"))
        marks.append((now, "stop_observed", 0))


state = {}


def tasks():
    import asyncio
    for task in asyncio.all_tasks():
        obj = task.get_coro()
        rows = []
        while obj is not None:
            frame = getattr(obj, "cr_frame", None)
            if frame:
                name = frame.f_code.co_name
                row = f"{name}:{frame.f_lineno}"
                if name in ("close_connections", "open_client", "retire_connection"):
                    data = frame.f_locals
                    row += f"({data.get('server')},hosts={len(data['self'].connections)},opening={len(data['self']._opening)})"
                rows.append(row)
            obj = getattr(obj, "cr_await", None)
        if rows:
            print("ASYNC", " > ".join(rows), flush=True)


def watch():
    import faulthandler
    import os
    import threading
    path = os.path.join(os.environ["CLIO_AGENT_HOME"], "shutdown-probe")

    def wait():
        while not os.path.exists(path):
            time.sleep(0.05)
        faulthandler.dump_traceback_later(2.7, repeat=True)

    threading.Thread(target=wait, daemon=True).start()

import logging
import sys
import time


def install():
    previous = logging.getLogRecordFactory()
    marks = []
    clock = time.monotonic
    mon = sys.monitoring
    tool = 4

    def line(code, number):
        marks.append((clock(), code.co_name, number))
        if code.co_name == "stop_runtime_daemon" and number in (423, 450, 454, 531, 553):
            sample(number, sys._getframe(1), marks)

    def factory(*args, **kwargs):
        record = previous(*args, **kwargs)
        if str(record.msg).startswith("managed.shutdown_requested"):
            marks.append((clock(), "request", 0))
            import asyncio
            asyncio.get_running_loop().call_later(1.4, tasks)
            mon.use_tool_id(tool, "quit phases")
            mon.register_callback(tool, mon.events.LINE, line)
            targets = {
                "gact.app": "_lifespan",
                "gact.desktop_lifecycle": "_request_server_exit release_runtime_after_drain finalize_desktop_shutdown terminate_process_after_cleanup",
                "gact.server_boot": "close_request_owners stop_producers",
                "gact.task_runtime": "close",
                "arc.runtime_stop": "stop_runtime_daemon",
                "arc.storage": "release_runtime_client",
                "arc.runtime_ownership": "stop_guard listener_belongs_to",
                "runtime.process_tree": "shutdown_child_processes teardown_pooled_sdk_transports",
                "telemetry.exporter": "stop_telemetry",
            }
            for module, names in targets.items():
                loaded = sys.modules.get("clio_agent." + module)
                for name in names.split():
                    fn = getattr(loaded, name, None)
                    if fn is not None:
                        while hasattr(fn, "__wrapped__"):
                            fn = fn.__wrapped__
                        mon.set_local_events(tool, fn.__code__, mon.events.LINE)
            marks.append((clock(), "monitor", 0))
        if str(record.msg).startswith("managed.shutdown_complete"):
            marks.append((clock(), "complete", 0))
            keep = {"request", "monitor", "_request_server_exit", "release_runtime_after_drain", "complete", "finalize_desktop_shutdown"}
            seen = set()
            for index, (stamp, name, number) in enumerate(marks):
                dt = marks[index + 1][0] - stamp if index + 1 < len(marks) else 0
                if name.startswith(("daemon_", "poll_", "handle_", "helper_", "agent_helper_", "stop_observed")) or dt >= 0.015 or name in keep and name not in seen or name == "stop_runtime_daemon" and number in (424, 435, 555):
                    print("TIMING", round(stamp, 6), name, number, round(dt * 1000, 2), flush=True)
                seen.add(name)
        return record

    logging.setLogRecordFactory(factory)


if "clio_agent.ui.cli" in sys.orig_argv:
    install()
    watch()
