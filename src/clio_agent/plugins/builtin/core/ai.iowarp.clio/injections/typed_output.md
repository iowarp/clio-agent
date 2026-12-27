---
id: clio.reminder.typed_output
title: Return a typed result
description: What the agent is told at the start of a turn whose message asks for a typed result.
x_kind: reminder
x_active: true
x_trigger: turn start, when the message carries an `output` schema
x_required: the request asks for data in a given shape; an agent not told so answers in prose and has to be sent back
---
This request asks for a typed result besides your answer. When the work is done, finish by calling `submit`: put your answer in `answer`, and in `output` the result, matching that argument's schema. A reply without `submit` does not carry the result.
