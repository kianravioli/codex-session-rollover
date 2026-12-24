import datetime as dt
import hashlib
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import rollover as r

THREAD = '11111111-1111-4111-8111-111111111111'
OTHER = '22222222-2222-4222-8222-222222222222'


class RolloverTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.sessions = self.root / 'sessions'
        self.sessions.mkdir()
        self.state = self.root / 'state'
        for name, value in [('STATE', self.state), ('SESSIONS', self.sessions)]:
            p = patch.object(r, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.transcript = self.sessions / 'rollout-test.jsonl'
        self.event = {'session_id': THREAD, 'transcript_path': str(self.transcript),
                      'cwd': str(self.root), 'hook_event_name': 'PreToolUse', 'model': 'test-model'}
        self.meta()

    def meta(self, thread=THREAD, source='cli'):
        self.transcript.write_text(json.dumps({'type': 'session_meta', 'payload': {
            'id': thread, 'source': source}}) + '\n')

    def token(self, value, age=0, kind='event_msg'):
        row = {'timestamp': dt.datetime.fromtimestamp(time.time() - age, dt.timezone.utc).isoformat(),
               'type': kind, 'payload': {'type': 'token_count', 'info': {
                   'last_token_usage': {'input_tokens': value},
                   'total_token_usage': {'input_tokens': 999999999}}}}
        with self.transcript.open('a') as out:
            out.write(json.dumps(row) + '\n')

    @property
    def folder(self):
        return self.state / THREAD

    def trigger(self):
        self.token(200000)
        return r.hook(self.event)

    def ready(self, remaining=None, launch=False):
        self.trigger()
        (self.folder / 'handoff.md').write_text('Original objective and user constraints. ' * 10)
        r.save(self.folder / 'readiness.json', {
            'objective': 'Finish the authorized task', 'completed': ['One step'],
            'remaining': ['Next step'] if remaining is None else remaining,
            'decisions': [], 'checks': [{'description': 'Unit tests', 'status': 'passed', 'result': 'OK'}],
            'operations': [], 'blockers': [], 'safe_to_continue': True})
        r.seal(THREAD, launch=launch)

    def test_threshold_is_inclusive_and_private(self):
        self.token(199999)
        self.assertEqual(r.hook(self.event), {})
        self.assertIn('additionalContext', self.trigger()['hookSpecificOutput'])
        self.assertEqual(self.folder.stat().st_mode & 0o777, 0o700)
        self.assertEqual((self.folder / 'state.json').stat().st_mode & 0o777, 0o600)

    def test_stale_future_zero_boolean_do_not_trigger(self):
        for value, age in [(250000, 121), (250000, -10), (0, 0), (True, 0)]:
            self.meta()
            self.token(value, age)
            self.assertEqual(r.hook(self.event), {})

    def test_subagent_or_mismatched_identity_cannot_rotate_parent(self):
        for thread, source in [(OTHER, 'cli'), (THREAD, {'subagent': {}})]:
            self.meta(thread, source)
            self.token(250000)
            self.assertEqual(r.hook(self.event), {})
        self.meta()
        self.trigger()
        self.meta(OTHER)
        self.assertEqual(r.hook(dict(self.event, hook_event_name='Stop')), {})

    def test_missing_or_outside_transcript_is_ignored(self):
        self.assertEqual(r.hook(dict(self.event, transcript_path='/tmp/unknown')), {})

    def test_compaction_invalidates_measurement_but_not_existing_request(self):
        self.token(250000)
        self.token(None, kind='compacted')
        self.assertEqual(r.hook(self.event), {})
        self.trigger()
        self.token(None, kind='compacted')
        self.assertIn('additionalContext', r.hook(self.event)['hookSpecificOutput'])

    def test_parallel_sessions_have_independent_state(self):
        self.trigger()
        self.meta(OTHER)
        self.token(1000)
        self.assertEqual(r.hook(dict(self.event, session_id=OTHER)), {})
        self.assertFalse((self.state / OTHER / 'state.json').exists())

    def test_partial_line_and_cumulative_total_do_not_trigger(self):
        self.token(10)
        with self.transcript.open('a') as out:
            out.write('{"type":"event_msg"')
        self.assertEqual(r.hook(self.event), {})

    def test_stop_continues_only_once(self):
        self.trigger()
        event = dict(self.event, hook_event_name='Stop')
        self.assertEqual(r.hook(event)['decision'], 'block')
        self.assertFalse(r.hook(event)['continue'])

    def test_stop_hook_active_does_not_loop(self):
        self.trigger()
        self.assertFalse(r.hook(dict(self.event, hook_event_name='Stop', stop_hook_active=True))['continue'])

    def test_incomplete_readiness_rejected(self):
        self.trigger()
        with self.assertRaises(ValueError):
            r.seal(THREAD)

    def test_mutating_operation_and_blockers_rejected(self):
        self.ready()
        report = r.read(self.folder / 'readiness.json')
        for change in [{'blockers': ['Pending approval']},
                       {'operations': [{'description': 'Deploy', 'status': 'running'}]},
                       {'checks': []}]:
            r.save(self.folder / 'readiness.json', dict(report, **change))
            with self.assertRaises(ValueError):
                r.validate(self.folder)

    def test_seal_freezes_tools_and_launches_once_at_stop(self):
        self.ready()
        self.assertEqual(r.hook(self.event)['hookSpecificOutput']['permissionDecision'], 'deny')
        event = dict(self.event, hook_event_name='Stop')
        with patch.object(r, 'open_terminal') as open_terminal:
            self.assertFalse(r.hook(event)['continue'])
            r.hook(event)
            open_terminal.assert_called_once_with(THREAD)
        self.assertEqual(r.read(self.folder / 'state.json')['phase'], 'launched')

    def test_launch_failure_is_not_retried(self):
        self.ready()
        with patch.object(r, 'open_terminal', side_effect=OSError) as launch:
            r.hook(dict(self.event, hook_event_name='Stop'))
            r.hook(dict(self.event, hook_event_name='Stop'))
            self.assertEqual(launch.call_count, 1)
        self.assertEqual(r.read(self.folder / 'state.json')['phase'], 'launch_failed')

    def test_finished_task_stop_launches_once(self):
        self.ready(remaining=[])
        with patch.object(r, 'open_terminal') as launch:
            r.hook(dict(self.event, hook_event_name='Stop'))
            r.hook(dict(self.event, hook_event_name='Stop'))
            launch.assert_called_once_with(THREAD)
        state = r.read(self.folder / 'state.json')
        self.assertEqual(state['phase'], 'launched')
        prompt = r.continuation_prompt(self.folder, state)
        self.assertIn('Do not restart work', prompt)
        self.assertIn(str(self.folder / 'handoff.md'), prompt)
        self.assertIn(str(self.folder / 'readiness.json'), prompt)

    def test_changed_handoff_is_rejected(self):
        self.ready()
        with (self.folder / 'handoff.md').open('a') as out:
            out.write('Changed')
        with patch.object(r, 'open_terminal') as launch:
            with self.assertRaises(ValueError):
                r.hook(dict(self.event, hook_event_name='Stop'))
            launch.assert_not_called()

    def test_seal_launch_and_later_stop_claim_only_one_terminal(self):
        with patch.object(r, 'open_terminal') as launch:
            self.ready(launch=True)
            r.hook(dict(self.event, hook_event_name='Stop'))
            with self.assertRaises(ValueError):
                r.launch_sealed(THREAD)
            launch.assert_called_once_with(THREAD)
        state = r.read(self.folder / 'state.json')
        self.assertEqual(state['phase'], 'launched')
        self.assertIn('launch_attempted_at', state)
        self.assertIn('launched_at', state)

    def test_explicit_launch_refuses_any_prior_claim(self):
        self.ready()
        initial = r.read(self.folder / 'state.json')
        for phase in ('requested', 'launching', 'launched', 'launch_failed', 'finished'):
            r.save(self.folder / 'state.json', dict(initial, phase=phase))
            with patch.object(r, 'open_terminal') as launch:
                with self.assertRaises(ValueError):
                    r.launch_sealed(THREAD)
                launch.assert_not_called()

    def test_explicit_launch_checks_digest_and_readiness_before_claim(self):
        self.ready()
        report = r.read(self.folder / 'readiness.json')
        r.save(self.folder / 'readiness.json', dict(report, blockers=['Pending approval']))
        with patch.object(r, 'open_terminal') as launch:
            with self.assertRaises(ValueError):
                r.launch_sealed(THREAD)
            launch.assert_not_called()
        r.save(self.folder / 'readiness.json', report)
        with (self.folder / 'handoff.md').open('a') as stream:
            stream.write('Changed after seal')
        with patch.object(r, 'open_terminal') as launch:
            with self.assertRaises(ValueError):
                r.launch_sealed(THREAD)
            launch.assert_not_called()
        self.assertEqual(r.read(self.folder / 'state.json')['phase'], 'sealed')

    def test_seal_launch_finished_task_opens_terminal_once(self):
        with patch.object(r, 'open_terminal') as launch:
            self.ready(remaining=[], launch=True)
            r.hook(dict(self.event, hook_event_name='Stop'))
            launch.assert_called_once_with(THREAD)
        state = r.read(self.folder / 'state.json')
        self.assertEqual(state['phase'], 'launched')
        prompt = r.continuation_prompt(self.folder, state)
        self.assertIn('Do not restart work', prompt)
        self.assertIn(str(self.folder / 'handoff.md'), prompt)
        self.assertIn(str(self.folder / 'readiness.json'), prompt)

    def test_direct_launch_error_is_bounded_and_not_retried(self):
        self.ready()
        error = r.subprocess.CalledProcessError(7, ['secret-command'], output='secret-output', stderr='secret-error')
        with patch.object(r, 'open_terminal', side_effect=error) as launch:
            result = r.launch_sealed(THREAD)
            with self.assertRaises(ValueError):
                r.launch_sealed(THREAD)
            r.hook(dict(self.event, hook_event_name='Stop'))
            launch.assert_called_once_with(THREAD)
        self.assertEqual(result['phase'], 'launch_failed')
        self.assertEqual(result['launch_error'], {'type': 'CalledProcessError', 'returncode': 7})
        self.assertNotIn('secret', json.dumps(result))

    def test_launch_cli_dispatches_exact_thread(self):
        self.ready()
        with patch.object(r.sys, 'argv', ['rollover.py', 'launch', '--thread', THREAD]), \
                patch.object(r, 'open_terminal') as launch:
            r.main()
            launch.assert_called_once_with(THREAD)

    def test_seal_launch_cli_dispatches_flag(self):
        with patch.object(r.sys, 'argv', ['rollover.py', 'seal', '--thread', THREAD, '--launch']), \
                patch.object(r, 'seal') as seal:
            r.main()
            seal.assert_called_once_with(THREAD, launch=True)

    def test_child_missing_cli_records_sanitized_failure(self):
        self.ready()
        state = r.read(self.folder / 'state.json')
        r.save(self.folder / 'state.json', dict(state, phase='launched'))
        with patch.object(r.shutil, 'which', return_value=None):
            with self.assertRaises(ValueError):
                r.child(THREAD)
        state = r.read(self.folder / 'state.json')
        self.assertEqual(state['child_error'], {'type': 'ValueError', 'stage': 'startup'})
        self.assertEqual(state['phase'], 'launched')
        self.assertNotIn('child_claimed', state)

    def test_child_exec_error_keeps_claim_and_records_stage(self):
        self.ready()
        state = r.read(self.folder / 'state.json')
        r.save(self.folder / 'state.json', dict(state, phase='launched'))
        with patch.object(r.shutil, 'which', return_value='/bin/codex'), \
                patch.object(r.os, 'execve', side_effect=OSError(13, 'secret-path')):
            with self.assertRaises(OSError):
                r.child(THREAD)
        state = r.read(self.folder / 'state.json')
        self.assertEqual(state['child_error'], {'type': 'PermissionError', 'errno': 13, 'stage': 'exec'})
        self.assertTrue(state['child_claimed'])
        self.assertNotIn('secret', json.dumps(state))

    def test_child_uses_fresh_session_normal_sandbox_and_quoted_prompt(self):
        self.ready()
        state = r.read(self.folder / 'state.json')
        state['phase'] = 'launched'
        r.save(self.folder / 'state.json', state)
        with patch.object(r.shutil, 'which', return_value='/bin/codex'), patch.object(r.os, 'execve') as execute:
            r.child(THREAD)
            _, args, env = execute.call_args.args
            self.assertIn('workspace-write', args)
            self.assertNotIn('resume', args)
            self.assertNotIn('fork', args)
            self.assertNotIn('--dangerously-bypass-approvals-and-sandbox', args)
            self.assertNotIn('CODEX_THREAD_ID', env)
            self.assertEqual(env['CODEX_ROLLOVER_PARENT'], THREAD)
            with self.assertRaises(ValueError):
                r.child(THREAD)

    def test_finished_terminal_ack_from_actual_prompt_once(self):
        with patch.dict(r.os.environ, {}, clear=True), patch.object(r, 'archive_parent') as archive, \
                patch.object(r, 'open_terminal') as terminal, patch.object(r.os, 'execve') as execute, \
                patch.object(r.shutil, 'which', return_value='/bin/codex'):
            self.ready(remaining=[], launch=True)
            r.hook(dict(self.event, hook_event_name='Stop'))
            terminal.assert_called_once_with(THREAD)
            r.child(THREAD)
            with self.assertRaises(ValueError):
                r.child(THREAD)
            execute.assert_called_once()
            prompt = execute.call_args.args[1][-1]
            self.assertIn('Do not restart work', prompt)
            self.meta(OTHER)
            event = dict(self.event, session_id=OTHER, hook_event_name='PreToolUse')
            r.hook(event)
            archive.assert_not_called()
            with self.transcript.open('a') as out:
                out.write(json.dumps({'type': 'event_msg', 'payload': {
                    'type': 'user_message', 'message': prompt}}) + '\n')
            r.hook(event)
            r.hook(event)
            archive.assert_called_once_with(THREAD)
            self.assertEqual(r.read(self.folder / 'state.json')['replacement_id'], OTHER)

    def test_archive_only_after_replacement_acknowledges(self):
        self.ready()
        state = r.read(self.folder / 'state.json')
        state['phase'] = 'launched'
        state['child_claimed'] = True
        r.save(self.folder / 'state.json', state)
        event = dict(self.event, session_id=OTHER, hook_event_name='SessionStart')
        with patch.dict(r.os.environ, {'CODEX_ROLLOVER_PARENT': THREAD}), \
                patch.object(r.shutil, 'which', return_value='/bin/codex'), \
                patch.object(r.subprocess, 'run') as run:
            run.return_value.returncode = 0
            r.acknowledge(event)
            run.assert_called_once_with(['/bin/codex', 'archive', THREAD], capture_output=True, timeout=10)
            r.acknowledge(event)
            self.assertEqual(run.call_count, 1)
        self.assertEqual(r.read(self.folder / 'state.json')['replacement_id'], OTHER)

    def test_daemon_acknowledges_from_handoff_prompt_without_cli_environment(self):
        self.ready()
        state = r.read(self.folder / 'state.json')
        state.update(phase='launched', child_claimed=True)
        r.save(self.folder / 'state.json', state)
        self.meta(OTHER)
        with self.transcript.open('a') as out:
            out.write(json.dumps({'type': 'response_item', 'payload': {'role': 'user',
                'content': [{'type': 'input_text', 'text': f'Continue the authorized task from {self.folder / "handoff.md"}. Read it first.'}]}}) + '\n')
        event = dict(self.event, session_id=OTHER, hook_event_name='PreToolUse')
        with patch.dict(r.os.environ, {}, clear=True), patch.object(r, 'archive_parent') as archive:
            r.acknowledge(event)
            archive.assert_called_once_with(THREAD)
        self.assertEqual(r.read(self.folder / 'state.json')['replacement_id'], OTHER)

    def test_path_traversal_rejected(self):
        with self.assertRaises(ValueError):
            r.hook(dict(self.event, session_id='../bad'))


if __name__ == '__main__':
    unittest.main()
