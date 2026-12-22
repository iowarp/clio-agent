"""The ``run_code`` kernel: a persistent Python process that runs the agent's scripts.

Standard library only: the agent's Python environment supplies numpy, h5py and the rest.
The host (:mod:`clio_agent.gact.code_mode.kernels`) starts it as ``python -I
kernel_main.py <output limit>`` inside the shell's write fence and talks
newline-delimited JSON over stdin and the original stdout:

- host to kernel: ``{"type": "bind", "stubs": {...}, "bindings": {name: {"source",
  "digest"}}, "unbind": [name]}`` (the tools a script may call, and the plugins' kernel
  bindings that changed), ``{"type": "exec", "id": n, "code": "..."}``, and
  ``{"type": "result", "id": k, "ok": bool, "value": ..., "error": "..."}`` answering a
  call;
- kernel to host: ``{"type": "ready"}``, ``{"type": "bound", "failed": {name: error}}``,
  ``{"type": "call", "id": k, "tool": name, "args": {...}, "binding"?: name}`` (``binding``:
  the plugin binding whose code made the call), ``{"type": "started", "id": n, "threads":
  k}`` (the threads earlier scripts left running, as a script starts) and ``{"type":
  "done", "id": n, "ok": bool, "output": "...", "value": ..., "value_repr": "...",
  "error": "..."}`` (``value`` is a JSON-safe structured value, ``value_repr`` its
  Python ``repr`` string).

The script's names come from one binding registry: ``tools`` is its first entry, generated
from the stubs; each plugin binding is its source run in a module that holds ``tools`` and
``ToolError``, bound under its name as the module's ``export``
(:mod:`clio_agent.plugins.kernel_bindings`).

At start the kernel keeps a duplicate of its stdout for the protocol; each script's
file descriptors 1 and 2 point at a temporary file, so its prints and those of its
subprocesses are captured and never mix with the protocol. It also reads the protocol
from a private duplicate of its stdin and points descriptor 0 (and the process's
standard input handle) at the null device: on Windows a DLL that sets up its own C
runtime (numpy's OpenBLAS) queries the standard handles while it loads, and a query on
a pipe with a read pending blocks until that read ends, so ``import numpy`` hung while
the protocol reader waited on stdin. A script's ``input()`` reads nothing rather than
the protocol, and its subprocesses inherit the null device. Variables and imports
persist between scripts in one namespace. A script may use top-level ``await``; the
value of a final expression is returned like a notebook cell's.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import io
import json
import math
import os
import queue
import socket
import sys
import tempfile
import threading
import traceback
import types
from typing import Any, cast

_FLAGS = ast.PyCF_ALLOW_TOP_LEVEL_AWAIT
_LIMIT = 1_000_000
_MAX_VALUE_DEPTH = 8
_MAX_VALUE_ITEMS = 256
_LOOPBACK_PORTS: dict[int, int] = {}
_LOOPBACK_INSTALLED = False
_ORIG_GETADDRINFO = socket.getaddrinfo
_ORIG_CONNECT = socket.socket.connect
_ORIG_CONNECT_EX = socket.socket.connect_ex


def _set_loopback_map(raw: Any) -> None:
    global _LOOPBACK_PORTS
    new_map: dict[int, int] = {}
    if isinstance(raw, dict):
        for inner, outer in raw.items():
            try:
                new_map[int(inner)] = int(outer)
            except (TypeError, ValueError):
                continue
    _LOOPBACK_PORTS = new_map


def _loopback_port(host: Any, port: Any) -> int | None:
    ports = _LOOPBACK_PORTS
    if not ports or not isinstance(host, str):
        return None
    if host.strip("[]").lower() not in ("127.0.0.1", "localhost", "::1"):
        return None
    if isinstance(port, int) and not isinstance(port, bool):
        return ports.get(port)
    if isinstance(port, str) and port.isdigit():
        return ports.get(int(port))
    return None


def _install_loopback_redirect() -> None:
    """Redirect loopback socket dials to the host ports CLIO published for workspace listeners."""
    global _LOOPBACK_INSTALLED
    if _LOOPBACK_INSTALLED:
        return
    _LOOPBACK_INSTALLED = True

    def _getaddrinfo(
        host: Any,
        port: Any,
        family: int = 0,
        type: int = 0,
        proto: int = 0,
        flags: int = 0,
    ) -> Any:
        mapped = _loopback_port(host, port)
        if mapped is not None:
            target_family = socket.AF_INET if family == socket.AF_INET6 else family
            return _ORIG_GETADDRINFO("127.0.0.1", mapped, target_family, type, proto, flags)
        return _ORIG_GETADDRINFO(host, port, family, type, proto, flags)

    def _rewrite_address(sock: socket.socket, address: Any) -> Any:
        ports = _LOOPBACK_PORTS
        if (
            ports
            and sock.family == socket.AF_INET
            and isinstance(address, tuple)
            and len(address) == 2
        ):
            host, port = address
            if (
                isinstance(host, str)
                and host.lower() in ("127.0.0.1", "localhost")
                and isinstance(port, int)
                and not isinstance(port, bool)
                and port in ports
            ):
                return ("127.0.0.1", ports[port])
        return address

    def _connect(self: socket.socket, address: Any) -> None:
        _ORIG_CONNECT(self, _rewrite_address(self, address))

    def _connect_ex(self: socket.socket, address: Any) -> int:
        return _ORIG_CONNECT_EX(self, _rewrite_address(self, address))

    socket.getaddrinfo = _getaddrinfo
    socket.socket.connect = _connect  # type: ignore[assignment]
    socket.socket.connect_ex = _connect_ex  # type: ignore[assignment]


class ToolError(Exception):
    """A tool call made by the script failed; the message is the tool's error.

    ``structured`` is the failed result's structured content when the tool returned one
    (an MCP ``isError`` result's ``structuredContent``: its code, phase, retry hint), else
    ``None``.
    """

    def __init__(self, message: str = "", structured: Any = None) -> None:
        super().__init__(message)
        self.structured = structured


def _wire(value: Any) -> Any:
    """A value JSON cannot hold, as one it can: a path as its string, a numpy scalar as
    its Python number.

    Raises:
        TypeError: Anything else (it reaches the script, which can convert it).
    """
    if isinstance(value, os.PathLike):
        return os.fspath(value)
    numpy = sys.modules.get("numpy")
    if numpy is not None and isinstance(value, numpy.generic):
        return value.item()
    raise TypeError(
        f"a {type(value).__name__} cannot be sent to a tool; pass text, numbers, booleans, "
        "lists or dicts"
    )


class _Host:
    """The protocol channel: writes to the saved stdout, futures for pending calls."""

    def __init__(self, out: io.TextIOBase) -> None:
        self.out = out
        self.lock = threading.Lock()
        self.pending: dict[int, tuple[asyncio.AbstractEventLoop, asyncio.Future[Any]]] = {}
        self.next_id = 0

    def send(self, message: dict[str, Any]) -> None:
        line = json.dumps(message, default=_wire)
        with self.lock:
            self.out.write(line + "\n")
            self.out.flush()

    def call(self, tool: str, args: dict[str, Any], binding: str = "") -> asyncio.Future[Any]:
        """Send the call now; the future settles with its answer. A call is made when the
        script makes it, so one it does not await still happens (and is waited for).
        ``binding`` names the plugin binding whose code made the call."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # a script with no await runs outside the loop; the kernel's
            loop = asyncio.get_event_loop()
        future: asyncio.Future[Any] = loop.create_future()
        with self.lock:
            self.next_id += 1
            call_id = self.next_id
            self.pending[call_id] = (loop, future)
        try:
            message = {"type": "call", "id": call_id, "tool": tool, "args": args}
            self.send(message | ({"binding": binding} if binding else {}))
        except TypeError:  # an argument JSON cannot hold: the script's error, nothing sent
            with self.lock:
                self.pending.pop(call_id, None)
            raise
        return future

    def answer(self, message: dict[str, Any]) -> None:
        with self.lock:
            entry = self.pending.pop(int(message.get("id", -1)), None)
        if entry is None:
            return
        loop, future = entry

        def settle() -> None:
            if future.done():
                return
            if message.get("ok"):
                future.set_result(message.get("value"))
            else:
                future.set_exception(
                    ToolError(str(message.get("error") or "tool call failed"), message.get("value"))
                )

        loop.call_soon_threadsafe(settle)

    def forget_settled(self) -> None:
        """Drop pending entries whose futures a stopped task already cancelled."""
        with self.lock:
            for call_id in [k for k, (_, f) in self.pending.items() if f.done()]:
                del self.pending[call_id]


def _function(host: _Host, tool: str, spec: dict[str, Any], binding: str = "") -> Any:
    """One callable tool: ``await tools.fs.read_file(path=...)``."""

    def stub(**kwargs: Any) -> asyncio.Future[Any]:
        return host.call(tool, kwargs, binding)

    stub.__name__ = stub.__qualname__ = str(spec.get("function") or tool)
    stub.__doc__ = f"{spec.get('signature') or tool}\n\n{spec.get('doc') or ''}".strip()
    return stub


class _Namespace:
    """A group of tools, by server: ``tools.fs``, ``tools.synthetic_home``."""

    def __init__(self, name: str, doc: str = "") -> None:
        self.__name__ = name
        self.__doc__ = doc

    def __repr__(self) -> str:
        names = sorted(k for k in vars(self) if not k.startswith("_"))
        return f"<tools.{self.__name__}: {', '.join(names)}>"


class _Tools(_Namespace):
    """Every tool this agent may call from a script, grouped by server.

    A plugin binding's module holds its own ``tools`` (``binding`` is its name), so the
    host knows a call came from that binding's code: from ``page.goto(url)`` on a page an
    earlier script opened, too, where the script's text never names the binding.
    """

    def __init__(self, host: _Host, stubs: dict[str, Any], binding: str = "") -> None:
        super().__init__("tools", "Tools callable from this script; help(tools.<group>).")
        self._host = host
        self._binding = binding
        for group, functions in (stubs.get("groups") or {}).items():
            target: _Namespace = self if group == "" else _Namespace(group)
            for function, spec in functions.items():
                setattr(target, function, _function(host, str(spec["tool"]), spec, binding))
            if group:
                setattr(self, group, target)

    def search(self, query: str, limit: int = 5) -> asyncio.Future[Any]:
        """Find tools by name or keywords (the same catalog as search_tools)."""
        return self._host.call("__search__", {"query": query, "limit": limit}, self._binding)

    def call(self, name: str, /, **args: Any) -> asyncio.Future[Any]:
        """Call a tool by its full name, for names found with tools.search."""
        return self._host.call(name, args, self._binding)


class _Bindings:
    """The binding registry: the names a script gets, ``tools`` first."""

    def __init__(self, host: _Host, namespace: dict[str, Any]) -> None:
        self.host = host
        self.namespace = namespace
        self.modules: dict[str, types.ModuleType] = {}
        self.stubs: dict[str, Any] = {}

    def _plugin(self, name: str, spec: dict[str, Any]) -> Any:
        module = types.ModuleType(f"clio_binding_{name}")
        module.__dict__.update(tools=_Tools(self.host, self.stubs, name), ToolError=ToolError)
        code = compile(str(spec.get("source") or ""), f"<binding {name}>", "exec")
        exec(code, module.__dict__)  # noqa: S102 - a trusted plugin's binding (plugin check)
        if "export" not in module.__dict__:
            raise NameError(f"binding {name!r} defines no export")
        self.modules[name] = module
        return module.__dict__["export"]

    def bind(self, message: dict[str, Any]) -> dict[str, str]:
        """Apply one ``bind`` message; the bindings that failed, with their errors."""
        if "stubs" in message:
            self.stubs = message.get("stubs") or {}
            self.namespace["tools"] = _Tools(self.host, self.stubs)
            for name, module in self.modules.items():  # bindings call the current tools
                module.__dict__["tools"] = _Tools(self.host, self.stubs, name)
        for name in message.get("unbind") or ():
            self.modules.pop(str(name), None)
            self.namespace.pop(str(name), None)
        failed: dict[str, str] = {}
        for name, spec in (message.get("bindings") or {}).items():
            try:
                self.namespace[str(name)] = self._plugin(str(name), dict(spec))
            except Exception as exc:  # noqa: BLE001 - forwards: to the host, typed there
                self.namespace.pop(str(name), None)
                failed[str(name)] = "".join(traceback.format_exception_only(type(exc), exc))
        return failed


def _compile(code: str) -> tuple[Any, Any]:
    """The script's body and, when it ends in an expression, that expression."""
    tree = ast.parse(code, "<script>", "exec")
    last = None
    if tree.body and isinstance(tree.body[-1], ast.Expr):
        last = ast.Expression(cast(ast.Expr, tree.body.pop()).value)
    body = compile(tree, "<script>", "exec", flags=_FLAGS)
    tail = compile(last, "<script>", "eval", flags=_FLAGS) if last is not None else None
    return body, tail


def _run(loop: asyncio.AbstractEventLoop, code_object: Any, namespace: dict[str, Any]) -> Any:
    result = eval(code_object, namespace)  # noqa: S307 - running the agent's script is the point
    # A final call left un-awaited (``tools.call``, ``task.notify`` return futures) is
    # awaited like a coroutine, so its value is the call's result, not a pending future.
    if inspect.iscoroutine(result) or isinstance(result, asyncio.Future):
        result = loop.run_until_complete(result)
    return result


def _stop_leftovers(loop: asyncio.AbstractEventLoop) -> int:
    """Cancel the tasks a script started and left running; how many there were.

    The loop outlives the script, so a task a failed ``gather`` left behind would
    otherwise keep calling tools while the next script runs, as if that script made them.
    A script's tasks end with it; its variables persist.
    """
    pending = [task for task in asyncio.all_tasks(loop) if not task.done()]
    for task in pending:
        task.cancel()
    if pending:
        loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
    return len(pending)


def _redirect(target: int) -> tuple[int, int]:
    sys.stdout.flush()
    sys.stderr.flush()
    saved = (os.dup(1), os.dup(2))
    os.dup2(target, 1)
    os.dup2(target, 2)
    return saved


def _restore(saved: tuple[int, int]) -> None:
    sys.stdout.flush()
    sys.stderr.flush()
    os.dup2(saved[0], 1)
    os.dup2(saved[1], 2)
    os.close(saved[0])
    os.close(saved[1])


def _read_output(capture: Any, *, keep: bool = False) -> str:
    """The script's whole output (the model is shown a bounded view of it by the host,
    and clio-core records it whole); a kept file (a background script's output file) is
    left in place for the person and the agent to read."""
    capture.flush()
    capture.seek(0)
    data = capture.read()
    if not keep:
        capture.seek(0)
        capture.truncate()
    return data.decode("utf-8", errors="replace")


def _script_traceback(exc: BaseException) -> str:
    """The traceback from the script's own frames on (the kernel's are noise)."""
    trace = exc.__traceback__
    while trace is not None and trace.tb_frame.f_code.co_filename != "<script>":
        trace = trace.tb_next
    if isinstance(exc, SyntaxError):
        trace = None
    return "".join(traceback.format_exception(type(exc), exc, trace))


def _bound_text(text: str) -> str:
    return text if len(text) <= _LIMIT else text[:_LIMIT]


def _safe_repr(value: Any) -> str:
    try:
        text = repr(value)
    except Exception:  # noqa: BLE001 - a custom __repr__ must not fail the script
        text = f"<{type(value).__name__}>"
    return _bound_text(text)


def _structured_value(value: Any, *, depth: int = 0, seen: frozenset[int] = frozenset()) -> Any:
    """Convert a script's final expression into a bounded, cycle-safe, strict JSON value."""
    if value is None:
        return None
    if isinstance(value, bool):
        return bool(value)
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        return float(value) if math.isfinite(value) else _safe_repr(value)
    if isinstance(value, str):
        return _bound_text(str(value))
    if isinstance(value, os.PathLike):
        path = os.fspath(value)
        return _bound_text(path) if isinstance(path, str) else _safe_repr(value)
    numpy = sys.modules.get("numpy")
    if numpy is not None and isinstance(value, numpy.generic):
        return _structured_value(value.item(), depth=depth + 1, seen=seen)
    if numpy is not None and isinstance(value, numpy.ndarray):
        if value.ndim == 0:
            return _structured_value(value.item(), depth=depth + 1, seen=seen)
        if value.size <= _MAX_VALUE_ITEMS:
            return _structured_value(value.tolist(), depth=depth + 1, seen=seen)
        return _safe_repr(value)
    if isinstance(value, dict):
        if depth < _MAX_VALUE_DEPTH and len(value) <= _MAX_VALUE_ITEMS and id(value) not in seen:
            next_seen = seen | {id(value)}
            return {
                str(k): _structured_value(v, depth=depth + 1, seen=next_seen)
                for k, v in value.items()
            }
        return _safe_repr(value)
    if isinstance(value, list | tuple):
        if depth < _MAX_VALUE_DEPTH and len(value) <= _MAX_VALUE_ITEMS and id(value) not in seen:
            next_seen = seen | {id(value)}
            return [_structured_value(v, depth=depth + 1, seen=next_seen) for v in value]
        return _safe_repr(value)
    return _safe_repr(value)


def _execute(
    loop: asyncio.AbstractEventLoop,
    namespace: dict[str, Any],
    code: str,
    capture: Any,
    host: _Host | None = None,
    *,
    keep: bool = False,
) -> dict[str, Any]:
    saved = _redirect(capture.fileno())
    ok, value, value_repr, error = True, None, None, ""
    try:
        body, tail = _compile(code)
        _run(loop, body, namespace)
        if tail is not None:
            result = _run(loop, tail, namespace)
            if result is not None:
                value = _structured_value(result)
                value_repr = _safe_repr(result)
                namespace["_"] = result
    except SystemExit as exc:
        ok, error = False, f"SystemExit({exc.code!r}): the kernel keeps running"
    except BaseException as exc:  # noqa: BLE001 - forwards: the traceback to the agent
        ok = False
        error = _script_traceback(exc)
    finally:
        stopped = _stop_leftovers(loop)
        if host is not None:
            host.forget_settled()
        _restore(saved)
    output = _read_output(capture, keep=keep)
    if stopped:
        output += (
            f"\n[{stopped} task{'s' if stopped != 1 else ''} this script started "
            f"{'were' if stopped != 1 else 'was'} still running and stopped with it.]"
        )
    return {"ok": ok, "output": output, "value": value, "value_repr": value_repr, "error": error}


def _win_extended_path(path: str) -> str:
    """Apply the Windows ``\\\\?\\`` extended-length prefix for absolute paths."""
    if sys.platform != "win32" or not path or path.startswith("\\\\?\\"):
        return path
    resolved = os.path.abspath(path)
    if resolved.startswith("\\\\"):
        return "\\\\?\\UNC\\" + resolved[2:]
    return "\\\\?\\" + resolved


def main() -> None:
    """Serve scripts until stdin closes."""
    _install_loopback_redirect()
    protocol = io.TextIOWrapper(os.fdopen(os.dup(1), "wb"), encoding="utf-8")
    host = _Host(protocol)
    requests = os.fdopen(os.dup(0), "r", encoding="utf-8")
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)  # also resets the process's standard input handle on Windows
    os.close(null)
    sys.stdout.reconfigure(line_buffering=True)  # type: ignore[union-attr]
    sys.stderr.reconfigure(line_buffering=True)  # type: ignore[union-attr]
    work: queue.Queue[dict[str, Any] | None] = queue.Queue()

    def read() -> None:
        for line in requests:
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            if message.get("type") == "result":
                if "loopback" in message:
                    _set_loopback_map(message.get("loopback"))
                host.answer(message)
            else:
                work.put(message)
        work.put(None)

    threading.Thread(target=read, name="kernel-stdin", daemon=True).start()
    #: The kernel's own threads; any other was started by a script and may still be running.
    own_threads = set(threading.enumerate())
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    namespace: dict[str, Any] = {"__name__": "__main__", "ToolError": ToolError}
    capture = tempfile.TemporaryFile()
    host.send({"type": "ready", "pid": os.getpid(), "python": sys.version.split()[0]})
    bindings = _Bindings(host, namespace)
    while (message := work.get()) is not None:
        if message.get("type") == "bind":
            host.send({"type": "bound", "failed": bindings.bind(message)})
        elif message.get("type") == "exec":
            _set_loopback_map(message.get("loopback"))
            code = str(message.get("code") or "")
            path = str(message.get("output_path") or "")
            earlier = [t for t in threading.enumerate() if t not in own_threads]
            host.send({"type": "started", "id": message.get("id"), "threads": len(earlier)})
            if path:  # a background script: output goes to its file as it is written
                with open(_win_extended_path(path), "ab+") as written:
                    done = _execute(loop, namespace, code, written, host, keep=True)
            else:
                done = _execute(loop, namespace, code, capture, host)
            host.send({"type": "done", "id": message.get("id"), **done})


if __name__ == "__main__":
    main()
