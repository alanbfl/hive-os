'''V6.1 W1a-1 audit-fix regressions: Lane A SECURITY_ARCH, latest Opus verdict, dynamic closure, dual hooks snapshot.'''
import ast
from pathlib import Path
from types import SimpleNamespace

import hive_team
import hive_team_audit as audit
import hive_team_finish as fin
import hive_team_worktree as wt
import hive_test_integrity as integrity
from test_gap2_suite_and_guards import build, commit, git, write
from test_v61_w1a1_security import AGREE_APP, finish, lane, lane_b, review

__all__ = ('lane',)


def test_sc03_lane_a_hive_security_file_requires_opus(lane):
    '''SC-03: Lane A edits touching Hive OS security/verifier files fail SECURITY_ARCH with Sonnet and pass with Opus.'''
    commit(lane.tree, {'hive_enforcer.py': 'X = 1\n'})
    assert review(lane, 'hive_enforcer.py:1 ok.\nVERDICT: AGREE', model='sonnet')[0] == 0
    code, out = finish(lane)
    assert (code, out['verdict'], out['merged']) == (1, 'SECURITY_ARCH', False)
    assert review(lane, 'hive_enforcer.py:1 verified.\nVERDICT: AGREE', model='opus')[0] == 0
    assert finish(lane)[1]['verdict'] == 'RED_LINE_CHANGE'
    assert finish(lane, allow_red_line_change=True)[1]['verdict'] == 'MERGED'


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
    assert finish(lane)[1]['verdict'] == 'RED_LINE_CHANGE'
    assert finish(lane, allow_red_line_change=True)[1]['verdict'] == 'MERGED'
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
    '''SC-03: every HIVE_SECURITY_FILES member exists and every static, dynamic or VERIFIERS module is protected.'''
    scripts_dir = Path(wt.__file__).resolve().parent
    dirs = [scripts_dir, scripts_dir / 'hooks', Path.home() / '.gemini' / 'antigravity']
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
    assert {name + '.py' for name in fin.VERIFIERS} <= wt.HIVE_SECURITY_FILES
    assert {'hive_team_git.py', 'ui_quality_gate.py', 'error_sanitizer.py', 'telemetry_db.py'} <= wt.HIVE_SECURITY_FILES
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
