"""Stdlib-only experiment math, schema validation, SHA-256 hashing and ledger reader for The Hive."""
import hashlib
import json
import os
import re
from pathlib import Path

TOOL = 'hive_eval_experiment.py'
LEDGER_REL = os.path.join('.agents', 'knowledge', 'EXPERIMENTS.md')
RULE = 'range_separation_v1'
ARMS = ('baseline', 'candidate')
CLOSED = ('PROMOTE', 'DISCARD', 'INCONCLUSIVE')
METRICS = ('total_cost_usd', 'recall', 'false_positives', 'duration_sec', 'num_turns')
DEFAULT_SCORERS = ('anchor_v1', 'anchor_v2')
ENTRY_RE = re.compile(r'^- \[([A-Za-z0-9][A-Za-z0-9_.-]*)\|(OPEN|PROMOTE|DISCARD|INCONCLUSIVE)\|sha256:([0-9a-f]{12})\] '
                      r'(\d{4}-\d{2}-\d{2}) \| (.*)$')


class ExperimentError(Exception):
    """Fail-closed experiment input or state error; path names the POSIX ERROR diagnostic location."""
    def __init__(self, path, message):
        super().__init__(message)
        self.path = path


def ascii_text(text):
    return str(text).encode('ascii', 'replace').decode('ascii')


def diag(path, code, message):
    return '%s:1:1: [%s] %s' % (ascii_text(path), code, ascii_text(message))


def one_line(text):
    return ' '.join(ascii_text(text).split())


def is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def text_field(value):
    return isinstance(value, str) and bool(value.strip())


def ledger_path(root):
    return os.path.join(os.path.abspath(str(root)), LEDGER_REL)


def read_ledger(root):
    if not os.path.isdir(root):
        raise ExperimentError(str(root), 'ROOT_INVALID: hive root is not a directory')
    path = ledger_path(root)
    if not os.path.exists(path):
        return []
    with open(path, encoding='ascii', errors='replace') as handle:
        lines = handle.read().splitlines()
    keys = ('id', 'status', 'sha', 'date', 'text')
    return [dict(zip(keys, match.groups(), strict=True)) for match in map(ENTRY_RE.match, lines) if match]


def load_json(path, code):
    try:
        with open(path, encoding='utf-8') as handle:
            return json.load(handle)
    except (OSError, ValueError) as exc:
        raise ExperimentError(str(path), '%s: unreadable JSON: %s' % (code, exc)) from exc


def require(condition, path, message):
    if not condition:
        raise ExperimentError(str(path), 'SPEC_INVALID: ' + message)


def validate_metric(block, path, label, numbers):
    require(isinstance(block, dict), path, label + ' must be an object')
    require(block.get('metric') in METRICS, path, '%s.metric must be one of %s' % (label, ', '.join(METRICS)))
    require(block.get('direction') in ('lower', 'higher'), path, label + '.direction must be lower or higher')
    for key in numbers:
        require(key not in block or (is_number(block[key]) and block[key] >= 0), path, label + '.' + key + ' < 0')


def validate_spec(spec, path, allowed_scorers=DEFAULT_SCORERS):
    require(isinstance(spec, dict), path, 'spec must be a JSON object')
    require(isinstance(spec.get('id'), str) and re.match(r'^[A-Za-z0-9][A-Za-z0-9_.-]*$', spec['id']),
            path, 'id must match [A-Za-z0-9_.-]+')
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
    if allowed_scorers is not None:
        require(spec.get('scorer') is None or spec['scorer'] in allowed_scorers, path,
                'scorer must be one of ' + ', '.join(allowed_scorers))
    for key in ('claude_version', 'rubric_path'):
        require(spec.get(key) is None or text_field(spec[key]), path, key + ' must be a non-empty string')
    require(isinstance(spec.get('artifacts', []), list) and all(map(text_field, spec.get('artifacts', []))), path,
            'artifacts must list file paths')
    return spec


def resolve(spec_path, label):
    return os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(str(spec_path))), label))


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
            and (item.get('symbol') is None or text_field(item.get('symbol')))
            and (item.get('case') is None or text_field(item.get('case'))) and isinstance(span, list)
            and len(span) == 2 and all(isinstance(n, int) and not isinstance(n, bool) for n in span)
            and span[0] <= span[1] and isinstance(phrases, list)
            and all(isinstance(p, str) and len(p.split()) >= 2 for p in phrases))


def load_rubric(path, case_ids=None):
    rubric = load_json(path, 'RUBRIC_INVALID')
    groups = (rubric.get('defects'), rubric.get('decoys', [])) if isinstance(rubric, dict) else (None,)
    if not all(isinstance(group, list) and all(map(valid_rubric_item, group)) for group in groups):
        raise ExperimentError(str(path), 'RUBRIC_INVALID: defects and decoys need id, file, line_range [start, end] '
                                         'and multi-word phrases')
    for item in rubric['defects'] + rubric.get('decoys', []):
        if case_ids is not None and item.get('case') is not None and item['case'] not in case_ids:
            raise ExperimentError(str(path), 'RUBRIC_INVALID: %s declares unknown case %r' % (item['id'], item['case']))
    return rubric


def load_spec(spec_path, allowed_scorers=DEFAULT_SCORERS):
    spec = validate_spec(load_json(spec_path, 'SPEC_INVALID'), spec_path, allowed_scorers=allowed_scorers)
    frozen, rubric = frozen_files(spec, spec_path), rubric_file(spec, spec_path)
    for path in list(frozen.values()) + ([rubric] if rubric else []):
        if not os.path.isfile(path):
            raise ExperimentError(path, 'MISSING_FILE: referenced experiment file not found')
    if rubric and os.path.normcase(rubric) in {os.path.normcase(path) for path in frozen.values()}:
        raise ExperimentError(rubric, 'RUBRIC_LEAK: the rubric must not be listed as an artifact or brief')
    if rubric:
        load_rubric(rubric, [item['id'] for item in spec['cases']])
    return spec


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
