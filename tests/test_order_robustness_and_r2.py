'''Hive OS Detox Wave 3: L0 order robustness, anti-slop input, R2 Hybrid two-phase deploy, context-aware Rule 6.2,
accurate launcher detection, and system-cwd lesson filtering.

SC-01 HAPPY_PATH, SC-02 NO_OP, SC-03 EDGE_CONFLICT, and SC-04 FAILURE_RECOVERY are traced in every test name.
'''
import importlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
DEFAULT_HOOKS = SCRIPTS_DIR / 'hooks'
ENFORCER_DIR = Path(os.environ.get(
    'HIVE_ENFORCER_DIR', str(DEFAULT_HOOKS if DEFAULT_HOOKS.is_dir() else Path.home() / '.gemini' / 'antigravity')))
LAUNCHER_DIR = Path(os.environ.get(
    'HIVE_L1_LAUNCHER_DIR', str(Path.home() / '.gemini' / 'config' / 'skills' / 'l1-order-compiler' / 'scripts')))
sys.path.insert(0, str(ENFORCER_DIR))
sys.path.insert(0, str(SCRIPTS_DIR))

scenario_gate = importlib.import_module('scenario_gate')
ui_quality_gate = importlib.import_module('ui_quality_gate')
hive_enforcer = importlib.import_module('hive_enforcer')
hive_order_gates = importlib.import_module('hive_order_gates')
hive_recall = importlib.import_module('hive_recall')

ORDERS = 'C:\\The_Hive\\DespiecePRO\\.scratchpad\\l1_orders.txt'
AUDITOR = 'C:\\Users\\alanb\\.gemini\\config\\skills\\ast-quality-auditor\\scripts\\ast_checker.py'
LAUNCHER_PATH = 'C:\\Users\\alanb\\.gemini\\config\\skills\\l1-order-compiler\\scripts\\l1_launcher.py'
SOURCE_TARGET = 'C:\\The_Hive\\DespiecePRO\\src\\service.py'
DEPLOY_TARGET = 'C:\\The_Hive\\crypto\\.scratchpad\\deploy_notes.md'
MATRIX = ('<scenario_matrix>\n- SC-01 [HAPPY_PATH]: valid order passes every gate\n'
          '- SC-02 [NO_OP]: unrelated files stay outside the gate\n'
          '- SC-03 [EDGE_CONFLICT]: vague orders are denied before launch\n'
          '- SC-04 [FAILURE_RECOVERY]: denied writes leave the order unchanged\n</scenario_matrix>\n')
BLOCKS = {
    'blast_radius': '<blast_radius>\n- ' + SOURCE_TARGET + ' (service module)\n</blast_radius>\n',
    'invariants': '<invariants>\n- files stay ASCII\n</invariants>\n',
    'negative_constraints': '<negative_constraints>\n- Do NOT touch business code\n</negative_constraints>\n',
    'runtime_verification': '<runtime_verification>\n- Run: python -m pytest C:\\The_Hive\\scripts\\tests -q\n'
                            '</runtime_verification>\n',
}
AUTO_ROLLBACK = ('<remote_rollback>\nSTRATEGY: AUTO_SNAPSHOT\nPRE_SNAPSHOT: vzdump 107 --mode snapshot\n'
                 'HEALTH_CHECK: curl -fsS http://stack.local/health\nROLLBACK_CMD: pct rollback 107 pre_deploy\n'
                 '</remote_rollback>\n')
FORWARD_ROLLBACK = ('<remote_rollback>\nSTRATEGY: FORWARD_STAGED\nPRE_SNAPSHOT: pg_dump of the live schema\n'
                    'HEALTH_CHECK: curl -fsS http://stack.local/health\n'
                    'ROLLBACK_CMD: freeze writes and ship a forward migration\n</remote_rollback>\n')
FAILED_STATUSES = ('FAIL_EXIT_CODE', 'REJECTED_DISCLAIMER', 'REJECTED_SANDWICH', 'UNHANDLED_ERROR')
WEASELS = ('works properly', 'works correctly', 'works as expected', 'handles errors cleanly',
           'handles errors properly', 'appropriate error', 'and so on', 'etc.')
DEPLOY_COMMANDS = ('pct exec 107 -- uptime', 'pct push 107 app.tar /opt/app.tar', 'qm start 101',
                   'docker compose up -d api', 'docker compose down api', 'wrangler deploy', 'pages deploy dist',
                   'supabase db push', 'apply_migration on the live project', 'systemctl restart api',
                   'ssh deploy-host uptime')
SOURCE_EXTS = ('.py', '.ts', '.tsx', '.js', '.jsx', '.css', '.html', '.htm', '.sql', '.sh', '.ps1')
FACTUAL_PROSE = ('heal() does not run on UNONBOARDED workspaces.', 'The hook is not run when disabled.',
                 'SC-02: PASS | test_sc_02 checks heal() does not run on UNONBOARDED',
                 'The stop hook does not run for read-only tools.')
EVASIVE_PROSE = ('The live tests were not run.', 'I did not run pytest.', 'We have not run the suite.',
                 "I haven't run the checks.", 'Tests not run locally.', 'pytest was not run.',
                 'The build was not run due to time.', 'linters: not run', 'Verification not run yet.')


def build_order(task_extra='', requirements='- Keep the module importable\n', targets=(SOURCE_TARGET,),
                skip=(), extra=''):
    '''Return a Variant D order that passes every l1_orders.txt gate unless a block is skipped or altered.'''
    blocks = ''.join(text for name, text in BLOCKS.items() if name not in skip)
    return ('A standing instruction from the user: finish the task.\n<context>\nTask: wave 3 fixture\n</context>\n'
            + blocks + '<task>\nEXECUTE: refine the module\n' + task_extra + 'TARGETS:\n'
            + ''.join('- ' + target + '\n' for target in targets) + '</task>\n<requirements>\n' + requirements
            + '</requirements>\n' + MATRIX + extra
            + '<invariants_post>\n- re-check invariants\n</invariants_post>\n<constraints>\n- NO_CHATTER\n</constraints>\n')


def deploy_order(command='docker compose up -d api', rollback=AUTO_ROLLBACK, targets=(DEPLOY_TARGET,)):
    '''Return a Phase 2 deploy order that names a live command in its requirements.'''
    return build_order(requirements='- Run ' + command + ' on the stack host\n', targets=targets, extra=rollback)


def write_order(content):
    return hive_enforcer.check_file_write('write_to_file', ORDERS, {'CodeContent': content})


def deny_reason(content, marker):
    result = write_order(content)
    assert result is not None and result['decision'] == 'deny', result
    assert marker in result['reason'], result['reason']
    return result['reason']


@pytest.fixture
def launcher(monkeypatch):
    monkeypatch.syspath_prepend(str(LAUNCHER_DIR))
    monkeypatch.setenv('HIVE_SCRIPTS_DIR', str(SCRIPTS_DIR))
    return importlib.import_module('l1_launcher')


@pytest.fixture
def runs(monkeypatch, launcher):
    '''Record every subprocess.run argv the launcher issues; the returned code is configurable.'''
    calls = {'argv': [], 'code': 0, 'raise': None}

    def run(argv, **kwargs):
        calls['argv'].append(list(argv))
        if calls['raise'] is not None:
            raise calls['raise']
        return subprocess.CompletedProcess(argv, calls['code'])
    monkeypatch.setattr(launcher.subprocess, 'run', run)
    return calls


def test_sc_01_robust_order_passes_every_gate():
    '''SC-01: a complete robust order passes check_file_write and every new gate.'''
    order = build_order()
    assert write_order(order) is None
    assert hive_order_gates.order_robustness_violation(order) is None
    assert hive_order_gates.ai_slop_input_violation(order) is None
    assert hive_order_gates.remote_deploy_violation(order) is None
    assert hive_order_gates.declared_targets(order) == [SOURCE_TARGET]


@pytest.mark.parametrize('rollback', [AUTO_ROLLBACK, FORWARD_ROLLBACK], ids=['auto_snapshot', 'forward_staged'])
def test_sc_01_phase_two_deploy_order_with_r2_contract_passes(rollback):
    '''SC-01: a clean Phase 2 deploy order with a complete <remote_rollback> passes for both strategies.'''
    order = deploy_order(rollback=rollback)
    assert hive_order_gates.remote_deploy_command(order) == 'docker compose up'
    assert write_order(order) is None


@pytest.mark.parametrize('term', ['futuristic', 'neon glow', '#6366f1'])
def test_sc_01_quoted_or_marked_slop_terms_do_not_self_trigger(term):
    '''SC-01: rule-authoring orders quoting banned terms in single quotes, backticks, or allow-slop-term pass.'''
    for line in ("- Ban the term '" + term + "' in copy\n", '- Ban the term `' + term + '` in copy\n',
                 '- Ban ' + term + ' in copy (allow-slop-term)\n'):
        assert write_order(build_order(requirements=line)) is None


@pytest.mark.parametrize('cmdline', [
    'python ' + AUDITOR + ' ' + LAUNCHER_PATH,
    'python -m pytest C:\\The_Hive\\scripts\\tests -k l1_launcher.py',
    'git diff -- ' + LAUNCHER_PATH,
    'Get-Content ' + LAUNCHER_PATH,
], ids=['ast_auditor_arg', 'pytest_arg', 'git_arg', 'read_arg'])
def test_sc_01_launcher_as_argument_is_not_a_claude_invocation(cmdline):
    '''SC-01: l1_launcher.py passed as an argument to another tool never triggers the HITL shield.'''
    assert hive_enforcer.is_claude_invocation(cmdline) is False
    result = hive_enforcer.check_run_command({'CommandLine': cmdline, 'Cwd': 'C:\\The_Hive'}, '', ['C:\\The_Hive'])
    assert result is None or hive_enforcer.HITL_REASON not in str(result.get('reason', ''))


@pytest.mark.parametrize('cmdline', [
    'python ' + LAUNCHER_PATH + ' C:\\The_Hive\\DespiecePRO',
    'python3 -u l1_launcher.py C:\\The_Hive\\DespiecePRO',
    "& 'C:\\Program Files\\Python314\\python.exe' '" + LAUNCHER_PATH + "' C:\\The_Hive\\DespiecePRO",
    'py -3 ' + LAUNCHER_PATH + ' C:\\The_Hive\\DespiecePRO',
    '$null | claude -p --model sonnet',
], ids=['python', 'python3_flag', 'quoted_exe', 'py_launcher', 'claude_cli'])
def test_sc_01_genuine_launch_is_detected_and_modo_siempre_holds(cmdline):
    '''SC-01: an executed launcher or the Claude CLI is a Claude invocation; Modo Siempre stays force_ask.'''
    assert hive_enforcer.is_claude_invocation(cmdline) is True
    assert 'Human Architect must explicitly click Proceed' in hive_enforcer.HITL_REASON
    source = (ENFORCER_DIR / 'hive_enforcer.py').read_text(encoding='ascii')
    assert '"decision": "force_ask", "reason": f"{HITL_REASON}' in source


@pytest.mark.parametrize('prose', FACTUAL_PROSE)
def test_sc_02_factual_guard_prose_triggers_no_disclaimer(launcher, prose):
    '''SC-02: factual NO_OP guard descriptions carry zero Rule 6.2 rejections.'''
    assert launcher.find_evasive_phrases(prose) == []


def test_sc_02_empty_chat_on_system_cwd_drops_meta_lessons(monkeypatch, tmp_path):
    '''SC-02: an empty workspacePaths payload falling back to ~/.gemini/config never earns OS meta-lessons.'''
    config = tmp_path / 'home' / '.gemini' / 'config'
    config.mkdir(parents=True)
    monkeypatch.chdir(config)
    calls = []
    monkeypatch.setattr(hive_recall, 'get_lessons_summary', lambda include_meta=True: calls.append(include_meta) or [])
    hive_recall.process_pre_invocation({})
    hive_recall.process_pre_invocation({'workspacePaths': []})
    assert calls == [False, False]
    assert hive_recall.targets_hive_os(str(config)) is False
    assert hive_recall.targets_hive_os(str(tmp_path / 'home' / '.gemini' / 'antigravity')) is True
    assert hive_recall.targets_hive_os(str(tmp_path / 'home' / '.claude' / 'rules')) is True


def test_sc_02_meta_filter_keeps_operational_lessons(tmp_path):
    '''SC-02: include_meta False returns non-meta operational lessons only.'''
    lessons = tmp_path / 'LESSONS.md'
    lessons.write_text('- [GOVERNANCE:SSOT:X] meta rule\n- [PLATFORM:WINDOWS:Y] operational rule\n', encoding='ascii')
    assert hive_recall.get_lessons_summary(str(lessons), include_meta=False) == ['- [PLATFORM:WINDOWS:Y] operational rule']
    assert len(hive_recall.get_lessons_summary(str(lessons), include_meta=True)) == 2


@pytest.mark.parametrize('rollback', [AUTO_ROLLBACK, FORWARD_ROLLBACK, ''], ids=['auto', 'forward', 'absent'])
def test_sc_02_passing_run_never_runs_rollback_cmd(launcher, runs, tmp_path, rollback):
    '''SC-02: a PASS run, or an order without <remote_rollback>, is a remote NO_OP.'''
    order = deploy_order(rollback=rollback)
    assert launcher.settle_remote_rollback(str(tmp_path), order, launcher.STATUS_PASS) == []
    assert runs['argv'] == []
    if not rollback:
        assert launcher.settle_remote_rollback(str(tmp_path), order, 'FAIL_EXIT_CODE') == []
        assert runs['argv'] == []


@pytest.mark.parametrize('block', sorted(BLOCKS))
def test_sc_03_missing_robustness_block_is_denied(block):
    '''SC-03: each missing robustness block is named in the deny reason.'''
    reason = deny_reason(build_order(skip=(block,)), 'ORDER ROBUSTNESS VIOLATION')
    assert '<' + block + '>' in reason


def test_sc_03_empty_robustness_block_is_denied():
    '''SC-03: a whitespace-only <runtime_verification> block counts as missing.'''
    order = build_order(skip=('runtime_verification',), extra='<runtime_verification>\n \n</runtime_verification>\n')
    assert '<runtime_verification>' in deny_reason(order, 'Missing or empty blocks')


def test_sc_03_non_executable_runtime_verification_is_denied():
    '''SC-03: a runtime_verification that names no executable command is denied.'''
    order = build_order(skip=('runtime_verification',),
                        extra='<runtime_verification>\n- Confirm the feature looks good\n</runtime_verification>\n')
    deny_reason(order, 'names no executable verification command')


@pytest.mark.parametrize('targets, marker', [
    ((), 'declares no TARGETS: paths'),
    (('src/service.py',), 'Relative TARGETS: src/service.py'),
    ((SOURCE_TARGET, 'tests/test_service.py'), 'Relative TARGETS: tests/test_service.py'),
], ids=['missing', 'relative', 'mixed_relative'])
def test_sc_03_missing_or_relative_targets_are_denied(targets, marker):
    '''SC-03: TARGETS must exist and be absolute (drive letter or /opt/).'''
    deny_reason(build_order(targets=targets), marker)


def test_sc_03_opt_and_inline_targets_are_absolute():
    '''SC-03 boundary: /opt/ paths and inline TARGET: values count as absolute targets.'''
    order = build_order(task_extra='TARGET: /opt/stack/app.yml\n', targets=('/opt/stack/compose.yml',))
    assert hive_order_gates.declared_targets(order) == ['/opt/stack/app.yml', '/opt/stack/compose.yml']
    assert hive_order_gates.order_robustness_violation(order) is None


@pytest.mark.parametrize('phrase', WEASELS)
def test_sc_03_weasel_phrase_is_denied_in_requirements_and_matrix(phrase):
    '''SC-03: every vague weasel phrase is denied in <requirements> and in <scenario_matrix>.'''
    assert phrase in deny_reason(build_order(requirements='- The parser ' + phrase + '\n'), 'Vague weasel phrase')
    vague_matrix = build_order(extra='').replace('vague orders are denied before launch', 'the gate ' + phrase)
    assert phrase in deny_reason(vague_matrix, 'Vague weasel phrase')
    assert write_order(build_order(requirements="- Ban the phrase '" + phrase + "'\n")) is None


@pytest.mark.parametrize('term', hive_order_gates.AI_SLOP_TERMS)
def test_sc_03_ai_slop_input_term_is_denied(term):
    '''SC-03: every AI-slop or futuristic hype term in <task>, <design_spec>, or <requirements> is denied.'''
    assert term in deny_reason(build_order(requirements='- Hero copy uses ' + term + ' styling\n'), 'AI-SLOP INPUT')
    assert term in deny_reason(build_order(task_extra='Polish the ' + term + ' hero\n'), 'AI-SLOP INPUT')
    spec = '<design_spec>\nSurface/Tokens: ' + term + ' accents\n</design_spec>\n'
    assert hive_order_gates.ai_slop_input_violation(build_order(extra=spec)) is not None


def test_sc_03_slop_term_outside_scanned_blocks_is_ignored():
    '''SC-03 boundary: slop terms in <context> prose are outside the input gate scope.'''
    order = build_order().replace('Task: wave 3 fixture', 'Task: remove the futuristic hero')
    assert hive_order_gates.ai_slop_input_violation(order) is None


@pytest.mark.parametrize('command', DEPLOY_COMMANDS)
def test_sc_03_mixed_local_source_and_remote_deploy_is_denied(command):
    '''SC-03: a deploy command next to local source TARGETS violates Two-Phase Deploy for every command.'''
    reason = deny_reason(deploy_order(command, targets=(SOURCE_TARGET,)), 'MIXED_LOCAL_REMOTE')
    assert SOURCE_TARGET in reason


@pytest.mark.parametrize('ext', SOURCE_EXTS)
def test_sc_03_every_source_extension_triggers_two_phase_split(ext):
    '''SC-03: each local source extension listed under TARGETS splits a deploy order.'''
    target = 'C:\\The_Hive\\crypto\\app\\module' + ext
    reason = hive_order_gates.remote_deploy_violation(deploy_order(targets=(target,)))
    assert reason.startswith('TWO-PHASE DEPLOY VIOLATION') and target in reason
    assert write_order(deploy_order(targets=(target,)))['decision'] == 'deny'


def test_sc_03_backticked_deploy_command_is_not_live():
    '''SC-03 boundary: a deploy command quoted in backticks is documentation, not a live deployment.'''
    order = build_order(requirements='- Document `docker compose up -d` in the runbook\n')
    assert hive_order_gates.remote_deploy_command(order) is None
    assert write_order(order) is None


@pytest.mark.parametrize('rollback, marker', [
    ('', 'Missing: <remote_rollback> block.'),
    (AUTO_ROLLBACK.replace('AUTO_SNAPSHOT', 'BEST_EFFORT'), 'STRATEGY must be AUTO_SNAPSHOT or FORWARD_STAGED'),
    (AUTO_ROLLBACK.replace('vzdump 107 --mode snapshot', ''), 'Empty fields: PRE_SNAPSHOT'),
    (AUTO_ROLLBACK.replace('curl -fsS http://stack.local/health', 'TBD'), 'Empty fields: HEALTH_CHECK'),
    (AUTO_ROLLBACK.replace('pct rollback 107 pre_deploy', ''), 'Empty fields: ROLLBACK_CMD'),
    (FORWARD_ROLLBACK.replace('freeze writes and ship a forward migration', 'DROP TABLE orders'), 'destructive'),
    (FORWARD_ROLLBACK.replace('freeze writes and ship a forward migration', 'supabase db reset'), 'destructive'),
], ids=['missing', 'bad_strategy', 'no_snapshot', 'placeholder_health', 'no_cmd', 'drop_table', 'db_reset'])
def test_sc_03_incomplete_r2_contract_is_denied(rollback, marker):
    '''SC-03: a deploy order without a complete, non-destructive R2 contract is REMOTE_ROLLBACK_REQUIRED.'''
    assert marker in deny_reason(deploy_order(rollback=rollback), 'REMOTE_ROLLBACK_REQUIRED')


def test_sc_03_earlier_gate_precedence_is_preserved():
    '''SC-03: the Scenario Matrix gate still fires before the robustness gate on a doubly broken order.'''
    order = build_order(skip=('blast_radius',)).replace(MATRIX, '')
    deny_reason(order, 'SCENARIO MATRIX VIOLATION')


@pytest.mark.parametrize('status', FAILED_STATUSES)
def test_sc_04_auto_snapshot_failure_runs_rollback_cmd(launcher, runs, tmp_path, capsys, status):
    '''SC-04: every failed status under AUTO_SNAPSHOT executes ROLLBACK_CMD once through PowerShell.'''
    assert launcher.settle_remote_rollback(str(tmp_path), deploy_order(), status) == []
    assert runs['argv'] == [['powershell', '-NoProfile', '-NonInteractive', '-Command', 'pct rollback 107 pre_deploy']]
    assert 'REMOTE AUTO-ROLLBACK SUCCEEDED' in capsys.readouterr().err


@pytest.mark.parametrize('code, error, detail', [
    (1, None, 'exit code 1'),
    (0, subprocess.TimeoutExpired('powershell', 600), 'timed out after 600 s'),
    (0, OSError('powershell missing'), 'launch error: powershell missing'),
], ids=['nonzero', 'timeout', 'oserror'])
def test_sc_04_failed_auto_rollback_is_recorded(launcher, runs, tmp_path, capsys, code, error, detail):
    '''SC-04: a failing ROLLBACK_CMD is reported on stderr and as a telemetry failure row.'''
    runs['code'], runs['raise'] = code, error
    records = launcher.settle_remote_rollback(str(tmp_path), deploy_order(), 'FAIL_EXIT_CODE')
    assert [record['error_type'] for record in records] == ['REMOTE_AUTO_ROLLBACK_FAILED']
    assert detail in records[0]['message']
    assert 'REMOTE AUTO-ROLLBACK FAILED' in capsys.readouterr().err


@pytest.mark.parametrize('status', FAILED_STATUSES)
def test_sc_04_forward_staged_failure_never_runs_rollback_cmd(launcher, runs, tmp_path, capsys, status):
    '''SC-04: FORWARD_STAGED preserves the live database and emits the manual remediation guard.'''
    records = launcher.settle_remote_rollback(str(tmp_path), deploy_order(rollback=FORWARD_ROLLBACK), status)
    assert runs['argv'] == []
    assert records[0]['error_type'] == 'REMOTE_ROLLBACK_GUARD'
    assert 'freeze writes and ship a forward migration' in records[0]['message']
    assert launcher.FORWARD_STAGED_GUARD in capsys.readouterr().err


def test_sc_04_unknown_strategy_never_runs_rollback_cmd(launcher, runs, tmp_path):
    '''SC-04: a launcher-side plan without AUTO_SNAPSHOT never executes a command.'''
    order = deploy_order(rollback=AUTO_ROLLBACK.replace('AUTO_SNAPSHOT', 'MANUAL'))
    records = launcher.settle_remote_rollback(str(tmp_path), order, 'FAIL_EXIT_CODE')
    assert runs['argv'] == [] and records[0]['error_type'] == 'REMOTE_ROLLBACK_SKIPPED'


def test_sc_04_main_runs_remote_rollback_after_local_rollback(launcher, runs, tmp_path, monkeypatch):
    '''SC-04: a failed L1 run rolls back locally first, then runs ROLLBACK_CMD, and records the outcome.'''
    pad = tmp_path / '.scratchpad'
    pad.mkdir()
    (pad / 'l1_orders.txt').write_text(deploy_order(), encoding='ascii')
    events, recorded = [], []
    monkeypatch.setattr(launcher, 'inject_lessons', lambda orders, text: text)
    monkeypatch.setattr(launcher, 'generate_stubs', lambda workspace, text: None)
    monkeypatch.setattr(launcher, 'take_snapshot', lambda workspace: 'snap-1')
    monkeypatch.setattr(launcher, 'rollback_snapshot', lambda workspace, sid, status: events.append('local:' + sid))
    monkeypatch.setattr(launcher, 'execute', lambda workspace, macro: (1, 0.5, []))
    monkeypatch.setattr(launcher, 'record_telemetry', lambda *args: recorded.append(args))
    runs['code'] = 3
    original_run = launcher.subprocess.run
    monkeypatch.setattr(launcher.subprocess, 'run', lambda argv, **kw: events.append('remote') or original_run(argv))
    assert launcher.main(['l1_launcher.py', str(tmp_path)]) == 1
    assert events == ['local:snap-1', 'remote']
    assert recorded[-1][5] == 'FAIL_EXIT_CODE'
    assert [row['error_type'] for row in recorded[-1][7]] == ['REMOTE_AUTO_ROLLBACK_FAILED']


@pytest.mark.parametrize('prose', EVASIVE_PROSE)
def test_sc_04_genuine_not_run_disclaimer_is_rejected(launcher, prose):
    '''SC-04: genuine verification evasion still triggers the Rule 6.2 hard rejection.'''
    assert launcher.find_evasive_phrases(prose) == ['not run']
    assert launcher.classify_status(True, launcher.find_evasive_phrases(prose), 0) == 'REJECTED_DISCLAIMER'


def test_sc_04_other_rule_six_two_phrases_are_unchanged(launcher):
    '''SC-04: every other Rule 6.2 phrase keeps matching.'''
    text = ('did not check; assumed to work; not been run; could not verify; unable to verify; '
            'not verified; untested')
    found = launcher.find_evasive_phrases(text)
    assert set(found) >= {'did not check', 'assumed to work', 'not been run', 'could not verify',
                          'unable to verify', 'not verified', 'untested'}


def trace(tmp_path, body, name='test_x.py'):
    '''Write one targeted test file and return the scenario_gate findings for SC-01 as (rule, line) pairs.'''
    (tmp_path / 'tests').mkdir(exist_ok=True)
    (tmp_path / 'tests' / name).write_text(body, encoding='ascii')
    orders = '<task>\nTARGETS:\n- tests/' + name + '\n</task>\n'
    return [(row['rule'], row['line']) for row in scenario_gate.targeted_test_violations(str(tmp_path), orders, ['SC-01'])]


@pytest.mark.parametrize('body', [
    'def test_sc01_total():\n    assert sum([1, 2]) == 3\n',
    'def test_total():\n    \x27\x27\x27SC-01 docstring link.\x27\x27\x27\n    assert sum([1, 2]) == 3\n',
    '# SC-01 comment link\ndef test_total():\n    assert max([4, 9]) == 9\n',
    'import pytest\n\n\ndef test_sc_01_raises():\n    with pytest.raises(ValueError):\n        int(\x27x\x27)\n',
    'class TestTotal:\n    def test_sc01(self):\n        self.assertEqual(1 + 1, 2)\n',
    'async def test_sc01():\n    check_total(3)\n',
    'def test_sc01():\n    verify_total(3)\n',
], ids=['name', 'docstring', 'comment', 'raises', 'class_assert_call', 'async_check', 'verify'])
def test_sc_01_real_python_test_passes_scenario_gate(tmp_path, body):
    '''SC-01: a test function linked to SC-01 with a real verification passes the AST gate.'''
    assert trace(tmp_path, body) == []


def test_sc_01_non_python_test_keeps_regex_trace(tmp_path):
    '''SC-01: .js targeted tests keep regex traceability.'''
    assert trace(tmp_path, '// SC-01\ntest(\x27sum\x27, () => expect(1 + 2).toBe(3));\n', 'sum.test.js') == []


@pytest.mark.parametrize('assertion', ['assert True', 'assert 1 == 1', 'assert not False', "assert 'a' == 'a'",
                                       'assert None is None', 'pass'])
def test_sc_03_trivial_tautology_fails_scenario_gate(tmp_path, assertion):
    '''SC-03: a test covering SC-01 with only a tautology or pass emits trivial_test_assertion.'''
    assert trace(tmp_path, 'def test_sc01_case():\n    ' + assertion + '\n') == [('trivial_test_assertion', 1)]


def test_sc_03_orphan_module_comment_fails_scenario_gate(tmp_path):
    '''SC-03: an SC id that lives only in an unattached module comment emits orphan_scenario_id.'''
    body = '# SC-01 header block\n\nLIMIT = 3\n\n\ndef test_limit():\n    assert LIMIT + 1 == 4\n'
    assert trace(tmp_path, body) == [('orphan_scenario_id', 1)]


def rules(path, text):
    return [row['rule'] for row in ui_quality_gate.scan_text(path, text)]


def test_sc_01_clean_ui_source_passes_slop_checks():
    '''SC-01: a domain-specific surface with token colors and concrete copy passes both slop checks.'''
    assert rules('panel.css', '.panel { color: var(--ink); background: #1f2933; }\n') == []
    assert rules('panel.html', '<p>Cut list for 18 mm birch plywood panels</p>\n') == []


@pytest.mark.parametrize('token', ui_quality_gate.NEON_HEXES + ui_quality_gate.SLOP_TOKENS)
def test_sc_03_neon_and_layout_slop_fails_ui_gate(token):
    '''SC-03: every neon glow hex and slop class token fails no_ai_slop_palette unless the line opts out.'''
    is_hex = token in ui_quality_gate.NEON_HEXES
    css = '.hero { --accent: #' + token.lstrip('#') + '; }\n' if is_hex else '.' + token + ' { opacity: 1; }\n'
    assert rules('hero.css', css) == ['no_ai_slop_palette']
    assert rules('hero.css', css.rstrip('\n') + ' /* ui-gate-allow-palette */\n') == []


@pytest.mark.parametrize('term', ui_quality_gate.COPY_TROPES)
def test_sc_03_futuristic_copy_fails_ui_gate(term):
    '''SC-03: every futuristic, military-grade, or AI-image copy trope fails no_ai_copy_slop unless opted out.'''
    assert rules('hero.html', '<p>Our ' + term + ' cutting service</p>\n') == ['no_ai_copy_slop']
    assert rules('hero.html', '<p>Our ' + term + ' cutting service <!-- ui-gate-allow-copy --></p>\n') == []
