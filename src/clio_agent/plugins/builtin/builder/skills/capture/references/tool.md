# Tool

The same computation the agent wrote in `run_python` more than once, or something a view needs
done. Load `examples/beam_profile.py`; for one that keeps something, `examples/notes-tab/plugin.py`.

```text
@tool(read_only=True, title="Measure a beam profile")
def beam_profile_fwhm(positions: list[float], intensities: list[float]) -> dict:
    """What it does and when to use it, in plain words. The agent reads this."""
```

- The arguments, their types and defaults are the tool's parameters.
- `read_only=True` when it only reads: it then runs without asking. `permission=Action.allow`
  lets one that changes something run without asking; keep it for tools that touch nothing but
  the plugin's own records. A tool that writes files says `read_only=False`. The card shows each.
- It returns plain data. A wrong input raises an exception that says what is wrong.
- `async def` with `host: PluginHost` when it uses CLIO (`references/plugin-file.md`).
- `subject="path"` names the parameter whose value follows the title in the conversation.
- `timeout=` is the most seconds of a call. `replaces=workspace.tools.fs_read_file` has it run in
  that tool's place, and needs `requires = [workspace]` on the class;
  `await host.tools.original(arguments)` calls the one it replaced.
- Name it for the field (`beam_profile`, not `plot`): two tools of one name do not fit one agent.

When scripts call it inside larger ones, a script binding fits better (`kernel_bindings` in a
`plugin.json` beside `plugin.py`, see the Plugin reference in the docs). Never write an MCP
server for what a function does.
