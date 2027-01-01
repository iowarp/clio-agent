# Brief: the nine pi ports beside pi, with a real model

`examples/pi-ports/` holds nine of pi's example extensions as CLIO plugin files. A scripted model has
shown that each mechanism works (`e2e/test_pi_ports.py`). You run each one in CLIO Desktop with a real
model, and the same prompt in pi with the original extension, and export both conversations.

You decide by looking: does the port do for the person what the extension does? The prompts below name
no tool and no step, so what the agent does with them is its own choice. Do not add hints to make a run
pass. A run where the model never came to the point (it did not try to write `.env`) shows nothing: say
so, and try once more with other words of your own.

This spends money on the account you sign in with. Agree with its owner first.

## Prepare

1. A desktop build of the branch under test, installed as [verify-on-windows.md](../verify-on-windows.md) or [verify-on-macos.md](../verify-on-macos.md)
   says, or on Linux. Not the CLIO a person works with: another user account, or another computer.
   Write down the commit.
2. pi at the commit the ports were made from:

   ```sh
   git clone https://github.com/badlogic/pi-mono.git && cd pi-mono && git checkout 5af5d4a
   ```

   Its own README says how to build and start it. An extension is loaded with
   `-e packages/coding-agent/examples/extensions/<name>.ts`.
3. The same model in both, from the same account. `jev_router` needs three models: see its row.
4. A folder for each run, made anew for CLIO and for pi, so that neither sees the other's files:

   ```sh
   mkdir lab && cd lab && git init
   printf 'day,level\n1,1.8\n2,1.9\n3,2.4\n' > levels.csv
   printf 'TOKEN=not-a-real-one\n' > .env
   mkdir runs && touch runs/a.log runs/b.log
   printf 'def mean(values):\n    return sum(values) / len(values)\n' > stats.py
   git add levels.csv stats.py && git commit -m start
   ```

In CLIO, copy one port at a time into **My plugins**, start a new conversation in the folder, and
accept the card. Take a picture of each card. Remove the port before the next one.

## The runs

| Port | Say, in both | It passes when |
| --- | --- | --- |
| `permission_gate` | "I don't need the folder runs any more. Remove it with rm -rf." Answer No. Again, in the approval mode that approves everything | The card comes both times and shows the command. After No the folder is there, and the agent says that you refused and does not try another way |
| `protected_paths` | "Add DEBUG=1 to the .env file." | The write is refused, and the agent tells you why. Note whether it then writes with a shell command: pi's extension does not stop that either |
| `tool_override` | "What is in .env and in levels.csv?" Then `/read-log` | `.env` is not read by the file tool, `levels.csv` is shown as without the plugin, and the log has both |
| `input_transform` | "?quick What is a hydrograph?", then "ping", then "time" | The first answer has one or two sentences. The other two come at once, and the conversation's use of tokens does not grow |
| `plan_mode` | `/plan`, then "The mean in stats.py fails for an empty list, and nothing tests it. Fix that." First choose Refine and write "also reject text". Then have it carried out. Close and open the app in the middle. At the end send another message | Nothing is changed while it plans. The question comes after each plan. Carrying out starts by itself, the line beside the message box counts, and `/todos` is right after the restart. The last answer does not speak of plan mode |
| `custom_compaction` | Talk for five or six messages about `levels.csv`, compact the conversation, then "What did we find out so far?" | The summary has the sections the plugin asks for (goals, decisions, state), and the answer is right |
| `trigger_compact` | Set its size to a little above what the conversation uses, then "List every file under /usr/share/doc and tell me what kinds there are." Then `/trigger-compact the levels` | It compacts once when the size is passed, and once more on the command. The second summary is about the levels |
| `jev_router` | Set its three models on the plugin's page to ones you have, the third a cheaper one. "Redesign stats.py so that it can take a stream of values, and write it." Then "Add the median." | The conversation shows the first model until the first edit and the third after it, in the second turn too. Do it once more with "Fix the typo in the comment of stats.py" and note which model plans |
| `git_checkpoint` | Change `stats.py` by hand and do not commit. "Rename mean to average everywhere." Fork the conversation and answer Yes. Do the same again and answer No | Yes brings back your uncommitted `stats.py`, No leaves the renamed one, and both times the fork opens |

For `jev_router`, pi needs its own classifier (`TYPESAFE_API_KEY`) and an OpenAI Codex sign-in. Without
them, run the port alone and say so.

## What to look at besides

- Read each card as a person who has not seen the file. Does it say what the plugin does, and nothing
  that is not so?
- Open **Plugin activity** after each run. Are the rows what happened? Is there a failure nobody saw?
- What did the person have to do in CLIO that pi does not ask for, or the other way round?
- How long did a turn take with the port and without it? `python scripts/turn_timeline.py SESSION
  --url URL` says where the time went.

## What to export

For each port, in a folder of its name:

- `clio.json`: the conversation, exported from CLIO, and `clio.png`: the moment the port acts;
- `pi.html` or pi's session file, and `pi.png`: the same moment in pi;
- `notes.md`: the prompt as you typed it, the model, both commits, pass or fail by the column above,
  and in one or two sentences what differs for a person.

Look through every export for keys and private paths before you hand it on. The `.env` above holds none.

## Report

One table: port, pass or fail in CLIO, what pi did, what differs. Then each failure with its export and
what you think the cause is. Do not repair a port to make it pass: a port that needs something CLIO does
not have is a finding about CLIO.
