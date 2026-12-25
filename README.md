# Codex Session Rollover

Keep a long coding task moving when a local Codex conversation gets large. At **200,000 measured input tokens**, a hook asks the agent to save a private handoff and start one fresh session in the same app.

| Where you start | Where work continues |
| --- | --- |
| Codex Desktop | A new Desktop conversation |
| Codex CLI on macOS | A fresh session in Terminal.app |

Desktop requests foreground activation and names the new chat “Original title — Part 2”, then Part 3 and so on. It retains the project ID and requests placement beside the original in its server-side sidebar section. Unfiled chats stay available for later sorting. A rejected name or section request is recorded in the private launch state.

For example, if you’re halfway through debugging a game, the next chat can pick up the failing test, the files you changed and the next experiment. It gets a written summary. Live browser tabs, tool connections and extra permissions may need to be reconnected.

This is an experimental community project for macOS. It relies on local Codex transcript and app-server formats that may change. The tests simulate launches. They cannot confirm Desktop attachment on your Mac.

## Before you install

- Use Python 3.10+, a signed-in Codex CLI available as `codex`, and the default `~/.codex` home. Desktop users also need the local app-server socket, the `codex://` URL handler and the Python package `websocket-client`.
- Review [the skill](SKILL.md), [hook](rollover.py), [Desktop launcher](desktop_chat.py) and [installer](install.py). Trusting these hooks lets local code read session transcripts, start another coding session and attempt to archive the previous conversation. New sessions request workspace-write access and normal approval handling.
- Use a disposable project first. Avoid installing alongside another rollover system. This package does not include account monitoring or quota recovery.

## Install

Run these commands in Terminal. The preview prints the paths and hook command without changing your Codex setup.

```sh
git clone https://github.com/kianravioli/codex-session-rollover.git
cd codex-session-rollover
python3 -m venv .venv
.venv/bin/python -m pip install websocket-client
.venv/bin/python -m unittest
.venv/bin/python install.py
```

If the preview looks right, apply it with the same interpreter.

```sh
.venv/bin/python install.py --apply
```

Keep the checkout and virtual environment in place. The installer records the interpreter’s absolute path. It copies the skill and two runtime scripts into `~/.codex/skills/codex-session-rollover/`. It backs up an existing `~/.codex/hooks.json` as `hooks.before-session-rollover.json` before adding five hooks. A second installation stops to avoid duplicates.

Open **/hooks** in Codex. Review and trust the five **Checking safe session rollover** commands for SessionStart, PreToolUse, PostToolUse, PreCompact and Stop. Start a new conversation so it loads the configuration. macOS may ask for Terminal automation permission.

## What happens during a rollover

1. A hook checks the current root session’s latest recorded request input. This is an estimate of context size. It excludes cumulative totals and ignores stale measurements. Missing hooks, compaction or large transcript entries can cause a missed crossing.
2. The agent checks for active writes, outstanding approvals and blockers. It writes `handoff.md` and `readiness.json` in `~/.codex/usage-monitor/rollovers/<session-uuid>/`. Keep that folder private. Summaries may contain sensitive project details.
3. Once the agent reports it is safe, the launcher checks readiness, records a hash of the handoff and claims one launch. The Stop fallback shares that claim. A completed task gets a fresh chat that confirms readiness and stops.
4. A matching replacement hook acknowledges startup. New Desktop handoffs keep both chats visible for project organizers. Terminal and legacy handoffs attempt reversible archival after acknowledgment. No Terminal windows are closed.

## Troubleshooting

Use the exact original session UUID from the hook message. Replace the example value below.

```sh
.venv/bin/python ~/.codex/skills/codex-session-rollover/rollover.py status --thread YOUR-SESSION-UUID
```

- **Requested** means the agent still needs to finish its safety checks and handoff.
- **Sealed** means the handoff is ready. Check that no other launcher is active before manual recovery.
- **Launching, launched or launch_failed** can mean a replacement already exists. Check the recorded child ID and open chats. Never clear a launch claim or blindly retry. If startup failed, preserve the handoff and verify that no other agent is working before continuing manually.
- **Desktop did not open** means you should check that the app is running and the interpreter in the hook has websocket-client installed. A new conversation may already exist even if no window appeared.

## Uninstall

Wait for active handoffs to finish. Remove only the five command entries pointing to this skill from `~/.codex/hooks.json`. Preserve unrelated hooks added since installation. Then remove the installed skill directory and restart Codex. Keep any private handoffs you still need.

## Tests

Run `.venv/bin/python -m unittest` from the repository. The tests use temporary folders, synthetic transcripts and mocked launchers to check client routing, acknowledgment, duplicate prevention, blocked operations, failure handling and installation.
