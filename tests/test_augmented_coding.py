'''Wave A5 Augmented Coding scenarios SC-01..SC-04: the Test-Count Ratchet in hive_arbiter, Tidy First round kinds,
atomic checkpoints and opt-in TCR in hive_team and hive_team_git, and the --allow-test-deletion force_ask gate.'''
import json
import subprocess
from pathlib import Path

import pytest

import hive_arbiter
import hive_enforcer
import hive_peer_mode as hpm
import hive_team
import hive_team_git

SKILL_MD = Path.home() / '.gemini' / 'config' / 'skills' / 'hive-peer-team' / 'SKILL.md'
PASS_REPORT = {'verdict': 'PASS', 'findings': []}
FAIL_FINDING = 'src/app.py:1:1: [FAIL] [ARBITER:pytest] assert 1 == 2'
FAIL_REPORT = {'verdict': 'FAIL', 'findings': [FAIL_FINDING]}
CALC_TESTS = ('import pytest\n\n\ndef test_add():\n    assert 1 + 1 == 2\n\n\ndef test_sub():\n    assert 2 - 1 == 1\n'
              '\n\nclass TestOps:\n    def test_mul(self):\n        assert 2 * 2 == 4\n')
JS_TESTS = "test('adds', () => {});\nit('subtracts', () => {});\n"
NO_SUB = CALC_TESTS.replace('\n\ndef test_sub():\n    assert 2 - 1 == 1\n', '')


def git(repo, *args):
    return subprocess.run(['git', '-C', str(repo)] + list(args), capture_output=True, text=True,
                          check=True).stdout.strip()


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='ascii', newline='\n')


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / 'repo'
    write(root / 'src' / 'app.py', 'VALUE = 1\n')
    write(root / 'tests' / 'test_calc.py', CALC_TESTS)
    write(root / 'tests' / 'calc.test.js', JS_TESTS)
    subprocess.run(['git', 'init', '-q', '-b', 'main', str(root)], check=True)
    for key, value in (('user.name', 'Hive Test'), ('user.email', 'hive@test.invalid'),
                       ('commit.gpgsign', 'false'), ('core.autocrlf', 'false')):
        git(root, 'config', key, value)
    git(root, 'add', '-A')
    git(root, 'commit', '-q', '-m', 'init')
    git(root, 'checkout', '-q', '-b', 'team/a5')
    return root


@pytest.fixture
def brief(tmp_path):
    path = tmp_path / 'brief.md'
    write(path, 'Relay round for src/app.py.\n')
    return path


class FakeRunner:
    '''Pluggable claude runner: records each prompt and applies the peer edit; never calls the paid API.'''

    def __init__(self, edit=None):
        self.prompts, self.edit = [], edit

    def __call__(self, argv, prompt, env, cwd):
        self.prompts.append(prompt)
        if self.edit:
            self.edit()
        return 0, json.dumps({'session_id': 'sess-a5', 'result': 'Done.\nVERDICT: AGREE'}), ''


def discuss(repo, brief, tmp_path, edit=None, report=None, **kwargs):
    runner = FakeRunner(edit)
    code, result = hive_team.discuss_peer(str(repo), str(brief), allow_edits=True, runner=runner,
                                          arbiter=lambda workspace, files: dict(report or PASS_REPORT),
                                          live_root=tmp_path / 'hive', **kwargs)
    return code, result, runner


def ratchet(repo, *paths, base='HEAD'):
    return [item['message'] for item in hive_arbiter.check_test_ratchet(str(repo), [str(p) for p in paths], base)]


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


def test_sc01_added_passing_test_clears_ratchet(repo):
    '''SC-01: adding a passing test keeps every baseline test, so the ratchet passes with zero findings.'''
    path = repo / 'tests' / 'test_calc.py'
    write(path, CALC_TESTS + '\n\ndef test_div():\n    assert 4 / 2 == 2\n')
    write(repo / 'tests' / 'calc.test.js', JS_TESTS + "test('divides', () => {});\n")
    assert ratchet(repo, path, repo / 'tests' / 'calc.test.js') == []
    checks, found = hive_arbiter.level4(str(repo), [str(path)], False, check_ratchet=True)
    assert checks == {'pytest': 'SKIPPED', 'npm_test': 'SKIPPED', 'test_ratchet': 'PASS'} and found == []


def test_sc01_structural_checkpoint_commits_atomically_without_scratchpad(repo, brief, tmp_path):
    '''SC-01: --kind structural --checkpoint commits one [structural] round commit and never .scratchpad/.'''
    def edit():
        write(repo / 'src' / 'app.py', 'VALUE = 1  # tidy\n')
        write(repo / 'src' / 'helpers.py', 'HELP = 1\n')
        write(repo / '.scratchpad' / 'notes.md', 'scratch\n')

    code, result, runner = discuss(repo, brief, tmp_path, edit, kind='structural', checkpoint=True)
    assert (code, result['arbiter'], result['kind'], result['tcr_reverted']) == (0, 'PASS', 'structural', False)
    assert result['checkpoint_commit'] == git(repo, 'rev-parse', '--short', 'HEAD')
    assert git(repo, 'log', '-1', '--format=%s') == 'team round-01 [structural]: AGREE'
    committed = sorted(git(repo, 'show', '--name-only', '--format=', 'HEAD').splitlines())
    assert committed == ['src/app.py', 'src/helpers.py'] and hive_team_git.working_tree_changes(repo) == []
    assert (repo / '.scratchpad' / 'notes.md').is_file() and git(repo, 'rev-parse', '--abbrev-ref', 'HEAD') == 'team/a5'
    assert 'ROUND KIND: structural' in runner.prompts[0] and 'Tidy First' in runner.prompts[0]
    assert (hive_team.load_session(str(repo)) or {})['debate_log'][-1]['kind'] == 'structural'


def test_sc01_behavioral_kind_injects_red_green_guidance(repo, brief, tmp_path):
    '''SC-01: the default behavioral kind injects red-to-green guidance; read-only rounds carry no ROUND KIND.'''
    code, result, runner = discuss(repo, brief, tmp_path)
    assert code == 0 and result['kind'] == 'behavioral' and 'ROUND KIND: behavioral' in runner.prompts[0]
    assert 'red-to-green' in runner.prompts[0] and result['checkpoint_commit'] is None
    read_only = hive_team.build_peer_prompt(str(repo), 'brief', 'team/a5', '', '', False, 'structural')
    assert 'ROUND KIND' not in read_only and hive_team.READ_ONLY_NOTE in read_only


def test_sc01_cli_wires_kind_checkpoint_tcr_and_allow_test_deletion(repo, brief, monkeypatch):
    '''SC-01: discuss and finish CLI flags reach discuss_peer and finish_team_branch.'''
    seen = {}
    monkeypatch.setattr(hive_team, 'discuss_peer', lambda *args, **kwargs: (0, seen.setdefault('discuss', kwargs)))
    monkeypatch.setattr(hive_team, 'finish_team_branch', lambda *args, **kwargs: (0, seen.setdefault('finish', kwargs)))
    argv = ['discuss', str(repo), '--brief', str(brief), '--allow-edits', '--kind', 'structural', '--checkpoint',
            '--tcr', '--allow-test-deletion', '--json']
    assert hive_team.main(argv) == 0 and hive_team.main(['finish', str(repo), '--allow-test-deletion']) == 0
    assert seen['discuss'] == {'kind': 'structural', 'checkpoint': True, 'tcr': True, 'allow_test_deletion': True}
    assert seen['finish'] == {'allow_test_deletion': True}
    with pytest.raises(SystemExit) as caught:
        hive_team.build_parser().parse_args(['discuss', str(repo), '--brief', str(brief), '--kind', 'mixed'])
    assert caught.value.code == 2


def test_sc01_skill_documents_augmented_coding_discipline():
    '''SC-01: hive-peer-team/SKILL.md documents Tidy First, TDD Red-Green, the ratchet, TCR and the 4-part report.'''
    raw = SKILL_MD.read_bytes()
    text = raw.decode('ascii')
    assert b'\r\n' not in raw and len(text.splitlines()) < 115
    for needle in ('## Augmented Coding Discipline (Kent Beck)', 'Tidy First', '--kind structural', 'TDD Red-Green',
                   'Test-Count Ratchet', '--allow-test-deletion', '--checkpoint', '--tcr',
                   '.scratchpad/last_failed_round.diff', '4-Part Honest Completion Report', 'live runtime check'):
        assert needle in text, needle


def test_sc02_docs_new_tests_and_non_git_yield_no_ratchet_findings(repo, tmp_path):
    '''SC-02: doc-only edits, a new untracked test file and a non-git folder yield zero ratchet findings.'''
    readme, fresh = repo / 'README.md', repo / 'tests' / 'test_fresh.py'
    write(readme, '# Docs\n')
    write(fresh, 'def test_fresh():\n    assert True\n')
    loose = tmp_path / 'loose' / 'test_loose.py'
    write(loose, CALC_TESTS)
    assert ratchet(repo, readme) == [] and ratchet(repo, fresh) == [] and ratchet(loose.parent, loose) == []
    checks, found = hive_arbiter.level4(str(repo), [str(readme)], False, check_ratchet=True)
    assert checks['test_ratchet'] == 'SKIPPED' and found == []
    assert set(hive_arbiter.level4(str(repo), [str(fresh)], False)[0]) == {'pytest', 'npm_test'}


def test_sc02_checkpoint_without_changes_creates_no_commit(repo, brief, tmp_path):
    '''SC-02: --checkpoint with only .scratchpad/ or .env changes creates no empty commit.'''
    before = git(repo, 'rev-parse', 'HEAD')
    code, result, _ = discuss(repo, brief, tmp_path, lambda: write(repo / '.scratchpad' / 'only.md', 'x\n'),
                              checkpoint=True)
    assert (code, result['arbiter'], result['checkpoint_commit']) == (0, None, None)
    write(repo / '.env', 'SECRET_TOKEN=local-only\n')
    assert hive_team_git.checkpoint_round(repo, 9, 'behavioral', 'AGREE') is None
    assert git(repo, 'rev-parse', 'HEAD') == before and '.env' not in git(repo, 'ls-files')


def test_sc02_failed_round_without_tcr_keeps_edits_for_repair(repo, brief, tmp_path):
    '''SC-02: a failed round without --tcr keeps its edits in place and archives no diff.'''
    def edit():
        write(repo / 'src' / 'app.py', 'VALUE = 2\n')
        write(repo / 'src' / 'extra.py', 'EXTRA = 1\n')

    code, result, _ = discuss(repo, brief, tmp_path, edit, report=FAIL_REPORT, checkpoint=True)
    assert (code, result['arbiter'], result['tcr_reverted'], result['failed_diff_path']) == (1, 'FAIL', False, None)
    assert result['checkpoint_commit'] is None and result['arbiter_findings'] == [FAIL_FINDING]
    assert (repo / 'src' / 'app.py').read_text(encoding='ascii') == 'VALUE = 2\n' and (repo / 'src' / 'extra.py').is_file()
    assert not (repo / hive_team_git.FAILED_DIFF_RELATIVE).exists()


@pytest.mark.parametrize('current, needle', [
    (NO_SUB, 'existing test removed: test_sub (use --allow-test-deletion'),
    (CALC_TESTS.replace('def test_add', '@pytest.mark.skip(reason="flaky")\ndef test_add'),
     'existing test disabled or skipped: test_add'),
    (CALC_TESTS.replace('def test_add', '@pytest.mark.xfail\ndef test_add'), 'disabled or skipped: test_add'),
    (CALC_TESTS.replace('        assert 2 * 2', '        pytest.skip("later")\n        assert 2 * 2'),
     'existing test disabled or skipped: TestOps.test_mul'),
    (CALC_TESTS.replace('class TestOps:', '@pytest.mark.skipif(True, reason="x")\nclass TestOps:'),
     'disabled or skipped: TestOps.test_mul'),
    (CALC_TESTS.replace('    def test_mul(self):\n        assert 2 * 2 == 4\n', '    pass\n'),
     'existing test removed: TestOps.test_mul'),
])
def test_sc03_python_ratchet_flags_removed_and_skipped_tests(repo, current, needle):
    '''SC-03: deleting a Python test, a skip/skipif/xfail mark or a pytest.skip call fails the ratchet.'''
    path = repo / 'tests' / 'test_calc.py'
    write(path, current)
    found = hive_arbiter.check_test_ratchet(str(repo), [str(path)])
    assert len(found) == 1 and needle in found[0]['message'] and '[ARBITER:test_ratchet]' in found[0]['posix']


@pytest.mark.parametrize('current, needle', [
    ("test('adds', () => {});\n", 'existing test removed: subtracts'),
    (JS_TESTS.replace("test('adds'", "test.skip('adds'"), 'existing test disabled or skipped: adds'),
    (JS_TESTS.replace("it('subtracts'", "xit('subtracts'"), 'existing test disabled or skipped: subtracts'),
])
def test_sc03_js_ratchet_flags_removed_and_skipped_tests(repo, current, needle):
    '''SC-03: deleting or skipping an existing JS/TS test declaration fails the ratchet.'''
    path = repo / 'tests' / 'calc.test.js'
    write(path, current)
    assert [needle in item for item in ratchet(repo, path)] == [True]


def test_sc03_arbiter_cli_check_ratchet_fails_on_deleted_test(repo, monkeypatch, capsys):
    '''SC-03: hive_arbiter.py --check-ratchet --ratchet-base main exits 1 with test_ratchet FAIL.'''
    path = repo / 'tests' / 'test_calc.py'
    write(path, NO_SUB)
    monkeypatch.setattr(hive_arbiter, 'level1', lambda paths: ({}, []))
    monkeypatch.setattr(hive_arbiter, 'level2', lambda workspace, paths: ({}, []))
    code = hive_arbiter.main([str(repo), '--files', str(path), '--check-ratchet', '--ratchet-base', 'main',
                              '--no-tests', '--json'])
    report = json.loads(capsys.readouterr().out)
    assert code == 1 and report['verdict'] == 'FAIL' and report['levels']['level4']['checks']['test_ratchet'] == 'FAIL'
    assert any('[ARBITER:test_ratchet]' in line and 'test_sub' in line for line in report['findings'])


def test_sc03_discuss_blocks_test_deletion_unless_allowed(repo, brief, tmp_path):
    '''SC-03: discuss --allow-edits turns a PASS arbiter into FAIL on a deleted test; --allow-test-deletion permits it.'''
    def edit():
        write(repo / 'tests' / 'test_calc.py', NO_SUB)

    code, result, _ = discuss(repo, brief, tmp_path, edit)
    assert (code, result['arbiter']) == (1, 'FAIL')
    assert any('[ARBITER:test_ratchet]' in item and 'test_sub' in item for item in result['arbiter_findings'])
    code, result, _ = discuss(repo, brief, tmp_path, edit, allow_test_deletion=True)
    assert (code, result['arbiter'], result['arbiter_findings']) == (0, 'PASS', [])
    assert (hive_team.load_session(str(repo)) or {})['debate_log'][-1]['allow_test_deletion'] is True


def test_sc03_finish_merge_blocked_by_ratchet_unless_allowed(repo):
    '''SC-03: finish --merge with a committed test deletion never merges; --allow-test-deletion merges it.'''
    write(repo / 'tests' / 'test_calc.py', NO_SUB)
    git(repo, 'commit', '-q', '-am', 'drop test_sub')
    main_before = git(repo, 'rev-parse', 'main')

    def arbiter(workspace, files):
        return dict(PASS_REPORT)

    code, result = hive_team.finish_team_branch(str(repo), merge=True, arbiter=arbiter)
    assert (code, result['verdict'], result['merged']) == (1, 'ARBITER_FAILED', False)
    assert any('[ARBITER:test_ratchet]' in item and 'test_sub' in item for item in result['arbiter_findings'])
    assert git(repo, 'rev-parse', 'main') == main_before and git(repo, 'rev-parse', '--abbrev-ref', 'HEAD') == 'team/a5'
    record_fresh_review(repo)
    code, result = hive_team.finish_team_branch(str(repo), merge=True, arbiter=arbiter, allow_test_deletion=True)
    assert (code, result['verdict'], result['merged']) == (0, 'MERGED', True)


def test_sc03_allow_test_deletion_force_asks_even_in_autonomous(repo, brief):
    '''SC-03: --allow-test-deletion stops at Alan inside an active autonomous session and is denied off team/*.'''
    hive_team.start_session(str(repo), 'autonomous', max_rounds=6)
    assert hpm.is_autonomous_active(str(repo))
    assert run_cmd(team_cmd('discuss', repo, '--brief', brief, '--allow-edits'), repo) is None
    for command in (team_cmd('discuss', repo, '--brief', brief, '--allow-edits', '--allow-test-deletion'),
                    team_cmd('finish', repo, '--allow-test-deletion'),
                    team_cmd('finish', repo, '--merge', '--allow-test-deletion')):
        gate = run_cmd(command, repo) or {}
        assert gate.get('decision') == 'force_ask' and hpm.TEST_DELETION_REASON in gate['reason'], command
        direct = hpm.peer_command_decision(command, str(repo)) or {}
        assert direct.get('decision') == 'force_ask' and 'even inside an active autonomous session' in direct['reason']
    git(repo, 'checkout', '-q', 'main')
    gate = run_cmd(team_cmd('finish', repo, '--allow-test-deletion'), repo) or {}
    assert gate.get('decision') == 'deny' and hpm.SAFETY_REASON in gate['reason']


def test_sc04_tcr_reverts_failed_round_and_archives_diff(repo, brief, tmp_path):
    '''SC-04: a failed --tcr round archives its diff, reverts tracked edits and removes only new untracked files.'''
    write(repo / 'alan_notes.txt', 'pre-existing work\n')
    write(repo / '.scratchpad' / 'keep.md', 'keep\n')

    def edit():
        write(repo / 'src' / 'app.py', 'VALUE = broken_name\n')
        write(repo / 'src' / 'new_mod.py', 'NEW = 1\n')
        write(repo / 'pkg' / 'sub' / 'deep.py', 'DEEP = 1\n')
        write(repo / '.env', 'SECRET_TOKEN=never-archived\n')
        write(repo / 'cfg' / '.env.local', 'LOCAL_TOKEN=never-archived\n')
        write(repo / '.scratchpad' / 'round.md', 'round notes\n')
        (repo / 'tests' / 'calc.test.js').unlink()

    code, result, _ = discuss(repo, brief, tmp_path, edit, report=FAIL_REPORT, tcr=True)
    diff_path = repo / hive_team_git.FAILED_DIFF_RELATIVE
    assert (code, result['arbiter'], result['tcr_reverted']) == (1, 'FAIL', True)
    assert result['failed_diff_path'] == str(diff_path) and result['arbiter_findings'] == [FAIL_FINDING]
    archived = diff_path.read_text(encoding='utf-8')
    for needle in ('+VALUE = broken_name', '+++ b/src/new_mod.py', '+NEW = 1', 'pkg/sub/deep.py', 'calc.test.js'):
        assert needle in archived, needle
    assert 'never-archived' not in archived and 'pre-existing work' not in archived and 'round notes' not in archived
    assert (repo / 'src' / 'app.py').read_text(encoding='ascii') == 'VALUE = 1\n'
    assert (repo / 'tests' / 'calc.test.js').read_text(encoding='ascii') == JS_TESTS
    assert not (repo / 'src' / 'new_mod.py').exists() and not (repo / 'pkg').exists()
    for kept in ('.env', 'cfg/.env.local', 'alan_notes.txt', '.scratchpad/keep.md', '.scratchpad/round.md'):
        assert (repo / kept).is_file(), kept
    assert git(repo, 'status', '--porcelain', '--', 'src', 'tests') == ''


def test_sc04_tcr_is_opt_in_and_green_round_is_never_reverted(repo, brief, tmp_path):
    '''SC-04: --tcr on a green round reverts nothing and archives no diff.'''
    code, result, _ = discuss(repo, brief, tmp_path, lambda: write(repo / 'src' / 'app.py', 'VALUE = 3\n'), tcr=True)
    assert (code, result['arbiter'], result['tcr_reverted'], result['failed_diff_path']) == (0, 'PASS', False, None)
    assert (repo / 'src' / 'app.py').read_text(encoding='ascii') == 'VALUE = 3\n'
    assert not (repo / hive_team_git.FAILED_DIFF_RELATIVE).exists()


@pytest.mark.parametrize('relpath, secret', [
    ('.env', True), ('cfg/.env.local', True), ('.env.production', True), ('.env.example', False),
    ('deploy/.env.sample', False), ('.env.template', False), ('src/app.py', False), ('docs/env.md', False),
])
def test_sc04_env_secret_names_are_protected_from_tcr(relpath, secret):
    '''SC-04: .env and .env.* secrets are protected; .env templates and ordinary files are not.'''
    assert hive_team_git.is_env_secret_name(relpath) is secret
