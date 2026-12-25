import json
from contextlib import nullcontext
from unittest.mock import patch

import desktop_chat
import test_rollover as base
from test_rollover import THREAD, OTHER, r


class DesktopTests(base.unittest.TestCase):
    def setUp(self):
        self.case = base.RolloverTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.event = self.case.event
        self.folder = self.case.folder
        self.path = self.folder / 'state.json'
        self.meta(THREAD, 'Codex Desktop')
        self.calls = []
        self.terminal = self.mock(r, 'open_terminal')
        self.open = self.mock(desktop_chat.subprocess, 'run')
        self.archive = self.mock(r, 'archive_parent')
        self.mock(desktop_chat, 'connection').return_value = nullcontext(self.request)
        env = patch.dict(r.os.environ, {}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def mock(self, obj, name):
        context = patch.object(obj, name)
        self.addCleanup(context.stop)
        return context.start()

    def meta(self, thread, origin):
        self.case.transcript.write_text(json.dumps({'type': 'session_meta', 'payload': {
            'id': thread, 'originator': origin, 'source': 'vscode'}}) + '\n')

    def request(self, method, params):
        self.calls.append((method, params))
        cwd = str(self.case.root.resolve())
        if method == 'thread/read':
            self.assertEqual(params['threadId'], THREAD)
            return {'thread': dict(id=THREAD, cwd=cwd, projectId='example',
                                  name='Demo', section=getattr(self, 'section', None))}
        if method == 'thread/start':
            self.assertEqual(params, dict(cwd=cwd, model='test-model', projectId='example',
                ephemeral=False, threadSource='user', sandbox='workspace-write', approvalPolicy='on-request'))
            return dict(thread=dict(id=OTHER, projectId='example', ephemeral=False), cwd=cwd,
                        approvalPolicy='on-request', sandbox={'type': 'workspaceWrite'})
        if method == 'thread/name/set':
            self.assertEqual(params, dict(threadId=OTHER, name='Demo — Part 2'))
            return {}
        if method == 'thread/section/move':
            self.assertEqual(params, dict(threadId=OTHER, sectionId='group', beforeThreadId=THREAD))
            if getattr(self, 'reject_move', False):
                raise RuntimeError(method)
            return {}
        self.assertEqual(method, 'turn/start')
        self.assertEqual(params['threadId'], OTHER)
        self.assertEqual(r.read(self.path)['desktop_thread_id'], OTHER)
        return {'turn': {'id': 'turn', 'status': 'inProgress'}}

    def legacy_desktop_launch(self):
        # Preserve recovery coverage for preexisting Desktop handoffs.
        self.case.ready()
        state = r.read(self.path)
        state['destination'] = 'desktop'
        r.save(self.path, state)
        r.launch_sealed(THREAD)

    def test_exact_desktop_ack_and_next_rollover(self):
        self.case.token(199999)
        self.assertEqual(r.hook(self.event), {})
        self.case.ready(launch=True)
        r.hook(dict(self.event, hook_event_name='Stop'))
        self.terminal.assert_not_called()
        self.assertEqual(r.read(self.path)['phase'], 'launched')
        self.open.assert_called_once_with(['/usr/bin/open', 'codex://threads/' + OTHER],
                                          check=True, capture_output=True, timeout=4)
        self.assertEqual(len(self.calls), 4)
        prompt = self.calls[-1][1]['input'][0]['text']
        for file in ('handoff.md', 'readiness.json'):
            self.assertIn(str(self.folder / file), prompt)
        for child in ('00000000-0000-0000-0000-000000000001', OTHER):
            self.meta(child, 'codex-tui')
            event = dict(self.event, session_id=child)
            r.hook(event)
            self.archive.assert_not_called()
            with self.case.transcript.open('a') as stream:
                stream.write(json.dumps(dict(type='event_msg', payload=dict(
                    type='user_message', message=prompt))) + '\n')
            r.hook(event)
        self.archive.assert_not_called()
        self.assertEqual(r.read(self.path)['replacement_id'], OTHER)
        self.case.token(200000)
        r.hook(event)
        self.assertEqual(r.read(r.STATE / OTHER / 'state.json')['destination'], 'desktop')

    def test_numbering(self):
        title = desktop_chat.next_title
        self.assertEqual(title({'name': 'Demo — Part 2'}, self.folder), 'Demo — Part 3')
        self.assertEqual(title({'preview': 'private'}, self.folder), self.folder.name + ' — Part 2')

    def test_group(self):
        self.section = {'id': 'group'}
        self.case.ready(launch=True)
        self.assertTrue(r.read(self.path)['desktop_section_copied'])
        self.assertEqual(self.calls[-1][0], 'turn/start')

    def test_removed_section(self):
        self.section = {'id': 'group'}
        self.reject_move = True
        self.case.ready(launch=True)
        self.assertFalse(r.read(self.path)['desktop_section_copied'])
        self.assertEqual([m for m, _ in self.calls].count('turn/start'), 1)

    def test_terminal_with_same_source(self):
        self.meta(THREAD, 'codex-tui')
        self.case.ready(launch=True)
        self.terminal.assert_called_once_with(THREAD)
        self.assertFalse(self.calls)

    def test_stop_and_legacy_seal(self):
        self.case.ready()
        state = r.read(self.path)
        state.pop('destination')
        r.save(self.path, state)
        self.case.transcript.rename(self.case.sessions / ('rollout-test-' + THREAD + '.jsonl'))
        self.event['transcript_path'] = str(next(self.case.sessions.iterdir()))
        r.hook(dict(self.event, hook_event_name='Stop'))
        self.assertEqual(r.read(self.path)['desktop_stage'], 'dispatched')
        self.terminal.assert_not_called()

    def test_failure_after_submit_never_retries_or_archives(self):
        self.open.side_effect = OSError('private')
        self.legacy_desktop_launch()
        r.hook(dict(self.event, hook_event_name='Stop'))
        state = r.read(self.path)
        self.assertEqual(state['phase'], 'launch_failed')
        self.assertEqual(state['desktop_thread_id'], OTHER)
        self.assertEqual(state['desktop_stage'], 'open')
        self.assertNotIn('private', str(state['launch_error']))
        self.assertEqual(len(self.calls), 4)
        self.terminal.assert_not_called()
        self.archive.assert_not_called()

    def test_finished_desktop(self):
        self.case.ready(remaining=[], launch=True)
        r.hook(dict(self.event, hook_event_name='Stop'))
        self.assertEqual(r.read(self.path)['phase'], 'launched')
        self.terminal.assert_not_called()
        self.open.assert_called_once()
        self.assertIn('Do not restart work', self.calls[-1][1]['input'][0]['text'])

    def test_active_desktop_stop(self):
        self.case.ready()
        for _ in range(2):
            r.hook(dict(self.event, hook_event_name='Stop'))
        self.terminal.assert_not_called()
        self.open.assert_called_once()
        self.assertEqual(len(self.calls), 4)
        self.assertIn('continue the remaining work', self.calls[-1][1]['input'][0]['text'])

    def test_existing_terminal_route_preserved(self):
        self.case.ready()
        state = r.read(self.path)
        state['destination'] = 'terminal'
        r.save(self.path, state)
        r.launch_sealed(THREAD)
        self.terminal.assert_called_once_with(THREAD)
        self.assertFalse(self.calls)

    def test_ambiguous_source_saves_handoff_without_guessing(self):
        self.meta(THREAD, None)
        self.case.ready(launch=True)
        self.assertEqual(r.read(self.path)['phase'], 'launch_failed')
        self.assertTrue((self.folder / 'handoff.md').exists())
        self.assertFalse(self.calls)
        self.terminal.assert_not_called()

    def test_unavailable_daemon_retains_source(self):
        desktop_chat.connection.side_effect = OSError('private')
        self.legacy_desktop_launch()
        state = r.read(self.path)
        self.assertEqual((state['phase'], state['desktop_stage']), ('launch_failed', 'connect'))
        self.terminal.assert_not_called()
        self.open.assert_not_called()
        self.archive.assert_not_called()
