# Command

A way for the person to start something by typing `/check-run run42.h5`. Load
`examples/lab-checks/plugin.py`.

```text
@command("check-run", title="Check a run", arguments="<run file>")
async def check_run(args: str, host: PluginHost):
    """What it does, in the list of commands."""
    return command.prompt(f"Load the check-a-run skill and check {args}.")
```

`args` is what was typed after the name. It returns one of these, or `None` when there is nothing
to say:

<!-- hooks: commands -->

- `command.prompt(text)`: Start a turn with `text`.
- `command.note(text)`: Show `text` in the conversation.
- `command.draft(text)`: Put `text` in the message box, for the person to send.

<!-- /hooks -->

Keep the text of a prompt short and name the skill or flow that does the work, so the procedure is
in one place. The agent does not read a note.

A command that is only a text for the agent can be `commands/check-run.md` beside `plugin.py`:
frontmatter with `description` and `argument-hint`, then the message, with `$ARGUMENTS`, `$1`.
Two plugins with one command name are told apart as `/<plugin>:<name>`.
