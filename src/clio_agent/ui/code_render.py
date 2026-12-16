"""Terminal rendering, JSONL output, and TTY prompts for ``clio code``."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping, Sequence
from typing import Any, TextIO

_SETTLED = frozenset(("succeeded", "failed", "denied", "cancelled"))
_SCOL = {"succeeded": "32", "failed": "31", "denied": "33", "cancelled": "33"}
_WARN = frozenset(("code.model.retry", "code.permission.refused"))
_ERR = frozenset(("code.model.failed", "code.turn.refused"))
_PERM = (
    ("allow", "y", "[y]es"),
    ("allow_session", "s", "[s]ession"),
    ("allow_workspace", "w", "[w]orkspace"),
    ("deny", "n", "[N]o"),
)


def _m(v: Any) -> Mapping[str, Any]:
    return v if isinstance(v, Mapping) else {}


def _color(s: TextIO) -> bool:
    no = os.environ.get("NO_COLOR") is not None or os.environ.get("TERM", "").lower() == "dumb"
    return not no and hasattr(s, "isatty") and bool(s.isatty())


def _c(on: bool, code: str, text: str) -> str:
    return f"\x1b[{code}m{text}\x1b[0m" if on and code else text


def _clip(text: str, n: int = 84) -> str:
    s = " ".join(text.split())
    return s if len(s) <= n else s[: n - 3] + "..."


class StreamSink:
    """Output sink for ``text``, ``jsonl`` (``--json``), and ``json`` modes."""

    def __init__(self, mode: str, *, show_thoughts: bool = False) -> None:
        self.mode, self.show_thoughts, self.session_id = mode, show_thoughts, ""
        self._col, self._part, self._sol = _color(sys.stdout), "idle", True
        self._seen: dict[str, tuple[str, ...]] = {}

    def _jl(self, kind: str, **fields: Any) -> None:
        print(json.dumps({"type": kind, "session_id": self.session_id, **fields}), flush=True)

    def _brk(self, part: str = "idle") -> None:
        if not self._sol:
            sys.stdout.write("\n")
            self._sol = True
        self._part = part

    def on_thread(self, thread: Mapping[str, Any]) -> None:
        self.session_id = str(thread.get("session_id") or self.session_id)
        if self.mode == "jsonl":
            self._jl("thread", **{k: v for k, v in thread.items() if k != "session_id"})
        elif self.mode == "json" and self.session_id:
            print(f"run started on thread {self.session_id}", file=sys.stderr)

    def _on_tool(self, pl: Mapping[str, Any]) -> None:
        if pl.get("internal") is True or not (t := _m(pl.get("tool"))):
            return
        p = _m(t.get("presentation"))
        act = str(p.get("action") or t.get("name") or pl.get("kind") or "Tool").strip()
        subj = str(p.get("subject") or "").strip()
        tgt = ""
        if subj and isinstance(blks := p.get("blocks"), list):
            for b in (x for x in blks if isinstance(x, Mapping) and x.get("id") == subj):
                tgt = str(b.get("label") or b.get("text") or b.get("uri") or "").strip()
                break
        tgt = tgt or str(pl.get("title") or ("" if tgt else subj) or "").strip()
        tgt = "" if tgt == act else tgt
        cid, st = str(t.get("id") or pl.get("toolCallId") or ""), str(t.get("state") or "pending")
        err = str(t.get("error") or p.get("diagnostic") or "").strip()
        sig = (st, act, tgt, err)
        if (cid and self._seen.get(cid) == sig) or (self.mode != "jsonl" and st not in _SETTLED):
            return
        self._seen[cid] = sig
        if self.mode == "jsonl":
            return self._jl("tool", call_id=cid, state=st, action=act, target=tgt, error=err)
        self._brk()
        tag = _c(self._col, _SCOL.get(st, "2"), "ok" if st == "succeeded" else st)
        ext = _clip(err if st in ("failed", "denied") else str(p.get("summary") or ""), 60)
        tail = f"{tag}  {_c(self._col, '31' if st != 'succeeded' else '2', ext)}" if ext else tag
        print(f"  {_c(self._col, '36', f'{act:<11}')} {_clip(tgt)}  {tail}", flush=True)

    def on_event(self, et: str, pl: Mapping[str, Any]) -> None:
        if self.mode == "json":
            return
        jl = self.mode == "jsonl"
        if et == "code.turn.started" and jl:
            self._jl("turn.started", turn_id=pl.get("turn_id", ""))
        elif et in ("code.message.delta", "code.thought.delta"):
            if not (txt := str(pl.get("text") or "")):
                return
            msg = et == "code.message.delta"
            if jl:
                self._jl("text.delta" if msg else "thought.delta", text=txt)
            elif msg or self.show_thoughts:
                if self._part != (want := "text" if msg else "thought"):
                    self._brk(want)
                    if not msg and not self._col:
                        sys.stdout.write("[thought] ")
                sys.stdout.write(txt if msg else _c(self._col, "2", txt))
                sys.stdout.flush()
                self._sol = txt.endswith("\n")
        elif et == "code.tool.update":
            self._on_tool(pl)
        elif et in ("code.turn.completed", "code.turn.cancelled") and jl:
            stop = pl.get("stop_reason") or ("cancelled" if et == "code.turn.cancelled" else "")
            self._jl("turn.completed", stop_reason=str(stop))
        else:
            n = _m(pl.get("notice"))
            sev = str(n.get("severity") or pl.get("severity") or "info")
            txt = str(n.get("text") or (pl.get("title") if et == "code.notice" else "") or "")
            if not txt and (et in _ERR or et in _WARN):
                sev = "error" if et in _ERR else "warning"
                txt = str(pl.get("message") or pl.get("error") or pl.get("title") or et)
            if txt and jl:
                self._jl("notice", severity=sev, text=txt)
            elif txt:
                self._brk()
                cc = "31" if sev == "error" else ("33" if sev == "warning" else "2")
                print(_c(self._col, cc, ("! " if sev != "info" else "  ") + txt), flush=True)

    def on_interaction(self, row: Mapping[str, Any], dec: Mapping[str, Any]) -> None:
        if self.mode == "jsonl":
            self._jl("interaction", id=row.get("id", ""), decision=dict(dec))
        elif self.mode == "text":
            self._brk()
            ttl = row.get("title") or row.get("kind")
            print(f"  {ttl}: {dec.get('action', '')}", file=sys.stderr)

    def on_result(self, res: Mapping[str, Any]) -> None:
        if self.mode == "jsonl":
            return self._jl("result", result=dict(res))
        if self.mode == "json":
            return print(json.dumps(res, indent=2), flush=True)
        self._brk()
        col, out = self._col, str(res.get("outcome") or "unknown")
        oc = "32" if out == "succeeded" else ("33" if out == "cancelled" else "31")
        ms, dur = res.get("duration_ms"), ""
        if isinstance(ms, (int, float)) and not isinstance(ms, bool) and ms >= 0:
            dur = f" in {int(ms)}ms" if ms < 1000 else f" in {float(ms) / 1000:.1f}s"
        lines = [f"outcome: {_c(col, oc, out)} (exit {res.get('exit_code')}){dur}"]
        for c in res.get("causes") or ():
            if isinstance(c, Mapping):
                lines.append(_c(col, "31", f"  cause: {c.get('code')}: {c.get('message')}"))
        th = _m(res.get("thread"))
        if sid := th.get("session_id"):
            br = f" on {th['branch']}" if th.get("branch") else ""
            lines.append(f"thread: {_c(col, '1', str(sid))}{br}")
            if wt := th.get("worktree_path"):
                lines.append(f"worktree: {wt}")
        if "files_changed" in (d := _m(res.get("diff"))):
            n = int(d["files_changed"])
            ins, dl = int(d.get("insertions") or 0), int(d.get("deletions") or 0)
            lines.append(f"changes: {n} file(s), +{ins} -{dl}")
            if n > 0 and sid:
                hint = f"review: clio code diff {sid}   land: clio code land {sid}"
                lines.append(_c(col, "2", hint))
        if (u := _m(res.get("usage"))) and (u.get("tokens") or u.get("cost_usd")):
            tok, usd = int(u.get("tokens") or 0), float(u.get("cost_usd") or 0)
            lines.append(f"usage: {tok} tokens, ${usd:.4f}")
        print("\n" + "\n".join(lines), flush=True)


def render_threads(sessions: Sequence[Mapping[str, Any]]) -> str:
    if not sessions:
        return "No Code threads."
    lines = [f"{'THREAD':<20}  {'STATE':<9}  {'BRANCH':<28}  {'REPO':<16}  TITLE"]
    for s in sessions:
        code = _m(_m(s.get("metadata")).get("code"))
        rn = os.path.basename(str(code.get("repo_root") or "").rstrip("/\\")) or "-"
        br, st = str(code.get("branch") or "-"), str(s.get("status") or "idle")
        ttl = _clip(str(s.get("title") or ""), 44)
        lines.append(f"{str(s.get('id') or ''):<20}  {st:<9}  {br:<28}  {rn:<16}  {ttl}")
    return "\n".join(lines)


def render_diff(diff: Mapping[str, Any], *, stat: bool = False) -> str:
    if stat:
        fs = [f for f in (diff.get("files") or ()) if isinstance(f, Mapping)]
        if not fs:
            return "No changes."
        rows = [
            f"  {f.get('status', 'M')}  {f.get('path', '')}  "
            f"+{f.get('insertions', 0)} -{f.get('deletions', 0)}"
            for f in fs
        ]
        ins = sum(int(f.get("insertions") or 0) for f in fs)
        dels = sum(int(f.get("deletions") or 0) for f in fs)
        return "\n".join([*rows, f"{len(fs)} file(s), +{ins} -{dels}"])
    txt = str(diff.get("diff_text") or "").rstrip("\n")
    if not txt or not _color(sys.stdout):
        return txt or "No changes."
    cmap = {"+": "32", "-": "31", "@": "36", "d": "1"}
    return "\n".join(_c(True, cmap.get(ln[:1], ""), ln) for ln in txt.splitlines())


def render_land(res: Mapping[str, Any]) -> str:
    br, base = str(res.get("branch") or ""), str(res.get("base_branch") or "")
    out = str(res.get("outcome") or "")
    if res.get("landed"):
        sha = f", {str(res.get('base_after') or '')[:7]}" if res.get("base_after") else ""
        head = f"landed {br} onto {base} ({out}{sha})"
        ck = res.get("updated_checkout")
        return f"{head}\ncheckout updated: {ck}" if ck else head
    lines = [f"not landed: {out} ({br} -> {base})"]
    lines.extend(f"  conflict: {p}" for p in (res.get("conflicts") or ()))
    lines.extend(f"  {m}" for m in (res.get("messages") or ()))
    return "\n".join(lines)


def _rl(prompt: str) -> str:
    sys.stderr.write(prompt)
    sys.stderr.flush()
    return sys.stdin.readline().strip()


def _ask(q: str, opts: Sequence[Any], free: bool) -> dict[str, Any] | None:
    lbs = [
        str(o.get("label") or o.get("value") or "") if isinstance(o, Mapping) else str(o)
        for o in opts
    ]
    if lbs:
        menu = "".join(f"    {i}) {lb}\n" for i, lb in enumerate(lbs, 1))
        sys.stderr.write(f"  {q}\n{menu}")
    txt = _rl(f"  Choice (1-{len(lbs)}/text, c cancel): " if lbs else "  Answer: ")
    if not txt or (lbs and txt.lower() == "c"):
        return None
    if lbs and txt.isdigit() and 1 <= int(txt) <= len(lbs):
        return {"selected_options": [lbs[int(txt) - 1]], "answer": ""}
    return {"selected_options": [], "answer": txt} if (free or not lbs) else None


def prompt_interaction(row: Mapping[str, Any]) -> dict[str, Any]:
    kind, title = str(row.get("kind") or ""), str(row.get("title") or "Action required")
    pl = _m(row.get("payload"))
    if kind == "permission":
        sys.stderr.write(f"\nPermission: {title}\n")
        inp = _m(_m(pl.get("tool_call")).get("input"))
        for k in ("command", "cmd", "path", "file_path"):
            if inp.get(k):
                sys.stderr.write(f"  {k}: {_clip(str(inp[k]), 120)}\n")
        acts = list(row.get("actions") or ("allow", "deny"))
        keys = {k: a for a, k, _ in _PERM if a in acts}
        ch = _rl("  " + " / ".join(lb for a, _, lb in _PERM if a in acts) + ": ").lower()[:1]
        return {"action": keys.get(ch, "deny" if "deny" in acts else acts[-1])}
    if kind != "question":
        return {"action": "cancel"}
    qp = str(row.get("prompt") or title)
    sys.stderr.write(f"\nQuestion: {qp}\n")
    if isinstance(qs := _m(_m(pl.get("metadata")).get("question_bundle")).get("questions"), list):
        ans: dict[str, Any] = {}
        for it in (x for x in qs if isinstance(x, Mapping)):
            if (a := _ask(str(it.get("question") or qp), it.get("options") or (), True)) is None:
                return {"action": "cancel"}
            ans[str(it.get("id") or "")] = a
        return {"action": "answer", "metadata": {"answers": ans}}
    if pl.get("mode") == "url":
        ch = _rl(f"  url: {pl.get('url', '')}\n  [a]ccept / [C]ancel: ").lower()[:1]
        return {"action": "answer" if ch in ("a", "y") else "cancel"}
    if pl.get("mode") == "form" and isinstance(fs := pl.get("fields"), list):
        vals: dict[str, str] = {}
        for f in (x for x in fs if isinstance(x, Mapping)):
            nm = str(f.get("name") or f.get("id") or "")
            if not (v := _rl(f"  {f.get('title') or nm}: ")) and f.get("required"):
                return {"action": "cancel"}
            vals[nm] = v
        return {"action": "answer", "metadata": vals}
    picked = _ask(qp, pl.get("options") or (), bool(pl.get("allow_freeform", True)))
    return {"action": "cancel"} if picked is None else {"action": "answer", **picked}
