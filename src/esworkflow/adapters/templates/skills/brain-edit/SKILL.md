---
name: brain-edit
description: Use before editing code in a repository that has the brain MCP server.
---
1. Call the brain tool node_card for the files or nodes you will change.
2. Read the mistakes and recent memories on the card before you plan the edit. If a listed mistake looks relevant, call mistake_get with its id.
3. Red flag: stop and ask the user. Orange: say what you will change and why, then continue. Watch: continue.
4. After the edit, call impact. If a flagged caller is affected, tell the user.
5. Never change flags or hard rules yourself, and never edit files under .es/.
