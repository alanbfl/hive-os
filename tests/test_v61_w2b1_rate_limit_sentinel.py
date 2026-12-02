'''Tests for Hive OS v6.1 W2b-1 (SC-01..SC-04): 429/resetsAt classification, account-wide quota cooldown,
is_error exit-0 handling, resumed-session recency guard, stop_sentinel discuss_attempts.json tracking,
autonomous breaker statuses and tamper protection.'''
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

import hive_governance as hgov
import hive_peer_mode as hpm
import hive_project as hproj
import hive_rate_limit as hrl
import hive_team
import hive_team_worktree as htw
import hive_worktree_guard as hwg
import stop_sentinel
import telemetry_db

RESUMEN = ('El plan tiene un defecto real en el manejo del limite y requiere aislar la cuota por cuenta.')
PEER_REPLY = '## Revision\nDetalle tecnico.\n\nVERDICT: REVISE\n\n## Resumen para Alan\n' + RESUMEN + '\n'
NOW = 1796159465.0
RESET_5H = 1796163600
RESET_7D = 1796600000


def init_team_repo(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for args in (('init', '-b', 'main'), ('config', 'user.email', 't@example.com'), ('config', 'user.name', 'T')):
        subprocess.run(['git', '-C', str(folder), *args], check=True, capture_output=True)
    (folder / 'app.py').write_text('VALUE = 1\n', encoding='ascii')
    subprocess.run(['git', '-C', str(folder), 'add', 'app.py'], check=True, capture_output=True)
    subprocess.run(['git', '-C', str(folder), 'commit', '-m', 'init'], check=True, capture_output=True)
    subprocess.run(['git', '-C', str(folder), 'checkout', '-b', 'team/test'], check=True, capture_output=True)
    return folder


def write_brief(folder: Path, text: str = 'Review W2b-1 brief.') -> Path:
    path = folder / '.scratchpad' / 'brief.md'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='ascii')
    return path


def write_claude_jsonl(projects_dir: Path, workspace: Path, session_id: str, entries: list) -> Path:
    slug = hrl.workspace_slug(workspace)
    path = projects_dir / slug / (session_id + '.jsonl')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('\n'.join(json.dumps(item) for item in entries) + '\n', encoding='utf-8')
    return path


def real_429_jsonl_entries(session_id: str, rate_type: str = 'five_hour', resets_at: int | None = RESET_5H,
                           ts: str = '2026-12-01T21:11:04.879Z', msg: str = "You've hit your 5-hour limit") -> list:
    rl_info: dict = {'status': 'rejected', 'rateLimitType': rate_type, 'isUsingOverage': False}
    if resets_at is not None:
        rl_info['resetsAt'] = resets_at
    return [
        {'type': 'atis-latch', 'atis': '', 'sessionId': session_id},
        {'type': 'assistant', 'timestamp': ts, 'sessionId': session_id, 'error': 'rate_limit',
         'apiError': 'usage_limit_reached', 'apiErrorStatus': 429, 'isApiErrorMessage': True,
         'apiErrorParams': {'rate_limit_info': dict(rl_info)}, 'quotaLimits': dict(rl_info),
         'message': {'model': '<synthetic>', 'role': 'assistant', 'content': [{'type': 'text', 'text': msg}]}},
        {'type': 'last-prompt', 'lastPrompt': '[HIVE PEER TEAM DIRECTIVE]', 'sessionId': session_id},
        {'type': 'cost-state', 'sessionId': session_id, 'totalCostUSD': 0},
    ]


def ok_stdout(text: str = PEER_REPLY, session_id: str = 'sess-ok-12345678') -> str:
    return json.dumps({'result': text, 'session_id': session_id, 'is_error': False, 'total_cost_usd': 0.05,
                       'num_turns': 2})


def make_transcript(tmp_path: Path, final: str, commands: list[str]) -> Path:
    steps: list[dict] = [{'step_index': 0, 'type': 'USER_INPUT', 'content': 'ejecuta debate'}]
    for idx, cmd in enumerate(commands, start=1):
        steps.append({'step_index': idx, 'type': 'PLANNER_RESPONSE', 'content': 'None',
                      'tool_calls': [{'name': 'run_command', 'args': {'CommandLine': json.dumps(cmd)}}]})
    steps.append({'step_index': len(commands) + 1, 'type': 'PLANNER_RESPONSE', 'content': final, 'tool_calls': []})
    path = tmp_path / 'logs' / 'transcript.jsonl'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(''.join(json.dumps(s) + '\n' for s in steps), encoding='ascii')
    return path


def stop_payload(transcript: Path, workspaces: list[Path]) -> dict:
    return {'terminationReason': 'NO_TOOL_CALL', 'fullyIdle': True, 'continuationActive': False,
            'transcriptPath': str(transcript), 'workspacePaths': [str(w) for w in workspaces]}


def test_sc01_real_429_jsonl_five_hour_pause_and_auto_resume_grace(tmp_path: Path):
    '''SC-01: real v2.1.318 JSONL 429 pauses with exit 6, preserves peer_reply/session_id and auto-resumes at +60s.'''
    repo = init_team_repo(tmp_path / 'ws')
    brief = write_brief(repo)
    projects = tmp_path / 'claude_projects'
    stale = repo / '.scratchpad' / 'peer_reply.md'
    stale.write_text(PEER_REPLY, encoding='utf-8')
    hive_team.start_session(str(repo), 'collaborative')
    state = hive_team.load_session(str(repo))
    assert state is not None
    state['claude_session_id'] = 'sess-prior-0001'
    hive_team.save_session(str(repo), state)

    sid = '21a08657-8cdc-4847-b157-bcd75aa0bcc2'
    write_claude_jsonl(projects, repo, sid, real_429_jsonl_entries(sid, 'five_hour', RESET_5H))
    calls: list[list[str]] = []

    def runner_429(argv, _prompt, _env, _cwd):
        calls.append(argv)
        out = json.dumps({'duration_api_ms': 0, 'stop_reason': 'stop_sequence', 'session_id': sid,
                          'total_cost_usd': 0, 'is_error': True,
                          'result': "You've hit your 5-hour limit - resets 4:20pm"})
        return 1, out, ''

    code, res = hive_team.discuss_peer(str(repo), str(brief), runner=runner_429, projects_dir=projects, now_epoch=NOW)
    assert code == 6 and res['verdict'] == 'PAUSED_RATE_LIMIT' and res['rate_limit_type'] == 'five_hour'
    assert res['resets_at'] == RESET_5H and res['auto_resume'] is True and res['duplicate'] is False
    assert stale.read_text(encoding='utf-8') == PEER_REPLY
    saved = hive_team.load_session(str(repo))
    assert saved is not None and saved['status'] == 'PAUSED_RATE_LIMIT' and saved['current_round'] == 0
    assert saved['claude_session_id'] == 'sess-prior-0001'
    attempts = json.loads((repo / '.scratchpad' / 'discuss_attempts.json').read_text(encoding='ascii'))
    assert len(attempts) == 1 and attempts[0]['ok'] is False

    # Still blocked at resets_at + 59s (zero subprocess calls)
    code2, res2 = hive_team.discuss_peer(str(repo), str(brief), runner=runner_429, projects_dir=projects,
                                         now_epoch=RESET_5H + 59)
    assert code2 == 6 and res2['verdict'] == 'PAUSED_RATE_LIMIT' and len(calls) == 1

    # Auto-resumes at resets_at + 60s
    def runner_ok(argv, _prompt, _env, _cwd):
        calls.append(argv)
        return 0, ok_stdout(), ''

    code3, res3 = hive_team.discuss_peer(str(repo), str(brief), runner=runner_ok, projects_dir=projects,
                                         now_epoch=RESET_5H + 60)
    assert code3 == 0 and res3['verdict'] == 'REVISE' and res3['status'] == 'ACTIVE' and len(calls) == 2


@pytest.mark.parametrize(
    ('raw_type', 'resets_at', 'expected_status', 'expected_code', 'expected_auto'),
    [
        ('five_hour', RESET_5H, 'PAUSED_RATE_LIMIT', 6, True),
        ('seven_day', RESET_7D, 'PAUSED_WEEKLY_CAP', 7, False),
        ('seven_day_sonnet', RESET_7D, 'PAUSED_WEEKLY_CAP', 7, False),
        ('seven_day_opus', RESET_7D, 'PAUSED_WEEKLY_CAP', 7, False),
        ('unknown_bucket', RESET_5H, 'PAUSED_RATE_LIMIT', 6, False),
        ('five_hour', None, 'PAUSED_RATE_LIMIT', 6, False),
        ('five_hour', int(NOW) - 10, 'PAUSED_RATE_LIMIT', 6, False),
        ('five_hour', int(NOW) + 9 * 86400, 'PAUSED_RATE_LIMIT', 6, False),
    ],
)
def test_sc01_all_rate_limit_variants_exhaustive(tmp_path: Path, raw_type, resets_at, expected_status,
                                                 expected_code, expected_auto):
    '''SC-01: exhaustive coverage of every rateLimitType, missing resetsAt and implausible resetsAt.'''
    repo = init_team_repo(tmp_path / 'ws')
    brief = write_brief(repo)
    payload: dict = {'is_error': True, 'error': 'rate_limit', 'apiErrorStatus': 429,
                     'quotaLimits': {'status': 'rejected', 'rateLimitType': raw_type}}
    if resets_at is not None:
        payload['quotaLimits']['resetsAt'] = resets_at
    code, res = hive_team.discuss_peer(str(repo), str(brief), runner=lambda *_: (1, json.dumps(payload), ''),
                                       now_epoch=NOW)
    assert code == expected_code and res['verdict'] == expected_status and res['auto_resume'] is expected_auto
    if expected_auto:
        assert res['resets_at'] == resets_at
    elif resets_at is not None and (resets_at <= NOW or resets_at > NOW + 8 * 86400):
        assert res['resets_at'] is None


@pytest.mark.parametrize(
    ('text', 'expected_type', 'expected_status', 'expected_code'),
    [
        ("You've hit your 5-hour limit", 'five_hour', 'PAUSED_RATE_LIMIT', 6),
        ("You've hit your weekly limit - resets Thursday", 'seven_day', 'PAUSED_WEEKLY_CAP', 7),
        ('HTTP 429 usage_limit_reached on account', 'unknown', 'PAUSED_RATE_LIMIT', 6),
    ],
)
def test_sc01_text_only_fallback_never_invents_reset_and_is_manual(tmp_path: Path, text, expected_type,
                                                                   expected_status, expected_code):
    '''SC-01: plain text 429 fallback classifies cleanly with resets_at=None and auto_resume=False.'''
    repo = init_team_repo(tmp_path / 'ws')
    brief = write_brief(repo)
    code, res = hive_team.discuss_peer(str(repo), str(brief), runner=lambda *_: (1, '', text), now_epoch=NOW)
    assert code == expected_code and res['verdict'] == expected_status
    assert res['rate_limit_type'] == expected_type and res['resets_at'] is None and res['auto_resume'] is False


def test_sc02_account_wide_shared_quota_and_duplicate_noop(tmp_path: Path):
    '''SC-02: two workspaces share one account cooldown file; STOPPED/MERGED sessions are never overwritten.'''
    ws_a = init_team_repo(tmp_path / 'ws_a')
    ws_b = init_team_repo(tmp_path / 'ws_b')
    ws_stopped = init_team_repo(tmp_path / 'ws_stopped')
    brief_a, brief_b, brief_s = write_brief(ws_a), write_brief(ws_b), write_brief(ws_stopped)
    hive_team.start_session(str(ws_stopped), 'collaborative')
    hive_team.stop_session(str(ws_stopped), 'done')

    payload = json.dumps({'is_error': True, 'quotaLimits': {'status': 'rejected', 'rateLimitType': 'five_hour',
                                                            'resetsAt': RESET_5H}})
    code_a, res_a = hive_team.discuss_peer(str(ws_a), str(brief_a), runner=lambda *_: (1, payload, ''), now_epoch=NOW)
    assert code_a == 6 and res_a['verdict'] == 'PAUSED_RATE_LIMIT'

    # Workspace B fails fast without invoking claude
    b_calls: list[int] = []
    code_b, res_b = hive_team.discuss_peer(str(ws_b), str(brief_b),
                                           runner=lambda *_: (b_calls.append(1) or 0, ok_stdout(), ''),
                                           now_epoch=NOW + 10)
    assert code_b == 6 and res_b['verdict'] == 'PAUSED_RATE_LIMIT' and b_calls == []

    # Stopped workspace keeps STOPPED status and exits 3 (never overwritten by quota)
    code_s, res_s = hive_team.discuss_peer(str(ws_stopped), str(brief_s),
                                           runner=lambda *_: (0, ok_stdout(), ''), now_epoch=NOW + 10)
    assert code_s == 3 and res_s['verdict'] == 'SESSION_NOT_ACTIVE'
    assert (hive_team.load_session(str(ws_stopped)) or {})['status'] == 'STOPPED'

    # Duplicate 429 on ws_a after manual clear of quota file still flags duplicate=True against ws_a state
    state_a = hive_team.load_session(str(ws_a))
    assert state_a is not None
    state_a['status'] = 'ACTIVE'
    hive_team.save_session(str(ws_a), state_a)
    hrl.clear_quota(hrl.resolve_quota_path())
    code_dup, res_dup = hive_team.discuss_peer(str(ws_a), str(brief_a), runner=lambda *_: (1, payload, ''),
                                               now_epoch=NOW + 20)
    assert code_dup == 6 and res_dup['duplicate'] is True

    # After resets_at + 60s, ws_b auto-clears the shared quota and runs
    code_b2, res_b2 = hive_team.discuss_peer(str(ws_b), str(brief_b),
                                             runner=lambda *_: (b_calls.append(1) or 0, ok_stdout(), ''),
                                             now_epoch=RESET_5H + 60)
    assert code_b2 == 0 and res_b2['verdict'] == 'REVISE' and len(b_calls) == 1


def test_sc02_stop_sentinel_allows_on_failed_discuss_and_keeps_compat(tmp_path: Path):
    '''SC-02: failed discuss with stale peer_reply allows stop with 0 PEER_DEBATE_MISSED; absent log keeps compat.'''
    ws = tmp_path / 'proj'
    (ws / '.scratchpad').mkdir(parents=True)
    (ws / '.scratchpad' / 'peer_reply.md').write_text(PEER_REPLY, encoding='utf-8')
    cmd = 'python C:\\The_Hive\\scripts\\hive_team.py discuss ' + str(ws) + ' --brief brief.md'
    transcript = make_transcript(tmp_path, 'Claude alcanzo su limite de 5 horas hasta las 4:20pm.', [cmd])

    # Without discuss_attempts.json -> backward-compatible continue
    compat = stop_sentinel.decide(stop_payload(transcript, [ws]))
    assert compat['decision'] == 'continue' and 'VERBATIM PEER VOICE' in compat['reason']

    # With failed attempt recorded -> allows stop cleanly without PEER_DEBATE_MISSED
    hrl.record_attempt(ws, False, None, 'PAUSED_RATE_LIMIT')
    assert stop_sentinel.decide(stop_payload(transcript, [ws])) == {'decision': 'allow'}
    assert telemetry_db.get_peer_events(event_type='PEER_DEBATE_MISSED') == []


def test_sc03_old_429_in_resumed_jsonl_never_misclassifies_new_error(tmp_path: Path):
    '''SC-03: stale 429 in resumed session JSONL (old timestamp or followed by normal assistant) yields RUNNER_FAILED.'''
    repo = init_team_repo(tmp_path / 'ws')
    brief = write_brief(repo)
    projects = tmp_path / 'claude_projects'
    sid = 'resumed-sess-0001'

    # Case 1: old timestamp (< run_started - 5s)
    write_claude_jsonl(projects, repo, sid, real_429_jsonl_entries(
        sid, 'five_hour', RESET_5H, ts='2026-12-01T18:00:00Z'))
    out = json.dumps({'session_id': sid, 'is_error': True, 'result': 'network connection reset'})
    code, res = hive_team.discuss_peer(str(repo), str(brief), runner=lambda *_: (1, out, ''),
                                       projects_dir=projects, now_epoch=NOW)
    assert code == 1 and res['verdict'] == 'RUNNER_FAILED' and 'network connection reset' in res['detail']

    # Case 2: recent 429 followed by a normal assistant turn in the same session
    entries = real_429_jsonl_entries(sid, 'five_hour', RESET_5H, ts='2026-12-01T21:11:04Z')
    entries.append({'type': 'assistant', 'timestamp': '2026-12-01T21:11:05Z', 'sessionId': sid,
                    'message': {'role': 'assistant', 'content': [{'type': 'text', 'text': 'Recovered ok'}]}})
    write_claude_jsonl(projects, repo, sid, entries)
    code2, res2 = hive_team.discuss_peer(str(repo), str(brief), runner=lambda *_: (1, out, ''),
                                         projects_dir=projects, now_epoch=NOW)
    assert code2 == 1 and res2['verdict'] == 'RUNNER_FAILED'


def test_sc03_is_error_with_exit_zero_blocks_reply_write(tmp_path: Path):
    '''SC-03: is_error=true even on exit code 0 never writes peer_reply.md, increments round or emits PEER_REPLY.'''
    repo = init_team_repo(tmp_path / 'ws')
    brief = write_brief(repo)
    reply_file = repo / '.scratchpad' / 'peer_reply.md'
    reply_file.write_text('OLD REPLY\n', encoding='ascii')

    # Exit 0 + is_error + 429
    out_429 = json.dumps({'is_error': True, 'result': "You've hit your 5-hour limit",
                          'quotaLimits': {'status': 'rejected', 'rateLimitType': 'five_hour', 'resetsAt': RESET_5H}})
    code, res = hive_team.discuss_peer(str(repo), str(brief), runner=lambda *_: (0, out_429, ''), now_epoch=NOW)
    assert code == 6 and res['verdict'] == 'PAUSED_RATE_LIMIT'
    assert reply_file.read_text(encoding='ascii') == 'OLD REPLY\n'
    assert (hive_team.load_session(str(repo)) or {})['current_round'] == 0

    # Exit 0 + is_error + non-429
    hrl.clear_quota(hrl.resolve_quota_path())
    hive_team.start_session(str(repo), 'collaborative')
    out_err = json.dumps({'is_error': True, 'result': 'upstream timeout', 'session_id': 'bad-sess-9999'})
    code2, res2 = hive_team.discuss_peer(str(repo), str(brief), runner=lambda *_: (0, out_err, ''), now_epoch=NOW)
    assert code2 == 1 and res2['verdict'] == 'RUNNER_FAILED' and 'upstream timeout' in res2['detail']
    assert reply_file.read_text(encoding='ascii') == 'OLD REPLY\n'
    saved = hive_team.load_session(str(repo))
    assert saved is not None and saved['current_round'] == 0 and saved['claude_session_id'] is None


    # Long is_error reply with non-zero cost quoting 429 text must NOT pause account (R2)
    long_quote = ('Detailed review quoting the phrase "You\'ve hit your 5-hour limit" inside prose. ' * 8)
    out_quote = json.dumps({'is_error': True, 'total_cost_usd': 0.42, 'duration_api_ms': 4200, 'result': long_quote})
    code3, res3 = hive_team.discuss_peer(str(repo), str(brief), runner=lambda *_: (1, out_quote, ''), now_epoch=NOW)
    assert code3 == 1 and res3['verdict'] == 'RUNNER_FAILED'
    assert hrl.load_quota(hrl.resolve_quota_path()) is None


def test_sc03_stop_sentinel_mixed_attempts_multi_workspace_and_hollow_review(tmp_path: Path):
    '''SC-03: failed+succeeded, succeeded+failed, multi-workspace and HOLLOW_REVIEW all hold stop when Resumen omitted.'''
    ws_a = init_team_repo(tmp_path / 'ws_a')
    ws_b = init_team_repo(tmp_path / 'ws_b')
    (ws_a / '.scratchpad').mkdir(exist_ok=True)
    (ws_b / '.scratchpad').mkdir(exist_ok=True)
    (ws_a / '.scratchpad' / 'peer_reply.md').write_text(PEER_REPLY, encoding='utf-8')
    (ws_b / '.scratchpad' / 'peer_reply.md').write_text(PEER_REPLY, encoding='utf-8')
    cmd_a = 'python C:\\The_Hive\\scripts\\hive_team.py discuss ' + str(ws_a) + ' --brief b.md'
    cmd_b = 'python C:\\The_Hive\\scripts\\hive_team.py discuss ' + str(ws_b) + ' --brief b.md'

    # Failed then succeeded on ws_a (2 calls in turn)
    hrl.record_attempt(ws_a, False, None, 'PAUSED_RATE_LIMIT')
    hrl.record_attempt(ws_a, True, ws_a / '.scratchpad' / 'peer_reply.md', 'REVISE')
    t1 = make_transcript(tmp_path / 't1', 'Sin resumen.', [cmd_a, cmd_a])
    assert stop_sentinel.decide(stop_payload(t1, [ws_a]))['decision'] == 'continue'

    # Succeeded then failed on ws_a (2 calls in turn)
    hrl.record_attempt(ws_a, False, None, 'RUNNER_FAILED')
    t2 = make_transcript(tmp_path / 't2', 'Sin resumen.', [cmd_a, cmd_a])
    assert stop_sentinel.decide(stop_payload(t2, [ws_a]))['decision'] == 'continue'

    # Multi-workspace: ws_a succeeded (latest call ok), ws_b failed -> enforces ws_a reply
    hrl.record_attempt(ws_a, True, ws_a / '.scratchpad' / 'peer_reply.md', 'REVISE')
    hrl.record_attempt(ws_b, False, None, 'PAUSED_RATE_LIMIT')
    t3 = make_transcript(tmp_path / 't3', 'Sin resumen.', [cmd_a, cmd_b])
    res3 = stop_sentinel.decide(stop_payload(t3, [ws_a, ws_b]))
    assert res3['decision'] == 'continue' and str(ws_a) in res3['reason']

    # Untargeted fallback workspace (worktree flow: worktree failed, primary scripts has old ok=True or pre-W2b reply)
    wt_dir = init_team_repo(tmp_path / 'wt_failed')
    primary_with_log = init_team_repo(tmp_path / 'primary_logged')
    primary_legacy = init_team_repo(tmp_path / 'primary_legacy')
    for folder in (wt_dir, primary_with_log, primary_legacy):
        (folder / '.scratchpad').mkdir(exist_ok=True)
        (folder / '.scratchpad' / 'peer_reply.md').write_text(PEER_REPLY, encoding='utf-8')
    hrl.record_attempt(wt_dir, False, None, 'PAUSED_RATE_LIMIT')
    hrl.record_attempt(primary_with_log, True, primary_with_log / '.scratchpad' / 'peer_reply.md', 'AGREE')
    cmd_wt = 'python C:\\The_Hive\\scripts\\hive_team.py discuss ' + str(wt_dir) + ' --brief b.md'
    t5 = make_transcript(tmp_path / 't5', 'Claude alcanzo su limite de 5 horas.', [cmd_wt])
    assert stop_sentinel.decide(stop_payload(t5, [primary_with_log])) == {'decision': 'allow'}
    assert stop_sentinel.decide(stop_payload(t5, [primary_legacy])) == {'decision': 'allow'}

    # HOLLOW_REVIEW writes peer_reply.md and records ok=True
    (ws_b / 'app.py').write_text('VALUE = 2\n', encoding='ascii')
    brief_b = write_brief(ws_b)
    code_h, res_h = hive_team.discuss_peer(str(ws_b), str(brief_b), enforce_hunk_citations=True,
                                           runner=lambda *_: (0, ok_stdout(PEER_REPLY), ''), now_epoch=NOW)
    assert code_h == 1 and res_h['verdict'] == 'HOLLOW_REVIEW'
    attempts_b = json.loads((ws_b / '.scratchpad' / 'discuss_attempts.json').read_text(encoding='ascii'))
    assert attempts_b[-1]['ok'] is True and attempts_b[-1]['verdict'] == 'HOLLOW_REVIEW'
    t4 = make_transcript(tmp_path / 't4', 'Sin resumen.', [cmd_b])
    assert stop_sentinel.decide(stop_payload(t4, [ws_b]))['decision'] == 'continue'


def test_sc03_breaker_and_tamper_protections(tmp_path: Path):
    '''SC-03: new paused statuses open autonomous breaker; discuss_attempts.json and claude_quota.json are protected.'''
    for status in ('PAUSED_RATE_LIMIT', 'PAUSED_WEEKLY_CAP'):
        assert status in hpm.PAUSED_STATUSES
        assert hpm.breaker_open({'status': status, 'current_round': 0, 'max_rounds': 6}) is True

    attempts_path = str(tmp_path / 'ws' / '.scratchpad' / 'discuss_attempts.json')
    quota_path = str(tmp_path / '.scratchpad' / 'claude_quota.json')
    assert hpm.is_debate_record(attempts_path) is True
    assert hpm.debate_record_shell_violation('echo [] > ' + attempts_path) is not None
    assert hpm.debate_record_shell_violation('del .scratchpad\\DISCUS~1.JSO') is not None
    q_dec = hwg.evidence_file_decision(quota_path)
    assert q_dec is not None and q_dec['decision'] == 'deny'
    assert hwg.evidence_shell_violation('echo {} > ' + quota_path) is not None
    assert hwg.evidence_shell_violation('del .scratchpad\\CLAUDE~1.JSO') is not None
    assert hwg.evidence_shell_violation('git diff claude-fix~1 > notes.md') is None
    assert 'hive_rate_limit.py' in htw.HIVE_SECURITY_FILES

    # Hive OS linked scripts-* worktrees are exempt from product-subproject onboarding in commit_violation
    hive = tmp_path / 'hive_root'
    hive.mkdir()
    (hive / 'INFRASTRUCTURE.yml').write_text('nodes: []\n', encoding='ascii')
    wt = hive / '.worktrees' / 'scripts-w2b'
    (wt / '.git').mkdir(parents=True)
    prod = hive / 'unonboarded_app'
    (prod / '.git').mkdir(parents=True)
    assert hproj.is_hive_os_scripts(str(wt)) is True
    assert hgov.commit_violation('git -C ' + str(wt) + ' commit -m "ok"', str(hive)) is None
    assert hgov.commit_violation('git -C ' + str(prod) + ' commit -m "no"', str(hive)) is not None


def test_sc04_manual_recovery_clean_error_and_corrupt_files(tmp_path: Path):
    '''SC-04: weekly cap requires explicit session start; corrupt quota/attempt files fail safely.'''
    repo = init_team_repo(tmp_path / 'ws')
    brief = write_brief(repo)
    payload_7d = json.dumps({'is_error': True, 'quotaLimits': {'status': 'rejected', 'rateLimitType': 'seven_day',
                                                               'resetsAt': RESET_7D}})
    code, res = hive_team.discuss_peer(str(repo), str(brief), runner=lambda *_: (1, payload_7d, ''), now_epoch=NOW)
    assert code == 7 and res['verdict'] == 'PAUSED_WEEKLY_CAP'

    # Still blocked even past RESET_7D + 60 until manual session start
    code2, res2 = hive_team.discuss_peer(str(repo), str(brief), runner=lambda *_: (0, ok_stdout(), ''),
                                         now_epoch=RESET_7D + 120)
    assert code2 == 7 and res2['verdict'] == 'PAUSED_WEEKLY_CAP'

    # Explicit session start clears manual cooldown and unlocks
    hive_team.start_session(str(repo), 'collaborative')
    code3, res3 = hive_team.discuss_peer(str(repo), str(brief), runner=lambda *_: (0, ok_stdout(), ''),
                                         now_epoch=RESET_7D + 120)
    assert code3 == 0 and res3['verdict'] == 'REVISE'

    # Corrupt claude_quota.json and discuss_attempts.json fail safely
    qpath = hrl.resolve_quota_path()
    qpath.parent.mkdir(parents=True, exist_ok=True)
    qpath.write_text('{corrupt', encoding='ascii')
    assert hrl.load_quota(qpath) is None
    (repo / '.scratchpad' / 'discuss_attempts.json').write_text('{corrupt', encoding='ascii')
    assert stop_sentinel.load_attempts(str(repo)) is None
    assert 'missing token' in hrl.format_runner_error(1, json.dumps({'result': 'missing token'}), '')
