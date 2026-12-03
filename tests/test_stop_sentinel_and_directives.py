'''Wave P2 Order 2A SC-01..SC-04: stop_sentinel.py Verbatim Peer Voice guard and telemetry-only PEER_DEBATE_MISSED,
telemetry_db.py peer_events, hive_recall.py directives and one-shot banner, and global constitution parity.'''
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import hive_doctor
import hive_recall
import knowledge_linter
import lessons_manager
import stop_sentinel
import telemetry_db

HOME = Path.home()
SCRIPTS = Path(telemetry_db.__file__).resolve().parent
SENTINEL = Path(stop_sentinel.__file__).resolve()
GEMINI = HOME / '.gemini' / 'config' / 'GEMINI.md'
CLAUDE = HOME / '.claude' / 'CLAUDE.md'
PEER_SKILL = HOME / '.gemini' / 'config' / 'skills' / 'hive-peer-team' / 'SKILL.md'
LIVE_MEMORY = Path(hive_recall.HIVE_ROOT_DIR) / '.agents' / 'knowledge' / 'LIVE_MEMORY.md'
QUADRANTS = ('HAPPY_PATH', 'NO_OP', 'EDGE_CONFLICT', 'FAILURE_RECOVERY')
DIRECTIVE_PREFIX = ('PEER TEAM DIRECTIVE: Workspace is on {branch}. Open a team/* branch via python '
                    'C:\\The_Hive\\scripts\\hive_team.py branch <ws> <slug> and collaborate via hive_team.py '
                    '(do not use l1_launcher.py for product code).')
RESUMEN = ('El plan esta casi cerrado. Faltan dos ajustes reales: el hash va sobre la orden y hay que bloquear '
           'el movimiento del registro del debate.')
PEER_REPLY = '## Hallazgos\nDetalle tecnico.\n\nVERDICT: REVISE\n\n## Resumen para Alan\n' + RESUMEN + '\n'
VERBATIM = 'STOP SENTINEL [VERBATIM PEER VOICE]'


def long_plan(pad=2600):
    head = ('## Diagnostico\nLa causa raiz es el timeout del proxy.\n\n## Plan de remediacion\n'
            '1. Ajustar el timeout.\n2. Reiniciar el servicio.\n3. Verificar el rollback.\n')
    return head + 'Detalle operativo. ' * (pad // 19 + 1)


def user(index):
    return {'step_index': index, 'type': 'USER_INPUT', 'content': 'pregunta'}


def run_cmd(command, cwd=None):
    args = {'CommandLine': json.dumps(command)}
    if cwd:
        args['Cwd'] = json.dumps(cwd)
    return {'name': 'run_command', 'args': args}


def planner(index, content='None', calls=None, truncated=False):
    step = {'step_index': index, 'type': 'PLANNER_RESPONSE', 'content': content, 'tool_calls': calls or []}
    if truncated:
        step['truncated_fields'] = ['content']
    return step


def write_jsonl(path, steps):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(''.join(json.dumps(step) + '\n' for step in steps), encoding='ascii')
    return path


def discuss(ws):
    return run_cmd('python C:\\The_Hive\\scripts\\hive_team.py discuss ' + str(ws) + ' --brief brief.md')


def turn(tmp_path, final, calls, name='transcript.jsonl'):
    steps = [user(0), planner(1, final, [{'name': 'view_file', 'args': {}}]), user(2)]
    steps += [planner(3 + i, 'None', [call]) for i, call in enumerate(calls)]
    steps.append(planner(3 + len(calls), final))
    return write_jsonl(tmp_path / 'logs' / name, steps)


def payload(transcript, ws, **overrides):
    data = {'terminationReason': 'NO_TOOL_CALL', 'fullyIdle': True, 'continuationActive': False,
            'transcriptPath': str(transcript), 'workspacePaths': [str(ws)]}
    data.update(overrides)
    return data


@pytest.fixture
def ws(tmp_path):
    folder = tmp_path / 'product'
    (folder / '.scratchpad').mkdir(parents=True)
    return folder


def with_reply(folder, text=PEER_REPLY):
    (folder / '.scratchpad').mkdir(parents=True, exist_ok=True)
    (folder / '.scratchpad' / 'peer_reply.md').write_text(text, encoding='ascii')
    return folder / '.scratchpad' / 'peer_reply.md'


def events():
    return telemetry_db.get_peer_events(event_type='PEER_DEBATE_MISSED')


def missed_file(folder):
    return folder / '.scratchpad' / 'peer_debate_missed.json'


def missed_turn(tmp_path, folder):
    calls = [run_cmd('git status'), run_cmd('ping 10.0.0.1'), run_cmd('type app.log')]
    return payload(turn(tmp_path, long_plan(), calls), folder)


def test_sc01_verbatim_resumen_omitted_returns_continue(tmp_path, ws):
    '''SC-01: a voluntary Stop after hive_team.py discuss whose final response omits the Resumen para Alan continues.'''
    reply = with_reply(ws)
    result = stop_sentinel.decide(payload(turn(tmp_path, 'Claude reviso el plan.', [discuss(ws)]), ws))
    assert result['decision'] == 'continue' and result['reason'].startswith(VERBATIM)
    assert str(reply) in result['reason'] and 'VERDICT: AGREE' not in result['reason']
    assert events() == []


@pytest.mark.parametrize('framing', ('plain', 'blockquote', 'bulleted_bold'))
def test_sc01_verbatim_resumen_included_allows(tmp_path, ws, framing):
    '''SC-01: the Resumen para Alan presented verbatim (any markdown framing) allows the Stop; no AGREE is required.'''
    with_reply(ws)
    shown = {'plain': RESUMEN, 'blockquote': '> ' + RESUMEN.replace('. ', '.\n> '),
             'bulleted_bold': '- **' + RESUMEN.upper() + '**'}[framing]
    final = '### Resumen para Alan (Claude)\n\n' + shown + '\n\nVERDICT: REVISE'
    assert stop_sentinel.decide(payload(turn(tmp_path, final, [discuss(ws)]), ws)) == {'decision': 'allow'}


@pytest.mark.parametrize('kind', ('product', 'os'))
def test_sc01_missed_debate_records_event_and_marker(tmp_path, kind):
    '''SC-01: 3+ tool calls and a 2500+ char multi-section plan without discuss logs one event on product and OS.'''
    folder = tmp_path / {'product': 'product', 'os': 'home/.gemini/antigravity'}[kind]
    folder.mkdir(parents=True)
    assert hive_recall.targets_hive_os(str(folder)) is (kind == 'os')
    assert stop_sentinel.decide(missed_turn(tmp_path, folder)) == {'decision': 'allow'}
    rows = events()
    assert len(rows) == 1 and rows[0]['workspace'] == str(folder) and rows[0]['tool_calls'] == 3
    assert rows[0]['response_chars'] >= 2500 and rows[0]['turn_id']
    record = json.loads(missed_file(folder).read_text(encoding='ascii'))
    assert record['surfaced'] is False and record['turn_id'] == rows[0]['turn_id']
    assert {'timestamp', 'workspace', 'tool_calls', 'response_chars'} <= set(record)


def test_sc01_recall_surfaces_banner_once_without_telemetry(tmp_path, ws):
    '''SC-01: the next PreInvocation shows [PEER DEBATE MISSED] once, marks it surfaced, and never logs telemetry.'''
    stop_sentinel.decide(missed_turn(tmp_path, ws))
    message = hive_recall.process_pre_invocation({'workspacePaths': [str(ws)]})['injectSteps'][0]['ephemeralMessage']
    assert hive_recall.PEER_DEBATE_MISSED_HEADER in message
    assert message.endswith(hive_recall.L0_POLYREPO_MANDATE + '\n' + hive_recall.L0_MULTI_SCENARIO_MANDATE)
    assert json.loads(missed_file(ws).read_text(encoding='ascii'))['surfaced'] is True
    assert len(events()) == 1


def test_sc01_directives_constitutions_and_live_memory():
    '''SC-01: recall directives, GEMINI.md, CLAUDE.md, SKILL.md and LIVE_MEMORY.md carry the broadened debate scope.'''
    assert hive_recall.PEER_TEAM_DIRECTIVE.startswith(DIRECTIVE_PREFIX)
    for token in ('read-only hive_team.py discuss', 'Sonnet default', 'Opus', '3-round diagnosis cap'):
        assert token in hive_recall.PEER_TEAM_DIRECTIVE, token
    for token in ('trivial factual lookups', '<remote_rollback>', 'discuss --order', 'order_sha256', '24h',
                  'VERDICT: AGREE', '--override-disagreement', 'stop_sentinel.py', 'PEER_DEBATE_MISSED'):
        assert token in hive_recall.L0_HARD_CONSTRAINTS, token
    mandate = hive_recall.L0_MULTI_SCENARIO_MANDATE
    for token in QUADRANTS + ('Initial State x Event -> Guard -> Action / No-Op', 'red-team', '<scenario_matrix>',
                              'hive_team.py discuss'):
        assert token in mandate, token
    docs = {path: path.read_text(encoding='ascii') for path in (GEMINI, CLAUDE, PEER_SKILL)}
    for text in docs.values():
        for token in ('remediation plan', 'order_sha256', '24h', '--override-disagreement', 'hive_git_guard.py',
                      'stop_sentinel.py', 'PEER_DEBATE_MISSED', '3-round diagnosis cap'):
            assert token in text, token
    assert len(docs[CLAUDE].splitlines()) < 200 and 'scenario_gate.py' in docs[CLAUDE]
    assert 'multi-scenario-engineering.md' in docs[CLAUDE]
    assert '3.8. **The Multi-Scenario & Anti-Happy-Path Law:**' in docs[GEMINI]
    assert '<scenario_matrix>' in docs[GEMINI] and all(item in docs[GEMINI] for item in QUADRANTS)
    for marker in hive_doctor.PARITY_MARKERS:
        assert marker in docs[GEMINI] and marker in docs[CLAUDE], marker
    assert hive_doctor.check_constitution_parity(str(HOME)) == []
    assert knowledge_linter.check_prompt_hygiene(str(CLAUDE)) == []
    raw = LIVE_MEMORY.read_bytes()
    assert raw.decode('ascii') and b'\r' not in raw
    hive_root = Path(hive_recall.HIVE_ROOT_DIR)
    for project in (None, 'GLOBAL', '3D', 'scripts'):
        capped = lessons_manager.format_live_memory(project, root=hive_root, max_bytes=2047)
        uncapped = lessons_manager.format_live_memory(project, root=hive_root, max_bytes=100000)
        assert capped == uncapped and 0 < len(capped.encode('ascii')) <= 2047, project
    assert b'[GLOBAL|peer-design-first|ALAN]' in raw and b'hive_team.py discuss' in raw and b'diagnos' in raw


@pytest.mark.parametrize('reason, expected', (
    ('NO_TOOL_CALL', True), ('no_tool_call', True), ('NoToolCall', True), ('modelstop', True), ('MODEL_STOP', True),
    (None, True), ('', True), ('MAX_STEPS', False), ('ERROR', False), ('CANCELLED', False), (7, False)))
def test_sc02_voluntary_stop_matrix(reason, expected):
    '''SC-02: only NO_TOOL_CALL, legacy modelstop, and an empty reason are voluntary; everything else is NO-OP.'''
    assert stop_sentinel.is_voluntary_stop(reason) is expected


@pytest.mark.parametrize('case', ('max_steps', 'error', 'continuation_active'))
def test_sc02_non_voluntary_and_continuation_are_noop(tmp_path, ws, case):
    '''SC-02: MAX_STEPS, ERROR, and continuationActive true allow even with an omitted Resumen or a missed debate.'''
    with_reply(ws)
    overrides = {'max_steps': {'terminationReason': 'MAX_STEPS'}, 'error': {'terminationReason': 'ERROR'},
                 'continuation_active': {'continuationActive': True, 'fullyIdle': False}}[case]
    omitted = payload(turn(tmp_path, 'Sin resumen.', [discuss(ws)], name='a.jsonl'), ws, **overrides)
    assert stop_sentinel.decide(omitted) == {'decision': 'allow'}
    missed = dict(missed_turn(tmp_path, ws), **overrides)
    assert stop_sentinel.decide(missed) == {'decision': 'allow'}
    assert events() == [] and not missed_file(ws).exists()


def test_sc02_retired_tasks_hold_and_short_answers_are_noop(tmp_path, ws):
    '''SC-02: open TASKS.md checkboxes no longer hold the Stop, and a short factual answer logs nothing.'''
    (ws / 'TASKS.md').write_text('# Tasks\n- [ ] open item one\n- [ ] open item two\n', encoding='ascii')
    calls = [run_cmd('git status'), run_cmd('git log -1'), run_cmd('type README.md')]
    short = payload(turn(tmp_path, '## Respuesta\nEl puerto es 8080.\n## Fuente\nREADME.md', calls), ws)
    assert stop_sentinel.decide(short) == {'decision': 'allow'}
    few_calls = payload(turn(tmp_path, long_plan(), calls[:2], name='b.jsonl'), ws)
    assert stop_sentinel.decide(few_calls) == {'decision': 'allow'}
    no_sections = payload(turn(tmp_path, 'plan ' * 700, calls, name='c.jsonl'), ws)
    assert stop_sentinel.decide(no_sections) == {'decision': 'allow'}
    assert events() == [] and not missed_file(ws).exists()
    source = SENTINEL.read_text(encoding='ascii')
    assert 'TASKS.md' not in source and 'OPEN_TASK_REGEX' not in source


def test_sc02_repeat_pre_invocation_and_included_resumen_are_noop(tmp_path, ws):
    '''SC-02: an already surfaced record yields no banner, and an included Resumen allows with zero telemetry.'''
    stop_sentinel.decide(missed_turn(tmp_path, ws))
    banner = hive_recall.get_peer_debate_missed_banner(str(ws))
    assert banner is not None and banner.startswith(hive_recall.PEER_DEBATE_MISSED_HEADER)
    for _ in range(2):
        assert hive_recall.get_peer_debate_missed_banner(str(ws)) is None
        message = hive_recall.process_pre_invocation({'workspacePaths': [str(ws)]})['injectSteps'][0]
        assert hive_recall.PEER_DEBATE_MISSED_HEADER not in message['ephemeralMessage']
    assert len(events()) == 1
    with_reply(ws)
    allowed = payload(turn(tmp_path, '## Resumen para Alan\n' + RESUMEN, [discuss(ws)], name='d.jsonl'), ws)
    assert stop_sentinel.decide(allowed) == {'decision': 'allow'} and len(events()) == 1


@pytest.mark.parametrize('overrides', ({'fullyIdle': False}, {'executionNum': 1}, {'executionNum': 7},
                                       {'fullyIdle': False, 'executionNum': 2}))
def test_sc03_background_and_continuation_turns_yield_allow(tmp_path, ws, overrides):
    '''SC-03: fullyIdle false or an integer executionNum > 0 yields allow at once, with an omitted Resumen or a
    missed debate, so Antigravity 2.0 reactive background-task wakeup sleeps without a Stop loop or telemetry.'''
    assert stop_sentinel.decide(dict({'terminationReason': 'NO_TOOL_CALL'}, **overrides)) == {'decision': 'allow'}
    with_reply(ws)
    omitted = payload(turn(tmp_path, 'Sin resumen.', [discuss(ws)], name='a.jsonl'), ws, **overrides)
    assert stop_sentinel.decide(omitted) == {'decision': 'allow'}
    missed = dict(missed_turn(tmp_path, ws), **overrides)
    assert stop_sentinel.decide(missed) == {'decision': 'allow'}
    assert events() == [] and not missed_file(ws).exists()


@pytest.mark.parametrize('execution_num', (True, False, 0, -1, '3', 2.5, None))
def test_sc03_non_integer_or_zero_execution_num_keeps_voluntary_checks(tmp_path, ws, execution_num):
    '''SC-03: bool True, zero, negative, string, float, and null executionNum do not bypass the fullyIdle true
    voluntary Stop checks: an omitted Resumen continues and a missed debate records one event.'''
    assert stop_sentinel.is_continuation(execution_num) is False
    with_reply(ws)
    omitted = payload(turn(tmp_path, 'Sin resumen.', [discuss(ws)], name='a.jsonl'), ws, executionNum=execution_num)
    decision = stop_sentinel.decide(omitted)
    assert decision['decision'] == 'continue' and VERBATIM in decision['reason']
    missed = dict(missed_turn(tmp_path, ws), executionNum=execution_num)
    assert stop_sentinel.decide(missed) == {'decision': 'allow'} and len(events()) == 1


@pytest.mark.parametrize('sibling, expected', (('full', 'allow'), ('absent', 'continue')))
def test_sc03_truncated_response_falls_back_to_full_transcript(tmp_path, ws, sibling, expected):
    '''SC-03: a truncated compact PLANNER_RESPONSE is read from transcript_full.jsonl by step_index.'''
    with_reply(ws)
    full_text = '## Revision\n' + 'Contexto largo. ' * 300 + '\n## Resumen para Alan\n' + RESUMEN
    compact = full_text[:400] + '\n<truncated 4000 bytes>\n' + full_text[-60:]
    steps = [user(0), planner(1, 'None', [discuss(ws)]), planner(2, compact, truncated=True)]
    transcript = write_jsonl(tmp_path / 'logs' / 'transcript.jsonl', steps)
    if sibling == 'full':
        write_jsonl(tmp_path / 'logs' / 'transcript_full.jsonl',
                    [user(0), planner(1, 'None', [discuss(ws)]), planner(2, full_text)])
    assert stop_sentinel.decide(payload(transcript, ws))['decision'] == expected


def test_sc03_double_encoded_command_lines_are_decoded(tmp_path, ws):
    '''SC-03: JSON-encoded CommandLine strings and JSON-string args resolve the discuss workspace positional.'''
    command = 'python C:\\The_Hive\\scripts\\hive_team.py discuss ' + str(ws) + ' --brief b.md --json'
    calls = [run_cmd(command), {'name': 'run_command', 'args': json.dumps({'CommandLine': json.dumps(command)})},
             run_cmd('python C:\\The_Hive\\scripts\\hive_team.py discuss . --brief b.md', cwd=str(ws))]
    count, targets = stop_sentinel.inspect_tool_calls([planner(1, 'None', calls)])
    assert count == 3 and [os.path.normcase(target) for target in targets] == [os.path.normcase(str(ws))] * 3
    flags_first = ('git status; python hive_team.py discuss --brief=b.md --model opus --kind structural '
                   '--order "C:\\o.txt" --allow-edits "C:\\My Ws" && echo done')
    assert stop_sentinel.discuss_targets(flags_first) == ['C:\\My Ws']
    assert stop_sentinel.discuss_targets('python hive_team.py finish C:\\ws --merge') == []
    assert stop_sentinel.discuss_targets('python hive_team.py discuss --brief b.md') == ['']
    for prose in ('python C:\\The_Hive\\scripts\\hive_team.py discuss --help; git status',
                  "Select-String -Pattern 'hive_team.py discuss' app.log"):
        assert stop_sentinel.discuss_targets(prose) == [], prose
    summary = {'name': 'run_command', 'args': {'CommandLine': json.dumps('git status'),
                                               'TaskSummary': 'Inspect hive_team.py discuss ' + str(ws)}}
    assert stop_sentinel.inspect_tool_calls([planner(1, 'None', [summary])]) == (1, [])


def test_sc03_duplicate_stops_dedupe_to_one_row(tmp_path, ws):
    '''SC-03: repeated Stop invocations for the same turn keep one DB row and never re-arm a surfaced banner.'''
    missed = missed_turn(tmp_path, ws)
    assert stop_sentinel.decide(missed) == {'decision': 'allow'}
    assert hive_recall.get_peer_debate_missed_banner(str(ws)) is not None
    for _ in range(2):
        assert stop_sentinel.decide(missed) == {'decision': 'allow'}
    assert len(events()) == 1
    assert hive_recall.get_peer_debate_missed_banner(str(ws)) is None
    first = telemetry_db.record_peer_event('PEER_DEBATE_MISSED', str(ws), turn_id='t-1')
    assert telemetry_db.record_peer_event('PEER_DEBATE_MISSED', str(ws), turn_id='t-1') == first
    telemetry_db.record_peer_event('PEER_DEBATE_MISSED', str(ws), turn_id='t-1', dedupe=False)
    assert len(events()) == 3


@pytest.mark.parametrize('reply', ('## Notas\nSin resumen aqui.\nVERDICT: AGREE\n', '## Resumen para Alan\nOk.\n'))
def test_sc03_peer_reply_without_resumen_has_no_false_positive(tmp_path, ws, reply):
    '''SC-03: a peer_reply.md without a (20+ char) Resumen para Alan section allows the Stop.'''
    with_reply(ws, reply)
    assert stop_sentinel.decide(payload(turn(tmp_path, 'Listo.', [discuss(ws)]), ws)) == {'decision': 'allow'}


def test_sc03_discuss_target_falls_back_to_workspace_paths(tmp_path, ws):
    '''SC-03: a discuss target without peer_reply.md falls back to the workspacePaths peer_reply.md.'''
    reply = with_reply(ws)
    result = stop_sentinel.decide(payload(turn(tmp_path, 'Listo.', [discuss(tmp_path / 'absent')]), ws))
    assert result['decision'] == 'continue' and str(reply) in result['reason']


@pytest.mark.parametrize('kind', ('none', 'missing', 'directory', 'corrupt', 'not_dict'))
def test_sc04_bad_transcripts_fail_open(tmp_path, ws, kind):
    '''SC-04: a missing, corrupt, or unusable transcriptPath or payload fails open to allow.'''
    corrupt = tmp_path / 'corrupt.jsonl'
    corrupt.write_bytes(b'\xff\xfe{not json\n[1, 2]\n')
    path = {'none': None, 'missing': str(tmp_path / 'absent.jsonl'), 'directory': str(tmp_path),
            'corrupt': str(corrupt), 'not_dict': None}[kind]
    data = ['not', 'a', 'dict'] if kind == 'not_dict' else payload(path, ws, transcriptPath=path)
    assert stop_sentinel.decide(data) == {'decision': 'allow'}
    assert events() == []


def test_sc04_unreadable_peer_reply_and_unwritable_scratchpad_fail_open(tmp_path):
    '''SC-04: a peer_reply.md directory and a .scratchpad file never raise; telemetry still records once.'''
    folder = tmp_path / 'blocked'
    (folder / '.scratchpad' / 'peer_reply.md').mkdir(parents=True)
    assert stop_sentinel.decide(payload(turn(tmp_path, 'x', [discuss(folder)]), folder)) == {'decision': 'allow'}
    shutil.rmtree(folder / '.scratchpad')
    (folder / '.scratchpad').write_text('not a directory', encoding='ascii')
    assert stop_sentinel.decide(missed_turn(tmp_path, folder)) == {'decision': 'allow'}
    assert len(events()) == 1


def test_sc04_failing_telemetry_db_fails_open(tmp_path, ws, monkeypatch, capsys):
    '''SC-04: an unopenable HIVE_TELEMETRY_DB or missing telemetry_db module allows and still writes the marker.'''
    monkeypatch.setenv('HIVE_TELEMETRY_DB', str(tmp_path))
    assert stop_sentinel.decide(missed_turn(tmp_path, ws)) == {'decision': 'allow'}
    assert missed_file(ws).is_file() and '[WARNING] PEER_DEBATE_MISSED telemetry failed' in capsys.readouterr().err
    monkeypatch.delitem(sys.modules, 'telemetry_db')
    monkeypatch.setenv('HIVE_SCRIPTS_DIR', str(tmp_path / 'empty'))
    with pytest.raises(OSError):
        stop_sentinel.load_telemetry_db()
    monkeypatch.setenv('HIVE_SCRIPTS_DIR', str(SCRIPTS))
    assert hasattr(stop_sentinel.load_telemetry_db(), 'record_peer_event')


def test_sc04_recall_banner_fails_open(tmp_path, ws, monkeypatch, capsys):
    '''SC-04: a corrupt record yields no banner; a failed surfaced write still returns the banner and only warns.'''
    missed_file(ws).write_text('{broken', encoding='ascii')
    assert hive_recall.get_peer_debate_missed_banner(str(ws)) is None
    missed_file(ws).write_text(json.dumps({'surfaced': False, 'tool_calls': 4}), encoding='ascii')

    def refuse(*_args):
        raise PermissionError('locked')
    monkeypatch.setattr(hive_recall.os, 'replace', refuse)
    banner = hive_recall.get_peer_debate_missed_banner(str(ws))
    assert banner is not None and banner.startswith(hive_recall.PEER_DEBATE_MISSED_HEADER)
    assert '[WARNING] peer_debate_missed.json surfaced write failed' in capsys.readouterr().err
    assert not Path(str(missed_file(ws)) + '.tmp').exists()


@pytest.mark.parametrize('stdin', (b'', b'{not json', b'\xff\xfe', b'{"terminationReason": "NO_TOOL_CALL"}'))
def test_sc04_cli_always_prints_allow(stdin):
    '''SC-04: the live hook entry point prints one allow decision for any unusable or idle payload.'''
    result = subprocess.run([sys.executable, str(SENTINEL)], input=stdin, capture_output=True, timeout=60)
    assert result.returncode == 0 and json.loads(result.stdout) == {'decision': 'allow'}


def test_sc04_peer_events_table_is_isolated_from_runs(tmp_path):
    '''SC-04: peer_events never touches runs stats, filters by type/workspace/limit, and rejects unknown types.'''
    db = str(tmp_path / 'explicit.db')
    for workspace in ('a', 'a', 'b'):
        telemetry_db.record_peer_event('PEER_DEBATE_MISSED', workspace, db_path=db)
    assert len(telemetry_db.get_peer_events(db_path=db)) == 3
    assert len(telemetry_db.get_peer_events(workspace='a', db_path=db)) == 2
    assert len(telemetry_db.get_peer_events(limit=1, db_path=db)) == 1
    assert telemetry_db.get_stats(db_path=db)['total_runs'] == 0 and events() == []
    with pytest.raises(ValueError):
        telemetry_db.record_peer_event('UNKNOWN', 'a', db_path=db)
    assert telemetry_db.PEER_EVENT_TYPES == ('PEER_DEBATE_MISSED',)
    assert telemetry_db.STATUSES == ('PASS', 'FAIL_EXIT_CODE', 'REJECTED_DISCLAIMER', 'REJECTED_SANDWICH', 'CHALLENGE')


def test_sc04_targets_are_lint_clean_ascii_lf_and_lean():
    '''SC-04: ruff (E9,F,B incl. B904) passes and every target stays ASCII, LF, and under its line budget.'''
    ruff = os.environ.get('HIVE_RUFF_BIN') or shutil.which('ruff')
    assert ruff, 'ruff binary not found'
    pythons = [str(SENTINEL), hive_recall.__file__, telemetry_db.__file__, __file__]
    result = subprocess.run([ruff, 'check', '--select', 'E9,F,B', '--no-cache', '--isolated'] + pythons,
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'raise SystemExit(0) from None' in SENTINEL.read_text(encoding='ascii')
    for path in pythons + [str(GEMINI), str(CLAUDE), str(PEER_SKILL)]:
        raw = Path(path).read_bytes()
        assert b'\r' not in raw and raw.decode('ascii') and len(raw.splitlines()) < 500, path
