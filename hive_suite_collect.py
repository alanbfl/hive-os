'''Collection, validation and micro-shard planning brick for hive_suite_parallel.py (stdlib only).

Parses pytest --collect-only -q output against pytest's own summary count so non-.py items (doctests, custom
collectors) and non-standard verbosity settings fall back safely to serial execution instead of skipping tests or
failing falsely. Rejects flag-prefixed (-...) and workspace-escaping paths fail-closed. Never imports hive_suite.
'''
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

WORKERS_ENV = 'HIVE_SUITE_WORKERS'
SHARD_ORDER_ENV = 'HIVE_SUITE_SHARD_ORDER'
VALID_SHARD_ORDERS = ('normal', 'reverse')
MAX_DEFAULT_WORKERS = 6
MAX_WORKERS = 32
SHARDS_PER_WORKER = 8
COLLECT_TIMEOUT_CAP = 120
PYTEST_NO_TESTS = 5

SUMMARY_COLLECTED_RE = re.compile(r'(?m)^(?:=+\s*)?(\d+)(?:/\d+)?\s+tests?\s+collected\b')
SUMMARY_ITEMS_RE = re.compile(r'(?m)^collected\s+(\d+)\s+items?\b')


def default_workers() -> int:
    '''Bounded half-CPU default: min(6, max(1, cpus // 2)) using process_cpu_count when available.'''
    counter = getattr(os, 'process_cpu_count', os.cpu_count)
    cpus = counter() or 2
    return min(MAX_DEFAULT_WORKERS, max(1, cpus // 2))


def resolve_workers(env: Mapping[str, str]) -> int:
    '''Parses HIVE_SUITE_WORKERS; unset or empty uses default; outside 1..MAX_WORKERS raises ValueError.'''
    raw = env.get(WORKERS_ENV)
    if raw is None or raw == '':
        return default_workers()
    stripped = raw.strip()
    if not stripped or stripped != raw:
        raise ValueError('%s must be an integer in 1..%d, got %r' % (WORKERS_ENV, MAX_WORKERS, raw))
    try:
        value = int(stripped)
    except ValueError as exc:
        raise ValueError('%s must be an integer in 1..%d, got %r' % (WORKERS_ENV, MAX_WORKERS, raw)) from exc
    if value < 1 or value > MAX_WORKERS:
        raise ValueError('%s must be in 1..%d, got %d' % (WORKERS_ENV, MAX_WORKERS, value))
    return value


def resolve_shard_order(env: Mapping[str, str]) -> bool:
    '''Returns True for HIVE_SUITE_SHARD_ORDER=reverse, False for unset/empty/normal; else raises ValueError.'''
    raw = env.get(SHARD_ORDER_ENV)
    if raw is None or raw == '' or raw == 'normal':
        return False
    if raw == 'reverse':
        return True
    raise ValueError('%s must be one of %s, got %r' % (SHARD_ORDER_ENV, ', '.join(VALID_SHARD_ORDERS), raw))


def shard_env(base_env: Mapping[str, str], tmp_dir: str) -> Dict[str, str]:
    '''Builds a per-shard environment with isolated TEMP/TMP/TMPDIR, UTF-8 stdio and serial child execution.'''
    env = dict(base_env)
    env['TEMP'] = tmp_dir
    env['TMP'] = tmp_dir
    env['TMPDIR'] = tmp_dir
    env['PYTHONIOENCODING'] = 'utf-8'
    env[WORKERS_ENV] = '1'
    env.pop(SHARD_ORDER_ENV, None)
    return env


def parse_collected_summary(stdout: str) -> Optional[int]:
    '''Extracts pytest's reported collected item count from stdout; None when unrecognized.'''
    matches = SUMMARY_COLLECTED_RE.findall(stdout)
    if matches:
        return int(matches[-1])
    items = SUMMARY_ITEMS_RE.findall(stdout)
    return int(items[-1]) if items else None


def _validate_relpath(relpath: str, root_resolved: Path) -> Tuple[Optional[str], Optional[str]]:
    '''Validates a collected path against flag prefixes and root escapes; returns (norm, unsafe_err).'''
    norm = relpath.replace('\\', '/')
    if norm.startswith('-'):
        return None, 'unsafe collected path starts with flag prefix: %r' % relpath
    if Path(norm).is_absolute() or '..' in Path(norm).parts:
        return None, 'unsafe collected path escapes workspace root: %r' % relpath
    if not norm.endswith('.py'):
        return None, None
    candidate = root_resolved / norm
    try:
        resolved = candidate.resolve()
        inside = resolved.is_relative_to(root_resolved)
    except OSError:
        return None, 'unsafe collected path could not be resolved: %r' % relpath
    if not inside:
        return None, 'unsafe collected path escapes workspace root: %r' % relpath
    return (norm, None) if candidate.is_file() else (None, None)


def parse_collected_nodeids(stdout: str, root: str) -> Tuple[Optional[List[str]], Optional[str]]:
    '''Extracts safe <relpath>.py::<item> nodeids from --collect-only -q; returns (nodeids, unsafe_err).'''
    root_resolved = Path(root).resolve()
    cache: Dict[str, Optional[str]] = {}
    nodeids: List[str] = []
    for raw in stdout.splitlines():
        entry = raw.rstrip('\r\n')
        if not entry or entry[0].isspace() or entry.startswith(('===', '---')) or '::' not in entry:
            continue
        relpath, _, rest = entry.partition('::')
        if not rest:
            continue
        if relpath not in cache:
            norm, err = _validate_relpath(relpath, root_resolved)
            if err is not None:
                return None, err
            cache[relpath] = norm
        resolved = cache[relpath]
        if resolved is not None:
            nodeids.append(resolved + '::' + rest)
    return nodeids, None


def collect_pytest_nodeids(executable: str, root: str, base_env: Mapping[str, str],
                           timeout: int) -> Tuple[Optional[List[str]], Optional[str], Optional[str]]:
    '''Runs pytest tests --collect-only -q; returns (nodeids, hard_error, fallback_reason).'''
    folder = tempfile.mkdtemp(prefix='hive-collect-')
    tmp_dir = os.path.join(folder, 'tmp')
    basetemp = os.path.join(folder, 'basetemp')
    os.makedirs(tmp_dir, exist_ok=True)
    argv = [executable, '-m', 'pytest', 'tests', '--collect-only', '-q',
            '--rootdir=' + root, '-p', 'no:cacheprovider', '--basetemp=' + basetemp]
    cap = min(timeout, COLLECT_TIMEOUT_CAP)
    try:
        proc = subprocess.run(argv, cwd=root, env=shard_env(base_env, tmp_dir), stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=cap)
    except subprocess.TimeoutExpired:
        return None, 'collect timed out after %ds' % cap, None
    except OSError as exc:
        return None, 'collect launch failed: %s' % exc, None
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    if proc.returncode == PYTEST_NO_TESTS:
        return [], None, None
    if proc.returncode != 0:
        tail = ' '.join(((proc.stdout or '') + (proc.stderr or '')).split()[-40:])
        return None, 'collect failed (exit %d): %s' % (proc.returncode, tail), None
    stdout = proc.stdout or ''
    nodeids, unsafe_err = parse_collected_nodeids(stdout, root)
    if unsafe_err is not None:
        return None, unsafe_err, None
    summary = parse_collected_summary(stdout)
    assert nodeids is not None
    if summary is None:
        return None, None, 'collection summary unrecognized; falling back to serial'
    if len(nodeids) != summary:
        return None, None, ('collected count mismatch (%d python nodeids vs %d collected); falling back to serial'
                            % (len(nodeids), summary))
    return nodeids, None, None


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
    '''Deterministically partitions safe collected test files into micro-shards for dynamic work-stealing.'''
    if workers < 1:
        raise ValueError('workers must be >= 1, got %d' % workers)
    if shards_per_worker < 1:
        raise ValueError('shards_per_worker must be >= 1, got %d' % shards_per_worker)
    counts: Dict[str, int] = {}
    for nid in nodeids:
        relpath = nid.partition('::')[0].replace('\\', '/')
        if not relpath:
            continue
        if relpath.startswith('-') or Path(relpath).is_absolute() or '..' in Path(relpath).parts:
            raise ValueError('unsafe test path: %r' % relpath)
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
