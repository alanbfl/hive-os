'''Tests for Task 16.1: Sprint 22 continuous-improvement loop (SC-01..SC-04).'''
from __future__ import annotations

import hashlib
import importlib
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

import hive_team_worktree
import telemetry_db
from test_poteto_sprint7 import CLEAN, HATCH, launch, launcher, pad, workspace

__all__ = ('launcher', 'workspace')

hive_enforcer = importlib.import_module('hive_enforcer')
hive_order_gates = importlib.import_module('hive_order_gates')
hive_recall = importlib.import_module('hive_recall')
hive_sterilization = importlib.import_module('hive_sterilization')
l1_launcher = importlib.import_module('l1_launcher')
l1_post_verify = importlib.import_module('l1_post_verify')

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
LIVE_SCRIPTS = hive_team_worktree.primary_root(SCRIPTS_DIR)
LIVE_ROOT = LIVE_SCRIPTS.parent
SKILL_SCRIPTS_DIR = Path.home() / '.gemini' / 'config' / 'skills' / 'l1-order-compiler' / 'scripts'
RETRO = SCRIPTS_DIR / 'hive_retro.py'
DOCTOR = SCRIPTS_DIR / 'hive_doctor.py'
CANONICAL = ('hive_retro.py', 'hive_doctor.py', 'index_builder.py')
TASK_NAME = 'Build the retro demo module'
FIXED_NOTE = 'Never emit lint escape hatches in the module.'
FAILED_NOTE = 'Write the module quickly.'
TEXT_TARGETS = ('src/app.py', 'docs/README.md', 'ui/Panel.tsx', 'deploy/automations.yml', 'cfg/settings.json')
RUNS = (('r1', '2026-11-20T10:00:00', 'Alpha', 't1', 2, 'opus', 1.0, 0, 'PASS', 0),
        ('r2', '2026-11-21T10:00:00', 'Alpha', 't2', 3, 'sonnet', 2.0, 1, 'FAIL_EXIT_CODE', 1),
        ('r3', '2026-11-22T10:00:00', 'Beta', 't3', 3, 'opus', 3.0, 1, 'REJECTED_DISCLAIMER', 1))
LOG_LINES = ('2026-11-20T10:00:00+00:00 task=t1 recovered_from=src/a.py:3:1: [FAIL] ValueError: stale input 4\n'
             '2026-11-21T10:00:00+00:00 task=t2 recovered_from=src/a.py:9:1: [FAIL] ValueError: stale input 7\n')


def execute_orders(target, note):
    '''An order whose task name comes only from its EXECUTE: line.'''
    return ('<context>\nSprint 22 demo\n</context>\n<task>\nEXECUTE: ' + TASK_NAME + '\nTARGETS:\n- '
            + str(target) + '\n\n' + note + '\n</task>\n<invariants>\n- a\n</invariants>\n'
            '<effort_budget>\nTIER: 2\n</effort_budget>\n<invariants_post>\n- b\n</invariants_post>\n')


def retro(*args):
    return subprocess.run([sys.executable, str(RETRO)] + [str(arg) for arg in args], capture_output=True,
                          text=True, timeout=120)


def seed_db(path):
    with closing(sqlite3.connect(str(path))) as conn:
        conn.executescript(telemetry_db.SCHEMA_SQL)
        conn.executemany('INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)', RUNS)
        conn.executemany('INSERT INTO disclaimers (run_id, phrase, context_snippet) VALUES (?, ?, ?)',
                         [('r2', 'not run', 'x'), ('r3', 'not run', 'y')])
        conn.executemany('INSERT INTO test_failures (run_id, file, line, col, error_type, message) '
                         'VALUES (?, ?, ?, ?, ?, ?)',
                         [('r2', 'a.py', 3, 1, 'ValueError', 'bad input 12'),
                          ('r3', 'b.py', 9, 1, 'ValueError', 'bad input 47')])
        conn.commit()
    return path


def diff_record(task, stamp):
    return json.dumps({'timestamp': stamp, 'task': task, 'recovered_from': 'x.py:1:1: [FAIL] E: m',
                       'added_lines': ['+fix'], 'removed_lines': ['-bug'], 'changed_count': 2})


def write_diffs(workspace_dir, *records, corrupt=False):
    folder = workspace_dir / '.scratchpad' / 'recovery_diffs'
    folder.mkdir(parents=True, exist_ok=True)
    for index, record in enumerate(records):
        (folder / ('2026112%dT100000000000Z.json' % index)).write_text(record, encoding='ascii')
    if corrupt:
        (folder / 'broken.json').write_text('{broken', encoding='ascii')
    return folder


@pytest.fixture
def hive(tmp_path):
    '''A Hive root with telemetry, a recovery log, one valid diff and one malformed diff.'''
    root = tmp_path / 'hive'
    alpha = root / 'Alpha'
    (alpha / '.scratchpad').mkdir(parents=True)
    (root / 'Beta').mkdir()
    (alpha / '.scratchpad' / 'recovery_distillations.log').write_text(LOG_LINES, encoding='ascii')
    write_diffs(alpha, diff_record(TASK_NAME, '2026-11-21T10:00:00+00:00'), corrupt=True)
    return root, seed_db(tmp_path / 'telemetry.db')


def tree_state(root):
    return {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in root.rglob('*') if path.is_file()}


def recall_message(path):
    return hive_recall.process_pre_invocation({'workspacePaths': [str(path)]})['injectSteps'][0]['ephemeralMessage']


def test_sc01_retro_aggregates_telemetry_and_recoveries_read_only(hive, tmp_path):
    '''SC-01: by_subproject/by_model/by_tier, top lists, recovery log and diffs, promotion candidates.'''
    root, db = hive
    before = tree_state(tmp_path)
    proc = retro('--root', root, '--db', db, '--json')
    assert proc.returncode == 0, proc.stderr
    assert tree_state(tmp_path) == before
    report = json.loads(proc.stdout)
    assert report['summary'] == {'total_runs': 3, 'pass_count': 1, 'fail_count': 2, 'success_rate': 0.3333,
                                 'disclaimer_violations': 2, 'recovery_count': 2, 'diff_count': 1,
                                 'corrupt_diffs': 1}
    assert report['by_subproject']['Alpha'] == {'runs': 2, 'pass': 1, 'fail': 1, 'success_rate': 0.5}
    assert report['by_model']['opus']['runs'] == 2 and report['by_model']['sonnet']['fail'] == 1
    assert report['by_tier']['3']['runs'] == 2 and report['by_tier']['2']['pass'] == 1
    assert report['by_status'] == {'FAIL_EXIT_CODE': 1, 'PASS': 1, 'REJECTED_DISCLAIMER': 1}
    assert report['top_disclaimers'] == [{'phrase': 'not run', 'count': 2, 'subprojects': ['Alpha', 'Beta']}]
    assert report['top_failures'][0]['signature'] == 'ValueError: bad input <n>'
    assert report['top_failures'][0]['count'] == 2
    assert [entry['task'] for entry in report['recovery_log']] == ['t1', 't2']
    assert report['recoveries'][0]['task'] == TASK_NAME and report['recoveries'][0]['changed_count'] == 2
    assert [run['task_name'] for run in report['recent_runs']] == ['t3', 't2', 't1']
    kinds = {item['kind']: item for item in report['recurring_candidates']}
    assert set(kinds) == {'disclaimer', 'failure', 'recovery'}
    assert kinds['recovery']['signature'] == 'ValueError: stale input <n>' and kinds['recovery']['count'] == 2
    assert all(item['recommendation'] for item in kinds.values())
    text = retro('--root', root, '--db', db)
    assert text.returncode == 0 and 'hive_retro.py:1:1: [PROMOTE] kind=' in text.stdout
    assert 'by_subproject (pass/runs): Alpha=1/2, Beta=0/1' in text.stdout


def test_sc01_retro_subproject_filter_and_live_root(monkeypatch):
    '''SC-01: the live The_Hive root yields valid JSON with exit 0 over the live database, opened read-only.'''
    monkeypatch.delenv('HIVE_TELEMETRY_DB', raising=False)
    proc = retro('--root', LIVE_ROOT, '--json', '--limit', '5')
    assert proc.returncode == 0, proc.stderr
    report = json.loads(proc.stdout)
    assert report['summary']['total_runs'] >= 0 and len(report['recent_runs']) <= 5
    scoped = retro('--root', LIVE_ROOT, '--subproject', 'DespiecePRO', '--json')
    assert scoped.returncode == 0 and set(json.loads(scoped.stdout)['by_subproject']) <= {'DespiecePRO'}


def test_sc01_fail_then_pass_distills_execute_task_and_order_diff(tmp_path, workspace):
    '''SC-01 and SC-04: FAIL archives last_failed_order.txt across rollback; PASS writes recovery_diffs JSON.'''
    module = workspace / 'src' / 'retro_demo.py'
    broken = {str(module): 'import os  ' + HATCH + '\n'}
    proc, _ = launch(tmp_path, workspace, execute_orders(module, FAILED_NOTE), broken)
    assert proc.returncode == 1, proc.stderr
    assert not module.exists()
    archived = pad(workspace, 'last_failed_order.txt').read_bytes()
    assert FAILED_NOTE.encode('ascii') in archived and b'\r' not in archived
    assert pad(workspace, 'last_failure.posix').is_file()
    proc, fed = launch(tmp_path, workspace, execute_orders(module, FIXED_NOTE), {str(module): CLEAN})
    assert proc.returncode == 0, proc.stderr
    assert '<previous_failure>' in fed and 'ORDER DIFF DISTILLED' in proc.stderr
    assert not pad(workspace, 'last_failed_order.txt').exists()
    log = pad(workspace, 'recovery_distillations.log').read_text(encoding='ascii').splitlines()
    assert len(log) == 1 and ' task=' + TASK_NAME + ' recovered_from=' in log[0]
    diffs = list(pad(workspace, 'recovery_diffs').glob('*.json'))
    assert len(diffs) == 1
    raw = diffs[0].read_bytes()
    assert all(byte < 0x80 for byte in raw) and b'\r' not in raw
    record = json.loads(raw)
    assert set(record) == {'timestamp', 'task', 'recovered_from', 'added_lines', 'removed_lines', 'changed_count'}
    assert record['task'] == TASK_NAME and record['recovered_from'] == log[0].split(' recovered_from=', 1)[1]
    assert record['added_lines'] == [FIXED_NOTE] and record['removed_lines'] == [FAILED_NOTE]
    assert record['changed_count'] == 2


def test_sc01_sterilization_allows_read_only_helpers():
    '''SC-01: L0 may run the read-only canonical hive_retro.py and hive_doctor.py from the Hive scripts folder.'''
    for name in ('hive_retro.py', 'hive_doctor.py'):
        script = str(LIVE_SCRIPTS / name)
        assert hive_sterilization.check_terminal_sterilization('python "' + script + '" --json') is None
        assert hive_sterilization.check_terminal_sterilization('python ' + script + ' --strict') is None


@pytest.mark.parametrize('phrase', [phrase for phrase, _ in l1_launcher.EVASIVE_PATTERNS])
def test_sc01_backtick_spans_skip_disclaimer_scan(phrase):
    '''SC-01: a backtick-quoted literal never triggers Rule 6.2; SC-03: the same phrase in prose still does.'''
    assert l1_launcher.find_evasive_phrases('The gate rejects the literal `' + phrase + '` token.') == []
    assert phrase in l1_launcher.find_evasive_phrases('The suite was ' + phrase + ' today.')


def test_sc01_resolve_task_precedence_and_execute_fallback():
    '''SC-01: Task: wins, else the EXECUTE: line collapsed to ASCII and capped at 120 characters.'''
    assert l1_post_verify.resolve_task('Task: Alpha\nEXECUTE: Beta\n') == 'Alpha'
    assert l1_post_verify.resolve_task('<task>\nEXECUTE: Build   it\tnow\n</task>') == 'Build it now'
    assert l1_post_verify.resolve_task('EXECUTE: caf\u00e9 build') == 'caf? build'
    assert len(l1_post_verify.resolve_task('EXECUTE: ' + 'x' * 300)) == 120
    assert l1_post_verify.resolve_task('no task here') is None
    assert l1_launcher.archive_failed_order is l1_post_verify.archive_failed_order


def test_sc01_single_source_and_live_doctor():
    '''SC-01: zero skill duplicates of the canonical tools and live hive_doctor.py --json score 1.0 PASS.'''
    for name in CANONICAL:
        assert (SCRIPTS_DIR / name).is_file() and not (SKILL_SCRIPTS_DIR / name).exists(), name
    proc = subprocess.run([sys.executable, str(DOCTOR), '--json'], capture_output=True, text=True, timeout=300)
    report = json.loads(proc.stdout)
    assert proc.returncode == 0 and report['score'] == 1.0 and report['verdict'] == 'PASS'
    assert report['findings'] == []
    assert report['checks']['canonical_tools'] == {'verdict': 'PASS', 'findings': 0}


def test_sc01_record_telemetry_loads_canonical_module(monkeypatch, tmp_path):
    '''SC-01: with no telemetry_db imported, record_telemetry loads it from HIVE_SCRIPTS_DIR and records the run.'''
    db = tmp_path / 'ssot.db'
    monkeypatch.setenv(telemetry_db.ENV_DB, str(db))
    monkeypatch.setenv('HIVE_SCRIPTS_DIR', str(SCRIPTS_DIR))
    monkeypatch.delitem(sys.modules, 'telemetry_db')
    l1_launcher.record_telemetry(str(tmp_path / 'Proj'), 'Task: SSOT demo\n', 'opus', 1.0, 0, 'PASS', [])
    loaded = sys.modules['telemetry_db']
    assert loaded.__file__ is not None
    assert Path(loaded.__file__).resolve() == (SCRIPTS_DIR / 'telemetry_db.py').resolve()
    assert [row['task_name'] for row in loaded.get_history(db_path=str(db))] == ['SSOT demo']


def test_sc04_record_telemetry_warns_when_module_missing(monkeypatch, tmp_path, capsys):
    '''SC-04: an unresolvable telemetry_db emits one WARNING and never raises out of the launcher.'''
    monkeypatch.delitem(sys.modules, 'telemetry_db')
    monkeypatch.setattr(l1_launcher, 'load_script_module', lambda name, folders=None: None)
    l1_launcher.record_telemetry(str(tmp_path / 'Proj'), 'Task: x\n', 'opus', 1.0, 1, 'FAIL_EXIT_CODE', [])
    err = capsys.readouterr().err
    assert err.startswith('WARNING: telemetry logging failed: ImportError: telemetry_db.py not found in ')
    assert 'telemetry_db' not in sys.modules


def test_sc02_clean_first_attempt_pass_writes_no_artifacts(tmp_path, workspace):
    '''SC-02: a first-attempt PASS writes no last_failed_order.txt and no recovery_diffs directory.'''
    module = workspace / 'src' / 'retro_clean.py'
    proc, _ = launch(tmp_path, workspace, execute_orders(module, FIXED_NOTE), {str(module): CLEAN})
    assert proc.returncode == 0, proc.stderr
    assert not pad(workspace, 'last_failed_order.txt').exists()
    assert not pad(workspace, 'recovery_diffs').exists()
    assert 'ORDER DIFF DISTILLED' not in proc.stderr


def test_sc02_clean_workspace_emits_no_recovery_alert(tmp_path):
    '''SC-02: absent, single-diff and corrupt-only workspaces emit no alert block.'''
    assert hive_recall.get_recovery_diff_summary(str(tmp_path)) is None
    assert '[CONTINUOUS IMPROVEMENT ALERT]' not in recall_message(tmp_path)
    write_diffs(tmp_path, diff_record('only', '2026-11-20T10:00:00+00:00'), corrupt=True)
    assert hive_recall.get_recovery_diff_summary(str(tmp_path)) is None
    message = recall_message(tmp_path)
    assert '[CONTINUOUS IMPROVEMENT ALERT]' not in message
    assert message.endswith(hive_recall.L0_MULTI_SCENARIO_MANDATE)


@pytest.mark.parametrize('target', TEXT_TARGETS)
def test_sc02_text_targets_pass_binary_gate(target):
    '''SC-02: code, markdown, UI, YAML and JSON targets pass binary_target_violation.'''
    content = '<task>\nEXECUTE: edit\nTARGETS:\n- ' + target + '\n</task>\n'
    assert hive_order_gates.binary_target_violation(content) is None


def test_sc02_missing_db_reads_empty_without_creating_files(tmp_path):
    '''SC-02: a missing telemetry DB exits 0 with zero counts and is never created.'''
    db = tmp_path / 'absent.db'
    proc = retro('--root', tmp_path, '--db', db, '--json')
    assert proc.returncode == 0, proc.stderr
    summary = json.loads(proc.stdout)['summary']
    assert summary['total_runs'] == 0 and summary['diff_count'] == 0 and summary['success_rate'] == 0.0
    assert json.loads(proc.stdout)['recurring_candidates'] == []
    assert not db.exists() and list(tmp_path.iterdir()) == []
    assert retro('--root', tmp_path, '--db', db, '--strict').returncode == 0


@pytest.mark.parametrize('ext', hive_order_gates.BINARY_TARGET_EXTS)
def test_sc03_binary_targets_denied(ext):
    '''SC-03: every BINARY_TARGET_EXTS entry in <task> TARGETS: is denied.'''
    content = '<task>\nEXECUTE: edit\nTARGETS:\n- C:\\data\\artifact' + ext + '\n</task>\n'
    reason = hive_order_gates.binary_target_violation(content)
    assert reason.startswith(hive_order_gates.BINARY_TARGET_REASON) and reason.endswith('artifact' + ext)


def test_sc03_binary_gate_wired_into_order_violation():
    '''SC-03: order_violation runs binary_target_violation; hive_enforcer re-exports it.'''
    for ext in ('.db', '.sqlite', '.png', '.pdf', '.zip', '.pyc', '.parquet'):
        content = ('A standing instruction from the user: x\n<context>\nc\n</context>\n<task>\nEXECUTE: e\n'
                   'TARGETS:\n- C:\\x\\data' + ext + '\n</task>\n<requirements>\nr\n</requirements>\n'
                   '<invariants_post>\np\n</invariants_post>\n<constraints>\nk\n</constraints>\n')
        reason = hive_order_gates.order_violation('c:/x/.scratchpad/l1_orders.txt', content)
        assert reason.startswith(hive_order_gates.BINARY_TARGET_REASON)
    assert hive_enforcer.binary_target_violation is hive_order_gates.binary_target_violation
    assert len(hive_order_gates.BINARY_TARGET_EXTS) == 27


def test_sc03_sterilization_still_denies_other_python_runs():
    '''SC-03: other scripts, python -c, interpreter flags and write-capable telemetry_db.py stay denied.'''
    check = hive_sterilization.check_terminal_sterilization
    retro = str(RETRO)
    assert check('python -c "print(1)"') is not None
    assert check('python C:\\tmp\\evil.py') is not None
    assert check('python -I ' + retro) is not None
    assert check('python ' + str(SKILL_SCRIPTS_DIR / 'telemetry_db.py') + ' record') is not None
    assert check('python ' + str(SCRIPTS_DIR / 'telemetry_db.py') + ' record') is not None
    assert check('python ' + str(SKILL_SCRIPTS_DIR / 'hive_retro.py')) is not None
    assert not any('telemetry_db' in path for path in hive_sterilization.APPROVED_HELPER_PATHS)


def test_sc03_strict_and_min_recurrence(hive):
    '''SC-03: --strict exits 1 on recurring candidates; a higher --min-recurrence clears them.'''
    root, db = hive
    assert retro('--root', root, '--db', db, '--strict').returncode == 1
    proc = retro('--root', root, '--db', db, '--strict', '--min-recurrence', '3', '--json')
    assert proc.returncode == 0 and json.loads(proc.stdout)['recurring_candidates'] == []
    scoped = json.loads(retro('--root', root, '--db', db, '--subproject', 'Beta', '--json').stdout)
    assert scoped['summary']['total_runs'] == 1 and scoped['summary']['recovery_count'] == 0


def test_sc03_two_recovery_diffs_emit_alert_before_identity(tmp_path):
    '''SC-03: >= 2 valid diffs emit the alert while the message still ends with the multi-scenario mandate.'''
    write_diffs(tmp_path, diff_record('older task', '2026-11-20T10:00:00+00:00'),
                diff_record('newest task', '2026-11-24T10:00:00+00:00'), corrupt=True)
    message = recall_message(tmp_path)
    assert '[CONTINUOUS IMPROVEMENT ALERT]' in message
    assert '2 FAIL-to-PASS order diffs' in message and 'Latest recovered task: newest task' in message
    assert 'hive_retro.py' in message and 'LESSONS.md' in message
    assert message.index('[CONTINUOUS IMPROVEMENT ALERT]') < message.index('[L0 SOVEREIGN ARCHITECT IDENTITY]')
    assert hive_recall.L0_POLYREPO_MANDATE in message
    assert message.endswith(hive_recall.L0_MULTI_SCENARIO_MANDATE)


def test_sc04_invalid_root_and_unreadable_db_exit_2(tmp_path):
    '''SC-04: invalid root, corrupt SQLite and a directory DB exit 2 with POSIX [ERROR] and no traceback.'''
    corrupt = tmp_path / 'corrupt.db'
    corrupt.write_bytes(b'this is not a sqlite database ' * 64)
    cases = ((tmp_path / 'missing_root', tmp_path / 'absent.db'), (tmp_path, corrupt), (tmp_path, tmp_path))
    for root, db in cases:
        proc = retro('--root', root, '--db', db, '--json')
        assert proc.returncode == 2, (root, db, proc.stderr)
        assert ':1:1: [ERROR] ' in proc.stderr and 'Traceback' not in proc.stderr
        assert proc.stdout == ''
    assert corrupt.read_bytes() == b'this is not a sqlite database ' * 64


def test_sc04_malformed_diffs_counted_not_raised(tmp_path):
    '''SC-04: malformed recovery_diffs JSON increments corrupt_diffs and emits a POSIX warning.'''
    workspace_dir = tmp_path / 'Gamma'
    folder = write_diffs(workspace_dir, '[1, 2]', diff_record('valid', '2026-11-20T10:00:00+00:00'), corrupt=True)
    (folder / 'binary.json').write_bytes(b'\xff\xfe\x00garbage')
    proc = retro('--root', tmp_path, '--db', tmp_path / 'absent.db', '--json')
    assert proc.returncode == 0, proc.stderr
    summary = json.loads(proc.stdout)['summary']
    assert summary['corrupt_diffs'] == 3 and summary['diff_count'] == 1
    assert proc.stderr.count(':1:1: [WARNING] malformed recovery diff skipped') == 3


def test_sc04_archive_failed_order_survives_and_pass_clears(tmp_path):
    '''SC-04: settle_transaction archives the failed order after rollback; distill_recovery clears it.'''
    root = tmp_path / 'Delta'
    (root / '.scratchpad').mkdir(parents=True)
    orders_text = execute_orders('src/x.py', FAILED_NOTE)
    assert l1_launcher.settle_transaction(str(root), None, l1_launcher.STATUS_FAIL_EXIT_CODE, orders_text) == []
    assert pad(root, 'last_failed_order.txt').read_text(encoding='ascii') == orders_text
    assert l1_post_verify.distill_recovery(str(root), execute_orders('src/x.py', FIXED_NOTE)) is False
    assert not pad(root, 'last_failed_order.txt').exists()
    record = json.loads(next(pad(root, 'recovery_diffs').glob('*.json')).read_text(encoding='ascii'))
    assert record['recovered_from'] == '' and record['task'] == TASK_NAME
    assert l1_launcher.settle_transaction(str(root), None, l1_launcher.STATUS_PASS, orders_text) == []
    assert not pad(root, 'last_failed_order.txt').exists()
    assert os.path.isdir(str(pad(root, 'recovery_diffs')))
