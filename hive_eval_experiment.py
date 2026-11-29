"""Measured Experimentation Engine brick for hive_eval.py: pre-registered SHA-256 experiments, range_separation_v1."""
import hashlib
import json
import os
import re
import shutil
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import hive_eval_cases as cases
import hive_team
import lessons_manager

TOOL = 'hive_eval_experiment.py'
LEDGER_REL = os.path.join('.agents', 'knowledge', 'EXPERIMENTS.md')
RESULTS_REL = os.path.join('.scratchpad', 'experiments')
LEDGER_HEADER = '# The Hive Experiments Ledger\n\nAppend-only pre-registered experiments (hive_eval.py experiment).\n\n'
RULE = 'range_separation_v1'
ARMS = ('baseline', 'candidate')
CLOSED = ('PROMOTE', 'DISCARD', 'INCONCLUSIVE')
METRICS = ('total_cost_usd', 'recall', 'false_positives', 'duration_sec', 'num_turns')
PROXIMITY = 5
MAX_AGE_DAYS = 14
ENTRY_RE = re.compile(r'^- \[([A-Za-z0-9][A-Za-z0-9_.-]*)\|(OPEN|PROMOTE|DISCARD|INCONCLUSIVE)\|sha256:([0-9a-f]{12})\] '
                      r'(\d{4}-\d{2}-\d{2}) \| (.*)$')
LINE_REF_RE = re.compile(r'(?:\b[Ll]ines?\s*|\bL|:)(\d{1,6})(?:\s*(?:-|to)\s*(\d{1,6}))?')
BUG_RE = re.compile(r'\b(?:bug|defect|vulnerab\w*|incorrect|wrong|broken|flaw\w*|race|leak\w*|crash\w*)\b', re.I)

class ExperimentError(Exception):
    """Fail-closed experiment input or state error; path names the POSIX ERROR diagnostic location."""
    def __init__(self, path, message):
        super().__init__(message)
        self.path = path

def diag(path, code, message):
    return '%s:1:1: [%s] %s' % (cases.ascii_text(path), code, cases.ascii_text(message))

def one_line(text):
    return ' '.join(cases.ascii_text(text).split())

def is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)

def text_field(value):
    return isinstance(value, str) and bool(value.strip())

def day(today=None):
    stamp = today or datetime.now(timezone.utc).strftime('%Y-%m-%d')
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', str(stamp)):
        raise ExperimentError(TOOL, 'DATE_INVALID: %r is not YYYY-MM-DD' % (stamp,))
    return stamp

def write_atomic(path, text):
    os.makedirs(folder := os.path.dirname(os.path.abspath(str(path))), exist_ok=True)
    handle, temp = tempfile.mkstemp(dir=folder, prefix='.exp-', suffix='.tmp')
    try:
        with os.fdopen(handle, 'w', encoding='ascii', newline='\n') as stream:
            stream.write(text)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)

def ledger_path(root):
    return os.path.join(os.path.abspath(root), LEDGER_REL)

def read_ledger(root):
    if not os.path.isdir(root):
        raise ExperimentError(root, 'ROOT_INVALID: hive root is not a directory')
    path = ledger_path(root)
    if not os.path.exists(path):
        return []
    with open(path, encoding='ascii', errors='replace') as handle:
        lines = handle.read().splitlines()
    keys = ('id', 'status', 'sha', 'date', 'text')
    return [dict(zip(keys, match.groups(), strict=True)) for match in map(ENTRY_RE.match, lines) if match]

def append_ledger(root, line):
    path, existing = ledger_path(root), LEDGER_HEADER
    if os.path.exists(path):
        with open(path, encoding='ascii', errors='replace') as handle:
            existing = handle.read().encode('ascii', 'replace').decode('ascii')
    write_atomic(path, existing + ('' if existing.endswith('\n') else '\n') + one_line(line) + '\n')
    return path

def load_json(path, code):
    try:
        with open(path, encoding='utf-8') as handle:
            return json.load(handle)
    except (OSError, ValueError) as exc:
        raise ExperimentError(path, '%s: unreadable JSON: %s' % (code, exc)) from exc

def require(condition, path, message):
    if not condition:
        raise ExperimentError(path, 'SPEC_INVALID: ' + message)

def validate_metric(block, path, label, numbers):
    require(isinstance(block, dict), path, label + ' must be an object')
    require(block.get('metric') in METRICS, path, '%s.metric must be one of %s' % (label, ', '.join(METRICS)))
    require(block.get('direction') in ('lower', 'higher'), path, label + '.direction must be lower or higher')
    for key in numbers:
        require(key not in block or (is_number(block[key]) and block[key] >= 0), path, label + '.' + key + ' < 0')

def validate_spec(spec, path):
    require(isinstance(spec, dict), path, 'spec must be a JSON object')
    require(isinstance(spec.get('id'), str) and re.match(r'^[A-Za-z0-9][A-Za-z0-9_.-]*$', spec['id']), path, 'id must match [A-Za-z0-9_.-]+')
    require(text_field(spec.get('hypothesis')) and text_field(spec.get('unit')), path, 'hypothesis and unit needed')
    arms, entries, repeats = spec.get('arms'), spec.get('cases'), spec.get('repeats')
    require(isinstance(arms, dict) and all(isinstance(arms.get(name), dict) for name in ARMS), path,
            'arms needs baseline and candidate objects')
    require(isinstance(entries, list) and bool(entries) and all(isinstance(item, dict) and text_field(
        item.get('id')) and text_field(item.get('brief')) for item in entries), path, 'cases needs {id, brief} items')
    require(isinstance(repeats, int) and not isinstance(repeats, bool) and repeats >= 1, path, 'repeats must be >= 1')
    validate_metric(spec.get('primary'), path, 'primary', ('min_ratio', 'min_delta'))
    require(isinstance(spec.get('guards'), list), path, 'guards must be a list')
    for index, guard in enumerate(spec['guards']):
        validate_metric(guard, path, 'guards[%d]' % index, ('margin',))
        require('margin' in guard, path, 'guards[%d].margin is required' % index)
    require(spec.get('rule') == RULE, path, 'rule must be ' + RULE)
    for key in ('claude_version', 'rubric_path'):
        require(spec.get(key) is None or text_field(spec[key]), path, key + ' must be a non-empty string')
    require(isinstance(spec.get('artifacts', []), list) and all(map(text_field, spec.get('artifacts', []))), path,
            'artifacts must list file paths')
    return spec

def resolve(spec_path, label):
    return os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(spec_path)), label))

def frozen_files(spec, spec_path):
    """Map spec label -> absolute path for every frozen artifact and case brief; the rubric is never included."""
    labels = list(spec.get('artifacts', [])) + [item['brief'] for item in spec['cases']]
    return {label: resolve(spec_path, label) for label in labels}

def rubric_file(spec, spec_path):
    return resolve(spec_path, spec['rubric_path']) if spec.get('rubric_path') else None

def compute_spec_hash(spec, spec_path):
    """SHA-256 over the canonical spec JSON plus the raw bytes of the rubric and every frozen file, sorted by label."""
    digest = hashlib.sha256(json.dumps(spec, sort_keys=True, separators=(',', ':')).encode('ascii'))
    files = frozen_files(spec, spec_path)
    if spec.get('rubric_path'):
        files['rubric:' + spec['rubric_path']] = resolve(spec_path, spec['rubric_path'])
    for label in sorted(files):
        try:
            data = Path(files[label]).read_bytes()
        except OSError as exc:
            raise ExperimentError(files[label], 'MISSING_FILE: %s' % exc) from exc
        digest.update(b'\0' + label.encode('utf-8') + b'\0' + str(len(data)).encode('ascii') + b'\0' + data)
    return digest.hexdigest()

def valid_rubric_item(item):
    span = item.get('line_range') if isinstance(item, dict) else None
    phrases = item.get('phrases', []) if isinstance(item, dict) else None
    return (isinstance(item, dict) and text_field(item.get('id')) and text_field(item.get('file'))
            and (item.get('symbol') is None or text_field(item.get('symbol'))) and isinstance(span, list)
            and len(span) == 2 and all(isinstance(n, int) and not isinstance(n, bool) for n in span)
            and span[0] <= span[1] and isinstance(phrases, list)
            and all(isinstance(p, str) and len(p.split()) >= 2 for p in phrases))

def load_rubric(path):
    rubric = load_json(path, 'RUBRIC_INVALID')
    groups = (rubric.get('defects'), rubric.get('decoys', [])) if isinstance(rubric, dict) else (None,)
    if not all(isinstance(group, list) and all(map(valid_rubric_item, group)) for group in groups):
        raise ExperimentError(path, 'RUBRIC_INVALID: defects and decoys need id, file, line_range [start, end] '
                                    'and multi-word phrases')
    return rubric

def load_spec(spec_path):
    spec = validate_spec(load_json(spec_path, 'SPEC_INVALID'), spec_path)
    frozen, rubric = frozen_files(spec, spec_path), rubric_file(spec, spec_path)
    for path in list(frozen.values()) + ([rubric] if rubric else []):
        if not os.path.isfile(path):
            raise ExperimentError(path, 'MISSING_FILE: referenced experiment file not found')
    if rubric and os.path.normcase(rubric) in {os.path.normcase(path) for path in frozen.values()}:
        raise ExperimentError(rubric, 'RUBRIC_LEAK: the rubric must not be listed as an artifact or brief')
    if rubric:
        load_rubric(rubric)
    return spec

def normalize(text):
    return ' '.join(str(text).replace('\\', '/').lower().split())

def mentions(norm, raw, item):
    path, symbol = normalize(item['file']), item.get('symbol')
    base = re.escape(path.rsplit('/', 1)[-1])
    return bool(path in norm or re.search(r'(?<![a-z0-9_.-])%s(?![a-z0-9_])' % base, norm) or (
        symbol and re.search(r'(?<![A-Za-z0-9_])%s(?![A-Za-z0-9_])' % re.escape(symbol), raw)))

def near(text, line_range):
    low, high = line_range[0] - PROXIMITY, line_range[1] + PROXIMITY
    spans = [(int(match.group(1)), int(match.group(2) or match.group(1))) for match in LINE_REF_RE.finditer(text)]
    return any(min(span) <= high and max(span) >= low for span in spans)

def has_phrase(norm, phrases):
    return any(normalize(phrase) in norm for phrase in phrases if len(phrase.split()) >= 2)

def score_reply_against_rubric(reply_text, rubric):
    """Deterministic scoring: a defect needs a file/symbol anchor plus line proximity or a multi-word phrase."""
    raw = str(reply_text or '')
    norm, matched, missed, decoys = normalize(raw), [], [], []
    for defect in rubric.get('defects', []):
        hit = mentions(norm, raw, defect) and (near(raw, defect['line_range'])
                                               or has_phrase(norm, defect.get('phrases', [])))
        (matched if hit else missed).append(defect['id'])
    for decoy in rubric.get('decoys', []):
        claimed = any(near(line, decoy['line_range']) and BUG_RE.search(line) for line in raw.splitlines())
        if mentions(norm, raw, decoy) and (claimed or has_phrase(norm, decoy.get('phrases', []))):
            decoys.append(decoy['id'])
    return {'matched_defects': matched, 'missed_defects': missed, 'false_positive_decoys': decoys,
            'recall': len(matched), 'false_positives': len(decoys)}

def series(samples, metric, label):
    values = [item.get(metric) if isinstance(item, dict) else None for item in samples]
    if not all(is_number(value) for value in values):
        raise ExperimentError(TOOL, 'RESULTS_INVALID: %s samples lack numeric %s' % (label, metric))
    return [float(value) for value in values if isinstance(value, (int, float))]

def primary_verdict(primary, base, cand):
    sign = 1.0 if primary['direction'] == 'higher' else -1.0
    worst_cand = min(cand) if sign > 0 else max(cand)
    best_base, worst_base = (max(base), min(base)) if sign > 0 else (min(base), max(base))
    if sign * ((max(cand) if sign > 0 else min(cand)) - worst_base) < 0:
        return 'DISCARD', 'candidate range is entirely worse than baseline'
    separated = sign * (worst_cand - best_base) > 0
    ratio, delta = primary.get('min_ratio'), primary.get('min_delta')
    ratio_ok = ratio is None or (worst_cand >= ratio * best_base if sign > 0 else worst_cand <= ratio * best_base)
    delta_ok = delta is None or sign * (worst_cand - best_base) >= delta
    if separated and ratio_ok and delta_ok:
        return 'PROMOTE', 'candidate range separates past min_ratio/min_delta'
    return 'INCONCLUSIVE', 'ranges separate below min_ratio/min_delta' if separated else 'ranges overlap'

def evaluate_range_separation(spec, baseline_samples, candidate_samples):
    """Exact non-parametric range separation (Mann-Whitney U=0); any failing guard forces DISCARD."""
    if not isinstance(baseline_samples, list) or not isinstance(candidate_samples, list) \
            or len(baseline_samples) != len(candidate_samples) or len(baseline_samples) < 2:
        raise ExperimentError(TOOL, 'INSUFFICIENT_SAMPLES: %s needs equal sample counts >= 2 (3 recommended)' % RULE)
    guards, ranges = [], {}
    for block in spec.get('guards', []) + [spec['primary']]:
        base = series(baseline_samples, block['metric'], 'baseline')
        cand = series(candidate_samples, block['metric'], 'candidate')
        ranges = {'metric': block['metric'], 'direction': block['direction'], 'baseline': [min(base), max(base)],
                  'candidate': [min(cand), max(cand)]}
        if block is not spec['primary']:
            higher, margin = block['direction'] == 'higher', block['margin']
            passed = min(cand) >= min(base) - margin if higher else max(cand) <= max(base) + margin
            guards.append(dict(ranges, margin=margin, passed=passed))
    verdict, reason = primary_verdict(spec['primary'], ranges['baseline'], ranges['candidate'])
    failed = [item['metric'] for item in guards if not item['passed']]
    if failed:
        verdict, reason = 'DISCARD', 'guard failed: ' + ', '.join(failed)
    return {'rule': RULE, 'verdict': verdict, 'reason': reason, 'samples': len(baseline_samples),
            'guards': guards, 'primary': ranges}

def default_probe():
    probe = cases.probe_claude_version()
    return probe['version'] if probe['available'] else None

def check_version(spec, probe, stage):
    live = probe()
    if live != spec.get('claude_version'):
        raise ExperimentError(TOOL, 'VERSION_DRIFT: pinned %r, live %r %s' % (spec.get('claude_version'), live, stage))

def open_entry(spec, spec_path, root):
    entries = [item for item in read_ledger(root) if item['id'] == spec['id']]
    closed = [item['status'] for item in entries if item['status'] in CLOSED]
    if closed:
        raise ExperimentError(ledger_path(root), 'ALREADY_CLOSED: %s closed as %s' % (spec['id'], closed[0]))
    opened = [item['sha'] for item in entries if item['status'] == 'OPEN']
    if not opened:
        raise ExperimentError(ledger_path(root), 'NOT_REGISTERED: %s has no OPEN ledger entry' % spec['id'])
    digest = compute_spec_hash(spec, spec_path)
    if digest[:12] != opened[0]:
        raise ExperimentError(spec_path, 'SPEC_TAMPERED: spec, rubric or frozen files changed since registration '
                                         '(registered %s, now %s)' % (opened[0], digest[:12]))
    return digest

def default_runner(arm_name, arm, brief, workspace):
    prompt = hive_team.build_peer_prompt(workspace, '\n\n'.join(part for part in (
        str(arm.get('preamble', '')).strip(), brief.strip()) if part), None, '', '', False)
    argv = hive_team.build_claude_argv(str(arm.get('model', 'sonnet')), workspace, None, False, True)
    code, stdout, _ = hive_team.default_runner(argv, prompt, hive_team.peer_env(workspace, False), workspace)
    return dict({'exit_code': code, 'reply': hive_team.parse_reply(stdout)[0], 'arm': arm_name},
                **hive_team.parse_reply_meta(stdout))

def safe_rel(label):
    norm = os.path.normpath(label)
    unsafe = os.path.isabs(norm) or os.path.splitdrive(norm)[0] or norm.split(os.sep)[0] == '..'
    return os.path.basename(norm) if unsafe else norm

def run_case(runner, arm_name, spec, case, brief, workspace, rubric):
    started = time.monotonic()
    try:
        result = runner(arm_name, spec['arms'][arm_name], brief, workspace)
    except Exception as exc:
        raise ExperimentError(TOOL, 'RUNNER_FAILED: %s arm case %s raised %s: %s' % (
            arm_name, case['id'], type(exc).__name__, exc)) from exc
    code = result.get('exit_code') if isinstance(result, dict) else None
    if not isinstance(result, dict) or code != 0:
        raise ExperimentError(TOOL, 'RUNNER_FAILED: %s arm case %s exit_code %r' % (arm_name, case['id'], code))
    record = {'id': case['id'], 'duration_sec': result['duration_sec'] if is_number(result.get('duration_sec'))
              else round(time.monotonic() - started, 3), 'recall': 0, 'false_positives': 0}
    record.update({key: result[key] if is_number(result.get(key)) else 0 for key in ('total_cost_usd', 'num_turns')})
    usage = result['usage'] if isinstance(result.get('usage'), dict) else {}
    record['usage'] = {key: value for key, value in usage.items() if is_number(value)}
    if rubric is not None:
        record.update(score_reply_against_rubric(result.get('reply', ''), rubric))
    return record

def run_arm(spec, spec_path, arm_name, runner, rubric):
    workspace, records = tempfile.mkdtemp(prefix='hive-exp-'), []
    try:
        for label, source in frozen_files(spec, spec_path).items():
            target = os.path.join(workspace, safe_rel(label))
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.copyfile(source, target)
        for case in spec['cases']:
            with open(os.path.join(workspace, safe_rel(case['brief'])), encoding='utf-8', errors='replace') as stream:
                brief = stream.read()
            records.append(run_case(runner, arm_name, spec, case, brief, workspace, rubric))
    finally:
        shutil.rmtree(workspace, ignore_errors=True)
    totals = {key: sum(item[key] for item in records) for key in METRICS}
    usage = {key: sum(item['usage'].get(key, 0) for item in records) for item in records for key in item['usage']}
    return dict(totals, arm=arm_name, usage=usage, cases=records, workspace=workspace)

def run_experiment(spec_path, root, runner=None, version_probe=None, results_out=None):
    """Execute the pre-registered ABABAB schedule and write the results JSON atomically; never edits the ledger."""
    spec = load_spec(spec_path)
    digest = open_entry(spec, spec_path, root)
    if spec['repeats'] < 2:
        raise ExperimentError(spec_path, 'INSUFFICIENT_SAMPLES: %s needs repeats >= 2 (3 recommended)' % RULE)
    probe, rubric_path = version_probe or default_probe, rubric_file(spec, spec_path)
    rubric = load_rubric(rubric_path) if rubric_path else None
    check_version(spec, probe, 'before start')
    samples, schedule = {name: [] for name in ARMS}, list(ARMS) * spec['repeats']
    for index, arm_name in enumerate(schedule):
        samples[arm_name].append(run_arm(spec, spec_path, arm_name, runner or default_runner, rubric))
        check_version(spec, probe, 'after arm %d (%s)' % (index + 1, arm_name))
    if compute_spec_hash(spec, spec_path) != digest:
        raise ExperimentError(spec_path, 'SPEC_TAMPERED: frozen files changed during the run')
    evaluation = evaluate_range_separation(spec, samples['baseline'], samples['candidate'])
    path = os.path.abspath(results_out or os.path.join(root, RESULTS_REL, spec['id'] + '_results.json'))
    report = {'verdict': evaluation['verdict'], 'exit_code': 0, 'id': spec['id'], 'sha256': digest,
              'claude_version': spec['claude_version'], 'schedule': schedule, 'samples': samples, 'results_path': path,
              'evaluation': evaluation, 'experiment': 'id=%s run=%s %s' % (spec['id'], evaluation['verdict'], evaluation['reason'])}
    write_atomic(path, json.dumps(report, indent=2, sort_keys=True) + '\n')
    return report

def register_experiment(spec_path, root, version_probe=None, today=None):
    """Pin claude_version when absent, reject duplicate IDs and append one OPEN SHA-256 ledger line."""
    spec = load_spec(spec_path)
    if any(item['id'] == spec['id'] for item in read_ledger(root)):
        raise ExperimentError(ledger_path(root), 'DUPLICATE_EXPERIMENT: %s is already registered' % spec['id'])
    stamp = day(today)
    if not spec.get('claude_version'):
        version = (version_probe or default_probe)()
        if not version:
            raise ExperimentError(spec_path, 'VERSION_UNAVAILABLE: cannot pin the claude CLI version')
        spec['claude_version'] = one_line(version)
        write_atomic(spec_path, json.dumps(spec, indent=2, sort_keys=True) + '\n')
    digest = compute_spec_hash(spec, spec_path)
    line = '- [%s|OPEN|sha256:%s] %s | %s' % (spec['id'], digest[:12], stamp, one_line(spec['hypothesis']))
    return {'verdict': 'REGISTERED', 'exit_code': 0, 'id': spec['id'], 'sha256': digest,
            'ledger': append_ledger(root, line), 'claude_version': spec['claude_version'], 'line': line,
            'experiment': 'id=%s sha256=%s' % (spec['id'], digest[:12])}

def evaluate_results(spec_path, results_path, root):
    spec = load_spec(spec_path)
    digest = open_entry(spec, spec_path, root)
    results = load_json(results_path, 'RESULTS_INVALID')
    samples = results.get('samples') if isinstance(results, dict) else None
    if not isinstance(results, dict) or results.get('id') != spec['id'] or not isinstance(samples, dict):
        raise ExperimentError(results_path, 'RESULTS_INVALID: results must hold samples for experiment ' + spec['id'])
    if results.get('sha256') != digest:
        raise ExperimentError(results_path, 'SPEC_TAMPERED: results were produced from a different spec hash')
    return spec, digest, evaluate_range_separation(spec, samples.get('baseline'), samples.get('candidate'))

def close_experiment(spec_path, results_path, lesson, root, promote_lesson=False, lesson_project='GLOBAL',
                     lesson_topic=None, today=None):
    """Append one closed verdict line; optionally record ONE distilled rule into LIVE_MEMORY.md."""
    spec, digest, evaluation = evaluate_results(spec_path, results_path, root)
    text, verdict, stamp, topic = (one_line(lesson or ''), evaluation['verdict'], day(today),
                                   lesson_topic or 'experiment-' + spec['id'].lower())
    if not text or (promote_lesson and verdict == 'INCONCLUSIVE'):
        raise ExperimentError(spec_path, 'LESSON_INVALID: close needs a lesson; an INCONCLUSIVE result promotes none')
    if promote_lesson:
        try:
            lessons_manager.normalize_project(lesson_project)
            lessons_manager.normalize_topic(topic)
        except lessons_manager.LedgerError as exc:
            raise ExperimentError(spec_path, 'LESSON_INVALID: %s' % exc) from exc
    primary = evaluation['primary']
    line = '- [%s|%s|sha256:%s] %s | %s %s base=%s cand=%s: %s; lesson: %s' % (
        spec['id'], verdict, digest[:12], stamp, primary['metric'], primary['direction'], primary['baseline'],
        primary['candidate'], evaluation['reason'], text)
    path = append_ledger(root, line)
    live = lessons_manager.record_live_lesson(lesson_project, topic, 'ARBITER', text, root=Path(root),
                                              today=stamp) if promote_lesson else None
    return {'verdict': verdict, 'exit_code': 0, 'id': spec['id'], 'sha256': digest, 'ledger': path,
            'line': one_line(line), 'evaluation': evaluation, 'live_lesson': live, 'experiment': 'id=%s closed=%s' % (spec['id'], verdict)}

def check_experiment_freshness(root, max_age_days=MAX_AGE_DAYS, now=None):
    """[] without a ledger; one EXPERIMENT_DUE finding when no closed entry is younger than max_age_days."""
    path = ledger_path(root)
    if not os.path.exists(path):
        return []
    try:
        dates = [datetime.strptime(item['date'], '%Y-%m-%d').date() for item in read_ledger(root)
                 if item['status'] in CLOSED]
    except (OSError, ValueError) as exc:
        return [diag(path, 'EXPERIMENT_DUE', 'unreadable ledger: %s' % exc)]
    age = ((now or datetime.now(timezone.utc)).date() - max(dates)).days if dates else None
    if age is not None and age < max_age_days:
        return []
    return [diag(path, 'EXPERIMENT_DUE', 'no closed experiment within %d days (latest closed: %s)' % (
        max_age_days, 'none' if age is None else '%d days old' % age))]
