'''File-sharded parallel pytest runner brick for hive_suite.py (stdlib only).

Shards are planned strictly from pytest's own --collect-only -q output so testpaths, norecursedirs and ignore hooks
stay authoritative. Every shard runs with isolated --basetemp, TEMP/TMP/TMPDIR and HIVE_SUITE_WORKERS=1. Failed shards
are retried sequentially only after all concurrent shards finish. Any mismatch between collected nodeids and executed
JUnit testcases fails closed with SHARD_COLLECTION_MISMATCH. Never imports hive_suite; receives helpers by injection.
'''
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Dict, List, Mapping, Optional, Sequence, Tuple

Case = Tuple[str, str, str]
ExecuteFn = Callable[[dict, str, Dict[str, str]], dict]
JudgeFn = Callable[[dict, dict, Sequence[dict]], Optional[str]]
LineFn = Callable[[str, str, str, str], str]
ResolveFn = Callable[[str, str], Optional[str]]
NodeidKeyFn = Callable[[str], Tuple[str, str]]

WORKERS_ENV = 'HIVE_SUITE_WORKERS'
SHARD_ORDER_ENV = 'HIVE_SUITE_SHARD_ORDER'
VALID_SHARD_ORDERS = ('normal', 'reverse')
MAX_DEFAULT_WORKERS = 6
SHARDS_PER_WORKER = 8
COLLECT_TIMEOUT_CAP = 120
PYTEST_NO_TESTS = 5
MISSING_LIST = 20


def default_workers() -> int:
    '''Bounded half-CPU default: min(6, max(1, cpus // 2)) using process_cpu_count when available.'''
    counter = getattr(os, 'process_cpu_count', os.cpu_count)
    cpus = counter() or 2
    return min(MAX_DEFAULT_WORKERS, max(1, cpus // 2))


def resolve_workers(env: Mapping[str, str]) -> int:
    '''Parses HIVE_SUITE_WORKERS; unset or empty uses default_workers(); non-integer or < 1 raises ValueError.'''
    raw = env.get(WORKERS_ENV)
    if raw is None or raw == '':
        return default_workers()
    stripped = raw.strip()
    if not stripped or stripped != raw:
        raise ValueError('%s must be a positive integer, got %r' % (WORKERS_ENV, raw))
    try:
        value = int(stripped)
    except ValueError as exc:
        raise ValueError('%s must be a positive integer, got %r' % (WORKERS_ENV, raw)) from exc
    if value < 1:
        raise ValueError('%s must be >= 1, got %d' % (WORKERS_ENV, value))
    return value


def resolve_shard_order(env: Mapping[str, str]) -> bool:
    '''Returns True when HIVE_SUITE_SHARD_ORDER=reverse, False for unset/empty/normal; else raises ValueError.'''
    raw = env.get(SHARD_ORDER_ENV)
    if raw is None or raw == '' or raw == 'normal':
        return False
    if raw == 'reverse':
        return True
    raise ValueError('%s must be one of %s, got %r' % (SHARD_ORDER_ENV, ', '.join(VALID_SHARD_ORDERS), raw))


def shard_env(base_env: Mapping[str, str], tmp_dir: str) -> Dict[str, str]:
    '''Builds a per-shard environment with isolated TEMP/TMP/TMPDIR and forced serial child suite execution.'''
    env = dict(base_env)
    env['TEMP'] = tmp_dir
    env['TMP'] = tmp_dir
    env['TMPDIR'] = tmp_dir
    env[WORKERS_ENV] = '1'
    env.pop(SHARD_ORDER_ENV, None)
    return env


def parse_collected_nodeids(stdout: str, root: str) -> List[str]:
    '''Extracts authoritative <relpath>.py::<item> nodeids from pytest --collect-only -q output.'''
    root_path, exists_cache, nodeids = Path(root), {}, []
    for raw in stdout.splitlines():
        entry = raw.rstrip('\r\n')
        if not entry or entry[0].isspace() or '::' not in entry:
            continue
        relpath, _, rest = entry.partition('::')
        norm = relpath.replace('\\', '/')
        if not rest or not norm.endswith('.py'):
            continue
        if norm not in exists_cache:
            exists_cache[norm] = (root_path / norm).is_file()
        if exists_cache[norm]:
            nodeids.append(norm + '::' + rest)
    return nodeids


def collect_pytest_nodeids(executable: str, root: str, base_env: Mapping[str, str],
                           timeout: int) -> Tuple[Optional[List[str]], Optional[str]]:
    '''Runs pytest tests --collect-only -q in an isolated temp dir; returns (nodeids, error).'''
    folder = tempfile.mkdtemp(prefix='hive-collect-')
    tmp_dir = os.path.join(folder, 'tmp')
    basetemp = os.path.join(folder, 'basetemp')
    os.makedirs(tmp_dir, exist_ok=True)
    argv = [executable, '-m', 'pytest', 'tests', '--collect-only', '-q',
            '--rootdir=' + root, '-p', 'no:cacheprovider', '--basetemp=' + basetemp]
    try:
        proc = subprocess.run(argv, cwd=root, env=shard_env(base_env, tmp_dir), stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, encoding='utf-8', errors='replace',
                              timeout=min(timeout, COLLECT_TIMEOUT_CAP))
    except subprocess.TimeoutExpired:
        return None, 'collect timed out after %ds' % min(timeout, COLLECT_TIMEOUT_CAP)
    except OSError as exc:
        return None, 'collect launch failed: %s' % exc
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    if proc.returncode == PYTEST_NO_TESTS:
        return [], None
    if proc.returncode != 0:
        tail = ' '.join(((proc.stdout or '') + (proc.stderr or '')).split()[-40:])
        return None, 'collect failed (exit %d): %s' % (proc.returncode, tail)
    nodeids = parse_collected_nodeids(proc.stdout or '', root)
    if not nodeids:
        return None, 'collect exited 0 but produced zero nodeids'
    return nodeids, None


def estimate_file_weights(root: str, counts: Mapping[str, int]) -> Dict[str, float]:
    '''Repo-agnostic static weight prioritizing files that spawn subprocesses or use tmp_path.'''
    root_path, weights = Path(root), {}
    for relpath, count in counts.items():
        try:
            text = (root_path / relpath).read_text(encoding='utf-8', errors='replace')
        except OSError:
            text = ''
        factor = 1.0 + (8.0 if ('subprocess' in text or 'Popen' in text) else 0.0) + (
            2.0 if 'tmp_path' in text else 0.0)
        weights[relpath] = float(count) * factor
    return weights


def plan_shards(nodeids: Sequence[str], workers: int, weights: Optional[Mapping[str, float]] = None,
                reverse: bool = False, shards_per_worker: int = SHARDS_PER_WORKER) -> List[List[str]]:
    '''Deterministically partitions collected test files into micro-shards for dynamic work-stealing.'''
    if workers < 1:
        raise ValueError('workers must be >= 1, got %d' % workers)
    if shards_per_worker < 1:
        raise ValueError('shards_per_worker must be >= 1, got %d' % shards_per_worker)
    counts: Dict[str, int] = {}
    for nid in nodeids:
        relpath = nid.partition('::')[0].replace('\\', '/')
        if relpath:
            counts[relpath] = counts.get(relpath, 0) + 1
    if not counts:
        return []
    ranked = sorted(counts, key=lambda path: (
        -float(weights[path]) if weights and path in weights else -float(counts[path]), path))
    bucket_count = min(len(ranked), workers * shards_per_worker)
    loads = [0.0] * bucket_count
    buckets: List[List[str]] = [[] for _ in range(bucket_count)]
    for path in ranked:
        weight = float(weights[path]) if weights and path in weights else float(counts[path])
        idx = min(range(bucket_count), key=lambda pos: (loads[pos], pos))
        buckets[idx].append(path)
        loads[idx] += weight
    shards = [sorted(group, reverse=reverse) for group in buckets if group]
    return list(reversed(shards)) if reverse else shards


def _run_one_shard(item: dict, shard_files: Sequence[str], root: str, base_env: Mapping[str, str],
                   execute: ExecuteFn) -> dict:
    '''Executes one shard with dedicated TEMP/TMP/TMPDIR, --basetemp and HIVE_SUITE_WORKERS=1.'''
    folder = tempfile.mkdtemp(prefix='hive-shard-')
    tmp_dir = os.path.join(folder, 'tmp')
    basetemp = os.path.join(folder, 'basetemp')
    os.makedirs(tmp_dir, exist_ok=True)
    shard_item = dict(item, argv=list(item['argv'][:3]) + ['--basetemp=' + basetemp, '-q'] + list(shard_files))
    try:
        return execute(shard_item, root, shard_env(base_env, tmp_dir))
    except Exception as exc:
        return {'error': 'shard raised %s: %s' % (type(exc).__name__, exc)}
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _format_shard_label(index: int, shard_files: Sequence[str]) -> str:
    shown = ', '.join(shard_files[:MISSING_LIST])
    extra = ' (+%d more)' % (len(shard_files) - MISSING_LIST) if len(shard_files) > MISSING_LIST else ''
    return 'shard %d (%s%s)' % (index + 1, shown, extra)


def run_parallel_pytest(item: dict, root: str, env: Mapping[str, str], quarantine: Sequence[dict], result: dict,
                        workers: int, reverse: bool, execute: ExecuteFn, judge: JudgeFn, line_fn: LineFn,
                        resolve_executable: ResolveFn, nodeid_key: NodeidKeyFn,
                        weights: Optional[Mapping[str, float]] = None) -> Optional[List[Case]]:
    '''Runs default pytest command across file shards; returns None to delegate to serial execute when < 2 files.'''
    executable = resolve_executable(item['argv'][0], root)
    if executable is None:
        return None
    nodeids, collect_err = collect_pytest_nodeids(executable, root, env, item['timeout'])
    if collect_err is not None:
        result['findings'].append(line_fn(root, 'FAIL', 'SUITE_FAILED', 'command %s: %s' % (item['id'], collect_err)))
        return []
    assert nodeids is not None
    if weights is None:
        counts: Dict[str, int] = {}
        for nid in nodeids:
            relpath = nid.partition('::')[0].replace('\\', '/')
            if relpath:
                counts[relpath] = counts.get(relpath, 0) + 1
        weights = estimate_file_weights(root, counts)
    shards = plan_shards(nodeids, workers, weights=weights, reverse=reverse)
    if len(shards) < 2:
        return None
    with ThreadPoolExecutor(max_workers=min(workers, len(shards))) as pool:
        futures = [pool.submit(_run_one_shard, item, group, root, env, execute) for group in shards]
        outcomes = [future.result() for future in futures]
    cases: List[Case] = []
    hard_errors = False
    for index, (group, outcome) in enumerate(zip(shards, outcomes, strict=True)):
        detail = judge(item, outcome, quarantine)
        final_outcome = outcome
        if detail is not None:
            retry_outcome = _run_one_shard(item, group, root, env, execute)
            retry_detail = judge(item, retry_outcome, quarantine)
            final_outcome = retry_outcome
            code, severity = ('FLAKY', 'WARN') if retry_detail is None else ('SUITE_FAILED', 'FAIL')
            target = result['warnings'] if retry_detail is None else result['findings']
            label = _format_shard_label(index, group)
            target.append(line_fn(root, severity, code, 'command %s %s: %s' % (
                item['id'], label, retry_detail or detail)))
        if 'error' in final_outcome:
            hard_errors = True
        cases += final_outcome.get('cases') or []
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
