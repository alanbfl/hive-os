"""SC-01..SC-04: mode-based default peer model (sonnet read-only, opus edits) with verbatim explicit override."""
import subprocess

import pytest

import hive_team
from test_hive_team import FakeRunner

PROMPT_MODEL = '--model'
GIT_ID = ['-c', 'user.name=Hive Test', '-c', 'user.email=hive@test.invalid', '-c', 'commit.gpgsign=false']


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / 'repo'
    (root / 'src').mkdir(parents=True)
    (root / 'src' / 'app.py').write_text('VALUE = 1\n', encoding='ascii')
    subprocess.run(['git', 'init', '-q', '-b', 'main', str(root)], check=True)
    subprocess.run(['git', '-C', str(root)] + GIT_ID + ['add', '-A'], check=True)
    subprocess.run(['git', '-C', str(root)] + GIT_ID + ['commit', '-q', '-m', 'init'], check=True)
    return root


@pytest.fixture
def brief(tmp_path):
    path = tmp_path / 'brief.md'
    path.write_text('Review the relay plan for src/app.py.\n', encoding='ascii')
    return path


def argv_model(runner):
    argv = runner.calls[0]['argv']
    return argv[argv.index(PROMPT_MODEL) + 1]


def last_entry(repo_path):
    state = hive_team.load_session(str(repo_path))
    assert state is not None
    return state['debate_log'][-1]


def logged_model(repo_path):
    return last_entry(repo_path)['model']


def test_sc01_read_only_defaults_to_sonnet_via_api_and_cli(repo, brief, capsys):
    """SC-01: no model and no allow_edits resolves to sonnet in argv, debate_log and result."""
    assert hive_team.DEFAULT_MODEL == hive_team.READ_ONLY_MODEL == 'sonnet' and hive_team.EDIT_MODEL == 'opus'
    runner = FakeRunner()
    code, result = hive_team.discuss_peer(str(repo), str(brief), runner=runner)
    assert code == 0 and result['model'] == 'sonnet' and argv_model(runner) == 'sonnet'
    assert logged_model(repo) == 'sonnet' and last_entry(repo)['allow_edits'] is False
    args = hive_team.build_parser().parse_args(['discuss', str(repo), '--brief', str(brief)])
    assert args.model is None and args.allow_edits is False
    stub = FakeRunner()
    cli_code, cli_result = hive_team.discuss_peer(str(repo), str(brief), args.model, args.allow_edits, runner=stub)
    assert cli_code == 0 and cli_result['model'] == 'sonnet' and argv_model(stub) == 'sonnet'
    assert 'model=sonnet' in hive_team.summary_line(cli_result)
    capsys.readouterr()


@pytest.mark.parametrize('model,allow_edits', [
    ('opus', False), ('sonnet', False), ('fable', False), ('opus', True), ('sonnet', True), ('fable', True)])
def test_sc02_explicit_model_preserved_verbatim(repo, brief, model, allow_edits):
    """SC-02: every explicit model on read-only and edit rounds is passed through unchanged."""
    if allow_edits:
        hive_team.create_team_branch(str(repo), 'explicit')
    runner = FakeRunner()
    code, result = hive_team.discuss_peer(str(repo), str(brief), model, allow_edits, runner=runner,
                                          arbiter=lambda workspace, files: {'verdict': 'PASS'})
    assert code == 0 and result['model'] == model and argv_model(runner) == model and logged_model(repo) == model
    args = hive_team.build_parser().parse_args(['discuss', str(repo), '--brief', str(brief), '--model', model])
    assert args.model == model


def test_sc03_allow_edits_defaults_to_opus_even_after_sonnet_session(repo, brief):
    """SC-03: edit round without model resolves to opus after a sonnet read-only round in the same session."""
    hive_team.create_team_branch(str(repo), 'relay')
    hive_team.start_session(str(repo), 'autonomous', max_rounds=4)
    first = FakeRunner(session_id='sess-a')
    assert hive_team.discuss_peer(str(repo), str(brief), runner=first)[1]['model'] == 'sonnet'
    second = FakeRunner(session_id='sess-a')
    code, result = hive_team.discuss_peer(str(repo), str(brief), allow_edits=True, runner=second,
                                          arbiter=lambda workspace, files: {'verdict': 'PASS'})
    assert code == 0 and result['model'] == 'opus' and argv_model(second) == 'opus' and logged_model(repo) == 'opus'
    assert second.calls[0]['argv'].count('--resume') == 1
    args = hive_team.build_parser().parse_args(['discuss', str(repo), '--brief', str(brief), '--allow-edits'])
    assert args.model is None and args.allow_edits is True


def test_sc03_allow_edits_still_fails_closed_on_protected_branch(repo, brief):
    """SC-03: omitted model never bypasses the protected-branch guard for edit rounds."""
    runner = FakeRunner()
    with pytest.raises(hive_team.TeamError):
        hive_team.discuss_peer(str(repo), str(brief), allow_edits=True, runner=runner)
    assert runner.calls == []


@pytest.mark.parametrize('bad', ['', 'gpt-5', 'OPUS', ' sonnet'])
def test_sc04_invalid_model_raises_usage_without_side_effects(repo, brief, bad):
    """SC-04: invalid model raises TeamError exit 2, never runs the runner and never writes team_session.json."""
    runner = FakeRunner()
    with pytest.raises(hive_team.TeamError) as excinfo:
        hive_team.discuss_peer(str(repo), str(brief), bad, runner=runner)
    assert excinfo.value.code == 2 and runner.calls == []
    assert hive_team.load_session(str(repo)) is None


def test_sc04_cli_rejects_unknown_model_with_one_posix_line(repo, brief, capsys):
    """SC-04: CLI discuss --model <unknown> exits 2 with a single PATH:LINE:COL diagnostic line."""
    with pytest.raises(SystemExit) as excinfo:
        hive_team.main(['discuss', str(repo), '--brief', str(brief), '--model', 'gpt-5'])
    err = capsys.readouterr().err.strip().splitlines()
    assert excinfo.value.code == 2 and len(err) == 1 and ':1:1: [FAIL] [HIVE_TEAM:cli]' in err[0]
    assert hive_team.load_session(str(repo)) is None
