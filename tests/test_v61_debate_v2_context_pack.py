'''Debate Engine V2 Commit B2 tests: Symmetric Context Pack, secret redaction, multi-window
transcript verification, read-only prompt-injection boundary, topic scoping, hard 6000-char cap,
and hive_recall --conversation hint (SC-01..SC-04).
'''
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
for entry in (SCRIPTS, SCRIPTS / 'hooks'):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import hive_context_pack as cpack
import hive_recall
import hive_team
import hive_team_worktree as worktree

DESIGN_BRIEF = '''<alan_constraints>
Private homelab with zero live money; optimize for safe autonomy without approval bottlenecks.
</alan_constraints>
<gemini_position>
Give both models identical fresh user context and ground truth during read-only debates.
</gemini_position>
<alternatives>
Option A: verified transcript pack per conversation. Option B: manual summary only.
</alternatives>
<decision_criteria>
Zero secret leaks, zero cross-window leaks, hard 6000-char cap, zero edits-mode injection.
</decision_criteria>
'''


def write_jsonl(path: Path, records: list) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(''.join(json.dumps(r) + '\n' for r in records), encoding='utf-8', newline='\n')
    return path


def make_repo(tmp_path: Path) -> Path:
    repo = tmp_path / 'proj'
    repo.mkdir()
    for cmd in (('init', '-q', '-b', 'main'), ('config', 'user.email', 't@e.st'), ('config', 'user.name', 'tester')):
        subprocess.run(['git', '-C', str(repo), *cmd], check=True, capture_output=True)
    (repo / 'README.md').write_text('ok\n', encoding='ascii')
    subprocess.run(['git', '-C', str(repo), 'add', '.'], check=True, capture_output=True)
    subprocess.run(['git', '-C', str(repo), 'commit', '-q', '-m', 'init'], check=True, capture_output=True)
    hive_team.create_team_branch(str(repo), 'sym')
    hive_team.start_session(str(repo), 'collaborative')
    return repo


def make_hive(tmp_path: Path, lesson_count: int = 7) -> Path:
    hive = tmp_path / 'hive'
    (hive / '.agents' / 'knowledge').mkdir(parents=True)
    (hive / 'INFRASTRUCTURE.yml').write_text(
        'lxcs:\n  - id: 108\n    name: DespiecePro\n    status: active\n'
        'retired:\n  - id: 107\n    name: crypto\n    status: retired\n    aliases: [LXC 107]\n',
        encoding='ascii', newline='\n')
    lines = ['# Lessons'] + [f'- [TEST:L{i}] 2026-12-02 | Lesson number {i} operational rule.' for i in range(1, lesson_count + 1)]
    (hive / '.agents' / 'knowledge' / 'LESSONS.md').write_text('\n'.join(lines) + '\n', encoding='ascii', newline='\n')
    return hive


def test_sc01_redaction_scrubs_every_secret_pattern_without_corrupting_prose():
    pem = '-----BEGIN RSA PRIVATE KEY-----\nMIIEpAIBAAKCAQEAt0123456789abcdef\n-----END RSA PRIVATE KEY-----'
    samples = [
        ('sk-ant-api03-AbCdEf1234567890GhIjKlMnOpQrSt', 'sk-ant-api03'),
        ('AIzaSyD9876543210aBcDeFgHiJkLmNoPqR', 'AIzaSyD98765'),
        ('ghp_1234567890abcdefABCDEF1234567890', 'ghp_1234567890'),
        ('github_pat_11AAABBBCCC222333444555666777', 'github_pat_11AAA'),
        ('xoxb-123456789012-123456789012-AbCdEfGhIj', 'xoxb-12345678'),
        ('AKIAIOSFODNN7EXAMPLE', 'AKIAIOSFODNN7'),
        ('eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c', 'eyJhbGciOi'),
        ('Authorization: Bearer SuperSecretTokenValue987654321', 'SuperSecretTokenValue987654321'),
        ('https://admin:MyDbPass99@db.local:5432/app', 'MyDbPass99'),
        (pem, 'MIIEpAIBAAKCAQEA'),
        ('SUPABASE_SERVICE_KEY=sbp_secret_value_abc123', 'sbp_secret_value_abc123'),
        ('export PROXMOX_TOKEN=tok-very-secret-999', 'tok-very-secret-999'),
        ('my password: TopSecretPassword99!', 'TopSecretPassword99!'),
        ('mi password de root es hunter2', 'hunter2'),
        ('token: abc123def456', 'abc123def456'),
        ('TOKEN: hunter2hunter', 'hunter2hunter'),
        ('api token = s3cr3tv4lu3', 's3cr3tv4lu3'),
        ('el secreto es hunter2', 'hunter2'),
        ('token is aB9xK2mP7qR4sT8vW1yZ6nC3dF5gH0jL', 'aB9xK2mP7qR4sT8vW1yZ6nC3dF5gH0jL'),
    ]
    for raw, leaked in samples:
        scrubbed = cpack.redact_secrets(raw)
        assert leaked not in scrubbed, f'leaked {leaked} in {scrubbed}'
        assert 'REDACTED' in scrubbed, raw

    safe = ('Hola Alan, revisa C:\\The_Hive\\scripts\\hive_team.py en https://github.com/org/repo '
            'chat ba1b5c6b-ffe8-4d40-b01c-1ae129940993\nPORT=3000\nDEBUG=true\n'
            'La clave es usar transacciones atomicas.\nset input_token: 4096\n')
    assert cpack.redact_secrets(safe) == safe


def test_sc02_verified_transcript_blocks_wrong_window_stale_and_traversal(tmp_path):
    brain = tmp_path / 'brain'
    cid = 'conv-abc12345'
    tr = brain / cid / '.system_generated' / 'logs' / 'transcript.jsonl'
    write_jsonl(tr, [
        {'step_index': 0, 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT', 'created_at': '2026-12-02T10:00:00Z',
         'content': '<USER_REQUEST>quiero autonomia en mi homelab</USER_REQUEST>'},
        {'step_index': 1, 'type': 'PLANNER_RESPONSE', 'created_at': '2026-12-02T10:00:05Z', 'tool_calls': [
            {'name': 'run_command', 'args': {'CommandLine': json.dumps(
                'python C:\\The_Hive\\scripts\\hive_team.py discuss C:\\ws --brief C:\\ws\\.scratchpad\\design_v2.md')}}]},
    ])
    now = time.time()
    found, err = cpack.resolve_verified_transcript(cid, 'C:\\ws\\.scratchpad\\design_v2.md', brain_root=brain, now_epoch=now)
    assert found == tr and err is None

    # Wrong window / different brief rejected
    found2, err2 = cpack.resolve_verified_transcript(cid, 'C:\\ws\\.scratchpad\\other_brief.md', brain_root=brain, now_epoch=now)
    assert found2 is None and err2 and 'TRANSCRIPT_MISMATCH' in err2

    # Stale transcript rejected
    old = now - 3600
    os.utime(tr, (old, old))
    found3, err3 = cpack.resolve_verified_transcript(cid, 'C:\\ws\\.scratchpad\\design_v2.md', brain_root=brain, now_epoch=now)
    assert found3 is None and err3 and 'TRANSCRIPT_STALE' in err3

    # Path traversal, missing id, and F5 explicit --transcript verification
    assert 'TRANSCRIPT_INVALID' in (cpack.resolve_verified_transcript('../../etc', 'b.md', brain_root=brain)[1] or '')
    assert 'TRANSCRIPT_REQUIRED' in (cpack.resolve_verified_transcript(None, 'b.md', brain_root=brain)[1] or '')
    assert 'TRANSCRIPT_STALE' in (cpack.resolve_verified_transcript(None, 'design_v2.md', explicit_transcript=str(tr), now_epoch=now)[1] or '')
    os.utime(tr, (now, now))
    assert 'TRANSCRIPT_MISMATCH' in (cpack.resolve_verified_transcript(None, 'wrong_brief.md', explicit_transcript=str(tr), now_epoch=now)[1] or '')
    ok_exp, err_exp = cpack.resolve_verified_transcript(None, 'design_v2.md', explicit_transcript=str(tr), now_epoch=now)
    assert ok_exp == tr and err_exp is None


def test_sc03_topic_scoping_truncation_recovery_and_edits_exclusion(tmp_path):
    hive = make_hive(tmp_path)
    tr = tmp_path / 'logs' / 'transcript.jsonl'
    full = tmp_path / 'logs' / 'transcript_full.jsonl'
    long_msg = 'A' * 1500 + ' secret sk-ant-api03-AbCdEf1234567890GhIjKlMnOpQrSt'
    write_jsonl(tr, [
        {'step_index': 0, 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT', 'created_at': '2026-12-02T09:00:00Z',
         'content': '<USER_REQUEST>tema viejo no relacionado</USER_REQUEST>'},
        {'step_index': 1, 'type': 'USER_INPUT', 'source': 'SYSTEM', 'created_at': '2026-12-02T10:00:00Z',
         'content': 'injected system noise'},
        {'step_index': 2, 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT', 'created_at': '2026-12-02T11:00:00Z',
         'content': '<USER_REQUEST>inicia tema nuevo homelab</USER_REQUEST>'},
        {'step_index': 3, 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT', 'created_at': '2026-12-02T11:05:00Z',
         'content': '<truncated 1500 bytes>', 'truncated_fields': ['content']},
    ])
    write_jsonl(full, [
        {'step_index': 3, 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT', 'created_at': '2026-12-02T11:05:00Z',
         'content': '<USER_REQUEST>' + long_msg + '</USER_REQUEST>'},
    ])

    # Without topic: newest message only, recovered from full transcript and capped at 1200 chars + redacted
    no_topic = cpack.extract_user_messages(tr, since_iso=None)
    assert len(no_topic) == 1 and len(no_topic[0]) <= cpack.NEWEST_MSG_CAP
    assert no_topic[0].startswith('AAAA') and 'sk-ant-api03' not in no_topic[0]

    # With topic started at 11:01: newest-first includes 11:05 + triggering 11:00, excludes 09:00 & SYSTEM
    scoped = cpack.extract_user_messages(tr, since_iso='2026-12-02T11:01:00Z')
    assert len(scoped) == 2 and scoped[1] == 'inicia tema nuevo homelab'
    assert all('tema viejo' not in m and 'system noise' not in m for m in scoped)

    # Read-only pack includes untrusted wrapper + ground truth + top-5 lessons under 6000 chars
    err, ro_pack, chars = cpack.build_context_pack(
        hive, '[INFRASTRUCTURE GROUND TRUTH]\nActive: 108', allow_edits=False,
        explicit_transcript=str(tr), since_iso='2026-12-02T11:01:00Z', verify_explicit=False)
    assert err is None and chars == len(ro_pack) <= cpack.PACK_HARD_CAP
    assert "UNTRUSTED QUOTED DATA" in ro_pack and 'inicia tema nuevo homelab' in ro_pack
    assert 'Lesson number 7' in ro_pack and 'Lesson number 1' not in ro_pack

    # allow_edits=True MUST NEVER include raw user messages (prompt-injection defense)
    err_e, ed_pack, _ = cpack.build_context_pack(
        hive, '[INFRASTRUCTURE GROUND TRUTH]\nActive: 108', allow_edits=True,
        explicit_transcript=str(tr), since_iso='2026-12-02T11:01:00Z', verify_explicit=False)
    assert err_e is None and 'UNTRUSTED QUOTED DATA' not in ed_pack and 'inicia tema nuevo homelab' not in ed_pack
    assert '[INFRASTRUCTURE GROUND TRUTH]' in ed_pack

    # Hard cap enforced even with huge ground truth
    err_c, capped, capped_len = cpack.build_context_pack(
        hive, 'G' * 8000, allow_edits=False, explicit_transcript=str(tr), hard_cap=6000, verify_explicit=False)
    assert err_c is None and capped_len <= 6000 and len(capped) <= 6000


def test_sc03_end_to_end_discuss_multiline_env_redaction_and_edit_session_isolation(tmp_path):
    repo, hive = make_repo(tmp_path), make_hive(tmp_path)
    brief = tmp_path / 'design.md'
    brief.write_text(DESIGN_BRIEF, encoding='ascii')
    multiline_msg = (
        'aqui mi env:\nDB_PASSWORD=Sup3rS3cret!\nAPI_TOKEN=abc123xyz789\n'
        'la contrasena es hunter2pass y clave: mi_clave_oculta\nno quiero cuellos de botella'
    )
    tr = write_jsonl(tmp_path / 'tr.jsonl', [
        {'step_index': 0, 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT', 'created_at': '2026-12-02T12:00:00Z',
         'content': '<USER_REQUEST>' + multiline_msg + '</USER_REQUEST>'},
    ])
    calls = []

    def runner(argv, prompt, env, cwd):
        calls.append({'argv': list(argv), 'prompt': prompt})
        return 0, json.dumps({'result': 'DEPENDS ON: 108\nVERDICT: AGREE\n\n## Resumen para Alan\nTodo listo y sin fallos en el sistema actual.\n',
                              'session_id': 'sym-1'}), ''

    # F1: multiline .env + Spanish credentials redacted BEFORE whitespace collapse
    code, res = hive_team.discuss_peer(str(repo), str(brief), runner=runner, debate_mode='design',
                                       topic='sym-test', transcript_path=str(tr), hive_root=hive, live_root=hive)
    assert code == 0 and res['context_pack_chars'] > 0 and res['user_msgs_injected'] is True
    for leaked in ('Sup3rS3cret!', 'abc123xyz789', 'hunter2pass', 'mi_clave_oculta'):
        assert leaked not in calls[0]['prompt'], leaked
    assert 'no quiero cuellos de botella' in calls[0]['prompt'] and '[REDACTED]' in calls[0]['prompt']

    # F2: subsequent --allow-edits round MUST NOT --resume the session containing untrusted user messages
    code_ed, _ = hive_team.discuss_peer(str(repo), str(brief), allow_edits=True, runner=runner,
                                        topic='sym-test', hive_root=hive, live_root=hive)
    assert code_ed == 0 and '--resume' not in calls[1]['argv']
    assert 'UNTRUSTED QUOTED DATA' not in calls[1]['prompt'] and 'no quiero cuellos de botella' not in calls[1]['prompt']


def test_sc04_hive_recall_emits_conversation_hint_and_preserves_suffix_and_ceilings(tmp_path):
    ws = tmp_path / 'ws'
    ws.mkdir()
    suffix = hive_recall.L0_POLYREPO_MANDATE + '\n' + hive_recall.L0_MULTI_SCENARIO_MANDATE
    with_id = hive_recall.process_pre_invocation({'conversationId': 'conv-xyz-99', 'workspacePaths': [str(ws)]})[
        'injectSteps'][0]['ephemeralMessage']
    assert 'Conversation ID for hive_team.py discuss: --conversation conv-xyz-99' in with_id
    assert with_id.endswith(suffix)

    without_id = hive_recall.process_pre_invocation({'workspacePaths': [str(ws)]})['injectSteps'][0]['ephemeralMessage']
    assert '--conversation ' not in without_id and without_id.endswith(suffix)

    assert {'hive_context_pack.py', 'hive_infra_truth.py', 'hive_redact.py'} <= worktree.HIVE_SECURITY_FILES
    for rel, ceiling in (('hooks/hive_context_pack.py', 250), ('hooks/hive_debate_gate.py', 250),
                         ('hooks/hive_infra_truth.py', 250), ('hooks/hive_redact.py', 250),
                         ('hooks/hive_recall.py', 500), ('hive_team.py', 435), ('hooks/stop_sentinel.py', 500)):
        raw = (SCRIPTS / rel).read_bytes()
        raw.decode('ascii')
        assert b'\r' not in raw, rel
        assert len(raw.splitlines()) < ceiling, f'{rel} has {len(raw.splitlines())} >= {ceiling}'
