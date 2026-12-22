---
id: clio.reminder.task_result_work_record
title: Say where a child's work record is kept
description: Stands in a child agent's delivered result (its completion notice, a wait_tasks outcome, the summary view) for the record of its run that the report leaves out, the tool calls it made and the experts it handed work to, and says how to search and read that record.
x_kind: reminder
x_active: true
x_trigger: source task_result_work_record; a Session/Subagent result that recorded tool calls or handoffs is delivered to its parent as the child's report
x_variables: task, fields, select
x_required: the report leaves the child's work record out; this is the only place the agent learns it is kept in full and how to get it
x_without_core: true
---
[This report leaves out the run's work record ({{fields}}); it is kept in full for search and exploration when you need specific details. get_task_result(handle='{{task}}', select=[{{select}}]) returns it; one too big to return whole is saved to a file: explore it with code rather than reading it whole (run_python), or search it with fs_search_text and read a part with fs_read_file. observe_tasks(tasks='{{task}}', view='transcript') reads the run step by step (search_tools loads these tools).]
