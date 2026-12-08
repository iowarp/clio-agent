---
id: clio.reminder.compaction_failed_agent
title: Tell the agent an automatic compaction failed
description: When summarizing the context between steps failed, the agent is told what failed and that its conversation was kept whole; the turn continues.
x_kind: reminder
x_active: true
x_trigger: when an automatic compaction between steps fails, after a retry in smaller parts where the summary itself failed
x_variables: error, used, window, next_at
---
CLIO could not summarize this conversation to free room, so it was kept whole and your work continues. {{error}} The context holds about {{used}} of {{window}} tokens; CLIO tries again when it reaches {{next_at}}.
