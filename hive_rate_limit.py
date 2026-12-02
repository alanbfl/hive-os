'''Rate-limit classification, account-wide quota cooldown and discuss-attempt log for The Hive Peer Team.

Parses Claude CLI 429 responses from stdout JSON, the current run's session JSONL tail (strictly bounded and
recency-checked), or conservative text fallback; manages <HIVE_ROOT>/.scratchpad/claude_quota.json so all
workspaces share one account cooldown; and maintains per-workspace .scratchpad/discuss_attempts.json for
stop_sentinel.py. Stdlib only (plus hive_paths).
'''
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, List, Optional, Tuple

import hive_paths

SCRIPTS_DIR = Path(__file__).resolve().parent
STATUS_ACTIVE = 'ACTIVE'
STATUS_RATE_LIMIT = 'PAUSED_RATE_LIMIT'
STATUS_WEEKLY_CAP = 'PAUSED_WEEKLY_CAP'
EXIT_RATE_LIMIT = 6
EXIT_WEEKLY_CAP = 7
QUOTA_ENV = 'HIVE_QUOTA_FILE'
QUOTA_RELATIVE = Path('.scratchpad') / 'claude_quota.json'
ATTEMPTS_RELATIVE = Path('.scratchpad') / 'discuss_attempts.json'
ATTEMPTS_LIMIT = 50
RESET_GRACE_SECONDS = 60
MAX_FUTURE_RESET_DAYS = 8
JSONL_TAIL_BYTES = 65536
RECENCY_SKEW_SECONDS = 5
ERROR_DETAIL_CHARS = 400
SESSION_ID_RE = re.compile(r'^[A-Za-z0-9_-]{8,64}$')
SLUG_NON_ALNUM_RE = re.compile(r'[^A-Za-z0-9]')
FIVE_HOUR_TEXT_RE = re.compile(r'hit your 5-hour limit|5-hour limit', re.IGNORECASE)
WEEKLY_TEXT_RE = re.compile(r'hit your (?:weekly|7-day) limit|(?:weekly|7-day) (?:usage )?limit', re.IGNORECASE)
GENERIC_LIMIT_TEXT_RE = re.compile(r'usage_limit_reached|rate_limit_error|\b429\b.*limit|hit your.*limit',
                                   re.IGNORECASE)


def now_ts() -> float:
    return time.time()


def iso_from_ts(epoch: Optional[float]) -> Optional[str]:
    if epoch is None or isinstance(epoch, bool) or not isinstance(epoch, (int, float)):
        return None
    try:
        return dt.datetime.fromtimestamp(float(epoch), tz=dt.timezone.utc).replace(
            microsecond=0).isoformat().replace('+00:00', 'Z')
    except (OSError, OverflowError, ValueError):
        return None


def parse_iso_ts(value: object) -> Optional[float]:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    text = text[:-1] + '+00:00' if text.endswith(('Z', 'z')) else text
    try:
        stamp = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=dt.timezone.utc)
    return stamp.timestamp()


def resolve_quota_path() -> Path:
    '''Resolves the account-wide cooldown file: HIVE_QUOTA_FILE env, else resolved Hive root.'''
    override = os.environ.get(QUOTA_ENV, '').strip()
    if override:
        return Path(override)
    return hive_paths.resolve_hive_root(SCRIPTS_DIR) / QUOTA_RELATIVE


def write_json_atomic(path: Path, data: Any, prefix: str = '.rl-') -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=prefix, suffix='.tmp', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'w', encoding='ascii', newline='\n') as handle:
            handle.write(json.dumps(data, indent=2, ensure_ascii=True) + '\n')
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def load_quota(quota_path: Path) -> Optional[dict]:
    try:
        data = json.loads(quota_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def save_quota(quota_path: Path, record: dict) -> None:
    write_json_atomic(quota_path, record)


def clear_quota(quota_path: Path) -> None:
    try:
        quota_path.unlink(missing_ok=True)
    except OSError:
        pass


def classify_type(raw_type: Optional[str]) -> Tuple[str, str, int]:
    '''Maps rateLimitType to (normalized_type, status, exit_code).'''
    kind = str(raw_type or '').strip().lower()
    if kind == 'five_hour':
        return 'five_hour', STATUS_RATE_LIMIT, EXIT_RATE_LIMIT
    if kind.startswith('seven_day'):
        return kind, STATUS_WEEKLY_CAP, EXIT_WEEKLY_CAP
    return 'unknown', STATUS_RATE_LIMIT, EXIT_RATE_LIMIT


def is_plausible_reset(resets_at: object, now_epoch: float) -> bool:
    '''True iff resets_at is an integer strictly in the future and at most MAX_FUTURE_RESET_DAYS ahead.'''
    if isinstance(resets_at, bool) or not isinstance(resets_at, int):
        return False
    return now_epoch < float(resets_at) <= now_epoch + MAX_FUTURE_RESET_DAYS * 86400


def parse_json_dict(text: str) -> Optional[dict]:
    try:
        obj = json.loads(text)
    except (TypeError, ValueError):
        return None
    return obj if isinstance(obj, dict) else None


def message_text(entry: dict) -> str:
    msg = entry.get('message')
    if isinstance(msg, dict) and isinstance(msg.get('content'), list):
        parts = [str(item.get('text') or '') for item in msg['content']
                 if isinstance(item, dict) and item.get('text')]
        if parts:
            return ' '.join(' '.join(parts).split())
    for key in ('result', 'error', 'apiError'):
        if isinstance(entry.get(key), str) and entry[key].strip():
            return ' '.join(entry[key].split())
    return ''


def structured_info(obj: dict) -> Optional[Tuple[Optional[str], Optional[int], str]]:
    '''Extracts (rate_limit_type, resets_at, message) when obj carries structured 429/rate-limit fields.'''
    sources: List[dict] = []
    if isinstance(obj.get('quotaLimits'), dict):
        sources.append(obj['quotaLimits'])
    params = obj.get('apiErrorParams')
    if isinstance(params, dict) and isinstance(params.get('rate_limit_info'), dict):
        sources.append(params['rate_limit_info'])
    if isinstance(obj.get('rate_limit_info'), dict):
        sources.append(obj['rate_limit_info'])
    sources.append(obj)
    is_rl = (obj.get('apiErrorStatus') == 429 or obj.get('error') == 'rate_limit'
             or obj.get('apiError') == 'usage_limit_reached')
    kind, resets_at = None, None
    for src in sources:
        if src.get('status') == 'rejected' or 'rateLimitType' in src or 'resetsAt' in src:
            is_rl = True
        if kind is None and isinstance(src.get('rateLimitType'), str) and src['rateLimitType'].strip():
            kind = src['rateLimitType'].strip()
        if resets_at is None and isinstance(src.get('resetsAt'), int) and not isinstance(src.get('resetsAt'), bool):
            resets_at = src['resetsAt']
    if not is_rl:
        return None
    return kind, resets_at, message_text(obj)


def workspace_slug(workspace: Path) -> str:
    return SLUG_NON_ALNUM_RE.sub('-', str(workspace.resolve()))


def find_session_jsonl(session_id: str, workspace: Path, projects_dir: Optional[Path] = None) -> Optional[Path]:
    '''Locates <projects_dir>/<slug>/<session_id>.jsonl without path traversal or recursive scans.'''
    if not isinstance(session_id, str) or not SESSION_ID_RE.fullmatch(session_id):
        return None
    base = Path(projects_dir) if projects_dir is not None else Path.home() / '.claude' / 'projects'
    if not base.is_dir():
        return None
    filename = session_id + '.jsonl'
    preferred = base / workspace_slug(workspace) / filename
    if preferred.is_file():
        return preferred
    try:
        children = sorted(base.iterdir())
    except OSError:
        return None
    for child in children:
        candidate = child / filename
        if child.is_dir() and candidate.is_file():
            return candidate
    return None


def is_normal_assistant(entry: dict) -> bool:
    return (entry.get('type') == 'assistant' and not entry.get('isApiErrorMessage')
            and not entry.get('error') and entry.get('apiErrorStatus') is None)


def read_jsonl_rate_limit(path: Path, run_started_ts: float) -> Optional[Tuple[Optional[str], Optional[int], str]]:
    '''Reads only the tail 64 KB of path; returns structured rate-limit info iff the latest error entry has no
    subsequent normal assistant message and occurred at or after run_started_ts - RECENCY_SKEW_SECONDS.'''
    try:
        size = path.stat().st_size
        with path.open('rb') as handle:
            if size > JSONL_TAIL_BYTES:
                handle.seek(size - JSONL_TAIL_BYTES)
                handle.readline()
            tail = handle.read().decode('utf-8', errors='replace')
    except OSError:
        return None
    entries = [obj for obj in (parse_json_dict(line) for line in tail.splitlines()) if obj is not None]
    last_err_idx = None
    for idx, entry in enumerate(entries):
        if entry.get('apiErrorStatus') is not None or entry.get('error') is not None:
            last_err_idx = idx
    if last_err_idx is None:
        return None
    if any(is_normal_assistant(entry) for entry in entries[last_err_idx + 1:]):
        return None
    target = entries[last_err_idx]
    stamp = parse_iso_ts(target.get('timestamp'))
    if stamp is None or stamp < run_started_ts - RECENCY_SKEW_SECONDS:
        return None
    return structured_info(target)


def detect_text_fallback(text: str) -> Optional[Tuple[str, str]]:
    compact = ' '.join((text or '').split())
    if not compact:
        return None
    if FIVE_HOUR_TEXT_RE.search(compact):
        return 'five_hour', compact[:ERROR_DETAIL_CHARS]
    if WEEKLY_TEXT_RE.search(compact):
        return 'seven_day', compact[:ERROR_DETAIL_CHARS]
    if GENERIC_LIMIT_TEXT_RE.search(compact):
        return 'unknown', compact[:ERROR_DETAIL_CHARS]
    return None


def build_limit_record(raw_type: Optional[str], raw_resets: Optional[int], message: str, source: str,
                       now_epoch: float) -> dict:
    kind, status, exit_code = classify_type(raw_type)
    plausible = is_plausible_reset(raw_resets, now_epoch)
    resets_at = raw_resets if plausible else None
    auto_resume = kind == 'five_hour' and plausible
    detail = ' '.join((message or ('rate limit reached (%s)' % kind)).split())[:ERROR_DETAIL_CHARS]
    return {'status': status, 'exit_code': exit_code, 'rate_limit_type': kind, 'resets_at': resets_at,
            'resets_at_iso': iso_from_ts(resets_at), 'auto_resume': auto_resume, 'message': detail,
            'source': source, 'detected_at': iso_from_ts(now_epoch), 'detected_ts': int(now_epoch)}


TEXT_FALLBACK_MAX_CHARS = 300


def allow_text_fallback(payload: dict, text: str) -> bool:
    '''Permits text-only 429 fallback only when cost/API-duration matches a 429 (zero) or text is short.'''
    zero_cost = payload.get('total_cost_usd') == 0 and not isinstance(payload.get('total_cost_usd'), bool)
    zero_api = payload.get('duration_api_ms') == 0 and not isinstance(payload.get('duration_api_ms'), bool)
    return zero_cost or zero_api or len(text.strip()) <= TEXT_FALLBACK_MAX_CHARS


def detect_rate_limit(code: int, stdout: str, stderr: str, workspace: Path, run_started_ts: float,
                      projects_dir: Optional[Path] = None, now_epoch: Optional[float] = None) -> Optional[dict]:
    '''Classifies a failed or is_error Claude run as a structured rate-limit record, else None.'''
    current = now_ts() if now_epoch is None else float(now_epoch)
    payload = parse_json_dict(stdout)
    is_error = bool(payload and payload.get('is_error') is True)
    if code == 0 and not is_error:
        return None
    if payload:
        found = structured_info(payload)
        if found is not None:
            return build_limit_record(found[0], found[1], found[2], 'stdout_json', current)
        session_id = payload.get('session_id')
        if isinstance(session_id, str) and session_id:
            jsonl = find_session_jsonl(session_id, workspace, projects_dir)
            if jsonl is not None:
                found = read_jsonl_rate_limit(jsonl, run_started_ts)
                if found is not None:
                    return build_limit_record(found[0], found[1], found[2], 'session_jsonl', current)
        result_text = payload.get('result') if isinstance(payload.get('result'), str) else ''
        candidate = result_text or stderr
        if allow_text_fallback(payload, candidate):
            fallback = detect_text_fallback(candidate)
            if fallback is not None:
                return build_limit_record(fallback[0], None, fallback[1], 'text_fallback', current)
        return None
    raw_text = ((stderr or '') + ' ' + (stdout or '')).strip()
    if len(raw_text) <= TEXT_FALLBACK_MAX_CHARS:
        fallback = detect_text_fallback(raw_text)
        if fallback is not None:
            return build_limit_record(fallback[0], None, fallback[1], 'text_fallback', current)
    return None


def format_runner_error(code: int, stdout: str, stderr: str) -> str:
    payload = parse_json_dict(stdout)
    if payload:
        text = message_text(payload)
        if text:
            return 'claude exit %d: %s' % (code, text[:ERROR_DETAIL_CHARS])
    detail = ' '.join((stderr or stdout).split())[:ERROR_DETAIL_CHARS] or 'no output'
    return 'claude exit %d: %s' % (code, detail)


def same_limit(existing: object, incoming: dict) -> bool:
    if not isinstance(existing, dict):
        return False
    return (existing.get('status') == incoming.get('status')
            and existing.get('rate_limit_type') == incoming.get('rate_limit_type')
            and existing.get('resets_at') == incoming.get('resets_at'))


def cooldown_response(limit: dict, state: dict, duplicate: bool = False) -> Tuple[int, dict]:
    code = int(limit.get('exit_code') or EXIT_RATE_LIMIT)
    status = str(limit.get('status') or STATUS_RATE_LIMIT)
    return code, {'verdict': status, 'exit_code': code, 'status': status, 'round': state.get('current_round'),
                  'max_rounds': state.get('max_rounds'), 'rate_limit_type': limit.get('rate_limit_type'),
                  'resets_at': limit.get('resets_at'), 'resets_at_iso': limit.get('resets_at_iso'),
                  'auto_resume': bool(limit.get('auto_resume')), 'duplicate': duplicate,
                  'detail': limit.get('message', '')}


def is_quota_expired(quota: dict, now_epoch: float) -> bool:
    resets = quota.get('resets_at')
    return (isinstance(resets, int) and not isinstance(resets, bool)
            and now_epoch >= float(resets) + RESET_GRACE_SECONDS)


def clear_manual_or_expired_quota(quota_path: Path, now_epoch: Optional[float] = None) -> None:
    '''Called on explicit session start: clears expired or non-auto-resuming account cooldowns.'''
    quota = load_quota(quota_path)
    if quota is None:
        return
    current = now_ts() if now_epoch is None else float(now_epoch)
    if is_quota_expired(quota, current) or not quota.get('auto_resume'):
        clear_quota(quota_path)


def check_cooldown(state: dict, quota_path: Path,
                   now_epoch: Optional[float] = None) -> Tuple[str, Optional[Tuple[int, dict]]]:
    '''Checks account-wide and workspace cooldown BEFORE status != ACTIVE. Returns (CLEAR|RESUMED|BLOCKED, resp).'''
    if state.get('status') not in (STATUS_ACTIVE, STATUS_RATE_LIMIT, STATUS_WEEKLY_CAP):
        return 'CLEAR', None
    current = now_ts() if now_epoch is None else float(now_epoch)
    resumed = False
    quota = load_quota(quota_path)
    if quota is not None:
        if is_quota_expired(quota, current):
            clear_quota(quota_path)
            if state.get('status') == STATUS_RATE_LIMIT and (state.get('rate_limit') or {}).get('auto_resume'):
                state['status'] = STATUS_ACTIVE
                state.pop('rate_limit', None)
                resumed = True
        else:
            started = parse_iso_ts(state.get('started_at'))
            detected = quota.get('detected_ts')
            manual_restarted = (not quota.get('auto_resume') and quota.get('resets_at') is None
                                and started is not None and isinstance(detected, (int, float))
                                and started > float(detected))
            if manual_restarted:
                clear_quota(quota_path)
            else:
                state['status'] = str(quota.get('status') or STATUS_RATE_LIMIT)
                state['rate_limit'] = quota
                return 'BLOCKED', cooldown_response(quota, state)
    if state.get('status') == STATUS_RATE_LIMIT:
        rl = state.get('rate_limit') or {}
        if rl.get('auto_resume') and is_quota_expired(rl, current):
            state['status'] = STATUS_ACTIVE
            state.pop('rate_limit', None)
            return 'RESUMED', None
        return 'BLOCKED', cooldown_response(rl or {'status': STATUS_RATE_LIMIT, 'exit_code': EXIT_RATE_LIMIT}, state)
    if state.get('status') == STATUS_WEEKLY_CAP:
        rl = state.get('rate_limit') or {'status': STATUS_WEEKLY_CAP, 'exit_code': EXIT_WEEKLY_CAP}
        return 'BLOCKED', cooldown_response(rl, state)
    return ('RESUMED' if resumed else 'CLEAR'), None


def record_attempt(workspace: Path, ok: bool, reply_path: Optional[Path] = None,
                   verdict: Optional[str] = None) -> None:
    '''Appends one discuss attempt record to <workspace>/.scratchpad/discuss_attempts.json (fail-open).'''
    path = Path(workspace) / ATTEMPTS_RELATIVE
    try:
        raw = json.loads(path.read_text(encoding='utf-8')) if path.is_file() else []
    except (OSError, ValueError):
        raw = []
    entries = [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []
    digest = None
    if ok and reply_path is not None:
        try:
            digest = hashlib.sha256(Path(reply_path).read_bytes()).hexdigest()
        except OSError:
            digest = None
    entries.append({'ok': bool(ok), 'reply_sha256': digest, 'verdict': verdict, 'at': iso_from_ts(now_ts())})
    try:
        write_json_atomic(path, entries[-ATTEMPTS_LIMIT:])
    except OSError:
        pass


def apply_pre_cooldown(root: Path, state: dict, save_fn: Callable[[str, dict], dict],
                       now_epoch: Optional[float] = None) -> Optional[Tuple[int, dict]]:
    '''Applies account/session cooldown before running Claude; returns (exit, payload) if blocked, else None.'''
    action, resp = check_cooldown(state, resolve_quota_path(), now_epoch)
    if action in ('BLOCKED', 'RESUMED'):
        save_fn(str(root), state)
    return (resp[0], dict(resp[1], pre_cooldown=True)) if action == 'BLOCKED' and resp is not None else None


def handle_runner_outcome(code: int, stdout: str, stderr: str, root: Path, state: dict,
                          save_fn: Callable[[str, dict], dict], run_started: float,
                          projects_dir: Optional[Path] = None,
                          now_epoch: Optional[float] = None) -> Optional[Tuple[int, dict]]:
    '''Classifies a Claude runner result into cooldown pause, RUNNER_FAILED (including exit-0 is_error), or None.'''
    limit = detect_rate_limit(code, stdout, stderr, root, run_started, projects_dir=projects_dir, now_epoch=now_epoch)
    if limit is not None:
        quota_path = resolve_quota_path()
        dup = same_limit(state.get('rate_limit'), limit)
        state['status'], state['rate_limit'] = limit['status'], limit
        save_fn(str(root), state)
        if not dup or not same_limit(load_quota(quota_path), limit):
            save_quota(quota_path, limit)
        return cooldown_response(limit, state, duplicate=dup)
    if code != 0 or (parse_json_dict(stdout) or {}).get('is_error') is True:
        return 1, {'verdict': 'RUNNER_FAILED', 'exit_code': 1, 'status': state['status'],
                   'detail': format_runner_error(code, stdout, stderr)}
    return None
