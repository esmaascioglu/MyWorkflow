---
name: brain-handoff
description: Use at the start and at the end of every session in a repository that has the brain MCP server.
---
Start: call handoff_read. Say in two lines where the work stands. Do not redo finished steps.
End, or before compaction: call handoff_write with goal, done, in_progress, next, decisions, open_questions and resume_cmd. At most 150 words in total.
