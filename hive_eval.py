"""Anti-Obsolescence Engine CLI: weekly freshness audit, Golden Eval benchmark, A/B comparator, prompt ablation.

weekly-audit writes only when --stamp is passed (one atomic freshness stamp); compare and ablation never write. benchmark runs each Golden Eval case inside a temporary sandbox
with an isolated HIVE_TELEMETRY_DB and removes the sandbox even when a case or runner fails.
Diagnostics use PATH:LINE:COL: [SEVERITY] MSG.
Exit codes: 0 healthy, promoted or no-op; 1 action required, failed case or regression; 2 invalid input or abort.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
import time

import hive_doctor
import hive_eval_cases as cases
import hive_eval_experiment as experiments
import hive_retro
import hive_team

TOOL = 'hive_eval.py'
DIAG = '%s:%d:%d: [%s] %s'
ENV_DB = 'HIVE_TELEMETRY_DB'
DEFAULT_ROOT = os.environ.get('HIVE_ROOT') or hive_retro.DEFAULT_ROOT
DEFAULT_MODEL = 'sonnet'
LIVE_TIMEOUT = 900
MIN_SPEEDUP = 0.10
SCORE_KEYS = ('pass_rate', 'rollback_rate', 'duration_sec')
ABLATION_KEYS = ('pass_rate', 'rollback_rate', 'prompt_lines')
ABLATION_VERDICTS = {'PRUNE_FOSSIL': 'PRUNE_TO_FOSSIL_MARKERS'}
ENRICHER = 'l1_order_enricher'
STAMP_REL = os.path.join('.scratchpad', 'last_weekly_audit.json')
RETRO_WINDOW_DAYS = 14
META_KEYS = ('total_cost_usd', 'num_turns', 'usage')


class EvalError(Exception):
    """An input the engine cannot use; carries the path the POSIX ERROR diagnostic names."""

    def __init__(self, path, message):
        super().__init__(message)
        self.path = path


def diag(path, code, message):
    return DIAG % (cases.ascii_text(path), 1, 1, code, cases.ascii_text(message))


def weekly_audit(root, home, db_path=None, since_days=RETRO_WINDOW_DAYS):
    """Read-only freshness audit over hive_doctor, hive_retro (rolling since_days window; 0 reads all history),
    the claude CLI, the tier SSOT and prompt budgets."""
    root, home = os.path.abspath(root), os.path.abspath(home)
    if not os.path.isdir(root):
        raise EvalError(root, 'hive root is not a directory')
    db = os.path.abspath(hive_retro.resolve_db(root, db_path))
    try:
        retro = hive_retro.build_report(root, db, None, 2, 20, include_synthetic=False, since_days=since_days)
    except hive_retro.RetroError as exc:
        raise EvalError(exc.path, str(exc)) from exc
    doctor = hive_doctor.run_doctor(root, home)
    drift, prompts = cases.ssot_drift(home), cases.audit_prompts(home)
    recurring = retro['recurring_candidates']
    findings = list(doctor['findings']) + [
        diag('hive_retro.py', 'PROMOTE', 'kind=%s count=%d signature=%s' % (item['kind'], item['count'],
                                                                           item['signature'])) for item in recurring]
    due = experiments.check_experiment_freshness(root)
    findings += drift + prompts['over_budget'] + due
    healthy = doctor['verdict'] == 'PASS' and not recurring and not drift and not prompts['over_budget'] and not due
    return {'verdict': 'NO_OP_HEALTHY' if healthy else 'ACTION_REQUIRED', 'exit_code': 0 if healthy else 1,
            'root': root, 'home': home, 'db': db,
            'doctor': {'verdict': doctor['verdict'], 'score': doctor['score'], 'findings': len(doctor['findings'])},
            'retro': {'summary': retro['summary'], 'filtered_synthetic_runs': retro['filtered_synthetic_runs'],
                      'since_days': retro['since_days'],
                      'resolved_candidates_suppressed': retro['resolved_candidates_suppressed'],
                      'recurring_candidates': len(recurring)},
            'claude_cli': cases.probe_claude_version(), 'ssot_drift': drift,
            'prompt_budget': {'total_lines': prompts['total_lines'], 'over_budget': prompts['over_budget'],
                              'fossil_markers': len(prompts['fossil_markers']),
                              'gated_duplicates': len(prompts['gated_duplicates'])},
            'experiment_due': due, 'findings': findings, 'stamp_path': None}


def write_stamp(report):
    """Atomically write the compact ASCII freshness stamp to <root>/.scratchpad/last_weekly_audit.json."""
    path = os.path.join(report['root'], STAMP_REL)
    stamp = {'timestamp': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'), 'verdict': report['verdict'],
             'exit_code': report['exit_code'], 'findings_count': len(report['findings']), 'root': report['root']}
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    handle, temp = tempfile.mkstemp(dir=folder, prefix='.stamp-', suffix='.tmp')
    try:
        with os.fdopen(handle, 'w', encoding='ascii', newline='\n') as stream:
            stream.write(json.dumps(stamp, separators=(',', ':')) + '\n')
        os.replace(temp, path)
    except BaseException:
        if os.path.exists(temp):
            os.unlink(temp)
        raise
    return path


def sandbox_env(sandbox, home):
    """Secret-scrubbed child environment whose telemetry database lives inside the sandbox."""
    enricher = cases.load_module(ENRICHER, os.path.dirname(os.path.join(home, *cases.LAUNCHER_REL)))
    env = enricher.scrub_child_env(sandbox)
    env[ENV_DB] = os.path.join(sandbox, 'hive_telemetry.db')
    return env


def claude_runner(case, workdir, model, env, timeout):
    """Default live runner: one non-interactive claude -p JSON session confined to workdir; captures cost/turns."""
    claude = shutil.which('claude')
    if claude is None:
        raise OSError('claude CLI not found on PATH')
    proc = subprocess.run([claude, '-p', case['prompt'], '--output-format', 'json', '--model', model,
                           '--permission-mode', 'acceptEdits'],
                          cwd=workdir, env=env, capture_output=True, text=True, timeout=timeout)
    result: dict = {'exit_code': proc.returncode}
    result.update(hive_team.parse_reply_meta(proc.stdout or ''))
    return result


def runner_meta(result):
    """Optional total_cost_usd, num_turns and usage a runner returned, with type-checked values only."""
    kinds = {'total_cost_usd': (int, float), 'num_turns': int, 'usage': dict}
    return {key: result[key] for key in META_KEYS
            if isinstance(result.get(key), kinds[key]) and not isinstance(result[key], bool)}


def run_case(case, base, mode, model, ctx, runner, timeout):
    started, meta = time.monotonic(), {}
    if mode == 'dry-run':
        golden, broken = os.path.join(base, 'golden'), os.path.join(base, 'broken')
        cases.write_files(golden, case['golden'])
        cases.write_files(broken, case['broken'])
        golden_ok, golden_detail = cases.verify_case(case, golden, ctx)
        control_ok, control_detail = cases.verify_case(case, broken, ctx)
        passed, detail = golden_ok and not control_ok, 'golden: %s; control: %s' % (golden_detail, control_detail)
    else:
        os.makedirs(base)
        result = runner(case, base, model, ctx['env'], timeout)
        exit_code, meta = int(result.get('exit_code', 1)), runner_meta(result)
        if exit_code != 0:
            raise RuntimeError('runner exited %d on %s' % (exit_code, case['id']))
        passed, detail = cases.verify_case(case, base, ctx)
    return dict({'id': case['id'], 'name': case['name'], 'passed': passed, 'detail': cases.ascii_text(detail),
                 'duration_sec': round(time.monotonic() - started, 3)}, **meta)


def positive_repeats(raw):
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = 0
    if isinstance(raw, (bool, float)) or value < 1:
        raise ValueError('--repeats must be a positive integer, got %r' % (raw,))
    return value


def run_benchmark(mode='dry-run', model=DEFAULT_MODEL, case_spec=None, home=cases.HOME, runner=None,
                  timeout=LIVE_TIMEOUT, repeats=1):
    """Score the selected Golden Eval cases in a temporary sandbox; repeats > 1 aggregates independent runs."""
    repeats = positive_repeats(repeats)
    if repeats > 1:
        return repeat_benchmark(repeats, mode, model, case_spec, home, runner, timeout)
    selected = cases.select_cases(case_spec)
    sandbox = tempfile.mkdtemp()
    started, results, abort = time.monotonic(), [], None
    try:
        ctx = {'home': os.path.abspath(home), 'env': sandbox_env(sandbox, home)}
        for case in selected:
            results.append(run_case(case, os.path.join(sandbox, case['id']), mode, model, ctx,
                                    runner or claude_runner, timeout))
    except Exception as exc:
        abort = '%s: %s' % (type(exc).__name__, cases.ascii_text(exc))
    finally:
        shutil.rmtree(sandbox, ignore_errors=True)
    passed = sum(1 for item in results if item['passed'])
    total = len(selected)
    verdict = 'ABORT_FAILURE' if abort else ('PASS' if passed == total else 'FAIL')
    return {'verdict': verdict, 'exit_code': {'PASS': 0, 'FAIL': 1}.get(verdict, 2), 'mode': mode, 'model': model,
            'cases': results, 'total': total, 'passed': passed,
            'pass_rate': round(passed / total, 4) if total else 0.0,
            'rollback_rate': round((len(results) - passed) / total, 4) if total else 0.0,
            'duration_sec': round(time.monotonic() - started, 3), 'abort_reason': abort,
            'sandbox': sandbox, 'sandbox_cleaned': not os.path.exists(sandbox),
            'telemetry_db': os.path.join(sandbox, 'hive_telemetry.db')}


def repeat_benchmark(repeats, mode, model, case_spec, home, runner, timeout):
    """Run the benchmark repeats times (stopping at the first abort); report cost, turns and duration spread."""
    runs = []
    for _ in range(repeats):
        runs.append(run_benchmark(mode, model, case_spec, home, runner, timeout))
        if runs[-1]['verdict'] == 'ABORT_FAILURE':
            break
    verdicts = {item['verdict'] for item in runs}
    verdict = 'ABORT_FAILURE' if 'ABORT_FAILURE' in verdicts else ('PASS' if verdicts == {'PASS'} else 'FAIL')
    durations = [item['duration_sec'] for item in runs]
    flat = [dict(item, repeat=index + 1) for index, run in enumerate(runs) for item in run['cases']]
    return {'verdict': verdict, 'exit_code': {'PASS': 0, 'FAIL': 1}.get(verdict, 2), 'mode': mode, 'model': model,
            'repeats': repeats, 'repeat_runs': runs, 'cases': flat, 'total': sum(item['total'] for item in runs),
            'passed': sum(item['passed'] for item in runs),
            'pass_rate': round(sum(item['pass_rate'] for item in runs) / len(runs), 4),
            'rollback_rate': round(sum(item['rollback_rate'] for item in runs) / len(runs), 4),
            'total_cost_usd': round(sum(item.get('total_cost_usd', 0.0) for item in flat), 6),
            'num_turns': sum(item.get('num_turns', 0) for item in flat),
            'duration_sec': round(sum(durations) / len(durations), 3), 'duration_sec_min': min(durations),
            'duration_sec_max': max(durations),
            'abort_reason': next((item['abort_reason'] for item in runs if item['abort_reason']), None),
            'sandbox_cleaned': all(item['sandbox_cleaned'] for item in runs)}


def load_scorecard(path, keys):
    try:
        with open(path, encoding='utf-8') as handle:
            data = json.load(handle)
    except (OSError, ValueError) as exc:
        raise EvalError(path, 'unreadable scorecard: %s' % exc) from exc
    if not isinstance(data, dict):
        raise EvalError(path, 'scorecard must be a JSON object')
    for key in keys:
        if isinstance(data.get(key), bool) or not isinstance(data.get(key), (int, float)):
            raise EvalError(path, 'scorecard field %s must be a number' % key)
    return {key: float(data[key]) for key in keys}


def compare_scores(base, cand, min_speedup=MIN_SPEEDUP, ablation=False):
    """Deterministic A/B gate: regressions reject; improvements promote; ablations prune only unregressed lines."""
    regression = cand['pass_rate'] < base['pass_rate'] or cand['rollback_rate'] > base['rollback_rate']
    report = {'ablation': ablation, 'baseline': base, 'candidate': cand, 'exit_code': 1 if regression else 0}
    if ablation:
        removed = base['prompt_lines'] - cand['prompt_lines']
        report.update(lines_removed=int(removed),
                      verdict='KEEP_RULE' if regression else ('PRUNE_FOSSIL' if removed > 0 else 'NO_OP'))
        return report
    duration = base['duration_sec']
    speedup = (duration - cand['duration_sec']) / duration if duration > 0 else 0.0
    improved = (cand['pass_rate'] > base['pass_rate'] or cand['rollback_rate'] < base['rollback_rate']
                or speedup >= min_speedup)
    report.update(speedup=round(speedup, 4), min_speedup=min_speedup,
                  verdict='REJECT_REGRESSION' if regression else ('PROMOTE' if improved else 'NO_OP'))
    return report


def compare_files(baseline, candidate, min_speedup=MIN_SPEEDUP, ablation=False):
    keys = ABLATION_KEYS if ablation else SCORE_KEYS
    return compare_scores(load_scorecard(baseline, keys), load_scorecard(candidate, keys), min_speedup, ablation)


def sha256(path):
    with open(path, 'rb') as handle:
        return hashlib.sha256(handle.read()).hexdigest()


def simulate_strip(path, pattern):
    """Strip lines matching pattern from a temporary copy of path; the real file is only read."""
    if not os.path.isfile(path):
        raise EvalError(path, 'candidate file not found')
    try:
        regex = re.compile(pattern)
    except re.error as exc:
        raise EvalError(path, 'invalid --strip-pattern: %s' % exc) from exc
    before = sha256(path)
    with tempfile.TemporaryDirectory() as folder:
        copy = os.path.join(folder, os.path.basename(path))
        shutil.copy2(path, copy)
        with open(copy, encoding='utf-8', errors='replace', newline='') as handle:
            lines = handle.read().splitlines(keepends=True)
        kept = [line for line in lines if not regex.search(line)]
        with open(copy, 'w', encoding='utf-8', newline='') as handle:
            handle.write(''.join(kept))
        stripped = os.path.getsize(copy)
        original = sum(len(line.encode('utf-8')) for line in lines)
    return {'path': path, 'pattern': pattern, 'lines_before': len(lines), 'lines_after': len(kept),
            'lines_removed': len(lines) - len(kept), 'bytes_removed': original - stripped,
            'original_unchanged': sha256(path) == before}


def ablation(home, candidate_file=None, strip_pattern=None, baseline=None, candidate=None):
    """Read-only quarterly prompt-ablation inventory with an optional isolated strip simulation and verdict."""
    if bool(candidate_file) != bool(strip_pattern):
        raise EvalError(candidate_file or TOOL, '--candidate-file and --strip-pattern are required together')
    if bool(baseline) != bool(candidate):
        raise EvalError(baseline or candidate or TOOL, '--baseline and --candidate are required together')
    inventory = cases.audit_prompts(os.path.abspath(home))
    report = {'verdict': 'INVENTORY', 'exit_code': 0, 'inventory': inventory, 'simulation': None,
              'comparison': None}
    if candidate_file:
        report['simulation'] = simulate_strip(os.path.abspath(candidate_file), strip_pattern)
    if baseline:
        comparison = compare_files(baseline, candidate, ablation=True)
        report.update(comparison=comparison, exit_code=comparison['exit_code'],
                      verdict=ABLATION_VERDICTS.get(comparison['verdict'], comparison['verdict']))
    return report


def non_negative(raw):
    value = float(raw)
    if value < 0:
        raise argparse.ArgumentTypeError('must be >= 0')
    return value


def build_parser():
    parser = argparse.ArgumentParser(prog=TOOL, description='Hive Anti-Obsolescence Engine.')
    commands = parser.add_subparsers(dest='command', required=True)
    weekly = commands.add_parser('weekly-audit', help='read-only freshness audit')
    weekly.add_argument('--root', default=DEFAULT_ROOT)
    weekly.add_argument('--home', default=cases.HOME)
    weekly.add_argument('--db', default=None, help='telemetry database (opened read-only)')
    weekly.add_argument('--stamp', action='store_true', help='write <root>/.scratchpad/last_weekly_audit.json')
    weekly.add_argument('--since-days', type=hive_retro.non_negative_int, default=RETRO_WINDOW_DAYS,
                        dest='since_days', help='retro rolling window in days (0 reads all history)')
    bench = commands.add_parser('benchmark', help='run Golden Eval cases in an isolated sandbox')
    bench.add_argument('--mode', choices=('dry-run', 'live'), default='dry-run')
    bench.add_argument('--model', default=DEFAULT_MODEL)
    bench.add_argument('--cases', default=None, help='comma list of EV-XX IDs (default all)')
    bench.add_argument('--home', default=cases.HOME)
    bench.add_argument('--out', default=None, help='write the scorecard JSON to this path')
    bench.add_argument('--repeats', default='1', help='positive number of repeated benchmark runs (default 1)')
    compare = commands.add_parser('compare', help='A/B promotion gate over two scorecards')
    compare.add_argument('--baseline', required=True)
    compare.add_argument('--candidate', required=True)
    compare.add_argument('--min-speedup', type=non_negative, default=MIN_SPEEDUP, dest='min_speedup')
    compare.add_argument('--ablation', action='store_true')
    abl = commands.add_parser('ablation', help='read-only prompt-ablation inventory and simulation')
    abl.add_argument('--home', default=cases.HOME)
    abl.add_argument('--candidate-file', default=None, dest='candidate_file')
    abl.add_argument('--strip-pattern', default=None, dest='strip_pattern')
    abl.add_argument('--baseline', default=None)
    abl.add_argument('--candidate', default=None)
    exp = commands.add_parser('experiment', help='pre-registered measured experiments')
    exp.add_argument('action', choices=('register', 'run', 'evaluate', 'close'))
    for flag in ('--spec', '--root', '--results', '--lesson', '--lesson-project', '--lesson-topic'):
        exp.add_argument(flag, required=flag == '--spec',
                         default={'--root': DEFAULT_ROOT, '--lesson-project': 'GLOBAL'}.get(flag))
    exp.add_argument('--promote-lesson', action='store_true', dest='promote_lesson')
    for sub in (weekly, bench, compare, abl, exp):
        sub.add_argument('--json', action='store_true', dest='as_json')
    return parser


def dispatch(args):
    if args.command == 'weekly-audit':
        report = weekly_audit(args.root, args.home, args.db, args.since_days)
        if args.stamp:
            try:
                report['stamp_path'] = write_stamp(report)
            except OSError as exc:
                sys.stderr.write(diag(os.path.join(report['root'], STAMP_REL), 'WARNING',
                                      'stamp not written: %s' % exc) + '\n')
        return report
    if args.command == 'benchmark':
        try:
            report = run_benchmark(args.mode, args.model, args.cases, args.home, repeats=args.repeats)
        except ValueError as exc:
            raise EvalError(TOOL, str(exc)) from exc
        if args.out:
            with open(args.out, 'w', encoding='ascii', newline='\n') as handle:
                handle.write(json.dumps(report, indent=2) + '\n')
        return report
    if args.command == 'compare':
        return compare_files(args.baseline, args.candidate, args.min_speedup, args.ablation)
    if args.command == 'experiment':
        return experiment_action(args)
    return ablation(args.home, args.candidate_file, args.strip_pattern, args.baseline, args.candidate)


def experiment_action(args):
    """Dispatch experiment register, run, evaluate and close to the hive_eval_experiment brick."""
    if args.action == 'register':
        return experiments.register_experiment(args.spec, args.root)
    if args.action == 'run':
        return experiments.run_experiment(args.spec, args.root, results_out=args.results)
    if not args.results:
        raise EvalError(args.spec, 'RESULTS_REQUIRED: experiment %s needs --results' % args.action)
    if args.action == 'evaluate':
        spec, digest, evaluation = experiments.evaluate_results(args.spec, args.results, args.root)
        return {'verdict': evaluation['verdict'], 'exit_code': 0, 'id': spec['id'], 'sha256': digest,
                'evaluation': evaluation, 'experiment': 'id=%s %s' % (spec['id'], evaluation['reason'])}
    return experiments.close_experiment(args.spec, args.results, args.lesson, args.root, args.promote_lesson,
                                        args.lesson_project, args.lesson_topic)


def format_text(report):
    lines = list(report.get('findings', []))
    lines += ['%s %s passed=%s %s' % (item['id'], item['name'], item['passed'], item['detail'])
              for item in report.get('cases', [])]
    keys = ('pass_rate', 'rollback_rate', 'repeats', 'total_cost_usd', 'speedup', 'lines_removed', 'experiment',
            'abort_reason')
    summary = ' '.join('%s=%s' % (key, report[key]) for key in keys if report.get(key) is not None)
    lines.append(diag(TOOL, report['verdict'], summary or 'exit_code=%d' % report['exit_code']))
    return cases.ascii_text('\n'.join(lines))


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        report = dispatch(args)
    except (EvalError, experiments.ExperimentError) as exc:
        sys.stderr.write(diag(exc.path, 'ERROR', str(exc)) + '\n')
        return 2
    sys.stdout.write((json.dumps(report, indent=2) if args.as_json else format_text(report)) + '\n')
    if report['verdict'] == 'ABORT_FAILURE':
        sys.stderr.write(diag(TOOL, 'ERROR', 'benchmark aborted: %s' % report['abort_reason']) + '\n')
    return int(report['exit_code'])


if __name__ == '__main__':
    sys.exit(main())
