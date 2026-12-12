---
id: clio.reminder.memory_omitted
title: Memory documents left out of the index
description: The last line of the memory index when older documents exceeded memory.index_max_tokens.
x_kind: reminder
x_active: true
x_trigger: source memory; when documents did not fit in memory.index_max_tokens
x_variables: omitted, scopes
---
- {{omitted}} older documents not listed (scopes: {{scopes}}); search or read them with memory_search and memory_read.
