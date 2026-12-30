"""The flow of the crystals plugin. It runs in the server, so its file holds nothing else."""

from clio import Flow


class SecondLook(Flow):
    """Has a reader check a structure before the person sees it."""

    id = "second-look"
    shape = "sequence(read, check)"

    async def forward(self, task, ctx):
        """Reads the structure, then has it checked."""
        return await ctx.call("reader", await ctx.call("self", task))
