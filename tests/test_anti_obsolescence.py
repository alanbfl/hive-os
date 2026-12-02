'''Tests for Task 17.1: Sprint 23 Anti-Obsolescence Engine (SC-01..SC-04).'''
from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import pytest

import hive_doctor
import hive_eval
import hive_eval_cases
import hive_sterilization
import hive_team_worktree
import index_builder
import telemetry_db

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
LIVE_SCRIPTS = hive_team_worktree.primary_root(SCRIPTS_DIR)
LIVE_ROOT = LIVE_SCRIPTS.parent
LIVE_DB = LIVE_ROOT / '.scratchpad' / 'hive_telemetry.db'
SKILL_SCRIPTS_DIR = Path.home() / '.gemini' / 'config' / 'skills' / 'l1-order-compiler' / 'scripts'
TELEMETRY, RETRO, EVAL = (SCRIPTS_DIR / name for name in ('telemetry_db.py', 'hive_retro.py', 'hive_eval.py'))
LIVE_EVAL = LIVE_SCRIPTS / 'hive_eval.py'
POSIX_ERROR = re.compile(r'^.+:\d+:\d+: \[ERROR\] .+$', re.MULTILINE)
SUMMARY_KEYS = {'total_runs', 'pass_count', 'fail_count', 'success_rate', 'disclaimer_violations',
                'recovery_count', 'diff_count', 'corrupt_diffs'}
REAL = ('Omada', 'HAOS', 'DespiecePRO', 'Baseline', 'crypto')
SYNTHETIC = ('tmpab12cd34', 'pytest-of-alanb')
RUNS = [('r%d' % index, '2026-11-2%dT10:00:00' % index, name, 't', 2, 'opus', 1.0 + index, 0, status, 0)
        for index, (name, status) in enumerate(zip(REAL + SYNTHETIC, (
            'PASS', 'FAIL_EXIT_CODE', 'PASS', 'PASS', 'REJECTED_DISCLAIMER', 'REJECTED_DISCLAIMER',
            'FAIL_EXIT_CODE'), strict=True))]
CARD = {'pass_rate': 0.8, 'rollback_rate': 0.2, 'duration_sec': 100.0, 'prompt_lines': 300}


def run(script, *args):
    return subprocess.run([sys.executable, str(script)] + [str(arg) for arg in args], capture_output=True,
                          text=True, timeout=600)


def live_run_count():
    uri = 'file:' + LIVE_DB.resolve().as_posix() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        return conn.execute('SELECT COUNT(*) FROM runs').fetchone()[0]


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@pytest.fixture
def seeded(tmp_path):
    '''A telemetry DB holding the five real subprojects plus tmp* and pytest-* synthetic runs with dependents.'''
    path = tmp_path / 'telemetry.db'
    with closing(sqlite3.connect(str(path))) as conn:
        conn.executescript(telemetry_db.SCHEMA_SQL)
        conn.executemany('INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)', RUNS)
        conn.executemany('INSERT INTO disclaimers (run_id, phrase, context_snippet) VALUES (?, ?, ?)',
                         [('r4', 'not run', 'a'), ('r5', 'not run', 'b'), ('r5', 'not run', 'c')])
        conn.executemany('INSERT INTO test_failures (run_id, file, line, col, error_type, message) '
                         'VALUES (?, ?, ?, ?, ?, ?)', [('r1', 'a.py', 1, 1, 'ValueError', 'bad 1'),
                                                       ('r6', 'b.py', 2, 1, 'ValueError', 'bad 2')])
        conn.commit()
    (tmp_path / 'hive').mkdir()
    return path


def rows(path, sql):
    with closing(sqlite3.connect(str(path))) as conn:
        return conn.execute(sql).fetchall()


def card(tmp_path, name, **changes):
    path = tmp_path / (name + '.json')
    path.write_text(json.dumps(dict(CARD, **changes)), encoding='ascii')
    return path


def fake_home(root, tier3='opus', claude_lines=20):
    hive_eval_cases.write_files(str(root), hive_eval_cases.roster_home(tier3, claude_lines))
    return root


def golden_runner(case, workdir, model, env, timeout):
    hive_eval_cases.write_files(workdir, case['golden'])
    return {'exit_code': 0}


@pytest.mark.parametrize('name,expected', [('tmpab12cd34', True), ('tmpdx_0fazx', True), ('pytest-of-alanb', True),
                                           ('pytest-', True), ('tmp12', False), ('Omada', False), ('HAOS', False),
                                           ('DespiecePRO', False), ('Baseline', False), ('crypto', False),
                                           ('tmpABCDEFGH', False), (None, False)])
def test_sc01_synthetic_predicate(name, expected):
    '''SC-01: tmp + 6 or more [a-z0-9_] and pytest- prefixes are synthetic; real subprojects never are.'''
    assert telemetry_db.is_synthetic_subproject(name) is expected


def test_sc01_purge_apply_backs_up_and_removes_only_synthetic(seeded):
    '''SC-01: --apply writes a timestamped backup, then deletes synthetic runs and their dependents only.'''
    proc = run(TELEMETRY, '--db', seeded, 'purge-synthetic', '--apply', '--format', 'json')
    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout)
    assert result['mode'] == result['status'] == 'applied'
    assert result['deleted'] == {'runs': 2, 'disclaimers': 2, 'test_failures': 1}
    assert result['synthetic_subprojects'] == sorted(SYNTHETIC) and result['remaining_runs'] == 5
    backup = Path(result['backup_path'])
    assert backup.parent == seeded.parent and re.search(r'\.\d{8}T\d{12}Z\.bak$', backup.name)
    assert rows(backup, 'SELECT COUNT(*) FROM runs') == [(7,)]
    assert {row[0] for row in rows(seeded, 'SELECT subproject FROM runs')} == set(REAL)
    assert rows(seeded, 'SELECT run_id FROM disclaimers') == [('r4',)]
    assert rows(seeded, 'SELECT run_id FROM test_failures') == [('r1',)]
    assert rows(seeded, 'PRAGMA foreign_key_check') == []
    table = run(TELEMETRY, '--db', seeded, 'purge-synthetic')
    assert table.returncode == 0 and re.search(r'synthetic_runs\s+0\n', table.stdout)


def test_sc01_retro_excludes_synthetic_by_default(seeded):
    '''SC-01: hive_retro drops synthetic runs before every aggregate and reports filtered_synthetic_runs.'''
    proc = run(RETRO, '--root', seeded.parent / 'hive', '--db', seeded, '--json')
    assert proc.returncode == 0, proc.stderr
    report = json.loads(proc.stdout)
    assert set(report['summary']) == SUMMARY_KEYS
    assert report['include_synthetic'] is False and report['filtered_synthetic_runs'] == 2
    assert report['summary']['total_runs'] == 5 and report['summary']['disclaimer_violations'] == 1
    assert set(report['by_subproject']) == set(REAL)
    assert all(run_row['subproject'] in REAL for run_row in report['recent_runs'])
    text = run(RETRO, '--root', seeded.parent / 'hive', '--db', seeded)
    assert text.returncode == 0 and 'filtered_synthetic_runs=2' in text.stdout


def test_sc01_benchmark_dry_run_and_pluggable_live_runner():
    '''SC-01: all six Golden Eval cases pass dry-run and a pluggable live runner; sandboxes are removed.'''
    before = live_run_count()
    for report in (hive_eval.run_benchmark('dry-run'), hive_eval.run_benchmark('live', runner=golden_runner)):
        assert report['verdict'] == 'PASS' and report['exit_code'] == 0, report['cases']
        assert [item['id'] for item in report['cases']] == list(hive_eval_cases.CASE_IDS)
        assert len(hive_eval_cases.CASE_IDS) == 6 and report['pass_rate'] == 1.0
        assert report['rollback_rate'] == 0.0 and report['sandbox_cleaned'] is True
        assert not os.path.exists(report['sandbox'])
    assert live_run_count() == before


def test_sc01_compare_promote_prune_and_ablation_verdict(tmp_path):
    '''SC-01: better pass_rate, lower rollback_rate or a 10 percent speedup PROMOTE; fewer lines PRUNE_FOSSIL.'''
    base = card(tmp_path, 'base')
    for name, changes in (('pass', {'pass_rate': 0.9}), ('rollback', {'rollback_rate': 0.1}),
                          ('fast', {'duration_sec': 90.0})):
        proc = run(EVAL, 'compare', '--baseline', base, '--candidate', card(tmp_path, name, **changes), '--json')
        assert proc.returncode == 0 and json.loads(proc.stdout)['verdict'] == 'PROMOTE', name
    lean = card(tmp_path, 'lean', prompt_lines=280)
    proc = run(EVAL, 'compare', '--baseline', base, '--candidate', lean, '--ablation', '--json')
    assert proc.returncode == 0 and json.loads(proc.stdout)['verdict'] == 'PRUNE_FOSSIL'
    report = hive_eval.ablation(str(fake_home(tmp_path / 'home')), baseline=str(base), candidate=str(lean))
    assert report['verdict'] == 'PRUNE_TO_FOSSIL_MARKERS' and report['comparison']['lines_removed'] == 20


def test_sc01_ablation_inventory_and_isolated_strip(tmp_path):
    '''SC-01: ablation inventories budgets and gated prose, and strips only a temporary copy.'''
    home = fake_home(tmp_path / 'home')
    target = home / '.claude' / 'CLAUDE.md'
    before = sha(target)
    report = hive_eval.ablation(str(home), str(target), r'^- rule$')
    inventory = report['inventory']
    assert inventory['over_budget'] == [] and inventory['files'][0]['lines'] == 22
    assert report['simulation']['lines_removed'] == 20 and report['simulation']['bytes_removed'] == 140
    assert report['simulation']['original_unchanged'] is True and sha(target) == before
    proc = run(EVAL, 'ablation', '--json')
    assert proc.returncode == 0 and json.loads(proc.stdout)['verdict'] == 'INVENTORY'


def test_sc01_twelve_canonical_tools_single_source_and_indexed():
    '''SC-01: all 14 canonical tools live only in the Hive scripts folder and the eval tools are indexed.'''
    assert len(hive_doctor.CANONICAL_TOOLS) == 14
    assert {'telemetry_db.py', 'hive_eval.py', 'hive_eval_cases.py'} <= set(hive_doctor.CANONICAL_TOOLS)
    for name in hive_doctor.CANONICAL_TOOLS:
        assert (SCRIPTS_DIR / name).is_file() and not (SKILL_SCRIPTS_DIR / name).exists(), name
    assert {'hive_eval.py', 'hive_eval_cases.py'} <= {name for name, _ in index_builder.HIVE_TOOLS}


def test_sc01_live_doctor_retro_and_eval_json(monkeypatch):
    '''SC-01: live doctor 1.0 PASS, live retro holds zero synthetic rows, live eval JSON is valid.'''
    doctor = run(SCRIPTS_DIR / 'hive_doctor.py', '--json')
    report = json.loads(doctor.stdout)
    assert doctor.returncode == 0 and report['score'] == 1.0 and report['findings'] == []
    monkeypatch.delenv('HIVE_TELEMETRY_DB', raising=False)
    retro = run(RETRO, '--root', LIVE_ROOT, '--json', '--include-synthetic')
    assert retro.returncode == 0, retro.stderr
    assert not any(telemetry_db.is_synthetic_subproject(name) for name in json.loads(retro.stdout)['by_subproject'])
    bench = run(EVAL, 'benchmark', '--mode', 'dry-run', '--json')
    assert bench.returncode == 0 and json.loads(bench.stdout)['pass_rate'] == 1.0


def test_sc02_purge_dry_run_writes_nothing(seeded):
    '''SC-02: without --apply the purge counts rows, writes nothing and creates no backup.'''
    before = sha(seeded)
    result = telemetry_db.purge_synthetic(str(seeded))
    assert result['mode'] == 'dry_run' and result['backup_path'] is None
    assert result['synthetic_runs'] == 2 and result['dependent_rows'] == {'disclaimers': 2, 'test_failures': 1}
    assert result['deleted'] == {'runs': 0, 'disclaimers': 0, 'test_failures': 0}
    assert sha(seeded) == before and not list(seeded.parent.glob('*.bak'))


def test_sc02_apply_on_clean_db_is_no_op(seeded):
    '''SC-02: a second --apply finds nothing, exits 0 with no_op and creates no further backup.'''
    telemetry_db.purge_synthetic(str(seeded), apply=True)
    backups, before = list(seeded.parent.glob('*.bak')), sha(seeded)
    proc = run(TELEMETRY, '--db', seeded, 'purge-synthetic', '--apply', '--format', 'json')
    result = json.loads(proc.stdout)
    assert proc.returncode == 0 and result['mode'] == result['status'] == 'no_op'
    assert result['backup_path'] is None and result['deleted']['runs'] == 0
    assert list(seeded.parent.glob('*.bak')) == backups and sha(seeded) == before


def test_sc02_compare_tie_and_ablation_without_removal_are_no_op(tmp_path):
    '''SC-02: a tied candidate below the speedup bar and an ablation removing no lines are NO_OP.'''
    base = card(tmp_path, 'base')
    tied = card(tmp_path, 'tied', duration_sec=95.0)
    proc = run(EVAL, 'compare', '--baseline', base, '--candidate', tied, '--json')
    report = json.loads(proc.stdout)
    assert proc.returncode == 0 and report['verdict'] == 'NO_OP' and report['speedup'] == 0.05
    assert hive_eval.compare_files(str(base), str(base), ablation=True)['verdict'] == 'NO_OP'


def test_sc02_weekly_audit_healthy_live_workspace(tmp_path):
    '''SC-02: the live root and home with zero recurring candidates audit as NO_OP_HEALTHY exit 0.'''
    proc = run(EVAL, 'weekly-audit', '--db', tmp_path / 'empty.db', '--json')
    report = json.loads(proc.stdout)
    assert proc.returncode == 0 and report['verdict'] == 'NO_OP_HEALTHY', report['findings']
    assert report['ssot_drift'] == [] and report['prompt_budget']['over_budget'] == []
    assert report['doctor']['verdict'] == 'PASS' and report['retro']['recurring_candidates'] == 0
    assert not (tmp_path / 'empty.db').exists()


def test_sc02_ablation_never_alters_real_prompt_files():
    '''SC-02: stripping the real global CLAUDE.md is simulated on a copy; the file stays byte-identical.'''
    target = Path.home() / '.claude' / 'CLAUDE.md'
    before = sha(target)
    proc = run(EVAL, 'ablation', '--candidate-file', target, '--strip-pattern', r'^- ', '--json')
    report = json.loads(proc.stdout)
    assert proc.returncode == 0 and report['simulation']['lines_removed'] > 0
    assert report['simulation']['original_unchanged'] is True and sha(target) == before


def test_sc03_include_synthetic_and_explicit_subproject(seeded):
    '''SC-03: --include-synthetic or a synthetic --subproject exposes synthetic rows without filtering.'''
    hive = seeded.parent / 'hive'
    full = json.loads(run(RETRO, '--root', hive, '--db', seeded, '--json', '--include-synthetic').stdout)
    assert full['include_synthetic'] is True and full['filtered_synthetic_runs'] == 0
    assert full['summary']['total_runs'] == 7 and full['summary']['disclaimer_violations'] == 3
    scoped = json.loads(run(RETRO, '--root', hive, '--db', seeded, '--subproject', SYNTHETIC[0], '--json').stdout)
    assert set(scoped['by_subproject']) == {SYNTHETIC[0]} and scoped['filtered_synthetic_runs'] == 0
    assert scoped['summary']['disclaimer_violations'] == 2


@pytest.mark.parametrize('changes', [{'pass_rate': 0.7, 'duration_sec': 10.0}, {'rollback_rate': 0.3}])
def test_sc03_compare_rejects_regressions(tmp_path, changes):
    '''SC-03: any pass_rate drop or rollback_rate rise is REJECT_REGRESSION (KEEP_RULE under --ablation), exit 1.'''
    base, cand = card(tmp_path, 'base'), card(tmp_path, 'cand', prompt_lines=10, **changes)
    proc = run(EVAL, 'compare', '--baseline', base, '--candidate', cand, '--json')
    assert proc.returncode == 1 and json.loads(proc.stdout)['verdict'] == 'REJECT_REGRESSION'
    proc = run(EVAL, 'compare', '--baseline', base, '--candidate', cand, '--ablation', '--json')
    assert proc.returncode == 1 and json.loads(proc.stdout)['verdict'] == 'KEEP_RULE'


def test_sc03_weekly_audit_detects_ssot_drift_and_budget_overrun(tmp_path):
    '''SC-03: TIER_MODELS drift and an over-budget CLAUDE.md yield ACTION_REQUIRED exit 1 with POSIX findings.'''
    home = fake_home(tmp_path / 'home', tier3='sonnet', claude_lines=201)
    (tmp_path / 'root').mkdir()
    proc = run(EVAL, 'weekly-audit', '--root', tmp_path / 'root', '--home', home, '--db', tmp_path / 'x.db',
               '--json')
    report = json.loads(proc.stdout)
    assert proc.returncode == 1 and report['verdict'] == 'ACTION_REQUIRED'
    assert len(report['ssot_drift']) == 1 and '[SSOT_DRIFT] TIER 3 maps to sonnet' in report['ssot_drift'][0]
    assert '[PROMPT_BUDGET] 203 lines exceed budget 150' in report['prompt_budget']['over_budget'][0]
    assert set(report['ssot_drift'] + report['prompt_budget']['over_budget']) <= set(report['findings'])


def test_sc03_sterilization_allows_only_read_only_canonical_eval():
    '''SC-03: L0 may run the canonical hive_eval.py read-only; the deleted skill path, telemetry_db.py and
    write modes stay denied.'''
    check = hive_sterilization.check_terminal_sterilization
    canonical, stray = str(LIVE_EVAL), str(SKILL_SCRIPTS_DIR / 'hive_eval.py')
    assert check('python ' + canonical + ' weekly-audit --json') is None
    assert check('python "' + canonical + '" benchmark --mode dry-run --json') is None
    for command in ('python ' + stray + ' weekly-audit', 'python -I ' + canonical + ' ablation',
                    'python ' + canonical + ' benchmark --out C:\\x\\card.json',
                    'python ' + canonical + ' benchmark --mode live', 'python ' + canonical + ' benchmark --mode=live',
                    'python ' + str(TELEMETRY) + ' purge-synthetic --apply',
                    'python ' + str(SKILL_SCRIPTS_DIR / 'telemetry_db.py') + ' purge-synthetic --apply'):
        assert check(command) is not None, command
    approved = {path.lower() for path in hive_sterilization.APPROVED_HELPER_PATHS}
    assert canonical.lower() in approved and stray.lower() not in approved
    assert not any('telemetry_db' in path for path in approved)


def test_sc03_conftest_isolates_telemetry_writes(tmp_path, isolated_telemetry_db):
    '''SC-03: the autouse fixture routes every default telemetry write away from the production database.'''
    before = live_run_count()
    resolved = Path(telemetry_db.resolve_db_path())
    assert resolved == isolated_telemetry_db and tmp_path in resolved.parents
    telemetry_db.record_run('tmpab12cd34', 'sonnet', 1.0, 0, 'PASS')
    assert telemetry_db.get_stats(db_path=str(resolved))['total_runs'] == 1
    assert live_run_count() == before


@pytest.mark.parametrize('kind', ['missing_root', 'corrupt_db'])
def test_sc04_weekly_audit_invalid_inputs_exit_2(tmp_path, kind):
    '''SC-04: a missing hive root or corrupt telemetry DB exits 2 with a POSIX ERROR and no traceback.'''
    corrupt = tmp_path / 'corrupt.db'
    corrupt.write_bytes(b'not a sqlite database' * 64)
    root = tmp_path / ('absent' if kind == 'missing_root' else '')
    proc = run(EVAL, 'weekly-audit', '--root', root, '--db', corrupt, '--json')
    assert proc.returncode == 2 and POSIX_ERROR.search(proc.stderr) and 'Traceback' not in proc.stderr
    assert proc.stdout == ''


@pytest.mark.parametrize('outcome', ['nonzero', 'raises'])
def test_sc04_live_runner_failure_aborts_and_cleans_up(outcome):
    '''SC-04: a failing or raising live runner yields ABORT_FAILURE, removes the sandbox and spares the live DB.'''
    seen = []

    def runner(case, workdir, model, env, timeout):
        seen.append(env['HIVE_TELEMETRY_DB'])
        hive_eval_cases.write_files(workdir, case['golden'])
        if outcome == 'raises':
            raise RuntimeError('runner crashed')
        return {'exit_code': 3}

    before = live_run_count()
    report = hive_eval.run_benchmark('live', runner=runner)
    assert report['verdict'] == 'ABORT_FAILURE' and report['exit_code'] == 2 and report['abort_reason']
    assert report['sandbox_cleaned'] is True and not os.path.exists(report['sandbox'])
    assert seen and Path(seen[0]).parent == Path(report['sandbox']) and not os.path.exists(seen[0])
    assert live_run_count() == before


@pytest.mark.parametrize('kind', ['directory', 'corrupt', 'missing'])
def test_sc04_purge_unreadable_db_exits_1(tmp_path, kind):
    '''SC-04: purge-synthetic on a directory, a corrupt file or a missing path exits 1 with a POSIX ERROR.'''
    target = tmp_path / 'target.db'
    if kind == 'directory':
        target.mkdir()
    elif kind == 'corrupt':
        target.write_bytes(b'garbage' * 512)
    proc = run(TELEMETRY, '--db', target, 'purge-synthetic', '--apply')
    assert proc.returncode == 1 and POSIX_ERROR.search(proc.stderr) and 'Traceback' not in proc.stderr
    assert not list(tmp_path.glob('*.bak')) and (kind != 'missing' or not target.exists())


@pytest.mark.parametrize('payload', [None, '{broken', '[1, 2]', '{"pass_rate": "high"}'])
def test_sc04_compare_missing_or_malformed_json_exits_2(tmp_path, payload):
    '''SC-04: a missing, malformed, non-object or non-numeric scorecard exits 2 with a POSIX ERROR.'''
    cand = tmp_path / 'cand.json'
    if payload is not None:
        cand.write_text(payload, encoding='ascii')
    proc = run(EVAL, 'compare', '--baseline', card(tmp_path, 'base'), '--candidate', cand)
    assert proc.returncode == 2 and POSIX_ERROR.search(proc.stderr) and 'Traceback' not in proc.stderr


def test_sc04_benchmark_unknown_case_exits_2():
    '''SC-04: an unknown --cases ID exits 2 with a POSIX ERROR before any sandbox is created.'''
    proc = run(EVAL, 'benchmark', '--cases', 'EV-01,EV-99')
    assert proc.returncode == 2 and 'unknown eval case: EV-99' in proc.stderr


ANTIGRAVITY = SCRIPTS_DIR / 'hooks' if (SCRIPTS_DIR / 'hooks').is_dir() else Path.home() / '.gemini' / 'antigravity'
NOW = datetime(2026, 11, 25, 12, 0, tzinfo=timezone.utc)
STAMP_KEYS = {'timestamp', 'verdict', 'exit_code', 'findings_count', 'root'}


@pytest.fixture
def recall(monkeypatch):
    monkeypatch.syspath_prepend(str(ANTIGRAVITY))
    return importlib.import_module('hive_recall')


def stamp_at(path, moment):
    path.write_text(json.dumps({'timestamp': moment, 'verdict': 'NO_OP_HEALTHY'}), encoding='ascii')
    return path


def test_sc01_stamp_writes_atomic_ascii_json_and_recall_alerts_when_old(tmp_path, recall):
    '''SC-01: --stamp writes the fixed-path LF JSON with exact keys and keeps the audit exit code; 7 days alerts.'''
    root = tmp_path / 'hive'
    root.mkdir()
    proc = run(EVAL, 'weekly-audit', '--root', root, '--db', tmp_path / 'e.db', '--stamp', '--json')
    report = json.loads(proc.stdout)
    path = root / '.scratchpad' / 'last_weekly_audit.json'
    raw = path.read_bytes()
    assert report['stamp_path'] == str(path) and proc.returncode == report['exit_code'] in (0, 1)
    assert raw.isascii() and raw.endswith(b'\n') and b'\r' not in raw
    stamp = json.loads(raw)
    assert set(stamp) == STAMP_KEYS and stamp['exit_code'] == report['exit_code']
    assert stamp['findings_count'] == len(report['findings']) and stamp['verdict'] == report['verdict']
    assert [item.name for item in path.parent.iterdir()] == [path.name]
    old = stamp_at(tmp_path / 'old.json', '2026-11-18T12:00:00Z')
    alert = recall.get_weekly_audit_alert(str(old), now=NOW)
    assert alert.startswith('[WEEKLY AUDIT DUE]') and '7 days' in alert and 'NO_OP_HEALTHY' in alert
    assert str(LIVE_EVAL) + ' weekly-audit --stamp --json' in alert and recall.HIVE_EVAL_PATH == str(LIVE_EVAL)
    message = recall.process_pre_invocation({'workspacePaths': [str(tmp_path)]})['injectSteps'][0]['ephemeralMessage']
    assert message.endswith(recall.L0_MULTI_SCENARIO_MANDATE)


def test_sc02_without_stamp_writes_nothing_and_fresh_stamp_is_no_op(tmp_path, recall):
    '''SC-02: no --stamp creates no file; a stamp younger than 7 days yields None.'''
    root = tmp_path / 'hive'
    root.mkdir()
    run(EVAL, 'weekly-audit', '--root', root, '--db', tmp_path / 'e.db', '--json')
    assert not (root / '.scratchpad').exists()
    fresh = stamp_at(tmp_path / 'fresh.json', '2026-11-18T12:00:01+00:00')
    assert recall.get_weekly_audit_alert(str(fresh), now=NOW) is None
    live = json.loads(Path(recall.WEEKLY_AUDIT_STAMP).read_text(encoding='ascii'))
    assert set(live) == STAMP_KEYS
    assert '[WEEKLY AUDIT DUE]' not in recall.process_pre_invocation({'workspacePaths': [str(tmp_path)]}) \
        ['injectSteps'][0]['ephemeralMessage']


@pytest.mark.parametrize('content', [None, '{bad', '[]', '{"timestamp": 5}', '{"timestamp": "yesterday"}'])
def test_sc03_missing_or_corrupt_stamp_alerts_without_raising(tmp_path, recall, content):
    '''SC-03: missing, malformed or unparseable stamps emit [WEEKLY AUDIT DUE]; a future timestamp is a No-Op.'''
    path = tmp_path / 'stamp.json'
    if content is not None:
        path.write_text(content, encoding='ascii')
    alert = recall.get_weekly_audit_alert(str(path), now=NOW)
    assert alert.startswith('[WEEKLY AUDIT DUE]') and 'No valid weekly audit stamp' in alert
    assert recall.get_weekly_audit_alert(str(stamp_at(tmp_path / 'future.json', '2027-01-01T00:00:00Z')), now=NOW) is None


def test_sc03_sterilization_allows_stamp_but_denies_write_modes():
    '''SC-03: weekly-audit --stamp --json is allowed on the canonical tool; --out and --mode live stay denied.'''
    check = hive_sterilization.check_terminal_sterilization
    canonical = str(LIVE_EVAL)
    assert check('python ' + canonical + ' weekly-audit --stamp --json') is None
    assert check('python ' + canonical + ' weekly-audit --stamp --out x.json') is not None
    assert check('python ' + canonical + ' benchmark --stamp --mode live') is not None


def test_sc04_stamp_failure_recovery(tmp_path, monkeypatch, capsys):
    '''SC-04: invalid root writes no stamp (exit 2); an unwritable stamp path warns and keeps the report.'''
    missing = tmp_path / 'absent'
    proc = run(EVAL, 'weekly-audit', '--root', missing, '--stamp', '--json')
    assert proc.returncode == 2 and POSIX_ERROR.search(proc.stderr) and not missing.exists()
    root = tmp_path / 'hive'
    root.mkdir()
    (root / '.scratchpad').write_text('file blocks the folder', encoding='ascii')
    code = hive_eval.main(['weekly-audit', '--root', str(root), '--db', str(tmp_path / 'e.db'), '--stamp', '--json'])
    out = capsys.readouterr()
    assert code in (0, 1) and json.loads(out.out)['stamp_path'] is None
    assert re.search(r'^.+:\d+:\d+: \[WARNING\] stamp not written', out.err, re.MULTILINE)
    assert EVAL.is_file() and not (SKILL_SCRIPTS_DIR / 'hive_eval.py').exists()
