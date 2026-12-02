"""V6.1 W1b EXP-004: full-recall vs compact-heartbeat gating in hive_recall.py (SC-01..SC-04)."""
import json
import sys
from pathlib import Path

import pytest

HOOKS_DIR = Path(__file__).resolve().parents[1] / 'hooks'
if str(HOOKS_DIR) not in sys.path:
    sys.path.insert(0, str(HOOKS_DIR))

import hive_recall


@pytest.fixture
def env(tmp_path, monkeypatch):
    state = tmp_path / 'state'
    monkeypatch.setenv('HIVE_RECALL_STATE_DIR', str(state))
    workspace = tmp_path / 'proj'
    workspace.mkdir()
    (workspace / 'TASKS.md').write_text('- [ ] first\n', encoding='ascii')
    return workspace, state


ABSENT = object()


def run(workspace, step=ABSENT, **extra):
    payload: dict = dict(workspacePaths=[str(workspace)], conversationId='conv-a', **extra)
    if step is not ABSENT:
        payload['invocationNum'] = step
    return hive_recall.process_pre_invocation(payload)['injectSteps'][0]['ephemeralMessage']


def is_full(message):
    return message.endswith(hive_recall.L0_MULTI_SCENARIO_MANDATE) and hive_recall.L0_POLYREPO_MANDATE in message


def test_sc01_ten_step_window_heartbeats_and_reduction(env):
    workspace, _ = env
    messages = {step: run(workspace, step) for step in range(1, 12)}
    assert is_full(messages[1]) and is_full(messages[10])
    for step in list(range(2, 10)) + [11]:
        beat = messages[step]
        assert beat.startswith('[HIVE HEARTBEAT]')
        assert len(beat.encode('ascii')) < 200
        assert 'step=%d' % step in beat and 'proj' in beat
        assert '%' not in beat and 'budget' not in beat.lower() and 'cost' not in beat.lower()
    window = sum(len(messages[s].encode('utf-8')) for s in range(2, 12))
    baseline = 10 * len(messages[1].encode('utf-8'))
    assert window <= baseline * 0.25


@pytest.mark.parametrize('bad', [ABSENT, None, True, False, '5', 0, -3, 2.5])
def test_sc02_invalid_invocation_always_full(env, bad):
    workspace, _ = env
    first = run(workspace, bad)
    second = run(workspace, bad)
    assert is_full(first) and is_full(second) and first == second


def test_sc02_no_state_written_without_valid_step(env):
    workspace, state = env
    run(workspace)
    assert not state.exists()


def test_sc03_state_changes_force_full(env, monkeypatch):
    workspace, _ = env
    run(workspace, 1)
    assert not is_full(run(workspace, 2))
    (workspace / 'TASKS.md').write_text('- [ ] first\n- [ ] second\n', encoding='ascii')
    assert is_full(run(workspace, 3))
    assert not is_full(run(workspace, 4))
    monkeypatch.setattr(hive_recall, 'get_git_info', lambda _ws: ('team/x', 'abc1234', 2))
    changed = run(workspace, 5)
    assert is_full(changed)
    assert not is_full(run(workspace, 6))


def test_sc03_missed_banner_forces_full_with_alert(env):
    workspace, _ = env
    run(workspace, 1)
    assert not is_full(run(workspace, 2))
    scratch = workspace / '.scratchpad'
    scratch.mkdir()
    (scratch / 'peer_debate_missed.json').write_text(json.dumps(dict(tool_calls=3, response_chars=900)), encoding='ascii')
    message = run(workspace, 3)
    assert is_full(message) and hive_recall.PEER_DEBATE_MISSED_HEADER in message


def test_sc03_rewind_forces_full(env):
    workspace, _ = env
    for step in range(1, 8):
        run(workspace, step)
    assert is_full(run(workspace, 2))
    assert is_full(run(workspace, 2))
    assert not is_full(run(workspace, 3))


def test_sc03_sessions_are_isolated(env):
    workspace, _ = env
    run(workspace, 1)
    assert not is_full(run(workspace, 2))
    other = hive_recall.process_pre_invocation(
        dict(workspacePaths=[str(workspace)], conversationId='conv-b', invocationNum=2))
    assert is_full(other['injectSteps'][0]['ephemeralMessage'])
    by_transcript = hive_recall.process_pre_invocation(
        dict(workspacePaths=[str(workspace)], transcriptPath='t.jsonl', invocationNum=2))
    assert is_full(by_transcript['injectSteps'][0]['ephemeralMessage'])


def test_sc03_every_tenth_step_full(env):
    workspace, _ = env
    for step in range(1, 21):
        message = run(workspace, step)
        assert is_full(message) == (step in (1, 10, 20))


def test_sc04_corrupt_state_fails_safe(env):
    workspace, state = env
    run(workspace, 1)
    for path in state.glob('*.json'):
        path.write_text('{not json', encoding='ascii')
    assert is_full(run(workspace, 2))
    assert not is_full(run(workspace, 3))


def test_sc04_unwritable_state_dir_fails_safe(env, tmp_path, monkeypatch):
    workspace, _ = env
    blocker = tmp_path / 'afile'
    blocker.write_text('x', encoding='ascii')
    monkeypatch.setenv('HIVE_RECALL_STATE_DIR', str(blocker / 'sub'))
    for step in (1, 2, 3):
        assert is_full(run(workspace, step))


def test_sc04_missing_parent_path_is_created(env, tmp_path, monkeypatch):
    workspace, _ = env
    monkeypatch.setenv('HIVE_RECALL_STATE_DIR', str(tmp_path / 'a' / 'b' / 'c'))
    run(workspace, 1)
    assert not is_full(run(workspace, 2))
