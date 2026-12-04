'''Task 15.1 scenario gate suite; every test name carries the SC-XX scenario of the order it proves.'''
from __future__ import annotations

import importlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import hive_team_worktree

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
HIVE_ROOT = hive_team_worktree.primary_root(SCRIPTS_DIR).parent
LAUNCHER_DIR = Path(os.environ.get('HIVE_L1_LAUNCHER_DIR', str(
    Path.home() / '.gemini' / 'config' / 'skills' / 'l1-order-compiler' / 'scripts')))
DEFAULT_HOOKS = SCRIPTS_DIR / 'hooks'
ENFORCER_DIR = Path(os.environ.get(
    'HIVE_ENFORCER_DIR', str(DEFAULT_HOOKS if DEFAULT_HOOKS.is_dir() else Path.home() / '.gemini' / 'antigravity')))
sys.path.insert(0, str(ENFORCER_DIR))
sys.path.insert(0, str(SCRIPTS_DIR))

hive_enforcer = importlib.import_module('hive_enforcer')
hive_order_gates = importlib.import_module('hive_order_gates')
scenario_gate = importlib.import_module('scenario_gate')

GATE, STRAY = SCRIPTS_DIR / 'scenario_gate.py', LAUNCHER_DIR / 'scenario_gate.py'
LAUNCHER = LAUNCHER_DIR / 'l1_launcher.py'
LIVE_AUTOMATIONS = HIVE_ROOT / 'HAOS' / 'config' / 'automations.yaml'
LIVE_INFRASTRUCTURE = HIVE_ROOT / 'INFRASTRUCTURE.yml'
DESPIECE_ORDERS = str(HIVE_ROOT / 'DespiecePRO' / '.scratchpad' / 'l1_orders.txt')
QUADRANTS = ('HAPPY_PATH', 'NO_OP', 'EDGE_CONFLICT', 'FAILURE_RECOVERY')
SCENARIOS = (('SC-01', 'HAPPY_PATH', 'valid order passes every gate'),
             ('SC-02', 'NO_OP', 'legacy order stays silent everywhere'),
             ('SC-03', 'EDGE_CONFLICT', 'duplicate scenario ids are rejected'),
             ('SC-04', 'FAILURE_RECOVERY', 'missing target paths exit with usage error'))
PLACEHOLDERS = ('TBD', 'N/A', 'none', 'TODO', 'pending', '...', '-', 'two words', 'todo tbd none')
PASS_RESPONSE = ''.join('%s: PASS | %s\n' % (sid, spec) for sid, _, spec in SCENARIOS)
NO_SC04_RESPONSE = ''.join(line for line in PASS_RESPONSE.splitlines(True) if 'SC-04' not in line)
TRACED_TEST = 'def test_traced():\n    assert len(' + repr('SC-01 SC-02 SC-03 SC-04') + ') > 0\n'
ORIGINAL, CLEAN = 'value = 1\n', 'def total(a, b):\n    return a + b\n'
GUARD = '  conditions:\n  - condition: sun\n    after: sunset\n'
HEAD = "- id: '200'\n  alias: TV off lights\n  mode: single\n"
TV_TRIGGER = "  triggers:\n  - trigger: state\n    entity_id: media_player.tv\n    to: 'off'\n"
AGENT = ('import json\nimport sys\nfrom pathlib import Path\n'
         'plan = json.loads(Path(sys.argv[1]).read_text(encoding="ascii"))\n'
         'Path(plan["capture"]).write_text(sys.stdin.read(), encoding="utf-8")\n'
         'for name, body in plan["writes"].items():\n    Path(name).parent.mkdir(parents=True, exist_ok=True)\n'
         '    Path(name).write_text(body, encoding="ascii", newline="\\n")\nprint("All checks green.")\n')


def automation(conditions='  conditions: []\n', head=HEAD):
    return head + TV_TRIGGER + conditions + '  actions:\n  - action: light.turn_on\n    target:\n      entity_id: light.hall\n'


GUARDED = automation(GUARD)
GUARDED_LINES = GUARDED.count('\n')
INLINE_GUARDED = (HEAD + TV_TRIGGER + '  actions:\n  - if:\n    - condition: sun\n      after: sunset\n'
                  '    then:\n    - action: light.turn_on\n')
UNGUARDED_MISSING = automation('')
PACKAGE = 'automation:\n' + ''.join('  ' + line for line in UNGUARDED_MISSING.splitlines(True))
BLUEPRINT = ("- id: '300'\n  alias: Blueprint motion\n  use_blueprint:\n    path: motion_light.yaml\n"
             '  triggers: []\n  actions:\n  - action: light.turn_on\n')
REMOTE = ("- id: '400'\n  alias: Remote toggle\n  mode: single\n  triggers:\n  - device_id: abc\n    domain: zha\n"
          '    type: remote_button_short_press\n    subtype: button_1\n    trigger: device\n  conditions: []\n'
          '  actions:\n  - action: light.toggle\n    target:\n      entity_id: light.desk\n')
ALLOW = '# scenario-gate-allow-unguarded: tv off must always light the hall\n'
PASSING_YAML = (
    ('guarded.yaml', GUARDED), ('inline.yaml', INLINE_GUARDED), ('allowed.yaml', ALLOW + UNGUARDED_MISSING),
    ('INFRASTRUCTURE.yml', 'version: 1\nservices:\n  ha:\n    host: placeholder\n    actions:\n    - restart\n'),
    ('docker-compose.yml', 'services:\n  web:\n    image: nginx\n    restart: unless-stopped\n'),
    ('ci.yml', 'on:\n  push:\n    branches: [main]\njobs:\n  build:\n    steps:\n    - uses: actions/checkout@v4\n'),
    ('blueprint.yaml', BLUEPRINT), ('remote.yaml', REMOTE))


def matrix(rows=SCENARIOS):
    return '<scenario_matrix>\n' + ''.join('- %s [%s]: %s\n' % row for row in rows) + '</scenario_matrix>\n'


DEFAULT_TARGET = 'C:\\The_Hive\\DespiecePRO\\module.py'


def build_order(block=None, targets=()):
    '''Return a Variant D order that passes every earlier l1_orders.txt gate.'''
    return ('A standing instruction from the user: finish the task.\n'
            '<context>\nTask: scenario gate fixture\n</context>\n'
            '<invariants>\n- files stay ASCII\n</invariants>\n'
            '<blast_radius>\n- C:\\The_Hive\\DespiecePRO\\module.py (fixture module)\n</blast_radius>\n'
            '<negative_constraints>\n- Do NOT modify business application code\n</negative_constraints>\n'
            '<runtime_verification>\n- Run: python -m pytest tests -q\n</runtime_verification>\n'
            '<task>\nEXECUTE: refine the module\nTARGETS:\n'
            + ''.join('- %s\n' % target for target in targets or (DEFAULT_TARGET,))
            + '</task>\n<requirements>\n- Verify with the project test suite\n</requirements>\n'
            + (matrix() if block is None else block)
            + '<invariants_post>\n- re-check invariants\n</invariants_post>\n'
            '<constraints>\n- NO_CHATTER\n</constraints>\n')


DENIALS = (
    [(build_order(block), 'Missing: <scenario_matrix> block.', 'missing_scenario_matrix')
     for block in ('', '<scenario_matrix>\n  \n</scenario_matrix>\n')]
    + [(build_order(matrix([row for row in SCENARIOS if row[1] != quadrant])), 'Missing quadrants: ' + quadrant + '.',
        'missing_quadrant') for quadrant in QUADRANTS]
    + [(build_order(matrix(SCENARIOS + (('SC-1', 'NO_OP', 'second scenario reuses an id'),))),
        'Duplicate scenario IDs: SC-01.', 'duplicate_scenario_id')]
    + [(build_order(matrix(((SCENARIOS[0][0], SCENARIOS[0][1], spec),) + SCENARIOS[1:])), 'Placeholder specs: SC-01.',
        'placeholder_spec') for spec in PLACEHOLDERS])
DENIAL_IDS = ['no_block', 'empty_block'] + ['no_' + q.lower() for q in QUADRANTS] + ['duplicate'] + [
    'placeholder_' + str(index) for index in range(len(PLACEHOLDERS))]


def cli(*args):
    return subprocess.run([sys.executable, str(GATE)] + [str(arg) for arg in args], capture_output=True, text=True,
                          timeout=60)


def pad(root, name):
    return root / '.scratchpad' / name


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='ascii', newline='\n')
    return path


def traced_workspace(tmp_path, response: str | None = PASS_RESPONSE, test_body=TRACED_TEST, yaml_body=None):
    root = tmp_path / 'Proj'
    targets = [write(root / 'tests' / 'test_feature.py', test_body)]
    if yaml_body is not None:
        targets.append(write(root / 'config' / 'automations.yaml', yaml_body))
    orders = build_order(targets=targets)
    write(pad(root, 'l1_orders.txt'), orders)
    if response is not None:
        write(pad(root, 'l1_response.md'), response)
    return root, orders


def write_order(content):
    return hive_enforcer.check_file_write('write_to_file', DESPIECE_ORDERS, {'CodeContent': content})


def lint(path):
    proc = cli('lint-automations', path, '--json')
    return proc, json.loads(proc.stdout) if proc.stdout else {}


@pytest.fixture
def hooks(monkeypatch):
    monkeypatch.syspath_prepend(str(LAUNCHER_DIR))
    monkeypatch.setenv('HIVE_SCRIPTS_DIR', str(SCRIPTS_DIR))
    return importlib.import_module('l1_stop_hook'), importlib.import_module('l1_post_verify')


def stop_run(stop, root, payload=None):
    err = io.StringIO()
    raw = json.dumps(dict(payload or {}, cwd=str(root)))
    env = {'HIVE_L1_ACTIVE': '1', 'HIVE_ACTIVE_WORKSPACE': str(root)}
    return stop.main(io.StringIO(raw), err, env=env), err.getvalue()


def launch_workspace(tmp_path, response, yaml_body=None):
    '''Runs the real launcher in a subprocess with a claude.cmd stand-in that writes the targets and response.'''
    root = tmp_path / 'DemoProj'
    app = write(root / 'src' / 'app.py', ORIGINAL)
    test_file, yaml_file = root / 'tests' / 'test_app.py', root / 'config' / 'automations.yaml'
    targets = (app, test_file) + ((yaml_file,) if yaml_body is not None else ())
    writes = {str(app): CLEAN, str(test_file): TRACED_TEST, str(pad(root, 'l1_response.md')): response}
    if yaml_body is not None:
        writes[str(yaml_file)] = yaml_body
    write(pad(root, 'l1_orders.txt'), build_order(targets=targets))
    plan = tmp_path / 'plan.json'
    plan.write_text(json.dumps({'capture': str(tmp_path / 'fed.txt'), 'writes': writes}), encoding='ascii')
    agent = write(tmp_path / 'agent.py', AGENT)
    shim = write(tmp_path / 'bin' / 'claude.cmd', '@"%s" "%s" "%s"\n' % (sys.executable, agent, plan))
    posix_shim = write(tmp_path / 'bin' / 'claude', '#!/bin/sh\nexec "%s" "%s" "%s" "$@"\n' % (sys.executable, agent, plan))
    posix_shim.chmod(0o755)
    env = dict(os.environ, PATH=str(shim.parent) + os.pathsep + os.environ.get('PATH', ''),
               HIVE_TELEMETRY_DB=str(tmp_path / 'telemetry.db'), HIVE_SCRIPTS_DIR=str(SCRIPTS_DIR),
               PYTHONPATH=str(SCRIPTS_DIR))
    proc = subprocess.run([sys.executable, str(LAUNCHER), str(root)], env=env, capture_output=True, text=True,
                          timeout=300)
    return proc, root, app


def test_sc_01_contract_constants_match_across_gates():
    assert scenario_gate.REQUIRED_QUADRANTS == QUADRANTS == hive_order_gates.REQUIRED_SCENARIO_QUADRANTS
    assert scenario_gate.PLACEHOLDER_TOKENS == ('', 'tbd', 'todo', 'n/a', 'na', 'none', 'pending', '-', '...')
    assert hive_enforcer.scenario_matrix_violation is hive_order_gates.scenario_matrix_violation
    assert '<scenario_matrix>' not in hive_order_gates.VARIANT_D_ELEMENTS


def test_sc_01_valid_matrix_passes_enforcer_and_check_order(tmp_path):
    assert write_order(build_order()) is None
    assert hive_order_gates.has_scenario_matrix(build_order())
    proc = cli('check-order', write(tmp_path / 'l1_orders.txt', build_order()), '--json')
    assert proc.returncode == 0, proc.stdout + proc.stderr
    report = json.loads(proc.stdout)
    assert (report['verdict'], report['score'], report['violations']) == ('PASS', 1.0, [])


@pytest.mark.parametrize('response', [
    PASS_RESPONSE, ''.join('| %s | %s | PASS |\n' % (sid, quadrant) for sid, quadrant, _ in SCENARIOS),
    ''.join('- %s [PASS] verified\n' % sid for sid, _, _ in SCENARIOS), PASS_RESPONSE.lower()])
def test_sc_01_verify_trace_passes_with_full_traceability(tmp_path, response):
    root, orders = traced_workspace(tmp_path, response=response)
    report = scenario_gate.verify_traceability(str(root), orders)
    assert (report['verdict'], report['violations']) == ('PASS', [])
    proc = cli('verify-trace', root, '--json')
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert json.loads(proc.stdout)['scenarios'] == [sid for sid, _, _ in SCENARIOS]


@pytest.mark.parametrize('name, body', PASSING_YAML, ids=[name for name, _ in PASSING_YAML])
def test_sc_01_sc_02_guarded_non_custom_and_physical_yaml_pass(tmp_path, name, body):
    proc, report = lint(write(tmp_path / name, body))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (report['verdict'], report['violations'], report['results'][0]['violations']) == ('PASS', [], [])


def test_sc_01_stop_hook_allows_traced_completion(hooks, tmp_path):
    root, orders = traced_workspace(tmp_path, yaml_body=GUARDED)
    assert hooks[1].verify_targets(str(root), orders, response_text=PASS_RESPONSE) == []
    assert stop_run(hooks[0], root) == (0, '')


def test_sc_01_launcher_commits_traced_run(tmp_path):
    proc, root, app = launch_workspace(tmp_path, PASS_RESPONSE, GUARDED)
    assert proc.returncode == 0, proc.stderr
    assert 'POST-VERIFY REJECTION' not in proc.stderr
    assert app.read_text(encoding='ascii') == CLEAN
    assert not pad(root, 'last_failure.posix').exists()


def test_sc_02_non_order_markdown_is_outside_the_gate(tmp_path):
    notes = tmp_path / 'notes.md'
    assert hive_enforcer.order_violation(str(notes).replace('\\', '/').lower(), 'Plain design notes.\n') is None
    result = hive_enforcer.check_file_write('write_to_file', str(notes), {'CodeContent': 'Plain design notes.\n'})
    assert result is None or 'SCENARIO MATRIX' not in result['reason']


def test_sc_02_legacy_order_without_matrix_has_no_trace_findings(hooks, tmp_path):
    root = tmp_path / 'Legacy'
    target = write(root / 'src' / 'app.py', CLEAN)
    orders = '<task>\nEXECUTE: audit fixture.\nTARGETS:\n- ' + str(target) + '\n</task>\n'
    write(pad(root, 'l1_orders.txt'), orders)
    stop, post_verify = hooks
    assert post_verify.verify_targets(str(root), orders) == []
    assert post_verify.verify_targets(str(root), orders, response_text='') == []
    assert scenario_gate.verify_traceability(str(root), orders, response_text='')['violations'] == []
    assert stop.evaluate({'cwd': str(root)}, {'HIVE_L1_ACTIVE': '1', 'HIVE_ACTIVE_WORKSPACE': str(root)}) == []


def test_sc_02_live_home_assistant_files_pass():
    proc = cli('lint-automations', LIVE_AUTOMATIONS, LIVE_INFRASTRUCTURE, '--json')
    assert proc.returncode == 0, proc.stdout + proc.stderr
    report = json.loads(proc.stdout)
    assert (report['verdict'], len(report['results']), report['violations']) == ('PASS', 2, [])


def test_sc_02_directory_scan_collects_nested_yaml_only(tmp_path):
    write(tmp_path / 'pkg' / 'a.yaml', GUARDED)
    write(tmp_path / 'b.yml', REMOTE)
    write(tmp_path / 'c.txt', UNGUARDED_MISSING)
    report = scenario_gate.scan_automation_paths([str(tmp_path)])
    assert report['verdict'] == 'PASS' and len(report['results']) == 2


@pytest.mark.parametrize('content, fragment, rule', DENIALS, ids=DENIAL_IDS)
def test_sc_03_invalid_matrix_is_denied_by_enforcer_and_check_order(tmp_path, content, fragment, rule):
    result = write_order(content)
    assert result is not None and result['decision'] == 'deny'
    assert 'SCENARIO MATRIX VIOLATION (Rule 3.8)' in result['reason'] and fragment in result['reason']
    proc = cli('check-order', write(tmp_path / 'l1_orders.txt', content), '--json')
    assert proc.returncode == 1, proc.stdout + proc.stderr
    report = json.loads(proc.stdout)
    assert report['verdict'] == 'FAIL' and [item['rule'] for item in report['violations']] == [rule]
    assert '[SCENARIO_GATE] ' + rule + ':' in report['violations'][0]['posix']


def test_sc_03_edit_removing_matrix_is_denied(tmp_path):
    target = write(tmp_path / '.scratchpad' / 'l1_orders.txt', build_order())

    def edit(old, new):
        chunk = {'TargetContent': old, 'ReplacementContent': new}
        return hive_enforcer.check_file_write('replace_file_content', str(target), {'ReplacementChunks': [chunk]})
    result = edit(matrix(), '')
    assert result is not None and result['decision'] == 'deny' and 'SCENARIO MATRIX VIOLATION' in result['reason']
    assert edit('NO_CHATTER', 'NO_CHATTER and ASCII') is None


@pytest.mark.parametrize('response, rule, sid', [
    (NO_SC04_RESPONSE, 'missing_response_trace', 'SC-04'),
    (PASS_RESPONSE.replace('SC-02: PASS', 'SC-02: SKIPPED'), 'unpassed_response_trace', 'SC-02'),
    (PASS_RESPONSE.replace('SC-02: PASS', 'SC-02: FAIL'), 'unpassed_response_trace', 'SC-02'),
    (PASS_RESPONSE.replace('SC-03: PASS', 'SC-03 [PENDING]'), 'unpassed_response_trace', 'SC-03'),
    (PASS_RESPONSE.replace('SC-03: PASS', '| SC-03 | UNTESTED |'), 'unpassed_response_trace', 'SC-03'),
    (PASS_RESPONSE.replace('SC-01: PASS', 'SC-01: TODO'), 'unpassed_response_trace', 'SC-01'),
    (PASS_RESPONSE.replace('SC-01: PASS', 'SC-01 covered'), 'missing_response_trace', 'SC-01')])
def test_sc_03_response_trace_rejects_unpassed_scenarios(tmp_path, response, rule, sid):
    root, orders = traced_workspace(tmp_path, response=response)
    report = scenario_gate.verify_traceability(str(root), orders)
    assert report['verdict'] == 'FAIL'
    assert [(item['rule'], item['message'].split()[0]) for item in report['violations']] == [(rule, sid)]
    assert report['violations'][0]['posix'].startswith(str(pad(root, 'l1_response.md')) + ':')
    proc = cli('verify-trace', root)
    assert proc.returncode == 1 and '[SCENARIO_GATE] ' + rule + ': ' + sid in proc.stdout


def test_sc_03_missing_test_trace_is_rejected(tmp_path):
    body = 'def test_only():\n    assert len(' + repr('SC-01 sc_02 Sc-03') + ') > 0\n'
    root, orders = traced_workspace(tmp_path, test_body=body)
    violations = scenario_gate.verify_traceability(str(root), orders)['violations']
    assert [(item['rule'], item['message'].split()[0]) for item in violations] == [('missing_test_trace', 'SC-04')]
    assert violations[0]['file'] == str(root / 'tests' / 'test_feature.py')


@pytest.mark.parametrize('name', ['test_x.py', 'x_test.py', 'x.test.js', 'x.test.mjs', 'x.test.cjs', 'x.test.ts',
                                  'x.test.tsx', 'x.spec.js', 'x.spec.ts', 'x.spec.tsx'])
def test_sc_03_every_test_naming_convention_is_traced(name):
    assert scenario_gate.is_test_file('C:\\proj\\' + name) and not scenario_gate.is_test_file('C:\\proj\\x.py')


@pytest.mark.parametrize('body, rule, line', [
    (GUARDED + automation(), 'unguarded_state_mutation', GUARDED_LINES + 1),
    (GUARDED + UNGUARDED_MISSING, 'unguarded_state_mutation', GUARDED_LINES + 1),
    (GUARDED + automation(GUARD, "- alias: TV off lights\n  mode: single\n"), 'missing_automation_id',
     GUARDED_LINES + 1),
    (GUARDED + automation(GUARD, "- id: '201'\n  alias: TV off lights\n"), 'missing_automation_mode',
     GUARDED_LINES + 1),
    (GUARDED + automation(GUARD, "- id: '202'\n  mode: sometimes\n"), 'missing_automation_mode', GUARDED_LINES + 1),
    (PACKAGE, 'unguarded_state_mutation', 2),
    ('# scenario-gate-allow-unguarded:\n' + UNGUARDED_MISSING, 'unguarded_state_mutation', 2)])
def test_sc_03_unguarded_yaml_is_rejected(tmp_path, body, rule, line):
    path = write(tmp_path / 'automations.yaml', body)
    proc, report = lint(path)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert [(item['rule'], item['line']) for item in report['violations']] == [(rule, line)]
    assert report['violations'][0]['posix'].startswith('%s:%d:1: [SCENARIO_GATE] %s: ' % (path, line, rule))


@pytest.mark.parametrize('args', [(), ('--json',), ('check-order',), ('bogus', 'x'), ('lint-automations',),
                                  ('check-order', 'a', 'b'), ('verify-trace', 'a', 'b')])
def test_sc_04_usage_errors_exit_two(args):
    proc = cli(*args)
    assert proc.returncode == 2 and proc.stdout == ''
    assert proc.stderr.startswith('scenario_gate.py:1:1: [ERROR] usage:') and 'Traceback' not in proc.stderr


@pytest.mark.parametrize('command', ['check-order', 'verify-trace', 'lint-automations'])
def test_sc_04_missing_or_unreadable_paths_exit_two(tmp_path, command):
    missing = tmp_path / 'absent' / 'target.yaml'
    proc = cli(command, missing, '--json')
    assert proc.returncode == 2 and proc.stdout == '' and 'Traceback' not in proc.stderr
    assert proc.stderr.startswith(str(missing) + ':1:1: [ERROR] cannot read target:')
    unreadable = cli(command, tmp_path) if command != 'lint-automations' else proc
    assert unreadable.returncode == 2 and '[ERROR] cannot read target:' in unreadable.stderr


def test_sc_04_stop_hook_blocks_missing_trace_and_unguarded_yaml(hooks, tmp_path):
    root, _ = traced_workspace(tmp_path, response=NO_SC04_RESPONSE, yaml_body=UNGUARDED_MISSING)
    code, err = stop_run(hooks[0], root)
    assert code == 2 and 'missing_response_trace: SC-04' in err and 'unguarded_state_mutation' in err


def test_sc_04_stop_hook_falls_back_to_last_assistant_message(hooks, tmp_path):
    root, _ = traced_workspace(tmp_path, response=None)
    assert stop_run(hooks[0], root, {'last_assistant_message': PASS_RESPONSE}) == (0, '')
    code, err = stop_run(hooks[0], root, {'last_assistant_message': NO_SC04_RESPONSE})
    assert code == 2 and 'missing_response_trace: SC-04' in err


def test_sc_04_stop_hook_supports_two_argument_verifier(hooks, tmp_path, monkeypatch):
    calls = []

    def verify_targets(workspace, orders_text):
        calls.append(workspace)
        return []
    monkeypatch.setattr(hooks[1], 'verify_targets', verify_targets)
    root, _ = traced_workspace(tmp_path, response=NO_SC04_RESPONSE)
    assert stop_run(hooks[0], root) == (0, '') and calls == [str(root)]


@pytest.mark.parametrize('response, yaml_body, rule', [
    (NO_SC04_RESPONSE, None, 'missing_response_trace: SC-04'),
    (PASS_RESPONSE, UNGUARDED_MISSING, 'unguarded_state_mutation')])
def test_sc_04_launcher_rolls_back_untraced_or_unguarded_run(tmp_path, response, yaml_body, rule):
    proc, root, app = launch_workspace(tmp_path, response, yaml_body)
    assert proc.returncode == 1, proc.stderr
    assert 'POST-VERIFY REJECTION: Target verification failed; workspace rolled back.' in proc.stderr
    assert app.read_text(encoding='ascii') == ORIGINAL
    assert not (root / 'config' / 'automations.yaml').exists()
    assert rule in pad(root, 'last_failure.posix').read_text(encoding='ascii')


def test_sc_04_scenario_gate_has_single_canonical_copy():
    '''SC-04: scenario_gate.py lives only in the Hive scripts folder as pure ASCII LF under 500 lines.'''
    raw = GATE.read_bytes()
    assert not STRAY.exists() and len(raw.splitlines()) < 500 and b'\r' not in raw and max(raw) < 128


def utf16_response(text, bom):
    return bom + text.encode('utf-16-le' if bom == b'\xff\xfe' else 'utf-16-be')


def raw_workspace(tmp_path, raw):
    root, orders = traced_workspace(tmp_path, response=None)
    pad(root, 'l1_response.md').write_bytes(raw)
    return root, orders


@pytest.mark.parametrize('bom', [b'\xff\xfe', b'\xfe\xff'], ids=['utf16-le', 'utf16-be'])
def test_sc_01_utf16_bom_response_passes_traceability(tmp_path, bom):
    root, orders = raw_workspace(tmp_path, utf16_response(PASS_RESPONSE, bom))
    report = scenario_gate.verify_traceability(str(root), orders)
    assert (report['verdict'], report['violations']) == ('PASS', [])
    assert cli('verify-trace', root).returncode == 0


def test_sc_02_utf8_sig_decodes_and_optional_missing_is_empty(tmp_path):
    target = tmp_path / 'bom.md'
    target.write_bytes(b'\xef\xbb\xbf' + PASS_RESPONSE.encode('ascii'))
    assert scenario_gate.read_text(str(target)) == PASS_RESPONSE
    assert scenario_gate.read_text(str(tmp_path / 'absent.md'), optional=True) == ''


@pytest.mark.parametrize('response, rule, sid', [
    (NO_SC04_RESPONSE, 'missing_response_trace', 'SC-04'),
    (PASS_RESPONSE.replace('SC-02: PASS', 'SC-02: FAIL'), 'unpassed_response_trace', 'SC-02')])
def test_sc_03_utf16_response_rejects_missing_or_failed_scenario(tmp_path, response, rule, sid):
    root, orders = raw_workspace(tmp_path, utf16_response(response, b'\xff\xfe'))
    report = scenario_gate.verify_traceability(str(root), orders)
    assert [(item['rule'], item['message'].split()[0]) for item in report['violations']] == [(rule, sid)]


def test_sc_03_post_verify_fails_closed_when_scenario_gate_raises(hooks, tmp_path):
    root, orders = traced_workspace(tmp_path)
    broken = type('Broken', (), {})()
    records = hooks[1].verify_targets(str(root), orders, loader=lambda name, *args: broken)
    failures = [item for item in records if item['error_type'] == 'PostVerifyError'
                and item['file'] == str(pad(root, 'l1_response.md'))]
    assert failures and 'AttributeError' in failures[0]['message']


def test_sc_04_read_text_raises_oserror_when_not_optional(tmp_path):
    with pytest.raises(OSError):
        scenario_gate.read_text(str(tmp_path / 'absent.md'))
