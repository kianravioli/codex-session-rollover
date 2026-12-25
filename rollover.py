#!/usr/bin/env python3
"""Cooperative, per-session Codex rollover. Never kills processes or bypasses approvals."""
import argparse
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parent
STATE = Path.home() / '.codex/usage-monitor/rollovers'
SESSIONS = Path.home() / '.codex/sessions'
THRESHOLD = 200000
SKILL = Path.home() / '.codex/skills/codex-session-rollover/SKILL.md'


def identity(value):
    result = str(uuid.UUID(value))
    if result != value:
        raise ValueError('Expected canonical session UUID')
    return result


def save(path, value):
    # Caller holds the session lock; files contain private project notes.
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.parent.chmod(0o700)
    tmp = path.with_suffix('.tmp')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.chmod(tmp, 0o600)
    with os.fdopen(fd, 'w') as out:
        json.dump(value, out, indent=2)
        out.write('\n')
        out.flush()
        os.fsync(out.fileno())
    os.replace(tmp, path)


def read(path):
    return json.loads(path.read_text()) if path.exists() else {}


class Lock:
    def __init__(self, thread):
        self.folder = STATE / identity(thread)

    def __enter__(self):
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.folder.chmod(0o700)
        self.file = (self.folder / 'lock').open('a')
        os.chmod(self.folder / 'lock', 0o600)
        fcntl.flock(self.file, fcntl.LOCK_EX)
        return self.folder

    def __exit__(self, *_):
        self.file.close()


def root_transcript(event):
    path = Path(event.get('transcript_path') or '').expanduser().resolve()
    if not path.is_relative_to(SESSIONS.resolve()) or not path.is_file():
        return None
    with path.open('rb') as stream:
        meta = json.loads(stream.readline(65536))
        payload = meta.get('payload', {})
        if (meta.get('type') != 'session_meta' or payload.get('id') != event['session_id']
                or isinstance(payload.get('source'), dict)):
            return None  # Subagents share parent hook ids: never rotate their parent.
    return path


def measurement(event, now):
    """Only use this hook's verified root transcript; never select the newest file."""
    path = root_transcript(event)
    if path is None:
        return None
    with path.open('rb') as stream:
        stream.seek(0, 2)
        size = stream.tell()
        stream.seek(max(0, size - 2 * 1024 * 1024))
        if stream.tell():
            stream.readline()  # discard a potentially partial first line
        latest = None
        for line in stream:
            if not line.endswith(b'\n'):
                continue
            try:
                record = json.loads(line)
                stamp = dt.datetime.fromisoformat(record['timestamp'].replace('Z', '+00:00')).timestamp()
                if record.get('type') == 'compacted':
                    if latest is None or stamp >= latest[0]:
                        latest = (stamp, None)
                info = record.get('payload', {})
                if record.get('type') != 'event_msg' or info.get('type') != 'token_count':
                    continue
                value = (info.get('info') or {}).get('last_token_usage', {}).get('input_tokens')
                if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                    if latest is None or stamp >= latest[0]:
                        latest = (stamp, value)
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
    if latest and latest[1] is not None and -5 <= now - latest[0] <= 120:
        return latest[1]
    return None


def instructions(folder):
    return (f'The user authorized automatic rollover at 200,000 measured input tokens. '
            f'This session has reached that threshold. Stop starting feature work. '
            f'Read {SKILL} now. Finish or safely park operations that would be unsafe '
            f'to interrupt; preserve other sessions and uncommitted edits. Write a useful '
            f'handoff to {folder / "handoff.md"}, fill {folder / "readiness.json"}, '
            f'then run: {shlex.join([sys.executable, str(ROOT / "rollover.py")])} seal --thread {folder.name} --launch. '
            'After sealing and the one launch attempt, end this turn. Launch one fresh session in the original app (Desktop or Terminal) even for completed work (remaining: []). '
            'Desktop keeps the source visible. Terminal attempts archival after acknowledgment. Never create another '
            'replacement yourself. If blocked, record the blocker and tell the user.')


def validate(folder):
    report = read(folder / 'readiness.json')
    if report.get('safe_to_continue') is not True or report.get('blockers') != []:
        raise ValueError('Readiness must explicitly confirm safe_to_continue and no blockers')
    for key in ('completed', 'remaining', 'decisions', 'checks', 'operations'):
        if not isinstance(report.get(key), list):
            raise ValueError(f'Readiness needs a {key} list')
    if not isinstance(report.get('objective'), str) or not report['objective'].strip():
        raise ValueError('Readiness needs the original objective')
    for operation in report['operations']:
        if not isinstance(operation, dict) or not operation.get('description'):
            raise ValueError('Each operation needs a description')
        if operation.get('status') not in ('completed', 'stopped', 'preserved_read_only', 'preserved_server'):
            raise ValueError('Mutating or unclassified operations must finish before rollover')
    for check in report['checks']:
        if (not isinstance(check, dict) or not check.get('description')
                or check.get('status') not in ('passed', 'failed', 'not_run')
                or not check.get('result')):
            raise ValueError('Checks need description, status and an honest result')
    if not report['checks']:
        raise ValueError('Record at least one relevant verification or why it could not run')
    handoff = folder / 'handoff.md'
    if handoff.is_symlink() or not handoff.is_file() or handoff.stat().st_size < 100:
        raise ValueError('A substantive local handoff.md is required')
    handoff.chmod(0o600)
    (folder / 'readiness.json').chmod(0o600)
    return report, hashlib.sha256(handoff.read_bytes()).hexdigest()


def continuation_prompt(folder, state):
    prompt = (f'Continue the authorized task from {folder / "handoff.md"}. '
              f'Read {folder / "readiness.json"} and the project AGENTS.md first. '
              'The old session is frozen. Inspect the current files and checks, preserve user '
              'and parallel-session edits, and continue the remaining work. Do not resume or '
              'fork the old conversation. Preserve approval boundaries. If no work remains, stop.')
    if state.get('task_complete'):
        prompt = (f'Restore completed task context from {folder / "handoff.md"}. '
                  f'Read {folder / "readiness.json"} and project AGENTS.md. '
                  'The assignment is complete. Do not restart work, edit files or launch agents. '
                  'Briefly confirm readiness for the next instruction and end this turn.')
    return prompt


def destination(event):
    path = root_transcript(event)
    if path is None:
        raise ValueError('Unverified session')
    with path.open('rb') as stream:
        meta = json.loads(stream.readline(65536))['payload']
    # Both local clients can report "vscode". Daemon-created Desktop chats
    # may also record codex-tui, so keep their exact assigned destination.
    marker = read(STATE / identity(event['session_id']) / 'desktop.json')
    if marker.get('id') == event['session_id'] or meta.get('originator') == 'Codex Desktop':
        return 'desktop'
    if meta.get('originator') == 'codex-tui' or meta.get('source') == 'cli':
        return 'terminal'
    if meta.get('source') == 'vscode':
        return 'unknown'  # Save the handoff but never guess between clients.
    return 'terminal'  # Preserve existing behavior for other supported roots.


def legacy_destination(thread):
    paths = list(SESSIONS.rglob('rollout-*-' + identity(thread) + '.jsonl'))
    if len(paths) != 1:
        raise ValueError('Original transcript unavailable or ambiguous')
    return destination({'session_id': thread, 'transcript_path': str(paths[0])})


def open_terminal(thread):
    command = shlex.join([sys.executable, str(ROOT / 'rollover.py'), 'child', '--thread', thread])
    program = ('on run argv\ntell application "Terminal"\nactivate\n'
               'do script (item 1 of argv)\nend tell\nend run')
    subprocess.run(['/usr/bin/osascript', '-e', program, command],
                   check=True, capture_output=True, timeout=10)


def parent_from_prompt(event):
    """Daemon hooks may not inherit the spawning CLI's environment; bind via its handoff."""
    path = root_transcript(event)
    if path is None:
        return None
    pattern = re.compile(re.escape(str(STATE)) + r'/([0-9a-f-]{36})/handoff\.md')
    with path.open('rb') as stream:
        data = stream.read(2 * 1024 * 1024)
    for line in data.splitlines():
        try:
            row = json.loads(line)
            payload = row.get('payload', {})
            if row.get('type') == 'event_msg' and payload.get('type') == 'user_message':
                message = payload.get('message', '')
            elif row.get('type') == 'response_item' and payload.get('role') == 'user':
                message = ''.join(part.get('text', '') for part in payload.get('content', [])
                                  if part.get('type') == 'input_text')
            else:
                continue
            if not message.startswith(('Restore completed task context from ', 'Continue the authorized task from ')):
                continue
            match = pattern.search(message)
            if match:
                return identity(match.group(1))
        except (ValueError, AttributeError, TypeError):
            continue
    return None


def acknowledge(event):
    parent = os.environ.get('CODEX_ROLLOVER_PARENT') or parent_from_prompt(event)
    if not parent:
        return
    child_id = identity(event['session_id'])
    with Lock(parent) as folder:
        state = read(folder / 'state.json')
        if state.get('phase') != 'launched' or state.get('replacement_id'):
            return
        if not state.get('child_claimed'):
            return
        if state.get('cwd') != str(Path(event.get('cwd', '')).resolve()) or child_id == parent:
            return
        if state.get('destination') == 'desktop':
            if child_id != state.get('desktop_thread_id') or parent_from_prompt(event) != parent:
                return
        state.update(replacement_id=child_id, acknowledged_at=time.time())
        save(folder / 'state.json', state)
        if state.get('destination') == 'desktop' and state.get('keep_desktop_source'):
            return
    archive_parent(parent)


def archive_parent(parent):
    # CLI archive is reversible. No process signals, shell closing or history deletion.
    cli = shutil.which('codex')
    try:
        if not cli:
            raise OSError('Codex CLI unavailable')
        result = subprocess.run([cli, 'archive', parent], capture_output=True, timeout=10)
        archived = result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        archived = False
    with Lock(parent) as folder:
        state = read(folder / 'state.json')
        state['old_session_archived'] = archived
        save(folder / 'state.json', state)


def hook(event):
    thread = identity(event['session_id'])
    name = event['hook_event_name']
    if root_transcript(event) is None:
        return {}  # Never roll over a parent on an unverified/subagent event.
    acknowledge(event)
    with Lock(thread) as folder:
        path = folder / 'state.json'
        state = read(path)
        if not state:
            count = measurement(event, time.time())
            if count is None or count < THRESHOLD:
                return {}
            cwd = str(Path(event['cwd']).resolve())
            source_client = destination(event)
            state = {'thread': thread, 'phase': 'requested', 'cwd': cwd,
                     'source_client': source_client,
                     'destination': source_client,
                     'measured_input': count, 'requested_at': time.time(),
                     'model': event.get('model'), 'stop_prompts': 0}
            save(path, state)
            save(folder / 'readiness.json', {
                'objective': '', 'completed': [], 'remaining': [], 'decisions': [],
                'checks': [], 'operations': [], 'blockers': [], 'safe_to_continue': False})
            print('\033[31m\aCodex rollover requested: ' + thread + '\033[0m', file=sys.stderr)
        phase = state['phase']
        if phase in ('sealed', 'launching', 'launched', 'launch_failed', 'finished'):
            if name == 'PreToolUse':
                if (event.get('tool_name') == 'write_stdin'
                        and isinstance(event.get('tool_input'), dict)
                        and not event['tool_input'].get('chars')):
                    return {}  # Observe an owned running check without sending input.
                return {'hookSpecificOutput': {'hookEventName': name,
                    'permissionDecision': 'deny', 'permissionDecisionReason':
                    'This session is frozen for rollover. End the turn; continue in its replacement. '
                    f'Recovery record: {path}'}}
            if name == 'Stop':
                if phase == 'sealed':
                    state = _launch_sealed_locked(thread, folder)
                return {'continue': False, 'stopReason': f'Rollover {state["phase"]}; state saved in {folder}',
                        'systemMessage': f'Rollover {state["phase"]}. Handoff: {folder / "handoff.md"}'}
            return {}
        message = instructions(folder)
        if name == 'Stop':
            # One continuation maximum: failures must not cause an unbounded token loop.
            if state['stop_prompts'] >= 1 or event.get('stop_hook_active'):
                return {'continue': False, 'stopReason': 'Rollover needs attention; no automatic retry loop',
                        'systemMessage': f'Rollover incomplete. Old session retained; review {folder}.'}
            state['stop_prompts'] += 1
            save(path, state)
            return {'decision': 'block', 'reason': message}
        if name in ('SessionStart', 'PreToolUse', 'PostToolUse', 'PreCompact'):
            # Allow cleanup tools: blanket denial here could strand a deployment or a write.
            return {'hookSpecificOutput': {'hookEventName': name, 'additionalContext': message}}
    return {}


def error_details(error):
    """Persist bounded diagnostics without command, stdout, stderr or arbitrary messages."""
    details = {'type': type(error).__name__[:80]}
    for name in ('errno', 'returncode', 'timeout'):
        value = getattr(error, name, None)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            details[name] = value
    return details


def _launch_sealed_locked(thread, folder):
    """Caller holds Lock(thread); persist the one launch claim before external work."""
    path = folder / 'state.json'
    state = read(path)
    if state.get('phase') != 'sealed':
        raise ValueError('Only a sealed, never-attempted rollover can be launched')
    report, digest = validate(folder)
    if digest != state.get('handoff_sha256'):
        raise ValueError('Handoff changed after sealing; inspect it before launching')
    # Completion changes the child's first turn, never the single launch claim.
    state['task_complete'] = not report['remaining']
    state.update(phase='launching', launch_attempted_at=time.time())
    save(path, state)
    try:
        if 'destination' not in state:
            state['destination'] = legacy_destination(thread)
        if state['destination'] == 'desktop':
            import desktop_chat

            def remember():
                child_id = identity(state['desktop_thread_id'])
                save(path, state)
                save(STATE / child_id / 'desktop.json', {'id': child_id, 'parent': thread})

            desktop_chat.launch(state, continuation_prompt(folder, state), remember)
        elif state['destination'] == 'terminal':
            open_terminal(thread)
        else:
            raise ValueError('Unknown destination')
        state.update(phase='launched', launched_at=time.time())
    except Exception as error:  # Never retry an uncertain external launch.
        state.update(phase='launch_failed', launch_error=error_details(error))
    save(path, state)
    return state


def launch_sealed(thread):
    """Explicit exactly-once finalization; never retry an existing launch claim."""
    with Lock(thread) as folder:
        return _launch_sealed_locked(thread, folder)


def seal(thread, launch=False):
    with Lock(thread) as folder:
        state = read(folder / 'state.json')
        if state.get('phase') != 'requested':
            raise ValueError('Only an active rollover request can be sealed')
        report, digest = validate(folder)
        state.update(phase='sealed', handoff_sha256=digest, sealed_at=time.time())
        save(folder / 'state.json', state)
        if launch:
            state = _launch_sealed_locked(thread, folder)
            print('Handoff sealed. Rollover ' + state['phase'] + '. End the turn now.')
        else:
            print('Handoff sealed. End the turn now; Stop launches the replacement.')
    return state


def record_child_error(thread, error, stage):
    with Lock(thread) as folder:
        state = read(folder / 'state.json')
        if (state.get('phase') not in ('launching', 'launched')
                or state.get('replacement_id') or state.get('child_error')):
            return
        state.update(child_error=dict(error_details(error), stage=stage),
                     child_failed_at=time.time())
        save(folder / 'state.json', state)


def _child(thread):
    # The new terminal may start before its parent's Stop hook has saved launch success.
    for _ in range(40):
        with Lock(thread) as folder:
            state = read(folder / 'state.json')
        if state.get('phase') == 'launched':
            break
        if state.get('phase') != 'launching':
            raise ValueError('Replacement launch is not authorized by the saved state')
        time.sleep(0.25)
    else:
        raise ValueError('Parent did not confirm launch; old session and handoff are retained')
    with Lock(thread) as folder:
        state = read(folder / 'state.json')
        if state.get('destination', 'terminal') != 'terminal':
            raise ValueError('This handoff is not for Terminal')
        if state.get('child_claimed'):
            raise ValueError('A replacement already claimed this handoff; refusing duplicate')
        report, digest = validate(folder)
        if digest != state.get('handoff_sha256'):
            raise ValueError('Handoff changed after sealing')
        cli = shutil.which('codex')
        if not cli or not Path(state['cwd']).is_dir():
            raise ValueError('Codex or original working directory unavailable')
        state['child_claimed'] = True
        save(folder / 'state.json', state)
    prompt = continuation_prompt(folder, state)
    env = dict(os.environ, CODEX_ROLLOVER_PARENT=thread)
    # A fresh CLI must assign its own session identity and connection environment.
    for key in ('CODEX_THREAD_ID', 'CODEX_TURN_ID', 'CODEX_PARENT_THREAD_ID'):
        env.pop(key, None)
    args = [cli, '-C', state['cwd'], '--sandbox', 'workspace-write']
    if state.get('model'):
        args += ['--model', state['model']]
    try:
        os.execve(cli, args + [prompt], env)
    except OSError as error:
        record_child_error(thread, error, 'exec')
        raise


def child(thread):
    try:
        return _child(thread)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        record_child_error(thread, error, 'startup')
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['hook', 'seal', 'launch', 'status', 'child'])
    parser.add_argument('--thread')
    parser.add_argument('--launch', action='store_true',
                        help='With seal, launch once immediately instead of depending on Stop delivery')
    args = parser.parse_args()
    if args.launch and args.action != 'seal':
        parser.error('--launch is supported only with seal')
    if args.action == 'hook':
        try:
            event = json.load(sys.stdin)
            print(json.dumps(hook(event)))
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            # Never interrupt an unknown session or expose transcript/command contents.
            print(json.dumps({'systemMessage': 'Rollover hook unavailable: ' + type(error).__name__
                              + '. Preserve the session and prepare a manual handoff.'}))
        return
    if not args.thread:
        parser.error('--thread is required; never infer it from the newest rollout')
    if args.action == 'seal':
        seal(identity(args.thread), launch=args.launch)
    elif args.action == 'launch':
        print(json.dumps(launch_sealed(identity(args.thread)), indent=2))
    elif args.action == 'child':
        child(identity(args.thread))
    else:
        with Lock(args.thread) as folder:
            print(json.dumps(read(folder / 'state.json'), indent=2))


if __name__ == '__main__':
    main()
