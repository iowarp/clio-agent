# Nine pi extensions as CLIO plugin files

Each file ports one example extension of [pi](https://github.com/badlogic/pi-mono) at commit
`5af5d4a` (`packages/coding-agent/examples/extensions`), in the form of a single
[plugin file](https://clio.iowarp.ai/docs/plugins/write-a-file/). The header of each links to its
source. [Coming from pi](https://clio.iowarp.ai/docs/plugins/coming-from-pi/) says what maps to what
and what works differently.

| File | pi extension | What it does |
| --- | --- | --- |
| `permission_gate.py` | `permission-gate` | Asks before `rm -rf`, `sudo` and `chmod 777`; refuses them in a script's run |
| `protected_paths.py` | `protected-paths` | Refuses to write `.env`, `.git/` and `node_modules/` |
| `tool_override.py` | `tool-override` | Reads files in the place of CLIO's tool: refuses secrets, and keeps a log for `/read-log` |
| `input_transform.py` | `input-transform` | `?quick` for a brief answer; `ping` and `time` answered without a model |
| `plan_mode.py` | `plan-mode` | `/plan`: explore without changes, write a plan, carry it out and count its steps |
| `custom_compaction.py` | `custom-compaction` | Writes the summary of a compaction with a model of its own |
| `trigger_compact.py` | `trigger-compact` | Compacts at a size of your own, and on `/trigger-compact` |
| `jev_router.py` | `jev-router` | Plans on a strong model, and goes to a cheaper one after the first edit |
| `git_checkpoint.py` | `git-checkpoint` | Offers the files as they were when you fork or rewind |

Check one, which runs nothing of it:

```bash
clio-agent plugin check examples/pi-ports/plan_mode.py
```

To use one, copy it into `my-plugins/` of CLIO's configuration folder and accept its card in a
conversation. The settings of `jev_router.py` name OpenAI Codex models; change them on the plugin's
page to models you have.

`e2e/test_pi_ports.py` runs all nine on one server with a scripted model. That shows the mechanism.
The runs with a real model, beside the same prompt in pi, are described in
`docs/design/sdk/plugin-platform/briefs/pi-ports-live.md`.
