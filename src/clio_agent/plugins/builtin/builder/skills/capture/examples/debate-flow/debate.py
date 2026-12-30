"""Two sides argue a question in rounds; a judge decides."""

import itertools

from clio import Flow


class Debate(Flow):
    id = "debate"
    description = (
        "Sides argue a question in rounds; a judge decides or asks for another round. "
        "Options: sides (labels, or {label, agent}), judge (agent), max_rounds."
    )
    shape = """railroad-beta
debate = sequence(oneOrMore(choice(terminal("side 1"), terminal("side 2"))), terminal("judge"));"""
    sides = ("for", "against")
    judge = "self"
    max_rounds = None  # open: the judge decides when it is done

    async def forward(self, task, ctx):
        sides = [s if isinstance(s, dict) else {"label": s, "agent": "self"} for s in self.sides]
        said = {s["label"]: [] for s in sides}
        verdict = None
        rounds = range(1, self.max_rounds + 1) if self.max_rounds else itertools.count(1)
        for round_ in rounds:
            heard = "\n\n".join(f"[{k}] {v[-1]}" for k, v in said.items() if v)
            calls = [
                ctx.call(s["agent"], f"{task}\n\nArgue: {s['label']}. Round {round_}.\n\n{heard}")
                for s in sides
            ]
            for side, result in zip(sides, await ctx.gather(calls), strict=True):
                said[side["label"]].append(result.answer)
            transcript = "\n\n".join(
                f"[{k}, round {i + 1}] {a}" for k, v in said.items() for i, a in enumerate(v)
            )
            verdict = await ctx.call(
                self.judge,
                f"{task}\n\nJudge this debate. Start your answer with DECIDED or UNDECIDED."
                f"\n\n{transcript}",
            )
            if not verdict.answer.lstrip().upper().startswith("UNDECIDED"):
                break
        return {"answer": verdict.answer}
