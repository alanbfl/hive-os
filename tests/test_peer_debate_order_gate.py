'''Wave P1 Order 1A SC-01..SC-04: canonical order hashing, hive_team.py discuss --order framing and Bash lockdown,
debate record write and shell protection, and the 24h read-only AGREE gate on <remote_rollback> launches.'''
import ast
import datetime as dt
import json
from pathlib import Path

import pytest

import hive_enforcer
import hive_order_hash as hoh
import hive_peer_mode as hpm
import hive_team
from _git_fixtures import clone_repo, repo_fingerprint
from hive_team_git import TeamError

HOME = Path.home()
SCRIPTS = Path(hive_team.__file__).resolve().parent
ANTIGRAVITY = Path(hpm.__file__).resolve().parent
LAUNCHER = HOME / '.gemini' / 'config' / 'skills' / 'l1-order-compiler' / 'scripts' / 'l1_launcher.py'
ROLLBACK = '<remote_rollback>\nSTRATEGY: AUTO_SNAPSHOT\nROLLBACK_CMD: restore\n</remote_rollback>\n'
LESSONS = '<LESSONS>\n- [A:B] injected lesson one\n- [C:D] injected lesson two\n</Lessons>\n'
FAILURE = '<previous_failure>\nsrc/app.py:1:1: [FAIL] boom\n</PREVIOUS_FAILURE>\n'
TARGET_FILES = (SCRIPTS / 'hive_order_hash.py', SCRIPTS / 'hive_team.py', ANTIGRAVITY / 'hive_peer_mode.py',
                ANTIGRAVITY / 'hive_enforcer.py', SCRIPTS / 'tests' / 'test_peer_team_parity.py', Path(__file__))
MUTATIONS = ('Move-Item {src} {rec}', 'Copy-Item {src} {rec}', 'mv {src} {rec}', 'cp {src} {rec}',
             'Rename-Item {src} {rec}', 'ni {rec} -Force', 'Set-Content -Path {rec} -Value x',
             'Get-Content {src} | Out-File {rec}', 'Get-Content {src} | tee {rec}', 'echo x > {rec}',
             'Get-Content {src} >> {rec}', 'Remove-Item {rec}', 'Get-Content {src} | Set-Content {rec}',
             'cat $(cp {src} {rec})', 'mv {src} {glob}', 'python ' + hpm.PEER_SCRIPT_PATH + ' session status {ws} > {rec}')
READS = ('Get-Content {rec}', 'Get-Content -Raw {rec}', 'cat {rec}', 'type {rec}',
         'Select-String -Path {rec} -Pattern AGREE', 'Get-Content {rec} | Select-String VERDICT')


@pytest.fixture
def repo(tmp_path):
    return clone_repo(tmp_path / 'repo', files={'src/app.py': 'VALUE = 1\n'}, branch='main')


@pytest.fixture(scope='module')
def ro_repo(tmp_path_factory):
    root = clone_repo(tmp_path_factory.mktemp('ro_order') / 'repo', files={'src/app.py': 'VALUE = 1\n'}, branch='main')
    before = repo_fingerprint(root)
    yield root
    assert repo_fingerprint(root) == before


@pytest.fixture
def brief(tmp_path):
    path = tmp_path / 'brief.md'
    path.write_text('Review the remote deploy order.\n', encoding='ascii')
    return path


class FakeRunner:
    '''Fake claude runner returning canned verdicts in order; never calls the paid API.'''
    def __init__(self, *verdicts):
        self.verdicts, self.calls = list(verdicts or ('AGREE',)), []

    def __call__(self, argv, prompt, env, cwd):
        self.calls.append((list(argv), prompt))
        verdict = self.verdicts.pop(0) if len(self.verdicts) > 1 else self.verdicts[0]
        return 0, json.dumps({'session_id': 'sess-p1', 'result': 'Review.\nVERDICT: ' + verdict}), ''


def order_text(*targets, rollback=ROLLBACK):
    return '<task>\nEXECUTE: deploy\nTARGETS:\n' + ''.join('- %s\n' % t for t in targets) + '</task>\n' + rollback


def write_order(repo, text):
    path = repo / '.scratchpad' / 'l1_orders.txt'
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(text.encode('utf-8') if isinstance(text, str) else text)
    return path


def save_log(repo, *entries):
    hive_team.save_session(str(repo), dict(hive_team.new_state('collaborative', 'main', 6), debate_log=list(entries)))


def entry(sha, verdict='AGREE', allow_edits=False, at=None, round_no=1, model: str | None = 'opus'):
    stamp = at if at is not None else hive_team.now_iso()
    item = {'round': round_no, 'verdict': verdict, 'allow_edits': allow_edits, 'at': stamp, 'order_sha256': sha}
    if model is not None:
        item['model'] = model
    return item


def iso(delta_hours):
    moment = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=delta_hours)
    return moment.replace(microsecond=0).isoformat().replace('+00:00', 'Z')


def launch(repo, monkeypatch):
    for name in ('launch_violation', 'check_persistence_loop'):
        monkeypatch.setattr(hive_enforcer, name, lambda *args: None)
    monkeypatch.setattr(hive_enforcer, 'resolve_project_dir', lambda *args: str(repo))
    return run_cmd('python ' + str(LAUNCHER) + ' ' + str(repo), repo) or {}


def run_cmd(command, cwd):
    return hive_enforcer.check_run_command({'CommandLine': command, 'Cwd': str(cwd)}, '', [str(cwd)])


def assert_remote_deny(decision, repo, needle=''):
    assert decision and decision['decision'] == 'deny', decision
    reason = decision['reason']
    assert reason.startswith(hpm.REMOTE_REVIEW_DENY_HEAD) and hpm.PEER_SCRIPT_PATH + ' discuss ' + str(repo) in reason
    assert '--order ' + str(repo / '.scratchpad' / 'l1_orders.txt') in reason and needle in reason, reason


def debate_log(repo):
    session = hive_team.load_session(str(repo))
    assert session is not None
    return session['debate_log']


def records(repo):
    return [repo / '.scratchpad' / name for name in hpm.DEBATE_RECORD_NAMES]


# SC-01 HAPPY_PATH
def test_sc01_canonical_hash_ignores_launcher_enrichment_and_whitespace():
    '''SC-01: lessons/previous_failure blocks, BOM, CRLF/CR, trailing spaces and blank lines never move the hash.'''
    base = order_text('src/app.py')
    digest = hoh.order_sha256(base)
    variants = (LESSONS + base, base + FAILURE, LESSONS + FAILURE + base + LESSONS, hoh.BOM + base,
                base.replace('\n', '\r\n'), base.replace('\n', '\r'), base.replace('\n', '   \n'),
                base.replace('\n', '\n\n  \n'), hoh.BOM + (LESSONS + base + FAILURE).replace('\n', ' \r\n\r\n'))
    assert len(digest) == 64 and digest == digest.lower() and int(digest, 16) >= 0
    assert all(hoh.order_sha256(text) == digest for text in variants)
    assert hoh.order_sha256(order_text('src/other.py')) != digest
    assert hoh.canonical_order_text(LESSONS + base) == base.rstrip('\n')


def test_sc01_discuss_order_records_hash_frames_order_and_blocks_bash(repo, brief, tmp_path):
    '''SC-01: --order frames the order, disallows Bash and records order_sha256 in the log and the result.'''
    order = write_order(repo, order_text('src/app.py'))
    runner = FakeRunner('AGREE')
    code, result = hive_team.discuss_peer(str(repo), str(brief), runner=runner, live_root=tmp_path / 'live',
                                          order_path=str(order))
    expected = hoh.order_sha256(order.read_text(encoding='utf-8'))
    argv, prompt = runner.calls[0]
    assert code == 0 and result['order_sha256'] == expected and result['verdict'] == 'AGREE'
    assert argv[argv.index('--disallowedTools') + 1] == 'Edit,Write,NotebookEdit,Bash'
    assert argv[argv.index('--permission-mode') + 1] == 'plan' and '--dangerously-skip-permissions' not in argv
    opened, closed = prompt.index(hoh.FRAME_OPEN), prompt.index(hoh.FRAME_CLOSE)
    assert 'ORDER UNDER REVIEW - DO NOT EXECUTE' in hoh.FRAME_OPEN and opened < prompt.index('EXECUTE: deploy') < closed
    assert prompt.index('Review the remote deploy order.') < opened
    assert debate_log(repo)[-1]['order_sha256'] == expected


def test_sc01_order_hash_recorded_on_every_round_and_cli_flag(repo, brief, tmp_path, monkeypatch, capsys):
    '''SC-01: REVISE and AGREE rounds both carry order_sha256; the CLI --order flag reaches discuss_peer.'''
    order = write_order(repo, order_text('src/app.py'))
    runner = FakeRunner('REVISE', 'AGREE')
    monkeypatch.setattr(hive_team, 'default_runner', runner)
    hive_team.discuss_peer(str(repo), str(brief), live_root=tmp_path / 'live', order_path=str(order))
    code = hive_team.main(['discuss', str(repo), '--brief', str(brief), '--order', str(order), '--json'])
    log = debate_log(repo)
    digest = hoh.order_sha256(order.read_text(encoding='utf-8'))
    assert code == 0 and json.loads(capsys.readouterr().out)['order_sha256'] == digest
    assert [(item['verdict'], item['order_sha256']) for item in log] == [('REVISE', digest), ('AGREE', digest)]


def test_sc01_approved_remote_launch_passes_after_enrichment(repo, monkeypatch):
    '''SC-01: canonical hash ignores enrichment for legacy_launcher_violation; clean Opus order passes with 0 HITL,
    while a pre-planted <lessons>/<previous_failure> block fails closed to HITL force_ask.'''
    base = order_text('src/app.py')
    save_log(repo, entry(hoh.order_sha256(base), at=iso(-23.5), model='opus'))
    write_order(repo, base)
    assert hpm.legacy_launcher_violation(str(repo)) is None
    assert hpm.is_opus_approved_launcher_order(str(repo)) is True
    assert launch(repo, monkeypatch) == {}
    write_order(repo, hoh.BOM + (LESSONS + base + FAILURE).replace('\n', '\r\n'))
    assert hpm.legacy_launcher_violation(str(repo)) is None
    assert hpm.is_opus_approved_launcher_order(str(repo)) is False
    planted = launch(repo, monkeypatch)
    assert planted['decision'] == 'force_ask' and planted['reason'].startswith(hive_enforcer.HITL_REASON)
    fresh = entry('abc')
    assert hoh.approval_status([fresh], 'abc', required_models=('opus',)) == (
        True, hoh.APPROVED + ': round 1 AGREE at ' + fresh['at'])


def test_sc01_opus_approved_os_order_passes_autonomously_and_raw_cli_stays_gated(repo, monkeypatch):
    '''SC-01: Opus-approved OS order passes with 0 HITL popups; unreviewed, Sonnet, or raw claude CLI stays force_ask.'''
    base = order_text(Path(hpm.HIVE_SCRIPTS_DIR) / 'hive_team.py', rollback='')
    write_order(repo, base)
    sha = hoh.order_sha256(base)
    assert launch(repo, monkeypatch)['decision'] == 'force_ask'
    save_log(repo, entry(sha, model='sonnet'))
    assert hpm.is_opus_approved_launcher_order(str(repo)) is False
    assert launch(repo, monkeypatch)['decision'] == 'force_ask'
    save_log(repo, entry(sha, model='opus'))
    assert hpm.is_opus_approved_launcher_order(str(repo)) is True
    assert launch(repo, monkeypatch) == {}
    raw_cli = '$null | claude -p --model "opus" --dangerously-skip-permissions --add-dir "' + str(repo) + '"'
    raw_dec = run_cmd(raw_cli, repo) or {}
    assert raw_dec['decision'] == 'force_ask' and raw_dec['reason'].startswith(hive_enforcer.HITL_REASON)


# SC-02 NO_OP
@pytest.mark.parametrize('template', READS)
@pytest.mark.parametrize('record', hpm.DEBATE_RECORD_NAMES)
def test_sc02_read_only_debate_record_commands_pass(ro_repo, template, record):
    '''SC-02: Get-Content, cat, type and Select-String reads of a debate record are never denied.'''
    command = template.format(rec=ro_repo / '.scratchpad' / record)
    assert hpm.debate_record_shell_violation(command) is None
    assert run_cmd(command, ro_repo) is None


def test_sc02_canonical_hive_team_runs_pass(ro_repo):
    '''SC-02: canonical hive_team.py runs naming a debate record pass the debate record guard.'''
    for args in ('session status ' + str(ro_repo), 'discuss %s --brief %s' % (ro_repo, records(ro_repo)[1])):
        command = 'python ' + hpm.PEER_SCRIPT_PATH + ' ' + args
        assert hpm.debate_record_shell_violation(command) is None and run_cmd(command, ro_repo) is None
    assert hpm.debate_record_shell_violation('git status') is None


@pytest.mark.parametrize('kind', ('os_gemini', 'os_claude', 'hive_scripts', 'tier1', 'governance', 'os_and_governance',
                                  'no_targets', 'none'))
def test_sc02_os_tier1_governance_orders_stay_exempt(repo, kind):
    '''SC-02: pure OS, Tier-1 and Mode 1 governance orders without <remote_rollback> are never denied.'''
    orders = {'os_gemini': order_text(HOME / '.gemini' / 'antigravity' / 'hive_enforcer.py', rollback=''),
              'os_claude': order_text(HOME / '.claude' / 'rules' / 'core.md', rollback=''),
              'hive_scripts': order_text(Path(hpm.HIVE_SCRIPTS_DIR) / 'hive_team.py', rollback=''),
              'tier1': order_text(repo / 'docker-compose.yml', rollback=''),
              'governance': order_text('CLAUDE.md', 'AGENTS.md', 'TASKS.md', '.claude/rules/core.md', rollback=''),
              'os_and_governance': order_text(Path(hpm.HIVE_SCRIPTS_DIR) / 'x.py', 'AUDIT.md', rollback=''),
              'no_targets': '<task>\nEXECUTE: x\n</task>\n', 'none': None}[kind]
    if orders is not None:
        write_order(repo, orders)
    assert hpm.legacy_launcher_violation(str(repo)) is None


def test_sc02_non_order_discuss_keeps_standard_read_only_tools(repo, brief, tmp_path):
    '''SC-02: a plain discuss round keeps Edit,Write,NotebookEdit, records no hash; a <task> brief blocks Bash.'''
    runner = FakeRunner('REVISE')
    code, result = hive_team.discuss_peer(str(repo), str(brief), runner=runner, live_root=tmp_path / 'live')
    argv, prompt = runner.calls[0]
    assert code == 0 and 'order_sha256' not in result and hoh.FRAME_OPEN not in prompt
    assert argv[argv.index('--disallowedTools') + 1] == 'Edit,Write,NotebookEdit'
    assert 'order_sha256' not in debate_log(repo)[-1]
    brief.write_text('Check this:\n<TASK>\nEXECUTE: x\n</TASK>\n', encoding='ascii')
    hive_team.discuss_peer(str(repo), str(brief), runner=runner, live_root=tmp_path / 'live')
    argv = runner.calls[1][0]
    assert argv[argv.index('--disallowedTools') + 1] == 'Edit,Write,NotebookEdit,Bash'


@pytest.mark.parametrize('brief_text, order_path, expected', (
    ('plain brief', None, False), ('plain brief', 'o.txt', True), ('<Task>\nx', None, True),
    ('<REMOTE_ROLLBACK>\nx', None, True), ('mentions task without a tag', '', False)))
def test_sc02_order_review_detection_and_tools_variants(brief_text, order_path, expected):
    '''SC-02: every detection branch and both disallowed-tools variants.'''
    assert hoh.is_order_review(brief_text, order_path) is expected
    assert hoh.disallowed_tools(expected) == ('Edit,Write,NotebookEdit,Bash' if expected else 'Edit,Write,NotebookEdit')


def test_sc02_other_scratchpad_files_and_targets_stay_ascii_lf_under_cap(ro_repo):
    '''SC-02: non-record .scratchpad paths are not debate records; every target is ASCII, LF, under 500 lines.'''
    for path in (ro_repo / '.scratchpad' / 'notes.md', ro_repo / 'team_session.json',
                 ro_repo / 'src' / 'peer_reply.md', ''):
        assert hpm.is_debate_record(str(path) if path else '') is False
    for path in TARGET_FILES:
        raw = path.read_bytes()
        assert b'\r' not in raw and len(raw.decode('ascii').splitlines()) < 500, path


# SC-03 EDGE_CONFLICT
@pytest.mark.parametrize('kind, needle', (
    ('missing_session', 'missing, unreadable or malformed'), ('no_approval', hoh.MISSING_APPROVAL),
    ('hash_mismatch', hoh.MISSING_APPROVAL), ('agree_then_revise', hoh.VERDICT_NOT_AGREE),
    ('challenge', hoh.VERDICT_NOT_AGREE), ('edit_round', hoh.EDIT_ROUND_VERDICT), ('expired', hoh.EXPIRED_TTL),
    ('sonnet_model', hoh.MODEL_NOT_ALLOWED), ('missing_model', hoh.MODEL_NOT_ALLOWED),
    ('no_targets_remote', 'missing, unreadable or malformed')))
def test_sc03_unapproved_remote_orders_denied(repo, monkeypatch, kind, needle):
    '''SC-03: every unapproved or non-Opus <remote_rollback> launch is denied, including remote orders with zero TARGETS.'''
    text = '<task>\nEXECUTE: x\n</task>\n' + ROLLBACK if kind == 'no_targets_remote' else order_text('src/app.py')
    sha = hoh.order_sha256(text)
    logs = {'no_approval': [{'round': 1, 'verdict': 'AGREE', 'allow_edits': False, 'model': 'opus', 'at': iso(0)}],
            'hash_mismatch': [entry(hoh.order_sha256(order_text('src/other.py')))],
            'agree_then_revise': [entry(sha), entry(sha, 'REVISE', round_no=2)],
            'challenge': [entry(sha, 'CHALLENGE')], 'edit_round': [entry(sha), entry(sha, allow_edits=True)],
            'expired': [entry(sha, at=iso(-24.5))],
            'sonnet_model': [entry(sha, model='sonnet')],
            'missing_model': [entry(sha, model=None)]}
    if kind in logs:
        save_log(repo, *logs[kind])
    write_order(repo, text)
    assert_remote_deny(hpm.legacy_launcher_violation(str(repo)), repo, needle)
    assert_remote_deny(launch(repo, monkeypatch), repo, needle)


@pytest.mark.parametrize('log, max_age, code', (
    ([], 24, hoh.MISSING_APPROVAL), ('not-a-list', 24, hoh.MISSING_APPROVAL),
    ([entry('h', 'REVISE')], 24, hoh.VERDICT_NOT_AGREE), ([entry('h', allow_edits=True)], 24, hoh.EDIT_ROUND_VERDICT),
    ([dict(entry('h'), allow_edits=None)], 24, hoh.EDIT_ROUND_VERDICT),
    ([entry('h', at='yesterday')], 24, hoh.INVALID_TIMESTAMP),
    ([entry('h', at='2026-11-30T10:00:00')], 24, hoh.INVALID_TIMESTAMP),
    ([entry('h', at=iso(2))], 24, hoh.INVALID_TIMESTAMP), ([entry('h', at=iso(-25))], 24, hoh.EXPIRED_TTL),
    ([entry('h', at=iso(-1))], 24, hoh.APPROVED), ([entry('h', at=iso(-3))], 2, hoh.EXPIRED_TTL)))
def test_sc03_approval_status_every_outcome(log, max_age, code):
    '''SC-03: approval_status covers missing, verdict, edit-round, invalid timestamp, expiry and the custom TTL.'''
    approved, reason = hoh.approval_status(log, 'h', max_age_hours=max_age)
    assert reason.startswith(code + ':') and approved is (code == hoh.APPROVED), reason


def test_sc03_mixed_os_plus_product_targets_denied(repo, monkeypatch):
    '''SC-03: an OS or Tier-1 target beside product code no longer exempts the order.'''
    product = str(repo / 'src' / 'app.py')
    for extra in (Path(hpm.HIVE_SCRIPTS_DIR) / 'hive_arbiter.py', repo / 'docker-compose.yml', 'TASKS.md'):
        write_order(repo, order_text(product, extra, rollback=''))
        decision = launch(repo, monkeypatch)
        assert decision['decision'] == 'deny' and decision['reason'].startswith(hpm.PEER_WORKFLOW_DENY_HEAD)
        assert decision['reason'].endswith(': ' + product + '.'), decision['reason']


def test_sc03_order_with_allow_edits_or_unreadable_order_rejected(repo, brief, tmp_path, capsys):
    '''SC-03: --order with --allow-edits and an unreadable or non-UTF-8 order raise TeamError (CLI exit 2).'''
    order = write_order(repo, order_text('src/app.py'))
    with pytest.raises(TeamError, match='--allow-edits'):
        hive_team.discuss_peer(str(repo), str(brief), allow_edits=True, runner=FakeRunner(), order_path=str(order))
    bad = write_order(repo, b'<task>\n\xff\xfe\n</task>\n')
    for path in (tmp_path / 'missing.txt', bad):
        with pytest.raises(TeamError, match='order not readable'):
            hive_team.discuss_peer(str(repo), str(brief), runner=FakeRunner(), order_path=str(path))
    argv = ['discuss', str(repo), '--brief', str(brief), '--order', str(order), '--allow-edits']
    assert hive_team.main(argv) == 2 and '[HIVE_TEAM:discuss]' in capsys.readouterr().err


@pytest.mark.parametrize('variant', ('plain', 'backslash', 'upper', 'trailing_dot', 'stream', 'dir_dot'))
@pytest.mark.parametrize('tool', ('write_to_file', 'replace_file_content'))
def test_sc03_direct_record_writes_denied_on_team_branch(repo, variant, tool):
    '''SC-03: file-tool writes to team_session.json or peer_reply.md are denied, even on a verified team/* branch.'''
    hive_team.create_team_branch(str(repo), 'records')
    for record in records(repo):
        path = {'plain': str(record), 'backslash': str(record).replace('/', '\\'), 'upper': str(record).upper(),
                'trailing_dot': str(record) + '. ', 'stream': str(record) + '::$DATA',
                'dir_dot': str(record.parent) + '.\\' + record.name}[variant]
        decision = hive_enforcer.check_file_write(tool, path, {}) or {}
        assert decision.get('decision') == 'deny' and decision['reason'].startswith(hpm.DEBATE_RECORD_REASON), path
    assert hive_enforcer.check_file_write(tool, str(repo / 'src' / 'app.py'), {}) is None


@pytest.mark.parametrize('template', MUTATIONS)
@pytest.mark.parametrize('record', hpm.DEBATE_RECORD_NAMES)
def test_sc03_terminal_record_mutations_denied(ro_repo, template, record):
    '''SC-03: Move/Copy/Rename/New-Item/Set-Content/Out-File/tee/redirection/glob mutations of a record are denied.'''
    target = ro_repo / '.scratchpad' / record
    command = template.format(src=ro_repo / 'src' / 'app.py', rec=target, ws=ro_repo,
                              glob=target.parent / (record[:6] + '*' + record[-3:]))
    direct = hpm.debate_record_shell_violation(command)
    assert direct and direct['decision'] == 'deny' and direct['reason'].startswith(hpm.DEBATE_RECORD_REASON)
    assert run_cmd(command, ro_repo)['decision'] == 'deny'


# SC-04 FAILURE_RECOVERY
def test_sc04_lazy_import_failure_denies_only_the_remote_launch(repo, monkeypatch, tmp_path):
    '''SC-04: a missing or broken hive_order_hash denies the remote launch cleanly; unrelated calls still work.'''
    order = order_text('src/app.py')
    save_log(repo, entry(hoh.order_sha256(order)))
    write_order(repo, order)
    broken = tmp_path / 'broken'
    broken.mkdir()
    (broken / 'hive_order_hash.py').write_text('raise RuntimeError("corrupt brick")\n', encoding='ascii')
    for folder, needle in ((tmp_path / 'empty', 'FileNotFoundError'), (broken, 'RuntimeError: corrupt brick')):
        monkeypatch.setattr(hpm, 'HIVE_SCRIPTS_DIR', str(folder))
        assert_remote_deny(hpm.legacy_launcher_violation(str(repo)), repo, 'hive_order_hash unavailable in')
        assert needle in (hpm.legacy_launcher_violation(str(repo)) or {}).get('reason', '')
        assert run_cmd('git status', repo) is None
        assert hive_enforcer.check_file_write('write_to_file', str(repo / 'notes.md'), {}) is None
        write_order(repo, order_text(HOME / '.claude' / 'rules' / 'core.md', rollback=''))
        assert hpm.legacy_launcher_violation(str(repo)) is None
        write_order(repo, order)


@pytest.mark.parametrize('state', ('missing', 'directory', 'malformed', 'list', 'invalid_timestamp', 'no_timestamp',
                                   'bad_utf8_order'))
def test_sc04_broken_session_or_order_denies_with_diagnostic(repo, monkeypatch, state):
    '''SC-04: a missing, unreadable, malformed or badly stamped session, or a non-UTF-8 remote order, denies cleanly.'''
    order = order_text('src/app.py')
    sha = hoh.order_sha256(order)
    session = repo / '.scratchpad' / 'team_session.json'
    session.parent.mkdir(exist_ok=True)
    if state == 'directory':
        session.mkdir()
    elif state in ('malformed', 'list'):
        session.write_text('{"debate_log": [' if state == 'malformed' else '[]', encoding='ascii')
    elif state in ('invalid_timestamp', 'no_timestamp', 'bad_utf8_order'):
        save_log(repo, dict(entry(sha), at='not-a-time') if state == 'invalid_timestamp' else
                 {key: value for key, value in entry(sha).items() if key != 'at' or state == 'bad_utf8_order'})
    write_order(repo, order.encode('ascii') + b'\xff\xfe\n' if state == 'bad_utf8_order' else order)
    needle = {'invalid_timestamp': hoh.INVALID_TIMESTAMP, 'no_timestamp': hoh.INVALID_TIMESTAMP,
              'bad_utf8_order': 'not valid UTF-8'}.get(state, 'missing, unreadable or malformed')
    assert_remote_deny(hpm.legacy_launcher_violation(str(repo)), repo, needle)
    assert_remote_deny(launch(repo, monkeypatch), repo, needle)


def test_sc04_no_top_level_order_hash_import_in_enforcer_bricks():
    '''SC-04: hive_peer_mode.py and hive_enforcer.py never import hive_order_hash at module level.'''
    for path in (ANTIGRAVITY / 'hive_peer_mode.py', ANTIGRAVITY / 'hive_enforcer.py'):
        tree = ast.parse(path.read_text(encoding='ascii'))
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = [alias.name for alias in node.names] + [getattr(node, 'module', None) or '']
                assert 'hive_order_hash' not in names, (path, node.lineno)
