"""Scenario gate: <scenario_matrix> order checks, SC-XX traceability, and stateful automation guard lint.

Stdlib only; the single canonical copy lives in the Hive scripts folder.
Targeted Python tests are parsed with ast: each SC-XX must be attached to a test function that verifies something.
Findings use PATH:LINE:COL: [SCENARIO_GATE] <rule>: <msg>; usage errors use PATH:LINE:COL: [ERROR] <msg>.
"""
import ast
import codecs
import errno
import json
import os
import re
import sys

REQUIRED_QUADRANTS = ('HAPPY_PATH', 'NO_OP', 'EDGE_CONFLICT', 'FAILURE_RECOVERY')
PLACEHOLDER_TOKENS = ('', 'tbd', 'todo', 'n/a', 'na', 'none', 'pending', '-', '...')
MIN_SPEC_WORDS = 3
TAG = '[SCENARIO_GATE]'
EXIT_PASS, EXIT_FAIL, EXIT_USAGE = 0, 1, 2
PROGRAM = 'scenario_gate.py'
USAGE = 'usage: scenario_gate.py check-order <path> | verify-trace <workspace> | lint-automations <path> [...] [--json]'
SCRATCHPAD, ORDERS_NAME, RESPONSE_NAME = '.scratchpad', 'l1_orders.txt', 'l1_response.md'

MATRIX_REGEX = re.compile(r'<scenario_matrix>(.*?)</scenario_matrix>', re.IGNORECASE | re.DOTALL)
SCENARIO_LINE_REGEX = re.compile(r'^\s*[-*]\s*SC-(\d+)\s*(?:\[([^\]]*)\])?\s*:(.*)$', re.IGNORECASE)
WORD_REGEX = re.compile(r'[A-Za-z0-9]+')
ID_REGEX = re.compile(r'(?<![A-Za-z0-9])SC[-_](\d+)', re.IGNORECASE)
VERDICT_REGEX = re.compile(r'\b(PASS(?:ED)?|FAIL(?:ED)?|SKIP(?:PED)?|PENDING|TODO|UNTESTED)\b', re.IGNORECASE)
TASK_BLOCK_REGEX = re.compile(r'<task>(.*?)</task>', re.DOTALL)
TARGETS_LABEL_REGEX = re.compile(r'^\s*TARGETS\s*:')
TARGET_ITEM_REGEX = re.compile(r'^\s*(?:-\s+)?((?:[A-Za-z]:)?[\w.\-\\/]*\.\w+)(?:\s+\([^)]*\))?\s*$')
TEST_PREFIX = 'test_'
TEST_SUFFIXES = ('_test.py', '.test.js', '.test.mjs', '.test.cjs', '.test.ts', '.test.tsx', '.spec.js', '.spec.ts',
                 '.spec.tsx')
PY_SUFFIX = '.py'
LOOSE_ID_REGEX = re.compile(r'(?<![A-Za-z0-9])SC[-_]?(\d+)', re.IGNORECASE)
FUNCTION_NODES, ATTACHED_PREFIXES = (ast.FunctionDef, ast.AsyncFunctionDef), ('#', '@')
CHECK_NAMES, CHECK_PREFIXES = ('raises', 'warns', 'approx', 'fail'), ('assert', 'check', 'verify')

YAML_SUFFIXES = ('.yaml', '.yml')
SKIP_DIRS = ('node_modules', '__pycache__')
KEY_REGEX = re.compile(r'^([A-Za-z_][\w-]*)\s*:(?:\s+(.*?))?\s*$')
SECTION_REGEX = re.compile(r'^\s*automation(?:\s+[\w-]+)?\s*:\s*$')
SERVICE_REGEX = re.compile(r'^\s*(?:-\s+)?(?:service|action)\s*:\s*[\'"]?([a-z_]+\.[a-z_]+)', re.IGNORECASE)
GUARD_REGEX = re.compile(r'^\s*(?:-\s+)?(?:condition|if|choose)\s*:', re.IGNORECASE)
TRIGGER_FIELD_REGEX = re.compile(r'^\s*(?:-\s+)?(platform|trigger|type)\s*:\s*[\'"]?([\w.-]+)', re.IGNORECASE)
ALLOW_REGEX = re.compile(r'#\s*scenario-gate-allow-unguarded:\s*\S', re.IGNORECASE)
MUTATING_PREFIXES = ('light.turn_on', 'light.turn_off', 'light.toggle', 'switch.turn_on', 'switch.turn_off',
                     'switch.toggle', 'climate.set_', 'climate.turn_', 'cover.', 'lock.', 'scene.turn_on',
                     'media_player.turn_', 'fan.turn_', 'input_boolean.turn_')
PHYSICAL_TOKENS = ('button', 'press', 'knob', 'remote')
VALID_MODES = ('single', 'restart', 'queued', 'parallel')
EMPTY_VALUES = ('', '[]', '{}', 'null', '~')


def violation(path, line, rule, message):
    """Returns a structured finding carrying its POSIX diagnostic line."""
    posix = '%s:%d:1: %s %s: %s' % (path, line, TAG, rule, message)
    return {'file': path, 'line': line, 'col': 1, 'rule': rule, 'message': message, 'posix': posix}


def build_report(found, **extra):
    """Returns the verdict, score and findings of one gate run."""
    score = 1.0 if not found else round(1.0 / (1 + len(found)), 3)
    return dict({'verdict': 'FAIL' if found else 'PASS', 'score': score, 'violations': found}, **extra)


def decode_bytes(raw):
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return raw.decode('utf-16', errors='replace')
    return raw.decode('utf-8-sig', errors='replace')


def read_text(path, optional=False):
    try:
        with open(path, 'rb') as handle:
            return decode_bytes(handle.read())
    except OSError:
        if optional:
            return ''
        raise


def normalize_id(digits):
    return 'SC-%02d' % int(digits)


def is_placeholder(spec):
    """Returns True when a scenario spec is a placeholder or has fewer than MIN_SPEC_WORDS words."""
    words = WORD_REGEX.findall(spec)
    return (spec.strip().lower() in PLACEHOLDER_TOKENS or len(words) < MIN_SPEC_WORDS
            or all(word.lower() in PLACEHOLDER_TOKENS for word in words))


def declared_scenarios(text):
    """Returns (id, quadrant, spec, line) for every SC-XX bullet inside the <scenario_matrix> blocks."""
    rows = []
    for match in MATRIX_REGEX.finditer(text or ''):
        base = text.count('\n', 0, match.start(1)) + 1
        for offset, line in enumerate(match.group(1).splitlines()):
            item = SCENARIO_LINE_REGEX.match(line)
            if item:
                quadrant = re.sub(r'[\s-]+', '_', (item.group(2) or '').strip().upper())
                rows.append((normalize_id(item.group(1)), quadrant, item.group(3).strip(), base + offset))
    return rows


def inspect_order(text, path=ORDERS_NAME):
    """Returns the <scenario_matrix> findings of an order: block, quadrants, unique IDs and concrete specs."""
    blocks = [match for match in MATRIX_REGEX.finditer(text or '') if match.group(1).strip()]
    if not blocks:
        return [violation(path, 1, 'missing_scenario_matrix', 'order carries no non-empty <scenario_matrix> block')]
    rows, found, seen = declared_scenarios(text), [], {}
    for sid, _, spec, line in rows:
        if sid in seen:
            found.append(violation(path, line, 'duplicate_scenario_id', '%s is declared again (first on line %d)'
                                   % (sid, seen[sid])))
        seen.setdefault(sid, line)
        if is_placeholder(spec):
            found.append(violation(path, line, 'placeholder_spec', '%s needs a concrete spec of at least %d words'
                                   % (sid, MIN_SPEC_WORDS)))
    quadrants = {row[1] for row in rows}
    block_line = text.count('\n', 0, blocks[0].start()) + 1
    return found + [violation(path, block_line, 'missing_quadrant', 'no SC-XX scenario covers ' + quadrant)
                    for quadrant in REQUIRED_QUADRANTS if quadrant not in quadrants]


def target_paths(orders_text):
    """Returns the unique paths listed under TARGETS: inside the <task> block, in order."""
    block = TASK_BLOCK_REGEX.search(orders_text or '')
    lines = block.group(1).splitlines() if block is not None else []
    start = next((index + 1 for index, line in enumerate(lines) if TARGETS_LABEL_REGEX.match(line)), len(lines))
    paths = []
    for line in lines[start:]:
        item = TARGET_ITEM_REGEX.match(line)
        if item is None:
            break
        if item.group(1) not in paths:
            paths.append(item.group(1))
    return paths


def is_test_file(path):
    name = os.path.basename(path).lower()
    return name.startswith(TEST_PREFIX) or name.endswith(TEST_SUFFIXES)


def response_violations(response, text, ids):
    """Requires a PASS verdict for every declared ID and rejects FAIL, SKIPPED, PENDING, TODO or UNTESTED."""
    verdicts = {sid: [] for sid in ids}
    for number, line in enumerate((text or '').splitlines(), 1):
        for match in ID_REGEX.finditer(line):
            sid = normalize_id(match.group(1))
            verdict = VERDICT_REGEX.search(line, match.end()) if sid in verdicts else None
            if verdict:
                verdicts[sid].append((verdict.group(1).upper(), number))
    found = []
    for sid in ids:
        failed = [entry for entry in verdicts[sid] if not entry[0].startswith('PASS')]
        if failed:
            found.append(violation(response, failed[0][1], 'unpassed_response_trace',
                                   '%s is reported as %s instead of PASS' % (sid, failed[0][0])))
        elif not verdicts[sid]:
            found.append(violation(response, 1, 'missing_response_trace', '%s has no explicit PASS verdict' % sid))
    return found


def collect_test_functions(body):
    """Yields every test* function of a module body and of the Test* classes nested in it."""
    for node in body:
        if isinstance(node, FUNCTION_NODES) and node.name.startswith('test'):
            yield node
        elif isinstance(node, ast.ClassDef) and node.name.startswith('Test'):
            yield from collect_test_functions(node.body)


def attached_start(lines, node):
    """Returns the first line of a def with its decorators and the contiguous comment or decorator lines above."""
    start = min([node.lineno] + [item.lineno for item in node.decorator_list])
    while start > 1 and lines[start - 2].strip().startswith(ATTACHED_PREFIXES):
        start -= 1
    return start


def function_ids(lines, node):
    """Returns the IDs in a test function name, its decorators, attached comments, docstring and body source."""
    text = '\n'.join([node.name] + lines[attached_start(lines, node) - 1:node.end_lineno])
    return {normalize_id(digits) for digits in LOOSE_ID_REGEX.findall(text)}


def is_constant_expr(node):
    """Returns True for a literal or a not, compare or and/or expression built only from literals."""
    if isinstance(node, ast.UnaryOp):
        return is_constant_expr(node.operand)
    if isinstance(node, ast.Compare):
        return all(is_constant_expr(item) for item in [node.left] + node.comparators)
    if isinstance(node, ast.BoolOp):
        return all(is_constant_expr(item) for item in node.values)
    return isinstance(node, ast.Constant)


def is_verification(node):
    """Returns True for a non-tautological assert or a raises, warns, approx, fail, assert*, check* or verify* call."""
    if isinstance(node, ast.Assert):
        return not is_constant_expr(node.test)
    if not isinstance(node, ast.Call):
        return False
    name = getattr(node.func, 'attr', None) or getattr(node.func, 'id', '')
    return name in CHECK_NAMES or name.startswith(CHECK_PREFIXES)


def verifies(function):
    return any(is_verification(node) for statement in function.body for node in ast.walk(statement))


def file_mentions(path, text, regex):
    """Returns {id: (path, line)} for the first textual mention of every ID in one file."""
    found = {}
    for number, line in enumerate(text.splitlines(), 1):
        for digits in regex.findall(line):
            found.setdefault(normalize_id(digits), (path, number))
    return found


def python_links(path, text):
    """Returns {id: [(path, line, function, verifies)]} of a Python test file, or None when it does not parse."""
    try:
        tree = ast.parse(text, filename=path)
    except (SyntaxError, ValueError):
        return None
    lines, links = text.splitlines(), {}
    for node in collect_test_functions(tree.body):
        for sid in function_ids(lines, node):
            links.setdefault(sid, []).append((path, node.lineno, node.name, verifies(node)))
    return links


def file_trace_links(path, text):
    """Returns (links, mentions) of one test file; non-Python or unparsable files keep the regex trace."""
    links = python_links(path, text) if path.lower().endswith(PY_SUFFIX) else None
    if links is None:
        mentions = file_mentions(path, text, ID_REGEX)
        return {sid: [place + (None, True)] for sid, place in mentions.items()}, mentions
    return links, file_mentions(path, text, LOOSE_ID_REGEX)


def collect_links(tests):
    links, mentions = {}, {}
    for path in tests:
        file_links, file_found = file_trace_links(path, read_text(path, optional=True))
        for sid, entries in file_links.items():
            links.setdefault(sid, []).extend(entries)
        for sid, place in file_found.items():
            mentions.setdefault(sid, place)
    return links, mentions


def scenario_trace_violation(sid, links, mentions, tests):
    """Returns the trivial, orphan or missing trace finding of one declared ID, or None when a test verifies it."""
    entries = links.get(sid, [])
    if any(entry[3] for entry in entries):
        return None
    if entries:
        return violation(entries[0][0], entries[0][1], 'trivial_test_assertion', '%s is traced only by test '
                         'functions without a non-trivial assertion (%s)' % (sid, ', '.join(e[2] for e in entries)))
    if sid in mentions:
        path, line = mentions[sid]
        return violation(path, line, 'orphan_scenario_id', '%s appears in %s outside every test function'
                         % (sid, os.path.basename(path)))
    return violation(tests[0], 1, 'missing_test_trace', '%s is not referenced in any targeted test file (%s)'
                     % (sid, ', '.join(os.path.basename(path) for path in tests)))


def targeted_test_violations(workspace, orders_text, ids):
    """Requires every declared ID in a verifying test function of the targeted test files, when the order has any."""
    resolved = [os.path.normpath(path if os.path.isabs(path) else os.path.join(workspace, path))
                for path in target_paths(orders_text)]
    tests = [path for path in resolved if is_test_file(path) and os.path.isfile(path)]
    if not tests:
        return []
    links, mentions = collect_links(tests)
    return [item for item in (scenario_trace_violation(sid, links, mentions, tests) for sid in ids) if item]


def verify_traceability(workspace, orders_text, response_text=None):
    """Checks 1-to-1 SC-XX traceability in l1_response.md and targeted tests; PASS when the order has no matrix."""
    ids = list(dict.fromkeys(row[0] for row in declared_scenarios(orders_text)))
    if not ids:
        return build_report([])
    response = os.path.join(workspace, SCRATCHPAD, RESPONSE_NAME)
    text = read_text(response, optional=True) if response_text is None else response_text
    found = response_violations(response, text, ids) + targeted_test_violations(workspace, orders_text, ids)
    return build_report(found, scenarios=ids)


def indent_of(line):
    return len(line) - len(line.lstrip(' '))


def is_content(line):
    stripped = line.strip()
    return bool(stripped) and not stripped.startswith('#')


def is_item(line):
    stripped = line.lstrip(' ')
    return stripped == '-' or stripped.startswith('- ')


def list_items(lines, start, item_indent):
    """Returns (first, end) spans of the '- ' items at item_indent from start until the list ends."""
    spans, index = [], start
    while index < len(lines):
        if not is_content(lines[index]):
            index += 1
            continue
        if indent_of(lines[index]) != item_indent or not is_item(lines[index]):
            break
        end = index + 1
        while end < len(lines) and (not is_content(lines[end]) or indent_of(lines[end]) > item_indent):
            end += 1
        while end - 1 > index and not is_content(lines[end - 1]):
            end -= 1
        spans.append((index, end))
        index = end
    return spans


def automation_spans(lines):
    """Returns entry spans of a top-level list file and of every package-style automation: section."""
    spans = list_items(lines, 0, 0)
    for index, line in enumerate(lines):
        following = next((row for row in lines[index + 1:] if is_content(row)), '') if SECTION_REGEX.match(line) else ''
        if is_item(following) and indent_of(following) >= indent_of(line):
            spans.extend(list_items(lines, index + 1, indent_of(following)))
    return spans


def clean_value(value):
    return re.sub(r'\s+#.*$', '', (value or '').strip()).strip('\'"').strip()


def entry_fields(lines, first, end):
    """Returns {key: [value, [(indent, text), ...]]} for the mapping keys of one list item."""
    head = lines[first].lstrip(' ')[1:]
    rest = head.lstrip(' ')
    rows = [(indent_of(row), row.strip()) for row in lines[first + 1:end] if is_content(row)]
    key_indent = indent_of(lines[first]) + 1 + len(head) - len(rest)
    if rest:
        rows.insert(0, (key_indent, rest.strip()))
    elif rows:
        key_indent = rows[0][0]
    fields, current = {}, None
    for indent, text in rows:
        match = KEY_REGEX.match(text) if indent == key_indent else None
        if match:
            current = match.group(1).lower()
            fields[current] = [clean_value(match.group(2)), []]
        elif current is not None and indent >= key_indent:
            fields[current][1].append((indent, text))
    return fields


def first_field(fields, *names):
    return next((fields[name] for name in names if name in fields), None)


def is_physical_trigger(texts):
    fields = {}
    for match in filter(None, (TRIGGER_FIELD_REGEX.match(text) for text in texts)):
        fields.setdefault(match.group(1).lower(), match.group(2).lower())
    device = 'device' in (fields.get('platform'), fields.get('trigger'))
    return device and any(token in fields.get('type', '') for token in PHYSICAL_TOKENS)


def purely_physical(children):
    """Returns True when every trigger item is a physical button, press, knob or remote device trigger."""
    base, items = min((indent for indent, _ in children), default=0), []
    for indent, text in children:
        if (indent == base and text.startswith('-')) or not items:
            items.append([])
        items[-1].append(text)
    return bool(items) and all(is_physical_trigger(item) for item in items)


def mutates_state(children):
    services = (SERVICE_REGEX.match(text) for _, text in children)
    return any(match and match.group(1).lower().startswith(MUTATING_PREFIXES) for match in services)


def allow_marked(lines, first, end):
    start = first
    while start > 0 and lines[start - 1].strip().startswith('#'):
        start -= 1
    return any(ALLOW_REGEX.search(line) for line in lines[start:end])


def entry_violations(path, lines, first, end):
    """Returns the guard findings of one list item when it is a custom automation, else an empty list."""
    fields = entry_fields(lines, first, end)
    trigger, action = first_field(fields, 'triggers', 'trigger'), first_field(fields, 'actions', 'action')
    if trigger is None or action is None or any('use_blueprint:' in line for line in lines[first:end]):
        return []
    line, found = first + 1, []
    label = 'automation ' + repr((fields.get('alias') or fields.get('id') or [''])[0] or 'unnamed')
    if not (fields.get('id') or [''])[0]:
        found.append(violation(path, line, 'missing_automation_id', label + ' has no non-empty id: field'))
    if (fields.get('mode') or [''])[0].lower() not in VALID_MODES:
        found.append(violation(path, line, 'missing_automation_mode', label + ' needs an explicit mode: of '
                               + ', '.join(VALID_MODES)))
    condition = first_field(fields, 'conditions', 'condition')
    guarded = ((condition is not None and (condition[0] not in EMPTY_VALUES or bool(condition[1])))
               or any(GUARD_REGEX.match(text) for _, text in action[1]))
    if (not purely_physical(trigger[1]) and mutates_state(action[1]) and not guarded
            and not allow_marked(lines, first, end)):
        found.append(violation(path, line, 'unguarded_state_mutation', label + ' mutates state without a guard; add '
                               'conditions:, an inline condition/if/choose, or a '
                               '# scenario-gate-allow-unguarded: <reason> marker'))
    return found


def lint_automation_file(path):
    lines = read_text(path).splitlines()
    found = [item for first, end in automation_spans(lines) for item in entry_violations(path, lines, first, end)]
    return {'path': path, 'verdict': 'FAIL' if found else 'PASS', 'violations': found}


def collect_yaml_files(paths):
    """Returns the YAML files under paths; raises FileNotFoundError for a missing path."""
    files = []
    for path in paths:
        if os.path.isfile(path):
            files.append(path)
            continue
        if not os.path.isdir(path):
            raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), path)
        for root, dirs, names in os.walk(path):
            dirs[:] = sorted(name for name in dirs if not name.startswith('.') and name not in SKIP_DIRS)
            files.extend(os.path.join(root, name) for name in sorted(names) if name.lower().endswith(YAML_SUFFIXES))
    return files


def scan_automation_paths(paths):
    """Lints every YAML file under paths for unguarded stateful automations."""
    results = [lint_automation_file(path) for path in collect_yaml_files(paths)]
    found = [item for result in results for item in result['violations']]
    clean = sum(1 for result in results if result['verdict'] == 'PASS')
    return dict(build_report(found, results=results), score=round(clean / len(results), 3) if results else 1.0)


def verify_trace_command(operands):
    workspace = operands[0]
    if not os.path.isdir(workspace):
        raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), workspace)
    return verify_traceability(workspace, read_text(os.path.join(workspace, SCRATCHPAD, ORDERS_NAME)))


COMMANDS = {
    'check-order': lambda operands: build_report(inspect_order(read_text(operands[0]), operands[0]), path=operands[0]),
    'verify-trace': verify_trace_command,
    'lint-automations': scan_automation_paths,
}


def usage_error(stderr, path, message):
    stderr.write('%s:1:1: [ERROR] %s\n' % (path, message))
    return EXIT_USAGE


def emit(report, as_json, stdout):
    if as_json:
        stdout.write(json.dumps(report, indent=2) + '\n')
    else:
        stdout.write(''.join(item['posix'] + '\n' for item in report['violations']))
        stdout.write('SCENARIO_GATE: %s (%d violation(s))\n' % (report['verdict'], len(report['violations'])))
    return EXIT_PASS if report['verdict'] == 'PASS' else EXIT_FAIL


def main(argv=None, stdout=None, stderr=None):
    """Runs one subcommand; returns 0 PASS, 1 FAIL, 2 usage or read error."""
    argv = list(sys.argv[1:] if argv is None else argv)
    stdout, stderr = stdout or sys.stdout, stderr or sys.stderr
    args = [arg for arg in argv if arg != '--json']
    command, operands = (args[0], args[1:]) if args else ('', [])
    if command not in COMMANDS or not operands or (command != 'lint-automations' and len(operands) != 1):
        return usage_error(stderr, PROGRAM, USAGE)
    try:
        report = COMMANDS[command](operands)
    except OSError as exc:
        return usage_error(stderr, exc.filename or operands[0], 'cannot read target: ' + (exc.strerror or str(exc)))
    return emit(report, '--json' in argv, stdout)


if __name__ == '__main__':
    sys.exit(main())
