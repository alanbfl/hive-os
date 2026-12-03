'''File-sharded parallel pytest execution brick for hive_suite.py (stdlib only).

Executes micro-shards from hive_suite_collect under a shared deadline matching serial mode's 2x timeout budget:
parallel phase <= timeout, sequential retry phase <= timeout (coalescing into one retry if > workers shards fail).
Every shard runs with isolated --basetemp, TEMP/TMP/TMPDIR, PYTHONIOENCODING=utf-8 and HIVE_SUITE_WORKERS=1.
Any mismatch between collected nodeids and executed JUnit testcases fails closed with SHARD_COLLECTION_MISMATCH.
Never imports hive_suite; receives helpers by injection.
'''
from __future__ import annotations

import os
import shutil
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from hive_suite_collect import (
    MAX_DEFAULT_WORKERS,
    MAX_WORKERS,
    PYTEST_NO_TESTS,
    SHARD_ORDER_ENV,
    SHARDS_PER_WORKER,
    VALID_SHARD_ORDERS,
    WORKERS_ENV,
    collect_pytest_nodeids,
    default_workers,
    estimate_file_weights,
    parse_collected_nodeids,
    parse_collected_summary,
    plan_shards,
    resolve_shard_order,
    resolve_workers,
    shard_env,
)

__all__ = (
    'MAX_DEFAULT_WORKERS', 'MAX_WORKERS', 'PYTEST_NO_TESTS', 'SHARD_ORDER_ENV', 'SHARDS_PER_WORKER',
    'VALID_SHARD_ORDERS', 'WORKERS_ENV', 'collect_pytest_nodeids', 'default_workers', 'estimate_file_weights',
    'parse_collected_nodeids', 'parse_collected_summary', 'plan_shards', 'resolve_shard_order',
    'resolve_workers', 'run_parallel_pytest', 'shard_env',
)

Case = Tuple[str, str, str]
ExecuteFn = Callable[[dict, str, Dict[str, str]], dict]
JudgeFn = Callable[[dict, dict, Sequence[dict]], Optional[str]]
LineFn = Callable[[str, str, str, str], str]
ResolveFn = Callable[[str, str], Optional[str]]
NodeidKeyFn = Callable[[str], Tuple[str, str]]

MISSING_LIST = 20
MIN_SHARD_TIMEOUT = 0.05


def _run_one_shard(item: dict, shard_files: Sequence[str], root: str, base_env: Mapping[str, str],
                   execute: ExecuteFn, deadline: float, phase: str) -> dict:
    '''Executes one shard under the shared deadline with dedicated TEMP/TMP/TMPDIR and --basetemp.'''
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return {'error': '%s deadline exceeded (%ds)' % (phase, item['timeout'])}
    folder = tempfile.mkdtemp(prefix='hive-shard-')
    tmp_dir = os.path.join(folder, 'tmp')
    basetemp = os.path.join(folder, 'basetemp')
    os.makedirs(tmp_dir, exist_ok=True)
    bounded = max(MIN_SHARD_TIMEOUT, min(float(item['timeout']), remaining))
    shard_item = dict(item, timeout=bounded,
                      argv=list(item['argv'][:3]) + ['--basetemp=' + basetemp, '-q'] + list(shard_files))
    try:
        return execute(shard_item, root, shard_env(base_env, tmp_dir))
    except Exception as exc:
        return {'error': 'shard raised %s: %s' % (type(exc).__name__, exc)}
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _format_files(files: Sequence[str]) -> str:
    shown = ', '.join(files[:MISSING_LIST])
    extra = ' (+%d more)' % (len(files) - MISSING_LIST) if len(files) > MISSING_LIST else ''
    return shown + extra


def _record_retry(result: dict, line_fn: LineFn, root: str, cmd_id: str, label: str,
                  first_detail: str, retry_detail: Optional[str]) -> None:
    code, severity = ('FLAKY', 'WARN') if retry_detail is None else ('SUITE_FAILED', 'FAIL')
    target = result['warnings'] if retry_detail is None else result['findings']
    target.append(line_fn(root, severity, code, 'command %s %s: %s' % (cmd_id, label, retry_detail or first_detail)))


def _retry_failed(item: dict, shards: Sequence[Sequence[str]], outcomes: Sequence[dict],
                  failed_entries: Sequence[Tuple[int, Sequence[str], str]], root: str, env: Mapping[str, str],
                  quarantine: Sequence[dict], result: dict, workers: int, execute: ExecuteFn,
                  judge: JudgeFn, line_fn: LineFn) -> Tuple[List[Case], bool]:
    '''Retries failed shards sequentially under one shared deadline; coalesces when > workers shards fail.'''
    failed_idx = {idx for idx, _, _ in failed_entries}
    cases: List[Case] = []
    hard_errors = False
    for idx, outcome in enumerate(outcomes):
        if idx not in failed_idx:
            if 'error' in outcome:
                hard_errors = True
            cases += outcome.get('cases') or []
    if not failed_entries:
        return cases, hard_errors
    retry_deadline = time.monotonic() + float(item['timeout'])
    if len(failed_entries) > workers:
        merged_files = [path for _, group, _ in failed_entries for path in group]
        retry_out = _run_one_shard(item, merged_files, root, env, execute, retry_deadline, 'retry')
        retry_detail = judge(item, retry_out, quarantine)
        label = 'coalesced retry of %d shards (%s)' % (len(failed_entries), _format_files(merged_files))
        _record_retry(result, line_fn, root, item['id'], label, failed_entries[0][2], retry_detail)
        if 'error' in retry_out:
            hard_errors = True
        cases += retry_out.get('cases') or []
        return cases, hard_errors
    for idx, group, detail in failed_entries:
        retry_out = _run_one_shard(item, group, root, env, execute, retry_deadline, 'retry')
        retry_detail = judge(item, retry_out, quarantine)
        label = 'shard %d (%s)' % (idx + 1, _format_files(group))
        _record_retry(result, line_fn, root, item['id'], label, detail, retry_detail)
        if 'error' in retry_out:
            hard_errors = True
        cases += retry_out.get('cases') or []
    return cases, hard_errors


def run_parallel_pytest(item: dict, root: str, env: Mapping[str, str], quarantine: Sequence[dict], result: dict,
                        workers: int, reverse: bool, execute: ExecuteFn, judge: JudgeFn, line_fn: LineFn,
                        resolve_executable: ResolveFn, nodeid_key: NodeidKeyFn,
                        weights: Optional[Mapping[str, float]] = None) -> Optional[List[Case]]:
    '''Runs default pytest across micro-shards; returns None to fall back to serial when < 2 files or fallback.'''
    executable = resolve_executable(item['argv'][0], root)
    if executable is None:
        return None
    nodeids, collect_err, fallback = collect_pytest_nodeids(executable, root, env, item['timeout'])
    if collect_err is not None:
        result['findings'].append(line_fn(root, 'FAIL', 'SUITE_FAILED', 'command %s: %s' % (item['id'], collect_err)))
        return []
    if fallback is not None:
        result['warnings'].append(line_fn(root, 'WARN', 'PARALLEL_FALLBACK', 'command %s: %s' % (item['id'], fallback)))
        return None
    assert nodeids is not None
    if weights is None:
        counts: Dict[str, int] = {}
        for nid in nodeids:
            relpath = nid.partition('::')[0].replace('\\', '/')
            if relpath:
                counts[relpath] = counts.get(relpath, 0) + 1
        weights = estimate_file_weights(root, counts)
    try:
        shards = plan_shards(nodeids, workers, weights=weights, reverse=reverse)
    except ValueError as exc:
        result['findings'].append(line_fn(root, 'FAIL', 'SUITE_FAILED', 'command %s: %s' % (item['id'], exc)))
        return []
    if len(shards) < 2:
        return None
    phase1_deadline = time.monotonic() + float(item['timeout'])
    with ThreadPoolExecutor(max_workers=min(workers, len(shards))) as pool:
        futures = [pool.submit(_run_one_shard, item, group, root, env, execute, phase1_deadline, 'parallel')
                   for group in shards]
        outcomes = [future.result() for future in futures]
    failed_entries: List[Tuple[int, Sequence[str], str]] = []
    for idx, (group, outcome) in enumerate(zip(shards, outcomes, strict=True)):
        detail = judge(item, outcome, quarantine)
        if detail is not None:
            failed_entries.append((idx, group, detail))
    cases, hard_errors = _retry_failed(
        item, shards, outcomes, failed_entries, root, env, quarantine, result, workers, execute, judge, line_fn)
    if not hard_errors:
        collected_keys = {nodeid_key(nid) for nid in nodeids}
        executed_keys = {(case[0], case[1]) for case in cases}
        missing = sorted('%s::%s' % pair for pair in (collected_keys - executed_keys))
        extra = sorted('%s::%s' % pair for pair in (executed_keys - collected_keys))
        if missing or extra:
            parts = []
            if missing:
                parts.append('%d missing: %s' % (len(missing), ', '.join(missing[:MISSING_LIST])))
            if extra:
                parts.append('%d unexpected: %s' % (len(extra), ', '.join(extra[:MISSING_LIST])))
            result['findings'].append(line_fn(root, 'FAIL', 'SHARD_COLLECTION_MISMATCH',
                                              'command %s: %s' % (item['id'], '; '.join(parts))))
    return cases
