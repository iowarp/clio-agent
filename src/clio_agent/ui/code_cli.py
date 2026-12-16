"""``clio code``: headless CLIO Code client over the GACT REST and SSE API."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

from clio_agent.ui import code_render as ui

_EXIT = {"cancelled": 130, "not_started": 2, "budget_reached": 4, "permission_refused": 3}
_EXIT |= {"engine_limit": 4, "engine_error": 1, "model_refused": 1, "interrupted": 1}
_SUBS = frozenset("run schedule resume ls attach cancel diff land".split())
_VALS = frozenset(
    "--url --repo --base --branch --title --model --engine --approval "
    "--budget-usd --budget-tokens --workspace --output-format --prompt -p".split()
)
_IACT = frozenset(
    "permission.requested approval.upserted question.upserted user_question.created".split()
)
_END = {
    "code.turn.completed": "end_turn",
    "code.turn.cancelled": "cancelled",
    "code.turn.refused": "error",
}
_EPILOG = (
    "commands: clio code [PROMPT] | --continue | ls | resume | attach | cancel | diff | land"
    " | run | schedule\n"
    "exit codes: 0 ok, 1 error/lost, 2 not started, 3 refused, 4 limit, 130 cancelled"
)


def _j(client: Any, method: str, path: str, **kw: Any) -> Any:
    return client._request(method, path, **kw).json()


def _tty(both: bool = False) -> bool:
    ok = hasattr(sys.stdin, "isatty") and bool(sys.stdin.isatty())
    return ok and (not both or (hasattr(sys.stdout, "isatty") and bool(sys.stdout.isatty())))


def _read_prompt(raw: str | None) -> str:
    if raw == "-":
        return sys.stdin.read()
    return raw if raw is not None else ("" if _tty() else sys.stdin.read())


def _parse_model(raw: str) -> tuple[str, str]:
    if not (t := raw.strip()):
        return "", ""
    prov, sep, mod = t.partition("/")
    if not sep or not prov.strip() or not mod.strip():
        raise ValueError(f"model must be account/model (e.g. codex/gpt-6.2-sol), got {raw!r}")
    return prov.strip(), mod.strip()


def _result(
    causes: Sequence[dict[str, Any]], thread: Any, started: str, **kw: Any
) -> dict[str, Any]:
    cl, now = list(causes), datetime.now(timezone.utc).isoformat()
    win = cl[0]["code"] if cl else ""
    out = "succeeded" if not cl else ("cancelled" if win == "cancelled" else "failed")
    res: dict[str, Any] = {"schema": "clio.code.run", "version": 1, "outcome": out}
    res.update(exit_code=_EXIT.get(win, 0), causes=cl, thread=thread)
    return {**res, "started_at": started or now, "ended_at": now, **kw}


def _emit(mode: str, data: Any, text: str) -> None:
    print(json.dumps(data, indent=None if mode == "jsonl" else 2) if mode != "text" else text)


def _cmn(default_fmt: str = "text") -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument("--url", default="")
    p.add_argument("--output-format", choices=("text", "json"), default=default_fmt)
    p.add_argument("--json", dest="jsonl", action="store_true")
    p.add_argument("--show-thoughts", action="store_true")
    return p


def _parse_args(arguments: Sequence[str]) -> tuple[argparse.ArgumentParser, argparse.Namespace]:
    cmn, cmn_j = _cmn("text"), _cmn("json")
    opts = argparse.ArgumentParser(add_help=False)
    for f in ("--repo", "--branch", "--title", "--model", "--engine"):
        opts.add_argument(f, default="")
    opts.add_argument("--base")
    opts.add_argument("--approval", choices=("auto-edits", "ask", "bypass"), default="")
    opts.add_argument("--budget-usd", type=float)
    opts.add_argument("--budget-tokens", type=int)
    opts.add_argument("--workspace", default="ws_default")
    use = "clio code [options] [prompt]\n       clio code <command> [options]"
    top = argparse.ArgumentParser(prog="clio code", usage=use, epilog=_EPILOG, parents=[cmn, opts])
    top.add_argument("-c", "--continue", dest="continue_latest", action="store_true")
    top.add_argument("--no-wait", action="store_true")
    top.add_argument("prompt", nargs="?")
    toks, i, saw_help, sub_cmd = list(arguments), 0, False, ""
    while i < len(toks) and toks[i] != "--":
        t = toks[i]
        if t in ("-h", "--help"):
            saw_help, i = True, i + 1
        elif t in _VALS:
            i += 2
        elif t.startswith("-"):
            i += 1
        elif t in _SUBS and not saw_help:
            sub_cmd, toks = t, [t, *toks[:i], *toks[i + 1 :]]
            break
        else:
            break
    if not sub_cmd:
        args = top.parse_args(toks)
        args.action = "prompt"
        return top, args
    root = argparse.ArgumentParser(prog="clio code")
    sub = root.add_subparsers(dest="action", required=True)
    run = sub.add_parser("run", parents=[cmn_j, opts])
    run.add_argument("--no-wait", action="store_true")
    res = sub.add_parser("resume", parents=[cmn, opts])
    res.add_argument("thread")
    res.add_argument("prompt", nargs="?")
    res.add_argument("-p", "--prompt", dest="prompt_opt")
    sub.add_parser("ls", parents=[cmn]).add_argument("--repo", default="")
    for nm in ("attach", "cancel"):
        sub.add_parser(nm, parents=[cmn]).add_argument("thread")
    diff = sub.add_parser("diff", parents=[cmn])
    diff.add_argument("thread")
    diff.add_argument("--path")
    for fl in ("--stat", "--no-untracked"):
        diff.add_argument(fl, action="store_true")
    land = sub.add_parser("land", parents=[cmn])
    land.add_argument("thread")
    land.add_argument("--strategy", choices=("squash", "auto", "ff_only"), default="squash")
    land.add_argument("-m", "--message")
    land.add_argument("--base")
    land.add_argument("--commit", action="store_true")
    jobs = sub.add_parser("schedule").add_subparsers(dest="schedule_action", required=True)
    cr = jobs.add_parser("create", parents=[cmn_j, opts])
    for p in (run, cr):
        p.add_argument("--prompt", required=True)
    trig = cr.add_mutually_exclusive_group(required=True)
    for f in ("--cron", "--run-at"):
        trig.add_argument(f, default="")
    for f in ("--timezone", "--until"):
        cr.add_argument(f, default="")
    cr.add_argument("--max-fires", type=int, default=0)
    jobs.add_parser("list", parents=[cmn_j])
    jobs.add_parser("delete", parents=[cmn_j]).add_argument("schedule_id")
    return top, root.parse_args(toks)


def make_client(url: str = "") -> Any:
    from clio_agent.client import ClioClient, ClioOptions  # noqa: PLC0415

    target = url or os.environ.get("CLIO_SERVER_URL", "")
    opts = ClioOptions(url=target, banner=False, require_provider=False)
    return ClioClient(opts, timeout=180.0, stream_read_timeout=90.0)


def resolve_repo(client: Any, explicit: str = "") -> str:
    raw = os.path.abspath(os.path.expanduser(explicit.strip() or "."))
    return str(
        _j(client, "GET", "/v1/code/repos/inspect", params={"path": raw}).get("repo_root") or raw
    )


def list_threads(client: Any, repo_root: str | None = None) -> list[dict[str, Any]]:
    p = {"repo_root": repo_root} if repo_root else None
    rows = _j(client, "GET", "/v1/code/sessions", params=p).get("sessions") or ()
    out = [dict(r) for r in rows if isinstance(r, Mapping)]
    out.sort(key=lambda r: str(r.get("updated_at") or r.get("created_at") or ""), reverse=True)
    return out


def resolve_thread(client: Any, ref: str) -> dict[str, Any]:
    c, th = ref.strip(), list_threads(client)
    hits = [r for r in th if r.get("id") == c]
    hits = hits or [r for r in th if str(r.get("id") or "").startswith(c)]
    if len(hits) == 1:
        return hits[0]
    raise ValueError(f"ambiguous thread {c!r}" if hits else f"thread not found: {c}")


def _cancel(client: Any, sid: str, prefer_run: bool = False) -> dict[str, Any]:
    if prefer_run:
        r = client._request("POST", f"/v1/code/runs/{sid}/cancel", ok_statuses=(404, 409))
        if r.status_code < 400:
            return dict(r.json())
    return dict(_j(client, "POST", f"/v1/code/sessions/{sid}/cancel", ok_statuses=(409,)))


def handle_interactions(
    client: Any, sid: str, sink: ui.StreamSink, inter: bool, seen: set[str], refused: list[Any]
) -> None:
    for row in _j(client, "GET", f"/v1/sessions/{sid}/interactions").get("interactions") or ():
        if not isinstance(row, Mapping):
            continue
        iid, kind = str(row.get("id") or ""), str(row.get("kind") or "")
        if not iid or iid in seen or row.get("status") != "pending":
            continue
        if kind not in ("permission", "question") or not row.get("requires_human_response", True):
            continue
        seen.add(iid)
        dec = (
            ui.prompt_interaction(row)
            if inter
            else {"action": "deny" if kind == "permission" else "cancel"}
        )
        if not inter:
            refused.append({"interaction_id": iid, "kind": kind, "reason": "unattended_no_person"})
        url = f"/v1/sessions/{sid}/interactions/{iid}/respond"
        client._request("POST", url, json=dec, ok_statuses=(409,))
        sink.on_interaction(row, dec)


def stream_turn(
    client: Any,
    sid: str,
    sink: ui.StreamSink,
    cursor: int = 0,
    inter: bool = False,
    is_run: bool = False,
) -> dict[str, Any]:
    """Stream one Code turn over SSE; first Ctrl-C cancels, second quits."""
    from clio_agent.client.events import EventStream  # noqa: PLC0415

    def done_run() -> dict[str, Any] | None:
        r = client._request("GET", f"/v1/code/runs/{sid}", ok_statuses=(404,))
        if r.status_code != 404 and (rec := r.json()).get("state") != "running":
            return dict(rec.get("result") or {})
        return None

    out: dict[str, Any] = {"text": "", "refused": []}
    seen: set[str] = set()
    cancelling, done = False, False
    while not done:
        try:
            with EventStream(client, sid, last_event_id=cursor, reconnect_attempts=2) as s:
                for ev in s:
                    cursor, et, pl = s.last_event_id, ev.type, ev.payload
                    if et == "code.run.finished":
                        res = pl.get("result")
                        out["run_result"] = dict(res) if isinstance(res, Mapping) else None
                        done = True
                        break
                    if et == "code.message.delta" and pl.get("text"):
                        out["text"] += str(pl["text"])
                    elif et == "code.permission.refused":
                        out["refused"].append(dict(pl))
                    if et.startswith("code."):
                        sink.on_event(et, pl)
                    if et in _IACT or et.startswith(("permission.", "user_question.")):
                        handle_interactions(client, sid, sink, inter, seen, out["refused"])
                    if fb := _END.get(et):
                        out["stop_reason"] = str(pl.get("stop_reason") or fb)
                        out["error"] = str(pl.get("error") or "")
                        out["cancelled"] = out.get("cancelled") or out["stop_reason"] == "cancelled"
                    idle = is_run and et == "session.snapshot"
                    if fb or (idle and pl.get("status") not in ("running", "stopping")):
                        res = done_run() if is_run else None
                        if not is_run or res is not None:
                            out["run_result"], done = res, True
                            break
        except KeyboardInterrupt:
            if cancelling:
                raise
            cancelling, out["cancelled"] = True, True
            print(f"cancelling run on thread {sid}...", file=sys.stderr, flush=True)
            _cancel(client, sid, is_run)
            if is_run and (res := done_run()) is not None:
                out["run_result"], done = res, True
    return out


def _tmeta(sess: Mapping[str, Any]) -> dict[str, Any]:
    code = ui._m(ui._m(sess.get("metadata")).get("code"))
    return {"session_id": str(sess.get("id") or ""), "title": str(sess.get("title") or ""), **code}


def _finish(
    client: Any,
    sid: str,
    sink: ui.StreamSink,
    cursor: int = 0,
    inter: bool = False,
    is_run: bool = False,
    idle: bool = False,
) -> int:
    from clio_agent.client import ClioSDKError  # noqa: PLC0415

    started, t0 = datetime.now(timezone.utc).isoformat(), time.monotonic()
    res: dict[str, Any]
    try:
        out = (
            {"stop_reason": "idle"}
            if idle
            else stream_turn(client, sid, sink, cursor, inter, is_run)
        )
        if isinstance(rr := out.get("run_result"), Mapping):
            res = dict(rr)
        else:
            sess = _j(client, "GET", f"/v1/sessions/{sid}")
            usage: dict[str, Any] = {}
            fs: list[Mapping[str, Any]] = []
            try:
                usage = _j(client, "GET", f"/v1/sessions/{sid}/usage")
                raw = _j(client, "GET", f"/v1/code/sessions/{sid}/git/status").get("files") or ()
                fs = [f for f in raw if isinstance(f, Mapping)]
            except Exception:  # noqa: BLE001
                pass
            ins = sum(int(f.get("insertions") or 0) for f in fs)
            dels = sum(int(f.get("deletions") or 0) for f in fs)
            stop, err = str(out.get("stop_reason") or "end_turn"), str(out.get("error") or "")
            causes: list[dict[str, Any]] = []
            if out.get("cancelled") or stop == "cancelled":
                causes = [{"code": "cancelled", "message": "the run was cancelled"}]
            elif out.get("refused"):
                causes = [{"code": "permission_refused", "message": "approval refused"}]
            elif stop in ("max_tokens", "max_turn_requests"):
                causes = [{"code": "engine_limit", "message": f"engine stopped: {stop}"}]
            elif stop in ("refusal", "error") or err:
                code = "model_refused" if stop == "refusal" else "engine_error"
                causes = [{"code": code, "message": err or code.replace("_", " ")}]
            ms = 0 if idle else int((time.monotonic() - t0) * 1000)
            diff = {"files_changed": len(fs), "insertions": ins, "deletions": dels}
            extra = {"stop_reason": stop, "text": out.get("text", ""), "diff": diff, "usage": usage}
            res = _result(causes, _tmeta(sess), started, duration_ms=ms, **extra)
    except ClioSDKError as exc:
        err_cause = {"code": "interrupted", "reason": "server_lost", "message": str(exc)}
        res = _result([err_cause], {"session_id": sid}, started)
    sink.on_result(res)
    return int(res.get("exit_code", 1))


def _attach(client: Any, sess: Mapping[str, Any], sink: ui.StreamSink) -> int:
    sid = str(sess["id"])
    sink.on_thread(_tmeta(sess))
    live = _j(client, "GET", f"/v1/code/sessions/{sid}/live")
    for fr in live.get("timeline") or ():
        if isinstance(fr, Mapping) and isinstance(fr.get("payload"), Mapping):
            sink.on_event(str(fr.get("type") or ""), fr["payload"])
    if not live.get("turn_id") and str(sess.get("status") or "") not in ("running", "stopping"):
        return _finish(client, sid, sink, idle=True)
    inter = sink.mode == "text" and _tty(True)
    handle_interactions(client, sid, sink, inter, set(), [])
    return _finish(client, sid, sink, int(live.get("cursor") or 0), inter)


def _run_body(
    args: argparse.Namespace, repo: str, prompt: str, inter: bool = False
) -> dict[str, Any]:
    prov, mod = _parse_model(args.model)
    body: dict[str, Any] = {"repo_path": repo, "prompt": prompt, "wait": False}
    body.update(provider_id=prov, model_id=mod, approval_mode=args.approval or "auto-edits")
    body.update(base_ref=args.base, branch_name=args.branch, title=args.title)
    body.update(workspace_id=args.workspace, budget_usd=args.budget_usd)
    body.update(budget_tokens=args.budget_tokens)
    if eng := args.engine.strip():
        body["engine_id"] = eng
    if inter:
        body["interactive"] = True
    return body


def _dispatch(
    client: Any, args: argparse.Namespace, sink: ui.StreamSink, mode: str, prompt: str
) -> int:
    act = args.action
    if act == "schedule":
        sa = args.schedule_action
        if sa == "create":
            if not args.repo.strip():
                raise ValueError("--repo is required for schedule create")
            body = _run_body(args, args.repo, _read_prompt(args.prompt))
            body.pop("wait", None)
            for k in ("cron", "run_at", "timezone", "max_fires", "until"):
                body[k] = getattr(args, k)
            job = _j(client, "POST", "/v1/code/schedules", json=body)
            _emit(mode, job, f"{job.get('id')}  {job.get('cron') or job.get('run_at')}")
        elif sa == "list":
            lst = _j(client, "GET", "/v1/code/schedules")
            rows = [
                f"{j.get('id')}  {j.get('cron') or j.get('run_at')}"
                for j in lst.get("schedules") or ()
            ]
            _emit(mode, lst, "\n".join(rows))
        else:
            client._request("DELETE", f"/v1/schedules/{args.schedule_id}")
            rec = {"schedule_id": args.schedule_id, "deleted": True}
            _emit(mode, rec, f"deleted {args.schedule_id}")
        return 0
    if act == "ls":
        items = list_threads(client, resolve_repo(client, args.repo) if args.repo else None)
        if mode == "jsonl":
            for r in items:
                print(json.dumps(r, ensure_ascii=False))
        else:
            _emit(mode, {"sessions": items}, ui.render_threads(items))
        return 0
    if act == "cancel":
        sid = str(resolve_thread(client, args.thread)["id"])
        res = _cancel(client, sid, True)
        _emit(mode, res, f"thread {sid}: {'cancelled' if res.get('cancelled') else 'not running'}")
        return 0
    if act == "diff":
        sid = str(resolve_thread(client, args.thread)["id"])
        p = {"against_base": "true", "include_untracked": "false" if args.no_untracked else "true"}
        if args.path:
            p["path"] = args.path
        diff = _j(client, "GET", f"/v1/code/sessions/{sid}/git/diff", params=p)
        _emit(mode, diff, ui.render_diff(diff, stat=args.stat))
        return 0
    if act == "land":
        sess = resolve_thread(client, args.thread)
        sid = str(sess["id"])
        if args.commit:
            msg = args.message or str(sess.get("title") or "").strip() or f"CLIO Code {sid}"
            url = f"/v1/code/sessions/{sid}/git/commit"
            client._request(
                "POST", url, json={"message": msg, "stage_all": True}, ok_statuses=(409,)
            )
        pairs = (("strategy", args.strategy), ("message", args.message), ("base_branch", args.base))
        body = {k: v for k, v in pairs if v is not None}
        res = _j(client, "POST", f"/v1/code/sessions/{sid}/git/land", json=body)
        _emit(mode, res, ui.render_land(res))
        return 0 if res.get("landed") or res.get("outcome") == "up_to_date" else 1
    if act == "attach":
        return _attach(client, resolve_thread(client, args.thread), sink)
    if act == "resume" or (act == "prompt" and args.continue_latest):
        if act == "resume":
            sess = resolve_thread(client, args.thread)
            follow = _read_prompt(args.prompt_opt if args.prompt_opt is not None else args.prompt)
        else:
            rroot = resolve_repo(client, args.repo)
            if not (threads := list_threads(client, rroot)):
                raise ValueError(f"no Code threads found for repository {rroot}")
            sess, follow = threads[0], _read_prompt(args.prompt)
        sid = str(sess["id"])
        if not follow.strip():
            return _attach(client, sess, sink)
        prov, mod = _parse_model(args.model)
        rp = (("engine_id", args.engine.strip()), ("provider_id", prov), ("model_id", mod))
        route = {k: v for k, v in rp if v}
        cfg = {**route, "approval_mode": args.approval, "budget_usd": args.budget_usd}
        cfg["budget_tokens"] = args.budget_tokens
        if patch := {k: v for k, v in cfg.items() if v not in ("", None)}:
            _j(client, "PATCH", f"/v1/code/sessions/{sid}/config", json=patch)
        sink.on_thread(_tmeta(sess))
        cur = int(_j(client, "GET", f"/v1/code/sessions/{sid}/live").get("cursor") or 0)
        turn = {"prompt": follow, "wait": False, **route}
        _j(client, "POST", f"/v1/code/sessions/{sid}/turns", json=turn)
        return _finish(client, sid, sink, cur, mode == "text" and _tty(True))

    repo = (
        args.repo.strip() if act == "run" and args.repo.strip() else resolve_repo(client, args.repo)
    )
    inter = act == "prompt" and mode == "text" and _tty(True) and not args.no_wait
    resp = _j(client, "POST", "/v1/code/runs", json=_run_body(args, repo, prompt, inter))
    sid = str(resp["session_id"])
    if args.no_wait:
        _emit(mode, {"session_id": sid, "state": "running"}, sid)
        return 0
    sink.on_thread({"session_id": sid})
    return _finish(client, sid, sink, 0, inter, True)


def _fail(args: argparse.Namespace, sink: ui.StreamSink, error: str, message: str) -> int:
    if args.action in ("prompt", "run", "resume", "attach"):
        res = _result([{"code": "not_started", "reason": error, "message": message}], None, "")
        sink.on_result(res)
        return int(res["exit_code"])
    msg = f"error ({error}): {message}"
    out = json.dumps({"error": error, "message": message}) if sink.mode != "text" else msg
    print(out, file=sys.stderr)
    return 2


def run_code_cli(arguments: Sequence[str]) -> int:
    """Run ``clio code ...`` and return the process exit code."""
    if "-i" in arguments or "--interactive" in arguments:
        from clio_agent.ui.code_interactive import run_interactive_code  # noqa: PLC0415

        return run_interactive_code([a for a in arguments if a not in ("-i", "--interactive")])
    top, args = _parse_args(arguments)
    mode = "jsonl" if args.jsonl else args.output_format
    sink = ui.StreamSink(mode, show_thoughts=bool(getattr(args, "show_thoughts", False)))
    prompt = ""
    if args.action == "run" or (args.action == "prompt" and not args.continue_latest):
        prompt = _read_prompt(args.prompt)
        if not prompt.strip():
            if args.action == "prompt" and args.prompt is None and _tty():
                top.print_help()
                return 2
            return _fail(args, sink, "empty_prompt", "the prompt is empty")

    from clio_agent.client import ClioAPIError, ClioSDKError, ServerAuthRequired  # noqa: PLC0415

    client = None
    try:
        client = make_client(args.url)
        return _dispatch(client, args, sink, mode, prompt)
    except ClioAPIError as exc:
        return _fail(args, sink, exc.error, exc.info.message)
    except ValueError as exc:
        err = "invalid_config" if client is None else "invalid_argument"
        return _fail(args, sink, err, str(exc))
    except ClioSDKError as exc:
        err = (
            "authentication_required"
            if isinstance(exc, ServerAuthRequired)
            else "server_unavailable"
        )
        return _fail(args, sink, err, str(exc))
    except KeyboardInterrupt:
        print("stopped waiting; the run may still be cancelling", file=sys.stderr)
        return 130
    finally:
        if client is not None:
            client.close()


if __name__ == "__main__":
    raise SystemExit(run_code_cli(sys.argv[1:]))
