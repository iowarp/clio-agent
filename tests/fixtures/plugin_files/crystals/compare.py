"""A flow, in a module of its own because the server runs it."""

from clio import Flow


class Compare(Flow):
    """Compares two structures."""

    id = "compare-structures"
    shape = "sequence(read, compare)"

    async def forward(self, task, ctx):
        """Asks the reader twice."""
        return await ctx.gather([ctx.call("reader", task), ctx.call("reader", task)])
