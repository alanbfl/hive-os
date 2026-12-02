'''Wave A3 Peer Team V6.0 SC-01..SC-04: GEMINI.md/CLAUDE.md parity in hive_doctor, hive_recall Peer Team identity,
hive_team finish/merge with Arbiter gating and live memory, arbiter_findings, and the finish --merge force_ask gate.'''
import json
import subprocess
import sys
from pathlib import Path

import pytest

import hive_doctor
import hive_order_hash
import hive_enforcer
import hive_peer_mode as hpm
import hive_recall
import hive_team
import knowledge_linter
import lessons_manager as lm

HOME = Path.home()
GEMINI = HOME / '.gemini' / 'config' / 'GEMINI.md'
CLAUDE = HOME / '.claude' / 'CLAUDE.md'
SCRIPTS = Path(hive_team.__file__).resolve().parent
GIT_ID = ['-c', 'user.name=Hive Test', '-c', 'user.email=hive@test.invalid', '-c', 'commit.gpgsign=false']
FINDING = 'src/app.py:1:1: [FAIL] F821 undefined name missing_name'
PASS_REPORT = {'verdict': 'PASS', 'findings': []}
FAIL_REPORT = {'verdict': 'FAIL', 'findings': [FINDING]}

def git(repo, *args):
    return subprocess.run(['git', '-C', str(repo)] + GIT_ID + list(args), capture_output=True, text=True,
                          check=True).stdout.strip()

@pytest.fixture
def repo(tmp_path):
    root = tmp_path / 'repo'
    (root / 'src').mkdir(parents=True)
    (root / 'src' / 'app.py').write_text('VALUE = 1\n', encoding='ascii')
    subprocess.run(['git', 'init', '-q', '-b', 'main', str(root)], check=True)
    for key, value in (('user.name', 'Hive Test'), ('user.email', 'hive@test.invalid'), ('commit.gpgsign', 'false')):
        git(root, 'config', key, value)
    git(root, 'add', '-A')
    git(root, 'commit', '-q', '-m', 'init')
    return root.resolve()

@pytest.fixture
def brief(tmp_path):
    path = tmp_path / 'brief.md'
    path.write_text('Audit the relay edit of src/app.py.\n', encoding='ascii')
    return path

class Recorder:
    '''Fake arbiter: records the judged files and returns a canned report.'''
    def __init__(self, report):
        self.report, self.calls = report, []

    def __call__(self, workspace, files):
        self.calls.append(list(files))
        return dict(self.report)

class FakeRunner:
    '''Fake claude runner that never calls the paid API; optionally edits the workspace like a relay peer.'''
    def __init__(self, edit=None):
        self.edit, self.prompts = edit, []

    def __call__(self, argv, prompt, env, cwd):
        self.prompts.append(prompt)
        if self.edit:
            self.edit()
        return 0, json.dumps({'session_id': 'sess-a3', 'result': 'Review.\nVERDICT: AGREE'}), ''

def relay_commit(repo, slug, body='VALUE = 2\n'):
    hive_team.create_team_branch(str(repo), slug)
    (repo / 'src' / 'app.py').write_text(body, encoding='ascii')
    git(repo, 'commit', '-q', '-am', 'relay ' + slug)
    return 'team/' + slug

def head(repo):
    return git(repo, 'rev-parse', '--abbrev-ref', 'HEAD')

def record_fresh_review(repo):
    '''Records a peer review of HEAD^{tree} in the session debate_log, as discuss_peer does on a clean tree.'''
    with open(repo / '.git' / 'info' / 'exclude', 'a', encoding='ascii') as handle:
        handle.write('.scratchpad/\n')
    state = hive_team.load_session(str(repo)) or hive_team.new_state('collaborative', 'team/review', 6)
    state['debate_log'] = list(state.get('debate_log') or []) + [
        {'round': 1, 'verdict': 'AGREE', 'allow_edits': False, 'reviewed_tree': git(repo, 'rev-parse', 'HEAD^{tree}')}]
    hive_team.save_session(str(repo), state)

def team_cmd(*args):
    return 'python ' + hpm.PEER_SCRIPT_PATH + ' ' + ' '.join(str(arg) for arg in args)

def run_cmd(command, cwd):
    return hive_enforcer.check_run_command({'CommandLine': command, 'Cwd': str(cwd)}, '', [str(cwd)])

def recall_message(workspace):
    return hive_recall.process_pre_invocation({'workspacePaths': [str(workspace)]})['injectSteps'][0]['ephemeralMessage']

def write_constitutions(home):
    paths = {'gemini': home.joinpath(*hive_doctor.GEMINI_CONFIG_REL), 'claude': home / '.claude' / 'CLAUDE.md'}
    for path in paths.values():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('# Constitution\n' + '\n'.join(hive_doctor.PARITY_MARKERS) + '\n', encoding='ascii')
    return paths

def test_sc01_live_constitutions_symmetric_lean_and_hygienic():
    '''SC-01: live GEMINI.md and CLAUDE.md carry every Peer Team marker, stay ASCII/LF, lean and fossil-free.'''
    raw = (GEMINI.read_bytes(), CLAUDE.read_bytes())
    assert b'\r' not in raw[0] + raw[1]
    gemini, claude = raw[0].decode('ascii'), raw[1].decode('ascii')
    for marker in hive_doctor.PARITY_MARKERS:
        assert marker in gemini and marker in claude, marker
    assert 'V6.0' in gemini and '3.0. **The Hive Peer Team Paradigm - Default Workflow:**' in gemini
    for token in ('Resumen para Alan', 'Modo autonomo X rondas', 'finish --merge', 'PAUSED_DEAD_LOOP', 'lessons_cold.md',
                  '3.8. **The Multi-Scenario & Anti-Happy-Path Law:**', '<scenario_matrix>'):
        assert token in gemini, token
    for token in ('## The Hive Peer Team', '--resume', 'Resumen para Alan', 'VERDICT: REVISE', 'VERDICT: AGREE',
                  'scenario_gate.py', 'multi-scenario-engineering.md'):
        assert token in claude, token
    claude_lines = claude.splitlines()
    assert len(claude_lines) < 150 and len(gemini.splitlines()) < 150
    assert knowledge_linter.check_prompt_hygiene(str(CLAUDE)) == []
    assert hive_doctor.check_constitution_parity(str(HOME)) == []

def test_sc01_live_hive_doctor_constitution_parity_pass():
    '''SC-01: live hive_doctor.py --json scores 1.0 PASS with constitution_parity PASS and no findings.'''
    result = subprocess.run([sys.executable, str(SCRIPTS / 'hive_doctor.py'), '--json'], capture_output=True,
                            text=True, timeout=600)
    report = json.loads(result.stdout)
    assert result.returncode == 0 and report['score'] == 1.0 and report['verdict'] == 'PASS'
    assert report['findings'] == [] and report['checks']['constitution_parity'] == {'verdict': 'PASS', 'findings': 0}

def test_sc01_recall_identity_is_peer_team_default(tmp_path):
    '''SC-01: the PreInvocation identity makes the Peer Team the default and keeps OS and main protected.'''
    for token in ('Peer Team', 'Alan', 'Claude', 'V6.0'):
        assert token in hive_recall.L0_IDENTITY, token
    for token in ('team/*', 'hive_team.py', 'hive_arbiter.py', "'Modo autonomo X rondas'", "'Resumen para Alan'",
                  'finish --merge', '~/.gemini', '~/.claude', 'C:\\The_Hive\\scripts', 'l1_orders.txt'):
        assert token in hive_recall.L0_HARD_CONSTRAINTS, token
    assert hive_recall.L0_IDENTITY + '\n' + hive_recall.L0_HARD_CONSTRAINTS in recall_message(tmp_path / 'absent')

def test_sc01_finish_merge_after_force_ask_records_top15_lesson(repo, tmp_path):
    '''SC-01: finish --merge stops at force_ask, then merges team/* into main after Arbiter PASS with a live lesson.'''
    branch = relay_commit(repo, 'ship')
    hive_team.start_session(str(repo), 'autonomous', max_rounds=4)
    gate = (run_cmd(team_cmd('finish', repo, '--merge', '--json'), repo) or {})
    assert gate['decision'] == 'force_ask' and gate['reason'].startswith(hpm.MERGE_REASON)
    arbiter, live = Recorder(PASS_REPORT), tmp_path / 'hive'
    record_fresh_review(repo)
    code, result = hive_team.finish_team_branch(str(repo), merge=True, lesson_topic='merge-gate',
                                                lesson_text='Merge team branches only after Arbiter PASS.',
                                                lesson_source='ALAN', arbiter=arbiter, live_root=live)
    app = str(repo / 'src' / 'app.py')
    assert (code, result['verdict'], result['exit_code'], result['merged']) == (0, 'MERGED', 0, True)
    assert result['branch'] == branch and result['base_branch'] == 'main' and result['arbiter'] == 'PASS'
    assert result['changed_files'] == [app] and arbiter.calls == [[app]] and result['arbiter_findings'] == []
    assert head(repo) == 'main' and git(repo, 'log', '-1', '--format=%s') == 'relay ship'
    assert (repo / 'src' / 'app.py').read_text(encoding='ascii') == 'VALUE = 2\n'
    assert (hive_team.load_session(str(repo)) or {}).get('status') == 'MERGED'
    assert result['lesson_recorded']['action'] == 'ADDED' and result['lesson_recorded']['active_count'] <= 15
    assert 'Merge team branches only after Arbiter PASS.' in lm.format_live_memory('repo', root=live)

def test_sc01_discuss_exposes_arbiter_findings_and_peer_hint(repo, brief):
    '''SC-01: discuss_peer returns arbiter_findings and the peer directive carries the hive_arbiter.py hint.'''
    hive_team.create_team_branch(str(repo), 'relay')
    hive_team.start_session(str(repo), 'collaborative')

    def edit():
        (repo / 'src' / 'app.py').write_text('VALUE = 3\n', encoding='ascii')

    runner = FakeRunner(edit)
    code, result = hive_team.discuss_peer(str(repo), str(brief), allow_edits=True, runner=runner,
                                          arbiter=Recorder(PASS_REPORT))
    assert (code, result['arbiter'], result['arbiter_findings']) == (0, 'PASS', [])
    assert 'C:\\The_Hive\\scripts\\hive_arbiter.py <workspace> --files <paths> --json' in runner.prompts[0]
    assert 'pyright' in hive_team.PEER_DIRECTIVE and 'Resumen para Alan' in hive_team.PEER_DIRECTIVE
    code, result = hive_team.discuss_peer(str(repo), str(brief), runner=FakeRunner())
    assert code == 0 and result['arbiter'] is None and result['arbiter_findings'] == []

def test_sc02_finish_without_merge_leaves_main_untouched_without_hitl(repo, tmp_path, capsys):
    '''SC-02: finish without --merge is READY_FOR_MERGE (arbiter SKIPPED when unchanged), keeps main, no HITL.'''
    hive_team.create_team_branch(str(repo), 'ready')
    assert hive_team.main(['finish', str(repo), '--json']) == 0
    idle = json.loads(capsys.readouterr().out)
    assert (idle['verdict'], idle['arbiter'], idle['changed_files'], idle['merged']) == (
        'READY_FOR_MERGE', 'SKIPPED', [], False)
    branch = relay_commit(repo, 'ready')
    main_before, arbiter = git(repo, 'rev-parse', 'main'), Recorder(PASS_REPORT)
    code, result = hive_team.finish_team_branch(str(repo), arbiter=arbiter, live_root=tmp_path / 'hive')
    assert (code, result['verdict'], result['merged'], result['arbiter']) == (0, 'READY_FOR_MERGE', False, 'PASS')
    assert result['lesson_recorded'] is None and 'app.py' in result['diff_stat'] and len(arbiter.calls) == 1
    assert git(repo, 'rev-parse', 'main') == main_before and head(repo) == branch
    assert not (tmp_path / 'hive').exists()
    for command in (team_cmd('finish', repo), team_cmd('finish', repo, '--json'),
                    team_cmd('finish', repo, '--base', 'main', '--lesson-topic', 'gate', '--lesson-text', 'ok')):
        assert run_cmd(command, repo) is None, command

@pytest.mark.parametrize('present', ((), ('gemini',), ('claude',)))
def test_sc02_parity_noop_when_a_constitution_is_absent(tmp_path, present):
    '''SC-02: check_constitution_parity returns [] unless both GEMINI.md and CLAUDE.md exist.'''
    paths = {'gemini': tmp_path.joinpath(*hive_doctor.GEMINI_CONFIG_REL), 'claude': tmp_path / '.claude' / 'CLAUDE.md'}
    for name in present:
        paths[name].parent.mkdir(parents=True, exist_ok=True)
        paths[name].write_text('# no markers\n', encoding='ascii')
    assert hive_doctor.check_constitution_parity(str(tmp_path)) == []

def test_sc02_recall_preserves_multi_scenario_suffix(repo, tmp_path):
    '''SC-02: recall keeps L0_POLYREPO_MANDATE + newline + L0_MULTI_SCENARIO_MANDATE as the message suffix.'''
    suffix = hive_recall.L0_POLYREPO_MANDATE + '\n' + hive_recall.L0_MULTI_SCENARIO_MANDATE
    hive_team.create_team_branch(str(repo), 'recall')
    for workspace in (repo, tmp_path / 'absent'):
        message = recall_message(workspace)
        assert message.endswith(suffix)
        assert message.index(hive_recall.L0_IDENTITY) < message.index(hive_recall.L0_ANTI_SYCOPHANCY)

@pytest.mark.parametrize('side', ('gemini', 'claude'))
@pytest.mark.parametrize('marker', hive_doctor.PARITY_MARKERS)
def test_sc03_missing_marker_is_parity_drift_exit_1(tmp_path, monkeypatch, side, marker):
    '''SC-03: dropping any Peer Team marker from either constitution yields CONSTITUTION_PARITY_DRIFT and exit 1.'''
    home = tmp_path / 'home'
    paths = write_constitutions(home)
    assert hive_doctor.check_constitution_parity(str(home)) == []
    paths[side].write_text(paths[side].read_text(encoding='ascii').replace(marker, 'gone'), encoding='ascii')
    findings = hive_doctor.check_constitution_parity(str(home))
    assert len(findings) == 1 and findings[0].startswith(str(paths[side]) + ':1:1: ')
    assert findings[0].endswith('[CONSTITUTION_PARITY_DRIFT] missing Peer Team contract marker: ' + marker)
    for name in ('check_harness', 'check_hygiene', 'check_canonical_tools', 'check_index'):
        monkeypatch.setattr(hive_doctor, name, lambda *args: [])
    monkeypatch.setattr(hive_doctor, 'load_engines', lambda root, home_dir: (None, None, None))
    report = hive_doctor.run_doctor(str(tmp_path), str(home), check_subprojects=False)
    assert (report['exit_code'], report['verdict'], report['findings']) == (1, 'FAIL', findings)
    assert report['checks']['constitution_parity'] == {'verdict': 'FAIL', 'findings': 1}
    assert hive_doctor.main(['--root', str(tmp_path), '--home', str(home), '--no-subprojects', '--json']) == 1

@pytest.mark.parametrize('base', ('main', 'master'))
def test_sc03_finish_on_protected_branch_exits_2(repo, capsys, base):
    '''SC-03: finish on main or master exits 2 and the enforcer denies finish --merge off team/*.'''
    if base == 'master':
        git(repo, 'branch', '-m', 'main', 'master')
    assert hive_team.main(['finish', str(repo), '--merge']) == 2
    err = capsys.readouterr().err
    assert '[FAIL] [HIVE_TEAM:finish]' in err and 'requires a team/* branch' in err and err.rstrip().endswith(base)
    gate = (run_cmd(team_cmd('finish', repo, '--merge'), repo) or {})
    assert gate['decision'] == 'deny' and hpm.MERGE_SAFETY_REASON in gate['reason']

def test_sc03_dirty_merge_refused_and_force_ask_in_autonomous(repo, brief):
    '''SC-03: an active autonomous session still force_asks finish --merge, and a dirty tree refuses the merge.'''
    branch = relay_commit(repo, 'dirty')
    hive_team.start_session(str(repo), 'autonomous', max_rounds=6)
    assert hpm.is_autonomous_active(str(repo))
    assert run_cmd(team_cmd('discuss', repo, '--brief', brief, '--allow-edits'), repo) is None
    gate = (run_cmd(team_cmd('finish', repo, '--merge'), repo) or {})
    assert gate['decision'] == 'force_ask' and 'even inside an active autonomous session' in gate['reason']
    (repo / 'src' / 'app.py').write_text('VALUE = 9\n', encoding='ascii')
    main_before, arbiter = git(repo, 'rev-parse', 'main'), Recorder(PASS_REPORT)
    with pytest.raises(hive_team.TeamError) as caught:
        hive_team.finish_team_branch(str(repo), merge=True, arbiter=arbiter)
    assert caught.value.code == 2 and 'uncommitted changes' in str(caught.value) and 'src/app.py' in str(caught.value)
    assert arbiter.calls == [] and git(repo, 'rev-parse', 'main') == main_before and head(repo) == branch
    assert (hive_team.load_session(str(repo)) or {}).get('status') == 'ACTIVE'

def test_sc04_arbiter_failure_blocks_merge_and_reports_findings(repo, tmp_path):
    '''SC-04: Arbiter FAIL exits 1 with ARBITER_FAILED and findings, never merges and records no lesson.'''
    branch = relay_commit(repo, 'broken', 'VALUE = missing_name\n')
    record_fresh_review(repo)
    main_before, live = git(repo, 'rev-parse', 'main'), tmp_path / 'hive'
    code, result = hive_team.finish_team_branch(str(repo), merge=True, lesson_topic='gate', lesson_text='never kept',
                                                arbiter=Recorder(FAIL_REPORT), live_root=live)
    assert (code, result['verdict'], result['exit_code'], result['merged'], result['arbiter']) == (
        1, 'ARBITER_FAILED', 1, False, 'FAIL')
    assert result['arbiter_findings'] == [FINDING] and result['branch'] == branch and result['base_branch'] == 'main'
    assert git(repo, 'rev-parse', 'main') == main_before and head(repo) == branch and not live.exists()
    code, result = hive_team.finish_team_branch(str(repo), arbiter=Recorder({'verdict': 'FAIL'}))
    assert code == 1 and result['arbiter_findings'] == ['arbiter verdict FAIL']

def test_sc04_discuss_relay_returns_arbiter_findings_on_failure(repo, brief):
    '''SC-04: a relay round whose Arbiter fails exits 1 and returns the non-empty arbiter_findings.'''
    hive_team.create_team_branch(str(repo), 'relayfail')
    hive_team.start_session(str(repo), 'autonomous', max_rounds=3)

    def edit():
        (repo / 'src' / 'app.py').write_text('VALUE = missing_name\n', encoding='ascii')

    code, result = hive_team.discuss_peer(str(repo), str(brief), allow_edits=True, runner=FakeRunner(edit),
                                          arbiter=Recorder(FAIL_REPORT))
    assert (code, result['arbiter'], result['arbiter_findings']) == (1, 'FAIL', [FINDING])
    assert result['consecutive_same_errors'] == 1

def test_sc04_merge_conflict_aborts_cleanly_back_on_team_branch(repo):
    '''SC-04: a conflicting merge is aborted, main keeps its commit and the team branch is checked out again.'''
    branch = relay_commit(repo, 'clash')
    git(repo, 'checkout', '-q', 'main')
    (repo / 'src' / 'app.py').write_text('VALUE = 5\n', encoding='ascii')
    git(repo, 'commit', '-q', '-am', 'main diverges')
    git(repo, 'checkout', '-q', branch)
    main_before = git(repo, 'rev-parse', 'main')
    record_fresh_review(repo)
    code, result = hive_team.finish_team_branch(str(repo), merge=True, arbiter=Recorder(PASS_REPORT))
    assert (code, result['verdict'], result['merged']) == (1, 'STALE_PEER_REVIEW', False)
    assert git(repo, 'rev-parse', 'main') == main_before and head(repo) == branch
    assert not (repo / '.git' / 'MERGE_HEAD').exists() and git(repo, 'status', '--porcelain') == ''

@pytest.mark.parametrize('argv, needle', ((['--lesson-topic', 'gate'], 'both --lesson-topic and --lesson-text'), (
    ['--lesson-text', 'orphan'], 'both --lesson-topic and --lesson-text'), (['--base', 'develop'], 'base branch')))
def test_sc04_invalid_finish_input_exits_2_with_posix_error(repo, capsys, argv, needle):
    '''SC-04: invalid finish input exits 2 with one POSIX line and leaves main untouched.'''
    relay_commit(repo, 'input')
    main_before = git(repo, 'rev-parse', 'main')
    assert hive_team.main(['finish', str(repo)] + argv) == 2
    err = capsys.readouterr().err
    assert ':1:1: [FAIL] [HIVE_TEAM:finish]' in err and needle in err
    assert git(repo, 'rev-parse', 'main') == main_before

# Wave A4 Peer Team Default Closure: SC-01..SC-04 for the skills, the launcher gate and the main-branch directive.
SKILLS = HOME / '.gemini' / 'config' / 'skills'
LAUNCHER = SKILLS / 'l1-order-compiler' / 'scripts' / 'l1_launcher.py'
DIRECTIVE = 'PEER TEAM DIRECTIVE: Workspace is on '

def ascii_lines(path, cap):
    raw = path.read_bytes()
    assert b'\r' not in raw and len(raw.decode('ascii').splitlines()) < cap, path
    return raw.decode('ascii')

def order_text(*targets, rollback=''):
    return '<task>\nEXECUTE: x\nTARGETS:\n' + ''.join('- %s\n' % t for t in targets) + '</task>\n' + rollback

def launch(repo, monkeypatch, orders=None):
    '''Runs the launcher command through check_run_command with the loop and governance gates satisfied.'''
    if orders is not None:
        (repo / '.scratchpad').mkdir(exist_ok=True)
        (repo / '.scratchpad' / 'l1_orders.txt').write_text(orders, encoding='ascii')
    for name in ('launch_violation', 'check_persistence_loop'):
        monkeypatch.setattr(hive_enforcer, name, lambda *args: None)
    monkeypatch.setattr(hive_enforcer, 'resolve_project_dir', lambda *args: str(repo))
    return run_cmd('python ' + str(LAUNCHER) + ' ' + str(repo), repo) or {}

def assert_hitl(decision):
    assert decision['decision'] == 'force_ask' and decision['reason'].startswith(hive_enforcer.HITL_REASON), decision

def assert_peer_deny(decision, repo):
    assert decision['decision'] == 'deny' and decision['reason'].startswith(hpm.PEER_WORKFLOW_DENY_HEAD), decision
    assert hpm.PEER_SCRIPT_PATH + ' branch ' + str(repo) + ' <slug>' in decision['reason']
    assert 'discuss' in decision['reason'] and '<remote_rollback>' in decision['reason']

def test_sc01_peer_team_skills_and_constitution_close_legacy_paths():
    '''SC-01: hive-peer-team is the default skill, sota drops the L0/L1 prohibition, l1 and GEMINI 3.1 are scoped.'''
    peer = ascii_lines(SKILLS / 'hive-peer-team' / 'SKILL.md', 120)
    for token in ('name: hive-peer-team', 'DEFAULT workflow for ALL product', 'BEFORE l1-order-compiler',
                  'hive_team.py branch <workspace> <slug>', '--mode autonomous --parse-instruction',
                  "'Modo autonomo X rondas'", 'hive_team.py discuss', '--resume', 'VERDICT: CHALLENGE',
                  'VERDICT: REVISE', 'VERDICT: AGREE', 'hive_arbiter.py', "'Resumen para Alan'",
                  '.scratchpad/peer_reply.md', 'hive_team.py finish <workspace>', '--merge', '<remote_rollback>',
                  'Mode 1 governance onboarding', '~/.gemini', '~/.claude', 'C:\\The_Hive\\scripts'):
        assert token in peer, token
    sota = ascii_lines(SKILLS / 'software-engineering-sota' / 'SKILL.md', 100)
    for token in ('NO_CHATTER', 'L0/L1 Delegation Paradigm', 'STRICTLY FORBIDDEN from using', '<!--'):
        assert token not in sota, token
    for token in ('Peer Team V6.0', 'team/*', 'hive_team.py', 'hive_arbiter.py', '500 lines', 'INFRASTRUCTURE.yml',
                  'Vault Distribution Rule', 'Zero Trust Integration', 'Reality-Grounding', 'Anti-Disclaimer',
                  'Multi-Role Regression Matrix', 'Defensive Substrate'):
        assert token in sota, token
    l1 = ascii_lines(SKILLS / 'l1-order-compiler' / 'SKILL.md', 340)
    for token in ('hive-peer-team', 'DEFAULT for ALL project', 'Mode 1 governance onboarding', '<remote_rollback>',
                  'PEER TEAM WORKFLOW', 'scenario_gate.py', '<scenario_matrix>'):
        assert token in l1, token
    gemini = ascii_lines(GEMINI, 140)
    assert '3.1. **Protected OS, Tier-1 & Main-Branch Delegation Law:** All product and project code' in gemini
    assert 'The Sovereign Delegation Law' not in gemini and 'STRICTLY FORBIDDEN from mutating production' not in gemini
    assert gemini.index('3.0. **The Hive Peer Team') < gemini.index('3.1. **Protected OS') < gemini.index('3.8. **')

@pytest.mark.parametrize('base', ('main', 'master'))
def test_sc01_main_branch_code_write_redirects_to_hive_team(repo, base):
    '''SC-01: a direct code write on main/master is denied with PEER TEAM BRANCH PROTECTION and hive_team.py guidance.'''
    if base == 'master':
        git(repo, 'branch', '-m', 'main', 'master')
    decision = hive_enforcer.check_file_write('write_to_file', str(repo / 'src' / 'app.py'), {}) or {}
    assert decision['decision'] == 'deny' and decision['reason'].startswith('PEER TEAM BRANCH PROTECTION: ')
    assert 'hive_team.py branch <workspace> <slug>' in decision['reason'] and 'hive_arbiter.py' in decision['reason']
    hive_team.create_team_branch(str(repo), 'unlock')
    assert hive_enforcer.check_file_write('write_to_file', str(repo / 'src' / 'app.py'), {}) is None

@pytest.mark.parametrize('target', ('src/app.py', 'ABS'))
def test_sc01_launcher_denied_for_product_code_orders(repo, monkeypatch, target):
    '''SC-01: l1_launcher.py for an order targeting product code (src/app.py) is denied toward hive_team.py.'''
    path = str(repo / 'src' / 'app.py') if target == 'ABS' else target
    decision = launch(repo, monkeypatch, order_text(path))
    assert_peer_deny(decision, repo)
    assert 'app.py' in decision['reason'] and hive_enforcer.HITL_REASON not in decision['reason']

@pytest.mark.parametrize('kind', ('os_gemini', 'os_claude', 'hive_scripts', 'tier1', 'governance', 'remote', 'none',
                                  'no_targets'))
def test_sc02_permitted_launches_keep_hitl_force_ask(repo, monkeypatch, kind):
    '''SC-02: OS, Tier-1, Mode 1 governance, peer-approved <remote_rollback> and order-less launches pass to HITL
    force_ask.'''
    rollback = '<remote_rollback>\nSTRATEGY: AUTO_SNAPSHOT\nROLLBACK_CMD: restore\n</remote_rollback>\n'
    orders = {
        'os_gemini': order_text(HOME / '.gemini' / 'antigravity' / 'hive_enforcer.py'),
        'os_claude': order_text(HOME / '.claude' / 'rules' / 'core.md'),
        'hive_scripts': order_text(Path(hpm.HIVE_SCRIPTS_DIR) / 'hive_team.py'),
        'tier1': order_text(repo / 'docker-compose.yml'),
        'governance': order_text(repo / 'CLAUDE.md', repo / 'AGENTS.md', repo / '.claude' / 'rules' / 'core.md',
                                 repo / 'IDEA.md', repo / 'TASKS.md', repo / 'AUDIT.md'),
        'remote': order_text(repo / 'src' / 'app.py', rollback=rollback),
        'none': None,
        'no_targets': '<task>\nEXECUTE: x\n</task>\n'}[kind]
    if kind == 'remote':
        hive_team.save_session(str(repo), dict(hive_team.new_state('collaborative', 'main', 6), debate_log=[
            {'round': 1, 'verdict': 'AGREE', 'allow_edits': False, 'at': hive_team.now_iso(),
             'order_sha256': hive_order_hash.order_sha256(orders)}]))
    assert_hitl(launch(repo, monkeypatch, orders))
    if orders is not None:
        assert hpm.legacy_launcher_violation(str(repo)) is None
    assert hpm.legacy_launcher_violation('') is None

def test_sc02_recall_silent_on_team_branch_and_system_workspaces(repo, tmp_path):
    '''SC-02: no PEER TEAM DIRECTIVE on a team/* branch, a non-git system folder, or ~/.gemini.'''
    plain = tmp_path / 'plain'
    plain.mkdir()
    hive_team.create_team_branch(str(repo), 'quiet')
    suffix = hive_recall.L0_POLYREPO_MANDATE + '\n' + hive_recall.L0_MULTI_SCENARIO_MANDATE
    for workspace in (repo, plain):
        message = recall_message(workspace)
        assert DIRECTIVE not in message and message.endswith(suffix), workspace
    assert hive_recall.main_branch_directive(str(HOME / '.gemini'), 'main') is None
    assert hive_recall.main_branch_directive(hive_recall.HIVE_ROOT_DIR, 'main') is None
    assert hive_recall.main_branch_directive(str(repo), 'team/quiet') is None

@pytest.mark.parametrize('kind, allowed', (('product_and_governance', False), ('product_and_os', False),
                                           ('blank_rollback', False)))
def test_sc03_mixed_targets_denied_even_with_os_target(repo, monkeypatch, kind, allowed):
    '''SC-03: mixed product targets are denied, even beside an OS/Tier-1 target; a blank rollback is no exemption.'''
    product = repo / 'src' / 'app.py'
    orders = {'product_and_governance': order_text(repo / 'TASKS.md', product),
              'product_and_os': order_text(product, Path(hpm.HIVE_SCRIPTS_DIR) / 'hive_arbiter.py'),
              'blank_rollback': order_text(product, rollback='<remote_rollback>\n  \n</remote_rollback>\n')}[kind]
    decision = launch(repo, monkeypatch, orders)
    if allowed:
        assert_hitl(decision)
    else:
        assert_peer_deny(decision, repo)
        assert 'TASKS.md' not in decision['reason']

@pytest.mark.parametrize('base', ('main', 'master'))
def test_sc03_recall_directive_on_main_or_master(repo, base):
    '''SC-03: a git subproject on main or master gets the PEER TEAM DIRECTIVE inside its workspace block.'''
    if base == 'master':
        git(repo, 'branch', '-m', 'main', 'master')
    message = recall_message(repo)
    line = DIRECTIVE + base + '. Open a team/* branch via python C:\\The_Hive\\scripts\\hive_team.py branch <ws> <slug>'
    assert line in message and '(do not use l1_launcher.py for product code).' in message
    assert message.index('Active Workspace: ' + str(repo)) < message.index(DIRECTIVE)
    assert message.index(DIRECTIVE) < message.index('[L0 SOVEREIGN ARCHITECT IDENTITY]')
    assert message.endswith(hive_recall.L0_POLYREPO_MANDATE + '\n' + hive_recall.L0_MULTI_SCENARIO_MANDATE)

@pytest.mark.parametrize('kind', ('directory', 'bad_utf8'))
def test_sc04_unreadable_orders_fail_safe_to_hitl(repo, monkeypatch, kind):
    '''SC-04: an unreadable l1_orders.txt never crashes check_run_command and keeps the HITL force_ask.'''
    orders = repo / '.scratchpad' / 'l1_orders.txt'
    if kind == 'directory':
        orders.mkdir(parents=True)
    else:
        orders.parent.mkdir()
        orders.write_bytes(b'<task>\nTARGETS:\n- src/app.py\xff\xfe\n</task>\n')
    assert hpm.legacy_launcher_violation(str(repo)) is None
    assert_hitl(launch(repo, monkeypatch))

def test_sc04_protected_os_paths_stay_denied_even_on_team_branch(repo, monkeypatch):
    '''SC-04: OS and Hive scripts paths keep the strict OS/Tier-1 deny, even on a verified team/* branch.'''
    hive_team.create_team_branch(str(repo), 'os')
    monkeypatch.setattr(hpm, 'HIVE_SCRIPTS_DIR', str(repo / 'scripts'))
    for target in (repo / 'scripts' / 'tool.py', HOME / '.gemini' / 'antigravity' / 'hive_enforcer.py',
                   HOME / '.claude' / 'hooks' / 'hook.py'):
        decision = hive_enforcer.check_file_write('write_to_file', str(target), {}) or {}
        assert decision['decision'] == 'deny' and 'OS/TIER-1 PROTECTION' in decision['reason'], target
        assert 'l1_orders.txt' in decision['reason'] and 'l1_launcher.py' in decision['reason']
        assert 'PEER TEAM BRANCH PROTECTION' not in decision['reason']
    assert hive_enforcer.check_file_write('write_to_file', str(repo / 'src' / 'app.py'), {}) is None
