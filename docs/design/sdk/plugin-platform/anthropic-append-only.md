# A conversation on the Anthropic API only grows

On the current Claude models (Opus, Sonnet and Haiku from 5.5, Fable and Mythos from 5.1) a
thinking block is valid only after the very `system`, `tools` and earlier messages it was
produced after. The API checks each request. A block that fails ends the request with a 400
(`Invalid signature in thinking block … bound to a different conversation`) or is left out.
CLIO edited what it had sent in several ways; the turn of 2026-12-30 failed because loading a
tool added it to `tools`.

The rules are Anthropic's:
[preserved thinking](https://platform.claude.com/docs/en/build-with-claude/preserved-thinking/prefix-checks),
[changing tools or instructions](https://platform.claude.com/docs/en/build-with-claude/preserved-thinking/change-tools-or-instructions),
[system messages and tool changes in `messages`](https://platform.claude.com/docs/en/build-with-claude/mid-conversation-system-messages).

## How it works now

The first request of an agent's conversation records its **head**: the system prompt and every
tool the agent has. The tools it finds with `search_tools` are in it with `defer_loading: true`,
which keeps them out of the model's context and out of the check. Every later request sends that
head, across turns, restarts and drafts. What differs from it is appended, once, as a
`role: "system"` message where it is first sent, and stays there:

| What happens | What is appended |
|---|---|
| `search_tools` loads a tool of the head | `tool_addition` by name |
| a tool nobody knew of at the start, or a new description or schema | `tool_addition` with the definition |
| a tool goes away | `tool_removal`; the entry in `tools` stays |
| the composed prompt changes | the paragraphs and list items that came and went, or the whole prompt when that is shorter |
| a behavior adds a note to one request, or asks again with a reason | the note with `clear_at: "next_user_message"`: the model reads it for that request, and it stays in the history |
| a state (plan, todos, open views) changes | the new copy, whose header says it replaces the one before; the old copy is not removed |
| a skill the agent read changes | its new text; the result it read stays |

The head and the changes are segments of the conversation's context plane (`request_head`, and
`user` rows with a `change`), not a new store. What the model was told is read back from them, so
a compaction that folds a change away has the difference told again.

Every request to a model that runs the check also sends
`thinking.block_binding.prefix_mismatch_behavior: "drop_block"` with its beta header, so an edit
nobody thought of costs earlier thoughts, not the turn. Each thought the API reports left out is
recorded once: in the turn's `stream_degradations`, the trace and the stream audit, as
`thinking_dropped_history_changed`, `thinking_dropped_other_model` or
`thinking_dropped_other_account`. Nothing is sent again.

Code: `lm/append_only_wire.py` (the wire form, the beta headers, the report),
`gact/agents/append_only.py` (the head and the changes), `lm/model_notes.py` (behaviors' notes),
`providers/anthropic_models.py` (which model takes what). `e2e/test_anthropic_conversation.py`
compares every request of one conversation with the one before it.

## Causes found

Captured with the scripted model answering the Messages API, and compared with the
`prefix_diff.py` of Anthropic's migration guide. Lines are those of `7489aa628`.

| Cause | Where | |
|---|---|---|
| Loading a tool added it to `tools` | `gact/agents/clio_react.py:444` `list_loaded`, `:418` `_listed_tools` | fixed |
| A plugin accepted, or a server that joins or re-lists, changed `tools` and `system` | `gact/agents/turn_rebuild.py:72` `_adopt`, `:208` `refresh_running_tools`; `prompt_basis.py:109` `settle_basis` | fixed |
| Tool descriptions built from what is installed (`run_python`'s index, `spawn_agent_task`'s agents) | the tools' builders, every turn | fixed: a changed one is appended |
| The prompt is composed anew each turn, with parts that go by model and provider | `gact/turn_forward.py`, `plugins/compose_final.py` | fixed: the difference is appended |
| A changed or ended state removed its earlier copy | `gact/agents/clio_react_record.py:461`, `:502` | fixed |
| A skill's result was shown with the skill's current text | `gact/agents/context_reader.py:240` | fixed |
| A thinking block without text was read as an empty text, and its signature lost | the engine's stream reader (`dspy/_vendor/lm15/providers/anthropic.py:987` opens a block only for a redacted one) | fixed at CLIO's side of it |
| A step kept by a compaction kept thoughts that followed messages now gone | `gact/agents/context_reader.py` | fixed: they are left out, as the API's guide says to |
| The summary of a compaction ran with other tools, or with none, and the same thoughts | `gact/compaction_summarizer.py:151`, `:219` | fixed: it carries the head, or no thoughts |
| A behavior's note, and the reason of a repeated request, was in one request only | `lm/model_points.py:146`, `:441` | fixed |
| A model of another version had other parts in its prompt | the row on the prompt | fixed: one head for all |

Left, with the reason. Each costs thoughts, and each is told by the reasons above:

- **A person or a plugin edits the past**: a message deleted, `context.retire` and
  `context.replace` (`plugin_host/context.py:63`, `:87`), a rewind over a compaction
  (`gact/context_rollback.py:100`). The edit is what was asked for.
- **A behavior rewrites earlier messages differently from one request to the next.** One that
  does the same each time (masking ids) changes nothing.
- **`lm.max_request_images`** (unset by default) replaces older pictures by a line. A cap that
  is set is wanted, and there is no appended form of it.
- **A model that cannot read the thoughts of the one before** (Opus to Sonnet, for one). The
  API leaves them out and reads them again on the way back; CLIO keeps them in the history.
- **A finished child's result whose recording was pending** is shown by a placeholder until it
  is confirmed, which is before the next request in all but a crash.

## Where the appended form does not exist

- Claude before Opus 4.8, Sonnet and Haiku before 5.5: no system messages in `messages`. These
  models do not check thinking blocks. They get the current prompt and tools, as before.
- Claude through Copilot, Bedrock, Vertex or OpenRouter: CLIO reaches those over an
  OpenAI-shaped or the vendor's own interface, which carries no signed thinking. Unchanged.
- The Claude CLI provider owns its requests. Unchanged.
- An address of one's own under the Anthropic provider gets the same form. The betas
  (`inline-tools-2026-09-15`, `thinking-binding-controls-2026-08-01`,
  `mid-conversation-system-clear-at-2026-08-21`) are on the Claude API, Claude Platform on AWS
  and Microsoft Foundry. A gateway that strips them answers 400.
- With thinking off on a model that runs the check, the setting is refused, so no earlier
  thought is sent.

## Thinking and effort

Which models take `{"type": "enabled", "budget_tokens"}` went by the LiteLLM map, so a model the
map did not know yet was asked for a budget, a 400 on every current model. It goes by version now:
effort from Opus and Sonnet 4.6 on and Haiku 5.5, a budget only before. The budget itself never
reached the wire: the agent loop refused it (`UnmappedGenerationSetting`), so Haiku 4.5 could not
think at all. "Off" was sent as nothing, which a current model reads as on: it is `disabled`,
or `between_tools` on Sonnet 5.5, and is not offered where a model always thinks. CLIO asks for
the summary of the thinking, which these models leave empty unless asked.

## The prompt cache

`tools` is the first thing in the cache, then `system`, then the messages. Loading a tool
rewrote all of it: on the standard agent about 19,000 tokens of tools and 10,000 of prompt, plus
the conversation so far, at the price of a cache write. Now the request after it reads all of that
from the cache and writes the appended message (some 30 tokens for a tool of the head, its
definition for a new one). Adding the weather plugin appends about 1,600 tokens where it rewrote
the prompt, the tools and everything after them. A compaction keeps the head, so the prompt and
the tools stay cached; only when the prompt differs by then does the conversation start with the
current one.

These figures are sizes of the captured requests, at four characters a token. The cache itself
has not been measured: that needs the live API.
