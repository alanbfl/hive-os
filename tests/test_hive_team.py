'''Wave A2 Peer Team scenarios SC-01..SC-04: hive_team, hive_peer_mode, hive_enforcer, VERDICT: CHALLENGE in
l1_launcher and l1_stop_hook, compact live memory in lessons_manager, and the hive_recall banner.'''
import importlib
import io
import json
import subprocess
import sys
from pathlib import Path
from typing import Optional, TypeVar

import pytest

import hive_doctor
import hive_team
import lessons_manager as lm
import telemetry_db

hive_enforcer = importlib.import_module('hive_enforcer')
hpm = importlib.import_module('hive_peer_mode')
hive_recall = importlib.import_module('hive_recall')
hs = importlib.import_module('hive_sterilization')
l1_launcher = importlib.import_module('l1_launcher')
l1_post_verify = importlib.import_module('l1_post_verify')
l1_stop_hook = importlib.import_module('l1_stop_hook')

SKILL_SCRIPTS = Path.home() / '.gemini' / 'config' / 'skills' / 'l1-order-compiler' / 'scripts'
T = TypeVar('T')
GIT_ID = ['-c', 'user.name=Hive Test', '-c', 'user.email=hive@test.invalid', '-c', 'commit.gpgsign=false']


def git(repo, *args):
    return subprocess.run(['git', '-C', str(repo)] + GIT_ID + list(args), capture_output=True, text=True,
                          check=True).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / 'repo'
    (root / 'src').mkdir(parents=True)
    (root / 'src' / 'app.py').write_text('VALUE = 1\n', encoding='ascii')
    subprocess.run(['git', 'init', '-q', '-b', 'main', str(root)], check=True)
    git(root, 'add', '-A')
    git(root, 'commit', '-q', '-m', 'init')
    return root


@pytest.fixture
def brief(tmp_path):
    path = tmp_path / 'brief.md'
    path.write_text('Review the relay plan for src/app.py.\n', encoding='ascii')
    return path


class FakeRunner:
    '''Pluggable claude runner: records argv, prompt and env; never calls the paid API.'''

    def __init__(self, text='Analysis.\nVERDICT: AGREE', session_id='sess-1', edit=None):
        self.calls, self.text, self.session_id, self.edit = [], text, session_id, edit

    def __call__(self, argv, prompt, env, cwd):
        self.calls.append({'argv': argv, 'prompt': prompt, 'env': env, 'cwd': cwd})
        if self.edit:
            self.edit()
        return 0, json.dumps({'session_id': self.session_id, 'result': self.text}), ''


def fake_arbiter(*reports):
    queue = list(reports)
    return lambda workspace, files: queue.pop(0)


def team_cmd(*args):
    return 'python ' + hpm.PEER_SCRIPT_PATH + ' ' + ' '.join(str(arg) for arg in args)


def run_cmd(command, cwd):
    return hive_enforcer.check_run_command({'CommandLine': command, 'Cwd': str(cwd)}, '', [str(cwd)])


def must(value: Optional[T]) -> T:
    assert value is not None
    return value


def must_run(command, cwd):
    return must(run_cmd(command, cwd))


def tree_digest(root):
    return {str(path.relative_to(root)): path.read_bytes() for path in sorted(root.rglob('*'))
            if path.is_file() and '.git' not in path.parts and '.scratchpad' not in path.parts}


def test_sc01_team_branch_creation_and_gemini_write_unlock(repo):
    '''SC-01: team/<slug> is created once, then reused; code and test writes unlock only on team/*.'''
    assert hive_team.sanitize_slug('Peer Wave A2!!') == 'peer-wave-a2'
    assert hive_team.create_team_branch(str(repo), 'Peer Wave A2!!') == {'branch': 'team/peer-wave-a2',
                                                                          'action': 'CREATED'}
    assert hive_team.create_team_branch(str(repo), 'peer-wave-a2')['action'] == 'UNCHANGED'
    git(repo, 'checkout', '-q', 'main')
    assert hive_team.create_team_branch(str(repo), 'team/peer-wave-a2')['action'] == 'SWITCHED'
    assert hpm.git_branch_for_path(repo / 'src' / 'new_module.py') == 'team/peer-wave-a2'
    assert hpm.is_team_branch_writable(str(repo / 'src' / 'app.py'))
    assert hive_enforcer.check_file_write('write_to_file', str(repo / 'src' / 'app.py'), {}) is None
    assert hive_enforcer.check_file_write('replace_file_content', str(repo / 'tests' / 'test_app.py'), {}) is None


@pytest.mark.parametrize('text,rounds', [
    ('modo autonomo 12 rondas', 12), ('Modo aut\u00f3nomo: 8 rondas', 8), ('autonomous mode 10 rounds', 10),
    ('autonomo 4 rondas', 4), ('AUT\u00d3NOMO 1 ronda', 1), ('trabajemos juntos', None)])
def test_sc01_editable_round_cap_parser(text, rounds):
    '''SC-01: Spanish and English round-cap phrases parse accent-insensitively; no phrase yields None.'''
    assert hive_team.parse_mode_instruction(text) == rounds


def test_sc01_autonomous_session_and_multi_turn_resume(repo, brief, tmp_path, monkeypatch):
    '''SC-01: autonomous session on team/* runs multi-turn debate with --resume and relay edits within cap.'''
    monkeypatch.setenv('ANTHROPIC_API_KEY', 'sk-test-placeholder')
    live_root = tmp_path / 'hive'
    lm.record_live_lesson('repo', 'relay', 'ALAN', 'Relay edits stay on team branches.', root=live_root)
    hive_team.create_team_branch(str(repo), 'relay')
    state = hive_team.start_session(str(repo), 'autonomous', instruction='Modo aut\u00f3nomo 12 rondas')
    assert (state['mode'], state['status'], state['branch'], state['max_rounds']) == (
        'autonomous', 'ACTIVE', 'team/relay', 12)
    assert set(state) >= {'current_round', 'consecutive_same_errors', 'last_error_sig', 'claude_session_id',
                          'started_at', 'updated_at', 'debate_log'}
    assert hive_team.start_session(str(repo), 'collaborative')['max_rounds'] == 6
    hive_team.start_session(str(repo), 'autonomous', max_rounds=12)
    runner = FakeRunner(text='Plan reviewed.\nVERDICT: REVISE\nResumen para Alan: ajustar.')
    code, result = hive_team.discuss_peer(str(repo), str(brief), runner=runner, live_root=live_root)
    assert (code, result['verdict'], result['round'], result['session_id']) == (0, 'REVISE', 1, 'sess-1')
    first = runner.calls[0]
    assert '--resume' not in first['argv'] and first['argv'][:4] == ['claude', '-p', '--output-format', 'json']
    assert 'ANTHROPIC_API_KEY' not in first['env']
    assert 'equal engineering peer' in first['prompt'] and 'VERDICT: CHALLENGE' in first['prompt']
    assert 'Relay edits stay on team branches.' in first['prompt'] and 'team/relay' in first['prompt']
    assert 'Review the relay plan' in first['prompt']
    assert (repo / '.scratchpad' / 'peer_reply.md').read_text(encoding='utf-8').startswith('Plan reviewed.')
    assert hpm.is_autonomous_active(str(repo))
    assert run_cmd(team_cmd('discuss', repo, '--brief', brief, '--allow-edits'), repo) is None

    def relay_edit():
        (repo / 'src' / 'app.py').write_text('VALUE = 2\n', encoding='ascii')
    relay = FakeRunner(edit=relay_edit)
    code, result = hive_team.discuss_peer(str(repo), str(brief), allow_edits=True, runner=relay,
                                          arbiter=fake_arbiter({'verdict': 'PASS', 'findings': []}))
    argv = relay.calls[0]['argv']
    assert code == 0 and result['arbiter'] == 'PASS' and result['round'] == 2
    assert argv[argv.index('--resume') + 1] == 'sess-1' and '--dangerously-skip-permissions' in argv
    assert '--permission-mode' not in argv and relay.calls[0]['env']['HIVE_PEER_MODE'] == '1'
    fresh = FakeRunner(session_id='sess-2')
    hive_team.discuss_peer(str(repo), str(brief), new_session=True, runner=fresh)
    assert '--resume' not in fresh.calls[0]['argv']
    saved = must(hive_team.load_session(str(repo)))
    assert saved['claude_session_id'] == 'sess-2' and [e['round'] for e in saved['debate_log']] == [1, 2, 3]


def test_sc01_live_memory_top15_alan_pin_and_topic_fusion(tmp_path):
    '''SC-01: Top-15 per project, Top-10 GLOBAL, ALAN pinned, topic fusion, and a 2048-byte text budget.'''
    root = tmp_path / 'hive'
    assert lm.record_live_lesson('DespiecePRO', 'pins', 'ALAN', 'Alan rule stays pinned.', root=root,
                                 today='2026-01-01')['action'] == 'ADDED'
    for day in range(1, 17):
        result = lm.record_live_lesson('despiecepro', 'topic-%02d' % day, 'ARBITER', 'Arbiter rule %02d %s'
                                       % (day, 'x' * 120), root=root, today='2026-02-%02d' % day)
    assert (result['active_count'], result['pruned_count']) == (15, 1)
    lm.record_live_lesson('DespiecePRO', 'topic-05', 'TEAM_DEBATE', 'Fused rule five.', root=root, today='2026-03-01')
    fused = lm.record_live_lesson('DespiecePRO', 'pins', 'ARBITER', 'Alan rule refined.', root=root)
    assert fused['action'] == 'FUSED' and fused['pruned_count'] == 0
    for day in range(1, 13):
        lm.record_live_lesson('global', 'g-%02d' % day, 'TEAM_DEBATE', 'Global rule %02d' % day, root=root,
                              today='2026-04-%02d' % day)
    live = lm.read_live(root)
    project = [item for item in live if item.project == 'DESPIECEPRO']
    assert len(project) == 15 and len([item for item in live if item.project == 'GLOBAL']) == 10
    assert any(item.topic == 'pins' and item.source == 'ALAN' and item.lesson == 'Alan rule refined.'
               for item in project)
    assert [item.lesson for item in project if item.topic == 'topic-05'] == ['Fused rule five.']
    cold = lm.cold_path(root).read_text(encoding='ascii')
    assert cold.count('[SUPERSEDED]') == 2 and cold.count('[PRUNED]') == 4 and 'topic-02|' in cold
    text = lm.format_live_memory('DespiecePRO', root=root)
    assert 0 < len(text.encode('ascii')) <= lm.MAX_LIVE_BYTES
    assert text.splitlines()[1] == '- [DESPIECEPRO|pins|ALAN] Alan rule refined.'
    assert len(json.loads(lm.format_live_memory('DespiecePRO', root=root, fmt='json'))) == 25
    assert lm.main(['record', '--project', 'global', '--topic', 'cli', '--source', 'ALAN', '--lesson', 'CLI rule.',
                    '--root', str(root)]) == 0
    assert lm.main(['add', '--scope', 'PLATFORM:WINDOWS', '--lesson', 'Ledger still works.', '--root', str(root)]) == 0
    assert [item.lesson for item in lm.query_lessons('PLATFORM', root=root)] == ['Ledger still works.']
    assert lm.promote_live_lesson('global', 'cli', 'Rule 3.8', root=root) is True
    assert '[PROMOTED -> Rule 3.8]' in lm.cold_path(root).read_text(encoding='ascii')


def test_sc01_hive_recall_banner_and_live_memory(repo, tmp_path, monkeypatch):
    '''SC-01: recall injects the team banner and live memory before the identity block.'''
    root = tmp_path / 'hive'
    lm.record_live_lesson('repo', 'recall', 'ALAN', 'Recall carries live memory.', root=root)
    summary = hive_recall.get_live_memory_summary('repo', root=str(root))
    assert 'Recall carries live memory.' in summary and len(summary.encode('ascii')) < 2048
    hive_team.create_team_branch(str(repo), 'recall')
    hive_team.start_session(str(repo), 'autonomous', max_rounds=4)
    banner = must(hive_recall.get_peer_team_banner(str(repo)))
    assert banner.startswith('[HIVE PEER TEAM ACTIVE]') and 'team/recall' in banner and 'Round: 0/4' in banner
    monkeypatch.setattr(hive_recall, 'get_live_memory_summary', lambda project=None, root=None: summary)
    message = hive_recall.process_pre_invocation({'workspacePaths': [str(repo)]})['injectSteps'][0]['ephemeralMessage']
    assert message.endswith(hive_recall.L0_MULTI_SCENARIO_MANDATE)
    assert message.index('[HIVE PEER TEAM ACTIVE]') < message.index('[L0 SOVEREIGN ARCHITECT IDENTITY]')
    assert message.index('Recall carries live memory.') < message.index('[L0 SOVEREIGN ARCHITECT IDENTITY]')


def test_sc02_read_only_debate_mutates_nothing_and_passes_without_hitl(repo, brief):
    '''SC-02: read-only debate uses plan mode, edits zero files and needs no HITL pause.'''
    before = tree_digest(repo)
    runner = FakeRunner()
    code, result = hive_team.discuss_peer(str(repo), str(brief), runner=runner)
    argv = runner.calls[0]['argv']
    assert code == 0 and result['verdict'] == 'AGREE' and tree_digest(repo) == before
    assert argv[argv.index('--permission-mode') + 1] == 'plan'
    assert argv[argv.index('--disallowedTools') + 1] == 'Edit,Write,NotebookEdit'
    assert '--dangerously-skip-permissions' not in argv and 'HIVE_PEER_MODE' not in runner.calls[0]['env']
    assert must(hive_team.load_session(str(repo)))['mode'] == 'collaborative'
    for command in (team_cmd('discuss', repo, '--brief', brief), team_cmd('branch', repo, 'x'),
                    team_cmd('session', 'status', repo, '--json'),
                    team_cmd('session', 'start', repo, '--mode', 'collaborative')):
        assert run_cmd(command, repo) is None, command


def test_sc02_live_memory_noops(tmp_path, repo):
    '''SC-02: promoting a missing topic returns False; no LIVE_MEMORY.md yields no recall section or banner.'''
    root = tmp_path / 'hive'
    assert lm.promote_live_lesson('repo', 'missing', 'Rule 3.8', root=root) is False
    assert not lm.live_path(root).exists() and lm.format_live_memory('repo', root=root) == ''
    assert hive_recall.get_live_memory_summary('repo', root=str(root)) == ''
    assert hive_recall.get_peer_team_banner(str(repo)) is None
    assert hive_team.stop_session(str(repo)) is None


@pytest.mark.parametrize('critique,valid', [
    ('VERDICT: CHALLENGE\nSC-03 is untestable as written; split the gate first.', True),
    ('- verdict: challenge_order\nThe order targets the wrong module.', True),
    ('VERDICT: CHALLENGE\n', False), ('VERDICT: CHALLENGE\nno.', False), ('Plain critique without verdict.', False)])
def test_sc03_challenge_validity(critique, valid):
    '''SC-03: only a VERDICT: CHALLENGE line backed by concrete critique is a valid challenge.'''
    assert l1_launcher.has_valid_challenge(critique) is valid


def stop_payload(ws, response, monkeypatch):
    pad = ws / '.scratchpad'
    pad.mkdir(parents=True, exist_ok=True)
    (pad / 'l1_orders.txt').write_text('<task>x</task>\n<invariants_post>x</invariants_post>\n', encoding='ascii')
    (pad / 'l1_response.md').write_text(response, encoding='ascii')
    monkeypatch.setattr(l1_post_verify, 'verify_targets', lambda *args, **kwargs: ['t.py:1:1: [FAIL] SC-01 missing'])
    return {'HIVE_L1_ACTIVE': '1', 'HIVE_ACTIVE_WORKSPACE': str(ws)}


def test_sc03_stop_hook_allows_valid_challenge_and_rejects_stub(tmp_path, monkeypatch):
    '''SC-03: l1_stop_hook exits 0 on a concrete CHALLENGE and 2 on an empty stub.'''
    env = stop_payload(tmp_path, 'VERDICT: CHALLENGE\nThe matrix omits the detached HEAD row.\n', monkeypatch)
    assert l1_stop_hook.evaluate({}, env) == []
    assert l1_stop_hook.main(stdin=io.StringIO('{}'), stderr=io.StringIO(), env=env) == 0
    stop_payload(tmp_path, 'VERDICT: CHALLENGE\n', monkeypatch)
    assert l1_stop_hook.evaluate({}, env) == ['t.py:1:1: [FAIL] SC-01 missing']
    assert l1_stop_hook.main(stdin=io.StringIO('{}'), stderr=io.StringIO(), env=env) == 2


@pytest.mark.parametrize('response,expected', [
    ('VERDICT: CHALLENGE\nThe order is untested against master; add the guard first.\n', 3),
    ('VERDICT: CHALLENGE\n', 0)])
def test_sc03_launcher_challenge_exit3_clean_rollback(tmp_path, monkeypatch, capsys, response, expected):
    '''SC-03: a valid CHALLENGE rolls back, keeps l1_response.md, records CHALLENGE and exits 3.'''
    pad = tmp_path / '.scratchpad'
    pad.mkdir()
    (pad / 'l1_orders.txt').write_text('<task>Peer</task>\n<invariants_post>x</invariants_post>\n', encoding='ascii')
    calls = {'rollback': [], 'verify': 0, 'telemetry': []}

    def execute(workspace, macro):
        (pad / 'l1_response.md').write_text(response, encoding='ascii')
        return 0, 0.5, l1_launcher.find_evasive_phrases(response)

    def verify(*args):
        calls['verify'] += 1
        return []
    for name, value in (('inject_lessons', lambda orders, text: text), ('generate_stubs', lambda ws, text: None),
                        ('take_snapshot', lambda ws: 'snap-1'), ('execute', execute), ('verify_targets', verify),
                        ('restore_snapshot', lambda ws, snap: calls['rollback'].append(snap)),
                        ('pipe_failures', lambda ws, text: []), ('distill_recovery', lambda ws, text: None),
                        ('record_telemetry', lambda *args, **kwargs: calls['telemetry'].append(args))):
        monkeypatch.setattr(l1_launcher, name, value)
    assert l1_launcher.main(['l1_launcher.py', str(tmp_path)]) == expected
    if expected == l1_launcher.CHALLENGE_EXIT_CODE:
        assert calls['rollback'] == ['snap-1'] and calls['verify'] == 0
        assert (pad / 'l1_response.md').read_text(encoding='ascii') == response
        assert calls['telemetry'][0][4:6] == (3, 'CHALLENGE')
        assert 'PEER CHALLENGE RECEIVED' in capsys.readouterr().err
    else:
        assert calls['rollback'] == [] and calls['verify'] == 1 and calls['telemetry'][0][5] == 'PASS'


def test_sc03_telemetry_accepts_challenge_status():
    '''SC-03: CHALLENGE is a telemetry status; unknown statuses still raise ValueError.'''
    assert 'CHALLENGE' in telemetry_db.STATUSES and 'REJECTED_SANDWICH' in telemetry_db.STATUSES
    telemetry_db.record_run(subproject='peer', model='opus', duration_sec=1.0, exit_code=3, status='CHALLENGE')
    with pytest.raises(ValueError):
        telemetry_db.record_run(subproject='peer', model='opus', duration_sec=1.0, exit_code=3, status='BOGUS')


@pytest.mark.parametrize('setup', ['main', 'master', 'detached', 'nogit'])
def test_sc03_protected_branches_deny_autonomy_and_edits(repo, brief, tmp_path, setup):
    '''SC-03: main, master, detached HEAD and non-git folders deny --allow-edits, autonomy and code writes.'''
    target = repo
    if setup == 'master':
        git(repo, 'checkout', '-q', '-B', 'master')
    elif setup == 'detached':
        git(repo, 'checkout', '-q', '--detach')
    elif setup == 'nogit':
        target = tmp_path / 'plain'
        (target / 'src').mkdir(parents=True)
    for command in (team_cmd('discuss', target, '--brief', brief, '--allow-edits'),
                    team_cmd('session', 'start', target, '--mode', 'autonomous')):
        verdict = must_run(command, target)
        assert verdict['decision'] == 'deny' and verdict['reason'].startswith('PEER TEAM SAFETY'), command
    assert must(hive_enforcer.check_file_write('write_to_file', str(target / 'src' / 'app.py'), {}))['decision'] == 'deny'
    with pytest.raises(hive_team.TeamError) as raised:
        hive_team.start_session(str(target), 'autonomous')
    assert raised.value.code == 2
    with pytest.raises(hive_team.TeamError):
        hive_team.discuss_peer(str(target), str(brief), allow_edits=True, runner=FakeRunner())
    for slug in ('main', 'MASTER', 'team/main', '!!!', ''):
        with pytest.raises(hive_team.TeamError):
            hive_team.sanitize_slug(slug)


def test_sc03_protected_paths_stay_shut_on_team_branch(repo, monkeypatch):
    '''SC-03: Tier-1, .env secrets, ~/.gemini, ~/.claude and Hive scripts stay protected even on team/*.'''
    hive_team.create_team_branch(str(repo), 'guard')
    protected = [repo / 'docker-compose.yml', repo / 'GEMINI.md', repo / 'INFRASTRUCTURE.yml', repo / '.env.global',
                 repo / '.env', repo / '.env.production', Path(hs.HIVE_SCRIPTS_DIR) / 'hive_team.py']
    for path in protected:
        assert hpm.is_protected_path(str(path)) and not hpm.is_team_branch_writable(str(path)), path
    assert not hpm.is_protected_path(str(repo / '.env.example'))
    assert must(hive_enforcer.check_file_write('write_to_file', str(repo / 'docker-compose.yml'), {}))['decision'] == 'force_ask'
    monkeypatch.setattr(hpm, 'git_branch_for_path', lambda path: 'team/guard')
    for home_dir in ('.gemini', '.claude'):
        target = Path.home() / home_dir / 'antigravity' / 'evil.py'
        assert hpm.is_protected_path(str(target)) and not hpm.is_team_branch_writable(str(target))
        assert must(hive_enforcer.check_file_write('write_to_file', str(target), {}))['decision'] == 'deny'


def test_sc03_legacy_hitl_and_pure_ssot_intact():
    '''SC-03: HITL_REASON and the launcher/claude force_ask line are unchanged; hive_team.py is canonical only.'''
    source = Path(str(hive_enforcer.__file__)).read_text(encoding='utf-8')
    assert hive_enforcer.HITL_REASON.startswith('HUMAN-IN-THE-LOOP SHIELD: L0 cannot invoke Claude autonomously.')
    assert 'return {"decision": "force_ask", "reason": f"{HITL_REASON} Loop documents verified in: {project_dir}"}' in source
    live = Path(hs.HIVE_SCRIPTS_DIR).resolve()
    assert hive_team.hive_team_worktree.primary_root(Path(hive_team.__file__).parent) == live
    assert (live / 'hive_team.py').is_file()
    assert not (SKILL_SCRIPTS / 'hive_team.py').exists() and 'hive_team.py' in hive_doctor.CANONICAL_TOOLS
    assert 'hive_team.py' in hs.CANONICAL_HELPER_SCRIPTS


def test_sc04_round_cap_pauses_limit_and_restores_force_ask(repo, brief):
    '''SC-04: reaching max_rounds pauses as PAUSED_LIMIT (exit 4) and relay edits return to force_ask.'''
    hive_team.create_team_branch(str(repo), 'cap')
    hive_team.start_session(str(repo), 'autonomous', max_rounds=2)
    for _ in range(2):
        assert hive_team.discuss_peer(str(repo), str(brief), runner=FakeRunner())[0] == 0
    runner = FakeRunner()
    code, result = hive_team.discuss_peer(str(repo), str(brief), runner=runner)
    assert (code, result['verdict']) == (4, 'PAUSED_LIMIT') and runner.calls == []
    assert must(hive_team.load_session(str(repo)))['status'] == 'PAUSED_LIMIT' and not hpm.is_autonomous_active(str(repo))
    verdict = must_run(team_cmd('discuss', repo, '--brief', brief, '--allow-edits'), repo)
    assert verdict['decision'] == 'force_ask' and verdict['reason'].startswith('PEER TEAM AUTONOMOUS BREAKER')
    assert hive_team.discuss_peer(str(repo), str(brief), runner=runner)[1]['verdict'] == 'SESSION_NOT_ACTIVE'
    hive_team.start_session(str(repo), 'collaborative')
    verdict = must_run(team_cmd('discuss', repo, '--brief', brief, '--allow-edits'), repo)
    assert verdict['reason'].startswith('PEER TEAM COLLABORATIVE CHECKPOINT')
    assert must(hive_team.stop_session(str(repo), 'done'))['status'] == 'STOPPED'
    assert hive_team.discuss_peer(str(repo), str(brief), runner=runner)[0] == 3


def test_sc04_dead_loop_breaker_and_reset(repo, brief):
    '''SC-04: three identical arbiter failures trip PAUSED_DEAD_LOOP (exit 5); a PASS resets the counter.'''
    hive_team.create_team_branch(str(repo), 'loop')
    hive_team.start_session(str(repo), 'autonomous', max_rounds=10)
    fail = [{'verdict': 'FAIL', 'findings': ['src/app.py:%d:1: [FAIL] [ARBITER:ruff] F821 undefined name' % n]}
            for n in (3, 7, 9, 11)]
    passing = {'verdict': 'PASS', 'findings': []}
    arbiter = fake_arbiter(fail[0], fail[1], passing, fail[2], fail[3], dict(fail[0]))
    codes = [hive_team.discuss_peer(str(repo), str(brief), allow_edits=True, runner=FakeRunner(),
                                    arbiter_files=[str(repo / 'src' / 'app.py')], arbiter=arbiter)
             for _ in range(6)]
    assert [code for code, _ in codes] == [1, 1, 0, 1, 1, 5]
    assert [result['consecutive_same_errors'] for _, result in codes] == [1, 2, 0, 1, 2, 3]
    assert codes[-1][1]['status'] == 'PAUSED_DEAD_LOOP'
    state = must(hive_team.load_session(str(repo)))
    state.update(status='ACTIVE')
    hive_team.save_session(str(repo), state)
    assert hive_team.discuss_peer(str(repo), str(brief), runner=FakeRunner())[0] == 5
    other = hive_team.update_error_breaker({'consecutive_same_errors': 2, 'last_error_sig': 'abc'},
                                           {'verdict': 'FAIL', 'findings': ['x.py:1:1: [FAIL] other']})
    assert other['consecutive_same_errors'] == 1 and other['last_error_sig'] != 'abc'


@pytest.mark.parametrize('argv', [
    ['session', 'start', '{repo}', '--mode', 'autonomous', '--max-rounds', '0'],
    ['session', 'start', '{repo}', '--mode', 'collaborative', '--parse-instruction', 'modo autonomo 0 rondas'],
    ['session', 'start', '{repo}', '--mode', 'collaborative', '--max-rounds', 'many'],
    ['branch', '{repo}', 'master']])
def test_sc04_invalid_input_exits_2_with_posix_error(repo, argv):
    '''SC-04: invalid max_rounds or a main/master slug exits 2 with one POSIX line and no traceback.'''
    args = [item.format(repo=repo) for item in argv]
    result = subprocess.run([sys.executable, hive_team.__file__] + args, capture_output=True, text=True)
    assert result.returncode == 2 and ':1:1: [FAIL] [HIVE_TEAM:' in result.stderr
    assert 'Traceback' not in result.stderr and not (repo / '.scratchpad' / 'team_session.json').exists()


def _claude_run_spy(monkeypatch):
    calls = []
    monkeypatch.delenv('HIVE_CLAUDE_BIN', raising=False)
    monkeypatch.setattr(hive_team.subprocess, 'run', lambda argv, **kw: calls.append(argv) or
                        subprocess.CompletedProcess(argv, 0, stdout='ok', stderr=''))
    return calls


def test_sc01_resolve_claude_bin_unwraps_cmd_shim_and_runner_executes_exe(tmp_path, monkeypatch):
    calls = _claude_run_spy(monkeypatch)
    bin_dir = tmp_path / 'node_modules' / '@anthropic-ai' / 'claude-code' / 'bin'
    bin_dir.mkdir(parents=True)
    native, shim = bin_dir / 'claude.exe', tmp_path / 'claude.CMD'
    native.write_text('x', encoding='ascii'), shim.write_text('x', encoding='ascii')
    monkeypatch.setattr(hive_team.os, 'name', 'nt')
    monkeypatch.setattr(hive_team.shutil, 'which', lambda n: str(shim) if n == 'claude.cmd' else None)
    assert hive_team.resolve_claude_bin('claude') == str(native)
    result = hive_team.default_runner(['claude', '--x', 'a,b'], 'p', {}, str(tmp_path))
    assert (result, calls) == ((0, 'ok', ''), [[str(native), '--x', 'a,b']])
    native.unlink()
    assert hive_team.resolve_claude_bin('claude') == str(shim)


def test_sc02_existing_binary_path_and_posix_lookup_pass_through(tmp_path, monkeypatch):
    exe = tmp_path / 'claude'
    exe.write_text('x', encoding='ascii')
    monkeypatch.delenv('HIVE_CLAUDE_BIN', raising=False)
    assert hive_team.resolve_claude_bin(str(exe)) == str(exe)
    monkeypatch.setattr(hive_team.os, 'name', 'posix')
    monkeypatch.setattr(hive_team.shutil, 'which', lambda n: '/usr/bin/' + n)
    assert hive_team.resolve_claude_bin('claude') == '/usr/bin/claude'


def test_sc03_hive_claude_bin_override_present_and_absent(tmp_path, monkeypatch):
    override = tmp_path / 'custom-claude'
    override.write_text('x', encoding='ascii')
    monkeypatch.setattr(hive_team.shutil, 'which', lambda n: '/usr/bin/claude')
    monkeypatch.setenv('HIVE_CLAUDE_BIN', str(override))
    assert hive_team.resolve_claude_bin('claude') == str(override)
    monkeypatch.setenv('HIVE_CLAUDE_BIN', str(tmp_path / 'absent'))
    assert hive_team.resolve_claude_bin('claude') is None


def test_sc04_unresolvable_binary_returns_127_without_raising(tmp_path, monkeypatch):
    calls = _claude_run_spy(monkeypatch)
    monkeypatch.setattr(hive_team.shutil, 'which', lambda n: None)
    result = hive_team.default_runner(['claude', '-p'], 'p', {}, str(tmp_path))
    assert (result, calls) == ((127, '', 'claude binary not found on PATH or HIVE_CLAUDE_BIN'), [])
