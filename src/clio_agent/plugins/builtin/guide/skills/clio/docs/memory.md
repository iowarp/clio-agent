---
title: "Memory across sessions"
description: "What CLIO remembers about you and your workspaces, how to search past sessions, and how to inspect the sources behind any answer."
source: https://clio.iowarp.ai/docs/memory/
---

# Memory across sessions

What CLIO remembers about you and your workspaces, how to search past sessions, and how to inspect the sources behind any answer.

CLIO keeps two kinds of persistent context: **long-term memory** (short editable notes about your preferences, projects, and computing setups) and **past-session history** (searchable transcripts, tool results, and file provenance from earlier conversations).

## Long-term memory

Long-term memory stores concise one-sentence facts organized by subject under **Settings → Memory and instructions** (at either **Account** scope or **Workspace** scope):

| Category | Examples |
| --- | --- |
| **Profile** | Name, role, institution |
| **Preferences** | Units, colormaps, formatting or coding conventions |
| **Topics & areas of work** | Ongoing studies, manuscripts, datasets |
| **People** | Collaborators and group contacts |
| **Environments** | Clusters, allocations, Python/software environments |

To isolate a workspace from your account-wide memory, open its workspace menu, choose **Edit workspace**, and turn off **Use account memory**.

![Memory settings listing account and workspace memory documents with fact counts and last-read timestamps](plugin-asset://guide/captures/docs-memory-documents.webp)
*Every remembered fact lives in a readable document you can edit or delete.*

### How facts are saved and corrected

- **While you talk:** State a lasting preference or tell CLIO to *"remember"*, *"update"*, or *"forget"* something. Passwords, API keys, tokens, and private keys are never saved to memory.
- **In the background:** After a conversation is idle (30 minutes by default), CLIO proposes durable facts worth keeping. Cited facts apply automatically by default (`memory.auto_accept = "cited"`; set to `user_stated` or `none` in `config.yaml` to require manual review).
- **Editing and forgetting:** Click **Edit in memory** on any **Updated memory** row to inspect, revise, or delete a fact. Forgetting removes the fact and its prior revisions so it is not re-learned from older transcripts.

![Conversation turn showing an Updated memory row with the saved preference and an Edit in memory link](plugin-asset://guide/captures/docs-memory-notice.webp)
*When CLIO saves a preference during a turn, open the row to review or edit it.*

## Searching past sessions and checking sources

1. Open **Settings → Memory and instructions** and scroll to **Past sessions** (or press **Ctrl+K** / **Cmd+K** to open global [Search](docs/search.md)).
2. Enter a station name, variable, error, or decision from an earlier conversation.
3. Enable **Include related sessions in this workspace** to search across sibling conversations, then click **Open** on any excerpt to jump straight to the original message.

![Past-session search showing a matching excerpt linked back to its source message](plugin-asset://guide/captures/docs-memory-search.webp)
*Jump from a past-session match directly to the original message and tool results.*

### Checking where a number came from

Memory retrieves what was recorded, not whether a claim still holds. Before reusing a result:

1. Open the source message and expand its tool rows to inspect the exact files, queries, and parameters that produced the value.
2. Check **Files → Sources** for content hashes and original source locations.
3. For scientific claims, hypotheses, and independent verification checks, open the [Science log](docs/science-log.md).

### Session summaries and compaction

- **Read session summary** returns a direct extract of metadata and the last five messages (no model rewrite), so for decisions earlier in a long conversation, use search instead.
- **Compaction** summarizes older turns automatically when a long conversation approaches the model's context window while keeping recent turns and tool outputs intact.

## Next steps

- [Search across workspaces](docs/search.md): Find passages, files, and conversations with Ctrl+K / Cmd+K.
- [Science log](docs/science-log.md): Track hypotheses, findings, and verification checks across a study.
