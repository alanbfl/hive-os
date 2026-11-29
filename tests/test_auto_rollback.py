'''Tests for the transactional snapshot, auto-rollback and error sanitizer pipe in l1_launcher.py.'''
from __future__ import annotations

import importlib
import json
import os
import sqlite3
import stat
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
import telemetry_db as tdb

SCRIPTS_DIR = Path(__file__).resolve().parent.parent

LAUNCHER_DIR = Path(os.environ.get(
    'HIVE_L1_LAUNCHER_DIR',
    str(Path.home() / '.gemini' / 'config' / 'skills' / 'l1-order-compiler'
        / 'scripts')))
ORDERS = ('<context>\nTask: Rollback demo\n</context>\n'
          '<invariants>\n- a\n</invariants>\n'
          '<effort_budget>\nTIER: 3\n</effort_budget>\n'
          '<invariants_post>\n- b\n</invariants_post>\n')
ORIGINAL = 'value = 1\n'
MUTATED = 'value = 2\n'
TRACE = ('Traceback (most recent call last):\n'
         '  File "app/core.py", line 12, in run\n'
         '    compute()\n'
         'ValueError: bad input\n')


@pytest.fixture
def launcher(monkeypatch, tmp_path):
    if not (LAUNCHER_DIR / 'l1_launcher.py').is_file():
        pytest.skip('l1_launcher.py not present at ' + str(LAUNCHER_DIR))
    monkeypatch.syspath_prepend(str(LAUNCHER_DIR))
    monkeypatch.setenv(tdb.ENV_DB, str(tmp_path / 'telemetry.db'))
    monkeypatch.setenv('HIVE_SCRIPTS_DIR', str(SCRIPTS_DIR))
    return importlib.import_module('l1_launcher')


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / 'DemoProj'
    (root / '.scratchpad').mkdir(parents=True)
    (root / '.scratchpad' / 'l1_orders.txt').write_text(ORDERS, encoding='ascii')
    (root / 'src').mkdir()
    (root / 'src' / 'app.py').write_text(ORIGINAL, encoding='ascii')
    return root


def snapshot_ids(root):
    folder = root / '.scratchpad' / 'snapshots'
    return sorted(p.name for p in folder.iterdir() if p.is_dir()) if folder.is_dir() else []


def stub_run(monkeypatch, launcher, root, returncode, response, seen=None):
    '''Replaces subprocess.run with an L1 stand-in that edits the workspace and writes a response.'''
    def run(*args, **kwargs):
        if seen is not None:
            seen.append(snapshot_ids(root))
        (root / 'src' / 'app.py').write_text(MUTATED, encoding='ascii')
        (root / '.scratchpad' / 'l1_response.md').write_text(response, encoding='ascii')
        return SimpleNamespace(returncode=returncode)

    monkeypatch.setattr(launcher.subprocess, 'run', run)


def spy_rollback(monkeypatch, launcher):
    calls = []
    real = launcher.snapshot_manager.rollback

    def rollback(workspace, snapshot_id):
        calls.append(snapshot_id)
        return real(workspace, snapshot_id)

    monkeypatch.setattr(launcher.snapshot_manager, 'rollback', rollback)
    return calls


def run_main(launcher, root):
    return launcher.main(['l1_launcher.py', str(root)])


def app_text(root):
    return (root / 'src' / 'app.py').read_text(encoding='ascii')


def test_snapshot_created_before_execution(launcher, workspace, monkeypatch, capsys):
    seen = []
    stub_run(monkeypatch, launcher, workspace, 0, 'All green.\n', seen)
    assert run_main(launcher, workspace) == 0
    assert len(seen) == 1 and len(seen[0]) == 1
    snapshot_id = seen[0][0]
    saved = workspace / '.scratchpad' / 'snapshots' / snapshot_id / 'src' / 'app.py'
    assert saved.read_text(encoding='ascii') == ORIGINAL
    assert 'SNAPSHOT CREATED: ' + snapshot_id + '\n' in capsys.readouterr().err


@pytest.mark.parametrize('code', [1, 3, 127])
def test_nonzero_exit_rolls_back(launcher, workspace, monkeypatch, capsys, code):
    calls = spy_rollback(monkeypatch, launcher)
    stub_run(monkeypatch, launcher, workspace, code, 'Suite failed.\n')
    assert run_main(launcher, workspace) == code
    assert app_text(workspace) == ORIGINAL
    assert len(calls) == 1
    err = capsys.readouterr().err
    assert ('AUTO-ROLLBACK TRIGGERED: Workspace reverted to snapshot ' + calls[0]
            + ' due to ' + launcher.STATUS_FAIL_EXIT_CODE + '.\n') in err
    assert 'TRANSACTION COMMITTED' not in err


@pytest.mark.parametrize('code', [0, 4])
def test_disclaimer_rolls_back(launcher, workspace, monkeypatch, capsys, code):
    calls = spy_rollback(monkeypatch, launcher)
    phrase = launcher.EVASIVE_PATTERNS[0][0]
    stub_run(monkeypatch, launcher, workspace, code, 'Summary: ' + phrase + '.\n')
    assert run_main(launcher, workspace) == 1
    assert app_text(workspace) == ORIGINAL
    assert len(calls) == 1
    assert ('due to ' + launcher.STATUS_REJECTED_DISCLAIMER + '.\n') in capsys.readouterr().err


def test_success_preserves_changes(launcher, workspace, monkeypatch, capsys):
    calls = spy_rollback(monkeypatch, launcher)
    stub_run(monkeypatch, launcher, workspace, 0, 'All checks green.\n')
    assert run_main(launcher, workspace) == 0
    assert app_text(workspace) == MUTATED
    assert calls == []
    err = capsys.readouterr().err
    assert ('TRANSACTION COMMITTED: All tests and invariants verified. '
            'Changes preserved.\n') in err
    assert 'AUTO-ROLLBACK' not in err
    assert not (workspace / '.scratchpad' / 'last_failure.posix').exists()


def test_error_traces_generate_last_failure(launcher, workspace, monkeypatch):
    stub_run(monkeypatch, launcher, workspace, 1, 'Run log:\n' + TRACE)
    assert run_main(launcher, workspace) == 1
    pad = workspace / '.scratchpad'
    posix = (pad / 'last_failure.posix').read_text(encoding='ascii')
    assert posix == 'app/core.py:12:1: [FAIL] ValueError: bad input\n'
    payload = json.loads((pad / 'last_failure.json').read_text(encoding='ascii'))
    assert payload['failures'][0]['file'] == 'app/core.py'
    assert payload['failures'][0]['line'] == 12
    assert (pad / 'l1_response.md').read_text(encoding='ascii').endswith(TRACE)
    with closing(sqlite3.connect(os.environ[tdb.ENV_DB])) as conn:
        rows = conn.execute('SELECT file, line, col, error_type, message '
                            'FROM test_failures').fetchall()
    assert rows == [('app/core.py', 12, 1, 'ValueError', 'bad input')]


def test_failure_without_traces_writes_no_posix(launcher, workspace, monkeypatch):
    stub_run(monkeypatch, launcher, workspace, 2, 'Suite failed.\n')
    assert run_main(launcher, workspace) == 2
    assert not (workspace / '.scratchpad' / 'last_failure.posix').exists()


def test_missing_sanitizer_is_reported(launcher, workspace, monkeypatch, tmp_path, capsys):
    empty = tmp_path / 'empty'
    empty.mkdir()
    monkeypatch.setenv('HIVE_SCRIPTS_DIR', str(empty))
    stub_run(monkeypatch, launcher, workspace, 1, TRACE)
    assert run_main(launcher, workspace) == 1
    assert app_text(workspace) == ORIGINAL
    assert 'error_sanitizer not found' in capsys.readouterr().err
    assert not (workspace / '.scratchpad' / 'last_failure.posix').exists()


def test_unhandled_error_rolls_back_and_reraises(launcher, workspace, monkeypatch, capsys):
    calls = spy_rollback(monkeypatch, launcher)

    def run(*args, **kwargs):
        (workspace / 'src' / 'app.py').write_text(MUTATED, encoding='ascii')
        raise OSError('powershell missing')

    monkeypatch.setattr(launcher.subprocess, 'run', run)
    with pytest.raises(OSError):
        run_main(launcher, workspace)
    assert app_text(workspace) == ORIGINAL
    assert len(calls) == 1
    assert ('due to ' + launcher.STATUS_UNHANDLED_ERROR + '.\n') in capsys.readouterr().err


@pytest.mark.parametrize('code', [0, 6])
def test_snapshot_failure_aborts_before_launch(launcher, workspace, monkeypatch, capsys, code):
    def broken(workspace_path):
        raise OSError('disk full')

    seen = []
    monkeypatch.setattr(launcher.snapshot_manager, 'create', broken)
    stub_run(monkeypatch, launcher, workspace, code, 'Done.\n', seen)
    assert run_main(launcher, workspace) == launcher.SNAPSHOT_EXIT_CODE == 2
    err = capsys.readouterr().err
    assert 'WARNING: snapshot creation failed: OSError: disk full' in err
    assert 'ERROR: snapshot creation failed; L1 run aborted before launch (fail-closed).' in err
    assert 'SNAPSHOT CREATED' not in err
    assert seen == [] and app_text(workspace) == ORIGINAL
    with closing(sqlite3.connect(os.environ[tdb.ENV_DB])) as conn:
        assert conn.execute('SELECT exit_code, status FROM runs').fetchall() == [(2, 'FAIL_EXIT_CODE')]


def test_rollback_failure_keeps_exit_code(launcher, workspace, monkeypatch, capsys):
    def broken(workspace_path, snapshot_id):
        raise RuntimeError('1 file(s) could not be restored')

    monkeypatch.setattr(launcher.snapshot_manager, 'rollback', broken)
    stub_run(monkeypatch, launcher, workspace, 9, 'Suite failed.\n')
    assert run_main(launcher, workspace) == 9
    err = capsys.readouterr().err
    assert 'WARNING: auto-rollback failed: RuntimeError' in err
    assert 'AUTO-ROLLBACK TRIGGERED' not in err


FAILURE_POSIX = 'app/core.py:12:1: [FAIL] ValueError: bad input\n'
FAILURE_BLOCK = '<previous_failure>\n' + FAILURE_POSIX + '</previous_failure>\n'


def retry_orders(radius=''):
    return ('<context>\nTask: Retry demo\n</context>\n'
            '<task>\nEXECUTE: fix\n</task>\n'
            '<blast_radius>\n' + radius + '</blast_radius>\n'
            '<invariants>\n- a\n</invariants>\n'
            '<effort_budget>\nTIER: 2\n</effort_budget>\n'
            '<invariants_post>\n- b\n</invariants_post>\n')


def write_pad(root, name, text):
    (root / '.scratchpad' / name).write_text(text, encoding='ascii')


def capture_orders(monkeypatch, launcher, root, seen):
    '''Replaces subprocess.run with a passing L1 stand-in that records the orders it was fed.'''
    def run(*args, **kwargs):
        seen.append((root / '.scratchpad' / 'l1_orders.txt').read_text(encoding='utf-8'))
        write_pad(root, 'l1_response.md', 'All green.\n')
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(launcher.subprocess, 'run', run)


@pytest.fixture
def sm(monkeypatch):
    if not (LAUNCHER_DIR / 'snapshot_manager.py').is_file():
        pytest.skip('snapshot_manager.py not present at ' + str(LAUNCHER_DIR))
    monkeypatch.syspath_prepend(str(LAUNCHER_DIR))
    return importlib.import_module('snapshot_manager')


def seed_untracked(root):
    '''Creates post-snapshot files: removable ones, a read-only one, and protected ones.'''
    (root / 'src' / 'new.py').write_text('x = 1\n', encoding='ascii')
    (root / 'pkg' / 'deep').mkdir(parents=True)
    (root / 'pkg' / 'deep' / 'mod.py').write_text('y = 2\n', encoding='ascii')
    locked = root / 'locked.txt'
    locked.write_text('locked\n', encoding='ascii')
    os.chmod(locked, stat.S_IREAD)
    (root / '.scratchpad' / 'stubs').mkdir()
    write_pad(root, 'notes.txt', 'keep\n')
    (root / '.scratchpad' / 'stubs' / 'a.py').write_text('z = 3\n', encoding='ascii')
    (root / 'node_modules' / 'lib').mkdir(parents=True)
    (root / 'node_modules' / 'lib' / 'index.js').write_text('1;\n', encoding='ascii')


def output_lines(capsys):
    return capsys.readouterr().out.splitlines()


def test_rollback_clean_untracked_removes_new_files(sm, workspace, capsys):
    snapshot_id = sm.create(str(workspace))
    seed_untracked(workspace)
    (workspace / 'src' / 'app.py').write_text(MUTATED, encoding='ascii')
    sm.rollback(str(workspace), snapshot_id, clean_untracked=True)
    lines = output_lines(capsys)
    assert app_text(workspace) == ORIGINAL
    assert not (workspace / 'src' / 'new.py').exists()
    assert not (workspace / 'pkg').exists()
    assert not (workspace / 'locked.txt').exists()
    assert (workspace / 'src').is_dir()
    assert (workspace / '.scratchpad' / 'notes.txt').read_text(encoding='ascii') == 'keep\n'
    assert (workspace / '.scratchpad' / 'stubs' / 'a.py').is_file()
    assert (workspace / '.scratchpad' / 'l1_orders.txt').is_file()
    assert (workspace / 'node_modules' / 'lib' / 'index.js').is_file()
    for rel in (os.path.join('src', 'new.py'), os.path.join('pkg', 'deep', 'mod.py'), 'locked.txt'):
        assert 'removed untracked: ' + rel in lines
    assert 'untracked: ' + os.path.join('.scratchpad', 'notes.txt') in lines
    assert not any(line.startswith('removed untracked: .scratchpad') for line in lines)
    assert not any('node_modules' in line for line in lines)


def test_rollback_default_reports_untracked_only(sm, workspace, capsys):
    snapshot_id = sm.create(str(workspace))
    seed_untracked(workspace)
    sm.rollback(str(workspace), snapshot_id)
    lines = output_lines(capsys)
    assert (workspace / 'pkg' / 'deep' / 'mod.py').is_file()
    assert (workspace / 'src' / 'new.py').is_file()
    assert 'untracked: ' + os.path.join('pkg', 'deep', 'mod.py') in lines
    assert not any(line.startswith('removed untracked:') for line in lines)


@pytest.mark.parametrize('clean', [True, False])
def test_cli_clean_untracked_flag(sm, workspace, capsys, clean):
    snapshot_id = sm.create(str(workspace))
    (workspace / 'pkg').mkdir()
    (workspace / 'pkg' / 'extra.py').write_text('x = 1\n', encoding='ascii')
    flag = ['--clean-untracked'] if clean else []
    assert sm.main(['rollback', str(workspace), snapshot_id] + flag) == 0
    assert (workspace / 'pkg').exists() is not clean
    marker = 'removed untracked: ' if clean else 'untracked: '
    assert marker + os.path.join('pkg', 'extra.py') in output_lines(capsys)


def test_cli_clean_untracked_rejected_outside_rollback(sm, workspace, capsys):
    assert sm.main(['create', str(workspace), '--clean-untracked']) == 2
    assert 'usage:' in capsys.readouterr().err


def test_previous_failure_injected_before_task(launcher, workspace, monkeypatch, capsys):
    write_pad(workspace, 'l1_orders.txt', retry_orders())
    write_pad(workspace, 'last_failure.posix', FAILURE_POSIX)
    seen = []
    capture_orders(monkeypatch, launcher, workspace, seen)
    assert run_main(launcher, workspace) == 0
    assert FAILURE_BLOCK + '<task>' in seen[0]
    assert seen[0].count('<previous_failure>') == 1
    assert 'PREVIOUS FAILURE INJECTED' in capsys.readouterr().err


def test_previous_failure_rewrites_orders_file(launcher, workspace):
    orders = workspace / '.scratchpad' / 'l1_orders.txt'
    write_pad(workspace, 'last_failure.posix', FAILURE_POSIX)
    fed = launcher.inject_previous_failure(str(workspace), str(orders), ORDERS)
    assert '</context>\n' + FAILURE_BLOCK in fed
    assert orders.read_text(encoding='utf-8') == fed
    bare = 'plain orders\n'
    assert launcher.inject_previous_failure(str(workspace), str(orders), bare) == FAILURE_BLOCK + bare


def test_previous_failure_not_injected_twice(launcher, workspace, monkeypatch, capsys):
    text = retry_orders().replace('<task>', FAILURE_BLOCK + '<task>')
    write_pad(workspace, 'l1_orders.txt', text)
    write_pad(workspace, 'last_failure.posix', 'other.py:1:1: [FAIL] Error: new\n')
    seen = []
    capture_orders(monkeypatch, launcher, workspace, seen)
    assert run_main(launcher, workspace) == 0
    assert seen[0].count('<previous_failure>') == 1
    assert 'other.py' not in seen[0]
    assert 'PREVIOUS FAILURE INJECTED' not in capsys.readouterr().err


@pytest.mark.parametrize('content', [None, '', '\n\n'])
def test_previous_failure_skipped_when_absent_or_empty(launcher, workspace, monkeypatch, content):
    write_pad(workspace, 'l1_orders.txt', retry_orders())
    if content is not None:
        write_pad(workspace, 'last_failure.posix', content)
    seen = []
    capture_orders(monkeypatch, launcher, workspace, seen)
    assert run_main(launcher, workspace) == 0
    assert '<previous_failure>' not in seen[0]


def big_module(count):
    return ''.join('def f%d(a):\n    total = a + %d\n    return total\n' % (i, i) for i in range(count))


@pytest.mark.parametrize('form', ['native', 'posix', 'relative'])
def test_stubs_generated_for_large_blast_radius_files(launcher, workspace, monkeypatch, capsys, form):
    big = workspace / 'src' / 'big.py'
    big.write_text(big_module(30), encoding='ascii')
    named = {'native': str(big), 'posix': big.as_posix(), 'relative': 'src/big.py'}[form]
    radius = '- ' + named + ': core module\n- ' + str(workspace / 'src' / 'app.py') + '\n- src/missing.ts\n'
    write_pad(workspace, 'l1_orders.txt', retry_orders(radius))
    seen = []
    capture_orders(monkeypatch, launcher, workspace, seen)
    assert run_main(launcher, workspace) == 0
    stubs = workspace / '.scratchpad' / 'stubs'
    files = sorted(stubs.iterdir())
    assert [p.name for p in files] == [launcher.stub_name(named, set())]
    stub = files[0].read_text(encoding='utf-8')
    assert 'def f0(a):' in stub and 'total = a' not in stub
    assert 'STUBS GENERATED: 1 file(s) in .scratchpad/stubs/\n' in capsys.readouterr().err
    assert len(seen) == 1


def test_stub_names_are_unique(launcher):
    used = set()
    first = launcher.stub_name('C:/a/b.py', used)
    second = launcher.stub_name('C:/a/b.py', used)
    assert first == 'C_a_b.py' and second != first


@pytest.mark.parametrize('mode', ['missing', 'broken'])
def test_stub_generation_failure_does_not_abort(launcher, workspace, monkeypatch, capsys, mode):
    big = workspace / 'src' / 'big.py'
    big.write_text(big_module(30), encoding='ascii')
    real = launcher.load_script_module

    def load(name, folders=None):
        if name != launcher.SLICER_MODULE:
            return real(name, folders)
        if mode == 'broken':
            raise ImportError('slicer exploded')
        return None

    monkeypatch.setattr(launcher, 'load_script_module', load)
    write_pad(workspace, 'l1_orders.txt', retry_orders('- ' + str(big) + '\n'))
    seen = []
    capture_orders(monkeypatch, launcher, workspace, seen)
    assert run_main(launcher, workspace) == 0
    err = capsys.readouterr().err
    assert 'WARNING: ast_slicer' in err
    assert 'STUBS GENERATED' not in err
    assert not (workspace / '.scratchpad' / 'stubs').exists()
    assert len(seen) == 1


def test_rollback_snapshot_requests_clean_untracked(launcher, monkeypatch):
    calls = []

    def rollback(workspace, snapshot_id, clean_untracked=False):
        calls.append((workspace, snapshot_id, clean_untracked))

    monkeypatch.setattr(launcher.snapshot_manager, 'rollback', rollback)
    launcher.rollback_snapshot('ws', 'sid', launcher.STATUS_FAIL_EXIT_CODE)
    assert calls == [('ws', 'sid', True)]


def test_rollback_snapshot_falls_back_to_two_args(launcher, monkeypatch, capsys):
    calls = []

    def rollback(workspace, snapshot_id):
        calls.append((workspace, snapshot_id))

    monkeypatch.setattr(launcher.snapshot_manager, 'rollback', rollback)
    launcher.rollback_snapshot('ws', 'sid', launcher.STATUS_FAIL_EXIT_CODE)
    assert calls == [('ws', 'sid')]
    assert 'AUTO-ROLLBACK TRIGGERED' in capsys.readouterr().err


def test_failed_run_removes_untracked_files(launcher, workspace, monkeypatch):
    def run(*args, **kwargs):
        (workspace / 'gen' / 'sub').mkdir(parents=True)
        (workspace / 'gen' / 'sub' / 'new.py').write_text('x = 1\n', encoding='ascii')
        write_pad(workspace, 'l1_response.md', 'Run log:\n' + TRACE)
        return SimpleNamespace(returncode=1)

    monkeypatch.setattr(launcher.subprocess, 'run', run)
    assert run_main(launcher, workspace) == 1
    assert not (workspace / 'gen').exists()
    assert (workspace / '.scratchpad' / 'l1_response.md').is_file()
    assert (workspace / '.scratchpad' / 'last_failure.posix').is_file()
