'''Tests for Wave A6b: Measured Experimentation Engine (SC-01..SC-04).'''
from __future__ import annotations

import json
import os
import re
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import hive_eval
import hive_eval_cases
import hive_eval_experiment as exp

VERSION = '2.1.0 (Claude Code)'
TODAY = '2026-11-29'
NOW = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
POSIX_ERROR = re.compile(r'^.+:\d+:\d+: \[ERROR\] .+$', re.MULTILINE)
OPEN_LINE = re.compile(r'^- \[EXP-1\|OPEN\|sha256:[0-9a-f]{12}\] 2026-11-29 \| Lean prompt cuts cost$', re.MULTILINE)
LEGACY_KEYS = {'verdict', 'exit_code', 'mode', 'model', 'cases', 'total', 'passed', 'pass_rate', 'rollback_rate',
               'duration_sec', 'abort_reason', 'sandbox', 'sandbox_cleaned', 'telemetry_db'}
CASE_KEYS = {'id', 'name', 'passed', 'detail', 'duration_sec'}
COSTS = {'baseline': [1.0, 1.1, 1.2], 'candidate': [0.5, 0.55, 0.6]}
HIT = 'src/cache.py:42 evict_entry drops the lock before the write.'
RUBRIC = {'defects': [{'id': 'D1', 'file': 'src/cache.py', 'symbol': 'evict_entry', 'line_range': [40, 44],
                       'phrases': ['stale entry survives eviction']}],
          'decoys': [{'id': 'X1', 'file': 'src/util.py', 'line_range': [10, 12], 'phrases': ['util helper is unsafe']}]}


def build(tmp_path, rubric=None, **changes):
    root, lab = tmp_path / 'hive', tmp_path / 'lab'
    root.mkdir()
    (lab / 'frozen').mkdir(parents=True)
    (lab / 'frozen' / 'change.diff').write_bytes(b'--- a/src/cache.py\n+++ b/src/cache.py\n')
    (lab / 'frozen' / 'brief.md').write_bytes(b'Review change.diff for defects.\n')
    (lab / 'rubric.json').write_bytes(json.dumps(rubric or RUBRIC).encode('ascii'))
    spec = {'id': 'EXP-1', 'hypothesis': 'Lean prompt cuts cost', 'unit': 'review session', 'repeats': 3,
            'arms': {'baseline': {'model': 'sonnet'}, 'candidate': {'model': 'sonnet', 'preamble': 'Be terse.'}},
            'cases': [{'id': 'C1', 'brief': 'frozen/brief.md'}], 'artifacts': ['frozen/change.diff'],
            'rubric_path': 'rubric.json', 'rule': 'range_separation_v1',
            'primary': {'metric': 'total_cost_usd', 'direction': 'lower', 'min_ratio': 0.8, 'min_delta': 0.1},
            'guards': [{'metric': 'recall', 'direction': 'higher', 'margin': 0},
                       {'metric': 'false_positives', 'direction': 'lower', 'margin': 0}]}
    spec.update(changes)
    path = lab / 'spec.json'
    path.write_bytes(json.dumps(spec).encode('ascii'))
    return root, path


def make_runner(costs, seen=None, fail=None):
    calls = []

    def runner(arm_name, arm, brief, workspace):
        index = calls.count(arm_name)
        calls.append(arm_name)
        files = sorted(p.relative_to(workspace).as_posix() for p in Path(workspace).rglob('*') if p.is_file())
        if seen is not None:
            seen.append((workspace, files, brief, dict(arm)))
        if fail == 'raises':
            raise RuntimeError('runner crashed')
        if fail == 'exit':
            return {'exit_code': 3}
        return {'exit_code': 0, 'reply': HIT, 'total_cost_usd': costs[arm_name][index], 'num_turns': 2,
                'usage': {'input_tokens': 100, 'output_tokens': 10}, 'duration_sec': 1.5}
    return runner, calls


def golden(meta):
    def runner(case, workdir, model, env, timeout):
        hive_eval_cases.write_files(workdir, case['golden'])
        return dict({'exit_code': 0}, **meta)
    return runner


def ledger_file(root):
    return root / '.agents' / 'knowledge' / 'EXPERIMENTS.md'


def write_ledger(root, *lines):
    path = ledger_file(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(('# ledger\n\n' + ''.join(line + '\n' for line in lines)).encode('ascii'))
    return path


def entry(status, when):
    return '- [EXP-9|%s|sha256:%s] %s | note' % (status, 'a' * 12, when.strftime('%Y-%m-%d'))


def registered(tmp_path, **changes):
    root, spec_path = build(tmp_path, claude_version=VERSION, **changes)
    exp.register_experiment(str(spec_path), str(root), today=TODAY)
    return root, spec_path


def verdict_of(direction, base, cand, extra=None, guards=(), guard_values=None):
    metric = 'total_cost_usd' if direction == 'lower' else 'recall'
    spec = {'primary': dict({'metric': metric, 'direction': direction}, **(extra or {})), 'guards': list(guards)}
    values = guard_values or {}

    def samples(arm, series):
        rows = []
        for index, value in enumerate(series):
            row = {metric: value}
            row.update({key: pair[arm][index] for key, pair in values.items()})
            rows.append(row)
        return rows
    return exp.evaluate_range_separation(spec, samples(0, base), samples(1, cand))


@pytest.fixture
def quiet_audit(monkeypatch):
    monkeypatch.setattr(hive_eval.hive_doctor, 'run_doctor',
                        lambda root, home: {'verdict': 'PASS', 'score': 1.0, 'findings': []})
    monkeypatch.setattr(hive_eval.cases, 'ssot_drift', lambda home: [])
    monkeypatch.setattr(hive_eval.cases, 'audit_prompts', lambda home: {
        'total_lines': 0, 'over_budget': [], 'fossil_markers': [], 'gated_duplicates': []})
    monkeypatch.setattr(hive_eval.cases, 'probe_claude_version',
                        lambda: {'available': True, 'version': VERSION, 'error': None})


def test_sc01_register_run_close_promote_with_lesson(tmp_path, capsys):
    '''SC-01: register pins the version and appends OPEN; ABABAB run in rubric-free sandboxes; close PROMOTEs.'''
    root, spec_path = build(tmp_path)
    reg = exp.register_experiment(str(spec_path), str(root), version_probe=lambda: VERSION, today=TODAY)
    raw = ledger_file(root).read_bytes()
    pinned = json.loads(spec_path.read_text(encoding='ascii'))
    assert OPEN_LINE.search(raw.decode('ascii')) and raw.isascii() and b'\r' not in raw
    assert pinned['claude_version'] == VERSION and reg['sha256'] == exp.compute_spec_hash(pinned, str(spec_path))
    seen = []
    runner, calls = make_runner(COSTS, seen=seen)
    report = exp.run_experiment(str(spec_path), str(root), runner=runner, version_probe=lambda: VERSION)
    assert calls == ['baseline', 'candidate'] * 3 and report['schedule'] == calls
    assert all(files == ['frozen/brief.md', 'frozen/change.diff'] for _, files, _, _ in seen)
    assert all(brief.startswith('Review change.diff') for _, _, brief, _ in seen)
    assert not any(os.path.exists(workspace) for workspace, _, _, _ in seen)
    assert report['verdict'] == 'PROMOTE' and report['evaluation']['primary']['candidate'] == [0.5, 0.6]
    sample = report['samples']['candidate'][0]
    assert (sample['recall'], sample['false_positives'], sample['num_turns'], sample['duration_sec']) == (1, 0, 2, 1.5)
    assert sample['usage'] == {'input_tokens': 100, 'output_tokens': 10} and sample['total_cost_usd'] == 0.5
    results = root / '.scratchpad' / 'experiments' / 'EXP-1_results.json'
    assert json.loads(results.read_text(encoding='ascii'))['verdict'] == 'PROMOTE'
    assert ledger_file(root).read_bytes() == raw
    code = hive_eval.main(['experiment', 'evaluate', '--spec', str(spec_path), '--root', str(root),
                           '--results', str(results), '--json'])
    assert code == 0 and json.loads(capsys.readouterr().out)['verdict'] == 'PROMOTE'
    closed = exp.close_experiment(str(spec_path), str(results), 'Lean prompts cut review cost', str(root),
                                  promote_lesson=True, lesson_topic='lean-review', today=TODAY)
    lines = ledger_file(root).read_text(encoding='ascii').splitlines()
    assert closed['verdict'] == 'PROMOTE' and closed['live_lesson']['action'] == 'ADDED'
    assert lines[-1].startswith('- [EXP-1|PROMOTE|sha256:%s] 2026-11-29 | ' % reg['sha256'][:12])
    assert lines[-1].endswith('lesson: Lean prompts cut review cost')
    assert sum(1 for line in lines if line.startswith('- [EXP-1|')) == 2
    live = (root / '.agents' / 'knowledge' / 'LIVE_MEMORY.md').read_text(encoding='ascii')
    assert live.count('Lean prompts cut review cost') == 1
    assert exp.check_experiment_freshness(str(root), now=NOW) == []


@pytest.mark.parametrize('direction, base, cand, extra', [
    ('lower', [1.0, 1.1, 1.2], [0.5, 0.55, 0.6], {'min_ratio': 0.8, 'min_delta': 0.1}),
    ('higher', [1, 2, 2], [4, 5, 5], {'min_ratio': 1.5, 'min_delta': 1}),
    ('lower', [1.0, 1.1], [0.5, 0.6], {})])
def test_sc01_range_separation_promotes(direction, base, cand, extra):
    '''SC-01: primary separation past min_ratio/min_delta with passing guards is PROMOTE in both directions.'''
    assert verdict_of(direction, base, cand, extra)['verdict'] == 'PROMOTE'


def test_sc01_benchmark_repeats_aggregates_cost_and_turns(capsys):
    '''SC-01: benchmark --repeats 3 aggregates repeat_runs with JSON cost, turns and duration spread.'''
    meta = {'total_cost_usd': 0.25, 'num_turns': 4, 'usage': {'input_tokens': 7}}
    report = hive_eval.run_benchmark('live', case_spec='EV-01', runner=golden(meta), repeats=3)
    assert report['verdict'] == 'PASS' and report['repeats'] == 3 and len(report['repeat_runs']) == 3
    assert report['total_cost_usd'] == 0.75 and report['num_turns'] == 12 and report['total'] == 3
    assert report['pass_rate'] == 1.0 and report['sandbox_cleaned'] is True
    assert report['duration_sec_min'] <= report['duration_sec'] <= report['duration_sec_max']
    assert all(run['cases'][0]['usage'] == {'input_tokens': 7} for run in report['repeat_runs'])
    assert hive_eval.main(['benchmark', '--cases', 'EV-01', '--repeats', '2', '--json']) == 0
    assert json.loads(capsys.readouterr().out)['repeats'] == 2


def test_sc01_claude_runner_requests_json_and_parses_cost(monkeypatch, tmp_path):
    '''SC-01: claude_runner passes --output-format json and returns total_cost_usd, num_turns and usage.'''
    seen = {}
    payload = {'result': 'ok', 'total_cost_usd': 0.12, 'num_turns': 3, 'usage': {'input_tokens': 5}}

    def fake_run(argv, **kwargs):
        seen['argv'] = argv
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(payload), stderr='')
    monkeypatch.setattr(hive_eval.shutil, 'which', lambda name: 'claude')
    monkeypatch.setattr(hive_eval.subprocess, 'run', fake_run)
    result = hive_eval.claude_runner({'prompt': 'p'}, str(tmp_path), 'sonnet', {}, 5)
    assert result == {'exit_code': 0, 'total_cost_usd': 0.12, 'num_turns': 3, 'usage': {'input_tokens': 5}}
    assert seen['argv'][seen['argv'].index('--output-format') + 1] == 'json'


def test_sc01_sc02_weekly_audit_fresh_or_absent_ledger_is_healthy(tmp_path, quiet_audit):
    '''SC-01: a fresh EXPERIMENTS.md audits NO_OP_HEALTHY. SC-02: an absent ledger adds zero EXPERIMENT_DUE.'''
    root = tmp_path / 'hive'
    root.mkdir()
    report = hive_eval.weekly_audit(str(root), str(tmp_path), str(tmp_path / 'e.db'))
    assert report['verdict'] == 'NO_OP_HEALTHY' and report['exit_code'] == 0 and report['experiment_due'] == []
    assert exp.check_experiment_freshness(str(root)) == [] and not ledger_file(root).exists()
    now = datetime.now(timezone.utc)
    write_ledger(root, entry('OPEN', now), entry('PROMOTE', now - timedelta(days=13)))
    report = hive_eval.weekly_audit(str(root), str(tmp_path), str(tmp_path / 'e.db'))
    assert report['verdict'] == 'NO_OP_HEALTHY' and report['experiment_due'] == [] and report['findings'] == []


@pytest.mark.parametrize('direction, base, cand, extra', [
    ('lower', [1.0, 1.1, 1.2], [0.9, 1.05, 1.3], {}),
    ('lower', [1.0, 1.1, 1.2], [0.85, 0.9, 0.95], {'min_ratio': 0.8}),
    ('lower', [1.0, 1.1, 1.2], [0.85, 0.9, 0.95], {'min_delta': 0.1}),
    ('higher', [1, 2, 2], [3, 3, 4], {'min_ratio': 2.0}),
    ('higher', [1, 2, 2], [2, 3, 3], {})])
def test_sc02_overlap_or_small_separation_is_inconclusive(direction, base, cand, extra):
    '''SC-02: overlapping ranges or separation below min_ratio/min_delta are INCONCLUSIVE, never PROMOTE.'''
    assert verdict_of(direction, base, cand, extra)['verdict'] == 'INCONCLUSIVE'


def test_sc02_benchmark_default_repeats_keeps_legacy_structure():
    '''SC-02: repeats=1 keeps the exact legacy keys; only valid runner meta joins the case record.'''
    for report in (hive_eval.run_benchmark('dry-run', case_spec='EV-01'),
                   hive_eval.run_benchmark('live', case_spec='EV-01', runner=golden({}))):
        assert set(report) == LEGACY_KEYS and set(report['cases'][0]) == CASE_KEYS and report['verdict'] == 'PASS'
    report = hive_eval.run_benchmark('live', case_spec='EV-01', runner=golden({'total_cost_usd': 0.1, 'num_turns': True}))
    assert set(report) == LEGACY_KEYS and set(report['cases'][0]) == CASE_KEYS | {'total_cost_usd'}


@pytest.mark.parametrize('target', ['spec', 'rubric', 'artifact', 'brief'])
def test_sc03_tampering_fails_closed_on_run_and_close(tmp_path, capsys, target):
    '''SC-03: editing the spec, rubric, frozen diff or brief after registration is SPEC_TAMPERED exit 2.'''
    root, spec_path = registered(tmp_path)
    runner, calls = make_runner(COSTS)
    results = exp.run_experiment(str(spec_path), str(root), runner=runner, version_probe=lambda: VERSION)
    lab = spec_path.parent
    if target == 'spec':
        spec = json.loads(spec_path.read_text(encoding='ascii'))
        spec['hypothesis'] = 'Rewritten after the fact'
        spec_path.write_bytes(json.dumps(spec).encode('ascii'))
    else:
        path = {'rubric': lab / 'rubric.json', 'artifact': lab / 'frozen' / 'change.diff',
                'brief': lab / 'frozen' / 'brief.md'}[target]
        path.write_bytes(path.read_bytes() + b' ')
    before = ledger_file(root).read_bytes()
    with pytest.raises(exp.ExperimentError, match='SPEC_TAMPERED'):
        exp.run_experiment(str(spec_path), str(root), runner=runner, version_probe=lambda: VERSION)
    for action in ('run', 'close', 'evaluate'):
        code = hive_eval.main(['experiment', action, '--spec', str(spec_path), '--root', str(root),
                               '--results', results['results_path'], '--lesson', 'x'])
        err = capsys.readouterr().err
        assert code == 2 and POSIX_ERROR.search(err) and 'SPEC_TAMPERED' in err and 'Traceback' not in err
    assert ledger_file(root).read_bytes() == before and len(calls) == 6


@pytest.mark.parametrize('versions, expected_calls', [
    ([VERSION, VERSION, VERSION, '9.9.9'], ['baseline', 'candidate', 'baseline']), (['9.9.9'], [])])
def test_sc03_version_drift_aborts_without_touching_ledger(tmp_path, versions, expected_calls):
    '''SC-03: a CLI version change before or during the ABABAB schedule aborts with VERSION_DRIFT.'''
    root, spec_path = registered(tmp_path)
    before, seen, probe = ledger_file(root).read_bytes(), [], iter(versions)
    runner, calls = make_runner(COSTS, seen=seen)
    with pytest.raises(exp.ExperimentError, match='VERSION_DRIFT'):
        exp.run_experiment(str(spec_path), str(root), runner=runner, version_probe=lambda: next(probe))
    assert calls == expected_calls and ledger_file(root).read_bytes() == before
    assert not (root / '.scratchpad' / 'experiments' / 'EXP-1_results.json').exists()
    assert not any(os.path.exists(item[0]) for item in seen)


@pytest.mark.parametrize('direction, base, cand, guard_values, guards', [
    ('lower', [1.0, 1.1, 1.2], [0.5, 0.55, 0.6], {'recall': ([1, 1, 1], [0, 1, 1])},
     [{'metric': 'recall', 'direction': 'higher', 'margin': 0}]),
    ('lower', [1.0, 1.1, 1.2], [0.5, 0.55, 0.6], {'false_positives': ([0, 0, 1], [0, 0, 2])},
     [{'metric': 'false_positives', 'direction': 'lower', 'margin': 0}]),
    ('lower', [1.0, 1.1, 1.2], [1.3, 1.4, 1.5], {}, []),
    ('higher', [4, 5, 5], [1, 2, 2], {}, [])])
def test_sc03_guard_failure_or_opposite_separation_discards(direction, base, cand, guard_values, guards):
    '''SC-03: a failing guard DISCARDs even when cost separates; opposite primary separation DISCARDs.'''
    result = verdict_of(direction, base, cand, {'min_ratio': 0.9}, guards, guard_values)
    assert result['verdict'] == 'DISCARD'
    if guards:
        assert result['reason'] == 'guard failed: ' + guards[0]['metric'] and not result['guards'][0]['passed']
    loose = [dict(item, margin=1) for item in guards]
    if guards:
        assert verdict_of(direction, base, cand, {'min_ratio': 0.9}, loose, guard_values)['verdict'] == 'PROMOTE'


def test_sc03_stale_or_open_only_ledger_is_experiment_due(tmp_path, quiet_audit):
    '''SC-03: no closed entry within 14 days emits EXPERIMENT_DUE and weekly-audit ACTION_REQUIRED exit 1.'''
    root = tmp_path / 'hive'
    root.mkdir()
    write_ledger(root, entry('OPEN', NOW))
    findings = exp.check_experiment_freshness(str(root), now=NOW)
    assert len(findings) == 1 and re.match(r'^.+:1:1: \[EXPERIMENT_DUE\] no closed experiment', findings[0])
    write_ledger(root, entry('DISCARD', NOW - timedelta(days=14)), entry('INCONCLUSIVE', NOW - timedelta(days=20)))
    findings = exp.check_experiment_freshness(str(root), now=NOW)
    assert len(findings) == 1 and 'latest closed: 14 days old' in findings[0]
    write_ledger(root, entry('DISCARD', NOW - timedelta(days=13)))
    assert exp.check_experiment_freshness(str(root), now=NOW) == []
    write_ledger(root, entry('PROMOTE', datetime.now(timezone.utc) - timedelta(days=30)))
    report = hive_eval.weekly_audit(str(root), str(tmp_path), str(tmp_path / 'e.db'))
    assert report['verdict'] == 'ACTION_REQUIRED' and report['exit_code'] == 1
    assert len(report['experiment_due']) == 1 and set(report['experiment_due']) <= set(report['findings'])


def test_sc04_duplicate_registration_fails_cleanly(tmp_path, capsys):
    '''SC-04: registering an existing ID raises DUPLICATE_EXPERIMENT and never duplicates the ledger line.'''
    root, spec_path = registered(tmp_path)
    before = ledger_file(root).read_bytes()
    with pytest.raises(exp.ExperimentError, match='DUPLICATE_EXPERIMENT'):
        exp.register_experiment(str(spec_path), str(root), today=TODAY)
    code = hive_eval.main(['experiment', 'register', '--spec', str(spec_path), '--root', str(root)])
    err = capsys.readouterr().err
    assert code == 2 and POSIX_ERROR.search(err) and 'DUPLICATE_EXPERIMENT' in err
    assert ledger_file(root).read_bytes() == before and before.count(b'[EXP-1|') == 1


@pytest.mark.parametrize('kind', ['json', 'rubric_missing', 'artifact_missing', 'repeats_zero', 'repeats_text',
                                  'single_word_phrase', 'rubric_leak', 'bad_rule'])
def test_sc04_invalid_specs_exit_2_with_posix_error(tmp_path, capsys, kind):
    '''SC-04: malformed JSON, missing files, invalid repeats or rubric exit 2 with a POSIX ERROR, no ledger.'''
    word = {'defects': [dict(RUBRIC['defects'][0], phrases=['eviction'])], 'decoys': []}
    changes = {'repeats_zero': {'repeats': 0}, 'repeats_text': {'repeats': 'three'}, 'bad_rule': {'rule': 't_test'},
               'rubric_leak': {'artifacts': ['frozen/change.diff', 'rubric.json']}}.get(kind, {})
    root, spec_path = build(tmp_path, rubric=word if kind == 'single_word_phrase' else None, **changes)
    lab = spec_path.parent
    if kind == 'json':
        spec_path.write_bytes(b'{"id": "EXP-1",')
    if kind in ('rubric_missing', 'artifact_missing'):
        (lab / ('rubric.json' if kind == 'rubric_missing' else 'frozen/change.diff')).unlink()
    code = hive_eval.main(['experiment', 'register', '--spec', str(spec_path), '--root', str(root)])
    err = capsys.readouterr().err
    assert code == 2 and POSIX_ERROR.search(err) and 'Traceback' not in err and not ledger_file(root).exists()


@pytest.mark.parametrize('value', ['0', '-1', 'x', '1.5'])
def test_sc04_benchmark_invalid_repeats_exit_2(capsys, value):
    '''SC-04: benchmark --repeats outside the positive integers exits 2 with a POSIX ERROR.'''
    assert hive_eval.main(['benchmark', '--repeats', value]) == 2
    err = capsys.readouterr().err
    assert POSIX_ERROR.search(err) and '--repeats must be a positive integer' in err
    with pytest.raises(ValueError):
        hive_eval.run_benchmark(repeats=True)


def test_sc04_insufficient_samples_fail_closed(tmp_path):
    '''SC-04: unequal or single samples raise INSUFFICIENT_SAMPLES; repeats=1 never starts a runner.'''
    for base, cand in (([1.0], [0.5]), ([1.0, 1.1], [0.5])):
        with pytest.raises(exp.ExperimentError, match='INSUFFICIENT_SAMPLES'):
            verdict_of('lower', base, cand)
    root, spec_path = registered(tmp_path, repeats=1)
    runner, calls = make_runner(COSTS)
    with pytest.raises(exp.ExperimentError, match='INSUFFICIENT_SAMPLES'):
        exp.run_experiment(str(spec_path), str(root), runner=runner, version_probe=lambda: VERSION)
    assert calls == []


@pytest.mark.parametrize('fail', ['raises', 'exit'])
def test_sc04_failing_runner_cleans_sandbox_and_keeps_entry_open(tmp_path, fail):
    '''SC-04: a raising or failing runner aborts, removes its sandbox and leaves the ledger OPEN and intact.'''
    root, spec_path = registered(tmp_path)
    before, seen = ledger_file(root).read_bytes(), []
    runner, _ = make_runner(COSTS, seen=seen, fail=fail)
    with pytest.raises(exp.ExperimentError, match='RUNNER_FAILED'):
        exp.run_experiment(str(spec_path), str(root), runner=runner, version_probe=lambda: VERSION)
    assert len(seen) == 1 and not os.path.exists(seen[0][0])
    assert ledger_file(root).read_bytes() == before
    assert [item['status'] for item in exp.read_ledger(str(root))] == ['OPEN']
    assert not (root / '.scratchpad' / 'experiments' / 'EXP-1_results.json').exists()
    good, _ = make_runner(COSTS)
    assert exp.run_experiment(str(spec_path), str(root), runner=good, version_probe=lambda: VERSION)['verdict'] == 'PROMOTE'


ES_REPLY = 'src/cache.py evict_entry fall\u00f3 en l\u00ednea 42; la funci\u00f3n tambi\u00e9n est\u00e1 rota \u00f1.'
V2_RUBRIC = {'defects': [dict(RUBRIC['defects'][0], case='C1')], 'decoys': [dict(RUBRIC['decoys'][0], case='C1')]}


def es_runner(session=None, fail_after=None):
    calls = []

    def runner(arm_name, arm, brief, workspace):
        if fail_after is not None and len(calls) >= fail_after:
            raise RuntimeError('boom')
        calls.append(arm_name)
        base = {'exit_code': 0, 'reply': ES_REPLY, 'total_cost_usd': 1.0 if arm_name == 'baseline' else 0.5,
                'num_turns': 2, 'duration_sec': 1.0}
        return dict(base, session_id=session) if session else base
    return runner


def replies_root(root):
    return root / '.scratchpad' / 'experiments' / 'EXP-1_replies'


def probe_for(versions=()):
    seq = iter(versions)
    return lambda: next(seq, VERSION)


@pytest.mark.parametrize('scorer, valid', [('anchor_v1', True), ('anchor_v2', True), ('anchor_v3', False), ('', False),
                                           (7, False), (['anchor_v2'], False)])
def test_sc03_scorer_validation_fails_closed_and_is_hashed(tmp_path, scorer, valid):
    '''SC-03: unknown scorers raise SPEC_INVALID; valid scorers load and change the pinned spec hash.'''
    _, spec_path = build(tmp_path, scorer=scorer)
    if not valid:
        with pytest.raises(exp.ExperimentError, match='SPEC_INVALID'):
            exp.load_spec(str(spec_path))
        return
    spec = exp.load_spec(str(spec_path))
    assert exp.compute_spec_hash(spec, str(spec_path)) != exp.compute_spec_hash(
        {key: value for key, value in spec.items() if key != 'scorer'}, str(spec_path))


@pytest.mark.parametrize('group', ['defects', 'decoys'])
@pytest.mark.parametrize('case', ['NOPE', 5, ''])
def test_sc03_unknown_or_malformed_rubric_case_is_rubric_invalid(tmp_path, group, case):
    '''SC-03: a rubric item naming a case absent from the spec, or a malformed case, fails closed.'''
    rubric = {'defects': [dict(RUBRIC['defects'][0])], 'decoys': [dict(RUBRIC['decoys'][0])]}
    rubric[group][0]['case'] = case
    root, spec_path = build(tmp_path, rubric=rubric, claude_version=VERSION)
    with pytest.raises(exp.ExperimentError, match='RUBRIC_INVALID'):
        exp.load_spec(str(spec_path))
    with pytest.raises(exp.ExperimentError, match='RUBRIC_INVALID'):
        exp.register_experiment(str(spec_path), str(root), today=TODAY)


def test_sc01_utf8_replies_persist_and_promote_with_metadata(tmp_path):
    '''SC-01: accented replies round-trip UTF-8; replies_dir, reply_file, reply_chars and session_id are recorded.'''
    root, spec_path = registered(tmp_path, scorer='anchor_v2', rubric=V2_RUBRIC)
    report = exp.run_experiment(str(spec_path), str(root), runner=es_runner('sess-9'), version_probe=probe_for())
    final = Path(report['replies_dir'])
    assert final.is_dir() and final.parent == replies_root(root) and not Path(str(final) + '.partial').exists()
    cases = [item for arm in ('baseline', 'candidate') for sample in report['samples'][arm] for item in sample['cases']]
    assert len(cases) == 6 and len({item['reply_file'] for item in cases}) == 6
    for item in cases:
        assert (final / item['reply_file']).read_bytes().decode('utf-8') == ES_REPLY
        assert item['reply_chars'] == len(ES_REPLY) and item['session_id'] == 'sess-9'
    assert sorted(p.name for p in final.iterdir()) == sorted(
        '%s_rep%d_C1.md' % (arm, rep) for arm in ('baseline', 'candidate') for rep in (1, 2, 3))
    assert cases[0]['recall'] == 1 and cases[0]['false_positives'] == 0
    assert json.loads(Path(report['results_path']).read_bytes().decode('ascii'))['replies_dir'] == report['replies_dir']


def test_sc02_no_session_id_and_default_scorer_stay_legacy(tmp_path):
    '''SC-02: runners without session_id record none; a spec without scorer scores identically to anchor_v1.'''
    root, spec_path = registered(tmp_path)
    report = exp.run_experiment(str(spec_path), str(root), runner=make_runner(COSTS)[0], version_probe=probe_for())
    record = report['samples']['baseline'][0]['cases'][0]
    assert 'session_id' not in record and record['recall'] == 1
    assert record['reply_chars'] == len(HIT) and (Path(report['replies_dir']) / record['reply_file']).read_text() == HIT


def test_sc03_attempt_dirs_never_collide(tmp_path, monkeypatch):
    '''SC-03: identical timestamps and pre-existing final or .partial dirs allocate a disambiguated fresh stamp.'''
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 29, 12, 0, 0, 7, tzinfo=tz)
    monkeypatch.setattr(exp, 'datetime', Frozen)
    first, second = (exp.make_attempt_dir(str(tmp_path), 'EXP-1') for _ in range(2))
    os.replace(second[1], second[0])
    third = exp.make_attempt_dir(str(tmp_path), 'EXP-1')
    assert [os.path.basename(item[1]) for item in (first, second, third)] == [
        '20261129T120000000007Z.partial', '20261129T120000000007Z-1.partial', '20261129T120000000007Z-2.partial']
    assert all(os.path.isdir(item[1]) for item in (first, third)) and os.path.isdir(second[0])


@pytest.mark.parametrize('mode', ['runner', 'drift'])
def test_sc04_abort_keeps_partial_and_retry_is_collision_free(tmp_path, mode):
    '''SC-04: an aborted run leaves its .partial untouched; the retry promotes a fresh stamp without mixing files.'''
    root, spec_path = registered(tmp_path, scorer='anchor_v2')
    before = ledger_file(root).read_bytes()
    runner = es_runner(fail_after=2) if mode == 'runner' else es_runner()
    probe = probe_for() if mode == 'runner' else probe_for([VERSION, 'other'])
    with pytest.raises(exp.ExperimentError, match='RUNNER_FAILED' if mode == 'runner' else 'VERSION_DRIFT'):
        exp.run_experiment(str(spec_path), str(root), runner=runner, version_probe=probe)
    partials = list(replies_root(root).iterdir())
    assert len(partials) == 1 and partials[0].name.endswith('.partial')
    kept = {p.name: p.read_bytes() for p in partials[0].iterdir()}
    assert sorted(kept) == (['baseline_rep1_C1.md', 'candidate_rep1_C1.md'] if mode == 'runner' else ['baseline_rep1_C1.md'])
    assert all(data.decode('utf-8') == ES_REPLY for data in kept.values())
    assert ledger_file(root).read_bytes() == before
    assert not (replies_root(root).parent / 'EXP-1_results.json').exists()
    report = exp.run_experiment(str(spec_path), str(root), runner=es_runner(), version_probe=probe_for())
    assert Path(report['replies_dir']) != partials[0] and len(list(replies_root(root).iterdir())) == 2 and len(list(Path(report['replies_dir']).iterdir())) == 6
    assert {p.name: p.read_bytes() for p in partials[0].iterdir()} == kept


def test_sc01_default_runner_captures_session_id(monkeypatch, tmp_path):
    '''SC-01: default_runner returns the reply plus a non-empty session_id and omits it otherwise.'''
    stdout = json.dumps({'result': 'ok', 'session_id': 'abc-1', 'num_turns': 2})
    monkeypatch.setattr(exp.hive_team, 'build_peer_prompt', lambda *args: 'p')
    monkeypatch.setattr(exp.hive_team, 'build_claude_argv', lambda *args: ['claude'])
    monkeypatch.setattr(exp.hive_team, 'peer_env', lambda *args: {})
    monkeypatch.setattr(exp.hive_team, 'default_runner', lambda *args: (0, stdout, ''))
    result = exp.default_runner('baseline', {}, 'brief', str(tmp_path))
    assert result['reply'] == 'ok' and result['session_id'] == 'abc-1' and result['num_turns'] == 2

