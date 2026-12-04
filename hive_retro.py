"""Read-only L1 retrospective: aggregates hive_telemetry.db, recovery logs and FAIL-to-PASS order diffs.

The tool never writes. SQLite opens with mode=ro and a missing database reads as empty telemetry.
The database path resolves from --db, then HIVE_TELEMETRY_DB, then <root>/.scratchpad/hive_telemetry.db.
Synthetic tmp* and pytest-* runs (telemetry_db.is_synthetic_subproject) are excluded unless --include-synthetic
is given or --subproject names a synthetic subproject; filtered_synthetic_runs counts what was excluded.
--since-days N keeps only runs, disclaimers, failures and recoveries stamped within the last N days (default all-time).
A failure signature recovered at time T (recovery log or recovery diff) with zero occurrences strictly after T is
dropped from recurring_candidates; resolved_candidates_suppressed counts what was dropped.
Exit 0 on success, 1 under --strict when recurring candidates exist, 2 on an invalid root or unreadable database.
"""
import argparse
import glob
import json
import os
import re
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timedelta, timezone
from urllib.request import pathname2url

import hive_paths
import hive_peer_telemetry
from telemetry_db import is_synthetic_subproject

TOOL = 'hive_retro.py'
ENV_DB = 'HIVE_TELEMETRY_DB'
DEFAULT_ROOT = str(hive_paths.default_hive_root())
PAD = '.scratchpad'
DB_NAME = 'hive_telemetry.db'
RECOVERY_LOG = 'recovery_distillations.log'
DIFFS_DIR = 'recovery_diffs'
STATUS_PASS = 'PASS'
DIAG = '%s:%d:%d: [%s] %s'
TABLES = ('runs', 'disclaimers', 'test_failures')
RUN_FIELDS = ('timestamp', 'subproject', 'task_name', 'tier', 'model', 'duration_sec', 'exit_code', 'status')
LOG_REGEX = re.compile(r'^(\S+) task=(.*?) recovered_from=(.*)$')
POSIX_PREFIX_REGEX = re.compile(r'^.*?:\d+:\d+: \[[A-Z_]+\] ')
NORMALIZERS = ((re.compile(r'0x[0-9a-fA-F]+'), '<hex>'), (re.compile(r'\d+'), '<n>'), (re.compile(r'\s+'), ' '))
SIGNATURE_LIMIT = 160
RECOMMENDATIONS = {
    'disclaimer': 'Tighten the order invariants so L1 reports this check as evidence; never as a disclaimer.',
    'failure': 'Promote the fix to LESSONS.md via lessons_manager.py add and encode it as a deterministic gate.',
    'recovery': 'Promote the recovering prompt adjustment from recovery_diffs to LESSONS.md and the order template.',
}


class RetroError(Exception):
    """An input the retrospective cannot read; carries the path the POSIX diagnostic names."""

    def __init__(self, path, message):
        super().__init__(message)
        self.path = path


def ascii_text(value):
    return str(value).encode('ascii', 'replace').decode('ascii')


def normalize(message):
    text = ascii_text(message or '').strip()
    for regex, replacement in NORMALIZERS:
        text = regex.sub(replacement, text)
    return text[:SIGNATURE_LIMIT]


def positive_int(raw):
    value = int(raw)
    if value < 1:
        raise argparse.ArgumentTypeError('must be >= 1')
    return value


def non_negative_int(raw):
    value = int(raw)
    if value < 0:
        raise argparse.ArgumentTypeError('must be >= 0')
    return value


def build_parser():
    parser = argparse.ArgumentParser(prog=TOOL, description='Read-only L1 telemetry retrospective.')
    parser.add_argument('--root', default=os.environ.get('HIVE_ROOT') or DEFAULT_ROOT, help='Hive root whose subprojects are scanned')
    parser.add_argument('--db', default=None, help='telemetry database path (opened read-only)')
    parser.add_argument('--subproject', default=None, help='restrict telemetry and scans to one subproject')
    parser.add_argument('--min-recurrence', type=positive_int, default=2, dest='min_recurrence')
    parser.add_argument('--limit', type=positive_int, default=20)
    parser.add_argument('--strict', action='store_true', help='exit 1 when recurring candidates exist')
    parser.add_argument('--include-synthetic', action='store_true', dest='include_synthetic',
                        help='keep tmp* and pytest-* synthetic test runs in the report')
    parser.add_argument('--since-days', type=non_negative_int, default=None, dest='since_days',
                        help='rolling window in days; 0 or omitted reads all history')
    parser.add_argument('--json', action='store_true', dest='as_json')
    return parser


def resolve_db(root, db_path):
    return db_path or os.environ.get(ENV_DB) or os.path.join(root, PAD, DB_NAME)


def read_only_uri(path):
    return 'file:' + pathname2url(os.path.abspath(path)) + '?mode=ro'


def scoped(sql, subproject, column):
    return (sql + ' WHERE ' + column + ' = ?', (subproject,)) if subproject else (sql, ())


def load_telemetry(db_path, subproject):
    """Returns (runs, disclaimers, failures) rows; a missing database is empty telemetry and is never created."""
    if os.path.isdir(db_path):
        raise RetroError(db_path, 'telemetry database path is a directory')
    if not os.path.exists(db_path):
        return [], [], []
    try:
        with closing(sqlite3.connect(read_only_uri(db_path), uri=True)) as conn:
            present = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            if not all(table in present for table in TABLES):
                return [], [], []
            sql, params = scoped('SELECT ' + ', '.join(RUN_FIELDS) + ' FROM runs', subproject, 'subproject')
            runs = [dict(zip(RUN_FIELDS, row, strict=True)) for row in conn.execute(sql + ' ORDER BY timestamp DESC', params)]
            sql, params = scoped('SELECT d.phrase, r.timestamp, r.subproject FROM disclaimers d '
                                 'JOIN runs r ON r.id = d.run_id', subproject, 'r.subproject')
            disclaimers = list(conn.execute(sql, params))
            sql, params = scoped('SELECT f.error_type, f.message, r.timestamp, r.subproject FROM test_failures f '
                                 'JOIN runs r ON r.id = f.run_id', subproject, 'r.subproject')
            failures = list(conn.execute(sql, params))
    except sqlite3.Error as exc:
        raise RetroError(db_path, 'unreadable telemetry database: %s: %s' % (type(exc).__name__, exc)) from exc
    return runs, disclaimers, failures


def drop_synthetic(runs, disclaimers, failures):
    """Removes synthetic runs and their disclaimer and failure rows; returns the kept rows and the dropped count."""
    kept = [run for run in runs if not is_synthetic_subproject(run['subproject'])]
    return (kept, [row for row in disclaimers if not is_synthetic_subproject(row[-1])],
            [row for row in failures if not is_synthetic_subproject(row[-1])], len(runs) - len(kept))


def parse_stamp(value):
    """Parses an ISO-8601 stamp into an aware UTC datetime; naive stamps read as UTC; None when unparseable."""
    try:
        moment = datetime.fromisoformat(str(value or '').strip().replace('Z', '+00:00'))
    except ValueError:
        return None
    return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def in_window(stamp, cutoff):
    """True when no cutoff applies, the stamp is unparseable (kept, never hidden) or the stamp is at/after cutoff."""
    moment = parse_stamp(stamp)
    return cutoff is None or moment is None or moment >= cutoff


def window_cutoff(since_days, now=None):
    if not since_days:
        return None
    return (now or datetime.now(timezone.utc)) - timedelta(days=since_days)


def recovery_marks(log_entries, diffs):
    """Maps each recovered root-cause signature to its latest parseable recovery time."""
    marks = {}
    for entry in list(log_entries) + list(diffs):
        moment, signature = parse_stamp(entry['timestamp']), root_cause(entry['recovered_from'])
        if moment is not None and signature and (signature not in marks or moment > marks[signature]):
            marks[signature] = moment
    return marks


def resolved_signatures(failure_items, marks):
    """Failure signatures recovered at T whose every occurrence is parseable and not strictly after T."""
    stamps = {}
    for signature, stamp, _ in failure_items:
        stamps.setdefault(signature, []).append(parse_stamp(stamp))
    return {signature for signature, moments in stamps.items() if signature in marks
            and all(moment is not None and moment <= marks[signature] for moment in moments)}


def breakdown(runs, field):
    groups = {}
    for run in runs:
        key = 'none' if run[field] is None else ascii_text(run[field])
        entry = groups.setdefault(key, {'runs': 0, 'pass': 0, 'fail': 0, 'success_rate': 0.0})
        passed = run['status'] == STATUS_PASS
        entry['runs'] += 1
        entry['pass' if passed else 'fail'] += 1
        entry['success_rate'] = round(entry['pass'] / entry['runs'], 4)
    return dict(sorted(groups.items()))


def group(items):
    """Groups (signature, subproject) pairs into {signature, count, subprojects}, most frequent first."""
    groups = {}
    for signature, subproject in items:
        entry = groups.setdefault(signature, {'signature': signature, 'count': 0, 'subprojects': set()})
        entry['count'] += 1
        entry['subprojects'].add(ascii_text(subproject or 'unknown'))
    rows = [{'signature': e['signature'], 'count': e['count'], 'subprojects': sorted(e['subprojects'])}
            for e in groups.values()]
    return sorted(rows, key=lambda row: (-int(row['count']), str(row['signature'])))


def workspaces(root, subproject):
    """Yields (name, folder) for every immediate subdirectory of root that holds a .scratchpad directory."""
    try:
        names = [subproject] if subproject else sorted(os.listdir(root))
    except OSError as exc:
        raise RetroError(root, 'hive root unreadable: %s' % exc) from exc
    for name in names:
        folder = os.path.join(root, name)
        if not name.startswith('.') and os.path.isdir(os.path.join(folder, PAD)):
            yield name, folder


def read_log(name, folder):
    path = os.path.join(folder, PAD, RECOVERY_LOG)
    if not os.path.isfile(path):
        return []
    try:
        with open(path, encoding='utf-8', errors='replace') as handle:
            lines = handle.read().splitlines()
    except OSError:
        return []
    entries = []
    for line in lines:
        match = LOG_REGEX.match(line.strip())
        if match is not None:
            entries.append({'subproject': name, 'timestamp': match.group(1), 'task': ascii_text(match.group(2)),
                            'recovered_from': ascii_text(match.group(3))})
    return entries


def read_diffs(name, folder):
    """Returns (valid diff records, malformed file paths) of the workspace recovery_diffs directory."""
    pattern = os.path.join(glob.escape(os.path.join(folder, PAD, DIFFS_DIR)), '*.json')
    records, corrupt = [], []
    for path in sorted(glob.glob(pattern)):
        try:
            with open(path, encoding='utf-8') as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            corrupt.append(path)
            continue
        if not isinstance(data, dict) or 'task' not in data:
            corrupt.append(path)
            continue
        records.append({'subproject': name, 'file': os.path.basename(path),
                        'timestamp': ascii_text(data.get('timestamp', '')), 'task': ascii_text(data['task']),
                        'recovered_from': ascii_text(data.get('recovered_from', '')),
                        'changed_count': data.get('changed_count', 0),
                        'added_lines': [ascii_text(line) for line in data.get('added_lines', [])],
                        'removed_lines': [ascii_text(line) for line in data.get('removed_lines', [])]})
    return records, corrupt


def scan_recoveries(root, subproject):
    log_entries, diffs, corrupt = [], [], []
    for name, folder in workspaces(root, subproject):
        log_entries.extend(read_log(name, folder))
        records, bad = read_diffs(name, folder)
        diffs.extend(records)
        corrupt.extend(bad)
    return log_entries, diffs, corrupt


def root_cause(recovered_from):
    return normalize(POSIX_PREFIX_REGEX.sub('', recovered_from))


def causes_of(log_entries):
    return group((root_cause(entry['recovered_from']), entry['subproject']) for entry in log_entries)


def candidates(groups, min_recurrence):
    found = []
    for kind, rows in groups:
        for row in rows:
            if row['signature'] and row['count'] >= min_recurrence:
                found.append({'kind': kind, 'signature': row['signature'], 'count': row['count'],
                              'subprojects': row['subprojects'], 'recommendation': RECOMMENDATIONS[kind]})
    return sorted(found, key=lambda item: (-item['count'], item['kind'], item['signature']))


def build_report(root, db_path, subproject, min_recurrence, limit, include_synthetic=False, since_days=None,
                 now=None):
    runs, disclaimer_rows, failure_rows = load_telemetry(db_path, subproject)
    try:
        peer_rows = hive_peer_telemetry.load_peer_rounds_readonly(db_path, subproject)
    except sqlite3.Error as exc:
        raise RetroError(db_path, 'unreadable telemetry database: %s: %s' % (type(exc).__name__, exc)) from exc
    filtered = 0
    if not (include_synthetic or is_synthetic_subproject(subproject)):
        runs, disclaimer_rows, failure_rows, filtered = drop_synthetic(runs, disclaimer_rows, failure_rows)
        peer_rows = [row for row in peer_rows if not is_synthetic_subproject(row.get('subproject'))]
    all_log_entries, all_diffs, corrupt = scan_recoveries(root, subproject)
    marks = recovery_marks(all_log_entries, all_diffs)
    cutoff = window_cutoff(since_days, now)
    runs = [run for run in runs if in_window(run['timestamp'], cutoff)]
    disclaimer_rows = [row for row in disclaimer_rows if in_window(row[1], cutoff)]
    failure_rows = [row for row in failure_rows if in_window(row[2], cutoff)]
    peer_rows = [row for row in peer_rows if in_window(row.get('timestamp'), cutoff)]
    peer_summary = hive_peer_telemetry.summarize_peer_rounds(peer_rows, limit)
    log_entries = [entry for entry in all_log_entries if in_window(entry['timestamp'], cutoff)]
    diffs = [record for record in all_diffs if in_window(record['timestamp'], cutoff)]
    disclaimers = group((ascii_text(phrase), sub) for phrase, _, sub in disclaimer_rows)
    failure_items = [((error_type or 'unknown') + ': ' + normalize(message), stamp, sub)
                     for error_type, message, stamp, sub in failure_rows]
    failures = group((signature, sub) for signature, _, sub in failure_items)
    resolved = resolved_signatures(failure_items, marks)
    found = candidates((('disclaimer', disclaimers), ('failure', failures), ('recovery', causes_of(log_entries))),
                       min_recurrence)
    recurring = [item for item in found if not (item['kind'] == 'failure' and item['signature'] in resolved)]
    passed = sum(1 for run in runs if run['status'] == STATUS_PASS)
    statuses = {}
    for run in runs:
        statuses[run['status']] = statuses.get(run['status'], 0) + 1
    summary = {'total_runs': len(runs), 'pass_count': passed, 'fail_count': len(runs) - passed,
               'success_rate': round(passed / len(runs), 4) if runs else 0.0,
               'disclaimer_violations': len(disclaimer_rows), 'recovery_count': len(log_entries),
               'diff_count': len(diffs), 'corrupt_diffs': len(corrupt)}
    return {'root': root, 'db': db_path, 'subproject': subproject, 'include_synthetic': bool(include_synthetic),
            'filtered_synthetic_runs': filtered, 'since_days': since_days or None,
            'resolved_candidates_suppressed': len(found) - len(recurring), 'summary': summary,
            'by_subproject': breakdown(runs, 'subproject'), 'by_model': breakdown(runs, 'model'),
            'by_tier': breakdown(runs, 'tier'), 'by_status': dict(sorted(statuses.items())),
            'top_disclaimers': [{'phrase': row['signature'], 'count': row['count'],
                                 'subprojects': row['subprojects']} for row in disclaimers[:limit]],
            'top_failures': [dict(row) for row in failures[:limit]],
            'recent_runs': [{key: (ascii_text(value) if isinstance(value, str) else value)
                             for key, value in run.items()} for run in runs[:limit]],
            'recovery_log': log_entries[-limit:], 'recoveries': diffs[-limit:],
            'corrupt_diff_files': corrupt,
            'recurring_candidates': recurring,
            'peer_summary': peer_summary}


def format_breakdown(title, groups):
    cells = ['%s=%d/%d' % (key, entry['pass'], entry['runs']) for key, entry in groups.items()]
    return title + ' (pass/runs): ' + (', '.join(cells) if cells else 'none')


def format_text(report):
    summary = report['summary']
    lines = ['hive_retro: ' + ' '.join('%s=%s' % (key, value) for key, value in summary.items()),
             format_breakdown('by_subproject', report['by_subproject']),
             format_breakdown('by_model', report['by_model']),
             format_breakdown('by_tier', report['by_tier']),
             'by_status: ' + (', '.join('%s=%d' % item for item in report['by_status'].items()) or 'none')]
    if report['filtered_synthetic_runs']:
        lines.append('filtered_synthetic_runs=%d' % report['filtered_synthetic_runs'])
    if report['resolved_candidates_suppressed']:
        lines.append('resolved_candidates_suppressed=%d' % report['resolved_candidates_suppressed'])
    lines += ['disclaimer: %s count=%d' % (row['phrase'], row['count']) for row in report['top_disclaimers']]
    lines += ['failure: %s count=%d' % (row['signature'], row['count']) for row in report['top_failures']]
    lines += ['recovery: %s task=%s changed=%s' % (item['subproject'], item['task'], item['changed_count'])
              for item in report['recoveries']]
    peer = report.get('peer_summary') or {}
    if peer.get('total_events'):
        lines.append('peer_rounds: total=%d rate_limits=%d cost_usd=%.4f' % (
            peer['total_events'], peer['rate_limit_hits'], peer['total_cost_usd']))
        lines += ['peer_defect: %s count=%d' % (row['signature'], row['count']) for row in peer['top_defect_sigs']]
    for item in report['recurring_candidates']:
        message = 'kind=%s count=%d subprojects=%s signature=%s -> %s' % (
            item['kind'], item['count'], ','.join(item['subprojects']), item['signature'], item['recommendation'])
        lines.append(DIAG % (TOOL, 1, 1, 'PROMOTE', message))
    return ascii_text('\n'.join(lines))


def main(argv=None):
    args = build_parser().parse_args(argv)
    root = os.path.abspath(args.root)
    if not os.path.isdir(root):
        sys.stderr.write(DIAG % (ascii_text(root), 1, 1, 'ERROR', 'hive root is not a directory') + '\n')
        return 2
    db_path = os.path.abspath(resolve_db(root, args.db))
    try:
        report = build_report(root, db_path, args.subproject, args.min_recurrence, args.limit,
                              args.include_synthetic, args.since_days)
    except RetroError as exc:
        sys.stderr.write(DIAG % (ascii_text(exc.path), 1, 1, 'ERROR', ascii_text(exc)) + '\n')
        return 2
    for path in report['corrupt_diff_files']:
        sys.stderr.write(DIAG % (ascii_text(path), 1, 1, 'WARNING', 'malformed recovery diff skipped') + '\n')
    sys.stdout.write((json.dumps(report, indent=2) if args.as_json else format_text(report)) + '\n')
    return 1 if args.strict and report['recurring_candidates'] else 0


if __name__ == '__main__':
    sys.exit(main())
