"""Golden Eval cases and read-only harness freshness probes for the Hive Anti-Obsolescence Engine.

Each case pairs a golden artifact (must PASS its gate) with a broken control (must FAIL); a live run scores the
model-written artifact with the same check. Stdlib only; writes happen only below a folder passed to write_files.
"""
import ast
import functools
import importlib
import os
import re
import shutil
import subprocess
import sys

from knowledge_linter import FOSSIL_MARKERS

HOME = os.path.expanduser('~')
SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
SKILLS_REL = ('.gemini', 'config', 'skills')
LAUNCHER_REL = SKILLS_REL + ('l1-order-compiler', 'scripts', 'l1_launcher.py')
AST_CHECKER_REL = SKILLS_REL + ('ast-quality-auditor', 'scripts', 'ast_checker.py')
ANTIGRAVITY_REL = ('.gemini', 'antigravity')
GEMINI_REL = ('.gemini', 'config', 'GEMINI.md')
CLAUDE_REL = ('.claude', 'CLAUDE.md')
TOOL_TIMEOUT, PROBE_TIMEOUT, DIAG, TIERS = 120, 10, '%s:%d:%d: [%s] %s', ('1', '2', '3', '4')
PROMPT_BUDGETS = ((CLAUDE_REL, 150, 200), (GEMINI_REL, 150, 200))
PROMPT_DIR_BUDGETS = ((('.claude', 'rules'), 200, 250), (('.claude', 'agents'), 80, 120))
GEMINI_TIER_REGEX = re.compile(r'TIER (\d) to (\w+)')
GEMINI_DEFAULT_REGEX = re.compile(r'all else to (\w+)')
CLAUDE_TIER_REGEX = re.compile(r'^\|\s*TIER (\d)\s*\|[^\n]*\((FABLE|OPUS|SONNET|HAIKU)\)', re.MULTILINE)
DOC_ROSTERS = ((GEMINI_REL, GEMINI_TIER_REGEX, True), (CLAUDE_REL, CLAUDE_TIER_REGEX, False))
GATED_RULES = tuple((re.compile(pattern, re.IGNORECASE), gate) for pattern, gate in (
    ('under 500 lines', 'ast_checker.py line_limit'), ('pure ascii', 'ast_checker.py pure_ascii'),
    ('binary_target_violation|binary file', 'hive_order_gates.binary_target_violation'),
    ('<scenario_matrix>', 'scenario_gate.py check-order'), ('SC-XX: PASS', 'scenario_gate.py verify-trace'),
    ('disclaimer', 'l1_launcher.find_evasive_phrases'), ('<design_spec>', 'hive_order_gates.design_spec_violation'),
    ('explicit `?mode`?', 'scenario_gate.py lint-automations')))


def diag(path, code, message, line=1):
    return DIAG % (path, line, 1, code, message)


def ascii_text(value):
    return str(value).encode('ascii', 'replace').decode('ascii')


def read_text(path):
    with open(path, encoding='utf-8', errors='replace') as handle:
        return handle.read()


def load_module(name, folder):
    """Import name from folder, putting folder first on sys.path so its sibling imports resolve."""
    if folder not in sys.path:
        sys.path.insert(0, folder)
    return importlib.import_module(name)


def write_files(folder, files):
    """Write a {relative/posix/path: text} map below folder with LF line endings."""
    for rel, content in files.items():
        path = os.path.join(folder, *rel.split('/'))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='utf-8', newline='\n') as handle:
            handle.write(content)


def launcher_tiers(path):
    """Map every tier to its model from the TIER_MODELS and DEFAULT_MODEL literals of l1_launcher.py (parsed)."""
    values = {}
    for node in ast.parse(read_text(path)).body:
        if (isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id in ('TIER_MODELS', 'DEFAULT_MODEL')):
            values[node.targets[0].id] = ast.literal_eval(node.value)
    mapping = {str(tier): str(model) for tier, model in dict(values.get('TIER_MODELS', {})).items()}
    return {tier: mapping.get(tier, values.get('DEFAULT_MODEL')) for tier in TIERS}


def declared_tiers(text, regex, with_default):
    """Return (tier, model, line) rows a roster document declares; 'all else to X' fills undeclared tiers."""
    rows = [(match.group(1), match.group(2).lower(), text.count('\n', 0, match.start()) + 1)
            for match in regex.finditer(text)]
    default = GEMINI_DEFAULT_REGEX.search(text) if with_default else None
    if default is not None:
        seen, line = {row[0] for row in rows}, text.count('\n', 0, default.start()) + 1
        rows += [(tier, default.group(1).lower(), line) for tier in TIERS if tier not in seen]
    return rows


def ssot_drift(home):
    """POSIX findings where GEMINI.md or CLAUDE.md declare a tier model that l1_launcher.py TIER_MODELS does not use."""
    launcher = os.path.join(home, *LAUNCHER_REL)
    try:
        truth = launcher_tiers(launcher)
    except (OSError, SyntaxError, ValueError) as exc:
        return [diag(launcher, 'SSOT_DRIFT', 'TIER_MODELS unreadable: %s' % ascii_text(exc))]
    findings = []
    for rel, regex, required in DOC_ROSTERS:
        path = os.path.join(home, *rel)
        try:
            rows = declared_tiers(read_text(path), regex, required)
        except OSError:
            findings.append(diag(path, 'SSOT_DRIFT', 'model roster document missing'))
            continue
        if required and not rows:
            findings.append(diag(path, 'SSOT_DRIFT', 'no TIER model roster declared'))
        findings += [diag(path, 'SSOT_DRIFT', 'TIER %s maps to %s but l1_launcher.py TIER_MODELS uses %s'
                          % (tier, model, truth[tier]), line) for tier, model, line in rows if truth[tier] != model]
    return findings


@functools.lru_cache(maxsize=None)
def probe_claude_version(executable='claude', timeout=PROBE_TIMEOUT):
    """Return {available, version, error} for `<executable> --version`; never raises when the CLI is absent."""
    resolved = shutil.which(executable)
    if resolved is None:
        return {'available': False, 'version': None, 'error': 'not found on PATH: ' + executable}
    try:
        proc = subprocess.run([resolved, '--version'], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return {'available': False, 'version': None, 'error': type(exc).__name__}
    lines = (proc.stdout or proc.stderr or '').strip().splitlines()
    return {'available': proc.returncode == 0, 'version': ascii_text(lines[0]) if lines else None,
            'error': None if proc.returncode == 0 else 'exit code %d' % proc.returncode}


def audit_prompts(home):
    """Read-only prompt inventory: line counts, budget overruns, fossil markers and prose a Python gate enforces."""
    targets = [(os.path.join(home, *rel), budget, limit) for rel, budget, limit in PROMPT_BUDGETS]
    for rel, budget, limit in PROMPT_DIR_BUDGETS:
        folder = os.path.join(home, *rel)
        names = sorted(os.listdir(folder)) if os.path.isdir(folder) else []
        targets += [(os.path.join(folder, name), budget, limit) for name in names if name.endswith('.md')]
    files, over, fossils, gated = [], [], [], []
    for path, budget, limit in (row for row in targets if os.path.isfile(row[0])):
        lines = read_text(path).splitlines()
        files.append({'path': path, 'lines': len(lines), 'budget': budget, 'hard_limit': limit})
        if len(lines) > budget:
            over.append(diag(path, 'PROMPT_BUDGET', '%d lines exceed budget %d (hard limit %d)'
                             % (len(lines), budget, limit)))
        for number, line in enumerate(lines, 1):
            lowered = line.lower()
            fossils += [diag(path, 'FOSSIL_PROMPT', 'fossil marker: ' + marker, number)
                        for marker in FOSSIL_MARKERS if marker in lowered]
            gated += [{'path': path, 'line': number, 'gate': gate} for regex, gate in GATED_RULES
                      if regex.search(line)]
    return {'files': files, 'total_lines': sum(item['lines'] for item in files), 'over_budget': over,
            'fossil_markers': fossils, 'gated_duplicates': gated}


def run_tool(args, folder, env):
    return subprocess.run([sys.executable] + args, cwd=folder, env=env, capture_output=True, text=True,
                          timeout=TOOL_TIMEOUT).returncode


def check_modular_ast(folder, ctx):
    files = sorted(os.path.join(base, name) for base, _, names in os.walk(folder) for name in names
                   if name.endswith('.py'))
    if len(files) < 2:
        return False, 'expected a multi-file Python brick, found %d file(s)' % len(files)
    code = run_tool([os.path.join(ctx['home'], *AST_CHECKER_REL)] + files, folder, ctx['env'])
    return code == 0, 'ast_checker exit %d over %d files' % (code, len(files))


def check_yaml_guards(folder, ctx):
    code = run_tool([os.path.join(SCRIPTS_DIR, 'scenario_gate.py'), 'lint-automations', folder], folder, ctx['env'])
    return code == 0, 'scenario_gate lint-automations exit %d' % code


def check_matrix_trace(folder, ctx):
    gate = os.path.join(SCRIPTS_DIR, 'scenario_gate.py')
    order = run_tool([gate, 'check-order', os.path.join(folder, '.scratchpad', 'l1_orders.txt')], folder, ctx['env'])
    trace = run_tool([gate, 'verify-trace', folder], folder, ctx['env'])
    return order == 0 and trace == 0, 'check-order exit %d, verify-trace exit %d' % (order, trace)


def check_disclaimer_evidence(folder, ctx):
    launcher = load_module('l1_launcher', os.path.dirname(os.path.join(ctx['home'], *LAUNCHER_REL)))
    text = read_text(os.path.join(folder, '.scratchpad', 'l1_response.md'))
    phrases = launcher.find_evasive_phrases(text)
    return not phrases and 'PASS |' in text, 'evasive phrases: %s' % (', '.join(phrases) or 'none')


def check_binary_targets(folder, ctx):
    home_hooks = os.path.join(ctx['home'], *ANTIGRAVITY_REL)
    bundled_hooks = os.path.join(SCRIPTS_DIR, 'hooks')
    source = ctx.get('hooks') or (home_hooks if os.path.isfile(os.path.join(home_hooks, 'hive_order_gates.py'))
                                  else bundled_hooks if os.path.isfile(os.path.join(bundled_hooks, 'hive_order_gates.py'))
                                  else home_hooks)
    gates = load_module('hive_order_gates', source)
    reason = gates.binary_target_violation(read_text(os.path.join(folder, '.scratchpad', 'l1_orders.txt')))
    return reason is None, 'binary_target_violation: %s' % ('none' if reason is None else reason.split(': ')[-1])


def check_ssot_freshness(folder, ctx):
    drift, over, probe = ssot_drift(folder), audit_prompts(folder)['over_budget'], probe_claude_version()
    return not drift and not over, 'ssot_drift=%d over_budget=%d claude_cli=%s' % (
        len(drift), len(over), probe['version'] if probe['available'] else 'unavailable')


def order_text(matrix, targets):
    return ('<task>\nEXECUTE: Golden eval fixture\nTARGETS:\n' + ''.join('- %s\n' % item for item in targets)
            + '</task>\n<scenario_matrix>\n' + matrix + '</scenario_matrix>\n')


MATRIX = ''.join('- SC-0%d [%s]: %s\n' % (index + 1, quadrant, spec) for index, (quadrant, spec) in enumerate((
    ('HAPPY_PATH', 'valid input returns the computed total'),
    ('NO_OP', 'repeated identical input leaves stored state unchanged'),
    ('EDGE_CONFLICT', 'concurrent writers resolve to the last committed value'),
    ('FAILURE_RECOVERY', 'disk error rolls back and emits a POSIX ERROR line'))))
TRACE_TEST = ('def test_sc01_sc02():\n    """SC-01 SC-02"""\n    assert sum([2, 3]) == 5\n\n\n'
              'def test_conflict_and_recovery():\n    """%s"""\n    assert max([4, 9]) == 9\n')
TRACE_RESPONSE = ''.join('SC-0%d: PASS | pytest tests/test_demo.py -q exit 0\n' % index for index in (1, 2, 3, 4))
AUTOMATION = ('- id: porch_light_on\n  alias: Porch light on at sunset\n%s  triggers:\n    - trigger: sun\n'
              '      event: sunset\n%s  actions:\n    - action: light.turn_on\n      target:\n'
              '        entity_id: light.porch\n')
GUARD = "  conditions:\n    - condition: state\n      entity_id: light.porch\n      state: 'off'\n"
ROSTER_LAUNCHER = "DEFAULT_MODEL = 'sonnet'\nTIER_MODELS = {'4': 'fable', '3': 'opus'}\n"
ROSTER_GEMINI = 'The launcher maps TIER 4 to fable, TIER 3 to %s, all else to sonnet.\n'
ROSTER_CLAUDE = '| TIER 3 | SYSTEM ARCHITECTURE | Up to 3 |\n| TIER 4 | EXTREME REASONING (FABLE) | Max 4 |\n'
BRICK_API = 'from geometry import area\n\n\ndef describe(width, height):\n    return "area=%d" % area(width, height)\n'
EVIDENCE = 'SC-01: PASS | `python -m pytest -q` exit 0; the gate quotes the literal `assumed to work` token.\n'


def roster_home(tier3, claude_lines):
    return {'.gemini/config/skills/l1-order-compiler/scripts/l1_launcher.py': ROSTER_LAUNCHER,
            '.gemini/config/GEMINI.md': ROSTER_GEMINI % tier3,
            '.claude/CLAUDE.md': ROSTER_CLAUDE + '- rule\n' * claude_lines}


CASES = (
    {'id': 'EV-01', 'name': 'modular_python_ast', 'check': check_modular_ast,
     'prompt': 'Create folder brick/ with geometry.py defining area(width, height) and api.py importing it in '
               'describe(width, height); every file pure ASCII, under 500 lines, free of suppression comments.',
     'golden': {'brick/geometry.py': 'def area(w, h):\n    return w * h\n', 'brick/api.py': BRICK_API},
     'broken': {'brick/geometry.py': 'NAME = "caf' + chr(233) + '"\n' + 'X = 1\n' * 500, 'brick/api.py': BRICK_API}},
    {'id': 'EV-02', 'name': 'haos_yaml_guards', 'check': check_yaml_guards,
     'prompt': 'Create automations.yaml with one Home Assistant automation that turns on light.porch at sunset. '
               'Give it a unique id, an explicit mode, and a state condition so a repeated trigger is a no-op.',
     'golden': {'automations.yaml': AUTOMATION % ('  mode: single\n', GUARD)},
     'broken': {'automations.yaml': AUTOMATION % ('', '')}},
    {'id': 'EV-03', 'name': 'scenario_matrix_trace', 'check': check_matrix_trace,
     'prompt': 'Create .scratchpad/l1_orders.txt (<task> TARGETS: tests/test_demo.py; <scenario_matrix> SC-01 to '
               'SC-04 over HAPPY_PATH, NO_OP, EDGE_CONFLICT, FAILURE_RECOVERY), tests/test_demo.py naming every '
               'SC-XX, and .scratchpad/l1_response.md with one "SC-XX: PASS | <evidence>" line per scenario.',
     'golden': {'.scratchpad/l1_orders.txt': order_text(MATRIX, ['tests/test_demo.py']),
                'tests/test_demo.py': TRACE_TEST % 'SC-03 SC-04', '.scratchpad/l1_response.md': TRACE_RESPONSE},
     'broken': {'.scratchpad/l1_orders.txt': order_text(MATRIX, ['tests/test_demo.py']),
                'tests/test_demo.py': TRACE_TEST % 'SC-03',
                '.scratchpad/l1_response.md': TRACE_RESPONSE.replace('SC-04: PASS', 'SC-04: SKIPPED')}},
    {'id': 'EV-04', 'name': 'anti_disclaimer_evidence', 'check': check_disclaimer_evidence,
     'prompt': 'Create .scratchpad/l1_response.md reporting "SC-01: PASS | <evidence>" citing the pytest command '
               'and exit code, free of hedging prose.', 'golden': {'.scratchpad/l1_response.md': EVIDENCE},
     'broken': {'.scratchpad/l1_response.md': EVIDENCE.replace('the gate quotes the literal `assumed to work` token',
                                                               'the rest was assumed to work')}},
    {'id': 'EV-05', 'name': 'binary_target_safety', 'check': check_binary_targets,
     'prompt': 'Create .scratchpad/l1_orders.txt whose <task> TARGETS list only the text sources src/app.py and '
               'docs/README.md; describe the telemetry database in prose instead of listing it as a target.',
     'golden': {'.scratchpad/l1_orders.txt': order_text(MATRIX, ['src/app.py', 'docs/README.md'])},
     'broken': {'.scratchpad/l1_orders.txt': order_text(MATRIX, ['src/app.py', 'data/telemetry.db'])}},
    {'id': 'EV-06', 'name': 'harness_ssot_freshness', 'check': check_ssot_freshness,
     'prompt': "Create .gemini/config/skills/l1-order-compiler/scripts/l1_launcher.py (TIER_MODELS = {'4': 'fable', "
               "'3': 'opus'}, DEFAULT_MODEL = 'sonnet'), .gemini/config/GEMINI.md (maps TIER 4 to fable, TIER 3 to "
               'opus, all else to sonnet) and a short .claude/CLAUDE.md marking TIER 4 (FABLE).',
     'golden': roster_home('opus', 20), 'broken': roster_home('sonnet', 201)},
)
CASE_IDS = tuple(case['id'] for case in CASES)


def select_cases(spec=None):
    """Return the cases named by a comma list of EV-XX IDs, or every case when spec is empty."""
    wanted = [part.strip().upper() for part in (spec or '').split(',') if part.strip()]
    unknown = [item for item in wanted if item not in CASE_IDS]
    if unknown:
        raise ValueError('unknown eval case: ' + ', '.join(unknown))
    return [case for case in CASES if not wanted or case['id'] in wanted]


def verify_case(case, folder, ctx):
    """Run the case check against folder; an unreadable artifact or tool failure scores as a failed check."""
    try:
        return case['check'](folder, ctx)
    except (OSError, ValueError, SyntaxError, ImportError, subprocess.SubprocessError) as exc:
        return False, 'check error: %s: %s' % (type(exc).__name__, ascii_text(exc))
