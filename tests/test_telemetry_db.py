'''Tests for scripts/telemetry_db.py and its l1_launcher.py integration.'''
from __future__ import annotations

import importlib
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
import telemetry_db as tdb

SCRIPTS_DIR = Path(__file__).resolve().parent.parent

SCRIPT = SCRIPTS_DIR / 'telemetry_db.py'
LAUNCHER_DIR = Path(os.environ.get(
    'HIVE_L1_LAUNCHER_DIR',
    str(Path.home() / '.gemini' / 'config' / 'skills' / 'l1-order-compiler'
        / 'scripts')))
EXPECTED_INDEXES = {'idx_runs_timestamp', 'idx_runs_subproject',
                    'idx_runs_model', 'idx_runs_status'}
ORDERS_OK = ('<context>\nTask: Demo telemetry task\n</context>\n'
             '<invariants>\n- a\n</invariants>\n'
             '<effort_budget>\nTIER: 3\n</effort_budget>\n'
             '<invariants_post>\n- b\n</invariants_post>\n')
ORDERS_NO_POST = ('<context>\nTask: Unframed task\n</context>\n'
                  '<effort_budget>\nTIER: 2\n</effort_budget>\n')


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.delenv(tdb.ENV_DB, raising=False)
    return str(tmp_path / 'nested' / 'hive_telemetry.db')


def query(db_path, sql, params=()):
    with closing(sqlite3.connect(db_path)) as conn:
        return conn.execute(sql, params).fetchall()


def run_cli(*args, env_db=None):
    env = dict(os.environ)
    env.pop(tdb.ENV_DB, None)
    if env_db is not None:
        env[tdb.ENV_DB] = env_db
    return subprocess.run([sys.executable, str(SCRIPT)] + list(args),
                          capture_output=True, text=True, env=env, check=False)


def test_init_db_creates_tables_columns_and_indexes(db):
    assert tdb.init_db(db) == db
    assert os.path.isfile(db)
    tables = {row[0] for row in query(
        db, 'SELECT name FROM sqlite_master WHERE type = ?', ('table',))}
    assert {'runs', 'disclaimers', 'test_failures'} <= tables
    indexes = {row[0] for row in query(
        db, 'SELECT name FROM sqlite_master WHERE type = ?', ('index',))}
    assert EXPECTED_INDEXES <= indexes
    columns = {row[1]: (row[2], row[3], row[5])
               for row in query(db, 'PRAGMA table_info(runs)')}
    assert tuple(columns) == tdb.RUN_COLUMNS
    assert columns['id'] == ('TEXT', 0, 1)
    assert columns['duration_sec'] == ('REAL', 1, 0)
    assert columns['tier'] == ('INTEGER', 0, 0)
    failure_cols = [row[1] for row in query(
        db, 'PRAGMA table_info(test_failures)')]
    assert failure_cols == ['id', 'run_id', 'file', 'line', 'col',
                            'error_type', 'message']
    disclaimer_cols = [row[1] for row in query(
        db, 'PRAGMA table_info(disclaimers)')]
    assert disclaimer_cols == ['id', 'run_id', 'phrase', 'context_snippet']


def test_init_db_is_idempotent(db):
    tdb.init_db(db)
    tdb.record_run('P', 'opus', 1.0, 0, 'PASS', db_path=db)
    tdb.init_db(db)
    assert query(db, 'SELECT COUNT(*) FROM runs') == [(1,)]


def test_db_path_resolution_order(tmp_path, monkeypatch):
    monkeypatch.delenv(tdb.ENV_DB, raising=False)
    assert tdb.resolve_db_path() == tdb.DEFAULT_DB
    assert tdb.DEFAULT_DB.lower().endswith(
        os.path.join('the_hive', '.scratchpad', 'hive_telemetry.db'))
    env_path = str(tmp_path / 'env.db')
    monkeypatch.setenv(tdb.ENV_DB, env_path)
    assert tdb.resolve_db_path() == env_path
    assert tdb.resolve_db_path('explicit.db') == 'explicit.db'


def test_record_run_success_row(db):
    run_id = tdb.record_run('DespiecePRO', 'opus', 12.5, 0, 'PASS', tier=3,
                            task_name='Sprint 1', db_path=db)
    rows = query(db, 'SELECT * FROM runs WHERE id = ?', (run_id,))
    assert len(rows) == 1
    row = dict(zip(tdb.RUN_COLUMNS, rows[0], strict=True))
    assert row['subproject'] == 'DespiecePRO'
    assert row['model'] == 'opus'
    assert row['duration_sec'] == 12.5
    assert row['exit_code'] == 0
    assert row['status'] == 'PASS'
    assert row['tier'] == 3
    assert row['task_name'] == 'Sprint 1'
    assert row['disclaimers_count'] == 0
    assert row['timestamp'].endswith('+00:00')
    assert query(db, 'SELECT COUNT(*) FROM disclaimers') == [(0,)]
    assert query(db, 'SELECT COUNT(*) FROM test_failures') == [(0,)]


def test_record_run_ids_are_unique(db):
    ids = {tdb.record_run('P', 'haiku', 0.1, 0, 'PASS', db_path=db)
           for _ in range(20)}
    assert len(ids) == 20


def test_record_run_cascades_disclaimers_and_failures(db):
    disclaimers = ['untested', {'phrase': 'not verified',
                                'context_snippet': 'step 3 not verified'}]
    failures = [
        {'file': 'a.py', 'line': 10, 'col': 2, 'error_type': 'AssertionError',
         'message': 'boom'},
        {'file': 'b.py'},
    ]
    run_id = tdb.record_run('Hive', 'sonnet', 3.0, 1, 'REJECTED_DISCLAIMER',
                            disclaimers=disclaimers, failures=failures,
                            db_path=db)
    assert query(db, 'SELECT disclaimers_count FROM runs WHERE id = ?',
                 (run_id,)) == [(2,)]
    assert query(db, 'SELECT run_id, phrase, context_snippet FROM disclaimers '
                     'ORDER BY id') == [
        (run_id, 'untested', None),
        (run_id, 'not verified', 'step 3 not verified')]
    assert query(db, 'SELECT run_id, file, line, col, error_type, message '
                     'FROM test_failures ORDER BY id') == [
        (run_id, 'a.py', 10, 2, 'AssertionError', 'boom'),
        (run_id, 'b.py', None, None, None, None)]


@pytest.mark.parametrize('status', tdb.STATUSES)
def test_record_run_accepts_every_status(db, status):
    run_id = tdb.record_run('P', 'opus', 1.0, 0, status, db_path=db)
    assert query(db, 'SELECT status FROM runs WHERE id = ?',
                 (run_id,)) == [(status,)]


def test_record_run_rejects_unknown_status(db):
    with pytest.raises(ValueError):
        tdb.record_run('P', 'opus', 1.0, 0, 'MAYBE', db_path=db)
    assert not os.path.exists(db)


def test_get_history_limit_order_and_filter(db):
    ids = [tdb.record_run('A' if i % 2 == 0 else 'B', 'opus', float(i), 0,
                          'PASS', db_path=db) for i in range(6)]
    latest = tdb.get_history(limit=3, db_path=db)
    assert [row['id'] for row in latest] == ids[::-1][:3]
    assert set(latest[0]) == set(tdb.RUN_COLUMNS)
    only_b = tdb.get_history(limit=10, subproject='B', db_path=db)
    assert [row['id'] for row in only_b] == [ids[5], ids[3], ids[1]]
    assert tdb.get_history(limit=10, subproject='C', db_path=db) == []
    assert len(tdb.get_history(db_path=db)) == 6


def test_get_stats_metrics(db):
    tdb.record_run('A', 'opus', 10.0, 0, 'PASS', db_path=db)
    tdb.record_run('A', 'opus', 20.0, 0, 'PASS', db_path=db)
    tdb.record_run('A', 'sonnet', 5.0, 3, 'FAIL_EXIT_CODE', db_path=db)
    tdb.record_run('B', 'sonnet', 7.0, 0, 'REJECTED_DISCLAIMER',
                   disclaimers=['untested'], db_path=db)
    tdb.record_run('B', 'haiku', 0.0, 2, 'REJECTED_SANDWICH', db_path=db)
    stats = tdb.get_stats(db_path=db)
    assert stats == {
        'total_runs': 5, 'pass_count': 2, 'fail_count': 3,
        'success_rate': 0.4,
        'avg_duration_by_model': {'haiku': 0.0, 'opus': 15.0, 'sonnet': 6.0},
        'disclaimer_violations': 1,
    }
    scoped = tdb.get_stats(subproject='A', db_path=db)
    assert scoped['total_runs'] == 3
    assert scoped['pass_count'] == 2
    assert scoped['success_rate'] == round(2 / 3, 4)
    assert scoped['avg_duration_by_model'] == {'opus': 15.0, 'sonnet': 5.0}
    assert scoped['disclaimer_violations'] == 0


def test_get_stats_empty_database(db):
    assert tdb.get_stats(db_path=db) == {
        'total_runs': 0, 'pass_count': 0, 'fail_count': 0,
        'success_rate': 0.0, 'avg_duration_by_model': {},
        'disclaimer_violations': 0}


def test_cli_log_run_history_and_stats(db):
    logged = run_cli('--db', db, 'log-run', '--subproject', 'Hive',
                     '--model', 'opus', '--duration', '4.5', '--exit-code',
                     '0', '--status', 'PASS', '--tier', '3', '--task', 'T1')
    assert logged.returncode == 0, logged.stderr
    run_id = logged.stdout.strip()
    flagged = run_cli('log-run', '--db', db, '--subproject', 'Other',
                      '--model', 'sonnet', '--duration', '1', '--exit-code',
                      '0', '--status', 'REJECTED_DISCLAIMER',
                      '--disclaimers', 'untested, not run')
    assert flagged.returncode == 0, flagged.stderr
    history = run_cli('history', '--db', db, '--limit', '5', '--format',
                      'json')
    assert history.returncode == 0, history.stderr
    rows = json.loads(history.stdout)
    assert [row['subproject'] for row in rows] == ['Other', 'Hive']
    assert rows[1]['id'] == run_id
    assert rows[0]['disclaimers_count'] == 2
    filtered = run_cli('history', '--subproject', 'Hive', '--format', 'json',
                       env_db=db)
    assert [row['id'] for row in json.loads(filtered.stdout)] == [run_id]
    table = run_cli('--db', db, 'history', '--limit', '5')
    assert table.returncode == 0
    assert table.stdout.splitlines()[0].startswith('timestamp')
    assert 'Hive' in table.stdout and 'REJECTED_DISCLAIMER' in table.stdout
    stats = run_cli('stats', '--db', db, '--format', 'json')
    assert json.loads(stats.stdout)['total_runs'] == 2
    assert json.loads(stats.stdout)['disclaimer_violations'] == 1
    stats_table = run_cli('stats', '--subproject', 'Hive', env_db=db)
    assert stats_table.returncode == 0
    assert 'success_rate' in stats_table.stdout
    assert 'avg_duration_sec[opus]' in stats_table.stdout


def test_cli_history_on_empty_database(db):
    result = run_cli('history', '--db', db)
    assert result.returncode == 0
    assert result.stdout.strip() == '(no runs recorded)'


def test_cli_reports_db_error_in_posix_format(tmp_path):
    result = run_cli('stats', '--db', str(tmp_path))
    assert result.returncode == 1
    assert result.stderr.startswith(str(tmp_path) + ':1:1: [ERROR] ')


@pytest.fixture
def launcher(monkeypatch):
    if not (LAUNCHER_DIR / 'l1_launcher.py').is_file():
        pytest.skip('l1_launcher.py not present at ' + str(LAUNCHER_DIR))
    monkeypatch.syspath_prepend(str(LAUNCHER_DIR))
    return importlib.import_module('l1_launcher')


def make_workspace(tmp_path, orders, response):
    workspace = tmp_path / 'DemoProj'
    pad = workspace / '.scratchpad'
    pad.mkdir(parents=True)
    (pad / 'l1_orders.txt').write_text(orders, encoding='ascii')
    (pad / 'l1_response.md').write_text(response, encoding='ascii')
    return workspace


def fake_run(monkeypatch, launcher, returncode, workspace=None, response=''):
    '''Stands in for L1; the launcher clears stale responses, so L1 writes its response during the run.'''
    calls = []

    def run(*args, **kwargs):
        calls.append(args)
        if workspace is not None:
            (workspace / '.scratchpad' / 'l1_response.md').write_text(response, encoding='ascii')
        return SimpleNamespace(returncode=returncode)

    monkeypatch.setattr(launcher.subprocess, 'run', run)
    return calls


@pytest.mark.parametrize(
    'orders, response, code, expected_return, status, tier, disclaimers', [
        (ORDERS_OK, 'All checks green.\n', 0, 0, 'PASS', 3, 0),
        (ORDERS_OK, 'Suite failed.\n', 3, 3, 'FAIL_EXIT_CODE', 3, 0),
        (ORDERS_OK, 'Feature untested.\n', 0, 1, 'REJECTED_DISCLAIMER', 3, 1),
        (ORDERS_NO_POST, '', 0, 2, 'REJECTED_SANDWICH', 2, 0),
    ])
def test_launcher_logs_every_status(tmp_path, monkeypatch, launcher, orders,
                                    response, code, expected_return, status,
                                    tier, disclaimers):
    db = str(tmp_path / 'launcher.db')
    monkeypatch.setenv(tdb.ENV_DB, db)
    calls = fake_run(monkeypatch, launcher, code, tmp_path / 'DemoProj', response)
    workspace = make_workspace(tmp_path, orders, response)
    assert launcher.main(['l1_launcher.py', str(workspace)]) == expected_return
    assert len(calls) == (0 if status == 'REJECTED_SANDWICH' else 1)
    rows = tdb.get_history(db_path=db)
    assert len(rows) == 1
    row = rows[0]
    assert row['subproject'] == 'DemoProj'
    assert row['status'] == status
    assert row['tier'] == tier
    assert row['model'] == launcher.resolve_model(orders)
    assert row['exit_code'] == (2 if status == 'REJECTED_SANDWICH' else code)
    assert row['disclaimers_count'] == disclaimers
    assert row['duration_sec'] >= 0.0
    assert row['task_name'] in ('Demo telemetry task', 'Unframed task')


@pytest.mark.parametrize('code', [0, 5])
def test_launcher_db_failure_preserves_exit_code(tmp_path, monkeypatch,
                                                 launcher, capsys, code):
    monkeypatch.setenv(tdb.ENV_DB, str(tmp_path))
    fake_run(monkeypatch, launcher, code)
    workspace = make_workspace(tmp_path, ORDERS_OK, 'Done.\n')
    assert launcher.main(['l1_launcher.py', str(workspace)]) == code
    assert 'WARNING: telemetry logging failed' in capsys.readouterr().err


def test_launcher_classify_status_precedence(launcher):
    assert launcher.classify_status(False, ['untested'], 1) == \
        'REJECTED_SANDWICH'
    assert launcher.classify_status(True, ['untested'], 1) == \
        'REJECTED_DISCLAIMER'
    assert launcher.classify_status(True, [], 1) == 'FAIL_EXIT_CODE'
    assert launcher.classify_status(True, [], 0) == 'PASS'
