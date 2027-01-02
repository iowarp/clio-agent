"""One run: a fresh working folder, the arm's tools, the model's turns, the check, one JSON line."""

from __future__ import annotations

import base64
import json
import shutil
import time
from collections.abc import Callable
from pathlib import Path

import jsonschema

from . import render
from .checks import check
from .sandbox import ROOT, Engine, shell
from .tasks import FILES, TASKS, Task, system_prompt

RESULTS = ROOT / "results"
MAX_TURNS = 40

RUN = {
    "name": "run",
    "description": "Runs a shell command in the working folder and returns what it prints. At most 60 seconds; long output is cut in the middle.",
    "input_schema": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"], "additionalProperties": False},
}


def look_tool(format: str) -> dict:
    unit = {"docx": "pages", "pptx": "slides", "xlsx": "printed pages"}[format]
    properties = {
        "first": {"type": "integer", "minimum": 1, "description": "From 1; by default 1"},
        "last": {"type": "integer", "minimum": 1, "description": "By default only the first; at most three at once"},
    }
    if format == "xlsx":
        properties["sheet"] = {"type": "string", "description": "Count the pages of this sheet only"}
    return {
        "name": "look",
        "description": f"Shows {unit} of the file as it is now, as pictures." + (" A sheet is shown as it prints: only its print area." if format == "xlsx" else ""),
        "input_schema": {"type": "object", "properties": properties, "additionalProperties": False},
    }


class Tools:
    """The tools of one arm on one working folder."""

    def __init__(self, arm: str, task: Task, work: Path) -> None:
        self.arm, self.task, self.work = arm, task, work
        self.engine = None if arm == "B" else Engine(work, task.format)
        own = [RUN] if arm == "B" else self.engine.ask("tools", arm=arm)["tools"]
        self.definitions = [*own, look_tool(task.format)]
        self.schemas = {t["name"]: jsonschema.Draft202012Validator(t["input_schema"]) for t in self.definitions}
        #: Edits inside a call that were refused while others were done (arm C, Word and PowerPoint).
        self.refused_edits = 0

    def call(self, name: str, arguments: dict) -> dict:
        """{"text" or "error", "images"?}: what the model gets back."""
        if name not in self.schemas:
            return {"error": f"There is no tool {name}."}
        # With eager input streaming the API does not check the input; the client does.
        problem = next(self.schemas[name].iter_errors(arguments), None)
        if problem:
            return {"error": f"Invalid input at {'/'.join(map(str, problem.absolute_path)) or 'the top'}: {problem.message[:500]}"}
        if name == "look":
            return render.look(self.work / self.task.file, arguments)
        if name == "run":
            return shell(self.work, arguments["command"])
        assert self.engine
        if self.arm == "A":
            return self.engine.ask("project", name=name, input=arguments)
        answer = self.engine.ask("edit" if name.endswith("_edit") else name, input=arguments)
        self.refused_edits += answer.get("refused") or 0
        return answer

    def close(self) -> None:
        if self.engine:
            self.engine.close()


def content(answer: dict) -> list[dict]:
    blocks = [{"type": "text", "text": answer.get("error") or answer.get("text") or "Done."}]
    for data in answer.get("images", []):
        blocks.append({"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": base64.b64encode(data).decode()}})
    return blocks


def run(arm: str, number: int, model: str, repeat: int, make: Callable, effort: str) -> dict:
    """Runs one task once. `make(system, tools, task, arm)` gives the model: a real one, or the fake."""
    task = TASKS[number]
    name = f"{model}/{arm}{number:02d}-{repeat}"
    folder = RESULTS / "runs" / name
    shutil.rmtree(folder, ignore_errors=True)
    work = folder / "work"
    work.mkdir(parents=True)
    for file in (task.file, *task.extra):
        shutil.copy(FILES / file, work / file)
    tools = Tools(arm, task, work)
    system = system_prompt(task, arm)
    chat = make(system, tools.definitions, task, arm)
    messages: list[dict] = [{"role": "user", "content": task.ask}]
    usage = {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
    turns = calls = failed = 0
    seconds = {"model": 0.0, "tools": 0.0}
    tool_counts: dict[str, int] = {}
    ended, final = "turn limit", ""
    started = time.monotonic()
    log = open(folder / "transcript.jsonl", "w")  # noqa: SIM115

    def note(**entry: object) -> None:
        log.write(json.dumps(entry, ensure_ascii=False) + "\n")
        log.flush()

    note(system=system, ask=task.ask, tools=[t["name"] for t in tools.definitions])
    try:
        while turns < MAX_TURNS:
            begun = time.monotonic()
            reply = chat.turn(messages)
            seconds["model"] += time.monotonic() - begun
            turns += 1
            for key in usage:
                usage[key] += reply["usage"].get(key) or 0
            messages.append({"role": "assistant", "content": reply["content"]})
            final = reply["text"] or final
            note(turn=turns, text=reply["text"], calls=reply["calls"], stop=reply["stop"], usage=reply["usage"], seconds=round(time.monotonic() - begun, 2))
            if reply["stop"] != "tool_use":
                # A refusal or a cut answer can leave calls that must not run.
                ended = "finished" if reply["stop"] == "end_turn" else reply["stop"]
                break
            results = []
            for call in reply["calls"]:
                begun = time.monotonic()
                answer = tools.call(call["name"], call["input"])
                took = time.monotonic() - begun
                seconds["tools"] += took
                calls += 1
                tool_counts[call["name"]] = tool_counts.get(call["name"], 0) + 1
                failed += "error" in answer
                note(tool=call["name"], error="error" in answer, answer=(answer.get("error") or answer.get("text") or "")[:4000], images=len(answer.get("images", [])), seconds=round(took, 2))
                results.append({"type": "tool_result", "tool_use_id": call["id"], "content": content(answer), **({"is_error": True} if "error" in answer else {})})
            messages.append({"role": "user", "content": results})
            chat.saw(results)
    finally:
        log.close()
        tools.close()
    wall = time.monotonic() - started
    sheet = RESULTS / "sheets" / f"{name.replace('/', '-')}.png"
    verdict = check(task, work, sheet, f"{name}: task {number}, {task.kind}, {task.file}")
    return {
        "model": model, "arm": arm, "task": number, "repeat": repeat, "format": task.format, "kind": task.kind, "effort": effort,
        "passed": verdict.pop("passed"), "ended": ended, "items": verdict.pop("items"),
        "turns": turns, "tool_calls": calls, "failed_calls": failed, "refused_edits": tools.refused_edits, "tools_used": tool_counts,
        **usage, "tool_definition_tokens": chat.definition_tokens(), "tool_definition_characters": len(json.dumps(tools.definitions, ensure_ascii=False, separators=(",", ":"))),
        "seconds": round(wall, 1), "model_seconds": round(seconds["model"], 1), "tool_seconds": round(seconds["tools"], 1),
        **verdict, "answer": final[:600], "sheet": str(sheet.relative_to(ROOT)), "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }  # fmt: skip


def record(result: dict) -> Path:
    RESULTS.mkdir(exist_ok=True)
    file = RESULTS / f"{result['model']}.jsonl"
    with open(file, "a") as out:
        out.write(json.dumps(result, ensure_ascii=False) + "\n")
    return file
