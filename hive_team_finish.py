'''Finish brick of The Hive Peer Team: gates a team/* branch on peer review (Lane A read-only AGREE or Lane B
Claude edit plus Gemini audit) BEFORE any verifier runs, then arbiter-verifies it, runs the cross-file Test-Count
Ratchet, the AST test-integrity anti-cheat and the full-repo regression suite, records a live lesson and fast-forward
merges.

hive_team.py re-exports record_lesson, merge_into_base and finish_team_branch. The session and arbiter wiring of
hive_team (load_session, save_session, default_arbiter, exit codes, status names) is resolved at call time, so this
brick has no top-level import cycle with hive_team. Verifiers load only from the directory holding this file.
'''
from __future__ import annotations

import importlib
import importlib.util
import sys
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import hive_peer_telemetry
import hive_team_audit
import hive_team_worktree
import lessons_manager
from hive_team_git import (SCRATCH_PREFIX, TeamError, all_changed_files, changed_code_files, git, git_lines, head_tree,
                          require_team_branch, require_workspace, resolve_base, working_tree_hash)

Arbiter = Callable[[str, List[str]], dict]
SuiteRunner = Callable[[str, str, bool], dict]
SKIPPED_SUITE = {'verdict': 'SKIPPED', 'findings': [], 'warnings': [], 'skipped_count': 0}
LIVE_DIR = Path(__file__).resolve().parent
VERIFIERS = ('hive_test_ratchet', 'hive_test_integrity', 'hive_suite', 'hive_arbiter')


def team():
    '''Returns the hive_team module, imported on first use to avoid a top-level import cycle.'''
    return importlib.import_module('hive_team')


def under(path: str, folder: Path) -> bool:
    try:
        Path(path or '.').resolve().relative_to(folder)
    except (OSError, ValueError):
        return False
    return True


def live_import(name: str, workspace: Path):
    '''Loads <LIVE_DIR>/<name>.py, never a same-named module from the workspace under review or the cwd.'''
    target = LIVE_DIR / (name + '.py')
    cached = sys.modules.get(name)
    if cached is not None and Path(getattr(cached, '__file__', None) or '').resolve() == target.resolve():
        return cached
    spec = importlib.util.spec_from_file_location(name, str(target))
    if spec is None or spec.loader is None:
        raise TeamError('verifier not found: %s' % target, 1)
    module, saved, previous = importlib.util.module_from_spec(spec), list(sys.path), cached
    sys.path[:] = [str(LIVE_DIR)] + [p for p in saved if p not in ('', '.') and Path(p).resolve() != LIVE_DIR
                                      and not under(p, workspace)]
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        if previous is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = previous
        raise
    finally:
        sys.path[:] = saved
    return module


def load_verifiers(workspace: Path) -> dict:
    return {name: live_import(name, Path(workspace).resolve()) for name in VERIFIERS}


def run_pareto_gate(root: Path, base: str, spec_path: str, results_path: str,
                    live_root: Optional[Path]) -> dict:
    '''Loads hive_experiment_core and hive_pareto_gate strictly from LIVE_DIR and verifies the experiment proof.'''
    live_import('hive_experiment_core', root)
    gate = live_import('hive_pareto_gate', root)
    return gate.verify_pareto_proof(str(root), base, spec_path, results_path, live_root=live_root)


def record_lesson(root: Path, topic: Optional[str], text: Optional[str], source: str,
                  live_root: Optional[Path], dry_run: bool = False) -> Optional[dict]:
    if not topic or not text:
        return None
    project_root = hive_team_worktree.primary_root(root)
    try:
        return lessons_manager.record_live_lesson(
            lessons_manager.normalize_project(project_root.name), topic, source, text,
            root=live_root, dry_run=dry_run, max_total_bytes=lessons_manager.MAX_ALL_PROJECTS_LIVE_BYTES)
    except lessons_manager.LedgerError as exc:
        raise TeamError('finish lesson rejected: %s' % exc) from exc


def merge_into_base(root: Path, branch: str, base: str, result: Dict[str, object]) -> Tuple[int, dict]:
    '''Fast-forwards base to branch (DIRTY_BASE, STALE_PEER_REVIEW or MERGE_FAILED leave base untouched).'''
    host = team()
    merged, verdict, detail = hive_team_worktree.merge_ff_only(root, branch, base)
    if not merged:
        return host.EXIT_FAIL, dict(result, verdict=verdict, exit_code=host.EXIT_FAIL, detail=detail)
    state = host.load_session(str(root))
    if state is not None:
        state['status'] = host.STATUS_MERGED
        host.save_session(str(root), state)
    return host.EXIT_OK, dict(result, verdict='MERGED', exit_code=host.EXIT_OK, merged=True)


def fresh_entries(root: Path, merge: bool) -> Tuple[str, List[dict]]:
    '''(status, entries) of the Lane A debate_log entries that reviewed the exact current tree (HEAD^{tree} on a
    clean merge, else the filtered working tree hash). Gemini audit entries are Lane B and never count here.'''
    state = team().load_session(str(root)) or {}
    log = [entry for entry in state.get('debate_log') or [] if isinstance(entry, dict)]
    if not log:
        return 'NONE', []
    tree = head_tree(root) if merge else working_tree_hash(root)
    fresh = [entry for entry in log if tree and entry.get('reviewed_tree') == tree and not entry.get('reviewer')]
    return ('FRESH', fresh) if fresh else ('STALE', [])


def latest_review(root: Path, merge: bool) -> Tuple[str, Optional[str], bool]:
    '''(status, verdict, allow_edits) of the latest fresh entry. Status is FRESH on a match, STALE when entries exist
    but none matches, else NONE. allow_edits is True unless the entry says strictly False (fail closed).'''
    status, fresh = fresh_entries(root, merge)
    if status != 'FRESH':
        return status, None, False
    return 'FRESH', str(fresh[-1].get('verdict')), fresh[-1].get('allow_edits') is not False


def peer_review(root: Path, merge: bool) -> Tuple[str, Optional[str]]:
    '''FRESH with the latest matching verdict, STALE when entries exist but none matches, else NONE.'''
    status, verdict, _ = latest_review(root, merge)
    return status, verdict


def disagreement_detail(verdict: Optional[str], allow_edits: bool) -> str:
    if allow_edits:
        return 'latest fresh review is an edit-round self-approval (allow_edits true, verdict %s)' % verdict
    return 'latest fresh review verdict is %s, not AGREE' % verdict


def record_override(root: Path, reason: str, verdict: Optional[str], live_root: Optional[Path]) -> Optional[dict]:
    text = 'Alan overrode peer verdict %s on %s for finish --merge: %s' % (verdict, root.name, reason)
    return record_lesson(root, 'peer-override-disagreement', text, 'ALAN', live_root)


def run_suite(root: str, base: str, allow_test_deletion: bool) -> dict:
    return live_import('hive_suite', Path(root).resolve()).run_suite(root, base, allow_test_deletion)


def gate_review(root: Path, base: str, override: Optional[str], result: dict,
                allow_red_line_change: bool = False) -> Optional[Tuple[int, dict]]:
    '''Merge gate that runs before any verifier. Returns a failure (code, result) or None when approved by Lane A
    (FRESH read-only AGREE with non-False hunk_citations_verified), Lane B (four guards) or an Alan override;
    red-line security files always require allow_red_line_change.'''
    host = team()
    review, verdict, edit_round = latest_review(root, True)
    last = (fresh_entries(root, True)[1] or [{}])[-1]
    result.update(peer_review=review, peer_verdict=verdict, peer_review_allow_edits=edit_round)

    def fail(code: str, detail: Optional[str] = None) -> Tuple[int, dict]:
        extra = {} if detail is None else {'detail': detail}
        return host.EXIT_FAIL, dict(result, verdict=code, exit_code=host.EXIT_FAIL, **extra)

    def red_line_check() -> Optional[Tuple[int, dict]]:
        diff = hive_team_worktree.inspect_diff(root, base)
        if diff.get('red_line_change') and not allow_red_line_change:
            return fail('RED_LINE_CHANGE', 'red-line security gate files touched require --allow-red-line-change: %s' % (
                ', '.join(diff['red_line_files'][:10])))
        return None
    if review == 'FRESH' and verdict == 'AGREE' and not edit_round:
        if last.get('hunk_citations_verified') is False:
            return fail('HOLLOW_REVIEW', 'latest read-only review lacks verified hunk citations')
        diff = hive_team_worktree.inspect_diff(root, base)
        if diff['hive_security_arch'] and not hive_team_audit.latest_opus_approved(
                fresh_entries(root, True)[1], head_tree(root)):
            return fail('SECURITY_ARCH', 'verifier or security files touched need a latest Opus read-only AGREE: %s' % (
                ', '.join(diff['hive_security_files'][:10])))
        return red_line_check()
    ok, code, detail = hive_team_audit.lane_b_eligible(root, base)
    if ok:
        result.update(lane='B')
        return red_line_check()
    if code != 'LANE_B_NOT_APPLICABLE':
        return fail(code, detail)
    if review != 'FRESH':
        return fail('NO_PEER_DEBATE' if review == 'NONE' else 'STALE_PEER_REVIEW')
    if not override:
        return fail('PEER_DISAGREEMENT', disagreement_detail(verdict, edit_round))
    rl = red_line_check()
    if rl is not None:
        return rl
    result.update(override_disagreement=override, overridden_verdict=verdict)
    return None


@hive_peer_telemetry.trace_finish
def finish_team_branch(workspace: str, merge: bool = False, base_branch: Optional[str] = None,
                       lesson_topic: Optional[str] = None, lesson_text: Optional[str] = None,
                       lesson_source: str = 'TEAM_DEBATE', arbiter: Optional[Arbiter] = None,
                       live_root: Optional[Path] = None, allow_test_deletion: bool = False,
                       suite_runner: Optional[SuiteRunner] = None,
                       override_disagreement: Optional[str] = None,
                       allow_red_line_change: bool = False,
                       experiment_spec: Optional[str] = None,
                       experiment_results: Optional[str] = None) -> Tuple[int, dict]:
    '''Verifies a team/* branch against its base, records an optional live lesson and merges only on merge. merge
    first needs a clean working tree outside .scratchpad/ and peer approval (NO_PEER_DEBATE, STALE_PEER_REVIEW,
    PEER_DISAGREEMENT, HOLLOW_REVIEW, RED_LINE_CHANGE or a Lane B code otherwise), so unreviewed branch code never
    executes. Optional paired experiment_spec/experiment_results enforce a closed PROMOTE Pareto proof bound to the
    branch before verifiers and suite run. Then any change runs the Arbiter, the Test-Count Ratchet and test
    integrity (unless allow_test_deletion) and the full-repo suite; a FAIL never merges.'''
    host = team()
    root = require_workspace(workspace)
    branch = require_team_branch(root, 'finish')
    base = resolve_base(root, base_branch)
    override = None
    if override_disagreement is not None:
        override = override_disagreement.strip()
        if not override:
            raise TeamError('finish --override-disagreement needs a non-empty reason')
    if (lesson_topic or lesson_text) and not ((lesson_topic or '').strip() and (lesson_text or '').strip()):
        raise TeamError('finish needs both --lesson-topic and --lesson-text to record a live lesson')
    status = git(root, 'status', '--porcelain')[1].splitlines() if merge else []
    dirty = [line[3:] for line in status if line.strip() and not line[3:].strip('"').startswith(SCRATCH_PREFIX)]
    if dirty:
        raise TeamError('finish --merge refused: uncommitted changes on %s: %s' % (branch, ', '.join(dirty[:10])))
    spec_arg = (experiment_spec or '').strip() or None
    results_arg = (experiment_results or '').strip() or None
    if bool(spec_arg) != bool(results_arg):
        raise TeamError('finish requires both --experiment-spec and --experiment-results together')
    changed, files = all_changed_files(root, base), changed_code_files(root, base)
    result: Dict[str, object] = {'branch': branch, 'base_branch': base, 'merged': False, 'expectation_changes': []}
    if merge:
        failure = gate_review(root, base, override, result, allow_red_line_change=allow_red_line_change)
        if failure:
            return failure
    else:
        review, peer_verdict, edit_round = latest_review(root, False)
        result.update(peer_review=review, peer_verdict=peer_verdict, peer_review_allow_edits=edit_round)
    if spec_arg and results_arg:
        pareto = run_pareto_gate(root, base, spec_arg, results_arg, live_root)
        result.update(pareto_gate=pareto.get('verdict'), pareto_code=pareto.get('code'),
                      pareto_experiment_id=pareto.get('experiment_id'), pareto_sha256=pareto.get('sha256'))
        if pareto.get('verdict') != 'PASS':
            return host.EXIT_FAIL, dict(result, verdict='PARETO_GATE_FAILED', exit_code=host.EXIT_FAIL,
                                        detail=str(pareto.get('detail') or 'pareto proof rejected'))
        result['pareto_bound_artifacts'] = list(pareto.get('bound_artifacts') or [])
    else:
        result['pareto_gate'] = 'SKIPPED'
    suite = dict(SKIPPED_SUITE)
    if changed:
        verifiers = load_verifiers(root)
        report = (arbiter or host.default_arbiter)(str(root), files) if files else {'verdict': 'PASS', 'findings': []}
        if report.get('verdict') == 'PASS' and not allow_test_deletion:
            found = [item['posix'] for item in verifiers['hive_arbiter'].check_test_ratchet(str(root), list(files),
                                                                                           base_ref=base)]
            report = dict(report, verdict='FAIL', findings=list(report.get('findings') or []) + found) if found \
                else report
        if report.get('verdict') == 'PASS' and files:
            integrity = verifiers['hive_test_integrity'].check_test_integrity(str(root), files, base,
                                                                              allow_test_deletion)
            result.update(expectation_changes=list(integrity['expectation_changes']))
            if integrity['findings']:
                report = dict(report, verdict='FAIL', findings=list(integrity['findings']))
        if report.get('verdict') != 'PASS':
            findings = [str(item) for item in report.get('findings') or []] or [
                'arbiter verdict %s' % report.get('verdict', 'missing')]
            return host.EXIT_FAIL, dict(result, verdict='ARBITER_FAILED', exit_code=host.EXIT_FAIL, arbiter='FAIL',
                                        arbiter_findings=findings)
        suite = (suite_runner or run_suite)(str(root), base, allow_test_deletion)
    result.update(arbiter='PASS' if files else 'SKIPPED', suite=suite.get('verdict'),
                  suite_findings=list(suite.get('findings') or []), suite_warnings=list(suite.get('warnings') or []),
                  skipped_count=suite.get('skipped_count', 0))
    if suite.get('verdict') not in ('PASS', 'NONE', 'SKIPPED'):
        return host.EXIT_FAIL, dict(result, verdict='SUITE_FAILED', exit_code=host.EXIT_FAIL)
    stat = git_lines(root, 'diff', '--stat', base + '...HEAD') + git_lines(root, 'diff', '--stat', 'HEAD')
    result.update(changed_files=files, diff_stat='\n'.join(stat[:host.DIFF_STAT_LINES]), arbiter_findings=[],
                  arbiter='PASS' if files else 'SKIPPED')
    # Dry-run lesson budget validation before merging so an invalid or over-budget lesson never merges.
    record_lesson(root, lesson_topic, lesson_text, lesson_source, live_root, dry_run=True)
    if not merge:
        result['lesson_recorded'] = record_lesson(root, lesson_topic, lesson_text, lesson_source, live_root)
        return host.EXIT_OK, dict(result, verdict='READY_FOR_MERGE', exit_code=host.EXIT_OK)
    code, merged_result = merge_into_base(root, branch, base, result)
    if code == host.EXIT_OK and merged_result.get('merged'):
        try:
            if merged_result.get('override_disagreement'):
                merged_result['override_lesson'] = record_override(
                    root, str(override), str(merged_result['overridden_verdict']), live_root)
            merged_result['lesson_recorded'] = record_lesson(root, lesson_topic, lesson_text, lesson_source, live_root)
        except TeamError as exc:
            merged_result['lesson_recorded'] = None
            merged_result['lesson_warning'] = str(exc)
    else:
        merged_result['lesson_recorded'] = None
    return code, merged_result


def register_finish_parser(add_command, sub, lesson_sources) -> None:
    '''Registers the finish subcommand flags on the CLI subparser so hive_team.py stays compact.'''
    finish = add_command(sub, 'finish')
    for flag in ('--allow-test-deletion', '--allow-red-line-change', '--merge'):
        finish.add_argument(flag, action='store_true')
    for flag in ('--base', '--lesson-topic', '--lesson-text', '--override-disagreement',
                 '--experiment-spec', '--experiment-results'):
        finish.add_argument(flag, default=None)
    finish.add_argument('--lesson-source', choices=lesson_sources, default='TEAM_DEBATE')
