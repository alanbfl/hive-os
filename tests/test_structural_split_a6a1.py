"""Wave A6a-1 structural split parity: hive_team_finish and hive_test_ratchet bricks (SC-01..SC-04)."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))
import hive_arbiter
import hive_team
import hive_team_finish
import hive_test_ratchet
from hive_team_git import TeamError

TEAM_REEXPORTS = ('record_lesson', 'merge_into_base', 'finish_team_branch')
ARBITER_REEXPORTS = ('check_test_ratchet', 'python_tests', 'js_tests', 'dotted', 'git_text')
IMPORT_ORDERS = (('hive_team_finish', 'hive_team'), ('hive_team', 'hive_team_finish'),
                 ('hive_test_ratchet', 'hive_arbiter'), ('hive_arbiter', 'hive_test_ratchet'))
FILES = ('hive_team_finish.py', 'hive_team.py', 'hive_test_ratchet.py', 'hive_arbiter.py',
         'tests/test_structural_split_a6a1.py')


def git(cwd, *args):
    return subprocess.run(['git', '-C', str(cwd)] + list(args), capture_output=True, text=True, check=True).stdout


def make_repo(tmp_path, branch):
    git(tmp_path, 'init', '-q', '-b', branch)
    git(tmp_path, 'config', 'user.email', 'a@b.c')
    git(tmp_path, 'config', 'user.name', 'tester')
    return tmp_path


@pytest.mark.parametrize('name', TEAM_REEXPORTS)
def test_sc01_team_reexport_identity(name):
    assert getattr(hive_team, name) is getattr(hive_team_finish, name)
    assert getattr(hive_team_finish, name).__module__ == 'hive_team_finish'


@pytest.mark.parametrize('name', ARBITER_REEXPORTS)
def test_sc01_arbiter_reexport_identity(name):
    assert getattr(hive_arbiter, name) is getattr(hive_test_ratchet, name)
    assert getattr(hive_test_ratchet, name).__module__ == 'hive_test_ratchet'


@pytest.mark.parametrize('name,ceiling', (('hive_team.py', 435), ('hive_arbiter.py', 425),
                                          ('hive_team_finish.py', 450), ('hive_test_ratchet.py', 450)))
def test_sc01_line_ceilings(name, ceiling):
    assert len((SCRIPTS / name).read_text(encoding='utf-8').splitlines()) < ceiling


@pytest.mark.parametrize('name', FILES)
def test_sc01_ascii_lf_only(name):
    data = (SCRIPTS / name).read_bytes()
    data.decode('ascii')
    assert b'\r' not in data and len(data.splitlines()) < 450


def test_sc02_ratchet_noop_on_non_test_files_and_non_git_dir(tmp_path):
    (tmp_path / 'test_x.py').write_text('def test_a():\n    pass\n', encoding='ascii')
    (tmp_path / 'module.py').write_text('x = 1\n', encoding='ascii')
    assert hive_arbiter.check_test_ratchet(str(tmp_path), ['test_x.py']) == []
    (tmp_path / 'repo').mkdir()
    repo = make_repo(tmp_path / 'repo', 'main')
    (repo / 'module.py').write_text('x = 1\n', encoding='ascii')
    assert hive_arbiter.check_test_ratchet(str(repo), ['module.py']) == []


@pytest.mark.parametrize('topic,text', ((None, 'x'), ('', 'x'), ('slug', None), ('slug', ''), (None, None)))
def test_sc02_record_lesson_empty_is_noop(tmp_path, topic, text):
    before = sorted(tmp_path.rglob('*'))
    assert hive_team.record_lesson(tmp_path, topic, text, 'ALAN', tmp_path) is None
    assert sorted(tmp_path.rglob('*')) == before


@pytest.mark.parametrize('first,second', IMPORT_ORDERS)
def test_sc03_cold_import_order(first, second):
    code = 'import %s, %s' % (first, second)
    done = subprocess.run([sys.executable, '-I', '-c', 'import sys; sys.path.insert(0, %r); %s' % (str(SCRIPTS), code)],
                          capture_output=True, text=True, env=dict(os.environ))
    assert done.returncode == 0 and 'ImportError' not in done.stderr, done.stderr


def test_sc04_finish_on_non_team_branch_raises_and_keeps_git_state(tmp_path):
    repo = make_repo(tmp_path, 'main')
    (repo / 'a.txt').write_text('a\n', encoding='ascii')
    git(repo, 'add', '.')
    git(repo, 'commit', '-q', '-m', 'init')
    head, status = git(repo, 'rev-parse', 'HEAD'), git(repo, 'status', '--porcelain')
    with pytest.raises(TeamError) as caught:
        hive_team.finish_team_branch(str(repo))
    assert caught.value.code == 2
    assert git(repo, 'rev-parse', 'HEAD') == head and git(repo, 'status', '--porcelain') == status
    assert git(repo, 'branch', '--show-current').strip() == 'main'


def test_sc04_ratchet_skips_python_test_file_with_syntax_error(tmp_path):
    repo = make_repo(tmp_path, 'main')
    target = repo / 'test_broken.py'
    target.write_text('def test_a():\n    pass\n', encoding='ascii')
    git(repo, 'add', '.')
    git(repo, 'commit', '-q', '-m', 'init')
    target.write_text('def test_a(:\n', encoding='ascii')
    assert hive_arbiter.check_test_ratchet(str(repo), ['test_broken.py']) == []
