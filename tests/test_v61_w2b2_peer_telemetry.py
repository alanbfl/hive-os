'''W2b-2 tests: hive_peer_telemetry peer_rounds, (tool, rule_code) defect_sigs, fail-open writes,
worktree subproject resolution, purge-synthetic preservation, conftest isolation and hive_retro peer_summary
(SC-01..SC-04).'''
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import hive_peer_telemetry as hpt
import hive_rate_limit
import hive_retro
import hive_team
import hive_team_audit
import hive_team_finish
import hive_team_worktree
import telemetry_db
from hive_team_git import TeamError


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(['git', '-C', str(cwd)] + list(args), capture_output=True, text=True, check=True).stdout


def make_team_repo(path: Path, branch: str = 'team/demo') -> Path:
    path.mkdir(parents=True, exist_ok=True)
    git(path, 'init', '-q', '-b', 'main')
    git(path, 'config', 'user.email', 'test@hive.local')
    git(path, 'config', 'user.name', 'Hive Tester')
    (path / 'app.py').write_text('def ok():\n    return 1\n', encoding='ascii')
    git(path, 'add', '.')
    git(path, 'commit', '-q', '-m', 'init')
    if branch != 'main':
        git(path, 'checkout', '-q', '-b', branch)
    return path


def ok_json(text: str = 'All clear.\n\nVERDICT: AGREE\n\n## Resumen para Alan\nListo.', cost: float = 0.25) -> str:
    return json.dumps({'session_id': '11111111-2222-3333-4444-555555555555', 'result': text, 'total_cost_usd': cost,
                       'is_error': False})


def rate_limit_json(resets_at: int, kind: str = 'five_hour') -> str:
    return json.dumps({
        'session_id': '11111111-2222-3333-4444-555555555555', 'is_error': True, 'total_cost_usd': 0,
        'duration_api_ms': 0, 'result': "You've hit your 5-hour limit",
        'quotaLimits': {'status': 'rejected', 'resetsAt': resets_at, 'rateLimitType': kind},
    })


def test_sc01_defect_signature_extraction_matrix():
    samples = [
        ('a.py:1:1: [FAIL] [ARBITER:ruff] F401 unused import', 'ruff:F401'),
        ('a.py:1:1: [FAIL] [ARBITER:ruff] PLR0913 too many args', 'ruff:PLR0913'),
        ('a.py:1:1: [FAIL] [ARBITER:ruff] SyntaxError: invalid syntax', 'ruff:SyntaxError'),
        ('a.py:1:1: [FAIL] [ARBITER:pyright] Bad type (reportArgumentType)', 'pyright:reportArgumentType'),
        ('a.py:1:1: [FAIL] [ARBITER:pyright] Generic fail without rule', 'pyright:other'),
        ('a.ts:2:3: [FAIL] [ARBITER:tsc] TS2322: Type string is not assignable', 'tsc:TS2322'),
        ('a.tsx:1:1: [FAIL] [ARBITER:ui_quality_gate] a.tsx:4:1: [UI_GATE] no_native_dialogs: forbidden',
         'ui_quality_gate:no_native_dialogs'),
        ('a.css:1:1: [FAIL] [ARBITER:ui_quality_gate] a.css:2:1: [UI_GATE] RAW_HEX: bad', 'ui_quality_gate:RAW_HEX'),
        ('a.py:1:1: [FAIL] [ARBITER:ast_checker] line_limit: 512 lines, limit is under 500', 'ast_checker:line_limit'),
        ('a.py:1:1: [FAIL] [ARBITER:ast_checker] pure_ascii: byte 0xc3 at line 2 column 1', 'ast_checker:pure_ascii'),
        ('a.py:1:1: [FAIL] [ARBITER:ast_checker] missing target file: a.py', 'ast_checker:missing_file'),
        ('a.py:1:1: [FAIL] [ARBITER:test_ratchet] existing test removed: test_x', 'test_ratchet:removed'),
        ('a.py:1:1: [FAIL] [ARBITER:test_ratchet] existing test disabled or skipped: test_y', 'test_ratchet:skipped'),
        ('a.py:1:1: [FAIL] [ARBITER:pytest] AssertionError: assert 1 == 2', 'pytest:AssertionError'),
        ('a.py:1:1: [FAIL] [ARBITER:pytest] ValueError: wrapped KeyError inside', 'pytest:ValueError'),
        ('a.py:1:1: [FAIL] [ARBITER:pytest] pytest exit 1: 1 failed', 'pytest:exit_nonzero'),
        ('a.py:1:1: [FAIL] [ARBITER:ruff] launch failed: Access is denied', 'ruff:launch_failed'),
        ('a.py:1:1: [FAIL] [ARBITER:timeout] pyright exceeded 300 seconds', 'timeout:pyright'),
        ('a.py:1:1: [FAIL] [ARBITER:missing_tool] ruff binary not found', 'missing_tool:ruff'),
        ('ws:1:1: [FAIL] [ARBITER:workspace] workspace directory not found', 'workspace:not_found'),
        ('t.py:5:1: [FAIL] [TEST_INTEGRITY:ASSERTION_DROP] test_a effective assertions 2 -> 1',
         'test_integrity:ASSERTION_DROP'),
        ('ws:1:1: [FAIL] [SUITE:SUITE_FAILED] command pytest: failing: tests.a::test_1', 'suite:SUITE_FAILED'),
        ('arbiter verdict FAIL', 'arbiter:verdict_fail'),
        ('unstructured failure line', 'unknown:other'),
    ]
    for line, expected in samples:
        assert hpt.extract_defect_signature(line) == expected
    assert hpt.extract_defect_signature('   ') is None
    many = ['a.py:1:1: [FAIL] [ARBITER:ruff] E%03d msg' % i for i in range(80)]
    sigs = hpt.extract_defect_signatures(many)
    assert len(sigs) == hpt.MAX_SIGS
    long_line = 'a.py:1:1: [FAIL] [ARBITER:ui_quality_gate] a.tsx:1:1: [UI_GATE] ' + ('A' * 120) + ': msg'
    long_sig = hpt.extract_defect_signature(long_line)
    assert long_sig is not None and len(long_sig) <= hpt.MAX_SIG_LEN and long_sig.isascii()


def test_sc01_resolve_subproject_from_linked_worktrees(tmp_path):
    for primary_name, wt_name in (('scripts', 'scripts-w2b2'), ('crypto', 'crypto-refactor')):
        primary = make_team_repo(tmp_path / primary_name, branch='main')
        wt = tmp_path / '.worktrees' / wt_name
        git(primary, 'worktree', 'add', '-q', '-b', 'team/wt-' + wt_name, str(wt))
        assert hpt.resolve_subproject(str(wt)) == primary_name
        assert hpt.resolve_subproject(str(primary)) == primary_name
    plain = tmp_path / 'standalone_dir'
    plain.mkdir()
    assert hpt.resolve_subproject(str(plain)) == 'standalone_dir'


def test_sc01_discuss_logs_normal_duplicate_429_and_post_run_dead_loop(tmp_path):
    ws = make_team_repo(tmp_path / 'alpha')
    brief = ws / '.scratchpad' / 'brief.md'
    brief.parent.mkdir(parents=True, exist_ok=True)
    brief.write_text('Review brief\n', encoding='ascii')
    hive_team.start_session(str(ws), 'collaborative', max_rounds=6)

    def ok_runner(argv, prompt, env, cwd):
        return 0, ok_json(cost=0.42), ''

    code, res = hive_team.discuss_peer(str(ws), str(brief), model='sonnet', runner=ok_runner,
                                       enforce_hunk_citations=False)
    assert code == 0 and res['verdict'] == 'AGREE'

    # Post-run 429 and duplicate post-run 429 both ran Claude -> both log rate_limit rows.
    t_now = 1796160000.0
    reset_ts = int(t_now) + 3600

    def rl_runner(argv, prompt, env, cwd):
        return 1, rate_limit_json(reset_ts, 'five_hour'), ''

    code1, res1 = hive_team.discuss_peer(str(ws), str(brief), model='opus', runner=rl_runner, now_epoch=t_now)
    assert code1 == hive_team.EXIT_RATE_LIMIT and res1['duplicate'] is False
    # Clear shared quota to force a second real runner hit with the same (type, resets_at) -> duplicate=True.
    hive_rate_limit.clear_quota(hive_rate_limit.resolve_quota_path())
    state = hive_team.load_session(str(ws))
    assert state is not None
    state['status'] = hive_team.STATUS_ACTIVE
    hive_team.save_session(str(ws), state)
    code2, res2 = hive_team.discuss_peer(str(ws), str(brief), model='opus', runner=rl_runner, now_epoch=t_now + 10)
    assert code2 == hive_team.EXIT_RATE_LIMIT and res2['duplicate'] is True

    # Post-run dead loop (3rd identical arbiter fail on edit round) DID run Claude -> must log discuss row.
    hive_rate_limit.clear_quota(hive_rate_limit.resolve_quota_path())
    state = hive_team.load_session(str(ws))
    assert state is not None
    state['status'] = hive_team.STATUS_ACTIVE
    state['consecutive_same_errors'] = 2
    failing = ['a.py:1:1: [FAIL] [ARBITER:ruff] F401 unused']
    state['last_error_sig'] = hive_team.failure_signature(failing)
    hive_team.save_session(str(ws), state)
    code3, res3 = hive_team.discuss_peer(
        str(ws), str(brief), model='opus', allow_edits=True, arbiter_files=[str(ws / 'app.py')],
        runner=ok_runner, arbiter=lambda _w, _f: {'verdict': 'FAIL', 'findings': failing},
        live_guard=(ws, ws / '.scratchpad'))
    assert code3 == hive_team.EXIT_DEAD_LOOP and res3['status'] == hive_team.STATUS_DEAD_LOOP

    rows = hpt.load_peer_rounds_readonly(os.environ['HIVE_TELEMETRY_DB'])
    assert len(rows) == 4
    kinds = [r['event_kind'] for r in rows]
    assert kinds.count('discuss') == 2 and kinds.count('rate_limit') == 2
    assert any(r['cost_usd'] == pytest.approx(0.42) and r['model'] == 'sonnet' and r['branch'] == 'team/demo'
               for r in rows)
    assert any('ruff:F401' in r['defect_sigs'] and r['arbiter_verdict'] == 'FAIL' for r in rows)
    assert sum(1 for r in rows if r['event_kind'] == 'rate_limit' and r['defect_sigs'] == ['rate_limit:five_hour']) == 2


def test_sc02_pre_run_guards_log_zero_rows(tmp_path):
    ws = make_team_repo(tmp_path / 'noop_ws')
    brief = ws / '.scratchpad' / 'brief.md'
    brief.parent.mkdir(parents=True, exist_ok=True)
    brief.write_text('Brief\n', encoding='ascii')

    # 1) Pre-cooldown fast-fail (apply_pre_cooldown sets pre_cooldown=True)
    t_now = 1796160000.0
    hive_team.start_session(str(ws), 'collaborative', max_rounds=6)
    quota = hive_rate_limit.build_limit_record('five_hour', int(t_now) + 1800, 'hit limit', 'stdout_json', t_now)
    hive_rate_limit.save_quota(hive_rate_limit.resolve_quota_path(), quota)
    code, res = hive_team.discuss_peer(str(ws), str(brief), now_epoch=t_now + 5)
    assert code == hive_team.EXIT_RATE_LIMIT and res.get('pre_cooldown') is True
    hive_rate_limit.clear_quota(hive_rate_limit.resolve_quota_path())

    # 2) SESSION_NOT_ACTIVE (STOPPED)
    hive_team.stop_session(str(ws), 'done')
    assert hive_team.discuss_peer(str(ws), str(brief))[0] == hive_team.EXIT_NOT_ACTIVE

    # 3) PAUSED_LIMIT (current_round >= max_rounds)
    hive_team.start_session(str(ws), 'collaborative', max_rounds=1)
    st = hive_team.load_session(str(ws))
    assert st is not None
    st['current_round'] = 1
    hive_team.save_session(str(ws), st)
    assert hive_team.discuss_peer(str(ws), str(brief))[0] == hive_team.EXIT_LIMIT

    # 4) Pre-run PAUSED_DEAD_LOOP (consecutive_same_errors >= 3 before spawning Claude)
    hive_team.start_session(str(ws), 'collaborative', max_rounds=6)
    st = hive_team.load_session(str(ws))
    assert st is not None
    st['consecutive_same_errors'] = 3
    hive_team.save_session(str(ws), st)
    assert hive_team.discuss_peer(str(ws), str(brief))[0] == hive_team.EXIT_DEAD_LOOP

    # 5) Usage error (TeamError)
    with pytest.raises(TeamError):
        hive_team.discuss_peer(str(ws), str(brief), model='invalid_model')

    assert hpt.load_peer_rounds_readonly(os.environ['HIVE_TELEMETRY_DB']) == []


def test_sc01_audit_and_finish_log_and_exclude_suite_warnings(tmp_path):
    ws = make_team_repo(tmp_path / 'beta')
    (ws / 'app.py').write_text('def ok():\n    return 2\n', encoding='ascii')
    git(ws, 'add', 'app.py')
    git(ws, 'commit', '-q', '-m', 'change')
    hive_team.start_session(str(ws), 'collaborative', max_rounds=6)

    c_hollow, r_hollow = hive_team_audit.record_audit(str(ws), 'AGREE', ['app.py'], 'no line citation', base='main')
    assert c_hollow == 1 and r_hollow['verdict'] == 'HOLLOW_AUDIT'
    c_ok, r_ok = hive_team_audit.record_audit(str(ws), 'AGREE', ['app.py'], 'checked app.py:2 return value', base='main')
    assert c_ok == 0 and r_ok['verdict'] == 'AUDIT_RECORDED'

    c_fin, r_fin = hive_team_finish.finish_team_branch(
        str(ws), merge=False, base_branch='main',
        arbiter=lambda _w, _f: {'verdict': 'PASS', 'findings': []},
        suite_runner=lambda _w, _b, _a: {
            'verdict': 'PASS', 'findings': [],
            'warnings': ['ws:1:1: [WARN] [SUITE:FLAKY] flaky test retried'], 'skipped_count': 0})
    assert c_fin == 0 and r_fin['verdict'] == 'READY_FOR_MERGE'

    c_fail, r_fail = hive_team_finish.finish_team_branch(
        str(ws), merge=False, base_branch='main',
        arbiter=lambda _w, _f: {'verdict': 'FAIL', 'findings': [
            'app.py:2:1: [FAIL] [ARBITER:pyright] Type error (reportGeneralTypeIssues)']})
    assert c_fail == 1 and r_fail['verdict'] == 'ARBITER_FAILED'

    c_suite, r_suite = hive_team_finish.finish_team_branch(
        str(ws), merge=False, base_branch='main',
        arbiter=lambda _w, _f: {'verdict': 'PASS', 'findings': []},
        suite_runner=lambda _w, _b, _a: {
            'verdict': 'FAIL',
            'findings': ['ws:1:1: [FAIL] [SUITE:SUITE_FAILED] command pytest: failing: tests.a::test_1'],
            'warnings': ['ws:1:1: [WARN] [SUITE:FLAKY] retried'], 'skipped_count': 0})
    assert c_suite == 1 and r_suite['verdict'] == 'SUITE_FAILED'

    rows = hpt.load_peer_rounds_readonly(os.environ['HIVE_TELEMETRY_DB'])
    assert len(rows) == 5
    by_verdict = {r['verdict']: r for r in rows}
    assert by_verdict['HOLLOW_AUDIT']['defect_sigs'] == ['audit:hollow']
    assert by_verdict['AGREE']['event_kind'] == 'audit' and by_verdict['AGREE']['model'] == 'gemini'
    assert by_verdict['READY_FOR_MERGE']['defect_sigs'] == []
    assert by_verdict['ARBITER_FAILED']['defect_sigs'] == ['pyright:reportGeneralTypeIssues']
    assert by_verdict['SUITE_FAILED']['suite_verdict'] == 'FAIL'
    assert by_verdict['SUITE_FAILED']['defect_sigs'] == ['suite:SUITE_FAILED']


def test_sc01_discuss_logs_runner_failed_hollow_tamper_and_weekly_cap(tmp_path):
    ws = make_team_repo(tmp_path / 'variants')
    (ws / 'app.py').write_text('def ok():\n    return 9\n', encoding='ascii')
    brief = ws / '.scratchpad' / 'brief.md'
    brief.parent.mkdir(parents=True, exist_ok=True)
    brief.write_text('Brief\n', encoding='ascii')
    hive_team.start_session(str(ws), 'collaborative', max_rounds=6)

    c_rf, r_rf = hive_team.discuss_peer(str(ws), str(brief), model='sonnet', runner=lambda _a, _p, _e, _c: (1, '', 'boom'))
    assert c_rf == 1 and r_rf['verdict'] == 'RUNNER_FAILED'

    c_hr, r_hr = hive_team.discuss_peer(str(ws), str(brief), model='sonnet',
                                        runner=lambda _a, _p, _e, _c: (0, ok_json('No citations.\nVERDICT: AGREE'), ''),
                                        enforce_hunk_citations=True)
    assert c_hr == 1 and r_hr['verdict'] == 'HOLLOW_REVIEW'

    live_hooks = tmp_path / 'live_hooks'
    live_hooks.mkdir()
    (live_hooks / 'h.py').write_text('x = 1\n', encoding='ascii')

    def tamper_runner(_a, _p, _e, _c):
        (live_hooks / 'h.py').write_text('x = 2\n', encoding='ascii')
        return 0, ok_json(), ''

    c_tm, r_tm = hive_team.discuss_peer(str(ws), str(brief), model='opus', allow_edits=True, runner=tamper_runner,
                                        live_guard=(ws, live_hooks))
    assert c_tm == 1 and r_tm['verdict'] == 'TAMPER_DETECTED'

    t_now = 1796160000.0
    c_wk, r_wk = hive_team.discuss_peer(str(ws), str(brief), model='opus', now_epoch=t_now,
                                        runner=lambda _a, _p, _e, _c: (1, rate_limit_json(int(t_now) + 86400, 'seven_day'), ''))
    assert c_wk == hive_team.EXIT_WEEKLY_CAP and r_wk['verdict'] == hive_team.STATUS_WEEKLY_CAP

    rows = hpt.load_peer_rounds_readonly(os.environ['HIVE_TELEMETRY_DB'])
    by_v = {r['verdict']: r for r in rows}
    assert set(by_v.keys()) == {'RUNNER_FAILED', 'HOLLOW_REVIEW', 'TAMPER_DETECTED', 'PAUSED_WEEKLY_CAP'}
    assert by_v['PAUSED_WEEKLY_CAP']['event_kind'] == 'rate_limit'
    assert by_v['PAUSED_WEEKLY_CAP']['defect_sigs'] == ['rate_limit:seven_day']


def _stat_sig(path: Path):
    if not path.exists():
        return None
    st = path.stat()
    return (st.st_size, st.st_mtime_ns)


def test_sc03_purge_synthetic_preserves_peer_rounds_and_conftest_isolates(tmp_path):
    db = os.environ['HIVE_TELEMETRY_DB']
    default_path = Path(telemetry_db.DEFAULT_DB).resolve()
    assert Path(db).resolve() != default_path
    before_default = _stat_sig(default_path)
    telemetry_db.record_run('tmpabcdef12', 'sonnet', 1.2, 0, 'PASS', db_path=db)
    telemetry_db.record_run('scripts', 'opus', 2.5, 0, 'PASS', db_path=db)
    hpt.record_peer_round(str(tmp_path / 'scripts'), 'discuss', 'AGREE', model='opus', cost_usd=0.5,
                          defect_sigs=['ruff:F401'], subproject='scripts')
    hpt.record_peer_round(str(tmp_path / 'tmpabcdef12'), 'discuss', 'REVISE', model='sonnet', cost_usd=0.1,
                          defect_sigs=['pyright:reportArgumentType'], subproject='tmpabcdef12')
    assert _stat_sig(default_path) == before_default

    result = telemetry_db.purge_synthetic(db_path=db, apply=True)
    assert result['mode'] == 'applied' and result['deleted']['runs'] == 1
    assert len(telemetry_db.get_history(limit=10, db_path=db)) == 1
    preserved = hpt.load_peer_rounds_readonly(db)
    assert len(preserved) == 2
    assert {r['subproject'] for r in preserved} == {'scripts', 'tmpabcdef12'}


def test_sc01_and_sc02_hive_retro_peer_summary_and_legacy_db(tmp_path):
    root = tmp_path / 'hive'
    root.mkdir()
    missing_db = str(tmp_path / 'absent.db')
    rep_missing = hive_retro.build_report(str(root), missing_db, None, 2, 20)
    assert not Path(missing_db).exists()
    assert rep_missing['peer_summary']['total_events'] == 0
    assert set(rep_missing['summary'].keys()) == {
        'total_runs', 'pass_count', 'fail_count', 'success_rate',
        'disclaimer_violations', 'recovery_count', 'diff_count', 'corrupt_diffs'}

    # Legacy DB with runs table only (no peer_rounds table)
    legacy_db = str(tmp_path / 'legacy.db')
    telemetry_db.record_run('scripts', 'sonnet', 1.0, 0, 'PASS', db_path=legacy_db)
    rep_legacy = hive_retro.build_report(str(root), legacy_db, None, 2, 20)
    assert rep_legacy['peer_summary']['total_events'] == 0
    with sqlite3.connect(legacy_db) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert 'peer_rounds' not in tables

    # DB containing ONLY peer_rounds (no runs table!) + synthetic row + old row outside since_days
    peer_only_db = str(tmp_path / 'peer_only.db')
    hpt.record_peer_round(str(tmp_path / 'scripts'), 'discuss', 'REVISE', model='sonnet', cost_usd=0.3,
                          defect_sigs=['ruff:F401', 'pyright:reportArgumentType'], subproject='scripts',
                          db_path=peer_only_db)
    hpt.record_peer_round(str(tmp_path / 'scripts'), 'rate_limit', 'PAUSED_RATE_LIMIT', model='opus', cost_usd=0.0,
                          defect_sigs=['rate_limit:five_hour'], subproject='scripts', db_path=peer_only_db)
    hpt.record_peer_round(str(tmp_path / 'scripts'), 'discuss', 'REVISE', model='sonnet', cost_usd=0.2,
                          defect_sigs=['ruff:F401'], subproject='scripts', db_path=peer_only_db)
    hpt.record_peer_round(str(tmp_path / 'tmpzzzzzz99'), 'discuss', 'AGREE', model='sonnet', cost_usd=9.9,
                          defect_sigs=['ruff:F401'], subproject='tmpzzzzzz99', db_path=peer_only_db)
    old_id = hpt.record_peer_round(str(tmp_path / 'scripts'), 'discuss', 'AGREE', model='sonnet', cost_usd=5.0,
                                   defect_sigs=['tsc:TS2322'], subproject='scripts', db_path=peer_only_db)
    old_stamp = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat(timespec='microseconds')
    with sqlite3.connect(peer_only_db) as conn:
        conn.execute('UPDATE peer_rounds SET timestamp = ? WHERE id = ?', (old_stamp, old_id))
        conn.commit()

    rep = hive_retro.build_report(str(root), peer_only_db, 'scripts', 2, 20, since_days=14)
    ps = rep['peer_summary']
    assert ps['total_events'] == 3 and ps['rate_limit_hits'] == 1
    assert ps['total_cost_usd'] == pytest.approx(0.5)
    assert ps['top_defect_sigs'][0] == {'signature': 'ruff:F401', 'count': 2, 'subprojects': ['scripts']}
    assert rep['recurring_candidates'] == []
    text = hive_retro.format_text(rep)
    assert 'peer_rounds: total=3 rate_limits=1' in text and 'peer_defect: ruff:F401 count=2' in text

    rep_all = hive_retro.build_report(str(root), peer_only_db, None, 2, 20, include_synthetic=True)
    assert rep_all['peer_summary']['total_events'] == 5


def test_sc04_fail_open_on_unwritable_db_and_extractor_exception(tmp_path, monkeypatch, capsys):
    ws = make_team_repo(tmp_path / 'gamma')
    brief = ws / '.scratchpad' / 'brief.md'
    brief.parent.mkdir(parents=True, exist_ok=True)
    brief.write_text('Brief\n', encoding='ascii')
    hive_team.start_session(str(ws), 'collaborative', max_rounds=6)

    # 1) Unwritable DB path (directory) must not break discuss or finish
    bad_dir = tmp_path / 'db_is_dir'
    bad_dir.mkdir()
    monkeypatch.setenv('HIVE_TELEMETRY_DB', str(bad_dir))
    code, res = hive_team.discuss_peer(str(ws), str(brief), model='sonnet',
                                       runner=lambda _a, _p, _e, _c: (0, ok_json(), ''),
                                       enforce_hunk_citations=False)
    assert code == 0 and res['verdict'] == 'AGREE'
    assert 'peer_rounds write skipped' in capsys.readouterr().err

    # 2) Corrupt DB file fails open quickly without breaking discuss
    corrupt = tmp_path / 'corrupt.db'
    corrupt.write_bytes(b'not a valid sqlite database header!!')
    monkeypatch.setenv('HIVE_TELEMETRY_DB', str(corrupt))
    t0 = time.monotonic()
    c_cor, r_cor = hive_team.discuss_peer(str(ws), str(brief), model='sonnet',
                                          runner=lambda _a, _p, _e, _c: (0, ok_json(), ''),
                                          enforce_hunk_citations=False)
    assert c_cor == 0 and r_cor['verdict'] == 'AGREE' and (time.monotonic() - t0) < 2.5
    assert 'peer_rounds write skipped' in capsys.readouterr().err

    # 3) Locked DB (BEGIN EXCLUSIVE) times out within ~2.5s and fails open
    locked = tmp_path / 'locked.db'
    hpt.record_peer_round(str(ws), 'discuss', 'AGREE', db_path=str(locked))
    holder = sqlite3.connect(str(locked), isolation_level=None)
    holder.execute('BEGIN EXCLUSIVE')
    try:
        monkeypatch.setenv('HIVE_TELEMETRY_DB', str(locked))
        t0 = time.monotonic()
        c_lck, r_lck = hive_team.discuss_peer(str(ws), str(brief), model='sonnet',
                                              runner=lambda _a, _p, _e, _c: (0, ok_json(), ''),
                                              enforce_hunk_citations=False)
        elapsed = time.monotonic() - t0
    finally:
        holder.execute('ROLLBACK')
        holder.close()
    assert c_lck == 0 and r_lck['verdict'] == 'AGREE' and elapsed < 5.0
    assert 'peer_rounds write skipped' in capsys.readouterr().err

    # 4) Unavailable telemetry_db with HIVE_TELEMETRY_DB unset skips write without guessing path
    monkeypatch.delenv('HIVE_TELEMETRY_DB', raising=False)
    monkeypatch.setitem(sys.modules, 'telemetry_db', None)
    assert hpt.record_peer_round_safe(workspace=str(ws), event_kind='discuss', verdict='AGREE') is None
    assert 'peer_rounds write skipped' in capsys.readouterr().err

    # 5) Unexpected TypeError inside extractor must not break finish
    monkeypatch.setattr(hpt, 'extract_defect_signatures', lambda _f: (_ for _ in ()).throw(TypeError('boom')))
    c_fin, r_fin = hive_team_finish.finish_team_branch(str(ws), merge=False, base_branch='main')
    assert c_fin == 0 and r_fin['verdict'] == 'READY_FOR_MERGE'
    assert 'trace_finish skipped' in capsys.readouterr().err


def test_sc03_security_list_and_reexport_identity():
    assert 'hive_peer_telemetry.py' in hive_team_worktree.HIVE_SECURITY_FILES
    assert hive_team.finish_team_branch is hive_team_finish.finish_team_branch
    assert hive_team_finish.finish_team_branch.__module__ == 'hive_team_finish'
    assert len((SCRIPTS / 'hive_team.py').read_text(encoding='utf-8').splitlines()) < 435
    assert len((SCRIPTS / 'hive_peer_telemetry.py').read_text(encoding='utf-8').splitlines()) < 400
