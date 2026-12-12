---
id: clio.reminder.memory
title: Long-term memory in the system prompt
description: The opening of the session's ## Memory block in the system prompt, ahead of Core memory and the newest-first Index.
x_kind: reminder
x_active: true
x_trigger: pinned on the session's first turn (shared with delegated subagents) and placed in self.system_prompt while memory is on and something is remembered
---
Core memories loaded in full, followed by a newest-first summary index. Expand indexed or omitted memories on demand with memory_search or memory_read.
