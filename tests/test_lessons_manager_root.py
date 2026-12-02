'''Unit tests for lessons_manager.resolve_hive_root across linked worktrees, submodules, and env overrides.'''
from __future__ import annotations

import os
from pathlib import Path

import pytest

import lessons_manager as lm


def make_worktree(tmp_path: Path, absolute_gitdir: bool, absolute_commondir: bool) -> tuple[Path, Path]:
    '''Build a synthetic Hive root with a primary scripts/.git and a linked worktree under .worktrees/.'''
    hive = tmp_path / 'hive'
    common_git = hive / 'scripts' / '.git'
    wt_gitdir = common_git / 'worktrees' / 'scripts-demo'
    wt_gitdir.mkdir(parents=True)
    wt_checkout = hive / '.worktrees' / 'scripts-demo'
    wt_checkout.mkdir(parents=True)
    gitdir_value = str(wt_gitdir) if absolute_gitdir else os.path.relpath(wt_gitdir, wt_checkout)
    commondir_value = str(common_git) if absolute_commondir else '../..'
    (wt_checkout / '.git').write_text('gitdir: %s\n' % gitdir_value, encoding='ascii', newline='\n')
    (wt_gitdir / 'commondir').write_text(commondir_value + '\n', encoding='ascii', newline='\n')
    script = wt_checkout / 'lessons_manager.py'
    script.write_text('# stub\n', encoding='ascii', newline='\n')
    return hive, script


@pytest.mark.parametrize(
    'absolute_gitdir,absolute_commondir',
    [(True, False), (False, False), (True, True)],
    ids=['abs_gitdir_rel_common', 'rel_gitdir_rel_common', 'abs_gitdir_abs_common'],
)
def test_sc01_resolve_hive_root_linked_worktree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    absolute_gitdir: bool,
    absolute_commondir: bool,
) -> None:
    '''SC-01: linked worktrees with absolute or relative gitdir/commondir resolve to the primary Hive root.'''
    hive, script = make_worktree(tmp_path, absolute_gitdir, absolute_commondir)
    monkeypatch.delenv('HIVE_ROOT', raising=False)
    monkeypatch.setattr(lm, '__file__', str(script))
    assert lm.resolve_hive_root() == hive.resolve()


def test_sc01_resolve_hive_root_live_checkout(monkeypatch: pytest.MonkeyPatch) -> None:
    '''SC-01: invoking resolve_hive_root on the real checkout resolves to the Hive root holding .agents/.'''
    monkeypatch.delenv('HIVE_ROOT', raising=False)
    resolved = lm.resolve_hive_root()
    assert (resolved / '.agents' / 'knowledge' / 'LESSONS.md').is_file()
    assert resolved.name != '.worktrees'


def test_sc02_resolve_hive_root_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    '''SC-02: explicit HIVE_ROOT environment variable takes precedence over filesystem git pointers.'''
    custom = tmp_path / 'custom_hive'
    custom.mkdir()
    monkeypatch.setenv('HIVE_ROOT', str(custom))
    assert lm.resolve_hive_root() == custom.resolve()


def test_sc03_resolve_hive_root_plain_repo_and_submodule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    '''SC-03: a plain .git directory and a submodule without commondir both resolve to scripts_dir.parent.'''
    monkeypatch.delenv('HIVE_ROOT', raising=False)

    plain_hive = tmp_path / 'plain_hive'
    plain_scripts = plain_hive / 'scripts'
    (plain_scripts / '.git').mkdir(parents=True)
    plain_file = plain_scripts / 'lessons_manager.py'
    plain_file.write_text('# stub\n', encoding='ascii', newline='\n')
    monkeypatch.setattr(lm, '__file__', str(plain_file))
    assert lm.resolve_hive_root() == plain_hive.resolve()

    sub_hive = tmp_path / 'sub_hive'
    sub_scripts = sub_hive / 'scripts'
    sub_gitdir = sub_hive / '.git' / 'modules' / 'scripts'
    sub_gitdir.mkdir(parents=True)
    sub_scripts.mkdir(parents=True)
    (sub_scripts / '.git').write_text('gitdir: %s\n' % sub_gitdir, encoding='ascii', newline='\n')
    sub_file = sub_scripts / 'lessons_manager.py'
    sub_file.write_text('# stub\n', encoding='ascii', newline='\n')
    monkeypatch.setattr(lm, '__file__', str(sub_file))
    assert lm.resolve_hive_root() == sub_hive.resolve()


def test_sc04_resolve_hive_root_corrupt_git_pointer_falls_back(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    '''SC-04: an unparseable .git pointer file never raises and falls back cleanly to scripts_dir.parent.'''
    monkeypatch.delenv('HIVE_ROOT', raising=False)
    broken_hive = tmp_path / 'broken_hive'
    broken_scripts = broken_hive / 'scripts'
    broken_scripts.mkdir(parents=True)
    (broken_scripts / '.git').write_text('not a valid gitdir pointer\n', encoding='ascii', newline='\n')
    broken_file = broken_scripts / 'lessons_manager.py'
    broken_file.write_text('# stub\n', encoding='ascii', newline='\n')
    monkeypatch.setattr(lm, '__file__', str(broken_file))
    assert lm.resolve_hive_root() == broken_hive.resolve()
