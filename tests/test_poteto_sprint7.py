'''Tests for Task 10.2: post-run TARGETS verification with rollback, and recovery distillation after PASS.'''
from __future__ import annotations

import importlib
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

LAUNCHER_DIR = Path(os.environ.get(
    'HIVE_L1_LAUNCHER_DIR',
    str(Path.home() / '.gemini' / 'config' / 'skills' / 'l1-order-compiler' / 'scripts')))
SCRIPTS_DIR = Path(__file__).resolve().parent.parent
LAUNCHER = LAUNCHER_DIR / 'l1_launcher.py'
HATCH = '#' + ' no' + 'qa'
ORIGINAL = 'value = 1\n'
CLEAN = 'def total(a, b):\n    return a + b\n'
ALERT_PANEL = "export function Panel() {\n  window.alert('saved');\n  return null;\n}\n"
STALE_POSIX = 'src/app.py:3:1: [FAIL] ValueError: stale input\n'
AGENT = ('import json\n'
         'import sys\n'
         'from pathlib import Path\n'
         'plan = json.loads(Path(sys.argv[1]).read_text(encoding="ascii"))\n'
         'Path(plan["capture"]).write_text(sys.stdin.read(), encoding="utf-8")\n'
         'for name, body in plan["writes"].items():\n'
         '    Path(name).parent.mkdir(parents=True, exist_ok=True)\n'
         '    Path(name).write_text(body, encoding="ascii", newline="\\n")\n'
         'print("All checks green.")\n')


@pytest.fixture
def launcher(monkeypatch):
    if not LAUNCHER.is_file():
        pytest.skip('l1_launcher.py not present at ' + str(LAUNCHER_DIR))
    monkeypatch.syspath_prepend(str(LAUNCHER_DIR))
    monkeypatch.setenv('HIVE_SCRIPTS_DIR', str(SCRIPTS_DIR))
    return importlib.import_module('l1_launcher')


@pytest.fixture
def workspace(tmp_path, launcher):
    root = tmp_path / 'DemoProj'
    (root / '.scratchpad').mkdir(parents=True)
    (root / 'src').mkdir()
    (root / 'src' / 'app.py').write_text(ORIGINAL, encoding='ascii')
    return root


def orders(*targets):
    return ('<context>\nTask: Sprint7 demo\n</context>\n'
            '<task>\nEXECUTE: write the targets\nTARGETS:\n'
            + ''.join('- ' + str(target) + '\n' for target in targets)
            + '\nThen report.\n</task>\n'
            '<invariants>\n- a\n</invariants>\n'
            '<effort_budget>\nTIER: 2\n</effort_budget>\n'
            '<invariants_post>\n- b\n</invariants_post>\n')


def pad(root, name):
    return root / '.scratchpad' / name


def launch(tmp_path, root, text, writes):
    '''Runs the real launcher in a subprocess with a claude.cmd stand-in that edits the workspace.'''
    pad(root, 'l1_orders.txt').write_text(text, encoding='ascii')
    runs = len(list(tmp_path.glob('fed_*.txt')))
    capture = tmp_path / ('fed_%d.txt' % runs)
    plan = tmp_path / 'plan.json'
    plan.write_text(json.dumps({'capture': str(capture), 'writes': writes}), encoding='ascii')
    agent = tmp_path / 'agent.py'
    agent.write_text(AGENT, encoding='ascii')
    shims = tmp_path / 'bin'
    shims.mkdir(exist_ok=True)
    (shims / 'claude.cmd').write_text('@"%s" "%s" "%s"\n' % (sys.executable, agent, plan), encoding='ascii')
    posix_shim = shims / 'claude'
    posix_shim.write_text('#!/bin/sh\nexec "%s" "%s" "%s" "$@"\n' % (sys.executable, agent, plan), encoding='ascii')
    posix_shim.chmod(0o755)
    env = dict(os.environ, PATH=str(shims) + os.pathsep + os.environ.get('PATH', ''),
               HIVE_TELEMETRY_DB=str(tmp_path / 'telemetry.db'), HIVE_SCRIPTS_DIR=str(SCRIPTS_DIR),
               PYTHONPATH=str(SCRIPTS_DIR))
    proc = subprocess.run([sys.executable, str(LAUNCHER), str(root)], env=env, capture_output=True, text=True,
                          timeout=300)
    return proc, capture.read_text(encoding='utf-8')


def telemetry(tmp_path):
    with closing(sqlite3.connect(str(tmp_path / 'telemetry.db'))) as conn:
        statuses = [row[0] for row in conn.execute('SELECT status FROM runs')]
        failures = list(conn.execute('SELECT file, error_type, message FROM test_failures'))
    return statuses, failures


def test_target_paths_extracts_unique_targets(launcher):
    post_verify = importlib.import_module('l1_post_verify')
    text = ('TARGETS:\n- C:\\outside\\prose.py\n'
            '<task>\nGoal: ship it, see notes.py for context.\nTARGETS:\n'
            '- C:\\Users\\dev\\app\\core.py\n'
            '- /srv/web/Panel.tsx\n'
            '  src/styles/site.css (new)\n'
            '- C:\\Users\\dev\\app\\core.py\n'
            '\n- later.py\n</task>\n'
            '<blast_radius>\n- other.py\n</blast_radius>\n')
    assert launcher.target_paths(text) == ['C:\\Users\\dev\\app\\core.py', '/srv/web/Panel.tsx', 'src/styles/site.css']
    stopped = '<task>\nTARGETS:\n- a/one.py\nRun the suite afterwards.\n- b/two.py\n</task>\n'
    assert launcher.target_paths(stopped) == ['a/one.py']
    assert launcher.target_paths('TARGETS:\n- a.py\n') == []
    assert launcher.target_paths('<task>\nno list here\n</task>\n') == []
    assert launcher.target_paths is post_verify.target_paths
    assert launcher.verify_targets is post_verify.verify_targets
    assert launcher.distill_recovery is post_verify.distill_recovery


def test_verify_targets_catches_escape_hatch_and_triggers_rollback(tmp_path, workspace):
    app = workspace / 'src' / 'app.py'
    proc, _ = launch(tmp_path, workspace, orders('src/app.py'), {str(app): 'import os  ' + HATCH + '\n'})
    assert proc.returncode == 1, proc.stderr
    assert 'POST-VERIFY REJECTION: Target verification failed; workspace rolled back.' in proc.stderr
    assert 'AUTO-ROLLBACK TRIGGERED' in proc.stderr
    assert app.read_text(encoding='ascii') == ORIGINAL
    posix = pad(workspace, 'last_failure.posix').read_text(encoding='ascii')
    assert posix.startswith(str(app) + ':1:1: [FAIL] PostVerifyError: no_escape_hatches: line 1')
    records = json.loads(pad(workspace, 'last_failure.json').read_text(encoding='ascii'))
    assert records[0]['error_type'] == 'PostVerifyError' and records[0]['line'] == 1 and records[0]['col'] == 1
    statuses, failures = telemetry(tmp_path)
    assert statuses == ['FAIL_EXIT_CODE']
    assert (str(app), 'PostVerifyError') in [(row[0], row[1]) for row in failures]
    assert any(row[2].startswith('no_escape_hatches') for row in failures)


def test_verify_targets_catches_ui_quality_violation_on_tsx(tmp_path, workspace):
    panel = workspace / 'web' / 'Panel.tsx'
    proc, _ = launch(tmp_path, workspace, orders(panel), {str(panel): ALERT_PANEL})
    assert proc.returncode == 1, proc.stderr
    assert 'POST-VERIFY REJECTION' in proc.stderr
    assert not panel.exists()
    posix = pad(workspace, 'last_failure.posix').read_text(encoding='ascii')
    assert str(panel) + ':1:1: [FAIL] PostVerifyError: ' in posix
    assert '[UI_GATE]' in posix and 'window.alert' in posix
    statuses, failures = telemetry(tmp_path)
    assert statuses == ['FAIL_EXIT_CODE']
    assert [row[1] for row in failures] == ['PostVerifyError'] * len(failures) and failures


def test_verify_targets_passes_clean_target(tmp_path, workspace):
    module = workspace / 'src' / 'calc.py'
    proc, _ = launch(tmp_path, workspace, orders(module), {str(module): CLEAN})
    assert proc.returncode == 0, proc.stderr
    assert 'POST-VERIFY REJECTION' not in proc.stderr
    assert 'TRANSACTION COMMITTED' in proc.stderr
    assert module.read_text(encoding='ascii') == CLEAN
    assert not pad(workspace, 'last_failure.posix').exists()
    assert telemetry(tmp_path) == (['PASS'], [])


def test_verify_targets_rejects_missing_target(tmp_path, workspace):
    module = workspace / 'src' / 'calc.py'
    missing = workspace / 'src' / 'missing.py'
    proc, _ = launch(tmp_path, workspace, orders(module, missing), {str(module): CLEAN})
    assert proc.returncode == 1, proc.stderr
    assert 'POST-VERIFY REJECTION' in proc.stderr
    assert 'missing target file: ' + str(missing) in pad(workspace, 'last_failure.posix').read_text(encoding='ascii')
    assert telemetry(tmp_path)[0] == ['FAIL_EXIT_CODE']

def test_distill_recovery_logs_and_clears_stale_failures(tmp_path, workspace):
    pad(workspace, 'last_failure.posix').write_text(STALE_POSIX, encoding='ascii')
    pad(workspace, 'last_failure.json').write_text('[]\n', encoding='ascii')
    module = workspace / 'src' / 'calc.py'
    proc, fed = launch(tmp_path, workspace, orders(module), {str(module): CLEAN})
    assert proc.returncode == 0, proc.stderr
    assert '<previous_failure>' in fed
    assert 'RECOVERY DISTILLED: Cleared resolved last_failure.posix after PASS.' in proc.stderr
    assert not pad(workspace, 'last_failure.posix').exists()
    assert not pad(workspace, 'last_failure.json').exists()
    raw = pad(workspace, 'recovery_distillations.log').read_bytes()
    assert all(byte < 0x80 for byte in raw) and b'\r' not in raw
    lines = raw.decode('ascii').splitlines()
    assert len(lines) == 1
    assert lines[0].endswith(' task=Sprint7 demo recovered_from=' + STALE_POSIX.strip())
    assert lines[0][:19].count('-') == 2 and lines[0][10] == 'T' and '+00:00 ' in lines[0]
    proc, fed = launch(tmp_path, workspace, orders(module), {str(module): CLEAN})
    assert proc.returncode == 0, proc.stderr
    assert '<previous_failure>' not in fed
    assert 'PREVIOUS FAILURE INJECTED' not in proc.stderr
    assert 'RECOVERY DISTILLED' not in proc.stderr
    assert len(pad(workspace, 'recovery_distillations.log').read_text(encoding='ascii').splitlines()) == 1
    assert telemetry(tmp_path)[0] == ['PASS', 'PASS']
