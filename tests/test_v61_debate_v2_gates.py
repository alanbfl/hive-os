'''Debate Engine V2 Commit B1 tests: design brief gate, topic isolation, stdlib INFRASTRUCTURE.yml parser,
two-layer stale-fact detection, jargon recording, and stop_sentinel non-coercive 4-state closure (SC-01..SC-04).
'''
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
for entry in (SCRIPTS, SCRIPTS / 'hooks'):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import hive_debate_gate as gate
import hive_team
import hive_team_audit
import hive_team_worktree as worktree
import stop_sentinel
from _git_fixtures import clone_repo

INFRA_YAML = '''proxmox_cluster:
  host_ip: 192.168.42.9
  ssh_key_path: ./.ssh/id_baseline
lxcs:
  - id: 108
    name: DespiecePro
    ip: 192.168.42.17
    ssh_key_path: ./.ssh/id_baseline
    services:
      - Web app (3000)
    status: active
vms:
  - id: 101
    name: HAOS
    ip: 192.168.42.11
    status: active
retired:
  - id: 107
    name: crypto
    status: retired
    aliases: [LXC 107, crypto stack, live crypto, contenedor 107]
'''

VALID_DESIGN_BRIEF = '''<alan_constraints>
Private homelab with zero live money; optimize for safe autonomy without approval bottlenecks.
</alan_constraints>
<gemini_position>
Run automated experiments in isolated worktrees with deterministic rollback gates.
</gemini_position>
<alternatives>
Option A: strict Pareto gate in worktrees. Option B: manual approval for every experiment.
</alternatives>
<decision_criteria>
Zero quality regression, measurable speed gain, automatic rollback on any test failure.
</decision_criteria>
'''

CLEAN_RESUMEN = (
    'Antes no habia control automatico y se perdia tiempo en revisiones repetidas. '
    'Ahora el cambio paso las pruebas sin fallos y mantiene la calidad intacta. '
    'Solo necesitas confirmar si quieres aplicarlo.'
)


def make_repo(tmp_path: Path) -> Path:
    repo = clone_repo(tmp_path / 'proj', files={'README.md': 'hello\n'}, branch='team/debate')
    hive_team.start_session(str(repo), 'collaborative', max_rounds=20)
    return repo


def make_hive(tmp_path: Path, yaml_text: str = INFRA_YAML) -> Path:
    hive = tmp_path / 'hive'
    hive.mkdir(parents=True, exist_ok=True)
    (hive / 'INFRASTRUCTURE.yml').write_text(yaml_text, encoding='ascii', newline='\n')
    return hive


class FakeRunner:
    def __init__(self, reply_text: str, session_id: str = 'sess-1'):
        self.reply_text = reply_text
        self.session_id = session_id
        self.calls = []

    def __call__(self, argv, prompt, env, cwd):
        self.calls.append({'argv': list(argv), 'prompt': prompt, 'cwd': cwd})
        payload = {'result': self.reply_text, 'session_id': self.session_id}
        return 0, json.dumps(payload), ''


def reply_body(verdict: str = 'AGREE', depends: str = '108', body: str = 'Technical review ok.',
               resumen: str = CLEAN_RESUMEN) -> str:
    return f'## Analysis\n{body}\n\nDEPENDS ON: {depends}\nVERDICT: {verdict}\n\n## Resumen para Alan\n{resumen}\n'


def write_transcript(tmp_path: Path, ws: Path, final_text: str, discuss_cmd: str) -> Path:
    steps = [
        {'step_index': 0, 'type': 'USER_INPUT', 'content': 'revisa el plan'},
        {'step_index': 1, 'type': 'PLANNER_RESPONSE', 'content': 'None',
         'tool_calls': [{'name': 'run_command', 'args': {'CommandLine': json.dumps(discuss_cmd)}}]},
        {'step_index': 2, 'type': 'PLANNER_RESPONSE', 'content': final_text, 'tool_calls': []},
    ]
    path = tmp_path / 'logs' / 'transcript.jsonl'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(''.join(json.dumps(s) + '\n' for s in steps), encoding='ascii', newline='\n')
    return path


def stop_payload(transcript: Path, ws: Path, **overrides) -> dict:
    data = {'terminationReason': 'NO_TOOL_CALL', 'fullyIdle': True, 'continuationActive': False,
            'transcriptPath': str(transcript), 'workspacePaths': [str(ws)]}
    data.update(overrides)
    return data


@pytest.mark.parametrize('missing_tag', gate.DESIGN_REQUIRED_BLOCKS)
def test_sc01_design_brief_rejects_missing_or_short_block(tmp_path, missing_tag):
    repo, hive = make_repo(tmp_path), make_hive(tmp_path)
    stripped = VALID_DESIGN_BRIEF.replace(f'<{missing_tag}>', f'<{missing_tag}_x>').replace(
        f'</{missing_tag}>', f'</{missing_tag}_x>')
    brief = tmp_path / 'bad.md'
    brief.write_text(stripped, encoding='ascii')
    runner = FakeRunner(reply_body())
    with pytest.raises(hive_team.TeamError) as exc:
        hive_team.discuss_peer(str(repo), str(brief), runner=runner, debate_mode='design',
                               hive_root=hive, live_root=hive)
    assert exc.value.code == 2 and 'BRIEF_INVALID' in str(exc.value) and f'<{missing_tag}>' in str(exc.value)
    assert runner.calls == []


def test_sc01_design_brief_valid_passes_and_injects_safe_ground_truth(tmp_path):
    repo, hive = make_repo(tmp_path), make_hive(tmp_path)
    brief = tmp_path / 'good.md'
    brief.write_text(VALID_DESIGN_BRIEF, encoding='ascii')
    runner = FakeRunner(reply_body())
    code, res = hive_team.discuss_peer(str(repo), str(brief), runner=runner, debate_mode='design',
                                       topic='homelab-gate', hive_root=hive, live_root=hive)
    assert (code, res['verdict'], res['debate_mode'], res['topic'], res['topic_round']) == (
        0, 'AGREE', 'design', 'homelab-gate', 1)
    prompt = runner.calls[0]['prompt']
    assert '[INFRASTRUCTURE GROUND TRUTH (INFRASTRUCTURE.yml)]' in prompt
    assert 'LXC 108 (DespiecePro, active)' in prompt and 'VM 101 (HAOS, active)' in prompt
    assert '107 (crypto, retired)' in prompt
    assert '192.168.42.' not in prompt and 'id_baseline' not in prompt
    assert 'current_round' not in prompt and 'topic_round' not in prompt
    for token in ('DEPENDS ON:', 'private homelab', 'etc.', 'standing CHALLENGE',
                  hive_team_audit.ARBITER_PATH + ' <workspace> --files <paths> --json', 'pyright',
                  'Resumen para Alan'):
        assert token in prompt, token


def test_sc02_topic_isolation_resumes_same_and_resets_on_change_or_omission(tmp_path):
    repo, hive = make_repo(tmp_path), make_hive(tmp_path)
    brief = tmp_path / 'b.md'
    brief.write_text('Simple review brief.\n', encoding='ascii')
    r1 = FakeRunner(reply_body(), session_id='sess-alpha')
    code, res1 = hive_team.discuss_peer(str(repo), str(brief), runner=r1, topic='alpha', hive_root=hive, live_root=hive)
    assert (code, res1['topic'], res1['topic_round']) == (0, 'alpha', 1)
    assert '--resume' not in r1.calls[0]['argv']
    started = (hive_team.load_session(str(repo)) or {}).get('topic_started_at')
    assert started

    r2 = FakeRunner(reply_body(), session_id='sess-alpha')
    code, res2 = hive_team.discuss_peer(str(repo), str(brief), runner=r2, topic='alpha', hive_root=hive, live_root=hive)
    assert (code, res2['topic'], res2['topic_round']) == (0, 'alpha', 2)
    assert '--resume' in r2.calls[0]['argv'] and 'sess-alpha' in r2.calls[0]['argv']
    assert (hive_team.load_session(str(repo)) or {}).get('topic_started_at') == started

    r3 = FakeRunner(reply_body(), session_id='sess-beta')
    code, res3 = hive_team.discuss_peer(str(repo), str(brief), runner=r3, topic='beta', hive_root=hive, live_root=hive)
    assert (code, res3['topic'], res3['topic_round']) == (0, 'beta', 1)
    assert '--resume' not in r3.calls[0]['argv']

    r4 = FakeRunner(reply_body(), session_id='sess-none')
    code, res4 = hive_team.discuss_peer(str(repo), str(brief), runner=r4, hive_root=hive, live_root=hive)
    assert code == 0 and 'topic' not in res4 and '--resume' not in r4.calls[0]['argv']

    with pytest.raises(hive_team.TeamError) as bad:
        hive_team.discuss_peer(str(repo), str(brief), runner=r4, topic='BAD SLUG!', hive_root=hive, live_root=hive)
    assert bad.value.code == 2


def test_sc03_infra_parser_block_aliases_and_missing_file_fallback(tmp_path):
    assert gate.parse_infrastructure(tmp_path / 'missing') == {'available': False, 'active': [], 'retired': []}
    hive = make_hive(tmp_path, 'retired:\n  - id: 107\n    name: crypto\n    aliases:\n      - LXC 107\n      - live crypto\n')
    parsed = gate.parse_infrastructure(hive)
    assert parsed['available'] is True and parsed['retired'][0]['aliases'] == ['LXC 107', 'live crypto']


def test_sc03_two_layer_stale_fact_detection_and_jargon_recording(tmp_path):
    repo, hive = make_repo(tmp_path), make_hive(tmp_path)
    brief = tmp_path / 'b.md'
    brief.write_text('Check infra.\n', encoding='ascii')

    # Layer 1 hard fail: DEPENDS ON cites retired 107
    stale_runner = FakeRunner(reply_body(verdict='AGREE', depends='107, 108', body='Depends on LXC 107.'))
    code, res = hive_team.discuss_peer(str(repo), str(brief), runner=stale_runner, hive_root=hive, live_root=hive)
    assert (code, res['verdict'], res['raw_verdict'], res['stale_ids']) == (1, 'STALE_FACT_DETECTED', 'AGREE', ['107'])
    attempts = json.loads((repo / '.scratchpad' / 'discuss_attempts.json').read_text(encoding='utf-8'))
    assert attempts[-1]['ok'] is True and attempts[-1]['verdict'] == 'STALE_FACT_DETECTED'

    # Layer 2 soft warning: DEPENDS ON none, non-negated alias in prose
    soft_runner = FakeRunner(reply_body(verdict='REVISE', depends='none', body='Keep the live crypto stack isolated.'))
    code, res = hive_team.discuss_peer(str(repo), str(brief), runner=soft_runner, hive_root=hive, live_root=hive)
    assert code == 0 and res['verdict'] == 'REVISE' and 'live crypto' in res['stale_mentions']

    # Negated mention + bare digits/substring + jargon recording
    clean_body = ('LXC 107 was permanently removed; el contenedor 107 esta apagado y ya no existe. '
                  'The file has 107 lines and uses cryptography.')
    jargon_resumen = 'Revisa `hive_team.py` con pytest antes de seguir.'
    ok_runner = FakeRunner(reply_body(verdict='AGREE', depends='108', body=clean_body, resumen=jargon_resumen))
    code, res = hive_team.discuss_peer(str(repo), str(brief), runner=ok_runner, hive_root=hive, live_root=hive)
    assert code == 0 and res['verdict'] == 'AGREE' and 'stale_mentions' not in res
    assert res['jargon_findings']

    # F3 & D2: negated retired notes and IP addresses do NOT false-positive; active reuse of ID 107 wins
    for safe_dep in ('none (107 is retired)', '105 via 192.168.1.107', 'none - LXC 107 is retired',
                     'none, 107 retired', 'none; crypto stack was removed'):
        r = FakeRunner(reply_body(verdict='AGREE', depends=safe_dep, body='Clean.'))
        c, out = hive_team.discuss_peer(str(repo), str(brief), runner=r, hive_root=hive, live_root=hive)
        assert c == 0 and out['verdict'] == 'AGREE', safe_dep
    reused = make_hive(tmp_path / 'reuse', 'lxcs:\n  - id: 107\n    name: NewApp\n    status: active\n'
                       'retired:\n  - id: 107\n    name: crypto\n    status: retired\n')
    c_re, out_re = hive_team.discuss_peer(str(repo), str(brief), runner=FakeRunner(reply_body(depends='107')),
                                          hive_root=reused, live_root=reused)
    assert c_re == 0 and out_re['verdict'] == 'AGREE'

    # F4: name-only retired dependency hard-fails; missing DEPENDS ON line is flagged in log
    c_nm, out_nm = hive_team.discuss_peer(str(repo), str(brief), runner=FakeRunner(reply_body(depends='crypto')),
                                          hive_root=hive, live_root=hive)
    assert (c_nm, out_nm['verdict'], out_nm['stale_ids']) == (1, 'STALE_FACT_DETECTED', ['107'])
    no_dep = FakeRunner('## Analysis\nOk.\nVERDICT: AGREE\n\n## Resumen para Alan\n' + CLEAN_RESUMEN + '\n')
    c_ms, out_ms = hive_team.discuss_peer(str(repo), str(brief), runner=no_dep, hive_root=hive, live_root=hive)
    assert c_ms == 0 and out_ms.get('depends_on_missing') is True

    # R1: all 6 common formatting variants citing retired node 107 MUST hard-fail
    parsed = gate.parse_infrastructure(hive)
    for variant in ('DEPENDS ON: 107.', '**DEPENDS ON:** 107', 'DEPENDS ON: `107`',
                    'DEPENDS ON: LXC107', 'DEPENDS ON: 105 and 107', 'DEPENDS ON: 105 y 107',
                    'DEPENDS ON: crypto bot'):
        res_v = gate.check_stale_facts(variant + '\nVERDICT: AGREE\n', parsed)
        assert res_v['stale_ids'] == ['107'], f'{variant} -> {res_v}'
    unp = gate.check_stale_facts('DEPENDS ON: 105 via 192.168.1.107\nVERDICT: AGREE\n', parsed)
    assert unp['stale_ids'] == [] and unp['depends_on_unparsed'] == ['105 via 192.168.1.107']


def test_sc04_stop_sentinel_stale_hold_skips_verbatim_and_respects_execution_num(tmp_path):
    repo, hive = make_repo(tmp_path), make_hive(tmp_path)
    brief = tmp_path / 'b.md'
    brief.write_text('Check infra.\n', encoding='ascii')
    hive_team.discuss_peer(str(repo), str(brief), runner=FakeRunner(reply_body(depends='107')),
                           hive_root=hive, live_root=hive)
    cmd = f'python C:\\The_Hive\\scripts\\hive_team.py discuss --mode design --topic t1 {repo} --brief {brief}'
    assert stop_sentinel.discuss_targets(cmd) == [str(repo)]
    tr = write_transcript(tmp_path, repo, 'Resumen incluido: ' + CLEAN_RESUMEN, cmd)
    first = stop_sentinel.decide(stop_payload(tr, repo))
    assert first['decision'] == 'continue' and 'STALE_FACT_DETECTED' in first['reason']
    assert 'VERBATIM PEER VOICE' not in first['reason']
    assert stop_sentinel.decide(stop_payload(tr, repo, executionNum=1)) == {'decision': 'allow'}


@pytest.mark.parametrize('peer_verdict, final_text, expected', (
    ('AGREE', 'Listo.\n\n' + CLEAN_RESUMEN + '\n<!-- HIVE_CLOSURE: CONVERGED -->', 'allow'),
    ('AGREE', 'Listo.\n\n' + CLEAN_RESUMEN, 'continue'),
    ('REVISE', 'Listo.\n\n' + CLEAN_RESUMEN + '\n<!-- HIVE_CLOSURE: CONVERGED -->', 'continue'),
    ('REVISE', 'Adoptado.\n\n' + CLEAN_RESUMEN + '\n<!-- HIVE_CLOSURE: ADOPTED -->', 'allow'),
    ('CHALLENGE', 'Adoptado.\n\n' + CLEAN_RESUMEN + '\n<!-- HIVE_CLOSURE: ADOPTED -->', 'continue'),
    ('CHALLENGE', 'Opcion A: una sola.\n\n' + CLEAN_RESUMEN + '\n<!-- HIVE_CLOSURE: TIE_BREAKER -->', 'continue'),
    ('CHALLENGE', 'Sin opciones.\n\n## Resumen para Alan\n1. Uno.\n2. Dos.\n3. Tres.\n' + CLEAN_RESUMEN + '\n<!-- HIVE_CLOSURE: TIE_BREAKER -->', 'continue'),
    ('CHALLENGE', 'Opcion A: rapida.\nOpcion B: conservadora.\n\n' + CLEAN_RESUMEN + '\n<!-- HIVE_CLOSURE: TIE_BREAKER -->', 'allow'),
    ('CHALLENGE', 'Crudo.\n\n' + CLEAN_RESUMEN + '\n<!-- HIVE_CLOSURE: ALAN_ASKED_RAW -->', 'allow'),
))
def test_sc04_stop_sentinel_design_closure_matrix(tmp_path, peer_verdict, final_text, expected):
    repo, hive = make_repo(tmp_path), make_hive(tmp_path)
    brief = tmp_path / 'd.md'
    brief.write_text(VALID_DESIGN_BRIEF, encoding='ascii')
    hive_team.discuss_peer(str(repo), str(brief), runner=FakeRunner(reply_body(verdict=peer_verdict, depends='108')),
                           debate_mode='design', topic='closure-test', hive_root=hive, live_root=hive)
    cmd = f'python C:\\The_Hive\\scripts\\hive_team.py discuss --mode design --topic closure-test {repo} --brief {brief}'
    tr = write_transcript(tmp_path, repo, final_text, cmd)
    assert stop_sentinel.decide(stop_payload(tr, repo))['decision'] == expected


def test_sc04_stop_sentinel_joins_closure_and_verbatim_reasons_when_both_missing(tmp_path):
    repo, hive = make_repo(tmp_path), make_hive(tmp_path)
    brief = tmp_path / 'd.md'
    brief.write_text(VALID_DESIGN_BRIEF, encoding='ascii')
    hive_team.discuss_peer(str(repo), str(brief), runner=FakeRunner(reply_body(verdict='AGREE', depends='108')),
                           debate_mode='design', topic='both-missing', hive_root=hive, live_root=hive)
    cmd = f'python C:\\The_Hive\\scripts\\hive_team.py discuss --mode design --topic both-missing {repo} --brief {brief}'
    tr = write_transcript(tmp_path, repo, 'Respuesta sin cierre y sin resumen.', cmd)
    dec = stop_sentinel.decide(stop_payload(tr, repo))
    assert dec['decision'] == 'continue' and 'DEBATE CLOSURE' in dec['reason'] and 'VERBATIM PEER VOICE' in dec['reason']


CLI_FORWARD_CASES = (
    ('none', [], {}),
    ('mode_only', ['--mode', 'design'], {'debate_mode': 'design'}),
    ('topic_only', ['--topic', 'exp004'], {'topic': 'exp004'}),
    ('conversation_only', ['--conversation', 'conv-1234'], {'conversation_id': 'conv-1234'}),
    ('transcript_only', ['--transcript', 'tr.jsonl'], {'transcript_path': 'tr.jsonl'}),
    ('order_only', ['--order', 'ord.txt'], {'order_path': 'ord.txt'}),
    ('all_five', ['--mode', 'design', '--topic', 'exp004', '--conversation', 'conv-1234',
                  '--transcript', 'tr.jsonl', '--order', 'ord.txt'],
     {'debate_mode': 'design', 'topic': 'exp004', 'conversation_id': 'conv-1234',
      'transcript_path': 'tr.jsonl', 'order_path': 'ord.txt'}),
)


@pytest.mark.parametrize('extra_argv, expected_extra', [(a, e) for _, a, e in CLI_FORWARD_CASES],
                         ids=[label for label, _, _ in CLI_FORWARD_CASES])
def test_sc01_cli_run_forwards_optional_discuss_flags_and_omits_absent(tmp_path, monkeypatch, extra_argv,
                                                                       expected_extra):
    '''SC-01: hive_team.run() forwards --mode/--topic/--conversation/--transcript/--order and omits absent None kwargs.'''
    captured = {}

    def fake_discuss(*args, **kwargs):
        captured['args'] = args
        captured['kwargs'] = dict(kwargs)
        return 0, {'verdict': 'AGREE'}

    monkeypatch.setattr(hive_team, 'discuss_peer', fake_discuss)
    brief = tmp_path / 'brief.md'
    brief.write_text('brief\n', encoding='ascii')
    argv = ['discuss', str(tmp_path), '--brief', str(brief)] + extra_argv
    code, result = hive_team.run(hive_team.build_parser().parse_args(argv))
    assert (code, result) == (0, {'verdict': 'AGREE'})
    expected_base = {'kind': 'behavioral', 'checkpoint': False, 'tcr': False, 'allow_test_deletion': False}
    assert captured['kwargs'] == dict(expected_base, **expected_extra)
    for key in ('order_path', 'debate_mode', 'topic', 'conversation_id', 'transcript_path'):
        assert (key in captured['kwargs']) is (key in expected_extra)


def test_sc04_security_membership_line_ceilings_ascii_lf():
    assert {'hive_debate_gate.py', 'hive_infra_truth.py'} <= worktree.HIVE_SECURITY_FILES
    for rel, ceiling in (('hive_team.py', 435), ('hooks/stop_sentinel.py', 500), ('hooks/hive_infra_truth.py', 250),
                         ('hooks/hive_debate_gate.py', 250), ('hive_team_audit.py', 260)):
        raw = (SCRIPTS / rel).read_bytes()
        raw.decode('ascii')
        assert b'\r' not in raw, rel
        assert len(raw.splitlines()) < ceiling, f'{rel} has {len(raw.splitlines())} >= {ceiling}'
