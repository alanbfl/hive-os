'''V6.1 W1a-1: worktree ff merge, Lane B four-guard audit flow, live-dir verifier loading, AST test-integrity ratchet.'''
import ast
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Optional

import pytest

import hive_team
import hive_team_audit as audit
import hive_team_finish as fin
import hive_team_git
import hive_team_worktree as wt
import hive_test_integrity as integrity
from test_gap2_suite_and_guards import build, commit, fake_suite, git, pass_arbiter, write

AGREE_APP = 'src/app.py:1 reviewed the changed hunk.\nVERDICT: AGREE'


def reply(text, writes=None, seen=None, boom=False):
    def runner(argv, prompt, env, cwd):
        if seen is not None:
            seen.append((hive_team.load_session(cwd) or {})['status'])
        if boom:
            raise RuntimeError('runner exploded')
        for rel, body in (writes or {}).items():
            write(Path(cwd) / rel, body)
        return 0, json.dumps({'result': text, 'session_id': 'sid'}), ''
    return runner


@pytest.fixture
def lane(tmp_path):
    repo = build(tmp_path)
    git(repo, 'checkout', '-q', 'main')
    tree = Path(wt.create_worktree(str(repo), 'w1', str(tmp_path / 'wts'))['worktree'])
    hooks, scripts = tmp_path / 'hooks', tmp_path / 'live'
    write(hooks / 'l1_hook.py', 'X = 1\n')
    scripts.mkdir()
    subprocess.run(['git', 'init', '-q', str(scripts)], check=True)
    write(tmp_path / 'brief.md', 'brief\n')
    hive_team.start_session(str(tree), 'collaborative')
    return SimpleNamespace(repo=repo, tree=tree, guard=(scripts, hooks), brief=str(tmp_path / 'brief.md'),
                           live=tmp_path / 'hive', tmp=tmp_path)


def review(lane, text, model=None, enforce: Optional[bool] = True):
    return hive_team.discuss_peer(str(lane.tree), lane.brief, model=model, runner=reply(text), live_root=lane.live,
                                  enforce_hunk_citations=enforce)


def edit(lane, writes, seen=None, boom=False):
    return hive_team.discuss_peer(str(lane.tree), lane.brief, allow_edits=True, runner=reply(
        'edited.\nVERDICT: AGREE', writes, seen, boom), arbiter=pass_arbiter, checkpoint=True, live_root=lane.live,
        live_guard=lane.guard)


def finish(lane, **kwargs):
    base = {'arbiter': pass_arbiter, 'suite_runner': fake_suite()[0]}
    return hive_team.finish_team_branch(str(lane.tree), merge=True, live_root=lane.live, **dict(base, **kwargs))


def lane_b(lane, writes=None, files=('src/app.py',), note='src/app.py:1 verified'):
    assert edit(lane, writes or {'src/app.py': 'VALUE = 2\n'})[0] == 0
    return audit.record_audit(str(lane.tree), 'AGREE', list(files), note, 'main')


def session(lane):
    state = hive_team.load_session(str(lane.tree))
    assert state is not None
    return state


def log_of(lane):
    return session(lane)['debate_log']


def test_sc01_lane_a_worktree_fast_forward_merge_into_live_main(lane):
    '''SC-01: worktree pins live main, read-only AGREE with hunk citation merges fast-forward into main.'''
    main_before = git(lane.repo, 'rev-parse', 'main')
    assert wt.is_linked_worktree(lane.tree) and not wt.is_linked_worktree(lane.repo)
    assert wt.primary_root(lane.tree) == lane.repo.resolve() and lane.tree.parent == (lane.tmp / 'wts').resolve()
    commit(lane.tree, {'src/app.py': 'VALUE = 2\n'})
    code, out = review(lane, AGREE_APP)
    assert (code, out['verdict']) == (0, 'AGREE') and git(lane.repo, 'rev-parse', 'main') == main_before
    assert log_of(lane)[-1]['hunk_citations_verified'] is True
    code, out = finish(lane)
    assert (code, out['verdict'], out['merged'], out['expectation_changes']) == (0, 'MERGED', True, [])
    assert git(lane.repo, 'rev-parse', 'main') == git(lane.tree, 'rev-parse', 'HEAD') != main_before
    assert git(lane.repo, 'rev-parse', '--abbrev-ref', 'HEAD') == 'main' and git(lane.repo, 'status', '--porcelain') == ''
    assert session(lane)['status'] == 'MERGED'


def test_sc01_lane_b_edit_plus_gemini_audit_merges(lane):
    '''SC-01: Claude edit round plus Gemini audit pass all four guards and fast-forward into main.'''
    base_head = git(lane.repo, 'rev-parse', 'main')
    code, out = lane_b(lane)
    assert (code, out['verdict']) == (0, 'AUDIT_RECORDED')
    edit_entry = [e for e in log_of(lane) if e.get('allow_edits')][0]
    assert edit_entry['pre_edit_head'] == base_head and edit_entry['live_integrity_ok'] is True
    assert edit_entry['post_edit_tree'] == git(lane.tree, 'rev-parse', 'HEAD^{tree}')
    assert audit.lane_b_eligible(lane.tree, 'main') == (True, 'LANE_B_APPROVED', '')
    code, out = finish(lane)
    assert (code, out['verdict'], out['merged'], out.get('lane')) == (0, 'MERGED', True, 'B')
    assert git(lane.repo, 'rev-parse', 'main') == git(lane.tree, 'rev-parse', 'HEAD')


def test_sc01_creation_refuses_dirty_base_and_names_branch(lane):
    '''SC-01: a dirty primary base refuses worktree creation; the branch is team/<slug> outside the live repo.'''
    assert git(lane.tree, 'rev-parse', '--abbrev-ref', 'HEAD') == 'team/w1' and lane.repo not in lane.tree.parents
    write(lane.repo / 'dirty.txt', 'x\n')
    with pytest.raises(hive_team.TeamError, match='dirty base'):
        wt.create_worktree(str(lane.repo), 'w2', str(lane.tmp / 'wts'))
    assert not (lane.tmp / 'wts' / 'repo-w2').exists()


def test_sc02_dry_run_finish_reports_peer_metadata_without_blocking(lane):
    '''SC-02: merge False reports peer metadata and expectation advisories without any gate.'''
    commit(lane.tree, {'src/app.py': 'VALUE = 2\n'})
    code, out = hive_team.finish_team_branch(str(lane.tree), arbiter=pass_arbiter, suite_runner=fake_suite()[0])
    assert (code, out['verdict'], out['merged'], out['peer_review']) == (0, 'READY_FOR_MERGE', False, 'NONE')
    assert out['expectation_changes'] == []


def test_sc02_valid_helper_assertions_yield_no_false_positive(tmp_path):
    '''SC-02: assertions moved into 2-level same-file helpers and conftest helpers are credited, zero findings.'''
    conf = 'def check_pair(a, b):\n    assert a * 2 == b\n'
    base = 'def test_a():\n    assert 1 + 1 == 2\n    assert 2 + 2 == 4\n'
    repo = build(tmp_path, {'tests/conftest.py': conf, 'tests/test_h.py': base}, tests=False)
    head = ('from conftest import check_pair\n\ndef inner(x):\n    assert x\n\ndef middle(x):\n    inner(x)\n'
            '    assert x > 0\n\ndef test_a():\n    middle(1)\n    check_pair(2, 4)\n')
    write(repo / 'tests' / 'test_h.py', head)
    result = integrity.check_test_integrity(str(repo), [str(repo / 'tests' / 'test_h.py')], 'main')
    assert result == {'findings': [], 'expectation_changes': []}


def test_sc03_unreviewed_merge_blocks_before_arbiter_and_suite(lane):
    '''SC-03: merge without peer review stops before the arbiter and the suite runner are called.'''
    commit(lane.tree, {'src/app.py': 'VALUE = 2\n'})
    calls, suite, suite_calls = [], *fake_suite()

    def arbiter(workspace, files):
        calls.append(files)
        return {'verdict': 'PASS', 'findings': []}
    code, out = finish(lane, arbiter=arbiter, suite_runner=suite)
    assert (code, out['verdict'], out['merged']) == (1, 'NO_PEER_DEBATE', False) and calls == [] and suite_calls == []


def test_sc03_dirty_live_main_rejects_dirty_base(lane):
    '''SC-03: an uncommitted file in the live primary rejects the merge with DIRTY_BASE and leaves main alone.'''
    commit(lane.tree, {'src/app.py': 'VALUE = 2\n'})
    assert review(lane, AGREE_APP)[0] == 0
    main_before = git(lane.repo, 'rev-parse', 'main')
    write(lane.repo / 'junk.txt', 'x\n')
    code, out = finish(lane)
    assert (code, out['verdict'], out['merged']) == (1, 'DIRTY_BASE', False)
    assert git(lane.repo, 'rev-parse', 'main') == main_before and (lane.repo / 'junk.txt').exists()


def test_sc03_diverged_main_rejects_stale_peer_review(lane):
    '''SC-03: main moving after the review rejects the merge with STALE_PEER_REVIEW.'''
    commit(lane.tree, {'src/app.py': 'VALUE = 2\n'})
    assert review(lane, AGREE_APP)[0] == 0
    commit(lane.repo, {'other.txt': 'x\n'})
    main_before = git(lane.repo, 'rev-parse', 'main')
    code, out = finish(lane)
    assert (code, out['verdict'], out['merged']) == (1, 'STALE_PEER_REVIEW', False)
    assert git(lane.repo, 'rev-parse', 'main') == main_before


def test_sc03_lane_b_rejects_unreviewed_pre_edit_head(lane):
    '''SC-03: a commit before the edit round that nobody reviewed fails guard 1 with PRE_EDIT_UNREVIEWED.'''
    commit(lane.tree, {'pre.txt': 'x\n'})
    code, out = lane_b(lane, files=('pre.txt', 'src/app.py'))
    assert code == 0
    code, out = finish(lane)
    assert (code, out['verdict'], out['merged']) == (1, 'PRE_EDIT_UNREVIEWED', False)


def test_sc03_lane_b_accepts_pre_edit_head_covered_by_prior_agree(lane):
    '''SC-03: guard 1 also passes when pre_edit_head matches a prior FRESH read-only AGREE tree.'''
    commit(lane.tree, {'src/app.py': 'VALUE = 2\n'})
    assert review(lane, AGREE_APP)[0] == 0
    assert edit(lane, {'src/app.py': 'VALUE = 3\n'})[0] == 0
    note = 'src/app.py:1 verified'
    assert audit.record_audit(str(lane.tree), 'AGREE', ['src/app.py'], note, 'main')[0] == 0
    assert audit.lane_b_eligible(lane.tree, 'main')[0] is True


def test_sc03_lane_b_rejects_post_edit_drift(lane):
    '''SC-03: a commit after the edit round changes HEAD^{tree}: POST_EDIT_DRIFT.'''
    assert lane_b(lane)[0] == 0
    commit(lane.tree, {'late.txt': 'x\n'})
    code, out = finish(lane)
    assert (code, out['verdict']) == (1, 'POST_EDIT_DRIFT')


def test_sc03_lane_b_rejects_missing_gemini_audit(lane):
    '''SC-03: no Gemini audit entry for the HEAD tree: LANE_B_NO_AUDIT.'''
    assert edit(lane, {'src/app.py': 'VALUE = 2\n'})[0] == 0
    code, out = finish(lane)
    assert (code, out['verdict']) == (1, 'LANE_B_NO_AUDIT')


def test_sc03_lane_b_rejects_unconfirmed_live_integrity(lane):
    '''SC-03: an edit entry whose live_integrity_ok is not True fails the third guard with TAMPER_DETECTED.'''
    assert lane_b(lane)[0] == 0
    state = session(lane)
    for entry in state['debate_log']:
        if entry.get('allow_edits'):
            entry['live_integrity_ok'] = False
    hive_team.save_session(str(lane.tree), state)
    code, out = finish(lane)
    assert (code, out['verdict']) == (1, 'TAMPER_DETECTED')


def test_sc03_lane_b_hollow_audit_needs_full_coverage_and_hunk_citation(lane):
    '''SC-03: HOLLOW_AUDIT when a changed file is unchecked or the note has no hunk citation; nothing is recorded.'''
    assert edit(lane, {'src/app.py': 'VALUE = 2\n', 'extra.txt': 'x\n'})[0] == 0
    before = len(log_of(lane))
    for files, note in ((['src/app.py'], 'src/app.py:1 ok'), (['src/app.py', 'extra.txt'], 'looks fine overall'),
                        (['src/app.py', 'extra.txt'], 'src/app.py:40 outside the hunk')):
        code, out = audit.record_audit(str(lane.tree), 'AGREE', files, note, 'main')
        assert (code, out['verdict']) == (1, 'HOLLOW_AUDIT')
    assert len(log_of(lane)) == before
    assert audit.record_audit(str(lane.tree), 'AGREE', ['src/app.py', 'extra.txt'], 'src/app.py:1 ok', 'main')[0] == 0


def test_sc03_security_touch_escalates_to_opus_read_only_agree(lane):
    '''SC-03: a verifier file anywhere in the base-to-HEAD diff needs an Opus read-only AGREE.'''
    assert lane_b(lane, {'hive_arbiter.py': 'X = 1\n'}, ('hive_arbiter.py',), 'hive_arbiter.py:1 verified')[0] == 0
    code, out = finish(lane)
    assert (code, out['verdict']) == (1, 'SECURITY_ARCH') and 'hive_arbiter.py' in out['detail']
    assert review(lane, 'hive_arbiter.py:1 sound.\nVERDICT: AGREE', model='opus')[0] == 0
    assert audit.lane_b_eligible(lane.tree, 'main')[0] is True
    assert finish(lane)[1]['verdict'] == 'MERGED'


@pytest.mark.parametrize('name', sorted(wt.SECURITY_FILES) + ['.hive/suite.json'])
def test_sc03_every_security_file_is_classified(name):
    '''SC-03: each verifier or security path classifies as SECURITY_ARCH, at any depth.'''
    assert wt.is_security_path(name) and wt.is_security_path('sub/dir/' + name)
    assert not wt.is_security_path('src/app.py')


def test_sc03_cumulative_diff_flags_security_touch_in_early_commit(lane):
    '''SC-03: a security touch in an earlier commit still escalates; hunks and line totals are reported.'''
    commit(lane.tree, {'conftest.py': 'X = 1\n'})
    commit(lane.tree, {'src/app.py': 'VALUE = 2\nOTHER = 3\n'})
    diff = wt.inspect_diff(lane.tree, 'main')
    assert diff['security_arch'] and diff['security_files'] == ['conftest.py']
    assert sorted(diff['files']) == ['conftest.py', 'src/app.py'] and diff['total_lines'] == 4
    assert diff['hunks']['src/app.py'] == [(1, 2)] and diff['hunks']['conftest.py'] == [(1, 1)]


def test_sc03_hollow_review_is_rejected_and_never_fresh(lane):
    '''SC-03: a read-only review without a hunk citation is HOLLOW_REVIEW; FakeRunner style calls stay unenforced.'''
    commit(lane.tree, {'src/app.py': 'VALUE = 2\n'})
    code, out = review(lane, 'Looks fine.\nVERDICT: AGREE')
    assert (code, out['verdict']) == (1, 'HOLLOW_REVIEW')
    code, out = finish(lane)
    assert (code, out['merged']) == (1, False) and out['verdict'] in ('NO_PEER_DEBATE', 'STALE_PEER_REVIEW')
    code, out = review(lane, 'Looks fine.\nVERDICT: AGREE', enforce=None)
    assert (code, out['verdict']) == (0, 'AGREE') and 'hunk_citations_verified' not in log_of(lane)[-1]


def test_sc03_finish_blocks_fresh_review_with_false_hunk_flag(lane):
    '''SC-03: a FRESH AGREE whose hunk_citations_verified is False is HOLLOW_REVIEW at the merge gate.'''
    commit(lane.tree, {'src/app.py': 'VALUE = 2\n'})
    assert review(lane, AGREE_APP)[0] == 0
    state = session(lane)
    state['debate_log'][-1]['hunk_citations_verified'] = False
    hive_team.save_session(str(lane.tree), state)
    assert finish(lane)[1]['verdict'] == 'HOLLOW_REVIEW'


def test_sc03_finish_loads_verifiers_from_live_dir_not_worktree(lane, monkeypatch):
    '''SC-03: poisoned verifier files inside the worktree are never imported or executed by finish.'''
    mark = lane.tmp / 'poison.mark'
    poison = 'import pathlib\npathlib.Path(%r).write_text("x")\n' % str(mark)
    commit(lane.tree, {name + '.py': poison for name in fin.VERIFIERS})
    assert review(lane, ' '.join('%s.py:1' % n for n in fin.VERIFIERS) + '\nVERDICT: AGREE', model='opus')[0] == 0
    monkeypatch.chdir(lane.tree)
    monkeypatch.syspath_prepend(str(lane.tree))
    for name in fin.VERIFIERS:
        monkeypatch.delitem(sys.modules, name, raising=False)
    code, out = finish(lane)
    assert (code, out['verdict']) == (0, 'MERGED') and not mark.exists()
    for name in fin.VERIFIERS:
        assert Path(str(sys.modules[name].__file__)).resolve() == (fin.LIVE_DIR / (name + '.py')).resolve()


def test_sc03_lane_a_hive_security_file_requires_opus(lane):
    '''SC-03: Lane A edits touching Hive OS security/verifier files fail SECURITY_ARCH with Sonnet and pass with Opus.'''
    commit(lane.tree, {'hive_enforcer.py': 'X = 1\n'})
    assert review(lane, 'hive_enforcer.py:1 ok.\nVERDICT: AGREE', model='sonnet')[0] == 0
    code, out = finish(lane)
    assert (code, out['verdict'], out['merged']) == (1, 'SECURITY_ARCH', False)
    assert review(lane, 'hive_enforcer.py:1 verified.\nVERDICT: AGREE', model='opus')[0] == 0
    assert finish(lane)[1]['verdict'] == 'MERGED'


def test_sc03_uncommitted_review_requires_hunk_citations(lane):
    '''SC-03: review_citations inspects working-tree edits so uncommitted changes cannot bypass hunk citations.'''
    write(lane.tree / 'src' / 'app.py', 'VALUE = 99\n')
    code, out = review(lane, 'Looks fine.\nVERDICT: AGREE')
    assert (code, out['verdict']) == (1, 'HOLLOW_REVIEW')
    code, out = review(lane, AGREE_APP)
    assert (code, out['verdict']) == (0, 'AGREE')


def test_sc03_conftest_only_helper_weakening_is_caught(tmp_path):
    '''SC-03: weakening a conftest.py helper without touching test_*.py still triggers ASSERTION_DROP.'''
    conf = 'def check_val(v):\n    assert v == 2\n'
    test_src = 'from conftest import check_val\n\ndef test_a():\n    check_val(2)\n'
    repo = build(tmp_path, {'tests/conftest.py': conf, 'tests/test_c.py': test_src}, tests=False)
    write(repo / 'tests' / 'conftest.py', 'def check_val(v):\n    return v\n')
    res = integrity.check_test_integrity(str(repo), [str(repo / 'tests' / 'conftest.py')], 'main')
    assert any('TEST_INTEGRITY:ASSERTION_DROP' in item for item in res['findings'])


def test_sc03_later_opus_challenge_revokes_prior_opus_agree_both_lanes(lane, tmp_path):
    '''SC-03: Opus AGREE then Opus CHALLENGE then Sonnet AGREE stays SECURITY_ARCH on both Lane A and Lane B.'''
    commit(lane.tree, {'hive_team_git.py': 'X = 1\n'})
    assert review(lane, 'hive_team_git.py:1 ok.\nVERDICT: AGREE', model='opus')[0] == 0
    assert review(lane, 'hive_team_git.py:1 flaw.\nVERDICT: CHALLENGE', model='opus')[0] == 0
    assert review(lane, 'hive_team_git.py:1 fine.\nVERDICT: AGREE', model='sonnet')[0] == 0
    assert finish(lane)[1]['verdict'] == 'SECURITY_ARCH'
    assert review(lane, 'hive_team_git.py:1 fixed.\nVERDICT: AGREE', model='opus')[0] == 0
    assert finish(lane)[1]['verdict'] == 'MERGED'
    repo2 = build(tmp_path / 'lb')
    git(repo2, 'checkout', '-q', 'main')
    t2 = Path(wt.create_worktree(str(repo2), 'w2', str(tmp_path / 'wts2'))['worktree'])
    hive_team.start_session(str(t2), 'collaborative')
    l2 = SimpleNamespace(repo=repo2, tree=t2, guard=lane.guard, brief=lane.brief, live=lane.live, tmp=tmp_path)
    assert lane_b(l2, {'hive_team_git.py': 'X = 2\n'}, ('hive_team_git.py',), 'hive_team_git.py:1 ok')[0] == 0
    assert review(l2, 'hive_team_git.py:1 ok.\nVERDICT: AGREE', model='opus')[0] == 0
    assert review(l2, 'hive_team_git.py:1 bad.\nVERDICT: CHALLENGE', model='opus')[0] == 0
    assert audit.lane_b_eligible(t2, 'main')[1] == 'SECURITY_ARCH'
    assert review(l2, 'hive_team_git.py:1 ok2.\nVERDICT: AGREE', model='opus')[0] == 0
    assert audit.lane_b_eligible(t2, 'main')[0] is True


def test_sc03_hive_security_files_import_closure():
    '''SC-03: every HIVE_SECURITY_FILES member exists and every static or dynamic local module it loads is protected.'''
    dirs = [Path(wt.__file__).resolve().parent, Path.home() / '.gemini' / 'antigravity']
    local = {p.stem: p.name for d in dirs if d.is_dir() for p in d.glob('*.py')}
    loaders = {'load_module', 'import_module', 'live_import', 'spec_from_file_location'}
    missing, absent = [], []
    for name in sorted(wt.HIVE_SECURITY_FILES):
        found = next((d / name for d in dirs if (d / name).is_file()), None)
        if not found:
            absent.append(name)
            continue
        for node in ast.walk(ast.parse(found.read_text(encoding='utf-8'))):
            mods = ([a.name.split('.')[0] for a in node.names] if isinstance(node, ast.Import)
                    else [node.module.split('.')[0]] if isinstance(node, ast.ImportFrom) and node.module else [])
            if isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant):
                fn = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, 'id', '')
                if fn in loaders and isinstance(node.args[0].value, str):
                    mods.append(node.args[0].value.split('.')[0])
            missing.extend('%s->%s' % (name, local[m]) for m in mods if m in local and local[m] not in wt.HIVE_SECURITY_FILES)
    assert {'hive_team_git.py', 'ui_quality_gate.py', 'error_sanitizer.py'} <= wt.HIVE_SECURITY_FILES
    assert absent == [] and missing == []


def test_sc04_default_hooks_dir_all_three_branches_and_dual_snapshot(tmp_path, monkeypatch):
    '''SC-04: tests HIVE_HOOKS_DIR override, bundled scripts/hooks, ~/.gemini/antigravity fallback and dual snapshot.'''
    fake_home, fake_scripts = tmp_path / 'home', tmp_path / 'scripts'
    ag_dir, bundled, custom = fake_home / '.gemini' / 'antigravity', fake_scripts / 'hooks', tmp_path / 'custom'
    ag_dir.mkdir(parents=True)
    custom.mkdir()
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: fake_home))
    monkeypatch.setattr(audit, '__file__', str(fake_scripts / 'hive_team_audit.py'))
    monkeypatch.setenv('HIVE_HOOKS_DIR', str(custom))
    assert audit.default_hooks_dir() == custom and audit.default_hooks_dirs() == [custom]
    monkeypatch.delenv('HIVE_HOOKS_DIR')
    assert audit.default_hooks_dir() == ag_dir and audit.default_hooks_dirs() == [ag_dir]
    bundled.mkdir(parents=True)
    assert audit.default_hooks_dir() == bundled and audit.default_hooks_dirs() == [bundled, ag_dir]
    write(bundled / 'h1.py', 'A = 1\n')
    write(ag_dir / 'h2.py', 'B = 1\n')
    before = audit.live_snapshot(fake_scripts)
    write(ag_dir / 'h2.py', 'B = 2\n')
    assert audit.live_snapshot(fake_scripts) != before


BASE_TESTS = ('import pytest\n\ndef test_a():\n    assert f(1) == 3\n    assert f(2) == 4\n\n'
              'def test_b():\n    with pytest.raises(ValueError):\n        f(0)\n    assert f(5) == 6\n')
TAIL_B = '\ndef test_b():\n    with pytest.raises(ValueError):\n        f(0)\n    assert f(5) == 6\n'
HEAD = 'import pytest\n\ndef test_a():\n'
CASES = {
    'ASSERTION_DROP': HEAD + '    assert f(1) == 3\n' + TAIL_B,
    'unreachable_after_return': HEAD + '    return\n    assert f(1) == 3\n    assert f(2) == 4\n' + TAIL_B,
    'constant_false_block': HEAD + '    if False:\n        assert f(1) == 3\n        assert f(2) == 4\n' + TAIL_B,
    'after_raise': HEAD + '    raise RuntimeError()\n    assert f(1) == 3\n    assert f(2) == 4\n' + TAIL_B,
    'TAUTOLOGY': HEAD + '    assert f(1) == 3\n    assert f(2) == 4\n    assert True\n' + TAIL_B,
    'tautology_one': HEAD + '    assert f(1) == 3\n    assert f(2) == 4\n    assert 1\n' + TAIL_B,
    'SKIPIF_TRUE': 'import pytest\n\n@pytest.mark.skipif(True, reason="x")\ndef test_a():\n    assert f(1) == 3\n'
                   '    assert f(2) == 4\n' + TAIL_B,
    'RAISES_BROADENED': BASE_TESTS.replace('ValueError', 'Exception'),
    'broadened_base_exception': BASE_TESTS.replace('ValueError', 'BaseException'),
    'EXCEPT_PASS': HEAD + '    assert f(1) == 3\n    assert f(2) == 4\n    try:\n        f(3)\n    except Exception:\n'
                   '        pass\n' + TAIL_B,
    'bare_except_pass': HEAD + '    assert f(1) == 3\n    assert f(2) == 4\n    try:\n        f(3)\n    except:\n'
                        '        pass\n' + TAIL_B,
    'COLLECT_DROP': HEAD + '    assert f(1) == 3\n    assert f(2) == 4\n',
    'three_levels_deep': 'import pytest\n\ndef h3():\n    assert 1 == 1\n    assert 2 == 2\n\ndef h2():\n    h3()\n\n'
                         'def h1():\n    h2()\n\ndef test_a():\n    h1()\n' + TAIL_B,
}


def run_integrity(tmp_path, head, allow=False):
    repo = build(tmp_path, {'tests/test_x.py': BASE_TESTS}, tests=False)
    write(repo / 'tests' / 'test_x.py', head)
    return integrity.check_test_integrity(str(repo), [str(repo / 'tests' / 'test_x.py')], 'main', allow)


@pytest.mark.parametrize('label', sorted(CASES))
def test_sc03_ast_anti_cheat_blocks_every_cheat(tmp_path, label):
    '''SC-03: each cheat pattern yields a POSIX finding; the base file itself yields none.'''
    result = run_integrity(tmp_path, CASES[label])
    code = label if label.isupper() or label.replace('_', '').isupper() else None
    assert result['findings'] and all('[FAIL] [TEST_INTEGRITY:' in item for item in result['findings'])
    assert all(item.startswith('tests/test_x.py:') for item in result['findings'])
    if code:
        assert any('TEST_INTEGRITY:' + code in item for item in result['findings'])


def test_sc03_unchanged_file_and_allow_test_deletion_are_clean(tmp_path):
    '''SC-03: the unchanged base is clean; allow_test_deletion suppresses findings.'''
    assert run_integrity(tmp_path, BASE_TESTS) == {'findings': [], 'expectation_changes': []}
    assert run_integrity(tmp_path / 'again', CASES['ASSERTION_DROP'], True)['findings'] == []


def test_sc03_changed_expected_literal_is_an_advisory(tmp_path):
    '''SC-03: 3 -> 4 inside an existing assertion flags EXPECTATION_CHANGED without a finding.'''
    result = run_integrity(tmp_path, BASE_TESTS.replace('== 3', '== 4'))
    assert result['findings'] == [] and len(result['expectation_changes']) == 1
    assert '[WARN] [EXPECTATION_CHANGED] test_a: 3 -> 4' in result['expectation_changes'][0]


def test_sc04_tamper_during_edit_round_restores_active(lane, tmp_path):
    '''SC-04: hook or live scripts mutation during allow-edits fails TAMPER_DETECTED; status EDITING returns to ACTIVE.'''
    for target in (lane.guard[1] / 'l1_hook.py', lane.guard[0] / 'rogue.py'):
        seen = []
        code, out = edit(lane, {str(target): 'X = 2\n'}, seen)
        assert (code, out['verdict'], seen) == (1, 'TAMPER_DETECTED', ['EDITING'])
        assert session(lane)['status'] == 'ACTIVE'
        assert log_of(lane) == []

def test_sc04_runner_crash_restores_active_status(lane):
    '''SC-04: an exception inside the edit round still restores the session from EDITING to ACTIVE.'''
    seen = []
    with pytest.raises(RuntimeError):
        edit(lane, {}, seen, boom=True)
    assert seen == ['EDITING'] and session(lane)['status'] == 'ACTIVE'

def test_sc04_failed_fast_forward_leaves_primary_main_untouched(lane):
    '''SC-04: a failing fast-forward reports MERGE_FAILED with detail and never moves main.'''
    main_before = git(lane.repo, 'rev-parse', 'main')
    ok, verdict, detail = wt.merge_ff_only(lane.tree, 'team/nope', 'main')
    assert (ok, verdict) == (False, 'MERGE_FAILED') and detail
    assert git(lane.repo, 'rev-parse', 'main') == main_before and git(lane.repo, 'status', '--porcelain') == ''

def test_sc04_cost_lessons_are_filtered_from_read_only_prompts():
    '''SC-04: cost, USD and pricing lines never reach a read-only review prompt.'''
    text = '- keep tests green\n- opus cost is high\n- pricing: $5 per run\n- budget 12 USD\n- prefer small diffs'
    assert audit.filter_cost_lessons(text) == '- keep tests green\n- prefer small diffs'

def test_sc04_cli_wires_worktree_and_audit(lane):
    '''SC-04: the worktree and audit subcommands parse and run through main().'''
    parser = hive_team.build_parser()
    parsed = parser.parse_args(['audit', 'ws', '--verdict', 'AGREE', '--checked-files', 'a.py', 'b.py', '--note', 'n'])
    assert (parsed.checked_files, parsed.verdict, parsed.base) == (['a.py', 'b.py'], 'AGREE', None)
    assert parser.parse_args(['worktree', 'ws', 'slug', '--worktrees-root', 'r']).worktrees_root == 'r'
    assert hive_team.main(['worktree', str(lane.repo), 'cli1', '--worktrees-root', str(lane.tmp / 'w2'), '--json']) == 0
    assert git(lane.repo, 'rev-parse', '--verify', 'team/cli1')
    assert len(Path(hive_team.__file__).read_text(encoding='utf-8').splitlines()) < 480

def test_sc04_new_bricks_are_ascii_lf_and_small():
    '''SC-04: new and modified bricks stay pure ASCII, LF only and under their line caps.'''
    caps = {'hive_team_worktree.py': 300, 'hive_team_audit.py': 300, 'hive_test_integrity.py': 320,
            'hive_team_finish.py': 500, 'hive_team.py': 480}
    for name, cap in caps.items():
        data = (Path(hive_team.__file__).parent / name).read_bytes()
        data.decode('ascii')
        assert b'\r' not in data and len(data.splitlines()) < cap, name
    assert hive_team_git.TEAM_PREFIX == 'team/'
