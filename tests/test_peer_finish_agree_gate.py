'''Wave P1 Order 1B: finish --merge needs a fresh read-only AGREE; --override-disagreement is Alan-gated and FRESH-only.'''
import pytest

import hive_enforcer
import hive_peer_mode as hpm
import hive_team
import hive_team_git
from _git_fixtures import clone_repo_with_tree
from test_gap2_suite_and_guards import CALC, fake_suite, git, pass_arbiter, team_cmd

SESSION = ('.scratchpad', 'team_session.json')
BASE_FILES = {'src/app.py': 'VALUE = 1\n', 'tests/test_calc.py': CALC}
EDIT_COMMIT = ({'src/app.py': 'VALUE = 2\n'},)


def session_of(repo):
    return hive_team.load_session(str(repo)) or {}


def prepare(tmp_path, entries):
    '''Branch with one committed edit and a debate_log whose entries all name the exact HEAD tree (or a stale one).'''
    repo, reviewed = clone_repo_with_tree(
        tmp_path / 'repo', files=BASE_FILES, branch='team/gap2', exclude_scratchpad=True, commits=EDIT_COMMIT,
    )
    state = hive_team.new_state('collaborative', 'team/gap2', 6)
    state['debate_log'] = [dict(entry, reviewed_tree=reviewed if not entry.pop('stale', False) else 'deadbeef')
                           for entry in entries]
    hive_team.save_session(str(repo), state)
    return repo


def finish(repo, tmp_path, **kwargs):
    return hive_team.finish_team_branch(str(repo), merge=True, arbiter=pass_arbiter, suite_runner=fake_suite()[0],
                                        live_root=tmp_path / 'hive', **kwargs)


def agree(**extra):
    return dict({'verdict': 'AGREE', 'allow_edits': False}, **extra)


def live_text(tmp_path):
    return ' '.join(path.read_text(encoding='utf-8') for path in (tmp_path / 'hive').rglob('LIVE_MEMORY.md'))


def test_sc01_read_only_agree_merges_without_override(tmp_path):
    '''SC-01: latest FRESH read-only AGREE merges into main.'''
    repo = prepare(tmp_path, [agree()])
    code, result = finish(repo, tmp_path)
    assert (code, result['verdict'], result['merged'], result['peer_verdict']) == (0, 'MERGED', True, 'AGREE')
    assert result['peer_review_allow_edits'] is False and 'override_disagreement' not in result
    assert git(repo, 'rev-parse', 'main') == git(repo, 'rev-parse', 'HEAD')


@pytest.mark.parametrize('verdict', ['REVISE', 'CHALLENGE', 'PEER_REPLY'])
def test_sc01_override_on_fresh_non_agree_merges_and_records_alan_lesson(tmp_path, verdict):
    '''SC-01: each FRESH non-AGREE verdict merges only with a reason, which is persisted as an ALAN live lesson.'''
    repo = prepare(tmp_path, [{'verdict': verdict, 'allow_edits': False}])
    code, result = finish(repo, tmp_path, override_disagreement='  reviewer objection is out of scope  ')
    assert (code, result['verdict'], result['merged']) == (0, 'MERGED', True)
    assert result['overridden_verdict'] == verdict
    assert result['override_disagreement'] == 'reviewer objection is out of scope'
    text = live_text(tmp_path)
    assert 'ALAN' in text and 'overrode peer verdict ' + verdict in text and 'out of scope' in text


def test_sc01_override_on_edit_round_merges(tmp_path):
    '''SC-01: an edit-round self-approval merges with an override reason.'''
    repo = prepare(tmp_path, [{'verdict': 'AGREE', 'allow_edits': True}])
    code, result = finish(repo, tmp_path, override_disagreement='accepted by Alan')
    assert (code, result['merged'], result['overridden_verdict']) == (0, True, 'AGREE')


def test_sc01_explicit_lesson_is_kept_next_to_override_record(tmp_path):
    '''SC-01: --lesson-topic/--lesson-text still record alongside the ALAN override lesson.'''
    repo = prepare(tmp_path, [{'verdict': 'REVISE', 'allow_edits': False}])
    code, result = finish(repo, tmp_path, override_disagreement='ok', lesson_topic='extra-topic',
                          lesson_text='explicit lesson text')
    text = live_text(tmp_path)
    assert code == 0 and result['lesson_recorded'] and 'explicit lesson text' in text and 'overrode peer' in text


@pytest.mark.parametrize('verdict', ['REVISE', 'CHALLENGE', 'PEER_REPLY', 'UNKNOWN'])
def test_sc03_non_agree_blocks_merge(tmp_path, verdict):
    '''SC-03: REVISE, CHALLENGE, PEER_REPLY and unknown verdicts fail closed with PEER_DISAGREEMENT.'''
    repo = prepare(tmp_path, [{'verdict': verdict, 'allow_edits': False}])
    before = git(repo, 'rev-parse', 'main')
    code, result = finish(repo, tmp_path)
    assert (code, result['verdict'], result['merged'], result['exit_code']) == (1, 'PEER_DISAGREEMENT', False, 1)
    assert 'not AGREE' in result['detail'] and git(repo, 'rev-parse', 'main') == before


def test_sc03_edit_round_agree_blocks_merge(tmp_path):
    '''SC-03: an AGREE produced in an allow_edits round is a self-approval and blocks.'''
    repo = prepare(tmp_path, [{'verdict': 'AGREE', 'allow_edits': True}])
    before = git(repo, 'rev-parse', 'main')
    code, result = finish(repo, tmp_path)
    assert (code, result['verdict'], result['merged']) == (1, 'PEER_DISAGREEMENT', False)
    assert 'edit-round self-approval' in result['detail'] and git(repo, 'rev-parse', 'main') == before


def test_sc03_missing_allow_edits_field_fails_closed(tmp_path):
    '''SC-03: an entry without allow_edits is treated as an edit round.'''
    repo = prepare(tmp_path, [{'verdict': 'AGREE'}])
    assert finish(repo, tmp_path)[1]['verdict'] == 'PEER_DISAGREEMENT'


@pytest.mark.parametrize('tail', ['REVISE', 'CHALLENGE'])
def test_sc03_agree_then_disagreement_on_same_tree_blocks(tmp_path, tail):
    '''SC-03: an earlier AGREE never shadows a later REVISE or CHALLENGE on the same tree.'''
    repo = prepare(tmp_path, [agree(), {'verdict': tail, 'allow_edits': False}])
    code, result = finish(repo, tmp_path)
    assert (code, result['verdict'], result['peer_verdict']) == (1, 'PEER_DISAGREEMENT', tail)


def test_sc03_disagreement_then_agree_merges(tmp_path):
    '''SC-03: the latest entry decides, so REVISE followed by a read-only AGREE merges.'''
    repo = prepare(tmp_path, [{'verdict': 'REVISE', 'allow_edits': False}, agree()])
    assert finish(repo, tmp_path)[1]['verdict'] == 'MERGED'


@pytest.mark.parametrize('entries,verdict', [([], 'NO_PEER_DEBATE'), ([agree(stale=True)], 'STALE_PEER_REVIEW')])
def test_sc03_override_never_bypasses_none_or_stale(tmp_path, entries, verdict):
    '''SC-03: NONE and STALE fail closed even with --override-disagreement.'''
    repo = prepare(tmp_path, entries)
    before = git(repo, 'rev-parse', 'main')
    for kwargs in ({}, {'override_disagreement': 'push it through'}):
        code, result = finish(repo, tmp_path, **kwargs)
        assert (code, result['verdict'], result['merged']) == (1, verdict, False)
    assert git(repo, 'rev-parse', 'main') == before and 'push it through' not in live_text(tmp_path)


@pytest.mark.parametrize('reason', ['', '   ', '\t\n'])
def test_sc03_blank_override_raises_team_error(tmp_path, reason):
    '''SC-03: an empty or whitespace-only override reason is rejected before any merge.'''
    repo = prepare(tmp_path, [{'verdict': 'REVISE', 'allow_edits': False}])
    with pytest.raises(hive_team_git.TeamError):
        finish(repo, tmp_path, override_disagreement=reason)
    assert git(repo, 'rev-parse', 'main') != git(repo, 'rev-parse', 'HEAD')


def test_sc02_dry_run_reports_metadata_without_blocking(tmp_path):
    '''SC-02: finish without --merge stays READY_FOR_MERGE with accurate peer metadata and leaves main untouched.'''
    repo = prepare(tmp_path, [{'verdict': 'REVISE', 'allow_edits': False}])
    before = git(repo, 'rev-parse', 'main')
    code, result = hive_team.finish_team_branch(str(repo), arbiter=pass_arbiter, suite_runner=fake_suite()[0],
                                                live_root=tmp_path / 'hive')
    assert (code, result['verdict'], result['merged']) == (0, 'READY_FOR_MERGE', False)
    assert (result['peer_review'], result['peer_verdict'], result['peer_review_allow_edits']) == ('FRESH', 'REVISE', False)
    assert git(repo, 'rev-parse', 'main') == before


def test_sc03_cli_parser_forwards_override_flag():
    '''SC-03: the finish subcommand accepts --override-disagreement and defaults to None.'''
    parser = hive_team.build_parser()
    assert parser.parse_args(['finish', 'ws', '--merge', '--override-disagreement', 'why']).override_disagreement == 'why'
    assert parser.parse_args(['finish', 'ws', '--merge']).override_disagreement is None


def ask(repo, flag):
    command = team_cmd('finish', repo, '--merge', *flag)
    return hpm.peer_command_decision(command, str(repo)) or {}, command


@pytest.mark.parametrize('verdict,allow_edits,needle', [
    ('REVISE', False, 'Overridden verdict: REVISE'), ('CHALLENGE', False, 'Overridden verdict: CHALLENGE'),
    ('PEER_REPLY', False, 'Overridden verdict: PEER_REPLY'), ('AGREE', True, 'EDIT_ROUND_SELF_APPROVAL')])
@pytest.mark.parametrize('flag', [['--override-disagreement', '"scope creep"'], ['"--override-disagreement=scope creep"']])
def test_sc01_force_ask_names_overridden_verdict_and_reason(tmp_path, verdict, allow_edits, needle, flag):
    '''SC-01: the Alan prompt shows the exact overridden verdict and reason in both flag forms.'''
    repo = prepare(tmp_path, [{'verdict': verdict, 'allow_edits': allow_edits}])
    decision, command = ask(repo, flag)
    assert decision['decision'] == 'force_ask' and 'DISAGREEMENT OVERRIDE' in decision['reason']
    assert needle in decision['reason'] and 'scope creep' in decision['reason']
    enforced = hive_enforcer.check_run_command({'CommandLine': command, 'Cwd': str(repo)}, '', [str(repo)])
    assert enforced.get('decision') == 'force_ask'


def test_sc01_force_ask_even_inside_active_autonomous_session(tmp_path):
    '''SC-01: an ACTIVE autonomous session never auto-allows the override.'''
    repo = prepare(tmp_path, [{'verdict': 'REVISE', 'allow_edits': False}])
    state = session_of(repo)
    state.update(mode='autonomous', status='ACTIVE', current_round=0, max_rounds=6, consecutive_same_errors=0)
    hive_team.save_session(str(repo), state)
    assert ask(repo, ['--override-disagreement', '"why"'])[0]['decision'] == 'force_ask'


def test_sc03_override_denied_on_protected_path_and_off_team_branch(tmp_path, monkeypatch):
    '''SC-03: protected OS paths and non-team branches stay hard denied.'''
    repo = prepare(tmp_path, [{'verdict': 'REVISE', 'allow_edits': False}])
    flag = ['--override-disagreement', '"why"']
    git(repo, 'checkout', '-q', 'main')
    assert ask(repo, flag)[0]['decision'] == 'deny'
    git(repo, 'checkout', '-q', 'team/gap2')
    monkeypatch.setattr(hpm, 'HIVE_SCRIPTS_DIR', str(repo))
    decision = ask(repo, flag)[0]
    assert decision['decision'] == 'deny' and 'OS/TIER-1 PROTECTION' in decision['reason']


@pytest.mark.parametrize('corrupt', [True, False])
def test_sc04_missing_or_corrupt_session_stops_at_alan_and_finish_fails_closed(tmp_path, corrupt):
    '''SC-04: an unreadable session still force_asks (UNAVAILABLE) and finish fails closed with NO_PEER_DEBATE.'''
    repo = prepare(tmp_path, [{'verdict': 'REVISE', 'allow_edits': False}])
    path = repo.joinpath(*SESSION)
    if corrupt:
        path.write_text('{not json', encoding='ascii')
    else:
        path.unlink()
    decision = ask(repo, ['--override-disagreement', '"why"'])[0]
    assert decision['decision'] == 'force_ask' and 'UNAVAILABLE' in decision['reason']
    before = git(repo, 'rev-parse', 'main')
    code, result = finish(repo, tmp_path, override_disagreement='why')
    assert (code, result['verdict'], result['merged']) == (1, 'NO_PEER_DEBATE', False)
    assert git(repo, 'rev-parse', 'main') == before
