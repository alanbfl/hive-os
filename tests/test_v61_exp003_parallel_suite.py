'''EXP-003: file-sharded parallel pytest runner (hive_suite_parallel.py) & hive_suite.py integration.

Covers SC-01 HAPPY_PATH, SC-02 NO_OP, SC-03 EDGE_CONFLICT, and SC-04 FAILURE_RECOVERY across both
serial (HIVE_SUITE_WORKERS=1) and parallel (HIVE_SUITE_WORKERS=2) modes.
'''
from __future__ import annotations

import ast
import json
import re
import subprocess
import threading
import time
from pathlib import Path

import pytest

import hive_suite
import hive_suite_parallel as hsp
import hive_team_worktree

SCRIPTS = Path(__file__).resolve().parent.parent


def git(repo: Path, *args: str) -> str:
    return subprocess.run(['git', '-C', str(repo)] + list(args), capture_output=True, text=True,
                          check=True).stdout.strip()


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='ascii', newline='\n')


def build_repo(tmp_path: Path, base_files: dict, name: str = 'repo') -> Path:
    root = tmp_path / name
    for relpath, text in base_files.items():
        write(root / relpath, text)
    subprocess.run(['git', 'init', '-q', '-b', 'main', str(root)], check=True)
    for key, value in (('user.name', 'Hive Test'), ('user.email', 'hive@test.invalid'),
                       ('commit.gpgsign', 'false'), ('core.autocrlf', 'false')):
        git(root, 'config', key, value)
    write(root / '.git' / 'info' / 'exclude', '.scratchpad/\n')
    git(root, 'add', '-A')
    git(root, 'commit', '-q', '-m', 'init')
    git(root, 'checkout', '-q', '-b', 'team/exp003')
    return root.resolve()


def commit(repo: Path, files: dict) -> None:
    for relpath, text in files.items():
        write(repo / relpath, text)
    git(repo, 'add', '-A')
    git(repo, 'commit', '-q', '-m', 'edit')


def codes(items) -> set:
    return set(re.findall(r'\[SUITE:(\w+)\]', ' '.join(items)))


def test_sc01_workers_shard_order_plan_determinism_and_nodeid_key(monkeypatch):
    '''SC-01: bounded half-CPU default, deterministic LPT planning, reverse order, and :: inside [param].'''
    for cpus, expected in ((1, 1), (2, 1), (4, 2), (12, 6), (20, 6), (None, 1)):
        monkeypatch.setattr(hsp.os, 'process_cpu_count', lambda c=cpus: c, raising=False)
        assert hsp.default_workers() == expected
    assert hsp.resolve_workers({}) == hsp.default_workers()
    assert hsp.resolve_workers({'HIVE_SUITE_WORKERS': ''}) == hsp.default_workers()
    assert hsp.resolve_workers({'HIVE_SUITE_WORKERS': '1'}) == 1
    assert hsp.resolve_workers({'HIVE_SUITE_WORKERS': '8'}) == 8
    assert hsp.resolve_shard_order({}) is False
    assert hsp.resolve_shard_order({'HIVE_SUITE_SHARD_ORDER': 'normal'}) is False
    assert hsp.resolve_shard_order({'HIVE_SUITE_SHARD_ORDER': 'reverse'}) is True
    assert hsp.parse_collected_summary('2558 tests collected in 1.90s\n') == 2558
    assert hsp.parse_collected_summary('2/3 tests collected (1 deselected) in 0.03s\n') == 2
    assert hsp.parse_collected_summary('collected 4 items\n') == 4
    assert hsp.parse_collected_summary('no recognizable summary here\n') is None

    nodeids = [
        'tests/test_a.py::test_1', 'tests/test_a.py::test_2', 'tests/test_a.py::test_3',
        'tests/test_b.py::test_1', 'tests/test_b.py::test_2',
        'tests/test_c.py::test_1', 'tests/test_d.py::test_1',
    ]
    first = hsp.plan_shards(nodeids, workers=2)
    second = hsp.plan_shards(nodeids, workers=2)
    assert first == second and len(first) == 4
    flat = [item for shard in first for item in shard]
    assert sorted(flat) == ['tests/test_a.py', 'tests/test_b.py', 'tests/test_c.py', 'tests/test_d.py']
    assert len(flat) == len(set(flat))
    rev = hsp.plan_shards(nodeids, workers=2, reverse=True)
    assert rev == [list(reversed(shard)) for shard in reversed(first)]
    many = ['tests/test_%02d.py::test_1' % i for i in range(25)]
    capped = hsp.plan_shards(many, workers=2)
    assert len(capped) == 2 * hsp.SHARDS_PER_WORKER and len([f for g in capped for f in g]) == 25
    weighted = hsp.plan_shards(nodeids, workers=2, weights={'tests/test_d.py': 100.0, 'tests/test_a.py': 1.0})
    assert weighted[0] == ['tests/test_d.py']
    assert hive_suite.nodeid_key('tests/test_x.py::TestC::test_p[[Env]::Set("a")]') == (
        'tests.test_x.TestC', 'test_p[[Env]::Set("a")]')


@pytest.mark.parametrize('workers,order', (('1', 'normal'), ('2', 'normal'), ('2', 'reverse')))
def test_sc01_multi_file_parity_and_shard_isolation(tmp_path, monkeypatch, workers, order):
    '''SC-01: serial, parallel and reversed runs give identical outcomes; shards isolate TEMP and WORKERS=1.'''
    records_dir = tmp_path / 'records'
    records_dir.mkdir()
    body = (
        'import json, os, pathlib, pytest\n'
        'OUT = pathlib.Path(%r)\n'
        '@pytest.mark.parametrize("val", ["[Env]::Set", "plain"])\n'
        'def test_param(tmp_path, val):\n'
        '    assert val\n'
        '    if os.environ.get("HIVE_SUITE_WORKERS"):\n'
        '        assert os.environ["HIVE_SUITE_WORKERS"] == "1"\n'
        '    info = {"temp": os.environ.get("TEMP"), "tmp": os.environ.get("TMP"), '
        '"tmpdir": os.environ.get("TMPDIR"), "basetemp": str(tmp_path), '
        '"workers": os.environ.get("HIVE_SUITE_WORKERS")}\n'
        '    (OUT / (__name__.rsplit(".", 1)[-1] + ".json")).write_text(json.dumps(info), encoding="ascii")\n'
    )
    repo = build_repo(tmp_path, {
        'tests/test_one.py': body % str(records_dir),
        'tests/test_two.py': (body % str(records_dir)) + '\n@pytest.mark.skip(reason="skip")\ndef test_sk():\n    assert False\n',
    })
    commit(repo, {'README.md': '# update\n'})
    monkeypatch.setenv('HIVE_SUITE_WORKERS', workers)
    monkeypatch.setenv('HIVE_SUITE_SHARD_ORDER', order)
    result = hive_suite.run_suite(str(repo), 'main')
    assert (result['verdict'], result['findings'], result['skipped_count'], result['commands']) == (
        'PASS', [], 1, ['pytest'])
    if workers == '2':
        one = json.loads((records_dir / 'test_one.json').read_text(encoding='ascii'))
        two = json.loads((records_dir / 'test_two.json').read_text(encoding='ascii'))
        assert one['workers'] == '1' and two['workers'] == '1'
        assert one['temp'] == one['tmp'] == one['tmpdir'] and two['temp'] == two['tmp'] == two['tmpdir']
        assert one['temp'] != two['temp']
        assert not one['basetemp'].startswith(one['temp'])
        assert not Path(one['temp']).exists() and not Path(two['temp']).exists()


def test_sc02_pr_cannot_enable_or_widen_parallel_mode_and_serial_skips_pool(tmp_path, monkeypatch):
    '''SC-02: custom base command, base without tests, or WORKERS=1 never invoke run_parallel_pytest.'''
    calls = []
    real = hsp.run_parallel_pytest

    def spy(*args, **kwargs):
        calls.append(args[0]['id'])
        return real(*args, **kwargs)

    monkeypatch.setattr(hsp, 'run_parallel_pytest', spy)
    monkeypatch.setenv('HIVE_SUITE_WORKERS', '2')
    no_tests_base = build_repo(tmp_path, {'README.md': '# init\n'}, name='notests')
    commit(no_tests_base, {
        'tests/test_a.py': 'def test_a():\n    assert True\n',
        'tests/test_b.py': 'def test_b():\n    assert True\n',
        '.hive/suite.json': json.dumps({'version': 1, 'commands': [
            {'id': 'pytest', 'argv': ['{python}', '-m', 'pytest', 'tests', '-q']}]}),
    })
    assert hive_suite.run_suite(str(no_tests_base), 'main')['verdict'] == 'PASS'
    assert calls == []

    custom_base = build_repo(tmp_path, {
        'tests/test_a.py': 'def test_a():\n    assert True\n',
        'tests/test_b.py': 'def test_b():\n    assert True\n',
        '.hive/suite.json': json.dumps({'version': 1, 'commands': [
            {'id': 'unit', 'argv': ['{python}', '-m', 'pytest', 'tests', '-q']}]}),
    }, name='custom')
    commit(custom_base, {'README.md': '# touch\n'})
    assert hive_suite.run_suite(str(custom_base), 'main')['verdict'] == 'PASS'
    assert calls == []

    normal = build_repo(tmp_path, {
        'tests/test_a.py': 'def test_a():\n    assert True\n',
        'tests/test_b.py': 'def test_b():\n    assert True\n',
    }, name='serial')
    commit(normal, {'README.md': '# touch\n'})
    monkeypatch.setenv('HIVE_SUITE_WORKERS', '1')
    assert hive_suite.run_suite(str(normal), 'main')['verdict'] == 'PASS'
    assert calls == []


@pytest.mark.parametrize('workers', ('1', '2'))
def test_sc03_conftest_deselection_flaky_and_missing_junit_in_both_modes(tmp_path, monkeypatch, workers):
    '''SC-03: conftest deselection, flaky retry and parse_junit monkeypatch hold under workers=1 and workers=2.'''
    monkeypatch.setenv('HIVE_SUITE_WORKERS', workers)
    repo = build_repo(tmp_path, {
        'tests/test_a.py': 'def test_a():\n    assert True\n\ndef test_drop():\n    assert True\n',
        'tests/test_b.py': 'def test_b():\n    assert True\n',
    }, name='deselect-' + workers)
    commit(repo, {'tests/conftest.py': 'def pytest_collection_modifyitems(config, items):\n'
                                       '    items[:] = [i for i in items if i.name != "test_drop"]\n'})
    res = hive_suite.run_suite(str(repo), 'main')
    assert res['verdict'] == 'FAIL' and codes(res['findings']) == {'TEST_NOT_EXECUTED'}
    if workers == '2':
        assert codes(res['warnings']) == {'PARALLEL_FALLBACK'}
        commit(repo, {'tests/conftest.py': (
            'def pytest_collection_modifyitems(config, items):\n'
            '    drop = [i for i in items if i.name == "test_drop"]\n'
            '    items[:] = [i for i in items if i.name != "test_drop"]\n'
            '    config.hook.pytest_deselected(items=drop)\n')})
        par_res = hive_suite.run_suite(str(repo), 'main')
        assert par_res['verdict'] == 'FAIL' and codes(par_res['findings']) == {'TEST_NOT_EXECUTED'}
        assert 'PARALLEL_FALLBACK' not in codes(par_res['warnings'])

    flag = tmp_path / ('flaky-' + workers + '.flag')
    flaky_repo = build_repo(tmp_path, {
        'tests/test_a.py': 'def test_a():\n    assert True\n',
        'tests/test_flaky.py': ('import pathlib\nFLAG = pathlib.Path(%r)\n'
                                'def test_flaky():\n    if not FLAG.exists():\n'
                                '        FLAG.write_text("1")\n        assert False\n' % str(flag)),
    }, name='flaky-' + workers)
    commit(flaky_repo, {'README.md': '# x\n'})
    flaky_res = hive_suite.run_suite(str(flaky_repo), 'main')
    assert (flaky_res['verdict'], flaky_res['findings'], codes(flaky_res['warnings'])) == ('PASS', [], {'FLAKY'})
    if workers == '2':
        assert 'tests/test_flaky.py' in flaky_res['warnings'][0]

    monkeypatch.setattr(hive_suite, 'parse_junit', lambda path: None)
    missing_res = hive_suite.run_suite(str(flaky_repo), 'main')
    assert missing_res['verdict'] == 'FAIL' and codes(missing_res['findings']) >= {'SUITE_FAILED'}
    assert 'JUnit XML missing' in missing_res['findings'][0]


def test_sc03_retries_run_sequentially_after_all_shards_and_mismatch_fails_closed(tmp_path, monkeypatch):
    '''SC-03: retries run strictly after all concurrent shards end; exit-5 or dropped/extra tests fail closed.'''
    events, lock, attempts = [], threading.Lock(), {'tests/test_a.py': 0}
    item = {'id': 'pytest', 'argv': ['{python}', '-m', 'pytest', 'tests', '-q'], 'junit': True, 'timeout': 30}
    nodeids = ['tests/test_a.py::test_a', 'tests/test_b.py::test_b']
    monkeypatch.setattr(hsp, 'collect_pytest_nodeids', lambda *a, **k: (list(nodeids), None, None))

    def fake_exec(shard_item, root, env):
        target = shard_item['argv'][-1]
        with lock:
            events.append(('start', target))
        if target == 'tests/test_b.py':
            time.sleep(0.15)
            out = {'code': 0, 'tail': '', 'cases': [('tests.test_b', 'test_b', 'passed')]}
        else:
            attempts[target] += 1
            if attempts[target] == 1:
                out = {'code': 1, 'tail': 'boom', 'cases': [('tests.test_a', 'test_a', 'failed')]}
            else:
                out = {'code': 0, 'tail': '', 'cases': [('tests.test_a', 'test_a', 'passed')]}
        with lock:
            events.append(('end', target))
        return out

    result = {'findings': [], 'warnings': []}
    cases = hsp.run_parallel_pytest(
        item, str(tmp_path), {}, (), result, workers=2, reverse=False, execute=fake_exec,
        judge=hive_suite.judge, line_fn=hive_suite.line, resolve_executable=lambda *a: 'py',
        nodeid_key=hive_suite.nodeid_key)
    assert cases is not None and len(cases) == 2 and result['findings'] == []
    assert codes(result['warnings']) == {'FLAKY'} and 'tests/test_a.py' in result['warnings'][0]
    first_b_end = events.index(('end', 'tests/test_b.py'))
    retry_a_start = [idx for idx, ev in enumerate(events) if ev == ('start', 'tests/test_a.py')][1]
    assert first_b_end < retry_a_start

    for bad_cases, bad_code in (([], 5), ([('tests.test_b', 'test_b', 'passed'),
                                           ('tests.test_b', 'test_ghost', 'passed')], 0)):
        res2 = {'findings': [], 'warnings': []}

        def mismatch_exec(shard_item, root, env, bc=bad_cases, code=bad_code):
            if shard_item['argv'][-1] == 'tests/test_a.py':
                return {'code': 0, 'tail': '', 'cases': [('tests.test_a', 'test_a', 'passed')]}
            return {'code': code, 'tail': '', 'cases': list(bc)}

        hsp.run_parallel_pytest(
            item, str(tmp_path), {}, (), res2, workers=2, reverse=False, execute=mismatch_exec,
            judge=hive_suite.judge, line_fn=hive_suite.line, resolve_executable=lambda *a: 'py',
            nodeid_key=hive_suite.nodeid_key)
        assert codes(res2['findings']) == {'SHARD_COLLECTION_MISMATCH'}


@pytest.mark.parametrize('env_key,bad_val', (
    ('HIVE_SUITE_WORKERS', '0'), ('HIVE_SUITE_WORKERS', '-2'), ('HIVE_SUITE_WORKERS', 'abc'),
    ('HIVE_SUITE_WORKERS', '1.5'), ('HIVE_SUITE_WORKERS', ' 2'), ('HIVE_SUITE_SHARD_ORDER', 'shuffled'),
))
def test_sc04_invalid_env_fails_closed(tmp_path, monkeypatch, env_key, bad_val):
    '''SC-04: invalid HIVE_SUITE_WORKERS or HIVE_SUITE_SHARD_ORDER fails closed as SUITE_CONFIG_INVALID.'''
    repo = build_repo(tmp_path, {'tests/test_a.py': 'def test_a():\n    assert True\n'})
    monkeypatch.setenv(env_key, bad_val)
    res = hive_suite.run_suite(str(repo), 'main')
    assert res['verdict'] == 'FAIL' and codes(res['findings']) == {'SUITE_CONFIG_INVALID'}


def test_sc04_shard_crash_timeout_failing_test_and_structural_invariants(tmp_path, monkeypatch):
    '''SC-04: shard crash/timeout, real test failure in parallel mode, and module hygiene invariants.'''
    item = {'id': 'pytest', 'argv': ['{python}', '-m', 'pytest', 'tests', '-q'], 'junit': True, 'timeout': 5}
    nodeids = ['tests/test_a.py::test_a', 'tests/test_b.py::test_b']
    monkeypatch.setattr(hsp, 'collect_pytest_nodeids', lambda *a, **k: (list(nodeids), None, None))

    def crash_or_timeout(shard_item, root, env):
        if shard_item['argv'][-1] == 'tests/test_a.py':
            raise RuntimeError('worker exploded')
        return {'error': 'timed out after 5s'}

    res = {'findings': [], 'warnings': []}
    hsp.run_parallel_pytest(
        item, str(tmp_path), {}, (), res, workers=2, reverse=False, execute=crash_or_timeout,
        judge=hive_suite.judge, line_fn=hive_suite.line, resolve_executable=lambda *a: 'py',
        nodeid_key=hive_suite.nodeid_key)
    assert codes(res['findings']) == {'SUITE_FAILED'} and len(res['findings']) == 2
    assert 'tests/test_a.py' in res['findings'][0] and 'worker exploded' in res['findings'][0]
    assert 'tests/test_b.py' in res['findings'][1] and 'timed out after 5s' in res['findings'][1]

    monkeypatch.undo()
    monkeypatch.setenv('HIVE_SUITE_WORKERS', '2')
    failing_repo = build_repo(tmp_path, {
        'tests/test_a.py': 'def test_a():\n    assert True\n',
        'tests/test_b.py': 'def test_b():\n    assert True\n',
    }, name='fail-real')
    commit(failing_repo, {'tests/test_b.py': 'def test_b():\n    assert 1 == 2\n'})
    fail_res = hive_suite.run_suite(str(failing_repo), 'main')
    assert fail_res['verdict'] == 'FAIL' and codes(fail_res['findings']) == {'SUITE_FAILED'}
    assert 'tests.test_b::test_b' in fail_res['findings'][0]

    commit(failing_repo, {'tests/test_b.py': 'def test_b(:\n'})
    syntax_res = hive_suite.run_suite(str(failing_repo), 'main')
    assert syntax_res['verdict'] == 'FAIL' and 'SUITE_FAILED' in codes(syntax_res['findings'])
    assert 'collect failed' in syntax_res['findings'][0]

    assert 'hive_suite_parallel.py' in hive_team_worktree.HIVE_SECURITY_FILES
    assert 'hive_suite_collect.py' in hive_team_worktree.HIVE_SECURITY_FILES
    for name, limit in (('hive_suite_collect.py', 250), ('hive_suite_parallel.py', 250),
                        ('hive_suite.py', 450), ('hive_team_worktree.py', 300)):
        raw = (SCRIPTS / name).read_bytes()
        raw.decode('ascii')
        assert b'\r' not in raw and len(raw.splitlines()) < limit
    for mod in ('hive_suite_collect.py', 'hive_suite_parallel.py'):
        tree = ast.parse((SCRIPTS / mod).read_text(encoding='ascii'))
        imports = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
        imports |= {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module}
        assert 'hive_suite' not in imports


def test_sc05_doctest_txt_falls_back_to_serial_with_warning(tmp_path, monkeypatch):
    '''SC-05 (R1): non-.py collected items (doctest .txt) fall back cleanly to serial and still execute.'''
    monkeypatch.setenv('HIVE_SUITE_WORKERS', '2')
    repo = build_repo(tmp_path, {
        'pytest.ini': '[pytest]\naddopts = --doctest-glob=*.txt\n',
        'tests/test_a.py': 'def test_a():\n    assert True\n',
        'tests/test_b.py': 'def test_b():\n    assert True\n',
        'tests/guide.txt': '>>> 1 + 1\n2\n',
    }, name='doctest-pass')
    commit(repo, {'README.md': '# ok\n'})
    res = hive_suite.run_suite(str(repo), 'main')
    assert res['verdict'] == 'PASS' and res['findings'] == []
    assert codes(res['warnings']) == {'PARALLEL_FALLBACK'}

    commit(repo, {'tests/guide.txt': '>>> 1 + 1\n999\n'})
    fail_res = hive_suite.run_suite(str(repo), 'main')
    assert fail_res['verdict'] == 'FAIL' and 'SUITE_FAILED' in codes(fail_res['findings'])


def test_sc06_base_addopts_quiet_falls_back_to_serial_and_passes(tmp_path, monkeypatch):
    '''SC-06 (R2): base addopts = -q drops collect verbosity below -1; falls back to serial and passes.'''
    monkeypatch.setenv('HIVE_SUITE_WORKERS', '2')
    repo = build_repo(tmp_path, {
        'pytest.ini': '[pytest]\naddopts = -q\n',
        'tests/test_a.py': 'def test_a():\n    assert True\n',
        'tests/test_b.py': 'def test_b():\n    assert True\n',
    }, name='addopts-q')
    commit(repo, {'README.md': '# ok\n'})
    res = hive_suite.run_suite(str(repo), 'main')
    assert (res['verdict'], res['findings'], codes(res['warnings'])) == ('PASS', [], {'PARALLEL_FALLBACK'})


def test_sc07_shared_deadline_and_coalesced_retry_bound_hung_shards(tmp_path, monkeypatch):
    '''SC-07 (R3): shared deadline caps parallel + retry phases; > workers failing shards coalesce to one retry.'''
    item = {'id': 'pytest', 'argv': ['{python}', '-m', 'pytest', 'tests', '-q'], 'junit': True, 'timeout': 2}
    files = ['tests/test_%d.py' % i for i in range(6)]
    nodeids = ['%s::test_x' % f for f in files]
    monkeypatch.setattr(hsp, 'collect_pytest_nodeids', lambda *a, **k: (list(nodeids), None, None))
    calls, lock = [], threading.Lock()

    def slow_exec(shard_item, root, env):
        targets = [arg for arg in shard_item['argv'] if arg.startswith('tests/')]
        with lock:
            calls.append((len(targets), shard_item['timeout']))
        time.sleep(min(float(shard_item['timeout']), 0.6))
        return {'error': 'timed out after %ds' % shard_item['timeout']}

    res = {'findings': [], 'warnings': []}
    t0 = time.monotonic()
    hsp.run_parallel_pytest(
        item, str(tmp_path), {}, (), res, workers=2, reverse=False, execute=slow_exec,
        judge=hive_suite.judge, line_fn=hive_suite.line, resolve_executable=lambda *a: 'py',
        nodeid_key=hive_suite.nodeid_key)
    elapsed = time.monotonic() - t0
    assert elapsed < 4.5 and codes(res['findings']) == {'SUITE_FAILED'}
    assert calls[-1][0] == 6

    short_item = dict(item, timeout=1)
    cutoff_calls = []

    def hang_exec(shard_item, root, env):
        cutoff_calls.append(shard_item['timeout'])
        time.sleep(1.1)
        return {'error': 'timed out after 1s'}

    res2 = {'findings': [], 'warnings': []}
    t1 = time.monotonic()
    hsp.run_parallel_pytest(
        short_item, str(tmp_path), {}, (), res2, workers=2, reverse=False, execute=hang_exec,
        judge=hive_suite.judge, line_fn=hive_suite.line, resolve_executable=lambda *a: 'py',
        nodeid_key=hive_suite.nodeid_key)
    assert (time.monotonic() - t1) < 3.5 and len(cutoff_calls) <= 3 and codes(res2['findings']) == {'SUITE_FAILED'}


def test_sc08_flag_prefix_and_root_escape_paths_rejected(tmp_path, monkeypatch):
    '''SC-08 (R4): flag-prefixed, absolute, parent-traversal and symlink-escape paths fail closed.'''
    root = tmp_path / 'ws'
    (root / 'tests').mkdir(parents=True)
    (root / '-bad.py').write_text('def test_x():\n    pass\n', encoding='ascii')
    (root / 'tests' / 'test_link.py').write_text('def test_x():\n    pass\n', encoding='ascii')
    outside = (tmp_path / 'outside.py').resolve()
    outside.write_text('def test_x():\n    pass\n', encoding='ascii')

    nodes, err = hsp.parse_collected_nodeids('-bad.py::test_x\n1 test collected in 0.01s\n', str(root))
    assert nodes is None and err and 'flag prefix' in err
    for bad_line in (str(outside) + '::test_x\n', '../outside.py::test_x\n'):
        b_nodes, b_err = hsp.parse_collected_nodeids(bad_line, str(root))
        assert b_nodes is None and b_err and 'escapes workspace root' in b_err

    real_resolve = Path.resolve

    def fake_resolve(self, strict=False):
        return outside if self.name == 'test_link.py' else real_resolve(self, strict=strict)

    monkeypatch.setattr(Path, 'resolve', fake_resolve)
    s_nodes, s_err = hsp.parse_collected_nodeids('tests/test_link.py::test_x\n', str(root))
    assert s_nodes is None and s_err and 'escapes workspace root' in s_err
    monkeypatch.undo()

    with pytest.raises(ValueError, match='unsafe test path'):
        hsp.plan_shards(['-bad.py::test_x', 'tests/test_ok.py::test_ok'], workers=2)
    with pytest.raises(ValueError, match='unsafe test path'):
        hsp.plan_shards(['../outside.py::test_x', 'tests/test_ok.py::test_ok'], workers=2)

    invoked = []
    item = {'id': 'pytest', 'argv': ['{python}', '-m', 'pytest', 'tests', '-q'], 'junit': True, 'timeout': 30}
    monkeypatch.setattr(hsp, 'collect_pytest_nodeids',
                        lambda *a, **k: (['-bad.py::test_x', 'tests/test_ok.py::test_ok'], None, None))
    res = {'findings': [], 'warnings': []}
    hsp.run_parallel_pytest(
        item, str(root), {}, (), res, workers=2, reverse=False,
        execute=lambda *a: invoked.append(a) or {'code': 0, 'tail': '', 'cases': []},
        judge=hive_suite.judge, line_fn=hive_suite.line, resolve_executable=lambda *a: 'py',
        nodeid_key=hive_suite.nodeid_key)
    assert invoked == [] and codes(res['findings']) == {'SUITE_FAILED'}


def test_sc09_worker_upper_cap_and_utf8_io_encoding(tmp_path, monkeypatch):
    '''SC-09 (R5+R6): HIVE_SUITE_WORKERS > MAX_WORKERS is SUITE_CONFIG_INVALID; shard_env sets UTF-8 stdio.'''
    repo = build_repo(tmp_path, {'tests/test_a.py': 'def test_a():\n    assert True\n'})
    monkeypatch.setenv('HIVE_SUITE_WORKERS', str(hsp.MAX_WORKERS + 1))
    res = hive_suite.run_suite(str(repo), 'main')
    assert res['verdict'] == 'FAIL' and codes(res['findings']) == {'SUITE_CONFIG_INVALID'}
    assert hsp.shard_env({}, str(tmp_path))['PYTHONIOENCODING'] == 'utf-8'

