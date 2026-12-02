'''V6.1 W2a structural migration tests: bundled scripts/hooks precedence, unified root helper, hook hygiene.'''
from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path

import pytest

import hive_arbiter
import hive_doctor
import hive_enforcer
import hive_os_reconciler
import hive_recall
import hive_team_worktree
import lessons_manager
import stop_sentinel

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
HOOKS_DIR = SCRIPTS_DIR / 'hooks'
EXPECTED_HOOKS = (
    'hive_common.py', 'hive_enforcer.py', 'hive_git_guard.py', 'hive_governance.py',
    'hive_order_gates.py', 'hive_os_reconciler.py', 'hive_peer_mode.py', 'hive_project.py',
    'hive_recall.py', 'hive_sterilization.py', 'hive_worktree_guard.py', 'stop_sentinel.py',
)


def test_sc01_conftest_imports_hooks_from_bundled_hooks_dir() -> None:
    '''SC-01: all migrated hooks live under scripts/hooks and conftest resolves them ahead of ~/.gemini/antigravity.'''
    assert HOOKS_DIR.is_dir()
    for name in EXPECTED_HOOKS:
        path = HOOKS_DIR / name
        assert path.is_file(), name
        raw = path.read_bytes()
        assert b'\r' not in raw and raw.decode('ascii') and len(raw.splitlines()) < 500, path
    for mod in (hive_enforcer, hive_os_reconciler, hive_recall, stop_sentinel):
        assert mod.__file__ is not None
        assert Path(mod.__file__).resolve().parent == HOOKS_DIR.resolve(), mod.__name__


def test_sc01_unified_resolve_hive_root_shared_across_modules(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    '''SC-01: lessons_manager and hive_arbiter both rely on hive_team_worktree.resolve_hive_root.'''
    hive = tmp_path / 'hive_root'
    common = hive / 'scripts' / '.git'
    wt_gitdir = common / 'worktrees' / 'scripts-w2a'
    wt_gitdir.mkdir(parents=True)
    wt_dir = hive / '.worktrees' / 'scripts-w2a'
    wt_dir.mkdir(parents=True)
    (wt_dir / '.git').write_text('gitdir: %s\n' % wt_gitdir, encoding='ascii', newline='\n')
    (wt_gitdir / 'commondir').write_text('../..\n', encoding='ascii', newline='\n')
    monkeypatch.delenv('HIVE_ROOT', raising=False)
    assert hive_team_worktree.resolve_hive_root(wt_dir) == hive.resolve()
    monkeypatch.setattr(lessons_manager, '__file__', str(wt_dir / 'lessons_manager.py'))
    assert lessons_manager.resolve_hive_root() == hive.resolve()
    monkeypatch.setattr(hive_arbiter, 'SCRIPTS_DIR', str(wt_dir))
    cfg = hive_arbiter.pyright_config(str(wt_dir), [str(wt_dir / 'tests' / 'test_demo.py')])
    expected_hooks = str((wt_dir / 'hooks').resolve()).replace(os.sep, '/')
    (wt_dir / 'hooks').mkdir()
    cfg_with_hooks = hive_arbiter.pyright_config(str(wt_dir), [str(wt_dir / 'tests' / 'test_demo.py')])
    assert isinstance(cfg['extraPaths'], list) and expected_hooks in cfg_with_hooks['extraPaths']


def test_sc02_hive_doctor_prefers_scripts_hooks_over_legacy_home(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    '''SC-02: hive_doctor.load_engines prefers <root>/scripts/hooks before ~/.gemini/antigravity.'''
    root, home = tmp_path / 'hive', tmp_path / 'home'
    bundled = root / 'scripts' / 'hooks'
    legacy = home / '.gemini' / 'antigravity'
    bundled.mkdir(parents=True)
    legacy.mkdir(parents=True)
    (bundled / 'w2a_probe_mod.py').write_text('SOURCE = "bundled"\n', encoding='ascii', newline='\n')
    (legacy / 'w2a_probe_mod.py').write_text('SOURCE = "legacy"\n', encoding='ascii', newline='\n')
    monkeypatch.delitem(sys.modules, 'w2a_probe_mod', raising=False)
    monkeypatch.setattr(sys, 'path', list(sys.path))
    loaded = hive_doctor.load_engine('w2a_probe_mod', str(bundled), str(legacy))
    assert getattr(loaded, 'SOURCE', None) == 'bundled'
    monkeypatch.delitem(sys.modules, 'w2a_probe_mod', raising=False)
    (bundled / 'w2a_probe_mod.py').unlink()
    fallback = hive_doctor.load_engine('w2a_probe_mod', str(bundled), str(legacy))
    assert getattr(fallback, 'SOURCE', None) == 'legacy'
    assert importlib.import_module('hive_doctor') is hive_doctor
