'''End-to-end resilience suite for the Hive L1 meta-architecture.

Drives l1_launcher.main against an isolated workspace with a stubbed L1
process and checks snapshot, rollback, commit, error sanitizing, telemetry,
lessons injection, and AST slicing on the real Hive scripts.
'''
import ast
import importlib
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import ast_slicer
import lessons_manager as lm
import pytest
import telemetry_db as tdb

SCRIPTS_DIR = Path(__file__).resolve().parent.parent

LAUNCHER_DIR = Path(os.environ.get(
    'HIVE_L1_LAUNCHER_DIR',
    str(Path.home() / '.gemini' / 'config' / 'skills' / 'l1-order-compiler'
        / 'scripts')))
LESSONS = '<lessons>\n- [E2E:FIXTURE] keep fixtures isolated\n</lessons>\n'
BODY = ('<context>\nTask: E2E resilience\n</context>\n'
        '<invariants>\n- a\n</invariants>\n'
        '<effort_budget>\nTIER: 3\n</effort_budget>\n'
        '<invariants_post>\n- b\n</invariants_post>\n')
ORDERS = LESSONS + BODY
BASELINE = {
    'src/app.py': 'value = 1\n',
    'src/util/helpers.py': 'def helper():\n    return 42\n',
    'docs/README.md': 'baseline docs\n',
}
MUTATED_APP = 'value = 2\n'
MUTATED_DOCS = 'mutated docs\n'
CREATED = 'src/generated/extra.py'
TRACE = ('Traceback (most recent call last):\n'
         '  File "C:/Python314/Lib/site-packages/_pytest/runner.py",'
         ' line 99, in call\n'
         '    item.runtest()\n'
         '  File "app/core.py", line 12, in run\n'
         '    compute()\n'
         'ValueError: bad input\n')
EXPECTED_POSIX = 'app/core.py:12:1: [FAIL] ValueError: bad input'
CLEAN_RESPONSE = 'Task complete. Tests: 3 passed in 0.12s.\n'
REAL_SCRIPTS = ('telemetry_db.py', 'ast_slicer.py', 'lessons_manager.py',
                'error_sanitizer.py', 'snapshot_manager.py')
MIN_REDUCTION = 0.40
SEED_RUNS = (
    ('HiveA', 'opus', 10.0, 0, tdb.STATUS_PASS),
    ('HiveA', 'opus', 20.0, 1, 'FAIL_EXIT_CODE'),
    ('HiveA', 'sonnet', 4.0, 0, tdb.STATUS_PASS),
    ('HiveB', 'sonnet', 6.0, 1, 'REJECTED_DISCLAIMER'),
)


@pytest.fixture
def env(monkeypatch, tmp_path):
    '''Isolated workspace, private telemetry DB, and the imported launcher.'''
    if not (LAUNCHER_DIR / 'l1_launcher.py').is_file():
        pytest.skip('l1_launcher.py not present at ' + str(LAUNCHER_DIR))
    mp = monkeypatch
    db = str(tmp_path / 'hive_telemetry.db')
    mp.syspath_prepend(str(LAUNCHER_DIR))
    mp.setenv(tdb.ENV_DB, db)
    mp.setenv('HIVE_SCRIPTS_DIR', str(SCRIPTS_DIR))
    root = tmp_path / 'E2EProj'
    (root / '.scratchpad').mkdir(parents=True)
    (root / '.scratchpad' / 'l1_orders.txt').write_text(ORDERS, encoding='ascii')
    for rel, text in BASELINE.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding='ascii')
    launcher = importlib.import_module('l1_launcher')
    return SimpleNamespace(launcher=launcher, root=root, mp=mp, db=db,
                           pad=root / '.scratchpad')


def tree_state(root):
    '''Maps every workspace file outside .scratchpad to its text content.'''
    state = {}
    for path in sorted(root.rglob('*')):
        rel = path.relative_to(root).as_posix()
        if path.is_file() and not rel.startswith('.scratchpad/'):
            state[rel] = path.read_text(encoding='ascii')
    return state


def snapshot_ids(root):
    base = root / '.scratchpad' / 'snapshots'
    if not base.is_dir():
        return []
    return sorted(p.name for p in base.iterdir() if p.is_dir())


def install_l1(env, returncode, response, seen):
    '''Replaces subprocess.run with an L1 stand-in that mutates the workspace.'''
    root = env.root

    def run(*args, **kwargs):
        orders = (root / '.scratchpad' / 'l1_orders.txt').read_text(encoding='utf-8')
        seen.append({'snapshots': snapshot_ids(root), 'orders': orders})
        (root / 'src' / 'app.py').write_text(MUTATED_APP, encoding='ascii')
        (root / 'src' / 'util' / 'helpers.py').unlink()
        (root / 'docs' / 'README.md').write_text(MUTATED_DOCS, encoding='ascii')
        (root / 'src' / 'generated').mkdir()
        (root / CREATED).write_text('created = True\n', encoding='ascii')
        (root / '.scratchpad' / 'l1_response.md').write_text(response, encoding='ascii')
        return SimpleNamespace(returncode=returncode)

    env.mp.setattr(env.launcher.subprocess, 'run', run)


def run_main(env):
    return env.launcher.main(['l1_launcher.py', str(env.root)])


def db_rows(db, sql):
    with closing(sqlite3.connect(db)) as conn:
        return conn.execute(sql).fetchall()


def lesson_entries(text):
    block = text.split('<lessons>', 1)[1].split('</lessons>', 1)[0]
    return [line for line in block.splitlines() if line.startswith('- [')]


def script_path(name):
    local = SCRIPTS_DIR / name
    return local if local.is_file() else LAUNCHER_DIR / name


def seed_telemetry(db):
    for sub, model, duration, code, status in SEED_RUNS:
        found = ['evasive'] if status == 'REJECTED_DISCLAIMER' else None
        tdb.record_run(sub, model, duration, code, status, tier=3,
                       task_name='e2e', disclaimers=found, db_path=db)


def telemetry_cli(db, *args):
    command = [sys.executable, str(SCRIPTS_DIR / 'telemetry_db.py'), '--db', db]
    result = subprocess.run(command + list(args), capture_output=True,
                            text=True, check=False)
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_failed_run_rolls_back_to_baseline(env):
    baseline = tree_state(env.root)
    seen = []
    install_l1(env, 1, 'Run log:\n' + TRACE, seen)
    assert run_main(env) == 1
    assert len(seen) == 1
    assert len(seen[0]['snapshots']) == 1
    assert seen[0]['snapshots'][0] in snapshot_ids(env.root)
    assert len(snapshot_ids(env.root)) >= 2
    assert tree_state(env.root) == baseline
    assert sorted(baseline) == sorted(BASELINE)
    assert not (env.root / CREATED).exists()
    assert not (env.root / 'src' / 'generated').exists()
    assert (env.root / 'src' / 'util').is_dir()
    assert (env.pad / 'l1_response.md').is_file()
    assert (env.pad / 'last_failure.posix').is_file()
    assert (env.pad / 'l1_orders.txt').is_file()


def test_failed_run_writes_sanitized_failure_frames(env):
    install_l1(env, 1, 'Run log:\n' + TRACE, [])
    assert run_main(env) == 1
    posix = (env.pad / 'last_failure.posix').read_text(encoding='ascii')
    assert posix.splitlines() == [EXPECTED_POSIX]
    raw = (env.pad / 'last_failure.json').read_text(encoding='ascii')
    assert 'site-packages' not in posix + raw
    assert raw.isascii()
    payload = json.loads(raw)
    assert payload['file'] == 'app/core.py'
    assert payload['line'] == 12
    assert [f['file'] for f in payload['failures']] == ['app/core.py']


def test_failed_run_is_recorded_in_telemetry(env):
    install_l1(env, 1, 'Run log:\n' + TRACE, [])
    assert run_main(env) == 1
    runs = db_rows(env.db, 'SELECT id, subproject, tier, exit_code, status, '
                           'disclaimers_count FROM runs')
    assert len(runs) == 1
    run_id, subproject, tier, exit_code, status, disclaimers = runs[0]
    assert (subproject, tier, exit_code) == ('E2EProj', 3, 1)
    assert status == 'FAIL_EXIT_CODE'
    assert status != tdb.STATUS_PASS
    assert disclaimers == 0
    failures = db_rows(env.db, 'SELECT run_id, file, line, col, error_type, '
                               'message FROM test_failures')
    assert failures == [(run_id, 'app/core.py', 12, 1, 'ValueError', 'bad input')]
    history = tdb.get_history(limit=5, db_path=env.db)
    assert [row['status'] for row in history] == ['FAIL_EXIT_CODE']


def test_successful_run_commits_workspace_changes(env):
    seen = []
    install_l1(env, 0, CLEAN_RESPONSE, seen)
    assert run_main(env) == 0
    assert len(seen) == 1
    state = tree_state(env.root)
    assert state['src/app.py'] == MUTATED_APP
    assert state['docs/README.md'] == MUTATED_DOCS
    assert 'src/util/helpers.py' not in state
    assert state[CREATED] == 'created = True\n'
    assert not (env.pad / 'last_failure.posix').exists()
    assert not (env.pad / 'last_failure.json').exists()


def test_successful_run_is_recorded_as_pass(env):
    install_l1(env, 0, CLEAN_RESPONSE, [])
    assert run_main(env) == 0
    runs = db_rows(env.db, 'SELECT subproject, exit_code, status, '
                           'disclaimers_count FROM runs')
    assert runs == [('E2EProj', 0, tdb.STATUS_PASS, 0)]
    assert db_rows(env.db, 'SELECT COUNT(*) FROM test_failures') == [(0,)]
    stats = tdb.get_stats(db_path=env.db)
    assert (stats['total_runs'], stats['pass_count'], stats['fail_count']) == (1, 1, 0)


def test_launcher_injects_ledger_lessons_before_execution(env):
    ledger = lm.query_lessons(limit=5)
    assert 1 <= len(ledger) <= 5
    expected = lm.format_lessons(ledger, fmt='order')
    (env.pad / 'l1_orders.txt').write_text(BODY, encoding='ascii')
    seen = []
    install_l1(env, 0, CLEAN_RESPONSE, seen)
    assert run_main(env) == 0
    fed = seen[0]['orders']
    assert expected.strip() in fed
    entries = lesson_entries(fed)
    assert len(entries) == len(ledger)
    assert len(entries) <= env.launcher.LESSONS_LIMIT == 5
    assert '<invariants_post>' in fed
    assert fed.count('<lessons>') == 1


def test_enrich_orders_caps_injection_at_five_lessons(env, tmp_path):
    ledger_root = tmp_path / 'ledger'
    for index in range(7):
        added = lm.add_lesson('E2E:CAP', 'lesson number %d' % index,
                              root=ledger_root, today='2026-11-%02d' % (index + 1))
        assert added
    assert len(lm.query_lessons(limit=50, root=ledger_root)) == 7
    manager = SimpleNamespace(
        query_lessons=lambda scope=None, limit=5: lm.query_lessons(
            scope=scope, limit=limit, root=ledger_root),
        format_lessons=lm.format_lessons)
    orders = env.pad / 'l1_orders.txt'
    orders.write_text(BODY, encoding='ascii')
    enriched = env.launcher.enrich_orders(str(orders), BODY, manager)
    entries = lesson_entries(enriched)
    assert len(entries) == 5
    assert any('lesson number 6' in line for line in entries)
    assert not any('lesson number 0' in line for line in entries)
    assert orders.read_text(encoding='utf-8') == enriched
    assert env.launcher.enrich_orders(str(orders), ORDERS, manager) == ORDERS


@pytest.mark.parametrize('name', REAL_SCRIPTS)
def test_slicer_compresses_real_hive_scripts(name):
    path = script_path(name)
    if not path.is_file():
        pytest.skip(name + ' not present')
    source = path.read_text(encoding='utf-8')
    sliced = ast_slicer.slice_file(path)
    tree = ast.parse(sliced, filename=name + ':sliced')
    assert isinstance(tree, ast.Module)
    assert sliced.isascii()
    original_lines = len(source.splitlines())
    sliced_lines = len(sliced.splitlines())
    reduction = 1.0 - float(sliced_lines) / original_lines
    assert reduction >= MIN_REDUCTION, '%s: reduction %.3f (%d -> %d lines)' % (
        name, reduction, original_lines, sliced_lines)


def test_slice_python_matches_slice_file_on_real_scripts():
    checked = 0
    for name in REAL_SCRIPTS:
        path = script_path(name)
        if not path.is_file():
            continue
        from_text = ast_slicer.slice_python(path.read_text(encoding='utf-8'))
        assert from_text == ast_slicer.slice_file(path)
        assert isinstance(ast.parse(from_text), ast.Module)
        checked += 1
    assert checked >= 4


def test_telemetry_queries_programmatic(tmp_path):
    db = str(tmp_path / 'stats.db')
    seed_telemetry(db)
    stats = tdb.get_stats(db_path=db)
    assert stats['total_runs'] == 4
    assert (stats['pass_count'], stats['fail_count']) == (2, 2)
    assert stats['success_rate'] == 0.5
    assert stats['avg_duration_by_model'] == {'opus': 15.0, 'sonnet': 5.0}
    assert stats['disclaimer_violations'] == 1
    scoped = tdb.get_stats(subproject='HiveA', db_path=db)
    assert (scoped['total_runs'], scoped['pass_count'], scoped['fail_count']) == (3, 2, 1)
    assert scoped['success_rate'] == round(2.0 / 3.0, 4)
    history = tdb.get_history(limit=10, db_path=db)
    assert len(history) == 4
    assert [row['subproject'] for row in history] == ['HiveB', 'HiveA', 'HiveA', 'HiveA']
    assert sum(row['duration_sec'] for row in history) == 40.0
    assert len(tdb.get_history(limit=2, db_path=db)) == 2
    assert len(tdb.get_history(subproject='HiveB', db_path=db)) == 1


def test_telemetry_queries_cli(tmp_path):
    db = str(tmp_path / 'cli.db')
    seed_telemetry(db)
    stats = json.loads(telemetry_cli(db, 'stats', '--format', 'json'))
    assert stats == tdb.get_stats(db_path=db)
    assert (stats['total_runs'], stats['pass_count'], stats['fail_count']) == (4, 2, 2)
    rows = json.loads(telemetry_cli(db, 'history', '--limit', '3', '--format', 'json'))
    expected = tdb.get_history(limit=3, db_path=db)
    assert [row['status'] for row in rows] == [row['status'] for row in expected]
    assert len(rows) == 3
    table = telemetry_cli(db, 'stats')
    assert 'total_runs' in table
    assert 'avg_duration_sec[opus]' in table


def test_suite_file_is_ascii_and_under_limit():
    raw = Path(__file__).read_bytes()
    assert raw.isascii()
    assert b'\r\n' not in raw
    assert len(raw.splitlines()) < 500
