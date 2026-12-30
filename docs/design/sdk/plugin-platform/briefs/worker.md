# Brief: prove on Windows and macOS that a plugin's code stays in its own process

Work in a clio-agent checkout of the branch `plugin-platform`. Linux is proven, with Codex and
with Landlock. This brief is for one Windows and one macOS computer. Make no live model call:
the tests bring a scripted model. Do [the brief on reads](reads.md) first, because this one
rests on it.

## What was built

- The code of every plugin but CLIO's own runs in a process of its own: one for each plugin,
  version and conversation, and a second for code that only reads
  (`src/clio_agent/hooks/_workers.py`). `worker_main.py` is what runs there.
- The process has the plugin's environment, no credential, and the fence of
  `plugin_host/_fence.py`: it writes the conversation's folders and the plugin's two, reads
  nothing protected, and reaches the hosts its plugin declared or the person approved.
- Its end is `TaskProcessTree` (`runtime/task_process_tree.py`): a process group on macOS, a Job
  Object on Windows. The process also ends itself when its standard input ends, which is how it
  learns that the server was killed.
- `can_confine()` (`plugins/own_access.py`) says whether this computer holds such a process to
  what the plugin's card says. Where it does not, the person is asked.

## 1. The tests

```sh
uv sync --extra dev --extra optimizers
uv run --frozen --no-sync python -B scripts/run_tests.py tests/test_gact/test_plugin_worker.py -q
uv run --frozen --no-sync python -m pytest e2e/test_plugin_worker.py -q
```

Both must pass; the `landlock` cases skip. On Windows set both `HOME` and `USERPROFILE` in the
`world` fixture, and run the file once for each implementation the computer has
(`uv run clio sandbox status` names the one in use).

| Test | If it fails |
| --- | --- |
| `test_a_process_reads_writes_and_sees_only_what_the_card_says` | A place that is read is a security defect: see the brief on reads. Do not relax the test. If the fence cannot do it, `can_confine()` must answer false there, and the person is asked |
| `test_a_host_nobody_declared_is_closed_until_the_person_opens_it` | If the connection never reaches CLIO's proxy, look at `sandbox_net.open_child_egress` for that system. The part about `localhost` has a way of its own on Linux (`fence_forward.py`); on the others the proxy is asked |
| `test_a_process_is_kept_for_its_conversation_and_ends_with_the_plugin` | |
| `test_a_call_that_does_not_end_is_ended_with_its_process` | See step 2 |
| `test_a_hook_that_fails_in_its_process_is_a_typed_failure` | On Windows `os.kill(pid, SIGKILL)` is `TerminateProcess`; the failure must still be `hook_worker_died` |

`test_what_a_killed_server_left_is_ended` skips on Windows, where the server's own Job Object
ends everything. Check that by step 2.

## 2. The process tree

With a server of your own on a free port and a home of its own (as `e2e/conftest.py` starts it),
a conversation with the plugin `tests/fixtures/plugins/probe` and the scripted model calling
`count`:

1. List the server's descendants. Windows:
   `Get-CimInstance Win32_Process | Where-Object CommandLine -match worker_main`. macOS:
   `ps -axo pid,ppid,pgid,command | grep worker_main`. There is one worker, with the fence's
   launcher above it.
2. Call `die`, which starts a program that sleeps ten minutes and kills its own process. Within
   five seconds neither is there. On Windows the sleeping program is in the same Job as the
   worker; if it stays, its launcher left the Job (`JOB_OBJECT_LIMIT_BREAKAWAY_OK` must not be
   set on the worker's Job).
3. Kill the server alone (`taskkill /F /PID <pid>`, without `/T`; `kill -9 <pid>`). Within ten
   seconds no worker is there. On macOS it is the end of standard input that ends it, so also
   try a worker busy in `while True: pass`: the thread that reads must still get its turn.
4. Start the server again: its log has no `leftovers ended` line on Windows. On macOS
   `psutil.Process.environ()` may be refused for a hardened interpreter; if a worker stays and
   is not ended here, find it by its command line in `end_leftovers`.

## 3. Without a fence

1. Set `CLIO_SANDBOX_ENABLED=false` for the server and call a tool of the plugin. A question must come
   ("Run ... with your own access"); No gives the agent a failed call with
   `plugin_worker_refused`, Yes runs it and is not asked again after a restart.
2. Set `CLIO_SANDBOX_UNCONFINED_PLUGINS=false`: no question, and the same failure.
3. On macOS check that `can_confine()` is true with Codex, and that a worker cannot use
   `mach-lookup` services to open a page: `open https://example.org` from `fetch` must fail.
4. On Windows check that an antivirus does not hold the start: note the time to the first call.

## 4. Times

Run `uv run --frozen --no-sync python scripts/measure_plugin_worker.py`. It prints the time to
the first call with and without the plugin's environment, the time of one call beside the same
function in the server, and the memory of one worker. On Linux (4 shared cores under heavy load)
it printed what the package's report has; put yours beside it.

## Report

For each system: its version and build, `codex --version` and the implementation, the last line
of each test file, the outcome of each numbered step, the times, each file you changed and why,
and what you could not check. End every process you started and remove what you created.
