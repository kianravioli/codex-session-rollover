---
name: codex-session-rollover
description: Handle a local Codex rollover request on macOS. Save a private handoff, start one replacement in the original app and stop the source session.
---

Act only on a verified rollover hook request or an explicit user request. The hook checks the most recent measured request input at 200,000 tokens. Missing, stale or compacted records cannot establish a crossing.

1. Stop new work. Tell the user why. Inventory active commands, servers, agents and outstanding questions. Preserve edits and other sessions. Never kill processes, close windows, bypass approval or assume the new session has the same tools.
2. In the exact folder given by the hook, write a private handoff.md of at least 100 bytes. Include the task, directory, branch, scope, decisions, edits, verification results, unresolved issues and ordered next steps. Exclude secrets and raw transcripts.
3. Fill the supplied readiness.json. Use a nonempty objective string, lists for completed, remaining, decisions, checks, operations and blockers, and a boolean safe_to_continue. Each check needs description, status (passed, failed or not_run) and result. Include at least one check. Each operation needs description and status (completed, stopped, preserved_read_only or preserved_server). A preserved server must not independently edit source. Record identifiers when useful. Use an empty operations list only if none remain.
4. If any blocking process, question or approval remains, record the blocker, leave safe_to_continue false and tell the user. Otherwise set blockers to [] and safe_to_continue to true. Use remaining [] for a completed task.
5. Run the exact seal --thread UUID --launch command provided by the hook using the verified current UUID. End the turn immediately after the attempt. The Stop fallback uses the same launch claim. Never launch a second copy, resume the source or retry an uncertain launch. A launched state alone does not confirm startup.
6. On replacement, read the handoff and readiness record. Check current files and actual tool availability. Continue only authorized unfinished work. For a completed assignment, confirm readiness and stop. New Desktop rollovers keep both chats visible. Terminal and legacy launches attempt archival after acknowledgment.
