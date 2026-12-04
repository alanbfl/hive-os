'''Persistent SQLite telemetry engine for L1 runs in The Hive.

Usage:
  python telemetry_db.py [--db PATH] log-run --subproject P --model M
      --duration S --exit-code C --status ST [--tier T] [--task T]
      [--disclaimers P1,P2]
  python telemetry_db.py [--db PATH] history [--limit N] [--subproject P]
      [--format table|json]
  python telemetry_db.py [--db PATH] stats [--subproject P]
      [--format table|json]
  python telemetry_db.py [--db PATH] purge-synthetic [--apply]
      [--format table|json]

purge-synthetic is a dry run unless --apply is given; --apply copies the
database to a timestamped backup before one atomic delete transaction.
The database path resolves from the db_path argument, then the
HIVE_TELEMETRY_DB environment variable, then DEFAULT_DB.
'''
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
import uuid
from contextlib import closing
from datetime import datetime, timezone
from urllib.request import pathname2url

import hive_paths

ENV_DB = 'HIVE_TELEMETRY_DB'
DEFAULT_DB = os.path.join(str(hive_paths.default_hive_root()), '.scratchpad', 'hive_telemetry.db')
STATUS_PASS = 'PASS'
STATUSES = (STATUS_PASS, 'FAIL_EXIT_CODE', 'REJECTED_DISCLAIMER',
            'REJECTED_SANDWICH', 'CHALLENGE')
RUN_COLUMNS = ('id', 'timestamp', 'subproject', 'task_name', 'tier', 'model',
               'duration_sec', 'exit_code', 'status', 'disclaimers_count')
PEER_EVENT_TYPES = ('PEER_DEBATE_MISSED',)
PEER_EVENT_COLUMNS = ('id', 'timestamp', 'event_type', 'workspace', 'turn_id',
                      'tool_calls', 'response_chars', 'reason')
HISTORY_COLUMNS = ('timestamp', 'subproject', 'tier', 'model', 'duration_sec',
                   'exit_code', 'status', 'disclaimers_count', 'task_name')
SCHEMA_SQL = '''
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    timestamp TEXT NOT NULL,
    subproject TEXT NOT NULL,
    task_name TEXT,
    tier INTEGER,
    model TEXT NOT NULL,
    duration_sec REAL NOT NULL,
    exit_code INTEGER NOT NULL,
    status TEXT NOT NULL,
    disclaimers_count INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS disclaimers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT REFERENCES runs(id),
    phrase TEXT NOT NULL,
    context_snippet TEXT
);
CREATE TABLE IF NOT EXISTS test_failures (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT REFERENCES runs(id),
    file TEXT NOT NULL,
    line INTEGER,
    col INTEGER,
    error_type TEXT,
    message TEXT
);
CREATE INDEX IF NOT EXISTS idx_runs_timestamp ON runs(timestamp);
CREATE INDEX IF NOT EXISTS idx_runs_subproject ON runs(subproject);
CREATE INDEX IF NOT EXISTS idx_runs_model ON runs(model);
CREATE INDEX IF NOT EXISTS idx_runs_status ON runs(status);
CREATE TABLE IF NOT EXISTS peer_events (
    id TEXT PRIMARY KEY,
    timestamp TEXT NOT NULL,
    event_type TEXT NOT NULL,
    workspace TEXT NOT NULL,
    turn_id TEXT,
    tool_calls INTEGER DEFAULT 0,
    response_chars INTEGER DEFAULT 0,
    reason TEXT
);
CREATE INDEX IF NOT EXISTS idx_peer_events_timestamp ON peer_events(timestamp);
'''
SYNTHETIC_REGEX = re.compile(r'^(?:tmp[a-z0-9_]{6,}|pytest-.*)$')
DEPENDENT_TABLES = ('disclaimers', 'test_failures')
PURGE_TABLES = ('runs',) + DEPENDENT_TABLES
PURGE_CHUNK = 400


def resolve_db_path(db_path=None):
    return db_path or os.environ.get(ENV_DB) or DEFAULT_DB


def _open(db_path=None):
    path = resolve_db_path(db_path)
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA foreign_keys = ON')
        conn.executescript(SCHEMA_SQL)
    except sqlite3.Error:
        conn.close()
        raise
    return conn


def init_db(db_path=None):
    with closing(_open(db_path)):
        return resolve_db_path(db_path)


def _disclaimer_row(item):
    if isinstance(item, str):
        return (item, None)
    return (item['phrase'], item.get('context_snippet'))


def _failure_row(item):
    return (item['file'], item.get('line'), item.get('col'),
            item.get('error_type'), item.get('message'))


def record_run(subproject, model, duration_sec, exit_code, status, tier=None,
               task_name=None, disclaimers=None, failures=None, db_path=None):
    if status not in STATUSES:
        raise ValueError('unknown status: %s' % status)
    disclaimer_rows = [_disclaimer_row(item) for item in disclaimers or ()]
    failure_rows = [_failure_row(item) for item in failures or ()]
    now = datetime.now(timezone.utc)
    run_id = now.strftime('%Y%m%dT%H%M%S%fZ') + '-' + uuid.uuid4().hex
    run_row = (run_id, now.isoformat(timespec='microseconds'), subproject,
               task_name, None if tier is None else int(tier), model,
               float(duration_sec), int(exit_code), status,
               len(disclaimer_rows))
    with closing(_open(db_path)) as conn:
        with conn:
            conn.execute('INSERT INTO runs (' + ', '.join(RUN_COLUMNS)
                         + ') VALUES (' + ', '.join('?' * len(RUN_COLUMNS))
                         + ')', run_row)
            conn.executemany(
                'INSERT INTO disclaimers (run_id, phrase, context_snippet) '
                'VALUES (?, ?, ?)',
                [(run_id,) + row for row in disclaimer_rows])
            conn.executemany(
                'INSERT INTO test_failures '
                '(run_id, file, line, col, error_type, message) '
                'VALUES (?, ?, ?, ?, ?, ?)',
                [(run_id,) + row for row in failure_rows])
    return run_id


def record_peer_event(event_type, workspace, turn_id=None, tool_calls=0,
                      response_chars=0, reason=None, dedupe=True,
                      db_path=None):
    '''Insert one peer_events row; with dedupe, an event_type and turn_id
    pair already recorded returns the existing id without a new row.'''
    if event_type not in PEER_EVENT_TYPES:
        raise ValueError('unknown peer event type: %s' % event_type)
    now = datetime.now(timezone.utc)
    event_id = now.strftime('%Y%m%dT%H%M%S%fZ') + '-' + uuid.uuid4().hex
    row = (event_id, now.isoformat(timespec='microseconds'), event_type,
           str(workspace), turn_id, int(tool_calls), int(response_chars),
           reason)
    with closing(_open(db_path)) as conn:
        conn.isolation_level = None
        conn.execute('BEGIN IMMEDIATE')
        try:
            existing = None
            if dedupe and turn_id is not None:
                existing = conn.execute(
                    'SELECT id FROM peer_events WHERE event_type = ? AND '
                    'turn_id = ? ORDER BY rowid LIMIT 1',
                    (event_type, turn_id)).fetchone()
            if existing is None:
                conn.execute('INSERT INTO peer_events ('
                             + ', '.join(PEER_EVENT_COLUMNS) + ') VALUES ('
                             + ', '.join('?' * len(PEER_EVENT_COLUMNS))
                             + ')', row)
            conn.execute('COMMIT')
        except BaseException:
            if conn.in_transaction:
                conn.execute('ROLLBACK')
            raise
    return event_id if existing is None else existing[0]


def get_peer_events(event_type=None, workspace=None, limit=50, db_path=None):
    '''Newest-first peer_events rows, filtered by event_type and workspace.'''
    filters = [(column, value) for column, value in
               (('event_type', event_type), ('workspace', workspace))
               if value is not None]
    where = (' WHERE ' + ' AND '.join(column + ' = ?' for column, _ in filters)
             if filters else '')
    query = ('SELECT ' + ', '.join(PEER_EVENT_COLUMNS) + ' FROM peer_events'
             + where + ' ORDER BY timestamp DESC, rowid DESC LIMIT ?')
    params = tuple(value for _, value in filters) + (int(limit),)
    with closing(_open(db_path)) as conn:
        rows = conn.execute(query, params).fetchall()
    return [dict(row) for row in rows]


def _scope(subproject):
    if subproject is None:
        return '', ()
    return ' WHERE subproject = ?', (subproject,)


def get_history(limit=10, subproject=None, db_path=None):
    where, params = _scope(subproject)
    query = ('SELECT ' + ', '.join(RUN_COLUMNS) + ' FROM runs' + where
             + ' ORDER BY timestamp DESC, rowid DESC LIMIT ?')
    with closing(_open(db_path)) as conn:
        rows = conn.execute(query, params + (int(limit),)).fetchall()
    return [dict(row) for row in rows]


def get_stats(subproject=None, db_path=None):
    where, params = _scope(subproject)
    with closing(_open(db_path)) as conn:
        totals = conn.execute(
            'SELECT COUNT(*), COALESCE(SUM(status = ?), 0), '
            'COALESCE(SUM(disclaimers_count > 0), 0) FROM runs' + where,
            (STATUS_PASS,) + params).fetchone()
        averages = conn.execute(
            'SELECT model, AVG(duration_sec) FROM runs' + where
            + ' GROUP BY model ORDER BY model', params).fetchall()
    total, passed, violations = totals[0], totals[1], totals[2]
    return {
        'total_runs': total,
        'pass_count': passed,
        'fail_count': total - passed,
        'success_rate': round(passed / total, 4) if total else 0.0,
        'avg_duration_by_model': {row[0]: round(row[1], 3) for row in averages},
        'disclaimer_violations': violations,
    }


def is_synthetic_subproject(name):
    '''True for tempfile-shaped tmp names (6+ of [a-z0-9_]) and pytest- prefixed names.'''
    return isinstance(name, str) and SYNTHETIC_REGEX.match(name) is not None


def _existing_db(db_path):
    path = os.path.abspath(resolve_db_path(db_path))
    if not os.path.isfile(path):
        raise OSError('telemetry database is a directory' if os.path.isdir(path) else 'telemetry database not found')
    return path


def _chunked(table, column, run_ids, verb):
    for start in range(0, len(run_ids), PURGE_CHUNK):
        chunk = run_ids[start:start + PURGE_CHUNK]
        yield (verb + ' FROM ' + table + ' WHERE ' + column + ' IN ('
               + ', '.join('?' * len(chunk)) + ')', chunk)


def _scan_synthetic(conn):
    rows = conn.execute('SELECT id, subproject FROM runs').fetchall()
    synthetic = [row for row in rows if is_synthetic_subproject(row[1])]
    run_ids = [row[0] for row in synthetic]
    dependents = {table: sum(conn.execute(sql, chunk).fetchone()[0] for sql, chunk
                             in _chunked(table, 'run_id', run_ids, 'SELECT COUNT(*)'))
                  for table in DEPENDENT_TABLES}
    return run_ids, sorted({row[1] for row in synthetic}), dependents, len(rows)


def _delete(conn, table, column, run_ids):
    return sum(conn.execute(sql, chunk).rowcount
               for sql, chunk in _chunked(table, column, run_ids, 'DELETE'))


def _backup(path):
    target = path + '.' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ') + '.bak'
    shutil.copy2(path, target)
    return target


def purge_synthetic(db_path=None, apply=False):
    '''Dry-run count, or backup-first atomic delete of synthetic runs and dependents.'''
    path, deleted, backup = _existing_db(db_path), dict.fromkeys(PURGE_TABLES, 0), None
    if not apply:
        uri = 'file:' + pathname2url(path) + '?mode=ro'
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            run_ids, names, dependents, total = _scan_synthetic(conn)
        mode = 'dry_run'
    else:
        with closing(sqlite3.connect(path, isolation_level=None)) as conn:
            conn.execute('PRAGMA foreign_keys = ON')
            conn.execute('BEGIN IMMEDIATE')
            try:
                run_ids, names, dependents, total = _scan_synthetic(conn)
                if run_ids:
                    backup = _backup(path)
                    for table in DEPENDENT_TABLES:
                        deleted[table] = _delete(conn, table, 'run_id', run_ids)
                    deleted['runs'] = _delete(conn, 'runs', 'id', run_ids)
                    if conn.execute('PRAGMA foreign_key_check').fetchall():
                        raise sqlite3.IntegrityError('foreign_key_check reported orphan rows')
                conn.execute('COMMIT' if run_ids else 'ROLLBACK')
            except BaseException:
                if conn.in_transaction:
                    conn.execute('ROLLBACK')
                raise
        mode = 'applied' if run_ids else 'no_op'
    return {'db': path, 'mode': mode, 'status': mode, 'synthetic_runs': len(run_ids),
            'synthetic_subprojects': names, 'dependent_rows': dependents, 'deleted': deleted,
            'total_runs': total, 'real_runs': total - len(run_ids),
            'remaining_runs': total - deleted['runs'], 'backup_path': backup}


def format_purge(result):
    rows = [{'metric': key, 'value': result[key]} for key in ('mode', 'synthetic_runs', 'total_runs',
                                                               'real_runs', 'remaining_runs', 'backup_path')]
    rows += [{'metric': 'deleted_' + name, 'value': result['deleted'][name]} for name in PURGE_TABLES]
    return format_table(rows, ('metric', 'value'))


def format_table(rows, columns):
    cells = [[('' if row.get(col) is None else str(row.get(col)))
              for col in columns] for row in rows]
    widths = [max([len(col)] + [len(line[i]) for line in cells])
              for i, col in enumerate(columns)]
    lines = ['  '.join(col.ljust(widths[i]) for i, col in enumerate(columns)),
             '  '.join('-' * width for width in widths)]
    lines.extend('  '.join(value.ljust(widths[i])
                           for i, value in enumerate(line)) for line in cells)
    return '\n'.join(line.rstrip() for line in lines)


def format_stats(stats):
    rows = [{'metric': key, 'value': stats[key]} for key in
            ('total_runs', 'pass_count', 'fail_count', 'success_rate',
             'disclaimer_violations')]
    for model, average in stats['avg_duration_by_model'].items():
        rows.append({'metric': 'avg_duration_sec[' + model + ']',
                     'value': average})
    return format_table(rows, ('metric', 'value'))


def build_parser():
    parser = argparse.ArgumentParser(
        prog='telemetry_db.py', description='L1 run telemetry store.')
    parser.add_argument('--db', default=None,
                        help='database path (overrides ' + ENV_DB + ')')
    db_flag = argparse.ArgumentParser(add_help=False)
    db_flag.add_argument('--db', default=argparse.SUPPRESS,
                         help='database path (overrides ' + ENV_DB + ')')
    commands = parser.add_subparsers(dest='command', required=True)
    log = commands.add_parser('log-run', parents=[db_flag],
                              help='record one L1 run')
    log.add_argument('--subproject', required=True)
    log.add_argument('--model', required=True)
    log.add_argument('--duration', type=float, required=True)
    log.add_argument('--exit-code', type=int, required=True)
    log.add_argument('--status', required=True, choices=STATUSES)
    log.add_argument('--tier', type=int, default=None)
    log.add_argument('--task', default=None)
    log.add_argument('--disclaimers', default='',
                     help='comma separated matched phrases')
    history = commands.add_parser('history', parents=[db_flag],
                                  help='list recent runs')
    history.add_argument('--limit', type=int, default=10)
    history.add_argument('--subproject', default=None)
    history.add_argument('--format', choices=('table', 'json'),
                         default='table')
    stats = commands.add_parser('stats', parents=[db_flag],
                                help='aggregate run metrics')
    stats.add_argument('--subproject', default=None)
    stats.add_argument('--format', choices=('table', 'json'), default='table')
    purge = commands.add_parser('purge-synthetic', parents=[db_flag], help='remove tmp* and pytest-* runs')
    purge.add_argument('--apply', action='store_true', help='back up, then delete (default: dry run)')
    purge.add_argument('--format', choices=('table', 'json'), default='table')
    return parser


def run_command(args):
    if args.command == 'log-run':
        phrases = [part.strip() for part in args.disclaimers.split(',')
                   if part.strip()]
        print(record_run(args.subproject, args.model, args.duration,
                         args.exit_code, args.status, tier=args.tier,
                         task_name=args.task, disclaimers=phrases,
                         db_path=args.db))
        return 0
    if args.command == 'history':
        rows = get_history(args.limit, args.subproject, db_path=args.db)
        if args.format == 'json':
            print(json.dumps(rows, indent=2))
        elif rows:
            print(format_table(rows, HISTORY_COLUMNS))
        else:
            print('(no runs recorded)')
        return 0
    if args.command == 'purge-synthetic':
        result = purge_synthetic(args.db, apply=args.apply)
        print(json.dumps(result, indent=2) if args.format == 'json' else format_purge(result))
        return 0
    result = get_stats(args.subproject, db_path=args.db)
    print(json.dumps(result, indent=2) if args.format == 'json'
          else format_stats(result))
    return 0


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        return run_command(args)
    except (sqlite3.Error, OSError, ValueError) as exc:
        sys.stderr.write('%s:1:1: [ERROR] %s\n'
                         % (resolve_db_path(args.db), exc))
        return 1


if __name__ == '__main__':
    sys.exit(main())
