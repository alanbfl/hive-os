"""Hive OS Detox Wave 2 regression suite: SC-01 to SC-04 traceability across every hardened gate."""
import hive_enforcer
import hive_eval
import hive_eval_cases
import hive_recall
import hive_retro
import importlib
import io
import json
import l1_order_enricher
import l1_pre_tool_hook
import lessons_manager
import os
import pytest
import scenario_gate
import sqlite3
import subprocess
import sys
import telemetry_db
import telemetry_db as tdb
import ui_quality_gate
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace


_A_AST_CHECKER = Path.home() / '.gemini' / 'config' / 'skills' / 'ast-quality-auditor' / 'scripts' / 'ast_checker.py'
_A_SECRET_COMMANDS = (
    'grep API_KEY .env', 'python -c "print(open(\'.env\').read())"', 'powershell Get-Content C:/proj/.env.local',
    'findstr TOKEN C:\\proj\\.env.production', 'sed -n 1p ~/.ssh/config', 'node read.js server.pem',
    'awk 1 deploy.key', 'pwsh -c "select-string x .env.staging"', 'python3 dump.py .env.development',
    'cat C:/proj/.env.global', 'tail id_baseline')
_A_SAFE_COMMANDS = (
    'cat .env.example', 'grep KEY .env.sample', 'python tool.py .env.template', 'cat /tmp/fixture/.env',
    'python -m pytest C:/Users/dev/AppData/Local/Temp/pytest-of-dev/.env -q', 'grep -r TODO src', 'git status')
_A_RULES = '# Rules\n\n## 1.1. No print calls\n[ENFORCER_DENY_REGEX: "print\\("]\n\n## 1.2. Other\nText.\n'


def _a_transcript(tmp_path, *contents):
    path = tmp_path / 'transcript.jsonl'
    lines = [json.dumps({'type': 'RUN_COMMAND', 'content': content}) for content in contents]
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return str(path)


def _a_hook(command):
    payload = json.dumps({'tool_name': 'Bash', 'tool_input': {'command': command}})
    err = io.StringIO()
    return l1_pre_tool_hook.main(stdin=io.StringIO(payload), stderr=err), err.getvalue()


def _a_ast(path):
    proc = subprocess.run([sys.executable, str(_A_AST_CHECKER), str(path)], capture_output=True, text=True)
    return proc.returncode, json.loads(proc.stdout)['results'][str(path)]


def _a_manager(tmp_path, entries):
    root = tmp_path / 'ledger'
    for index, (scope, text) in enumerate(entries):
        assert lessons_manager.add_lesson(scope, text, root=root, today='2026-11-%02d' % (index + 1))
    return SimpleNamespace(query_lessons=lambda limit=5: lessons_manager.query_lessons(limit=limit, root=root),
                           format_lessons=lessons_manager.format_lessons)


def _a_orders(target):
    return '<context>\nX\n</context>\n<task>\nEXECUTE\nTARGETS:\n- ' + target + '\n</task>\n'


@pytest.mark.parametrize('content', ['python -m pytest tests -q\n12 passed in 1.0s\nexited with code 0',
                                     'npx vitest run\nexited with code 0', 'npm run build\nexited with code 0'])
def test_sc01_commit_check_accepts_real_test_runs(tmp_path, content):
    '''SC-01: a pytest, vitest or build run exiting 0 satisfies check_recent_tests.'''
    assert hive_enforcer.check_recent_tests(_a_transcript(tmp_path, content)) is True


@pytest.mark.parametrize('content', ['ls -la\nexited with code 0', 'git status\nexited with code 0'])
def test_sc03_commit_check_rejects_bare_commands(tmp_path, content):
    '''SC-03: ls or git status exiting 0 is not test verification.'''
    assert hive_enforcer.check_recent_tests(_a_transcript(tmp_path, content)) is False


def test_sc03_modo_siempre_force_ask_preserved():
    '''SC-03: the HITL shield constant still drives force_ask on Claude launches.'''
    assert 'HUMAN-IN-THE-LOOP SHIELD' in hive_enforcer.HITL_REASON


@pytest.mark.parametrize('command', _A_SECRET_COMMANDS)
def test_sc03_pre_hook_blocks_secret_reads_by_readers_and_interpreters(command):
    '''SC-03: grep, python, powershell, node, awk and sed reads of .env, .ssh, .pem or .key exit 2.'''
    code, err = _a_hook(command)
    assert code == l1_pre_tool_hook.BLOCK_EXIT_CODE
    assert err.startswith('Bash:1:1: [ERROR] L1PreToolHook: ')


@pytest.mark.parametrize('command', _A_SAFE_COMMANDS)
def test_sc02_pre_hook_allows_templates_and_temp_paths(command):
    '''SC-02: .env templates, temp pytest paths and ordinary commands stay allowed.'''
    assert _a_hook(command) == (0, '')


def test_sc03_ast_checker_enforces_markdown_heading_rules(tmp_path):
    '''SC-03 and SC-01: ## 1.1. heading rules block violations and pass clean files.'''
    rules = tmp_path / '.claude' / 'rules'
    rules.mkdir(parents=True)
    (rules / 'topology.md').write_text(_A_RULES, encoding='ascii')
    bad, good = tmp_path / 'bad.py', tmp_path / 'good.py'
    bad.write_text("print('x')\n", encoding='ascii')
    good.write_text('VALUE = 1\n', encoding='ascii')
    code, result = _a_ast(bad)
    assert code == 1 and result['checks']['topology_rules'] is False
    assert any('1.1' in error for error in result['errors'])
    code, result = _a_ast(good)
    assert code == 0 and result['checks']['topology_rules'] is True


def test_sc02_recall_suppresses_onboarding_alert_in_system_folder(tmp_path, monkeypatch):
    '''SC-02: a non-git folder outside HIVE_ROOT_DIR, ~/.gemini/config included, gets no onboarding alert.'''
    monkeypatch.setattr(hive_recall, 'HIVE_ROOT_DIR', str(tmp_path / 'hive'))
    config = tmp_path / 'config'
    config.mkdir()
    assert hive_recall.is_system_workspace(str(Path.home() / '.gemini' / 'config'))
    assert hive_recall.is_system_workspace(str(config))
    message = hive_recall.process_pre_invocation({'workspacePaths': [str(config)]})['injectSteps'][0]
    assert 'ONBOARDING REQUIRED' not in message['ephemeralMessage']


def test_sc01_recall_keeps_alerts_and_operational_lessons_inside_hive(tmp_path, monkeypatch):
    '''SC-01: projects inside HIVE_ROOT_DIR keep the alert check and receive operational lessons only.'''
    hive = tmp_path / 'hive'
    project = hive / 'Proj'
    project.mkdir(parents=True)
    monkeypatch.setattr(hive_recall, 'HIVE_ROOT_DIR', str(hive))
    assert hive_recall.is_system_workspace(str(project)) is False
    assert hive_recall.targets_hive_os(str(hive / 'scripts')) and not hive_recall.targets_hive_os(str(project))
    calls = []
    monkeypatch.setattr(hive_recall, 'get_lessons_summary', lambda include_meta=True: calls.append(include_meta) or [])
    hive_recall.process_pre_invocation({'workspacePaths': [str(project)]})
    hive_recall.process_pre_invocation({'workspacePaths': [str(hive / 'scripts')]})
    assert calls == [False, True]
    ledger = tmp_path / 'LESSONS.md'
    ledger.write_text('- [GOVERNANCE:SSOT] meta\n- [PLATFORM:WINDOWS] op\n- [OS:BOOT] meta2\n', encoding='ascii')
    assert hive_recall.get_lessons_summary.__name__ == '<lambda>'
    monkeypatch.undo()
    assert hive_recall.get_lessons_summary(str(ledger), include_meta=False) == ['- [PLATFORM:WINDOWS] op']
    assert len(hive_recall.get_lessons_summary(str(ledger))) == 3
    ledger.write_text('- [OS:BOOT] only meta\n', encoding='ascii')
    assert hive_recall.get_lessons_summary(str(ledger), include_meta=False) == ['- [OS:BOOT] only meta']


def test_sc01_enricher_injects_operational_lessons_into_project_orders(tmp_path):
    '''SC-01: orders targeting project code get operational lessons, not meta-OS lessons.'''
    manager = _a_manager(tmp_path, [('PLATFORM:WINDOWS', 'use LF'), ('UI_UX:CRAFT', 'tokens'),
                                    ('GOVERNANCE:SSOT', 'rules home'), ('EVOLUTION:EVAL', 'weekly audit')])
    orders = tmp_path / 'l1_orders.txt'
    enriched = l1_order_enricher.enrich_orders(str(orders), _a_orders('C:\\The_Hive\\DespiecePRO\\src\\a.ts'), manager)
    assert '[PLATFORM:WINDOWS] use LF' in enriched and '[UI_UX:CRAFT] tokens' in enriched
    assert 'GOVERNANCE:' not in enriched and 'EVOLUTION:' not in enriched


def test_sc02_enricher_keeps_meta_lessons_for_os_orders_and_empty_fallback(tmp_path):
    '''SC-02: OS-targeting orders and all-meta ledgers keep meta lessons (backwards compatible).'''
    manager = _a_manager(tmp_path, [('PLATFORM:WINDOWS', 'use LF'), ('GOVERNANCE:SSOT', 'rules home')])
    os_target = str(Path.home() / '.gemini' / 'antigravity' / 'hive_enforcer.py')
    enriched = l1_order_enricher.enrich_orders(str(tmp_path / 'a.txt'), _a_orders(os_target), manager)
    assert 'GOVERNANCE:SSOT' in enriched and 'PLATFORM:WINDOWS' in enriched
    meta_only = _a_manager(tmp_path / 'meta', [('OS:BOOT', 'heal first')])
    enriched = l1_order_enricher.enrich_orders(str(tmp_path / 'b.txt'), _a_orders('C:\\proj\\a.py'), meta_only)
    assert '[OS:BOOT] heal first' in enriched


_b_LAUNCHER_DIR = Path(os.environ.get(
    'HIVE_L1_LAUNCHER_DIR', str(Path.home() / '.gemini' / 'config' / 'skills' / 'l1-order-compiler' / 'scripts')))
_b_SECRETS = ('.env', '.env.local', '.env.production', 'config/.env.staging')
_b_TEMPLATES = ('.env.example', '.env.sample', '.env.template')
_b_ORDERS = ('<context>\nTask: Detox B\n</context>\n<invariants>\n- a\n</invariants>\n'
             '<invariants_post>\n- b\n</invariants_post>\n')


def _b_load(monkeypatch, name):
    if not (_b_LAUNCHER_DIR / (name + '.py')).is_file():
        pytest.skip(name + '.py not present at ' + str(_b_LAUNCHER_DIR))
    monkeypatch.syspath_prepend(str(_b_LAUNCHER_DIR))
    return importlib.import_module(name)


def _b_workspace(tmp_path, names):
    root = tmp_path / 'Proj'
    (root / '.scratchpad').mkdir(parents=True)
    for name in ('src/app.py',) + tuple(names):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text('LIVE=' + name + '\n', encoding='ascii')
    return root


def _b_snapshots(root):
    return sorted(p.name for p in (root / '.scratchpad' / 'snapshots').iterdir() if p.is_dir())


def _b_orders(*targets):
    return ('<task>\nEXECUTE: demo\nTARGETS:\n' + ''.join('- %s\n' % t for t in targets) + '</task>\n')


def _b_module(verdict='PASS', errors=()):
    report = {'verdict': verdict, 'errors': list(errors)}
    return SimpleNamespace(inspect_file=lambda path: report, verify_code_targets=lambda *a, **k: [])


def test_sc01_create_excludes_secrets_and_prunes_to_keep_latest(monkeypatch, tmp_path):
    '''SC-01: create() copies templates and code, never real .env files, and prunes beyond KEEP_LATEST.'''
    sm = _b_load(monkeypatch, 'snapshot_manager')
    root = _b_workspace(tmp_path, _b_SECRETS + _b_TEMPLATES)
    ids = [sm.create(str(root)) for _ in range(sm.KEEP_LATEST + 2)]
    assert _b_snapshots(root) == sorted(ids[-sm.KEEP_LATEST:])
    saved = root / '.scratchpad' / 'snapshots' / ids[-1]
    assert (saved / 'src' / 'app.py').is_file()
    assert all((saved / name).is_file() for name in _b_TEMPLATES)
    assert not any((saved / name).exists() for name in _b_SECRETS)


def test_sc02_templates_are_not_secrets(monkeypatch):
    '''SC-02: safe env templates stay ordinary files; every real env file is classified as a secret.'''
    sm = _b_load(monkeypatch, 'snapshot_manager')
    assert [sm.is_secret_env(name) for name in _b_TEMPLATES] == [False] * 3
    assert [sm.is_secret_env(os.path.normpath(name)) for name in _b_SECRETS] == [True] * 4
    assert not sm.is_secret_env('src/environment.py')


def test_sc03_clean_rollback_preserves_live_env(monkeypatch, tmp_path):
    '''SC-03: rollback(clean_untracked=True) keeps every live .env file yet removes other untracked files.'''
    sm = _b_load(monkeypatch, 'snapshot_manager')
    root = _b_workspace(tmp_path, ('.env', '.env.example'))
    snapshot_id = sm.create(str(root))
    (root / '.env.production').write_text('LIVE=prod\n', encoding='ascii')
    (root / 'src' / 'new.py').write_text('x = 1\n', encoding='ascii')
    (root / 'src' / 'app.py').write_text('broken\n', encoding='ascii')
    sm.rollback(str(root), snapshot_id, clean_untracked=True)
    assert (root / '.env').read_text(encoding='ascii') == 'LIVE=.env\n'
    assert (root / '.env.production').read_text(encoding='ascii') == 'LIVE=prod\n'
    assert not (root / 'src' / 'new.py').exists()
    assert (root / 'src' / 'app.py').read_text(encoding='ascii') == 'LIVE=src/app.py\n'


def test_sc03_rollback_to_oldest_kept_snapshot_survives_pruning(monkeypatch, tmp_path):
    '''SC-03: the pre-rollback snapshot never prunes the snapshot being restored.'''
    sm = _b_load(monkeypatch, 'snapshot_manager')
    root = _b_workspace(tmp_path, ())
    ids = [sm.create(str(root)) for _ in range(sm.KEEP_LATEST)]
    (root / 'src' / 'app.py').write_text('broken\n', encoding='ascii')
    sm.rollback(str(root), ids[0], clean_untracked=True)
    assert (root / 'src' / 'app.py').read_text(encoding='ascii') == 'LIVE=src/app.py\n'
    assert ids[0] in _b_snapshots(root)


def test_sc04_launcher_aborts_when_snapshot_fails(monkeypatch, tmp_path, capsys):
    '''SC-04: a failed snapshot aborts before execute(), logs FAIL telemetry and exits 2.'''
    launcher = _b_load(monkeypatch, 'l1_launcher')
    monkeypatch.setenv(tdb.ENV_DB, str(tmp_path / 'telemetry.db'))
    root = _b_workspace(tmp_path, ())
    (root / '.scratchpad' / 'l1_orders.txt').write_text(_b_ORDERS, encoding='ascii')

    def broken(workspace):
        raise OSError('disk full')

    def forbidden(*args):
        raise AssertionError('execute() must not run without a snapshot')

    monkeypatch.setattr(launcher.snapshot_manager, 'create', broken)
    monkeypatch.setattr(launcher, 'execute', forbidden)
    assert launcher.main(['l1_launcher.py', str(root)]) == 2
    assert 'ERROR: snapshot creation failed; L1 run aborted before launch' in capsys.readouterr().err
    with closing(sqlite3.connect(str(tmp_path / 'telemetry.db'))) as conn:
        assert conn.execute('SELECT exit_code, status FROM runs').fetchall() == [(2, 'FAIL_EXIT_CODE')]


def test_sc01_clean_existing_target_passes_and_html_is_ui(monkeypatch, tmp_path):
    '''SC-01: an existing clean target yields no record; .html and .htm targets route to the UI gate.'''
    pv = _b_load(monkeypatch, 'l1_post_verify')
    root = _b_workspace(tmp_path, ())
    assert pv.verify_targets(str(root), _b_orders('src/app.py'), loader=lambda name, *a: _b_module()) == []
    assert all(pv.UI_GATE_MODULE in pv.verifier_names('page' + suffix) for suffix in ('.html', '.htm'))


@pytest.mark.parametrize('loader, expected', [
    (lambda name, *a: _b_module(), 'missing target file: '),
    (lambda name, *a: None, 'ast_checker verifier unavailable'),
    (lambda name, *a: SimpleNamespace(), 'ast_checker verifier failure: AttributeError'),
])
def test_sc04_post_verify_fails_closed(monkeypatch, tmp_path, loader, expected):
    '''SC-04: missing targets, unloadable verifiers and verifier crashes each yield a PostVerifyError.'''
    pv = _b_load(monkeypatch, 'l1_post_verify')
    root = _b_workspace(tmp_path, ())
    target = 'src/gone.py' if expected.startswith('missing') else 'src/app.py'
    records = pv.verify_targets(str(root), _b_orders(target), loader=loader)
    assert [r['error_type'] for r in records] == [pv.POST_VERIFY_ERROR]
    assert records[0]['message'].startswith(expected)


def test_sc03_red_team_critic_blocks_mode_collapse_and_os_bloat():
    '''SC-03: the critic carries both mandatory BLOCKER checks and stays compact.'''
    body = (Path.home() / '.claude' / 'agents' / 'red-team-critic.md').read_text(encoding='ascii')
    assert 'MODE_COLLAPSE / ZERO_BARRIER' in body and 'OS_BLOAT / ROI_SANITY' in body
    assert len(body.splitlines()) < 80


_C_NOW = datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc)
_C_SIG = 'PostVerifyError: missing_response_trace: SC-<n> has no explicit PASS verdict'
_C_TRACE = [(3, 'missing_response_trace: SC-01 has no explicit PASS verdict'),
            (3, 'missing_response_trace: SC-02 has no explicit PASS verdict')]
_C_CLEAN_HTML = ('<button class="btn" style="transition: opacity 180ms cubic-bezier(0.16, 1, 0.3, 1)">'
                 'Exportar despiece</button>\n')


def _c_stamp(days_ago):
    return (_C_NOW - timedelta(days=days_ago)).isoformat()


def _c_rules(path, text):
    return [item['rule'] for item in ui_quality_gate.scan_text(path, text)]


def _c_db(path, failures=(), disclaimers=()):
    """Seeds runs with failure rows (days_ago, message) and disclaimer rows (days_ago, phrase)."""
    rows, fails, phrases = [], [], []
    for index, (days, message) in enumerate(failures):
        rows.append(('f%d' % index, _c_stamp(days), 'Alpha', 't', 2, 'opus', 1.0, 1, 'FAIL', 0))
        fails.append(('f%d' % index, 'r.md', 1, 1, 'PostVerifyError', message))
    for index, (days, phrase) in enumerate(disclaimers):
        rows.append(('d%d' % index, _c_stamp(days), 'Alpha', 't', 2, 'opus', 1.0, 0, 'PASS', 1))
        phrases.append(('d%d' % index, phrase, 'x'))
    with closing(sqlite3.connect(str(path))) as conn:
        conn.executescript(telemetry_db.SCHEMA_SQL)
        conn.executemany('INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)', rows)
        conn.executemany('INSERT INTO test_failures (run_id, file, line, col, error_type, message) '
                         'VALUES (?, ?, ?, ?, ?, ?)', fails)
        conn.executemany('INSERT INTO disclaimers (run_id, phrase, context_snippet) VALUES (?, ?, ?)', phrases)
        conn.commit()
    return path


def _c_root(tmp_path, recovered_days_ago):
    """Builds a Hive root whose Alpha workspace recovered the missing_response_trace failure."""
    folder = tmp_path / 'root' / 'Alpha' / '.scratchpad' / 'recovery_diffs'
    folder.mkdir(parents=True)
    record = {'timestamp': _c_stamp(recovered_days_ago), 'task': 't', 'changed_count': 1,
              'recovered_from': 'l1_response.md:1:1: [FAIL] PostVerifyError: missing_response_trace: '
                                'SC-01 has no explicit PASS verdict', 'added_lines': [], 'removed_lines': []}
    (folder / '20261125T000000Z.json').write_text(json.dumps(record), encoding='ascii')
    return tmp_path / 'root'


def _c_report(root, db, since_days=None):
    return hive_retro.build_report(str(root), str(db), None, 2, 20, since_days=since_days, now=_C_NOW)


def test_sc01_clean_html_css_tsx_pass_and_html_is_walked(tmp_path):
    """SC-01: clean HTML/CSS/TSX pass the gate and .html/.htm files are collected from directories."""
    (tmp_path / 'index.html').write_text(_C_CLEAN_HTML, encoding='ascii')
    (tmp_path / 'legacy.htm').write_text(_C_CLEAN_HTML, encoding='ascii')
    (tmp_path / 'a.css').write_text(':root { --ink: #1c1917; }\n', encoding='ascii')
    (tmp_path / 'a.tsx').write_text("export const A = () => <p className='text-ink'>Cortes</p>;\n", encoding='ascii')
    report = ui_quality_gate.scan_paths([str(tmp_path)])
    names = sorted(Path(item['path']).name for item in report['results'])
    assert names == ['a.css', 'a.tsx', 'index.html', 'legacy.htm']
    assert report['verdict'] == 'PASS' and report['score'] == 1.0


def test_sc01_since_days_keeps_recent_history(tmp_path):
    """SC-01: a rolling window keeps recurring disclaimers stamped inside it."""
    db = _c_db(tmp_path / 't.db', disclaimers=[(1, 'not run'), (2, 'not run')])
    report = _c_report(_c_root(tmp_path, 30), db, since_days=14)
    assert [item['signature'] for item in report['recurring_candidates']] == ['not run']
    assert report['since_days'] == 14 and report['summary']['total_runs'] == 2


def test_sc02_allow_markers_pass_palette_and_copy():
    """SC-02: ui-gate-allow-palette and ui-gate-allow-copy lines are No-Ops."""
    assert _c_rules('a.css', '.x { color: #4f46e5; } /* ui-gate-allow-palette */\n') == []
    assert _c_rules('a.tsx', "<b className='from-indigo-500' /> {/* ui-gate-allow-palette */}\n") == []
    assert _c_rules('a.html', '<p>Powered by AI <!-- ui-gate-allow-copy --></p>\n') == []


def test_sc02_recovered_failure_without_recurrence_is_suppressed(tmp_path):
    """SC-02: a failure recovered at T with zero occurrences after T fires no stale PROMOTE."""
    db = _c_db(tmp_path / 't.db', failures=_C_TRACE)
    report = _c_report(_c_root(tmp_path, 1), db)
    assert report['recurring_candidates'] == [] and report['resolved_candidates_suppressed'] == 1
    assert report['top_failures'][0]['signature'] == _C_SIG


@pytest.mark.parametrize('path,text', [
    ('a.css', ':root { --transition: all 0.25s ease; }\n'),
    ('a.css', ':root { --transition-fast: all 0.25s ease; }\n'),
    ('a.tsx', "const s = { '--transition': 'all 1s' };\n"),
    ('a.html', '<div style="transition: all 1s">x</div>\n'),
])
def test_sc03_transition_all_custom_properties_flagged(path, text):
    """SC-03: custom properties and HTML inline styles with all-property transitions are rejected."""
    assert 'no_slop_transitions' in _c_rules(path, text)


@pytest.mark.parametrize('path,text', [('a.css', '.x { color: #%s; }\n' % hexa)
                                       for hexa in ui_quality_gate.SLOP_HEXES] + [
    ('a.css', '.x { color: #4F46E5; }\n'),
    ('a.tsx', "<div className='bg-gradient-to-r from-indigo-500 to-purple-600' />\n"),
    ('a.html', '<div class="via-violet-400">x</div>\n'),
    ('a.jsx', "<div className='to-violet-700' />\n"),
])
def test_sc03_ai_slop_palette_rejected(path, text):
    """SC-03: every generic indigo/purple/violet hex and gradient class is rejected in CSS/TSX/JSX/HTML."""
    assert 'no_ai_slop_palette' in _c_rules(path, text)


@pytest.mark.parametrize('phrase', ui_quality_gate.COPY_CLICHES)
@pytest.mark.parametrize('path', ['a.tsx', 'a.jsx', 'a.html', 'a.htm'])
def test_sc03_ai_copy_cliches_rejected(phrase, path):
    """SC-03: every AI marketing cliche is rejected case-insensitively in TSX/JSX/HTML."""
    assert 'no_ai_copy_slop' in _c_rules(path, '<h1>%s nuestro taller</h1>\n' % phrase.upper())
    assert 'no_ai_copy_slop' not in _c_rules('a.css', '/* %s */\n' % phrase)


def test_sc03_failure_recurring_after_recovery_stays_candidate(tmp_path):
    """SC-03: a failure that recurs strictly after its recovery keeps firing PROMOTE."""
    db = _c_db(tmp_path / 't.db', failures=_C_TRACE + [(0, _C_TRACE[0][1])])
    report = _c_report(_c_root(tmp_path, 1), db)
    assert [item['signature'] for item in report['recurring_candidates']] == [_C_SIG]
    assert report['resolved_candidates_suppressed'] == 0


def test_sc03_since_days_window_drops_stale_history(tmp_path):
    """SC-03: --since-days excludes disclaimers older than the window; omitted reads all history."""
    db = _c_db(tmp_path / 't.db', disclaimers=[(40, 'not run'), (41, 'not run')])
    root = _c_root(tmp_path, 30)
    assert _c_report(root, db, since_days=14)['recurring_candidates'] == []
    assert len(_c_report(root, db)['recurring_candidates']) == 1
    assert hive_retro.build_parser().parse_args(['--since-days', '0']).since_days == 0
    with pytest.raises(SystemExit):
        hive_retro.build_parser().parse_args(['--since-days', '-1'])


def test_sc04_weekly_audit_ignores_stale_recovered_failure(tmp_path):
    """SC-04: weekly-audit uses a 14-day window and never locks on a recovered failure signature."""
    db = _c_db(tmp_path / 't.db', failures=_C_TRACE)
    root = _c_root(tmp_path, 1)
    home = tmp_path / 'home'
    home.mkdir()
    report = hive_eval.weekly_audit(str(root), str(home), str(db))
    assert report['retro']['since_days'] == hive_eval.RETRO_WINDOW_DAYS == 14
    assert report['retro']['resolved_candidates_suppressed'] == 1
    assert not [line for line in report['findings'] if 'missing_response_trace' in line]
    assert hive_eval.build_parser().parse_args(['weekly-audit', '--since-days', '0']).since_days == 0


def test_sc04_prompt_and_docstring_hygiene():
    """SC-04: scenario_gate drops the obsolete mirror text and CLAUDE.md keeps one gated duplicate at most."""
    doc = scenario_gate.__doc__ or ''
    assert doc and 'byte-identical' not in doc and 'mirror' not in doc
    report = hive_eval_cases.audit_prompts(str(Path.home()))
    claude = str(Path.home() / '.claude' / 'CLAUDE.md')
    assert len([item for item in report['gated_duplicates'] if item['path'] == claude]) <= 1
