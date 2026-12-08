---
name: brain-review
description: Use before you finish any session that changed code.
---
1. Call review_start.
2. Run every required test (its command in its cwd; report it in tests_run with its rule_id), then the listed tests. For each invariant answer holds, violated or cannot_tell, with one line of evidence.
3. List everything you skipped or got wrong in mistakes. Be complete. Logging a mistake is expected, not penalized.
4. Call review_submit.
5. Call handoff_write.
