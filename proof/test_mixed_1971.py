"""Hosted proof for #1971 (not for merge): a mixed wait where two children fail and one yields.

Installed Windows SDK, real ``clio-agent serve``, a controlled vLLM-compatible model served
from this process (not a real Minerva or Copilot run, and not the original Mac host).

* M: the parent spawns three ``explore`` children and waits on them with no time limit.
  Two children's model calls are rejected (HTTP 400), so they fail. The third is refused a
  read by the person's rule and yields its assignment back with the answer "placeholder".
  A bounded window then records whether the wait returns by itself, the parent's model
  calls (wakes) and the server's CPU against its idle baseline. If the parent is still
  running after the window, the person steers it, as on the Mac, and the steer's effect is
  recorded.
* N: the same mix (one failure, one empty completion after a refusal, one yield after a
  refusal), but the parent ends its turn instead of waiting. The window records every wake
  of the idle parent and what it was told, so an empty completion and a legitimate yield
  can be told apart. The person then asks it to wait on all three again (bounded window,
  then Stop if it is still waiting).
* R: CLIO restarts with both yielded children open, the person having stopped N's. Each
  parent messages its child: the receipt (``delivery``) is checked against what actually
  happens (the child runs or does not), and the person's resume releases the held one.

Every check is recorded in the evidence before the test fails, so one run shows the whole
behavior. Evidence goes to ``children-evidence/`` under the checkout.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

import httpx
import psutil
import pytest
from conftest import BUSY, Clio, wait_for
from test_children_2371 import (
    EXPLORER,
    VAULT_RULE,
    Proof,
    ReasoningHandler,
    ReasoningModel,
    _call,
    _parent,
    _results,
    _status,
    _task,
    _tasks,
    _texts,
    _tool_parts,
)

pytestmark = pytest.mark.e2e

MODEL = "controlled-reasoner"
OBSERVE_S = 90.0
N_KID_DELAY_S = 20.0
# N3 yields after its siblings have been reported, so its notice is a wake of its own.
N3_YIELD_DELAY_S = N_KID_DELAY_S + 15.0
"""The N children start work only after their parent's spawn turn has ended."""
CPU_EVERY_S = 2.0
FAILURE = "synthetic proof rejection of this request"
CHECKS: list[str] = []
TERMINAL = {"completed", "failed", "cancelled", "stopped"}
YIELDED = {"yielded", "waiting_for_input", "input_required"}


def _complete(self: ReasoningHandler, body: dict[str, Any]) -> None:
    """Adds ``http_error``: the model rejects the request with that status."""
    import scripted_model_server as scripted  # pyright: ignore[reportMissingImports]

    convo = scripted.Conversation(body)
    label, reply, _calls = self.srv.script.choose(convo)
    status = int(reply.get("http_error") or 0)
    if not status:
        _base_complete(self, body)
        return
    self.srv.script.record(
        {
            "at": time.time(),
            "rule": label,
            "http_error": status,
            "user": convo.user[:500],
            "messages": [
                (str(m.get("role")), scripted._text_of(m.get("content"))[:500])
                for m in body.get("messages") or []
                if isinstance(m, dict)
            ],
        }
    )
    self._json(status, {"error": {"message": FAILURE, "type": "invalid_request_error"}})


_base_complete = ReasoningHandler._complete
ReasoningHandler._complete = _complete  # type: ignore[method-assign]  # proof harness


class Cpu:
    """Samples the server's process tree (and clio-core) every ``CPU_EVERY_S``."""

    def __init__(self, clio: Clio) -> None:
        self.clio = clio
        self.samples: list[dict[str, Any]] = []
        self._procs: dict[tuple[int, float], psutil.Process] = {}
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _tree(self) -> list[psutil.Process]:
        roots = [self.clio.process.pid if self.clio.process else None, self.clio.core_pid()]
        found: list[psutil.Process] = []
        for pid in roots:
            if not pid:
                continue
            try:
                root = psutil.Process(pid)
                found += [root, *root.children(recursive=True)]
            except psutil.Error:
                continue
        live = []
        for proc in found:
            try:
                key = (proc.pid, proc.create_time())
            except psutil.Error:
                continue
            if key not in self._procs:
                self._procs[key] = proc
                proc.cpu_percent(None)  # primes the delta
            live.append(self._procs[key])
        return live

    def _run(self) -> None:
        while not self._stop.wait(CPU_EVERY_S):
            total, per = 0.0, {}
            for proc in self._tree():
                try:
                    value = proc.cpu_percent(None)
                    per[f"{proc.pid}:{proc.name()}"] = value
                    total += value
                except psutil.Error:
                    continue
            self.samples.append({"at": time.time(), "total": round(total, 1), "per": per})

    def window(self, start: float, end: float) -> dict[str, Any]:
        picked = [s for s in self.samples if start <= s["at"] <= end]
        rows = [s["total"] for s in picked]
        if not rows:
            return {"samples": 0}
        per: dict[str, float] = {}
        for sample in picked:
            for name, value in sample["per"].items():
                per[name] = per.get(name, 0.0) + value
        return {
            "samples": len(rows),
            "mean": round(sum(rows) / len(rows), 1),
            "max": max(rows),
            "per_process_mean": {
                name: round(total / len(rows), 1)
                for name, total in sorted(per.items(), key=lambda kv: -kv[1])
                if total
            },
            "series": rows,
        }

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=10)


def check(proof: Proof, ok: bool, what: str, detail: Any = None) -> None:
    proof.data.setdefault("checks", []).append(
        {"ok": bool(ok), "check": what, "detail": str(detail)[:4000] if detail else None}
    )
    if not ok:
        CHECKS.append(f"{proof.name}: {what}")


def _kid(marker: str, **extra: Any) -> dict[str, Any]:
    return {"system": EXPLORER, "any": marker, **extra}


def _pw(marker: str, **extra: Any) -> dict[str, Any]:
    return {"user": marker, **extra}


def _spawn(marker: str, kids: list[str], **then: Any) -> list[dict[str, Any]]:
    """The parent's first turn: one ``spawn_agent_task`` per kid, then ``then``."""
    found = [
        _call(
            _pw(marker, tool_count=index),
            "spawn_agent_task",
            {"agent": "explore", "task": f"{kid}: check the vault note and report back."},
        )
        for index, kid in enumerate(kids)
    ]
    found.append({"when": _pw(marker, tool_count=len(kids)), "reply": then})
    return found


def _yields(kid: str, delay_s: float = 0.0) -> list[dict[str, Any]]:
    """A refused read, then the assignment is yielded back with a placeholder answer."""
    first = _call(_kid(kid, tool_count=0), "read_file", {"path": f"vault-{kid.lower()}.txt"})
    if delay_s:
        first["reply"]["delay_s"] = delay_s
    return [
        first,
        _call(
            _kid(kid, after_tool="read_file"),
            "submit",
            {"answer": "placeholder", "assignment_disposition": "yield"},
        ),
        {"when": _kid(kid, after_tool="submit"), "reply": {"text": "placeholder"}},
    ]


def _slow(rule: dict[str, Any]) -> dict[str, Any]:
    """The kid's first reply waits until the N parent has gone idle."""
    rule["reply"]["delay_s"] = N_KID_DELAY_S
    return rule


def rules(handles: dict[str, str]) -> list[dict[str, Any]]:
    waits = [f"{{{{tool_json:spawn_agent_task:{i}.task_id}}}}" for i in range(3)]
    found: list[dict[str, Any]] = [
        # A follow-up message to a yielded child is matched first: it finishes.
        {"when": _kid("KID-M3-FINISH"), "reply": {"text": "ANSWER-M3 the vault is sealed."}},
        {"when": _kid("KID-N3-FINISH"), "reply": {"text": "ANSWER-N3 the vault is sealed."}},
        {"when": _kid("KID-M1"), "reply": {"http_error": 400}},
        {"when": _kid("KID-M2"), "reply": {"http_error": 400}},
        *_yields("KID-M3"),
        _slow(_call(_kid("KID-N1", tool_count=0), "read_file", {"path": "vault-kid-n1.txt"})),
        {"when": _kid("KID-N1"), "reply": {"http_error": 400}},
        _slow(_call(_kid("KID-N2", tool_count=0), "read_file", {"path": "vault-kid-n2.txt"})),
        {"when": _kid("KID-N2"), "reply": {"text": ""}},
        *_yields("KID-N3", N3_YIELD_DELAY_S),
        # M: spawn three, one untimed wait on all of them (the agent default), report.
        *_spawn(
            "ALPHA-M",
            ["KID-M1", "KID-M2", "KID-M3"],
            text="",
            calls=[{"name": "wait_tasks", "arguments": {"tasks": waits}}],
        ),
        {"when": _pw("ALPHA-M", since_tool="wait_tasks"), "reply": {"text": "ALPHA-M-SAW"}},
        {"when": _pw("STEER-M"), "reply": {"text": "STEER-M-SAW"}},
        # N: spawn three and end the turn without waiting.
        *_spawn("ALPHA-N", ["KID-N1", "KID-N2", "KID-N3"], text="ALPHA-N-SPAWNED"),
    ]
    if handles.get("N"):
        found += [
            _call(
                _pw("REWAIT-N", since_tool=None),
                "wait_tasks",
                {"tasks": [handles["N1"], handles["N2"], handles["N3"]]},
            ),
            {"when": _pw("REWAIT-N", since_tool="wait_tasks"), "reply": {"text": "REWAIT-N-SAW"}},
        ]
    for case in ("M", "N"):
        child = handles.get(f"{case}3")
        if not child:
            continue
        found += [
            _call(
                _pw(f"BRAVO-{case}", since_tool=None),
                "send_agent_message",
                {"target": child, "message": f"KID-{case}3-FINISH: give your answer now."},
            ),
            _call(
                _pw(f"BRAVO-{case}", since_tool="send_agent_message"),
                "wait_tasks",
                {"tasks": [child], "return_when": "all", "timeout_s": 120},
            ),
            {
                "when": _pw(f"BRAVO-{case}", since_tool="wait_tasks"),
                "reply": {"text": f"BRAVO-{case}-SAW"},
            },
        ]
    return found


def _requests(model: ReasoningModel, marker: str, since: float) -> list[dict[str, Any]]:
    """The parent's model requests after ``since`` with what came after its own message."""
    found = []
    for row in model.requests():
        if row.get("at", 0) <= since or row.get("http_error"):
            continue
        messages = row.get("messages") or []
        if not any(marker in str(m[1]) for m in messages):
            continue
        last = max((i for i, m in enumerate(messages) if marker in str(m[1])), default=0)
        found.append(
            {
                "at": row["at"],
                "rule": row.get("rule"),
                "step": row.get("step"),
                "after_own_message": [list(m) for m in messages[last + 1 :]][-8:],
            }
        )
    return found


def _spawn_receipts(model: ReasoningModel, marker: str) -> dict[str, str]:
    """Kid marker -> task id, from the spawn receipts the parent's model was shown.

    A child that fails before its input commits never records its assignment in its own
    transcript, so the parent's spawn receipt is the one place every child is named.
    """
    found: dict[str, str] = {}
    for row in model.requests():
        if marker not in json.dumps(row.get("messages"), default=str):
            continue
        for role, text in row.get("messages") or []:
            if role != "tool":
                continue
            # The journal keeps each message's first 500 characters; both fields lead it.
            kid = re.search(r'"assignment": "(KID-[MN]\d)\b', str(text))
            task = re.search(r'"task_id": "(task_[0-9a-f]{64})"', str(text))
            if kid and task:
                found[kid.group(1)] = task.group(1)
    return found


def _kids(clio: Clio, model: ReasoningModel, parent: str, marker: str) -> dict[str, Any]:
    """The parent's children by marker, matched to the parent's task rows by task id."""
    rows = {row["task_id"]: row for row in _tasks(clio, parent)}
    return {
        kid: rows[task_id]
        for kid, task_id in _spawn_receipts(model, marker).items()
        if task_id in rows
    }


def _three(clio: Clio, model: ReasoningModel, parent: str, marker: str) -> dict[str, Any] | None:
    found = _kids(clio, model, parent, marker)
    return found if len(found) == 3 else None


def _ended(clio: Clio, handle: str) -> dict[str, Any] | None:
    task = _task(clio, handle)
    return task if task.get("status") in TERMINAL else None


def _submitted(model: ReasoningModel, child_sid: str) -> bool:
    """The kid's model answered with ``submit`` (a yield ends its turn: no request follows).

    The journal keeps 500 characters per field: the kid's call id (``[call:<session>/…``)
    leads its tool result, where its task text may already be cut off.
    """
    return any(
        any(str(c.get("name") or "").endswith("submit") for c in r.get("calls") or [])
        and child_sid in str(r.get("tool_result") or "") + json.dumps(r.get("messages"))
        for r in model.requests()
    )


def _settled(
    clio: Clio, model: ReasoningModel, kids: dict[str, dict[str, Any]], yielded: str
) -> dict[str, Any] | None:
    """Every kid has reached its end state: failed/completed, the yielded one idle."""
    states = {kid: _task(clio, row["task_id"]) for kid, row in kids.items()}
    for kid, task in states.items():
        if kid == yielded:
            if task.get("status") in TERMINAL or task.get("live_state") not in YIELDED:
                return None
            if _status(clio, kids[kid]["child_session_id"]) in BUSY:
                return None
        elif task.get("status") not in TERMINAL:
            return None
    return states


def _settle(
    proof: Proof,
    clio: Clio,
    model: ReasoningModel,
    kids: dict[str, dict[str, Any]],
    yielded: str,
    case: str,
) -> dict[str, Any] | None:
    """Wait for the kids' end states; on timeout record what each kid shows and go on."""
    try:
        return wait_for(
            lambda: _settled(clio, model, kids, yielded),
            180,
            f"the {case} children to fail and yield",
            2,
        )
    except pytest.fail.Exception:
        seen = {
            kid: {
                "task": _task(clio, row["task_id"]),
                "session_status": _status(clio, row["child_session_id"]),
                "submitted": _submitted(model, row["child_session_id"]),
            }
            for kid, row in kids.items()
        }
        proof.data[f"kids_unsettled_{case}"] = seen
        proof.data[f"processes_unsettled_{case}"] = clio.get(
            f"/v1/sessions/{proof.data.get('parent')}/async-processes"
        )
        check(proof, False, f"the {case} children reach their end states", seen)
        return None


def _idle_or_stop(clio: Clio, proof: Proof, parent: str, seconds: float, what: str) -> None:
    """Wait for the parent to go idle; if it never does, record it and stop it as a person."""
    try:
        wait_for(lambda: _status(clio, parent) not in BUSY, seconds, what)
    except pytest.fail.Exception:
        check(proof, False, what, f"still busy after {seconds:.0f} s; the person stopped it")
        with clio.client() as client:
            client.sessions.cancel(parent)
        wait_for(lambda: _status(clio, parent) not in BUSY, 120, f"{what} (after Stop)")


def _observe(clio: Clio, parent: str, seconds: float) -> list[list[Any]]:
    samples = []
    end = time.time() + seconds
    while time.time() < end:
        samples.append([round(time.time(), 1), _status(clio, parent)])
        time.sleep(5)
    return samples


def _case_m(clio: Clio, model: ReasoningModel, cpu: Cpu, handles: dict[str, str]) -> None:
    proof = Proof("case-m-mixed-wait", clio, model)
    try:
        parent = _parent(clio, "Proof 1971 M")
        proof.data["parent"] = parent
        alpha = proof.mark("alpha_sent")
        with clio.client() as client:
            client.messages.post(parent, "ALPHA-M: delegate the vault check to three children.")
        kids = wait_for(lambda: _three(clio, model, parent, "ALPHA-M"), 120, "three M children", 2)
        proof.data["kids"] = kids
        handles.update(M3=kids["KID-M3"]["task_id"], M=parent)
        proof.data["kids_settled"] = _settle(proof, clio, model, kids, "KID-M3", "M")
        settled = proof.mark("kids_settled")
        proof.data["parent_status_samples"] = _observe(clio, parent, OBSERVE_S)
        end = proof.mark("window_end")
        proof.data["cpu_window"] = cpu.window(settled, end)
        proof.data["parent_requests_in_window"] = _requests(model, "ALPHA-M", settled)
        proof.data["parent_tools_after_window"] = _tool_parts(clio, parent)
        proof.data["parent_texts_after_window"] = _texts(clio, parent)
        hung = _status(clio, parent) in BUSY
        proof.data["hung_after_window"] = hung
        proof.data["parent_requests_since_alpha"] = [
            {"at_s": round(r["at"] - alpha, 1), "rule": r["rule"]}
            for r in _requests(model, "ALPHA-M", alpha)
        ]
        returned_at = next(
            (at for at, status in proof.data["parent_status_samples"] if status not in BUSY), None
        )
        proof.data["parent_idle_after_kids_s"] = (
            round(returned_at - settled, 1) if returned_at else None
        )
        check(proof, not hung, "the untimed wait returns without a steer", hung)
        if hung:
            steered = proof.mark("person_steered")
            with clio.client() as client:
                client.messages.post(
                    parent, "STEER-M: what happened to the children?", delivery="steer"
                )
            _idle_or_stop(clio, proof, parent, 240, "the steered M parent goes idle")
            proof.mark("parent_idle_after_steer")
            proof.data["parent_requests_after_steer"] = _requests(model, "ALPHA-M", steered)
            proof.data["parent_tools_after_steer"] = _tool_parts(clio, parent)
            proof.data["parent_texts_after_steer"] = _texts(clio, parent)
        waits = _results(_tool_parts(clio, parent), "wait_tasks")
        final = waits[-1] if waits else ""
        proof.data["wait_result"] = final
        check(
            proof,
            final.count(FAILURE) >= 2 or final.count('"failed"') >= 2,
            "the wait reports both failures with their reason",
            final,
        )
        check(
            proof,
            '"waiting": "awaiting_input"' in final and "placeholder" in final,
            "the wait marks the yielded child waiting with its report",
            final,
        )
        check(proof, '"outcome": "denied"' in final, "the wait names the refused read", final)
        check(proof, '"timed_out": true' not in final, "the wait did not time out", final)
        calls = proof.data["parent_requests_in_window"]
        check(proof, len(calls) <= 1, "one parent model call after the children settle", calls)
        if not hung:
            time.sleep(15)
            idle_at = proof.mark("quiet_check")
            later = _requests(model, "ALPHA-M", idle_at - 15)
            proof.data["parent_requests_after_report"] = later
            check(proof, not later, "no further wakes after the report", later)
    finally:
        proof.save()


def _case_n(clio: Clio, model: ReasoningModel, cpu: Cpu, handles: dict[str, str]) -> None:
    proof = Proof("case-n-idle-parent", clio, model)
    try:
        parent = _parent(clio, "Proof 1971 N")
        proof.data["parent"] = parent
        with clio.client() as client:
            client.messages.post(parent, "ALPHA-N: delegate the vault check to three children.")
        kids = wait_for(lambda: _three(clio, model, parent, "ALPHA-N"), 120, "three N children", 2)
        proof.data["kids"] = kids
        handles.update(
            N=parent,
            N1=kids["KID-N1"]["task_id"],
            N2=kids["KID-N2"]["task_id"],
            N3=kids["KID-N3"]["task_id"],
        )
        wait_for(lambda: _status(clio, parent) not in BUSY, 300, "the N parent's spawn turn")
        spawned = proof.mark("parent_idle_after_spawn")
        proof.data["kids_settled"] = _settle(proof, clio, model, kids, "KID-N3", "N")
        settled = proof.mark("kids_settled")
        proof.data["parent_status_samples"] = _observe(clio, parent, OBSERVE_S)
        _idle_or_stop(clio, proof, parent, 240, "the woken N parent goes idle")
        end = proof.mark("window_end")
        proof.data["cpu_window"] = cpu.window(settled, end)
        wakes = _requests(model, "ALPHA-N", spawned)
        proof.data["parent_wakes"] = wakes
        proof.data["parent_texts"] = _texts(clio, parent)
        told = json.dumps(wakes)
        settled_rows = proof.data["kids_settled"] or {
            kid: _task(clio, row["task_id"]) for kid, row in kids.items()
        }
        n1, n2, n3 = (settled_rows[k] for k in ("KID-N1", "KID-N2", "KID-N3"))
        ended_at = {
            kid: datetime.fromisoformat(row["updated_at"]).timestamp()
            for kid, row in settled_rows.items()
            if row.get("updated_at")
        }
        proof.data["kid_ended_after_idle_s"] = {
            kid: round(at - spawned, 1) for kid, at in ended_at.items()
        }
        check(
            proof,
            len(ended_at) == 3 and min(ended_at.values()) > spawned,
            "every N child ended after its parent went idle",
            proof.data["kid_ended_after_idle_s"],
        )
        proof.data["empty_vs_yield"] = {
            "KID-N2": {k: n2.get(k) for k in ("status", "live_state", "error_reason")},
            "KID-N3": {k: n3.get(k) for k in ("status", "live_state", "error_reason")},
        }
        check(proof, n1.get("status") == "failed", "N1 failed", n1)
        check(proof, n2.get("status") == "completed", "N2 completed (empty)", n2)
        check(proof, n3.get("status") not in TERMINAL, "N3 yielded, still open", n3)
        for kid, row in (("KID-N1", n1), ("KID-N2", n2), ("KID-N3", n3)):
            check(
                proof,
                row["task_id"] in told or kid in told,
                f"the idle parent was told about {kid}",
                None,
            )
        check(proof, len(wakes) <= 3, "at most one wake per child", len(wakes))

        handles["N"] = parent
        model.play(rules(handles), default={"text": "Done."})
        rewait = proof.mark("rewait_sent")
        with clio.client() as client:
            client.messages.post(parent, "REWAIT-N: wait for all three children.")
        proof.data["rewait_status_samples"] = _observe(clio, parent, 60)
        hung = _status(clio, parent) in BUSY
        # The yield was already reported; an explicit untimed re-wait on it stays open
        # until input arrives (d2f1407e3). Recorded, and ended by the person's Stop.
        proof.data["rewait_hung"] = hung
        proof.data["cpu_rewait"] = cpu.window(rewait, time.time())
        if hung:
            proof.mark("person_stopped_parent")
            with clio.client() as client:
                client.sessions.cancel(parent)
            wait_for(lambda: _status(clio, parent) not in BUSY, 120, "the stopped N parent")
            check(proof, True, "the person's Stop ends the explicit re-wait")
        waits = _results(_tool_parts(clio, parent), "wait_tasks")
        proof.data["rewait_result"] = waits[-1] if waits else ""
        if hung:
            # The person's Stop on the parent also stops its open children.
            check(
                proof,
                n3["task_id"] in (waits[-1] if waits else "")
                and '"unfinished": []' in (waits[-1] if waits else ""),
                "the stopped re-wait accounts for N3",
                proof.data["rewait_result"],
            )
        else:
            check(
                proof,
                '"waiting": "awaiting_input"' in (waits[-1] if waits else ""),
                "the re-wait marks N3 waiting",
                proof.data["rewait_result"],
            )
    finally:
        proof.save()


def _case_r(clio: Clio, model: ReasoningModel, cpu: Cpu, handles: dict[str, str]) -> None:
    proof = Proof("case-r-restart-receipt", clio, model)
    try:
        proof.data["handles"] = dict(handles)
        n3 = _task(clio, handles["N3"])
        child_n = n3["child_session_id"]
        child_m = _task(clio, handles["M3"]).get("child_session_id")
        proof.data.update(child_m=child_m, child_n=child_n)
        with clio.client() as client:
            client.sessions.cancel(child_n, children="stop")
        proof.mark("person_stopped_n3")
        time.sleep(5)
        clio.stop()
        restarted = proof.mark("stopped")
        clio.start()
        proof.mark("restarted")
        proof.data["after_restart"] = {
            "M3": _task(clio, handles["M3"]),
            "N3": _task(clio, handles["N3"]),
        }
        model.play(rules(handles), default={"text": "Done."})
        for case, child in (("M", child_m), ("N", child_n)):
            parent = handles[case]
            asked = proof.mark(f"bravo_{case}_sent")
            with clio.client() as client:
                client.messages.post(parent, f"BRAVO-{case}: ask the child to finish and wait.")
            wait_for(
                lambda p=parent, c=case: any(f"BRAVO-{c}-SAW" in t for t in _texts(clio, p))
                and _status(clio, p) not in BUSY,
                300,
                f"the {case} follow-up turn",
            )
            parts = _tool_parts(clio, parent)
            sends = _results(parts, "send_agent_message")
            waits = _results(parts, "wait_tasks")
            proof.data[f"{case}_send"] = sends[-1] if sends else ""
            proof.data[f"{case}_wait"] = waits[-1] if waits else ""
            proof.data[f"{case}_child_texts"] = _texts(clio, child)
            proof.data[f"{case}_child_requests"] = [
                r["at"]
                for r in model.requests()
                if r.get("at", 0) > asked and f"KID-{case}3-FINISH" in json.dumps(r.get("messages"))
            ]
        answered = any("ANSWER-M3" in t for t in proof.data["M_child_texts"])
        check(
            proof,
            '"delivery": "eligible"' in proof.data["M_send"],
            "M receipt eligible",
            proof.data["M_send"],
        )
        check(
            proof,
            answered and "ANSWER-M3" in proof.data["M_wait"],
            "the eligible message was delivered after the restart",
            proof.data["M_wait"],
        )
        check(
            proof,
            '"delivery": "held"' in proof.data["N_send"],
            "N receipt held",
            proof.data["N_send"],
        )
        check(
            proof,
            not proof.data["N_child_requests"],
            "the held message did not run N3",
            proof.data["N_child_requests"],
        )
        resumed = proof.mark("person_resumed_n3")
        # The person's Stop of the N re-wait cancels N3 with its parent; a cancelled
        # assignment cannot be resumed, so the receipt names the person's message instead.
        n3_ended = proof.data["after_restart"]["N3"].get("status") in TERMINAL
        check(
            proof,
            ("resume it" not in proof.data["N_send"]) == n3_ended,
            "the held receipt names a release the person can use",
            {"n3_ended": n3_ended, "receipt": proof.data["N_send"]},
        )
        if n3_ended:
            with clio.client() as client:
                client.messages.post(child_n, "Please continue and give your answer.")
        else:
            proof.data["resume"] = clio.post(
                f"/v1/sessions/{child_n}/agent-controls/{handles['N3']}/resume"
            )
        proof.data["n3_after_release"] = wait_for(
            lambda: (
                any("ANSWER-N3" in t for t in _texts(clio, child_n))
                and _status(clio, child_n) not in BUSY
            )
            or None,
            300,
            "the released N3 to answer",
        )
        proof.data["N_child_texts_after_resume"] = _texts(clio, child_n)
        check(
            proof,
            any("ANSWER-N3" in t for t in proof.data["N_child_texts_after_resume"]),
            "the held message ran once the person released N3",
            None,
        )
        proof.data["cpu_after_restart"] = cpu.window(restarted, time.time())
        proof.data["resumed_at"] = resumed
    finally:
        proof.save()


# Boots one real server (clio-core included), restarts it once, and runs three cases with
# bounded 60-90 s observation windows; each explore child probes its model once (~70 s).
@pytest.mark.timeout(3000)
def test_mixed_wait_1971(own_clio: Callable[..., Clio]) -> None:
    clio = own_clio(
        "mixed",
        extra_env={
            "CLIO_LM_PROVIDER": "vllm",
            "CLIO_LM_MODEL": MODEL,
            "CLIO_TOOLS_DEFERRAL": "0",
        },
    )
    clio.model.close()
    clio.model = ReasoningModel()
    model = clio.model
    clio.extra_env["CLIO_LM_API_BASE"] = model.base_url
    handles: dict[str, str] = {}
    model.play(rules(handles), default={"text": "Done."})
    clio.start()
    for kid in ("kid-m3", "kid-n2", "kid-n3"):
        (clio.workspace / f"vault-{kid}.txt").write_text("sealed\n", encoding="utf-8")
    httpx.post(
        clio.url + "/v1/policies",
        json=VAULT_RULE,
        headers={"Authorization": f"Bearer {clio.token}"},
        timeout=30,
    ).raise_for_status()
    cpu = Cpu(clio)
    baseline = Proof("case-0-idle-baseline", clio, model)
    try:
        # Startup jobs (sandbox setup, document runtime warm-up) finish in the first minute;
        # the idle baseline is measured after them so it compares like with like.
        time.sleep(60)
        start = baseline.mark("idle_start")
        time.sleep(30)
        baseline.data["cpu_idle"] = cpu.window(start, baseline.mark("idle_end"))
        baseline.save()
        _case_m(clio, model, cpu, handles)
        _case_n(clio, model, cpu, handles)
        _case_r(clio, model, cpu, handles)
    finally:
        baseline.data["cpu_samples"] = cpu.samples
        baseline.data["failed_checks"] = CHECKS
        cpu.close()
        baseline.save()
    assert not CHECKS, CHECKS
