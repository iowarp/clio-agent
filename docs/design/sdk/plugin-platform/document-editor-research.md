# How an agent comes to know what the person changed: what other products do

Checked 2 January 2027 against sections 3 to 5 of [document-editor-plan.md](document-editor-plan.md) as first written; the plan now includes its corrections.

Labels on evidence: **[doc]** the maker's documentation or blog. **[code]** open source, read at the commit named. **[tool]** tool instructions I read directly. **[extract]** prompts taken out of a product by third parties. **[user]** a user's report. **[3rd]** another party's account. **[snippet]** seen only in search results; the page did not open. **[inferred]** my conclusion. "Not stated" means the source is silent, not that the product does nothing.

## 1. The table

| Product | Told proactively? | What the model is given | Guard against a stale copy | Who wins on the same place | Who changed what | Sources |
| --- | --- | --- | --- | --- | --- | --- |
| **Claude Docs** (connector) | No push in the instructions. The agent is told to assume the doc changed and to start a later turn with a changed-since read | `sinceRev` read: changed blocks only, unchanged runs folded to a gap, deleted blocks as `gone` | A whole-block edit carries a block hash **and** the revision of the *read* that showed it. An edit by quoted words carries neither; the words must be found. `force` exists, for when the user says to overwrite | The person: "Their edit wins… never resend with force". The refusal shows the block as it stands, except inside lists and tables, where the agent must read again | Suggestions carry author and editors. A plain change is not reliably attributed in a read | `guide` tool: topic.index, topic.editing, topic.suggestions, refusal.guard_mismatch [tool]; no lock while Claude works [doc] [1] |
| **Claude Code** | **Was yes; now unclear.** A reminder gave the changed lines. It is in extractions up to 2.1.150 and listed as removed at 2.1.234. I found no official statement, and the installed 2.1.358 still contains an attachment type named `edited_text_file` | Then: a line-numbered snippet, with "This change was intentional… don't revert it unless the user asks… Don't tell the user this". Over a budget: a notice without the diff. Now documented: the edit *result* says the file carries other changes | `old_string` must match the current text exactly and once. Since 2.1.208 a file changed after the read can still be edited if it does. Newer models may edit an unread file | Text that no longer matches is not replaced; the model reads again. A change elsewhere stays | Not stated. The reminder itself says "by the user or by a linter" | [2] [3] [doc]; [4] [5] [6] [extract] |
| **Cursor** | Yes: "edit history in their session" may be attached to a message. An early Composer used `<human_changes>` tags. The changelog says the agent sees changes made between messages | Not documented exactly. Also a tool for recent changes [snippet] | Prompt text only: read again if not read within five messages; after a failed edit "The user may have edited the file since you last read it" | Not stated | Not stated | [7] [8] [extract]; [9] [user]; changelog [snippet] |
| **Zed agent** | No. `stale_buffers` exists but its callers are only tests | On a failed match: "The file has changed on disk since you last read it. Please read the file again…" | Old text must match (exact, then fuzzy) and be unique. Read times are kept, but a changed time alone does not refuse. For unsaved edits the **person** is asked: save or discard; for an overwrite, keep or overwrite | Edit merges into the live buffer. An overwrite is cancelled if the user saves while the prompt is open | Each change is tagged User or Agent; user edits that do not touch unreviewed agent edits are folded into the base, so review shows agent work | [10] [11] [code] |
| **VS Code Copilot** (agent mode) | Yes, at the next request | File names only, in two groups: "The user undid your edits to:" and "Some edits were made, by the user or possibly by a formatter…". Then "be sure to check the current file contents before making any new edits" | Old text must match; fuzzy matches allowed; several matches refused | No match, no edit | Keep, Undo and UserModification are recorded as separate events | [12] [13] [14] [code] |
| **Aider** | In effect, always | The whole current text of every file in the chat, read from disk, with "Trust this message as the true contents… Any other messages… may contain outdated versions" | SEARCH block must match; a failure returns the nearest actual lines and which blocks did apply | No match, no edit | A dirty file is committed before the agent's edit, so git separates the two | [15] [16] [17] [code] |
| **Codex CLI** | No, none found | Nothing. Prompt: never revert changes you did not make; work with them; on unexpected changes "STOP IMMEDIATELY and ask the user" | `apply_patch` context must match, loosening on whitespace; else "Failed to find expected lines in …". No hash or mtime in the code that applies a patch | No match, no edit | Not stated | [18] [19] [code] |
| **Windsurf / Cascade** (now "Legacy") | Yes: "aware of your real-time actions… Simply instruct Cascade to 'Continue'" | Not stated. An extracted prompt names open files and cursor | Not stated for the user. Two agents on one file: "the edits can race, and sometimes the second edit will fail" | Not stated | Not stated | [20] [doc]; [21] [extract] |
| **Google Docs, Gemini** | Not stated | Not stated | Not stated for Gemini. The Docs **API** has two modes: `requiredRevisionId` refuses after any change, `targetRevisionId` merges | The person decides: Gemini shows suggestions to accept or reject | Not stated | [22] [23] [doc] |
| **Word and Excel, Copilot** | Not stated | Not stated | Not stated | In a shared Word document (iPad post): a preview before anything is applied. Excel: applied directly, with review and undo afterwards | Word: tracked if Track Changes is on. Excel: "Review edits" per request | [24] [25] [26] [doc] |
| **Notion** | Not stated for Notion's own agent. MCP: no, none found | MCP error names the values that did not match and says to fetch again; "The error never includes page text" | `old_str` must match, and once unless told otherwise. Plain REST: if at least one edit matches, misses are only warnings | MCP suggestion: if someone edits that text first it "goes stale and can only be rejected" [3rd]. Moment says Notion AI rewrites whole blocks and can lose typing [3rd, undated] | The agent can search version history | [27] [28] [29] [doc]; [30] [31] [3rd] |
| **Canva** (MCP) | No | An error at commit | The whole transaction is a snapshot: commit can fail if a person edited meanwhile; cancel, start again, re-apply | The person's; the draft is discarded | Not stated | [32] [doc] |
| **Gamma** | Not stated | Not stated | Not stated | One user reports the AI undid manual edits on unrelated cards | Version history recovered them in that report | [33] [user] |
| **ChatGPT canvas** | Not stated by OpenAI or in the tool text | Extracted `canmore` text has no version, no read tool and no mention of user edits. Users report the model working from the old text | None in the tool text: patterns are regular expressions, and `.*` (rewrite all) is the advice for most changes | Moment says the editor is halted while the AI works [3rd] | "Restore previous versions"; authorship not stated | [34] [doc]; [35] [36] [extract]; [37] [user]; [31] [3rd] |
| **Liveblocks** | Only what the developer passes | Copilot "front-end knowledge" goes with **every message**; the docs warn about token limits. Agents read current state on the server | Operations on the synced document; no version check described in that guide | Merged by the sync engine | Advice: save a version before the agent's change | [38] [39] [doc] |
| **Tiptap AI Toolkit** | No, none found | `tiptapRead` returns nodes with hashes | Edits target node hashes. On a live document the server answers `409 concurrent_edit_conflict` and "rejects the write so no work is lost"; retry reads again | The person's: the write is refused | Optional suggestions or tracked changes | [40] [doc] |
| **Electric's Yjs agent** | No, none described | Snapshot and search tools on request | Match handles stored as Yjs relative positions | Both kept, by CRDT merge | Agent has its own identity and cursor | [41] [doc] |
| **Sim** (Yjs) | No, none described | n/a (streamed rewrite) | The agent is diffed against a **private copy** taken at the start, never the live document; only its own delta is applied | Both kept. Text typed into a paragraph the agent deleted moved to a neighbour; it was not lost | Separate origin, so the person's undo is theirs alone | [42] [doc] |
| **Patchwork** (Ink & Switch, 2024) | Not stated | Not stated | The bot works on a branch | The person merges all or part | The bot appears as a user in the history | [43] [doc] |
| **CoWriter** (paper, Oct 2026) | **Yes**, and a user edit can itself start the agent | A flag "user has edited the document since [the agent's] last read", plus the whole current document | Yjs for simultaneous updates | Both kept, by Yjs | Not stated | [44] |
| **TMerge** (paper, Dec 2026) | Not by message: the affected model call is redone on the new state | New observations | **Every recorded read** is checked against the latest state before publishing, not only the place written | The person's edit is a commit; the agent's work is replayed on top, and installed only when no edit is in flight | n/a | [45] |

## 2. The patterns that exist

1. **Lazy, guarded by exact text.** Nothing is said; an edit quotes old text and fails if it is gone. Codex, Zed, Notion MCP, and current Claude Code as documented. Cheap. Its hole: an edit can succeed although a fact elsewhere, which it relied on, has changed.
2. **Lazy, guarded by version or hash, with a changed-since read.** Claude Docs (block), Tiptap (node, and document on the live path), Canva (whole design), Google Docs API (document). **Claude Docs is the closest match to our design, nearly part for part.**
3. **Told at the next turn.** Names only: VS Code. The changed text: earlier Claude Code. The whole document each time: Aider, CoWriter, Liveblocks knowledge. Content not documented: Cursor, Windsurf.
4. **Isolate, then merge or propose.** Private copy, branch or suggestion: Sim, Moment, Patchwork, Gemini, Word in shared documents. TMerge is the strict form: redo whatever depended on changed input.

## 3. Where our design agrees with the best-documented practice

- **Changed-since read of blocks, and a refusal that shows the block now.** Same as Claude Docs [tool]. Better than Notion, whose error gives no page text [28].
- **Their edit wins.** Claude Docs and Tiptap say it outright [tool] [40]. No overwrite flag is stricter than Claude Docs, and no loss: on "replace my paragraph" the agent reads, then edits.
- **The own write reports what else changed.** Claude Code's edit result does this [2].
- **A three-way merge for scripts, from the version the agent knew.** Moment says not to change what the AI sees while it works, then merge [31]. Sim explains why comparing with the live document makes the agent "quietly undo the humans" [42].
- **Agent's text offered beside the person's; separate undo; authorship per change.** Notion suggestions, Sim, Zed.
- **A short note before the next step has precedent** in VS Code, earlier Claude Code and CoWriter. None of these publishes a measurement showing that the note itself helps.

## 4. Where it differs, and whether that is a risk

**4.1 One bookmark per document is too coarse. Highest risk; it can let an overwrite through.**
Version 12 read. The person edits paragraph B (13). The agent writes paragraph A (14), and the bookmark moves to 14. An edit of B with the version left out now compares B at 14 with B now: same, so it runs, on the agent's memory of B at 12. The plan relies on the own write *telling* about B, but when the note lists only places, or that text was cut, the agent never saw it. The plan also says a partial read and a comment move the bookmark "for that block", and refuses `not_read` blocks; one version per document cannot express either. Claude Docs separates the two: one revision for asking "what changed", and a per-block guard that must come from "the READ that showed it (an ack's only for a block that ack wrote whole)" [tool].

**4.2 A refusal followed by a resend passes the guard. Real risk.**
After `changed_by_person` the agent holds the new version. Sending the same rewrite again passes and deletes the person's words. Claude Docs warns against exactly this: never swap the guard for a newer revision "to resend the same whole-block rewrite"; redo it from the text shown; "what your read had and the xml lacks, they removed — leave it out" [tool]. Our refusal gives the text now, but not what was removed.

**4.3 A block guard refuses more than it needs to. Cost, not danger.**
A comma fixed in a long paragraph refuses an edit to another sentence. Claude Code moved the other way in 2.1.208, and Claude Docs needs no guard for an edit by quoted words. Exact match alone is weaker on meaning, though: the quoted words can stand unchanged while the sentence around them has changed.

**4.4 The guard covers only the block written. Moderate risk, highest in Excel.**
The agent rewrites paragraph 5 from a table the person has just corrected; paragraph 5 is unchanged, so the edit runs. TMerge's human-agent test, with a person making four edits in Writer or Calc, reports that per-call locking gave an incorrect result every time; checking all reads was always correct [45]. It is one small replayed test by the system's authors. Our note before each step is the mitigation, and the best argument for keeping it, but it cannot cover a change made while the model is already composing that call.

**4.5 Injected text goes stale and costs tokens. Manageable, but the plan leaves cases open.**
The note stays in the history after the person types on. "Once for each run" does not say what happens when a run is told halfway and continues: the later words may go untold. A limit of 2,000 characters per note is not a limit across several open documents. Precedents: Claude Code had a shared budget with a notice when the diff was omitted [5]; Aider tells the model which message is the true one [15]; Liveblocks warns that text sent with each message reaches token limits [38]. That Claude Code's reminder appears to have been removed is a caution, but the reason is unknown: do not cite it as evidence against notes.

**4.6 The bookmark can outlive the agent's memory. Moderate risk, not in the plan.**
After compaction or a rewind, the metadata says "read at 14" but the text is no longer in context. Claude Code had to fix this kind of fault more than once: a rewind leaving stale read tracking (2.1.260), and scripts overwriting an outside edit after `/compact` (2.1.334) [3].

**4.7 "The person edited" may be false.** Our own table has `unknown`. Claude Code said "user or linter", VS Code "user or possibly… a formatter". Blaming the person for another program's change invites wrong deference.

**4.8 Merge at word level does not guarantee sense.** Sim's typed words survived but moved elsewhere [42]. "Nothing lost" is not "still reads correctly".

## 5. Changes I would make, in order

1. **Keep two things, not one.** `told_up_to` for the document, and `seen_at[block]` for the guard. A read moves only the blocks it returned whole. An own write moves only blocks it wrote whole. A note moves only blocks whose complete new text it carried. The version left out means `seen_at[block]`, never the document's newest. *(Claude Docs)*
2. **Make the refusal carry three things:** the block as the agent last saw it, the block now, and what the person added and removed. For a table, row or list, show the changed cells or require a read; do not accept an edit from a bare outline. Result of the next edit: name any of the person's words it took out. That states a fact and decides nothing. *(Claude Docs)*
3. **Say removals and reversals plainly in the note.** "The person deleted the paragraph that began …"; "The person reverted your change to …". Our revert is saved as an ordinary edit by the person, so without this the agent can redo it. *(VS Code's separate "undid your edits" group)*
4. **Let a narrow edit through when its quoted words still stand once in the block,** and return the whole block with "the person also changed this paragraph". Keep the strict guard for whole-block rewrites, formats and cell values. *(Claude Code 2.1.208; Claude Docs)*
5. **Define the note exactly.** Cumulative since the agent last saw each block; it names its version and says it replaces earlier notes; one budget for all documents; if words are left out it says so and the bookmark stays. Check once more when a run closes, so words typed after a mid-run note are told. *(Claude Code's budget notice; Aider)*
6. **Tie `seen_at` to what is really in the context.** Clear it on compaction, and on rewind restore it to the message returned to. A cleared block is `not_read`. *(Claude Code 2.1.260, 2.1.334)*
7. **Return changed inputs with every edit result, and for Excel name changed cells that the written formula refers to.** Cheap cover for 4.4 without TMerge's replay. *(TMerge)*
8. **Recheck the guard after the lock is lost and the tool runs again.** The plan says the tool "runs again on the newer bytes"; say that the guard runs again too. *(Tiptap's retry re-reads)*
9. **Expire the offered text.** *Use CLIO's* must check that the person's block is unchanged since the offer; if not, show both again. *(Notion's suggestion goes stale)*
10. **Word the author truthfully and mark quoted text as document content.** "Changed outside CLIO" for `unknown`. Claude Code marks unsaved editor text as something "anyone may have written… not a message from the user" [6]; co-authors' words in our note need the same.

Keep as they are: the note before each step, the changed-since read, the server-side merge, and no force flag.

**Test for 1 and 2:** read at 12; the person changes B and deletes C; the agent writes A, then sends its old B and re-adds C. Pass only if B is refused, the resend of old B is reported as removing the person's words, and the agent was told C was deleted before it wrote.

## 6. Not found or not verified

- How ChatGPT canvas passes manual edits to the model. OpenAI's post and two extracted tool texts are silent; its help article returned 404. User reports are from 2025.
- Whether current Claude Code still injects changed text. Official docs describe the edit result only; the removal is from a third-party extraction log.
- Cursor's exact format, and its changelog line: the page (cursor.com/changelog/3) gave 404; I saw it only as a search result.
- What the agent knows of simultaneous edits in Gemini for Docs, Copilot in Word and Excel, Notion's own agent, and Gamma. No document found. I found no PowerPoint-specific source.
- Claude artifacts outside Docs: search results quote an older help text, "edits won't change Claude's memory of the original content"; the page as served now does not contain it. Comments reach Claude with the selected text and its surroundings, as in the example the owner pasted; I found no public specification.
- Tiptap's client toolkit: older changelog text about a hash "so AI does not overwrite user changes" was seen only in search results.
- No controlled comparison of proactive notes with lazy discovery. That choice rests on argument and precedent, not measurement.
- Patchwork: only the 2024 notebook entry was used.

## Sources

1. https://support.claude.com/en/articles/16923645-get-started-with-claude-docs (the `guide` text has no public URL; read through the connector)
2. https://code.claude.com/docs/en/tools-reference
3. https://code.claude.com/docs/en/changelog (2.1.208, 2.1.228, 2.1.260, 2.1.334)
4. https://github.com/Piebald-AI/claude-code-system-prompts/blob/v2.1.50/system-prompts/system-reminder-file-modified-by-user-or-linter.md
5. https://github.com/Piebald-AI/claude-code-system-prompts/blob/v2.1.150/system-prompts/system-reminder-file-modification-detected-budget-exceeded.md
6. https://github.com/Piebald-AI/claude-code-system-prompts/blob/main/CHANGELOG.md (2.1.234) and `system-prompts/system-reminder-unsaved-editor-file-content.md` in the same repository
7. https://github.com/x1xhlol/system-prompts-and-models-of-ai-tools/blob/main/Cursor%20Prompts/Agent%20Prompt%202025-09-03.txt
8. https://github.com/x1xhlol/system-prompts-and-models-of-ai-tools/blob/main/Cursor%20Prompts/Agent%20Prompt%202.0.txt
9. https://forum.cursor.com/t/i-think-there-is-a-problem-with-tracking-human-changes/45672
10. https://github.com/zed-industries/zed/blob/828f975dabea830742870fbd8e179ee4bf071a98/crates/agent/src/tools/edit_session.rs
11. https://github.com/zed-industries/zed/blob/828f975dabea830742870fbd8e179ee4bf071a98/crates/action_log/src/action_log.rs
12. https://github.com/microsoft/vscode/blob/d11f149e948dea746df25e6e23e55565f8fc504d/extensions/copilot/src/extension/prompts/node/agent/agentPrompt.tsx (`EditedFileEvents`)
13. https://github.com/microsoft/vscode/blob/d11f149e948dea746df25e6e23e55565f8fc504d/src/vs/workbench/contrib/chat/common/model/chatModel.ts
14. https://github.com/microsoft/vscode/blob/d11f149e948dea746df25e6e23e55565f8fc504d/extensions/copilot/src/extension/tools/node/editFileToolUtils.tsx
15. https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/coders/base_prompts.py
16. https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/coders/editblock_coder.py
17. https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/coders/base_coder.py
18. https://github.com/openai/codex/blob/cfbdbdcc4a6308425c91e70d30fca332f1bdd530/codex-rs/apply-patch/src/file_update.rs (and `seek_sequence.rs`)
19. https://github.com/openai/codex/blob/cfbdbdcc4a6308425c91e70d30fca332f1bdd530/codex-rs/core/gpt_5_codex_prompt.md
20. https://docs.windsurf.com/windsurf/cascade/cascade
21. https://github.com/x1xhlol/system-prompts-and-models-of-ai-tools/blob/main/Windsurf/Prompt%20Wave%2011.txt
22. https://support.google.com/docs/answer/13447609?hl=en
23. https://developers.google.com/workspace/docs/api/how-tos/best-practices
24. https://techcommunity.microsoft.com/blog/microsoft365insiderblog/co-create-documents-with-copilot-in-word-for-ipad/4534191
25. https://support.microsoft.com/en-us/office/agent-mode-in-excel-frontier-a2fd6fe4-97ac-416b-b89a-22f4d1357c7a
26. https://support.microsoft.com/excel/copilot/frequently-asked-questions-about-copilot-in-excel
27. https://developers.notion.com/reference/update-page-markdown
28. https://developers.notion.com/guides/mcp/tools-pages-reference
29. https://www.notion.com/help/notion-agent
30. https://matthiasfrank.de/en/notion-updates/notion-mcp-suggest-edits-for-a-person-to-review-instead-of-changing-the-page/
31. https://www.moment.dev/blog/collab-with-ai-is-hard
32. https://www.canva.dev/docs/apps/mcp/tools/commit-editing-transaction/
33. https://ideas.gamma.app/ideas/p/gamma-ai-clobbered-my-edits
34. https://openai.com/index/introducing-canvas/
35. https://gist.github.com/dg/72bc9f585a068d2e9c4edc5ae4c6d9ee
36. https://gist.github.com/maoxiaoke/f6d5b28f9104cd856a2622a084f46fd7
37. https://community.openai.com/t/assistant-cannot-see-and-access-my-edits-in-canvas/1155732
38. https://liveblocks.io/docs/ready-made-features/ai-copilots/knowledge
39. https://liveblocks.io/docs/products/sync/agentic-editing
40. https://tiptap.dev/docs/ai/ai-toolkit/api-reference/rest-api-v3
41. https://electric.ax/blog/2026/04/08/ai-agents-as-crdt-peers-with-yjs
42. https://www.sim.ai/blog/agent-as-yjs-peer (read on the mirror sim-dev.ilchat.mss.illinois.edu/blog/agent-as-yjs-peer)
43. https://www.inkandswitch.com/patchwork/notebook/2024-version-control/07/
44. https://arxiv.org/abs/2610.31277 (sections 3.1 to 3.3, appendices B and D)
45. https://arxiv.org/abs/2612.14219 (sections 3.5 and 4.5)
