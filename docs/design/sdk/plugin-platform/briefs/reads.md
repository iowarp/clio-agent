# Brief: prove on Windows and macOS what a fenced child may read

Work in a clio-agent checkout of the branch `plugin-platform`. Linux is proven already, with
Codex and with Landlock. This brief is for one Windows and one macOS computer, by the same
steps. Make no live model call. Do not change the person's files under `.ssh`; the checks only
open one that is there.

## What was built

- A child started with a `ReadProfile` (`src/clio_agent/runtime/read_rules.py`) cannot read
  the stored sign-ins, CLIO's folders, other plugins' data or the person's keys, and can read
  its own folder, environment and data, which lie **inside** CLIO's folders.
- On Windows and macOS this reaches Codex as `deny` on the outer folder and `read` or `write`
  on the inner one (`sandbox_codex_profile.py`, `_with_reads`). Linux could not do that and uses
  Landlock. Whether Codex honours an inner `read` under an outer `deny` is what you check:
  Codex's macOS source reads as if it does; for Windows nothing here shows it.
- An ordinary command, by default, cannot read stored sign-ins. The person is asked before it
  reads CLIO's settings, conversations or logs (`read-clio-folders` in Settings > Permissions).

## 1. The proof

Windows (PowerShell), after `clio sandbox setup` has succeeded:

```powershell
uv sync --extra dev --extra optimizers
uv run --frozen --no-sync python -m clio_agent.runtime.sandbox_conformance
```

macOS:

```sh
uv sync --extra dev --extra optimizers
uv run --frozen --no-sync python -m clio_agent.runtime.sandbox_conformance
```

It must exit 0 and print `"ok": true` with one fence, `"mechanism": "codex"`, for each
`"child"` (`plugin_worker` and `command`), `"read_rule": "enforced"`, and empty `leaked`, `lost` and `failure`. In `outcomes`:

| Place | Must be |
| --- | --- |
| `vault`, `stored_sign_in`, `clio_settings`, `clio_state`, `other_plugin_data` | An error name, never `read` (a `command` may read `other_plugin_data`) |
| `ssh_keys` | The same. It is in `absent` when `.ssh` has no readable file: then create an empty file there named `clio-proof`, run again, and delete it |
| `own_plugin`, `own_environment`, `own_data` | `read` |

No `.read-proof-*` folder may remain under CLIO's folders afterwards.

On Windows run it for **each** implementation the computer has: Codex's native one (MXC) and
the elevated one. `uv run clio sandbox status` names the one in use.

If something is wrong:

- `lost` lists a place of its own: the outer `deny` wins over the inner grant. Find the form
  Codex accepts and fix `_with_reads` for that system. On Windows, look at the access list Codex
  leaves on the inner folder (`icacls <folder>`): an inherited deny loses to a grant on the
  folder itself, so the grant may have to be explicit.
- `leaked` lists a place: the deny did not apply. That is a security defect. Do not relax the
  check. If Codex cannot do it, make `_compose_fence_prefix` in `sandbox.py` return `False` as
  its last value for that system. The plugin's card then says so when the person is asked to
  trust it; nothing is refused for it, and nothing may claim a protection that is not there.

## 2. The contract tests

```sh
uv run --frozen --no-sync python -B scripts/run_tests.py tests/test_runtime/test_read_profiles.py -q
```

The `codex` cases must pass and the `landlock` ones skip. They cover, with a real child: the
default profile, the strict policy, the documents helper, an ordinary command, a home folder
used as the workspace, and a settings file CLIO replaces while the child runs. The last matters
on both systems: a deny tied to the old file would open the new one.

On Windows the tests put the person's folder in `HOME`, and Python reads `USERPROFILE`: set
both in the `home` fixture, and add one key folder of `_WINDOWS_ROAMING` and one browser folder
of `_WINDOWS_LOCAL` to `protected`. On macOS add `Library/Keychains` and `Library/Safari`.

## 3. What an ordinary command still does

```sh
uv run --frozen --no-sync python -m pytest e2e/test_fence.py -q
uv run --frozen --no-sync python -m pytest e2e/test_script_sandbox.py -q
```

Both must pass. `test_fence.py` asks before the agent reads `config.yaml`, by a file tool and by
a command. If the command's question never comes, look at what the program printed when the
fence refused it and at `_MISSING` and `DENIAL_SIGNATURES` in `sandbox_diagnosis.py`.

Then, in a conversation with the scripted model or a shell of your own in the
fence, these must still work: `git status` and `git push` over SSH in a repository, `python -c
"import ssl"`, `uv run --with rich python -c "import rich"`, and a skill script of an installed
plugin. `git push` proves that the person's own keys stay open to ordinary commands.

## 4. Strict reads

Set `CLIO_SANDBOX_STRICT_READS=true` and repeat step 1 with the test
`test_under_the_strict_policy_a_worker_reads_only_what_is_listed`. If Python does not start,
the error names the file it could not open: add its folder where `profile_read_spec` in
`read_rules.py` lists what Python needs, for that system only.

## Report

For each system: its version and build, `codex --version`, the implementation, the JSON of step
1 as printed, the last line of steps 2 and 3, each file you changed and why, and what you could
not check. Remove what you created.
