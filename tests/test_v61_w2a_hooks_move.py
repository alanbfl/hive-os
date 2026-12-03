'''V6.1 W2a structural migration tests: bundled scripts/hooks precedence, isolated path loads, unified root helper.'''
from __future__ import annotations

import importlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

import hive_arbiter
import hive_doctor
import hive_enforcer
import hive_eval_cases
import hive_os_reconciler
import hive_paths
import hive_recall
import hive_team_worktree
import lessons_manager
import stop_sentinel

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
HOOKS_DIR = SCRIPTS_DIR / 'hooks'
EXPECTED_HOOKS = (
    'hive_common.py', 'hive_deploy_gate.py', 'hive_deploy_verbs.py', 'hive_enforcer.py', 'hive_git_guard.py',
    'hive_governance.py', 'hive_loopback_http.py', 'hive_order_gates.py', 'hive_os_reconciler.py',
    'hive_peer_mode.py', 'hive_plain_report.py', 'hive_project.py',
    'hive_recall.py', 'hive_shell_lex.py', 'hive_shell_text.py', 'hive_ssh_probe.py', 'hive_sterilization.py',
    'hive_worktree_guard.py', 'stop_sentinel.py',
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
    '''SC-01: lessons_manager, hive_arbiter and hive_team_worktree all share hive_paths.resolve_hive_root.'''
    assert hive_team_worktree.resolve_hive_root is hive_paths.resolve_hive_root
    hive = tmp_path / 'hive_root'
    common = hive / 'scripts' / '.git'
    wt_gitdir = common / 'worktrees' / 'scripts-w2a'
    wt_gitdir.mkdir(parents=True)
    wt_dir = hive / '.worktrees' / 'scripts-w2a'
    wt_dir.mkdir(parents=True)
    (wt_dir / '.git').write_text('gitdir: %s\n' % wt_gitdir, encoding='ascii', newline='\n')
    (wt_gitdir / 'commondir').write_text('../..\n', encoding='ascii', newline='\n')
    monkeypatch.delenv('HIVE_ROOT', raising=False)
    assert hive_paths.resolve_hive_root(wt_dir) == hive.resolve()
    monkeypatch.setattr(lessons_manager, '__file__', str(wt_dir / 'lessons_manager.py'))
    assert lessons_manager.resolve_hive_root() == hive.resolve()
    monkeypatch.setattr(hive_arbiter, 'SCRIPTS_DIR', str(wt_dir))
    (wt_dir / 'hooks').mkdir()
    cfg = hive_arbiter.pyright_config(str(wt_dir), [str(wt_dir / 'tests' / 'test_demo.py')])
    expected_hooks = str((wt_dir / 'hooks').resolve()).replace(os.sep, '/')
    assert isinstance(cfg['extraPaths'], list) and expected_hooks in cfg['extraPaths']


def test_sc01_path_loaded_modules_work_under_isolated_python(tmp_path: Path) -> None:
    '''SC-01 regression: separate python -I processes with empty PYTHONPATH load each module strictly by file path.'''
    loader = (
        'import importlib.util, sys\n'
        'from pathlib import Path\n'
        'def load_by_path(name, path):\n'
        '    spec = importlib.util.spec_from_file_location(name, path)\n'
        '    mod = importlib.util.module_from_spec(spec)\n'
        '    sys.modules[name] = mod\n'
        '    spec.loader.exec_module(mod)\n'
        '    return mod\n'
        'scripts = Path(sys.argv[1])\n'
    )
    checks = (
        ('lm', 'mod = load_by_path("lm_iso", scripts / "lessons_manager.py")\nassert mod.resolve_hive_root().is_dir()\n'),
        ('ha', 'mod = load_by_path("ha_iso", scripts / "hive_arbiter.py")\n'
               'assert isinstance(mod.pyright_config(str(scripts), [str(scripts / "hive_paths.py")]), dict)\n'),
        ('hr', 'sys.path.insert(0, str(scripts / "hooks"))\n'
               'import hive_recall as mod\n'
               'assert mod.load_lessons_manager(str(scripts / "lessons_manager.py")) is not None\n'),
    )
    env = {key: value for key, value in os.environ.items() if key != 'PYTHONPATH'}
    for label, snippet in checks:
        probe = tmp_path / ('probe_' + label + '.py')
        probe.write_text(loader + snippet + 'print("OK_" + %r)\n' % label, encoding='ascii', newline='\n')
        proc = subprocess.run(
            [sys.executable, '-I', str(probe), str(SCRIPTS_DIR)],
            cwd=str(tmp_path), env=env, capture_output=True, text=True, timeout=60,
        )
        assert proc.returncode == 0, '%s failed: %s%s' % (label, proc.stdout, proc.stderr)
        assert ('OK_' + label) in proc.stdout


def test_sc02_hive_doctor_prefers_scripts_hooks_and_flags_mirror_drift(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    '''SC-02/SC-03: hive_doctor prefers scripts/hooks, falls back cleanly, and flags drifted legacy hook copies.'''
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
    drift = hive_doctor.check_hook_mirror_drift(str(root), str(home))
    assert len(drift) == 1 and '[HOOK_MIRROR_DRIFT]' in drift[0]
    (legacy / 'w2a_probe_mod.py').write_text('SOURCE = "bundled"\r\n', encoding='ascii', newline='\n')
    assert hive_doctor.check_hook_mirror_drift(str(root), str(home)) == []
    (legacy / 'w2a_probe_mod.py').unlink()
    assert hive_doctor.check_hook_mirror_drift(str(root), str(home)) == []
    monkeypatch.delitem(sys.modules, 'w2a_probe_mod', raising=False)
    (bundled / 'w2a_probe_mod.py').unlink()
    (legacy / 'w2a_probe_mod.py').write_text('SOURCE = "legacy"\n', encoding='ascii', newline='\n')
    fallback = hive_doctor.load_engine('w2a_probe_mod', str(bundled), str(legacy))
    assert getattr(fallback, 'SOURCE', None) == 'legacy'
    assert importlib.import_module('hive_doctor') is hive_doctor


def test_sc03_eval_cases_honors_injected_home_and_hooks_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    '''SC-03: hive_eval_cases.check_binary_targets honors ctx[home] and explicit ctx[hooks] overrides.'''
    folder = tmp_path / 'case'
    (folder / '.scratchpad').mkdir(parents=True)
    (folder / '.scratchpad' / 'l1_orders.txt').write_text('<task>\nTARGETS:\n- C:\\a.py\n</task>\n', encoding='ascii')
    fake_home = tmp_path / 'fake_home'
    fake_ag = fake_home / '.gemini' / 'antigravity'
    fake_ag.mkdir(parents=True)
    (fake_ag / 'hive_order_gates.py').write_text(
        'def binary_target_violation(text):\n    return "INJECTED_HOME_MARKER"\n', encoding='ascii', newline='\n',
    )
    monkeypatch.setattr(sys, 'path', list(sys.path))
    monkeypatch.delitem(sys.modules, 'hive_order_gates', raising=False)
    ok, detail = hive_eval_cases.check_binary_targets(str(folder), {'home': str(fake_home)})
    assert ok is False and 'INJECTED_HOME_MARKER' in detail
    override_hooks = tmp_path / 'custom_hooks'
    override_hooks.mkdir()
    (override_hooks / 'hive_order_gates.py').write_text(
        'def binary_target_violation(text):\n    return None\n', encoding='ascii', newline='\n',
    )
    monkeypatch.delitem(sys.modules, 'hive_order_gates', raising=False)
    ok2, detail2 = hive_eval_cases.check_binary_targets(str(folder), {'home': str(fake_home), 'hooks': str(override_hooks)})
    assert ok2 is True and 'none' in detail2
