"""User request -> staged resource action -> real process -> execution evidence."""
import asyncio
from types import SimpleNamespace

import pytest

from ultron.agents.brain_agent import UltronBrain
from ultron.control.request_planning import validate_application_targets, explicit_launch_plan
from ultron.resources.catalog import PathPolicy, ResourceCatalog
from ultron.resources.service import ResourceService


def call(operation, target, **options):
    return {'function': {'name': 'operate_resource', 'arguments': {'operation': operation, 'target': target, **options}}}


@pytest.mark.parametrize('prompt,tool', [
    ('Run example.py.', call('run_script', 'example.py')),
    ('Please read notes.txt.', call('read', 'notes.txt')),
    ('Open notes.txt in Notepad.', call('open', 'notes.txt', editor='Notepad')),
    ('Can you access my G drive and execute Forza Horizon 6?', call('launch', 'ForzaHorizon6', root='G:\\')),
    ('Run example.py with argument hello.', call('run_script', 'example.py', arguments=['hello'])),
])
def test_current_request_allows_literal_typed_operation(prompt, tool):
    assert validate_application_targets(prompt, [tool]) is None


@pytest.mark.parametrize('prompt,tool', [
    ('Do not run example.py.', call('run_script', 'example.py')),
    ('Why can you not execute example.py?', call('run_script', 'example.py')),
    ('Search for how to run example.py.', call('run_script', 'example.py')),
    ('If the download finishes, run example.py.', call('run_script', 'example.py')),
    ('Read example.py.', call('run_script', 'example.py')),
    ('Run example.py.', call('run_script', 'different.py')),
    ('Run example.py.', call('run_script', 'example.py', arguments=['--delete'])),
    ('Open notes.txt.', call('open', 'notes.txt', editor='Notepad')),
    ('Open notes.txt.', call('open', 'notes.txt', root='G:\\private')),
    ('Launch Forza Horizon 6.', call('launch', 'ForzaHorizon5')),
    ('Run example.py.', call('remove', 'example.py')),
    ('Read किताब.txt.', call('read', 'कताब.txt')),
])
def test_unrequested_operation_target_argument_or_scope_is_rejected(prompt, tool):
    assert validate_application_targets(prompt, [tool])


def test_editor_request_is_not_parsed_as_two_application_launches():
    assert explicit_launch_plan('Open notes.txt in Notepad.') is None


def make_brain(tmp_path, monkeypatch, model_calls):
    brain = object.__new__(UltronBrain)
    brain.execution_ledger = {}
    brain.last_replay_plan = None
    brain.history = [{'role': 'system', 'content': 'test'}]
    brain.resource_service = ResourceService(ResourceCatalog(tmp_path / 'catalog.db', PathPolicy([tmp_path])))
    async def chat(**kwargs):
        return {'message': {'content': '', 'tool_calls': model_calls}}
    async def visual(*args, **kwargs):
        pass
    brain.ollama = SimpleNamespace(chat=chat)
    brain._publish_visual = visual
    monkeypatch.setattr('ultron.agents.brain_agent.create_task', lambda *a, **k: None)
    monkeypatch.setattr('ultron.agents.brain_agent.update_task', lambda *a, **k: None)
    monkeypatch.setattr('ultron.agents.brain_agent.EXECUTION_MIN_HOLD_SEC', 0)
    return brain


def test_polite_script_bypasses_model_and_preserves_target(tmp_path, monkeypatch):
    brain = make_brain(tmp_path, monkeypatch, [])
    async def forbidden_model(**kwargs):
        pytest.fail('Explicit polite script request must not reach the model')
    brain.ollama.chat = forbidden_model
    async def run():
        _, actions = await brain.process_intent('Okay, can you run Ultron smoke script?', 'polite')
        assert len(actions) == 1
        assert actions[0].name == 'operate_resource:run_script:Ultron smoke script'
    asyncio.run(run())


def test_model_extension_correction_never_stages_execution(tmp_path, monkeypatch):
    brain = make_brain(tmp_path, monkeypatch, [call('run_script', 'report.py')])
    async def run():
        _, actions = await brain.process_intent('Run report.py5.', 'extension')
        assert actions == []
    asyncio.run(run())


def test_script_is_staged_then_completed_from_real_exit_code(tmp_path, monkeypatch):
    script = tmp_path / 'sample.py'
    marker = tmp_path / 'ran.txt'
    script.write_text('from pathlib import Path; Path("ran.txt").write_text("done"); print("finished")')
    brain = make_brain(tmp_path, monkeypatch, [call('run_script', str(script))])
    async def run():
        _, actions = await brain.process_intent(f'Run {script}', 'task')
        assert len(actions) == 1
        assert not marker.exists()
        success, error = await brain._run_pending_actions(actions, 'task')
        assert success and error is None
        assert marker.read_text() == 'done'
        evidence = brain.execution_ledger['task'][0]
        assert evidence['exitCode'] == 0
        assert evidence['stdout'].strip() == 'finished'
        assert brain._compose_execution_response('task') == f'Completed: {script}.'
    asyncio.run(run())


def test_nonzero_script_never_produces_completion_claim(tmp_path, monkeypatch):
    script = tmp_path / 'failure.py'; script.write_text('raise SystemExit(9)')
    brain = make_brain(tmp_path, monkeypatch, [call('run_script', str(script))])
    async def run():
        _, actions = await brain.process_intent(f'Run {script}', 'task')
        success, error = await brain._run_pending_actions(actions, 'task')
        assert not success and '9' in error
        assert 'Could not complete' in brain._compose_execution_response('task')
        assert 'Completed:' not in brain._compose_execution_response('task')
    asyncio.run(run())


def test_missing_plan_does_not_invent_permission_restrictions(tmp_path, monkeypatch):
    brain = make_brain(tmp_path, monkeypatch, [])
    async def refusal(**kwargs):
        return {'message': {'content': 'I cannot access your files due to security restrictions.'}}
    brain.ollama.chat = refusal
    async def run():
        reply, actions = await brain.process_intent('Please execute my custom game.', 'task')
        assert not actions and brain.last_plan_error
        assert 'security restrictions' not in reply
        assert 'validated execution plan' in reply
    asyncio.run(run())


def test_duplicate_catalog_name_never_launches_a_candidate(tmp_path, monkeypatch):
    for folder in ['one', 'two']:
        directory = tmp_path / folder; directory.mkdir()
        (directory / 'game.exe').write_text('placeholder')
    brain = make_brain(tmp_path, monkeypatch, [call('launch', 'game')])
    brain.resource_service.catalog.index(tmp_path)
    def unexpected(*a, **kw):
        raise AssertionError('Ambiguous targets must not reach the OS adapter')
    brain.resource_service.adapter.launch = unexpected
    async def run():
        _, actions = await brain.process_intent('Launch game.', 'task')
        success, error = await brain._run_pending_actions(actions, 'task')
        assert not success and 'Multiple exact matches' in error
        assert 'Candidates:' in brain._compose_execution_response('task')
    asyncio.run(run())


def test_known_application_plan_still_uses_existing_broker(tmp_path, monkeypatch):
    brain = make_brain(tmp_path, monkeypatch, [])
    targets = []
    async def open_resource(target, **kwargs):
        targets.append(target)
        return SimpleNamespace(success=True, message='running', error=None, data={'verification': {'running': True}})
    brain.capabilities = SimpleNamespace(open_resource=open_resource, resources=SimpleNamespace(resolve=lambda target: SimpleNamespace(kind="application")))
    async def run():
        _, actions = await brain.process_intent('Open calculator.', 'task')
        assert not targets
        success, _ = await brain._run_pending_actions(actions, 'task')
        assert success and targets == ['Calculator']
        assert brain._compose_execution_response('task') == 'Opened and verified: Calculator.'
    asyncio.run(run())


def test_actual_spoken_script_runs_exact_catalog_name_without_model(tmp_path, monkeypatch):
    script = tmp_path / 'ultron_smoke_script.py'
    script.write_text('print("correct script")')
    brain = make_brain(tmp_path, monkeypatch, [])
    brain.resource_service.catalog.index(tmp_path)
    async def forbidden(**kwargs):
        raise AssertionError('This complete literal request must not invoke the model')
    brain.ollama.chat = forbidden
    async def run():
        _, actions = await brain.process_intent('run Ultron smoke script.', 'task')
        assert len(actions) == 1 and not brain.last_plan_error
        success, error = await brain._run_pending_actions(actions, 'task')
        assert success and error is None
        assert brain.execution_ledger['task'][0]['stdout'].strip() == 'correct script'
    asyncio.run(run())


def test_actual_misheard_editor_request_never_reaches_model(tmp_path, monkeypatch):
    brain = make_brain(tmp_path, monkeypatch, [])
    async def forbidden(**kwargs):
        raise AssertionError('Ambiguous editor request must stop before model selection')
    brain.ollama.chat = forbidden
    async def run():
        reply, actions = await brain.process_intent('Open Ultron smoke note and not pad.', 'task')
        assert not actions and brain.last_plan_error
        assert 'Notepad' in reply and 'Forza' not in reply
    asyncio.run(run())


@pytest.mark.parametrize('prompt', ['Okay, sure. Thank you.', 'Yes, thanks.',
    'Are there any errors?', 'How is your technology stack that you are built on?'])
def test_local_replies_do_not_infer_or_create_tasks(tmp_path, monkeypatch, prompt):
    brain = make_brain(tmp_path, monkeypatch, [])
    async def forbidden(**kwargs):
        pytest.fail('Local replies must not call the model')
    def forbidden_task(*args, **kwargs):
        pytest.fail('Local replies must not overwrite task evidence')
    brain.ollama.chat = forbidden
    monkeypatch.setattr('ultron.agents.brain_agent.create_task', forbidden_task)
    monkeypatch.setattr('ultron.agents.brain_agent.get_latest_task', lambda: None)
    reply, actions = asyncio.run(brain.process_intent(prompt, 'local'))
    assert reply and actions == []
    assert brain.last_replay_plan is None


def test_health_reply_reports_failure_without_global_health_claim(tmp_path, monkeypatch):
    brain = make_brain(tmp_path, monkeypatch, [])
    monkeypatch.setattr('ultron.agents.brain_agent.get_latest_task', lambda: {
        'status': 'failed', 'prompt': 'Open example', 'error_text': 'Application missing'})
    reply = brain._compose_local_reply('Are there any errors?')
    assert 'not run a full system health check' in reply
    assert 'failed' in reply and 'Application missing' in reply
    assert 'No errors detected' not in reply


def test_stack_reply_uses_configured_model(tmp_path, monkeypatch):
    brain = make_brain(tmp_path, monkeypatch, [])
    monkeypatch.setattr('ultron.agents.brain_agent.MODEL_NAME', 'test-model')
    reply = brain._compose_local_reply('What model are you using?')
    assert 'test-model' in reply and 'Ollama' in reply and 'NATS' in reply
    assert 'not disclosed' not in reply


def test_plain_answer_uses_one_model_call_and_retains_history(tmp_path, monkeypatch):
    brain = make_brain(tmp_path, monkeypatch, [])
    calls = []
    async def chat(**kwargs):
        calls.append(kwargs)
        return {'message': {'content': 'A queue stores items for processing.', 'tool_calls': []}}
    brain.ollama.chat = chat
    reply, actions = asyncio.run(brain.process_intent('What is a queue?', 'question'))
    assert len(calls) == 1 and actions == []
    assert reply == 'A queue stores items for processing.'
    assert brain.history[-1] == {'role': 'assistant', 'content': reply}


def test_read_tool_still_gets_followup_with_evidence(tmp_path, monkeypatch):
    brain = make_brain(tmp_path, monkeypatch, [])
    calls = []
    (tmp_path / 'note.txt').write_text('Actual note contents')
    async def chat(**kwargs):
        calls.append(kwargs)
        assert kwargs['diagnostic_phase'] == 'followup'
        assert any(m['role'] == 'tool' and 'Actual note contents' in m['content']
                   for m in kwargs['messages'])
        return {'message': {'content': 'The note says: Actual note contents'}}
    brain.ollama.chat = chat
    reply, actions = asyncio.run(brain.process_intent(f'Read {tmp_path / "note.txt"}', 'read'))
    assert len(calls) == 1 and actions == []
    assert 'Actual note contents' in reply


@pytest.mark.parametrize('prompt', ['Okay, are there any errors?', 'technology stack.',
                                   'What is my uptime?'])
def test_grounded_variants_do_not_call_model(tmp_path, monkeypatch, prompt):
    brain = make_brain(tmp_path, monkeypatch, [])
    async def forbidden(**kwargs):
        pytest.fail('Grounded requests must not call a model')
    brain.ollama.chat = forbidden
    monkeypatch.setattr('ultron.agents.brain_agent.get_latest_task', lambda: None)
    reply, actions = asyncio.run(brain.process_intent(prompt, 'grounded'))
    assert reply and not actions
    assert 'proprietary' not in reply and 'No errors detected' not in reply


def test_model_selected_telemetry_is_reported_without_invented_followup(tmp_path, monkeypatch):
    brain = make_brain(tmp_path, monkeypatch, [])
    calls = []
    async def chat(**kwargs):
        calls.append(kwargs)
        assert len(calls) == 1
        return {'message': {'content': '', 'tool_calls': [
            {'function': {'name': 'get_system_telemetry', 'arguments': {}}}]}}
    brain.ollama.chat = chat
    monkeypatch.setattr('ultron.agents.brain_agent.collect_telemetry', lambda: {
        'cpu_percent': 5, 'memory_percent': 90, 'uptime_seconds': 3600,
        'battery_percent': 80, 'power_plugged': True})
    reply, actions = asyncio.run(brain.process_intent('How long has this computer been running?', 'telemetry'))
    assert '1 hour' in reply and 'Battery: 80%' in reply and 'Power: plugged in' in reply
    assert len(calls) == 1 and not actions


@pytest.mark.parametrize('connected', [True, False, None])
def test_live_error_phrase_uses_status_evidence_without_model(tmp_path, monkeypatch, connected):
    brain = make_brain(tmp_path, monkeypatch, [])
    brain.nc = SimpleNamespace(is_connected=connected)
    monkeypatch.setattr('ultron.agents.brain_agent.get_latest_task', lambda: {
        'task_id': 'failed-task', 'status': 'failed', 'error_text': 'File missing'})
    async def forbidden(**kwargs):
        pytest.fail('Known health question should not infer')
    brain.ollama.chat = forbidden
    reply, actions = asyncio.run(brain.process_intent('Okay, and are there any errors?', 'health'))
    assert 'File missing' in reply and 'failed' in reply and not actions
    expected = 'connected' if connected is True else 'disconnected' if connected is False else 'unknown'
    assert f'NATS connection is {expected}' in reply
    assert 'microphone and speaker health are unverified' in reply


def test_model_health_tool_excludes_current_request_and_skips_synthesis(tmp_path, monkeypatch):
    brain = make_brain(tmp_path, monkeypatch, [])
    calls = []
    async def chat(**kwargs):
        calls.append(kwargs)
        assert len(calls) == 1
        return {'message': {'content': '', 'tool_calls': [
            {'function': {'name': 'get_runtime_status', 'arguments': {}}}]}}
    def latest(exclude_task_id=None):
        assert exclude_task_id == 'health-question'
        return {'status': 'failed', 'error_text': 'Previous execution failed'}
    monkeypatch.setattr('ultron.agents.brain_agent.get_latest_task', latest)
    brain.ollama.chat = chat
    reply, actions = asyncio.run(brain.process_intent('Check whether Ultron has a problem.', 'health-question'))
    assert 'Previous execution failed' in reply and len(calls) == 1 and not actions
    assert 'another method' not in reply


def test_uptime_only_reply_omits_unrequested_metrics(tmp_path, monkeypatch):
    brain = make_brain(tmp_path, monkeypatch, [])
    monkeypatch.setattr('ultron.agents.brain_agent.collect_telemetry', lambda: {
        'uptime_seconds': 116880, 'cpu_percent': 1, 'memory_percent': 87,
        'battery_percent': 80, 'power_plugged': True})
    reply, actions = asyncio.run(brain.process_intent('What is my uptime?', 'uptime'))
    assert reply == 'System uptime: 1 day, 8 hours, 28 minutes.'
    assert not actions


def test_health_db_failure_is_explicit(tmp_path, monkeypatch):
    brain = make_brain(tmp_path, monkeypatch, [])
    def fail():
        raise OSError('private database details')
    monkeypatch.setattr('ultron.agents.brain_agent.get_latest_task', fail)
    reply = brain._compose_local_reply('Are there any errors?')
    assert 'task history is unavailable' in reply
    assert 'private database' not in reply


@pytest.mark.parametrize('prompt', [
    'Okay then, can you open calculator and file explorer for me?',
    'Can you open the calculator and file explorer?',
    'Please open the calculator and the file explorer.',
])
def test_support_bundle_app_requests_bypass_model(tmp_path, monkeypatch, prompt):
    brain = make_brain(tmp_path, monkeypatch, [])
    async def forbidden(**kwargs):
        pytest.fail('Known application list must not require model inference')
    brain.ollama.chat = forbidden
    _, actions = asyncio.run(brain.process_intent(prompt, 'apps'))
    assert [a.name for a in actions] == ['open_application:Calculator', 'open_application:File Explorer']


def test_support_bundle_uptime_paraphrase_is_concise(tmp_path, monkeypatch):
    brain = make_brain(tmp_path, monkeypatch, [])
    monkeypatch.setattr('ultron.agents.brain_agent.collect_telemetry', lambda: {'uptime_seconds': 3600})
    assert brain._compose_local_reply('Where is my uptime?') == 'System uptime: 1 hour.'


def test_model_can_request_uptime_only(tmp_path, monkeypatch):
    brain = make_brain(tmp_path, monkeypatch, [
        {'function': {'name': 'get_system_telemetry', 'arguments': {'metric': 'uptime'}}}])
    monkeypatch.setattr('ultron.agents.brain_agent.collect_telemetry', lambda: {'uptime_seconds': 60, 'cpu_percent': 5})
    reply, actions = asyncio.run(brain.process_intent('How long has this computer been running?', 'uptime-model'))
    assert reply == 'System uptime: 1 minute.' and not actions


def test_garbled_live_transcript_cannot_stage_hallucinated_apps(tmp_path, monkeypatch):
    calls = [{'function': {'name': 'open_application', 'arguments': {'app_name': name}}}
             for name in ['File Explorer', 'Calculator', 'Two things']]
    brain = make_brain(tmp_path, monkeypatch, calls)
    reply, actions = asyncio.run(brain.process_intent('Annual pull, file explorer, calculator and two things.', 'garbled-live'))
    assert actions == [] and brain.last_plan_error
    assert 'No actions were started' in reply


def test_model_list_preflights_unknown_app_before_any_launch(tmp_path, monkeypatch):
    calls = [{'function': {'name': 'open_application', 'arguments': {'app_name': name}}}
             for name in ['Calculator', 'MissingApp']]
    brain = make_brain(tmp_path, monkeypatch, calls)
    launched = []
    def resolve(target):
        if target == 'MissingApp':
            raise ValueError('not installed')
        return SimpleNamespace(kind='application')
    async def open_resource(target, **kwargs):
        launched.append(target)
    brain.capabilities = SimpleNamespace(open_resource=open_resource, resources=SimpleNamespace(resolve=resolve))
    async def run():
        _, actions = await brain.process_intent('Run calculator and MissingApp.', 'unknown-live')
        assert len(actions) == 2
        ok, error = await brain._run_pending_actions(actions, 'unknown-live')
        assert not ok and 'No actions were started' in error
        assert launched == []
    asyncio.run(run())


def test_movie_request_prepares_then_dispatches_unique_local_file(tmp_path, monkeypatch):
    from ultron.resources import file_workflow
    folder = tmp_path / 'Downloads'
    folder.mkdir()
    movie = folder / 'Supergirl.2026.mp4'
    movie.write_bytes(b'fixture')
    monkeypatch.setattr(file_workflow, 'known_folder', lambda name: folder)
    brain = make_brain(tmp_path, monkeypatch, [])
    opened = []
    brain.resource_service.adapter = SimpleNamespace(open=lambda path, editor=None: opened.append(str(path)))
    async def forbidden_model(**kwargs):
        pytest.fail('Scoped file request should not need model inference')
    brain.ollama.chat = forbidden_model
    async def run():
        _, actions = await brain.process_intent('Play the movie Supergirl from my downloads folder.', 'movie')
        assert len(actions) == 1 and opened == []
        ok, error = await brain._run_pending_actions(actions, 'movie')
        assert ok and not error and opened == [str(movie)]
        assert brain._compose_execution_response('movie') == 'Dispatched: Supergirl.'
    asyncio.run(run())


def setup_file_choices(tmp_path, monkeypatch):
    from ultron.resources import file_workflow
    folder = tmp_path / 'Downloads'
    folder.mkdir()
    for name in ['Supergirl.2026.mp4', 'Supergirl.2025.mp4']:
        (folder / name).write_bytes(b'fixture')
    monkeypatch.setattr(file_workflow, 'known_folder', lambda name: folder)
    brain = make_brain(tmp_path, monkeypatch, [])
    opened = []
    brain.resource_service.adapter = SimpleNamespace(open=lambda path, editor=None: opened.append(str(path)))
    return brain, folder, opened


def test_numbered_file_followup_is_single_use_and_uses_offered_order(tmp_path, monkeypatch):
    brain, folder, opened = setup_file_choices(tmp_path, monkeypatch)
    async def run():
        _, actions = await brain.process_intent('Play Supergirl from Downloads.', 'search')
        ok, message = await brain._run_pending_actions(actions, 'search')
        assert not ok and '1. Supergirl.2025.mp4' in message and not opened
        _, actions = await brain.process_intent('Open the second one.', 'choice')
        assert len(actions) == 1
        ok, _ = await brain._run_pending_actions(actions, 'choice')
        assert ok and opened == [str(folder / 'Supergirl.2026.mp4')]
        reply, actions = await brain.process_intent('Open the second one.', 'again')
        assert not actions and 'no current file choice' in reply
    asyncio.run(run())


@pytest.mark.parametrize('mode', ['expired', 'changed', 'unrelated', 'cancelled'])
def test_file_followup_cannot_use_stale_or_changed_candidates(tmp_path, monkeypatch, mode):
    brain, folder, opened = setup_file_choices(tmp_path, monkeypatch)
    async def run():
        _, actions = await brain.process_intent('Play Supergirl from Downloads.', 'search')
        await brain._run_pending_actions(actions, 'search')
        if mode == 'expired':
            brain._file_selection['expires'] = 0
        elif mode == 'changed':
            (folder / 'Supergirl.2025.mp4').write_bytes(b'changed')
        else:
            await brain.process_intent('cancel' if mode == 'cancelled' else 'Thank you.', 'intervening')
        _, actions = await brain.process_intent('Open the first one.', 'choice')
        if actions:
            ok, _ = await brain._run_pending_actions(actions, 'choice')
            assert not ok
        assert not opened
    asyncio.run(run())


def test_sequence_preflights_all_files_before_opening_any(tmp_path, monkeypatch):
    brain, folder, opened = setup_file_choices(tmp_path, monkeypatch)
    (folder / 'report.pdf').write_bytes(b'test')
    async def run():
        _, actions = await brain.process_intent('Open report.pdf from Downloads then play Supergirl from Downloads.', 'batch')
        assert len(actions) == 2
        ok, _ = await brain._run_pending_actions(actions, 'batch')
        assert not ok and not opened
        assert getattr(brain, '_file_selection', None) is None
    asyncio.run(run())


def test_sequence_stops_after_execution_failure(tmp_path, monkeypatch):
    brain, folder, opened = setup_file_choices(tmp_path, monkeypatch)
    for name in ['a.pdf', 'b.pdf']:
        (folder / name).write_bytes(b'test')
    def fail(path, editor=None):
        opened.append(str(path))
        raise RuntimeError('test OS refusal')
    brain.resource_service.adapter = SimpleNamespace(open=fail)
    async def run():
        _, actions = await brain.process_intent('Open a.pdf from Downloads then open b.pdf from Downloads.', 'batch')
        assert len(actions) == 2
        ok, _ = await brain._run_pending_actions(actions, 'batch')
        assert not ok and opened == [str(folder / 'a.pdf')]
        assert brain.execution_ledger['batch'][1]['state'] == 'not_started'
    asyncio.run(run())


def test_ordered_files_dispatch_in_order_without_model(tmp_path, monkeypatch):
    brain, folder, opened = setup_file_choices(tmp_path, monkeypatch)
    for name in ['a.pdf', 'b.pdf']:
        (folder / name).write_bytes(b'test')
    async def forbidden(**kwargs):
        pytest.fail('Explicit ordered request must not invoke model')
    brain.ollama.chat = forbidden
    async def run():
        _, actions = await brain.process_intent('Open b.pdf from Downloads then open a.pdf from Downloads.', 'ordered')
        assert not opened
        ok, _ = await brain._run_pending_actions(actions, 'ordered')
        assert ok and opened == [str(folder / 'b.pdf'), str(folder / 'a.pdf')]
    asyncio.run(run())


@pytest.mark.parametrize('choice_prompt', ['Open the fifth one.', 'Open the second one and delete the first.'])
def test_unoffered_or_compound_choice_does_not_dispatch(tmp_path, monkeypatch, choice_prompt):
    brain, folder, opened = setup_file_choices(tmp_path, monkeypatch)
    async def run():
        _, actions = await brain.process_intent('Play Supergirl from Downloads.', 'search')
        await brain._run_pending_actions(actions, 'search')
        _, actions = await brain.process_intent(choice_prompt, 'choice')
        assert not actions and not opened
    asyncio.run(run())


@pytest.mark.parametrize('prompt,expected', [
    ('check my emails', 'Not connected'),
    ('Can you brief me about my latest email updates?', 'Not connected'),
    ('Is there any later latest calendar updates?', 'Not connected'),
    ('Check my calendar next week', 'cached email importance counts'),
    ('Delete my emails', 'cannot send, delete or change email'),
    ('check my calendar', 'Not connected'),
    ('What time is it?', 'local time'),
    ("What is today's date?", 'local date'),
    ('How much disk space is free?', 'Other volumes were not checked'),
    ('What can you do?', 'events and reminders in my own Google calendar'),
])
def test_local_facts_never_call_model_or_stage_actions(tmp_path, monkeypatch, prompt, expected):
    brain = make_brain(tmp_path, monkeypatch, [])
    from ultron.control.google_updates import GoogleUpdates
    brain.google_updates = GoogleUpdates(tmp_path)
    async def forbidden(**kwargs):
        pytest.fail('Local facts must not invoke model')
    brain.ollama.chat = forbidden
    reply, actions = asyncio.run(brain.process_intent(prompt, 'local-facts'))
    assert expected in reply and not actions


@pytest.mark.parametrize('prompt', ['What all tasks can you do for me?',
    'Give me calendar updates as well as what are my system stats'])
def test_composed_facts_never_invoke_planner(tmp_path, monkeypatch, prompt):
    brain = make_brain(tmp_path, monkeypatch, [])
    brain.google_updates = SimpleNamespace(spoken_reply=lambda kind: 'Calendar sync is unavailable.')
    monkeypatch.setattr('ultron.control.read_requests.collect_telemetry', lambda: {'cpu_percent': 8})
    async def forbidden(**kwargs): pytest.fail('facts reached model')
    brain.ollama.chat = forbidden
    reply, actions = asyncio.run(brain.process_intent(prompt, 'composed-facts'))
    assert not actions
    if 'calendar' in prompt:
        assert 'unavailable' in reply and 'CPU: 8%' in reply
    else:
        assert 'named applications' in reply and 'Script Execution' not in reply


def test_youtube_playback_bypasses_model_and_uses_verified_ledger(tmp_path, monkeypatch):
    from ultron.control.youtube_playback import PlaybackResult
    brain = make_brain(tmp_path, monkeypatch, [])
    called = []
    async def forbidden_model(**kwargs):
        pytest.fail('Explicit playback must not reach the model')
    async def play(query):
        called.append(query)
        return PlaybackResult(True, data={'state':'verified', 'verification':{'playing':True}})
    brain.ollama.chat = forbidden_model
    brain.youtube_playback = SimpleNamespace(play=play, clear_choice=lambda: None)
    async def run():
        _, actions = await brain.process_intent('Can you play Never Gonna Give You Up by Rick Astley on YouTube?', 'song')
        assert len(actions) == 1 and not called
        success, error = await brain._run_pending_actions(actions, 'song')
        assert success and error is None
        assert called == ['Never Gonna Give You Up by Rick Astley']
        assert brain._compose_execution_response('song').startswith('YouTube playback verified:')
    asyncio.run(run())


@pytest.mark.parametrize('prompt,name', [
    ('Can you play the song Sunflower by Post Malone?', 'play_youtube:Sunflower by Post Malone'),
    ('looking for the song save your tears by the weekend and play it for me on youtube.', 'play_youtube:save your tears by The Weeknd'),
    ('Play Sunflower by Post Malone on Spotify', 'open_spotify_search:Sunflower by Post Malone'),
])
def test_music_routes_without_model_and_only_stages(tmp_path, monkeypatch, prompt, name):
    monkeypatch.setattr(
        'ultron.agents.brain_agent.spotify_configured',
        lambda: False,
    )
    brain = make_brain(tmp_path, monkeypatch, [])
    async def forbidden(**kw):
        pytest.fail('Named music shortcut should not call the model')
    brain.ollama.chat = forbidden
    reply, actions = asyncio.run(brain.process_intent(prompt, 'music'))
    assert [a.name for a in actions] == [name]
    assert 'verified' in reply.lower() or 'staged' in reply.lower()


def test_capability_paraphrase_bypasses_model(tmp_path, monkeypatch):
    brain = make_brain(tmp_path, monkeypatch, [])
    async def forbidden(**kw):
        pytest.fail('Capability inventory should not call the model')
    brain.ollama.chat = forbidden
    reply, actions = asyncio.run(brain.process_intent('What all capabilities do you have?', 'capabilities'))
    assert not actions and 'YouTube' in reply and 'Spotify' in reply


def test_music_choice_uses_observed_target_once_and_clears_on_other_request(tmp_path, monkeypatch):
    import time
    from ultron.control.youtube_playback import YouTubePlayback, PlaybackResult
    brain = make_brain(tmp_path, monkeypatch, [])
    player = brain.youtube_playback = YouTubePlayback()
    choice = dict(query='test song', title='Observed Song', url='https://www.youtube.com/watch?v=abcdefghijk', expires=time.monotonic() + 120)
    seen = []
    async def play(query, *, selected):
        seen.append(selected); return PlaybackResult(True)
    player.play = play
    async def run():
        player.choice = choice
        _, actions = await brain.process_intent('Play the first result.', 'choice')
        assert len(actions) == 1 and not seen
        await actions[0].execute()
        assert seen == [choice]
        reply, actions = await brain.process_intent('Play the first result.', 'again')
        assert not actions and 'no current' in reply
        player.choice = choice
        await brain.process_intent('What can you do?', 'unrelated')
        assert player.choice is None
    asyncio.run(run())


def test_verbose_first_result_followup_does_not_become_web_search(tmp_path, monkeypatch):
    brain = make_brain(tmp_path, monkeypatch, [])
    async def forbidden(**kw):
        pytest.fail('A result-selection followup must not turn into general web search')
    brain.ollama.chat = forbidden
    reply, actions = asyncio.run(brain.process_intent(
        'Play the first result that you get, that is the savior tier song by The Weeknd and official music video, play by the same artist.', 'followup'))
    assert not actions and 'play the first result' in reply


@pytest.mark.parametrize('state', ['verified', 'dispatched'])
def test_connected_spotify_stages_then_reports_observed_result(tmp_path, monkeypatch, state):
    from ultron.control.youtube_playback import PlaybackResult
    brain = make_brain(tmp_path, monkeypatch, [])
    module = __import__(brain.__class__.__module__, fromlist=['spotify_configured'])
    monkeypatch.setattr(module, 'spotify_configured', lambda: True)
    calls = []
    message = 'Spotify is playing Sunflower.' if state == 'verified' else 'Spotify accepted the request, but playback was not confirmed.'
    def perform(**kwargs):
        calls.append(kwargs)
        return PlaybackResult(True, message=message, data={'state': state, 'verification': {'spotify_state': True} if state == 'verified' else 'not_observable'})
    monkeypatch.setattr(module, 'SpotifyClient', lambda: SimpleNamespace(perform=perform))
    async def forbidden(**kwargs):
        pytest.fail('Spotify command reached the model')
    brain.ollama.chat = forbidden
    async def run():
        _, actions = await brain.process_intent('Play Sunflower by Post Malone', 'spotify-song')
        assert len(actions) == 1 and not calls
        success, error = await brain._run_pending_actions(actions, 'spotify-song')
        assert success and error is None
        assert calls == [{'action': 'play', 'query': 'Sunflower by Post Malone'}]
        assert brain._compose_execution_response('spotify-song') == message
        _, youtube = await brain.process_intent('Play Sunflower by Post Malone on YouTube', 'youtube-song')
        assert youtube[0].name.startswith('play_youtube:')
    asyncio.run(run())


def test_spotify_compound_opens_app_before_playback_and_generic_request_clarifies(tmp_path, monkeypatch):
    from ultron.control.youtube_playback import PlaybackResult
    brain = make_brain(tmp_path, monkeypatch, [])
    module = __import__(brain.__class__.__module__, fromlist=['spotify_configured'])
    monkeypatch.setattr(module, 'spotify_configured', lambda: True)
    calls = []
    async def open_app(name, **kw):
        calls.append(('open', name))
        return SimpleNamespace(success=True)
    def perform(**kw):
        calls.append(('play', kw['query']))
        return PlaybackResult(True, message='Spotify accepted playback.', data={'state':'dispatched', 'verification':'not_observable'})
    brain.capabilities = SimpleNamespace(open_resource=open_app)
    monkeypatch.setattr(module, 'SpotifyClient', lambda: SimpleNamespace(perform=perform))
    async def forbidden(**kw): pytest.fail('Music command reached model')
    brain.ollama.chat = forbidden
    async def run():
        reply, actions = await brain.process_intent('Can you play the song now?', 'generic')
        assert not actions and not calls and 'title and artist' in reply
        _, actions = await brain.process_intent('Open Spotify and search for save your tears by weekend and play it.', 'compound')
        assert not calls
        success, error = await brain._run_pending_actions(actions, 'compound')
        assert success and error is None
        assert calls == [('open', 'Spotify'), ('play', 'save your tears by The Weeknd')]
    asyncio.run(run())
