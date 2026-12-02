'''Peer Team telemetry brick: records peer_rounds in hive_telemetry.db with structured (tool, rule_code)
defect signatures and provides read-only aggregation for hive_retro.py.

Stdlib only at import time (lazy telemetry_db lookup) so a broken telemetry store never breaks hive_team
imports. All writes are fail-open (broad Exception catch, 1.0s SQLite timeout). Keep hive_team.py's
failure_signature() untouched for the 3-error dead-loop breaker.
'''
from __future__ import annotations

import datetime as dt
import functools
import inspect
import json
import os
import re
import sqlite3
import sys
import time
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.request import pathname2url

ENV_DB = 'HIVE_TELEMETRY_DB'
SESSION_RELATIVE = Path('.scratchpad') / 'team_session.json'
DB_TIMEOUT = 1.0
MAX_SIGS = 50
MAX_SIG_LEN = 80
EVENT_KINDS = ('discuss', 'rate_limit', 'audit', 'finish')
PRE_RUN_NOOP_VERDICTS = frozenset(('SESSION_NOT_ACTIVE', 'PAUSED_LIMIT', 'PAUSED_DEAD_LOOP'))
RATE_LIMIT_VERDICTS = frozenset(('PAUSED_RATE_LIMIT', 'PAUSED_WEEKLY_CAP'))
COLUMNS = ('id', 'timestamp', 'workspace', 'subproject', 'branch', 'event_kind', 'round_num', 'model',
           'allow_edits', 'verdict', 'arbiter_verdict', 'suite_verdict', 'duration_sec', 'cost_usd',
           'defect_sigs', 'reviewed_tree')
SCHEMA_SQL = '''
CREATE TABLE IF NOT EXISTS peer_rounds (
    id TEXT PRIMARY KEY,
    timestamp TEXT NOT NULL,
    workspace TEXT NOT NULL,
    subproject TEXT NOT NULL,
    branch TEXT,
    event_kind TEXT NOT NULL,
    round_num INTEGER,
    model TEXT,
    allow_edits INTEGER,
    verdict TEXT NOT NULL,
    arbiter_verdict TEXT,
    suite_verdict TEXT,
    duration_sec REAL,
    cost_usd REAL,
    defect_sigs TEXT NOT NULL,
    reviewed_tree TEXT
);
CREATE INDEX IF NOT EXISTS idx_peer_rounds_timestamp ON peer_rounds(timestamp);
CREATE INDEX IF NOT EXISTS idx_peer_rounds_subproject ON peer_rounds(subproject);
CREATE INDEX IF NOT EXISTS idx_peer_rounds_event_kind ON peer_rounds(event_kind);
'''

ARBITER_RE = re.compile(r'\[ARBITER:([A-Za-z0-9_-]+)\]\s*(.*)$')
INTEGRITY_RE = re.compile(r'\[TEST_INTEGRITY:([A-Za-z0-9_-]+)\]')
SUITE_RE = re.compile(r'\[SUITE:([A-Za-z0-9_-]+)\]')
ARBITER_VERDICT_RE = re.compile(r'^arbiter\s+verdict\s+([A-Za-z0-9_-]+)\b', re.IGNORECASE)
RUFF_CODE_RE = re.compile(r'^([A-Z]+[0-9]+)\b')
PYRIGHT_RULE_RE = re.compile(r'\((report\w+)\)\s*$')
TSC_CODE_RE = re.compile(r'^(TS\d+)\b')
UI_GATE_RE = re.compile(r'\[UI_GATE\]\s+([A-Za-z0-9_-]+):')
AST_CHECK_RE = re.compile(r'^(ast_parse|line_limit|pure_ascii|topology_rules|no_escape_hatches|unreadable):')
TIMEOUT_TOOL_RE = re.compile(r'^([A-Za-z0-9_-]+)\s+exceeded\b', re.IGNORECASE)
MISSING_TOOL_RE = re.compile(r'^([A-Za-z0-9_-]+)\s+binary\s+not\s+found\b', re.IGNORECASE)
PY_EXC_START_RE = re.compile(r'^([A-Z][A-Za-z0-9_]*(?:Error|Exception|Warning))\b')
PY_EXC_RE = re.compile(r'\b([A-Z][A-Za-z0-9_]*(?:Error|Exception|Warning))\b')
NON_TOKEN_RE = re.compile(r'[^A-Za-z0-9_.-]+')


def ascii_clean(value: object) -> str:
    return ' '.join(str(value or '').encode('ascii', 'replace').decode('ascii').split())


def token_clean(value: object, fallback: str = 'other') -> str:
    return NON_TOKEN_RE.sub('_', ascii_clean(value)).strip('_') or fallback


def format_sig(tool: str, rule_code: str) -> str:
    return ('%s:%s' % (token_clean(tool, 'unknown'), token_clean(rule_code, 'other')))[:MAX_SIG_LEN]


def resolve_db_path(db_path: Optional[str] = None) -> str:
    '''Resolves telemetry DB path from db_path, HIVE_TELEMETRY_DB, or lazy telemetry_db (never guesses).'''
    if db_path:
        return db_path
    env = os.environ.get(ENV_DB)
    if env:
        return env
    import telemetry_db
    return str(telemetry_db.resolve_db_path(None))


def resolve_subproject(workspace: str) -> str:
    '''Returns primary checkout folder name for linked git worktrees (reading .git file, zero subprocess),
    else the workspace folder name.'''
    root = Path(workspace).resolve()
    dot_git = root / '.git'
    if dot_git.is_file():
        try:
            first = dot_git.read_text(encoding='utf-8', errors='replace').splitlines()[0].strip()
            if first.lower().startswith('gitdir:'):
                raw = Path(first.split(':', 1)[1].strip())
                gitdir = raw.resolve() if raw.is_absolute() else (root / raw).resolve()
                for folder in gitdir.parents:
                    if folder.name == 'worktrees' and folder.parent.name == '.git' and folder.parent.parent.name:
                        return ascii_clean(folder.parent.parent.name)
        except (OSError, IndexError, ValueError):
            pass
    return ascii_clean(root.name) or 'unknown'


def read_session_meta(workspace: str) -> Tuple[Optional[str], Optional[int]]:
    '''Reads (branch, current_round) from <workspace>/.scratchpad/team_session.json without running git.'''
    try:
        data = json.loads((Path(workspace) / SESSION_RELATIVE).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None, None
    if not isinstance(data, dict):
        return None, None
    branch, rnd = data.get('branch'), data.get('current_round')
    return (str(branch) if isinstance(branch, str) and branch else None,
            int(rnd) if isinstance(rnd, int) and not isinstance(rnd, bool) else None)


def _classify_arbiter(tool: str, message: str) -> str:
    low = message.lower()
    if low.startswith('launch failed:'):
        return format_sig(tool, 'launch_failed')
    if tool == 'timeout':
        m = TIMEOUT_TOOL_RE.match(message)
        return format_sig('timeout', m.group(1).lower() if m else 'other')
    if tool == 'missing_tool':
        m = MISSING_TOOL_RE.match(message)
        return format_sig('missing_tool', m.group(1).lower() if m else 'other')
    if tool == 'workspace':
        return format_sig('workspace', 'not_found')
    if tool == 'ruff':
        m = RUFF_CODE_RE.match(message)
        return format_sig('ruff', m.group(1) if m else ('SyntaxError' if message.startswith('SyntaxError') else 'other'))
    if tool == 'pyright':
        m = PYRIGHT_RULE_RE.search(message)
        return format_sig('pyright', m.group(1) if m else 'other')
    if tool == 'tsc':
        m = TSC_CODE_RE.match(message)
        return format_sig('tsc', m.group(1) if m else 'other')
    if tool == 'ui_quality_gate':
        m = UI_GATE_RE.search(message)
        return format_sig('ui_quality_gate', m.group(1) if m else 'other')
    if tool == 'ast_checker':
        m = AST_CHECK_RE.match(message)
        if m:
            return format_sig('ast_checker', m.group(1))
        if low.startswith('missing target file:'):
            return format_sig('ast_checker', 'missing_file')
        return format_sig('ast_checker', 'verifier_unavailable' if low.startswith('verifier unavailable:') else 'other')
    if tool == 'test_ratchet':
        if 'existing test removed:' in low:
            return format_sig('test_ratchet', 'removed')
        return format_sig('test_ratchet', 'skipped' if 'existing test disabled or skipped:' in low else 'other')
    if tool == 'pytest':
        m = PY_EXC_START_RE.match(message) or PY_EXC_RE.search(message)
        if m:
            return format_sig('pytest', m.group(1))
        return format_sig('pytest', 'exit_nonzero' if low.startswith('pytest exit ') else 'fail')
    return format_sig(tool, 'fail' if tool in ('build', 'npm_test') else 'other')


def extract_defect_signature(line: object) -> Optional[str]:
    '''Maps one POSIX or finish finding line to a compact ASCII tool:rule_code signature, or None when blank.'''
    text = ascii_clean(line)
    if not text:
        return None
    for regex, tool in ((INTEGRITY_RE, 'test_integrity'), (SUITE_RE, 'suite')):
        m = regex.search(text)
        if m:
            return format_sig(tool, m.group(1))
    m = ARBITER_RE.search(text)
    if m:
        return _classify_arbiter(m.group(1).lower(), m.group(2).strip())
    m = ARBITER_VERDICT_RE.match(text)
    if m:
        return format_sig('arbiter', 'verdict_' + m.group(1).lower())
    return format_sig('unknown', 'other')


def extract_defect_signatures(findings: Sequence[object]) -> List[str]:
    '''Extracts sorted unique ASCII tool:rule_code signatures, capped at MAX_SIGS of at most MAX_SIG_LEN chars.'''
    return sorted({sig for item in (findings or ()) for sig in (extract_defect_signature(item),) if sig})[:MAX_SIGS]


def _open_rw(db_path: Optional[str] = None) -> sqlite3.Connection:
    path = resolve_db_path(db_path)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    conn = sqlite3.connect(path, timeout=DB_TIMEOUT, isolation_level=None)
    try:
        conn.executescript(SCHEMA_SQL)
    except sqlite3.Error:
        conn.close()
        raise
    return conn


def _opt_int(value: object) -> Optional[int]:
    return int(value) if isinstance(value, int) and not isinstance(value, bool) else None


def _opt_float(value: object) -> Optional[float]:
    return None if isinstance(value, bool) or not isinstance(value, (int, float)) else round(float(value), 6)


def record_peer_round(workspace: str, event_kind: str, verdict: str, branch: Optional[str] = None,
                      round_num: Optional[int] = None, model: Optional[str] = None,
                      allow_edits: Optional[bool] = None, arbiter_verdict: Optional[str] = None,
                      suite_verdict: Optional[str] = None, duration_sec: Optional[float] = None,
                      cost_usd: Optional[float] = None, defect_sigs: Optional[Sequence[str]] = None,
                      reviewed_tree: Optional[str] = None, subproject: Optional[str] = None,
                      db_path: Optional[str] = None) -> str:
    '''Inserts one peer_rounds row inside BEGIN IMMEDIATE; creates peer_rounds table if absent.'''
    if event_kind not in EVENT_KINDS:
        raise ValueError('unknown peer_rounds event_kind: %s' % event_kind)
    now = dt.datetime.now(dt.timezone.utc)
    row_id = now.strftime('%Y%m%dT%H%M%S%fZ') + '-' + uuid.uuid4().hex
    resolved_ws = str(Path(workspace).resolve())
    sub = ascii_clean(subproject) if subproject else resolve_subproject(resolved_ws)
    sigs = sorted({ascii_clean(s)[:MAX_SIG_LEN] for s in (defect_sigs or ()) if ascii_clean(s)})[:MAX_SIGS]
    row = (row_id, now.isoformat(timespec='microseconds'), resolved_ws, sub,
           ascii_clean(branch) if branch else None, event_kind, _opt_int(round_num),
           ascii_clean(model) if model else None, None if allow_edits is None else (1 if allow_edits else 0),
           ascii_clean(verdict) or 'UNKNOWN', ascii_clean(arbiter_verdict) if arbiter_verdict else None,
           ascii_clean(suite_verdict) if suite_verdict else None, _opt_float(duration_sec),
           _opt_float(cost_usd), json.dumps(sigs, ensure_ascii=True),
           ascii_clean(reviewed_tree) if reviewed_tree else None)
    with closing(_open_rw(db_path)) as conn:
        conn.execute('BEGIN IMMEDIATE')
        try:
            conn.execute('INSERT INTO peer_rounds (' + ', '.join(COLUMNS) + ') VALUES ('
                         + ', '.join('?' * len(COLUMNS)) + ')', row)
            conn.execute('COMMIT')
        except BaseException:
            if conn.in_transaction:
                conn.execute('ROLLBACK')
            raise
    return row_id


def record_peer_round_safe(**kwargs: Any) -> Optional[str]:
    '''Fail-open wrapper around record_peer_round: warns on stderr and returns None on any Exception.'''
    try:
        return record_peer_round(**kwargs)
    except Exception as exc:
        sys.stderr.write('hive_peer_telemetry.py:1:1: [WARN] peer_rounds write skipped: %s: %s\n'
                         % (type(exc).__name__, ascii_clean(exc)[:200]))
        return None


def load_peer_rounds_readonly(db_path: str, subproject: Optional[str] = None) -> List[dict]:
    '''Reads peer_rounds strictly via mode=ro independent of runs; missing DB or missing table yields [].'''
    if os.path.isdir(db_path):
        raise sqlite3.OperationalError('telemetry database path is a directory')
    if not os.path.exists(db_path):
        return []
    uri = 'file:' + pathname2url(os.path.abspath(db_path)) + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True, timeout=DB_TIMEOUT)) as conn:
        conn.row_factory = sqlite3.Row
        if 'peer_rounds' not in {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}:
            return []
        where, params = (' WHERE subproject = ?', (subproject,)) if subproject else ('', ())
        rows = conn.execute('SELECT ' + ', '.join(COLUMNS) + ' FROM peer_rounds' + where
                            + ' ORDER BY timestamp DESC, rowid DESC', params).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        try:
            parsed = json.loads(item.get('defect_sigs') or '[]')
            item['defect_sigs'] = [ascii_clean(s) for s in parsed if isinstance(s, str)] if isinstance(parsed, list) else []
        except ValueError:
            item['defect_sigs'] = []
        result.append(item)
    return result


def summarize_peer_rounds(rows: Sequence[dict], limit: int = 20) -> dict:
    '''Aggregates peer_rounds rows into an informational peer_summary dict for hive_retro.py.'''
    by_kind: Dict[str, int] = {}
    by_model: Dict[str, int] = {}
    by_verdict: Dict[str, int] = {}
    sig_groups: Dict[str, Dict[str, Any]] = {}
    rate_limit_hits, total_cost = 0, 0.0
    for row in rows:
        kind = ascii_clean(row.get('event_kind') or 'unknown')
        by_kind[kind] = by_kind.get(kind, 0) + 1
        rate_limit_hits += 1 if kind == 'rate_limit' else 0
        if row.get('model'):
            mkey = ascii_clean(row['model'])
            by_model[mkey] = by_model.get(mkey, 0) + 1
        verdict = ascii_clean(row.get('verdict') or 'unknown')
        by_verdict[verdict] = by_verdict.get(verdict, 0) + 1
        cost = row.get('cost_usd')
        if isinstance(cost, (int, float)) and not isinstance(cost, bool):
            total_cost += float(cost)
        sub = ascii_clean(row.get('subproject') or 'unknown')
        for sig in row.get('defect_sigs') or ():
            if sig:
                entry = sig_groups.setdefault(sig, {'signature': sig, 'count': 0, 'subprojects': set()})
                entry['count'] += 1
                entry['subprojects'].add(sub)
    top_sigs = sorted(({'signature': e['signature'], 'count': e['count'], 'subprojects': sorted(e['subprojects'])}
                       for e in sig_groups.values()), key=lambda item: (-item['count'], item['signature']))[:limit]
    return {'total_events': len(rows), 'by_event_kind': dict(sorted(by_kind.items())),
            'by_model': dict(sorted(by_model.items())), 'by_verdict': dict(sorted(by_verdict.items())),
            'rate_limit_hits': rate_limit_hits, 'total_cost_usd': round(total_cost, 6), 'top_defect_sigs': top_sigs}


def _traced(fn: Callable, label: str, build_row: Callable[[Dict[str, Any], dict, float], Optional[dict]]) -> Callable:
    '''Shared fail-open decorator: times fn, binds arguments, builds one peer_rounds row dict and writes safely.'''
    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any):
        t0 = time.monotonic()
        outcome = fn(*args, **kwargs)
        try:
            elapsed = time.monotonic() - t0
            if isinstance(outcome, tuple) and len(outcome) == 2 and isinstance(outcome[1], dict):
                bound = inspect.signature(fn).bind_partial(*args, **kwargs)
                bound.apply_defaults()
                row = build_row(dict(bound.arguments), outcome[1], elapsed)
                if row is not None:
                    record_peer_round_safe(**row)
        except Exception as exc:
            sys.stderr.write('hive_peer_telemetry.py:1:1: [WARN] %s skipped: %s\n' % (label, ascii_clean(exc)[:200]))
        return outcome
    return wrapper


def _discuss_row(params: Dict[str, Any], result: dict, elapsed: float) -> Optional[dict]:
    verdict = str(result.get('verdict') or '')
    ws = str(params.get('workspace') or '')
    if not ws or result.get('pre_cooldown') is True or verdict in PRE_RUN_NOOP_VERDICTS:
        return None
    branch, sess_round = read_session_meta(ws)
    is_rl = verdict in RATE_LIMIT_VERDICTS
    sigs = ([format_sig('rate_limit', str(result.get('rate_limit_type') or 'unknown'))]
            if is_rl else extract_defect_signatures(result.get('arbiter_findings') or ()))
    return {'workspace': ws, 'event_kind': 'rate_limit' if is_rl else 'discuss', 'verdict': verdict,
            'branch': branch, 'round_num': result.get('round') if result.get('round') is not None else sess_round,
            'model': result.get('model') or params.get('model'), 'allow_edits': bool(params.get('allow_edits')),
            'arbiter_verdict': result.get('arbiter'), 'duration_sec': elapsed,
            'cost_usd': result.get('total_cost_usd'), 'defect_sigs': sigs,
            'reviewed_tree': result.get('reviewed_tree')}


def _audit_row(params: Dict[str, Any], result: dict, elapsed: float) -> Optional[dict]:
    ws = str(params.get('workspace') or '')
    if not ws:
        return None
    branch, sess_round = read_session_meta(ws)
    verdict = str(result.get('audit_verdict') or result.get('verdict') or '')
    return {'workspace': ws, 'event_kind': 'audit', 'verdict': verdict, 'branch': branch, 'round_num': sess_round,
            'model': 'gemini', 'allow_edits': False, 'duration_sec': elapsed,
            'defect_sigs': ['audit:hollow'] if result.get('verdict') == 'HOLLOW_AUDIT' else [],
            'reviewed_tree': result.get('reviewed_tree')}


def _finish_row(params: Dict[str, Any], result: dict, elapsed: float) -> Optional[dict]:
    ws = str(params.get('workspace') or '')
    if not ws:
        return None
    sess_branch, sess_round = read_session_meta(ws)
    findings = list(result.get('arbiter_findings') or ()) + list(result.get('suite_findings') or ())
    return {'workspace': ws, 'event_kind': 'finish', 'verdict': str(result.get('verdict') or ''),
            'branch': result.get('branch') or sess_branch, 'round_num': sess_round,
            'arbiter_verdict': result.get('arbiter'), 'suite_verdict': result.get('suite'),
            'duration_sec': elapsed, 'defect_sigs': extract_defect_signatures(findings)}


def trace_discuss(fn: Callable) -> Callable:
    return _traced(fn, 'trace_discuss', _discuss_row)


def trace_audit(fn: Callable) -> Callable:
    return _traced(fn, 'trace_audit', _audit_row)


def trace_finish(fn: Callable) -> Callable:
    return _traced(fn, 'trace_finish', _finish_row)
