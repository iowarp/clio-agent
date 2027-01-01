# What the other systems have to prove

`plugin-platform` was built and run on Linux. It merges to `develop` only after the checks of these three prompts
have been run and what they find is settled. Each is pasted whole to an agent on that computer and stands alone.

| Prompt | For |
| --- | --- |
| [verify-on-windows.md](../verify-on-windows.md) | Windows 11 x64 |
| [verify-on-macos.md](../verify-on-macos.md) | An Apple Silicon Mac with macOS 15 or later |
| [verify-on-a-phone.md](../verify-on-a-phone.md) | A phone and a second computer, with an agent on the first |

[verified-here.md](../verified-here.md) says what CI and the Linux machine have shown already, which the prompts leave out.

In this folder are two briefs for something else:

| Brief | For |
| --- | --- |
| [voice-demo.md](voice-demo.md) | Recording a demonstration. It proves nothing |
| [pi-ports-live.md](pi-ports-live.md) | The nine ports of pi extensions beside the originals, with a real model. It spends money |

## Adding a browser engine to the proven ones

CLIO calls a page `contained` only on the engines listed in `PROVEN` (`src/clio_agent/gact/views/containment.py`). A row
is added only with a passing run:

1. Run the hostile page in that engine: S5 of the Windows and Mac prompts, S1 of the phone prompt.
   `web/e2e/view-containment-by-hand.mjs` in gact-tui serves it where no driver reaches the engine.
2. The run passes when `missing`, `requests` and `connections` are empty and `local` is true, and the same run with
   `--without-policy` has many `requests`. Names in `connections` mean `requests_only`: no row is added.
3. Add the engine's name with the version that ran, and keep the JSON with the change.
