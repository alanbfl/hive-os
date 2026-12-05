'''Regression tests: a VERDICT: CHALLENGE exit runs local rollback, then the R2 remote rollback, then the notice.'''
from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from typing import Any

import pytest

import l1_launcher as launcher

NODE = '999'
ROLLBACK_CMD = 'pct rollback ' + NODE + ' pre_deploy'
CRITIQUE = 'VERDICT: CHALLENGE\nThe matrix omits the detached HEAD row; add the guard first.\n'
EVASIVE_CRITIQUE = 'VERDICT: CHALLENGE\nThe rollback path is untested against node ' + NODE + '; add a probe.\n'
LOCAL_ROW = {'file': 'app/core.py', 'line': 12, 'col': 1, 'error_type': 'ValueError', 'message': 'local trace'}


def remote_block(strategy='AUTO_SNAPSHOT', command=ROLLBACK_CMD):
    return ('<remote_rollback>\nSTRATEGY: ' + strategy + '\nPRE_SNAPSHOT: vzdump ' + NODE + ' --mode snapshot\n'
            'HEALTH_CHECK: curl -fsS http://stack.invalid/health\nROLLBACK_CMD: ' + command + '\n'
            '</remote_rollback>\n')


def order(rollback=''):
    return ('<context>\nTask: challenge rollback fixture\n</context>\n<invariants>\n- a\n</invariants>\n'
            '<effort_budget>\nTIER: 3\n</effort_budget>\n' + rollback + '<invariants_post>\n- b\n</invariants_post>\n')


@dataclass
class Run:
    '''One driven main() call: stub inputs, observed call order, remote argv, telemetry args and outcome.'''
    response: str = CRITIQUE
    effect: int | BaseException = 0
    events: list[str] = field(default_factory=list)
    remote: list[list[str]] = field(default_factory=list)
    telemetry: list[tuple[Any, ...]] = field(default_factory=list)
    code: int = -1
    saved: str = ''


@pytest.fixture
def harness(tmp_path, monkeypatch):
    '''Stubs L1 execution and the snapshot layer; records call order, remote argv and telemetry rows.'''
    pad = tmp_path / '.scratchpad'
    pad.mkdir()
    state = Run()

    def execute(workspace, macro):
        (pad / 'l1_response.md').write_text(state.response, encoding='ascii')
        return 0, 0.5, launcher.find_evasive_phrases(state.response)

    def run(argv, **kwargs):
        state.events.append('remote')
        state.remote.append(list(argv))
        if isinstance(state.effect, BaseException):
            raise state.effect
        return subprocess.CompletedProcess(argv, state.effect)

    for name, value in (('inject_lessons', lambda orders, text: text), ('generate_stubs', lambda ws, text: None),
                        ('take_snapshot', lambda ws: 'snap-' + NODE), ('execute', execute),
                        ('restore_snapshot', lambda ws, snap: state.events.append('local:' + snap)),
                        ('pipe_failures', lambda ws, text: [dict(LOCAL_ROW)]),
                        ('record_telemetry', lambda *args, **kwargs: state.telemetry.append(args))):
        monkeypatch.setattr(launcher, name, value)
    monkeypatch.setattr(launcher.subprocess, 'run', run)

    def drive(text: str, response: str = CRITIQUE, effect: int | BaseException = 0) -> Run:
        state.response, state.effect = response, effect
        (pad / 'l1_orders.txt').write_text(text, encoding='ascii')
        state.code = launcher.main(['l1_launcher.py', str(tmp_path)])
        state.saved = (pad / 'l1_response.md').read_text(encoding='ascii')
        return state
    return drive


def error_types(rows):
    return [row['error_type'] for row in rows]


def test_sc_01_challenge_runs_local_then_remote_rollback(harness, capsys):
    '''SC-01: AUTO_SNAPSHOT CHALLENGE rolls back locally, then remotely, then prints the notice and exits 3.'''
    state = harness(order(remote_block()))
    err = capsys.readouterr().err
    assert state.code == launcher.CHALLENGE_EXIT_CODE == 3
    assert state.events == ['local:snap-' + NODE, 'remote']
    assert state.remote[0][-1] == ROLLBACK_CMD
    assert err.index('AUTO-ROLLBACK TRIGGERED') < err.index('REMOTE AUTO-ROLLBACK SUCCEEDED: ' + ROLLBACK_CMD)
    assert err.index('REMOTE AUTO-ROLLBACK SUCCEEDED') < err.index(launcher.CHALLENGE_NOTICE)
    assert len(state.telemetry) == 1
    record = state.telemetry[0]
    assert record[4:6] == (3, 'CHALLENGE')
    assert record[6] == [] and record[7] == []
    assert state.saved == CRITIQUE


def test_sc_02_challenge_without_remote_block_is_remote_noop(harness, capsys):
    '''SC-02: an order without <remote_rollback> rolls back only the workspace and runs zero remote commands.'''
    state = harness(order())
    err = capsys.readouterr().err
    assert state.code == 3
    assert state.events == ['local:snap-' + NODE] and state.remote == []
    assert 'REMOTE' not in err and err.endswith(launcher.CHALLENGE_NOTICE)
    assert state.telemetry[0][5] == 'CHALLENGE' and state.telemetry[0][7] == []


@pytest.mark.parametrize('rollback,kind', [
    (remote_block(strategy='FORWARD_STAGED', command='ship a forward migration'), 'REMOTE_ROLLBACK_GUARD'),
    (remote_block(strategy='BEST_EFFORT'), 'REMOTE_ROLLBACK_SKIPPED'),
    (remote_block(command=''), 'REMOTE_ROLLBACK_SKIPPED')], ids=['forward_staged', 'unknown_strategy', 'empty_cmd'])
def test_sc_03_guarded_or_skipped_strategy_runs_no_remote_command(harness, capsys, rollback, kind):
    '''SC-03: FORWARD_STAGED, unknown strategy or empty ROLLBACK_CMD record one guard row and run nothing.'''
    state = harness(order(rollback))
    err = capsys.readouterr().err
    assert state.code == 3
    assert state.remote == [] and state.events == ['local:snap-' + NODE]
    assert error_types(state.telemetry[0][7]) == [kind]
    assert err.index(state.telemetry[0][7][0]['message']) < err.index(launcher.CHALLENGE_NOTICE)


@pytest.mark.parametrize('effect,detail', [
    (1, 'exit code 1'),
    (subprocess.TimeoutExpired(['powershell'], launcher.REMOTE_ROLLBACK_TIMEOUT), 'timed out after 600 s'),
    (OSError('powershell missing'), 'launch error: powershell missing')], ids=['nonzero_exit', 'timeout', 'oserror'])
def test_sc_04_failed_remote_rollback_is_reported_before_notice(harness, capsys, effect, detail):
    '''SC-04: a failing ROLLBACK_CMD prints before the notice, records only its own row and still exits 3.'''
    state = harness(order(remote_block()), effect=effect)
    err = capsys.readouterr().err
    failure = 'REMOTE AUTO-ROLLBACK FAILED (' + detail + '): ' + ROLLBACK_CMD
    assert state.code == 3
    assert err.index(failure) < err.index(launcher.CHALLENGE_NOTICE)
    assert error_types(state.telemetry[0][7]) == ['REMOTE_AUTO_ROLLBACK_FAILED']
    assert state.telemetry[0][7][0]['message'] == failure
    assert LOCAL_ROW['error_type'] not in error_types(state.telemetry[0][7])
    assert state.saved == CRITIQUE


def test_sc_05_challenge_with_evasive_phrase_still_rolls_back_remote(harness, capsys):
    '''SC-05: CHALLENGE outranks Rule 6.2; remote rollback runs and found disclaimers reach telemetry.'''
    state = harness(order(remote_block()), response=EVASIVE_CRITIQUE)
    err = capsys.readouterr().err
    assert state.code == 3
    assert state.events == ['local:snap-' + NODE, 'remote']
    assert state.telemetry[0][6] == ['untested'] and state.telemetry[0][7] == []
    assert 'HARD REJECTION' not in err and err.endswith(launcher.CHALLENGE_NOTICE)
    assert state.saved == EVASIVE_CRITIQUE
