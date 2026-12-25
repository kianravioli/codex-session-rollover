"""Start a durable local chat and open only its exact UUID in Codex Desktop."""
import json
import os
import re
from pathlib import Path
import socket
import subprocess
import time
import uuid
from contextlib import contextmanager


@contextmanager
def connection():
    # Keep this optional dependency out of Terminal and routine hook paths.
    import websocket
    path = Path.home() / '.codex/app-server-control/app-server-control.sock'
    if not path.is_socket() or path.stat().st_uid != os.getuid():
        raise OSError('Local Codex daemon unavailable')
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(4)
        sock.connect(str(path))
        ws = websocket.create_connection('ws://localhost/', socket=sock,
                                         suppress_origin=True, timeout=4)
        try:
            deadline = time.monotonic() + 15

            def request(method, params):
                key = str(uuid.uuid4())
                ws.send(json.dumps(dict(id=key, method=method, params=params)))
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError(method)
                    ws.settimeout(remaining)
                    reply = json.loads(ws.recv())
                    if reply.get('id') != key:
                        continue
                    if 'error' in reply:
                        raise RuntimeError(method)
                    return reply['result']

            request('initialize', {'clientInfo': {'name': 'codex_rollover', 'version': '1'},
                                   'capabilities': {'experimentalApi': True}})
            ws.send(json.dumps({'method': 'initialized'}))
            yield request
        finally:
            ws.close(timeout=1)


def next_title(parent, cwd):
    title = ' '.join((parent.get('name') or '').split())
    if not title or title.startswith(('Continue the authorized task from ', 'Read /')):
        title = cwd.name or 'Codex'
    match = re.fullmatch(r'(.+) — Part ([0-9]{1,8})', title)
    base, number = (match[1], int(match[2]) + 1) if match else (title, 2)
    return f'{base[:120].rstrip()} — Part {number}'


def launch(state, prompt, remember):
    cwd = Path(state['cwd'])
    if not cwd.is_dir():
        raise FileNotFoundError('Original directory unavailable')
    state['desktop_stage'] = 'connect'
    with connection() as request:
        state['desktop_stage'] = 'read_parent'
        parent = request('thread/read', {'threadId': state['thread'], 'includeTurns': False})['thread']
        if parent['id'] != state['thread'] or Path(parent['cwd']).resolve() != cwd:
            raise ValueError('Parent mismatch')
        params = dict(cwd=str(cwd), ephemeral=False, threadSource='user',
                      sandbox='workspace-write', approvalPolicy='on-request')
        if parent.get('projectId'):
            params['projectId'] = parent['projectId']
        if state.get('model'):
            params['model'] = state['model']
        state['desktop_stage'] = 'create'
        result = request('thread/start', params)
        child = result['thread']['id']
        if str(uuid.UUID(child)) != child or child == state['thread']:
            raise ValueError('Unexpected replacement identity')
        state['desktop_thread_id'] = child
        remember()
        if (Path(result['cwd']).resolve() != cwd or result['sandbox']['type'] != 'workspaceWrite'
                or result['approvalPolicy'] != 'on-request' or result['thread'].get('ephemeral')
                or result['thread'].get('projectId') != parent.get('projectId')):
            raise ValueError('Replacement settings mismatch')
        # Set the name before the handoff becomes the default preview.
        # A cosmetic RPC failure must never trigger a second launch.
        state['keep_desktop_source'] = True
        try:
            request('thread/name/set', dict(threadId=child, name=next_title(parent, cwd)))
            state['desktop_named'] = True
        except RuntimeError:
            state['desktop_named'] = False
        section = (parent.get('section') or {}).get('id')
        if section:
            try:
                request('thread/section/move', dict(threadId=child, sectionId=section,
                                                   beforeThreadId=parent['id']))
                state['desktop_section_copied'] = True
            except RuntimeError:
                state['desktop_section_copied'] = False
        state['desktop_stage'] = 'submit'
        turn = request('turn/start', {'threadId': child, 'input': [
            {'type': 'text', 'text': prompt, 'text_elements': []}]})['turn']
        if turn['status'] not in ('inProgress', 'completed'):
            raise RuntimeError('Handoff rejected')
        state.update(desktop_turn_id=turn['id'], desktop_stage='open')
        remember()
        # Never send keystrokes to an active chat or embed private notes in a URL.
        subprocess.run(['/usr/bin/open', 'codex://threads/' + child],
                       check=True, capture_output=True, timeout=4)
        state.update(desktop_stage='dispatched', child_claimed=True)
