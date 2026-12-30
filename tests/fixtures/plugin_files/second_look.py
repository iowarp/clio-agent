"""A plugin with a flow, which a server runs and any process can read."""

from clio import Flow, Plugin


class SecondLook(Flow):
    """Has a reviewer check an answer before the person reads it."""

    id = "second-look"
    reviewer = "reviewer"
    max_model_calls = 4

    async def forward(self, task, ctx):
        """Asks, has the answer checked, and returns both."""

        answer = await ctx.call("self", task)
        return await ctx.call(self.reviewer, {"question": task, "answer": answer})


assert SecondLook.checked_options({"reviewer": "critic"}) == {"reviewer": "critic"}


class Reviewing(Plugin):
    """Checks an answer before the person reads it."""

    id = "reviewing"
    flows = [SecondLook]
