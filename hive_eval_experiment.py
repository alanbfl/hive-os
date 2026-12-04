"""Measured Experimentation Engine brick for hive_eval.py: pre-registered SHA-256 experiments, range_separation_v1."""
import json
import os
import re
import shutil
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import hive_eval_cases as cases
import hive_eval_scoring as scoring
import hive_experiment_core as core
import hive_team
import lessons_manager
from hive_eval_scoring import score_reply_against_rubric
from hive_experiment_core import (
    ARMS, CLOSED, ENTRY_RE, LEDGER_REL, METRICS, RULE, TOOL, ExperimentError,
    compute_spec_hash, diag, evaluate_range_separation, frozen_files, is_number,
    ledger_path, load_json, load_rubric, one_line, primary_verdict, read_ledger,
    require, resolve, rubric_file, series, text_field, valid_rubric_item,
    validate_metric)

__all__ = (
    'ARMS', 'CLOSED', 'ENTRY_RE', 'LEDGER_REL', 'METRICS', 'RULE', 'TOOL', 'ExperimentError',
    'compute_spec_hash', 'diag', 'evaluate_range_separation', 'frozen_files', 'is_number',
    'ledger_path', 'load_json', 'load_rubric', 'one_line', 'primary_verdict', 'read_ledger',
    'require', 'resolve', 'rubric_file', 'series', 'text_field', 'valid_rubric_item',
    'validate_metric', 'validate_spec', 'load_spec',
)

RESULTS_REL = os.path.join('.scratchpad', 'experiments')
LEDGER_HEADER = '# The Hive Experiments Ledger\n\nAppend-only pre-registered experiments (hive_eval.py experiment).\n\n'
MAX_AGE_DAYS = 14


def day(today=None):
    stamp = today or datetime.now(timezone.utc).strftime('%Y-%m-%d')
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', str(stamp)):
        raise ExperimentError(TOOL, 'DATE_INVALID: %r is not YYYY-MM-DD' % (stamp,))
    return stamp


def write_atomic(path, text, encoding='ascii'):
    os.makedirs(folder := os.path.dirname(os.path.abspath(str(path))), exist_ok=True)
    handle, temp = tempfile.mkstemp(dir=folder, prefix='.exp-', suffix='.tmp')
    try:
        with os.fdopen(handle, 'w', encoding=encoding, newline='\n') as stream:
            stream.write(text)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def append_ledger(root, line):
    path, existing = ledger_path(root), LEDGER_HEADER
    if os.path.exists(path):
        with open(path, encoding='ascii', errors='replace') as handle:
            existing = handle.read().encode('ascii', 'replace').decode('ascii')
    write_atomic(path, existing + ('' if existing.endswith('\n') else '\n') + one_line(line) + '\n')
    return path


def validate_spec(spec, path):
    return core.validate_spec(spec, path, allowed_scorers=scoring.SCORERS)


def load_spec(spec_path):
    return core.load_spec(spec_path, allowed_scorers=scoring.SCORERS)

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
    reply, session = hive_team.parse_reply(stdout)
    return dict({'exit_code': code, 'reply': reply, 'arm': arm_name}, **({'session_id': session} if session else {}),
                **hive_team.parse_reply_meta(stdout))

def make_attempt_dir(root, exp_id):
    """Allocate a unique '<stamp>.partial' directory; existing attempts are never touched. Returns (final, partial)."""
    base = os.path.join(os.path.abspath(root), RESULTS_REL, exp_id + '_replies')
    os.makedirs(base, exist_ok=True)
    stamp, count = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ'), 0
    while True:
        final = os.path.join(base, stamp if not count else '%s-%d' % (stamp, count))
        if not os.path.exists(final):
            try:
                os.mkdir(final + '.partial')
                return final, final + '.partial'
            except FileExistsError:
                pass
        count += 1

def safe_rel(label):
    norm = os.path.normpath(label)
    unsafe = os.path.isabs(norm) or os.path.splitdrive(norm)[0] or norm.split(os.sep)[0] == '..'
    return os.path.basename(norm) if unsafe else norm

def run_case(runner, arm_name, spec, case, brief, workspace, rubric, rep=1, partial_dir=None):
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
    reply = result['reply'] if isinstance(result.get('reply'), str) else ''
    if partial_dir is not None:
        name = '%s_rep%d_%s.md' % (arm_name, rep, re.sub(r'[^A-Za-z0-9_.-]', '_', case['id']))
        write_atomic(os.path.join(partial_dir, name), reply, encoding='utf-8')
        record.update(reply_file=name, reply_chars=len(reply))
    if text_field(result.get('session_id')):
        record['session_id'] = result['session_id']
    if rubric is not None:
        record.update(score_reply_against_rubric(reply, rubric, scorer=spec.get('scorer') or 'anchor_v1',
                                                 case_id=case['id']))
    return record

def run_arm(spec, spec_path, arm_name, runner, rubric, rep=1, partial_dir=None):
    workspace, records = tempfile.mkdtemp(prefix='hive-exp-'), []
    try:
        for label, source in frozen_files(spec, spec_path).items():
            target = os.path.join(workspace, safe_rel(label))
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.copyfile(source, target)
        for case in spec['cases']:
            with open(os.path.join(workspace, safe_rel(case['brief'])), encoding='utf-8', errors='replace') as stream:
                brief = stream.read()
            records.append(run_case(runner, arm_name, spec, case, brief, workspace, rubric, rep, partial_dir))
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
    rubric = load_rubric(rubric_path, [item['id'] for item in spec['cases']]) if rubric_path else None
    check_version(spec, probe, 'before start')
    replies_dir, partial_dir = make_attempt_dir(root, spec['id'])
    samples, schedule = {name: [] for name in ARMS}, list(ARMS) * spec['repeats']
    for index, arm_name in enumerate(schedule):
        samples[arm_name].append(run_arm(spec, spec_path, arm_name, runner or default_runner, rubric,
                                         len(samples[arm_name]) + 1, partial_dir))
        check_version(spec, probe, 'after arm %d (%s)' % (index + 1, arm_name))
    if compute_spec_hash(spec, spec_path) != digest:
        raise ExperimentError(spec_path, 'SPEC_TAMPERED: frozen files changed during the run')
    evaluation = evaluate_range_separation(spec, samples['baseline'], samples['candidate'])
    os.replace(partial_dir, replies_dir)
    path = os.path.abspath(results_out or os.path.join(root, RESULTS_REL, spec['id'] + '_results.json'))
    report = {'verdict': evaluation['verdict'], 'exit_code': 0, 'id': spec['id'], 'sha256': digest,
              'claude_version': spec['claude_version'], 'schedule': schedule, 'samples': samples, 'results_path': path, 'replies_dir': replies_dir,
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
