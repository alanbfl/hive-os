'''Wave A6a-2 Gap #2: full-repo suite, cross-file ratchet, fresh peer review gate and protected-path guard.

SC-01 HAPPY_PATH, SC-02 NO_OP, SC-03 EDGE_CONFLICT and SC-04 FAILURE_RECOVERY of the order are traced by name.
'''
import datetime as dt
import importlib
import json
import os
import re
import subprocess

import pytest

import hive_suite
import hive_team
import hive_team_git
import hive_test_ratchet

hive_enforcer = importlib.import_module('hive_enforcer')
hpm = importlib.import_module('hive_peer_mode')

CALC = ('def test_add():\n    assert 1 + 1 == 2\n\n\ndef test_sub():\n    assert 2 - 1 == 1\n\n\n'
        'class TestOps:\n    def test_mul(self):\n        assert 2 * 2 == 4\n')
UNIT = {'id': 'unit', 'argv': ['{python}', '-m', 'pytest', 'tests', '-q']}
QSUB = {'id': 'tests/test_calc.py::test_sub', 'reason': 'tracked in HIVE-1', 'expires': '2099-01-01'}
META = {'total_cost_usd': 0.25, 'num_turns': 3, 'usage': {'input_tokens': 10, 'output_tokens': 5}}


def pass_arbiter(workspace, files):
    return {'verdict': 'PASS', 'findings': []}


def git(repo, *args):
    return subprocess.run(['git', '-C', str(repo)] + list(args), capture_output=True, text=True,
                          check=True).stdout.strip()


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='ascii', newline='\n')


def build(tmp_path, files=None, tests=True, name='repo'):
    '''Commits a base tree on main and checks out team/gap2; .scratchpad/ is excluded like a real workspace.'''
    root = tmp_path / name
    base = dict({'src/app.py': 'VALUE = 1\n'}, **({'tests/test_calc.py': CALC} if tests else {}))
    base.update(files or {})
    for relpath, text in base.items():
        write(root / relpath, text)
    subprocess.run(['git', 'init', '-q', '-b', 'main', str(root)], check=True)
    for key, value in (('user.name', 'Hive Test'), ('user.email', 'hive@test.invalid'),
                       ('commit.gpgsign', 'false'), ('core.autocrlf', 'false')):
        git(root, 'config', key, value)
    write(root / '.git' / 'info' / 'exclude', '.scratchpad/\n')
    git(root, 'add', '-A')
    git(root, 'commit', '-q', '-m', 'init')
    git(root, 'checkout', '-q', '-b', 'team/gap2')
    return root.resolve()


def commit(repo, files=None, delete=()):
    for relpath, text in (files or {}).items():
        write(repo / relpath, text)
    for relpath in delete:
        (repo / relpath).unlink()
    git(repo, 'add', '-A')
    git(repo, 'commit', '-q', '-m', 'edit')


def suite_cfg(commands=(), quarantine=()):
    return json.dumps({'version': 1, 'commands': list(commands), 'quarantine': list(quarantine)})


def codes(items):
    return set(re.findall(r'\[SUITE:(\w+)\]', ' '.join(items)))


def run(repo, **kwargs):
    return hive_suite.run_suite(str(repo), 'main', **kwargs)


def tree(repo):
    return git(repo, 'rev-parse', 'HEAD^{tree}')


class FakeRunner:
    '''Fake claude runner with cost telemetry; never calls the paid API.'''

    def __call__(self, argv, prompt, env, cwd):
        return 0, json.dumps(dict(META, session_id='sess-g2', result='Looks good.\nVERDICT: AGREE')), ''


def review(repo, tmp_path, model=None):
    brief = tmp_path / 'brief.md'
    write(brief, 'Review the branch.\n')
    return hive_team.discuss_peer(str(repo), str(brief), model=model, runner=FakeRunner(),
                                  live_root=tmp_path / 'hive')


def fake_suite(verdict='PASS'):
    calls = []

    def runner(root, base, allow):
        calls.append((str(root), base, allow))
        return {'verdict': verdict, 'findings': [], 'warnings': [], 'skipped_count': 0}
    return runner, calls


def team_cmd(*args):
    return 'python ' + hpm.PEER_SCRIPT_PATH + ' ' + ' '.join(str(arg) for arg in args)


def test_sc01_full_suite_fresh_review_merges_yaml_json_mjs_with_telemetry(tmp_path):
    '''SC-01: YAML/JSON/.mjs changes pass the real full suite, a fresh review records cost telemetry, merge lands.'''
    repo = build(tmp_path)
    commit(repo, {'config.yml': 'key: 1\n', 'data.json': '{"a": 1}\n', 'src/tool.mjs': 'export const A = 1;\n'})
    code, result = review(repo, tmp_path)
    assert code == 0 and result['reviewed_tree'] == tree(repo) and all(result[key] == META[key] for key in META)
    entry = (hive_team.load_session(str(repo)) or {})['debate_log'][-1]
    assert entry['reviewed_tree'] == tree(repo) and all(entry[key] == META[key] for key in META)
    code, result = hive_team.finish_team_branch(str(repo), merge=True, arbiter=pass_arbiter)
    assert (code, result['verdict'], result['merged'], result['suite']) == (0, 'MERGED', True, 'PASS')
    assert (result['peer_review'], result['peer_verdict'], result['suite_findings']) == ('FRESH', 'AGREE', [])
    assert str(repo / 'src' / 'tool.mjs') in result['changed_files'] and result['skipped_count'] == 0
    assert git(repo, 'rev-parse', '--abbrev-ref', 'HEAD') == 'main' and (repo / 'config.yml').is_file()


def test_sc01_junit_covers_every_static_test_and_counts_skips(tmp_path):
    '''SC-01: every statically collected test (classes, params, subfolders) is found in JUnit XML; skips counted.'''
    repo = build(tmp_path)
    commit(repo, {'tests/sub/test_extra.py': (
        'import pytest\n\n\nclass TestExtra:\n    def test_a(self):\n        assert True\n\n'
        '    @pytest.mark.parametrize("value", [1, 2])\n    def test_p(self, value):\n        assert value\n\n\n'
        '@pytest.mark.skip(reason="later")\ndef test_later():\n    assert False\n\n\n'
        'class Helper:\n    def test_not_collected(self):\n        assert False\n\n\n'
        'class TestHidden:\n    __test__ = False\n\n    def test_hidden(self):\n        assert False\n')})
    result = run(repo)
    assert (result['verdict'], result['findings'], result['skipped_count'], result['commands']) == (
        'PASS', [], 1, ['pytest'])
    assert hive_test_ratchet.python_tests((repo / 'tests' / 'sub' / 'test_extra.py').read_text()).keys() == {
        'TestExtra.test_a', 'TestExtra.test_p', 'test_later'}


def test_sc01_zero_detected_tests_returns_none_and_merges(tmp_path):
    '''SC-01: a repo without detectable tests yields suite verdict NONE and merges after a fresh review.'''
    repo = build(tmp_path, tests=False)
    commit(repo, {'README.md': '# Docs\n'})
    assert run(repo) == {'verdict': 'NONE', 'findings': [], 'warnings': [], 'skipped_count': 0, 'commands': []}
    review(repo, tmp_path)
    code, result = hive_team.finish_team_branch(str(repo), merge=True, arbiter=pass_arbiter)
    assert (code, result['verdict'], result['suite'], result['arbiter']) == (0, 'MERGED', 'NONE', 'SKIPPED')


def test_sc01_parse_reply_stays_two_tuple_and_meta_is_separate():
    '''SC-01: parse_reply keeps its 2-tuple contract; parse_reply_meta extracts cost, turns and usage only.'''
    stdout = json.dumps(dict(META, session_id='s1', result='ok'))
    assert hive_team.parse_reply(stdout) == ('ok', 's1') and hive_team.parse_reply('raw') == ('raw', None)
    assert hive_team.parse_reply_meta(stdout) == META and hive_team.parse_reply_meta('raw') == {}
    assert hive_team.parse_reply_meta(json.dumps({'num_turns': True, 'total_cost_usd': 'x', 'usage': [1]})) == {}


def test_sc01_detection_mjs_exts_changed_files_and_tree_hash(tmp_path, monkeypatch):
    '''SC-01: command detection, .mjs code files, all_changed_files and the filtered working-tree hash.'''
    package = {'package.json': '{"scripts": {"test": "node --test"}}', 'tsconfig.json': '{}'}
    found = hive_suite.detect_commands(['tests/test_a.py'] + list(package), package.get)
    assert [item['id'] for item in found] == ['pytest', 'npm-test', 'tsc'] and found[0]['argv'][0] == '{python}'
    assert hive_suite.detect_commands(['package.json'], {'package.json': '{"scripts": {"test": " "}}'}.get) == []
    assert '.mjs' in hive_team_git.CODE_EXTS
    repo = build(tmp_path)
    folders = []
    real = hive_team_git.tempfile.mkdtemp
    monkeypatch.setattr(hive_team_git.tempfile, 'mkdtemp', lambda **kw: folders.append(real(**kw)) or folders[-1])
    clean = tree(repo)
    assert hive_team_git.working_tree_hash(repo) == clean and folders and not os.path.exists(folders[-1])
    write(repo / '.scratchpad' / 'notes.md', 'x\n')
    write(repo / '.env', 'TOKEN=1\n')
    assert hive_team_git.working_tree_hash(repo) == clean
    write(repo / 'src' / 'app.py', 'VALUE = 2\n')
    (repo / 'tests' / 'test_calc.py').unlink()
    write(repo / 'src' / 'new.py', 'NEW = 1\n')
    assert hive_team_git.working_tree_hash(repo) not in (None, clean)
    assert set(hive_team_git.all_changed_files(repo, 'main')) == {'src/app.py', 'tests/test_calc.py', 'src/new.py',
                                                                   '.' + 'env'}
    assert hive_team_git.working_tree_hash(tmp_path / 'absent-git') is None


def test_sc02_zero_diff_finish_is_ready_with_suite_skipped(tmp_path):
    '''SC-02: a team branch without diff is READY_FOR_MERGE; the suite and arbiter are SKIPPED, never run.'''
    repo = build(tmp_path)
    runner, calls = fake_suite()
    code, result = hive_team.finish_team_branch(str(repo), arbiter=pass_arbiter, suite_runner=runner)
    assert (code, result['verdict'], result['arbiter'], result['suite'], calls) == (
        0, 'READY_FOR_MERGE', 'SKIPPED', 'SKIPPED', [])
    assert (result['peer_review'], result['peer_verdict']) == ('NONE', None)


@pytest.mark.parametrize('committed', (True, False))
def test_sc02_moving_a_test_between_files_yields_no_ratchet_finding(tmp_path, committed):
    '''SC-02: moving test_sub and a JS test to new files keeps every Counter total, committed or in the tree.'''
    repo = build(tmp_path, {'tests/ui.test.js': "test('renders', () => {});\ntest('clicks', () => {});\n"})
    moves = {'tests/test_calc.py': CALC.replace('def test_sub():\n    assert 2 - 1 == 1\n\n\n', ''),
             'tests/test_moved.py': 'def test_sub():\n    assert 2 - 1 == 1\n',
             'tests/ui.test.js': "test('renders', () => {});\n", 'tests/more.test.js': "test('clicks', () => {});\n"}
    if committed:
        commit(repo, moves)
    else:
        for relpath, text in moves.items():
            write(repo / relpath, text)
    base = 'main' if committed else 'HEAD'
    assert hive_test_ratchet.check_test_ratchet(str(repo), [], base) == []
    assert hive_test_ratchet.check_test_ratchet(str(repo), [str(repo / 'tests' / 'test_calc.py')], base) == []


def test_sc02_finish_without_merge_reports_none_fresh_stale_without_blocking(tmp_path):
    '''SC-02: finish without --merge reports NONE, FRESH, then STALE and still exits 0 for local verification.'''
    repo = build(tmp_path)
    commit(repo, {'src/app.py': 'VALUE = 2\n'})
    runner, calls = fake_suite()
    states = []
    for step in ('none', 'fresh', 'stale'):
        if step == 'fresh':
            review(repo, tmp_path)
        if step == 'stale':
            write(repo / 'src' / 'app.py', 'VALUE = 3\n')
        code, result = hive_team.finish_team_branch(str(repo), arbiter=pass_arbiter, suite_runner=runner)
        states.append((code, result['verdict'], result['peer_review'], result['peer_verdict']))
    assert states == [(0, 'READY_FOR_MERGE', 'NONE', None), (0, 'READY_FOR_MERGE', 'FRESH', 'AGREE'),
                      (0, 'READY_FOR_MERGE', 'STALE', None)]
    assert len(calls) == 3 and calls[0][1:] == ('main', False)


def test_sc02_read_only_commands_stay_allowed_on_protected_git_path(tmp_path, monkeypatch):
    '''SC-02: read-only discuss, session status/stop and non-merge finish stay allowed on a protected git path.'''
    repo = build(tmp_path)
    monkeypatch.setattr(hpm, 'HIVE_SCRIPTS_DIR', str(repo))
    assert hpm.is_protected_path(str(repo)) and hpm.is_team_branch(hpm.git_branch_for_path(str(repo)))
    for command in (team_cmd('discuss', repo, '--brief', repo / 'b.md'), team_cmd('session', 'status', repo),
                    team_cmd('session', 'stop', repo), team_cmd('finish', repo), team_cmd('finish', repo, '--json')):
        assert hpm.peer_command_decision(command, str(repo)) is None, command


@pytest.mark.parametrize('base_files, head_files, delete, needles', [
    ({}, {}, ('tests/test_calc.py',), ['removed: TestOps.test_mul', 'removed: test_add', 'removed: test_sub']),
    ({'tests/test_a.py': 'def test_dup():\n    pass\n', 'tests/test_b.py': 'def test_dup():\n    pass\n'},
     {'tests/test_b.py': 'X = 1\n'}, (), ['removed: test_dup']),
    ({'tests/dup.test.js': "test('same', () => {});\ntest('same', () => {});\n"},
     {'tests/dup.test.js': "test('same', () => {});\n"}, (), ['removed: same']),
    ({'tests/dup.test.js': "test('same', () => {});\ntest('same', () => {});\n"},
     {'tests/dup.test.js': "test('same', () => {});\ntest.skip('same', () => {});\n"}, (), ['disabled or skipped: same']),
])
def test_sc03_ratchet_catches_deleted_file_and_duplicate_copies(tmp_path, base_files, head_files, delete, needles):
    '''SC-03: deleting a whole test file, one cross-file duplicate or one same-file JS duplicate is caught.'''
    repo = build(tmp_path, base_files)
    commit(repo, head_files, delete)
    found = hive_test_ratchet.check_test_ratchet(str(repo), [], 'main')
    assert [item['message'].split(' (use')[0].split('test ', 1)[1] for item in found] == needles
    assert all('[ARBITER:test_ratchet]' in item['posix'] for item in found)
    code, result = hive_team.finish_team_branch(str(repo), arbiter=pass_arbiter, suite_runner=fake_suite()[0])
    assert (code, result['verdict']) == (1, 'ARBITER_FAILED')


@pytest.mark.parametrize('name, before, after', [
    ('.hive/suite.json', suite_cfg([UNIT]), suite_cfg([dict(UNIT, argv=UNIT['argv'] + ['-x'])])),
    ('.hive/suite.json', suite_cfg([UNIT]), suite_cfg()),
    ('package.json', '{"scripts": {"test": "node --test"}}', '{"scripts": {"test": "exit 0"}}'),
    ('pytest.ini', '[pytest]\naddopts = -q\n', '[pytest]\naddopts = -q --tb=short\n'),
    ('pyproject.toml', '[tool.pytest.ini_options]\naddopts = "-q"\n', '[tool.pytest.ini_options]\naddopts = "-x"\n'),
    ('setup.cfg', '[metadata]\nname = x\n', '[metadata]\nname = x\n\n[tool:pytest]\naddopts = -k nothing\n'),
])
def test_sc03_suite_config_tamper_blocks_unless_allowed(tmp_path, monkeypatch, name, before, after):
    '''SC-03: weakening suite.json commands, scripts.test or pytest addopts is SUITE_CONFIG_CHANGED.'''
    monkeypatch.setenv('HIVE_NPM_BIN', str(tmp_path / 'missing-npm'))
    repo = build(tmp_path, {name: before})
    commit(repo, {name: after})
    result = run(repo)
    assert result['verdict'] == 'FAIL' and 'SUITE_CONFIG_CHANGED' in codes(result['findings'])
    assert 'SUITE_CONFIG_CHANGED' not in codes(run(repo, allow_test_deletion=True)['findings'])


def test_sc03_unrelated_package_keys_are_not_tamper(tmp_path, monkeypatch):
    '''SC-03 boundary: package.json keys other than scripts.test never count as suite tampering.'''
    monkeypatch.setenv('HIVE_NPM_BIN', str(tmp_path / 'missing-npm'))
    repo = build(tmp_path, {'package.json': '{"name": "a", "scripts": {"test": "node --test"}}'})
    commit(repo, {'package.json': '{"name": "b", "scripts": {"test": "node --test", "lint": "x"}}'})
    assert 'SUITE_CONFIG_CHANGED' not in codes(run(repo)['findings'])


def test_sc03_conftest_deselection_is_test_not_executed(tmp_path):
    '''SC-03: a conftest.py that deselects test_sub leaves it out of JUnit XML: TEST_NOT_EXECUTED blocks finish.'''
    repo = build(tmp_path)
    commit(repo, {'tests/conftest.py': 'def pytest_collection_modifyitems(config, items):\n'
                                       '    items[:] = [item for item in items if item.name != "test_sub"]\n'})
    result = run(repo)
    assert result['verdict'] == 'FAIL' and codes(result['findings']) == {'TEST_NOT_EXECUTED'}
    assert 'tests.test_calc::test_sub' in result['findings'][0]
    review(repo, tmp_path)
    main_before = git(repo, 'rev-parse', 'main')
    code, outcome = hive_team.finish_team_branch(str(repo), merge=True, arbiter=pass_arbiter)
    assert (code, outcome['verdict'], outcome['merged']) == (1, 'ARBITER_FAILED', False)
    code2, outcome2 = hive_team.finish_team_branch(str(repo), merge=True, arbiter=pass_arbiter,
                                                   allow_test_deletion=True)
    assert (code2, outcome2['verdict'], outcome2['merged']) == (1, 'SUITE_FAILED', False)
    assert git(repo, 'rev-parse', 'main') == main_before


@pytest.mark.parametrize('head_quarantine', ([QSUB, dict(QSUB, id='tests/test_calc.py::test_add')],
                                             [dict(QSUB, expires='2100-01-01')]))
def test_sc03_quarantine_growth_and_expiry_block(tmp_path, head_quarantine):
    '''SC-03: a new or extended HEAD quarantine entry is QUARANTINE_GROWTH; an expired base entry blocks.'''
    repo = build(tmp_path, {'.hive/suite.json': suite_cfg(quarantine=[QSUB])})
    commit(repo, {'.hive/suite.json': suite_cfg(quarantine=head_quarantine)})
    assert codes(run(repo)['findings']) == {'QUARANTINE_GROWTH'}
    assert run(repo, allow_test_deletion=True)['verdict'] == 'PASS'
    expired = run(repo, allow_test_deletion=True, today=dt.date(2099, 1, 2))
    assert expired['verdict'] == 'FAIL' and codes(expired['findings']) == {'QUARANTINE_EXPIRED'}


def test_sc03_no_debate_and_discarded_reviewed_edits_block_merge(tmp_path):
    '''SC-03: no review is NO_PEER_DEBATE; discarding the reviewed uncommitted edits is STALE_PEER_REVIEW.'''
    repo = build(tmp_path)
    commit(repo, {'src/app.py': 'VALUE = 2\n'})
    main_before, runner = git(repo, 'rev-parse', 'main'), fake_suite()[0]
    code, result = hive_team.finish_team_branch(str(repo), merge=True, arbiter=pass_arbiter, suite_runner=runner)
    assert (code, result['verdict'], result['exit_code'], result['merged']) == (1, 'NO_PEER_DEBATE', 1, False)
    write(repo / 'src' / 'app.py', 'VALUE = 3\n')
    assert review(repo, tmp_path)[1]['reviewed_tree'] != tree(repo)
    git(repo, 'checkout', '--', 'src/app.py')
    code, result = hive_team.finish_team_branch(str(repo), merge=True, arbiter=pass_arbiter, suite_runner=runner)
    assert (code, result['verdict'], result['peer_review'], result['merged']) == (1, 'STALE_PEER_REVIEW', 'STALE', False)
    assert git(repo, 'rev-parse', 'main') == main_before and git(repo, 'rev-parse', '--abbrev-ref', 'HEAD') == 'team/gap2'


def test_sc03_protected_git_path_denies_mutating_peer_commands(tmp_path, monkeypatch):
    '''SC-03: a git-initialized protected OS folder on team/* denies edits, autonomy, test deletion and merge.'''
    repo, other = build(tmp_path), build(tmp_path, name='other')
    monkeypatch.setattr(hpm, 'HIVE_SCRIPTS_DIR', str(repo))
    for command in (team_cmd('discuss', repo, '--brief', 'b.md', '--allow-edits'),
                    team_cmd('session', 'start', repo, '--mode', 'autonomous'),
                    team_cmd('session', 'start', repo, '--mode=autonomous'),
                    team_cmd('discuss', repo, '--brief', 'b.md', '--allow-test-deletion'),
                    team_cmd('finish', repo, '--allow-test-deletion'), team_cmd('finish', repo, '--merge')):
        for decision in (hpm.peer_command_decision(command, str(repo)) or {},
                         hive_enforcer.check_run_command({'CommandLine': command, 'Cwd': str(repo)}, '', [str(repo)])):
            assert decision.get('decision') == 'deny' and 'OS/TIER-1 PROTECTION' in decision['reason'], command
            assert 'l1_orders.txt' in decision['reason'] and 'l1_launcher.py' in decision['reason']
    assert (hpm.peer_command_decision(team_cmd('finish', other, '--merge'), str(other)) or {})['decision'] == 'force_ask'


def test_sc04_flaky_test_passes_on_retry_with_warning_and_no_cache(tmp_path):
    '''SC-04: a test failing once then passing is FLAKY (warning only); a second run re-executes without cache.'''
    repo, flag = build(tmp_path), tmp_path / 'flaky.flag'
    commit(repo, {'tests/test_flaky.py': 'import pathlib\n\nFLAG = pathlib.Path(%r)\n\n\ndef test_flaky():\n'
                                         '    if not FLAG.exists():\n        FLAG.write_text("x")\n'
                                         '        assert False\n' % str(flag)})
    first = run(repo)
    assert (first['verdict'], first['findings'], codes(first['warnings'])) == ('PASS', [], {'FLAKY'})
    flag.unlink()
    assert codes(run(repo)['warnings']) == {'FLAKY'} and flag.exists()


def test_sc04_failing_test_blocks_merge_and_preserves_base(tmp_path):
    '''SC-04: a test failing twice is SUITE_FAILED; finish --merge exits 1 and main stays untouched.'''
    repo = build(tmp_path)
    commit(repo, {'tests/test_calc.py': CALC.replace('1 + 1 == 2', '1 + 1 == 3')})
    result = run(repo)
    assert result['verdict'] == 'FAIL' and codes(result['findings']) == {'SUITE_FAILED'}
    assert 'tests.test_calc::test_add' in result['findings'][0]
    review(repo, tmp_path)
    main_before = git(repo, 'rev-parse', 'main')
    code, outcome = hive_team.finish_team_branch(str(repo), merge=True, arbiter=pass_arbiter)
    assert (code, outcome['verdict'], outcome['merged'], outcome['suite']) == (1, 'SUITE_FAILED', False, 'FAIL')
    assert git(repo, 'rev-parse', 'main') == main_before and git(repo, 'rev-parse', '--abbrev-ref', 'HEAD') == 'team/gap2'


def test_sc04_missing_junit_and_missing_runner_fail_closed(tmp_path, monkeypatch):
    '''SC-04: missing JUnit XML and a missing runner binary both fail closed as SUITE_FAILED.'''
    repo = build(tmp_path)
    commit(repo, {'README.md': '# x\n'})
    monkeypatch.setattr(hive_suite, 'parse_junit', lambda path: None)
    result = run(repo)
    assert codes(result['findings']) >= {'SUITE_FAILED'} and 'JUnit XML missing' in result['findings'][0]
    monkeypatch.undo()
    monkeypatch.setenv('HIVE_NPM_BIN', str(tmp_path / 'missing-npm'))
    repo = build(tmp_path, {'.hive/suite.json': suite_cfg([{'id': 'js', 'argv': ['npm', 'test']}])}, name='npm')
    commit(repo, {'README.md': '# x\n'})
    result = run(repo)
    assert result['verdict'] == 'FAIL' and 'runner binary not found: npm' in ' '.join(result['findings'])


@pytest.mark.parametrize('base_cfg, head_cfg', [
    (None, '{not json'), (None, json.dumps({'version': 2, 'commands': []})),
    (suite_cfg([{'id': 'sh', 'argv': ['bash', '-c', 'true']}]), None),
    (suite_cfg(quarantine=[dict(QSUB, expires='soon')]), None),
])
def test_sc04_invalid_base_or_head_suite_json_fails_closed(tmp_path, base_cfg, head_cfg):
    '''SC-04: malformed JSON, an unsupported version, a non-whitelisted executable or a bad date never merge.'''
    repo = build(tmp_path, {'.hive/suite.json': base_cfg} if base_cfg else {})
    commit(repo, {'.hive/suite.json': head_cfg} if head_cfg else {'README.md': '# x\n'})
    result = run(repo)
    assert result['verdict'] == 'FAIL' and codes(result['findings']) == {'SUITE_CONFIG_INVALID'}
    review(repo, tmp_path)
    if head_cfg is not None:
        code, outcome = hive_team.finish_team_branch(str(repo), merge=True, arbiter=pass_arbiter)
        assert (code, outcome['verdict'], outcome['merged']) == (1, 'SECURITY_ARCH', False)
        review(repo, tmp_path, model='opus')
    code, outcome = hive_team.finish_team_branch(str(repo), merge=True, arbiter=pass_arbiter)
    assert (code, outcome['verdict'], outcome['merged']) == (1, 'SUITE_FAILED', False)


def test_sc04_quarantine_stale_tolerated_failure_and_orphan_js(tmp_path):
    '''SC-04: a passing quarantined test is STALE_QUARANTINE, a failing one is tolerated, orphan JS warns.'''
    repo = build(tmp_path, {'.hive/suite.json': suite_cfg(quarantine=[QSUB])})
    commit(repo, {'tests/ui.test.js': "test('renders', () => {});\n"})
    result = run(repo)
    assert result['verdict'] == 'PASS' and codes(result['warnings']) == {'STALE_QUARANTINE', 'ORPHAN_TEST'}
    commit(repo, {'tests/test_calc.py': CALC.replace('2 - 1 == 1', '2 - 1 == 5')})
    result = run(repo)
    assert (result['verdict'], result['findings'], codes(result['warnings'])) == ('PASS', [], {'ORPHAN_TEST'})
