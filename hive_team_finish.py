'''Finish brick of The Hive Peer Team: arbiter-verifies a team/* branch, runs the cross-file Test-Count Ratchet and
the full-repo regression suite on any change, gates the merge on a fresh peer review, records a live lesson and
merges.

hive_team.py re-exports record_lesson, merge_into_base and finish_team_branch. The session and arbiter wiring of
hive_team (load_session, save_session, default_arbiter, exit codes, status names) is resolved at call time, so this
brick has no top-level import cycle with hive_team.
'''
from __future__ import annotations

import importlib
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from hive_team_git import (SCRATCH_PREFIX, TeamError, all_changed_files, apply_test_ratchet, changed_code_files, git,
                          git_lines, head_tree, require_team_branch, require_workspace, resolve_base,
                          working_tree_hash)

Arbiter = Callable[[str, List[str]], dict]
SuiteRunner = Callable[[str, str, bool], dict]
SKIPPED_SUITE = {'verdict': 'SKIPPED', 'findings': [], 'warnings': [], 'skipped_count': 0}


def team():
    '''Returns the hive_team module, imported on first use to avoid a top-level import cycle.'''
    return importlib.import_module('hive_team')


def record_lesson(root: Path, topic: Optional[str], text: Optional[str], source: str,
                  live_root: Optional[Path]) -> Optional[dict]:
    if not topic or not text:
        return None
    import lessons_manager
    try:
        return lessons_manager.record_live_lesson(lessons_manager.normalize_project(root.name), topic, source, text,
                                                  root=live_root)
    except lessons_manager.LedgerError as exc:
        raise TeamError('finish lesson rejected: %s' % exc) from exc


def merge_into_base(root: Path, branch: str, base: str, result: Dict[str, object]) -> Tuple[int, dict]:
    '''Merges branch into base with --no-ff; a failed merge is aborted and the team branch is checked out again.'''
    host = team()
    code, out = git(root, 'checkout', base)
    if code == 0:
        code, out = git(root, 'merge', '--no-ff', branch, '-m', 'Merge %s into %s' % (branch, base))
        if code != 0 and git(root, 'rev-parse', '--verify', '--quiet', 'MERGE_HEAD')[0] == 0:
            git(root, 'merge', '--abort')
    if code != 0:
        git(root, 'checkout', branch)
        return host.EXIT_FAIL, dict(result, verdict='MERGE_FAILED', exit_code=host.EXIT_FAIL,
                                    detail=' '.join(out.split())[:200] or 'git merge failed')
    state = host.load_session(str(root))
    if state is not None:
        state['status'] = host.STATUS_MERGED
        host.save_session(str(root), state)
    return host.EXIT_OK, dict(result, verdict='MERGED', exit_code=host.EXIT_OK, merged=True)


def latest_review(root: Path, merge: bool) -> Tuple[str, Optional[str], bool]:
    '''(status, verdict, allow_edits) of the latest debate_log entry that reviewed the exact current tree (HEAD^{tree}
    on a clean merge, else the filtered working tree hash). Status is FRESH on a match, STALE when entries exist but
    none matches, else NONE. allow_edits is True unless the entry says strictly False (fail closed).'''
    state = team().load_session(str(root)) or {}
    log = [entry for entry in state.get('debate_log') or [] if isinstance(entry, dict)]
    if not log:
        return 'NONE', None, False
    tree = head_tree(root) if merge else working_tree_hash(root)
    fresh = [entry for entry in log if tree and entry.get('reviewed_tree') == tree]
    if not fresh:
        return 'STALE', None, False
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
    import hive_suite
    return hive_suite.run_suite(root, base, allow_test_deletion)


def finish_team_branch(workspace: str, merge: bool = False, base_branch: Optional[str] = None,
                       lesson_topic: Optional[str] = None, lesson_text: Optional[str] = None,
                       lesson_source: str = 'TEAM_DEBATE', arbiter: Optional[Arbiter] = None,
                       live_root: Optional[Path] = None, allow_test_deletion: bool = False,
                       suite_runner: Optional[SuiteRunner] = None,
                       override_disagreement: Optional[str] = None) -> Tuple[int, dict]:
    '''Arbiter-verifies a team/* branch against its base, records an optional live lesson and merges only on merge.
    Any change against base runs the Arbiter on changed code, the cross-file Test-Count Ratchet (unless
    allow_test_deletion) and the full-repo suite; a FAIL never merges. merge also needs a clean working tree outside
    .scratchpad/ and a FRESH read-only AGREE peer review (NO_PEER_DEBATE, STALE_PEER_REVIEW or PEER_DISAGREEMENT
    otherwise). override_disagreement (Alan's reason) lets only a FRESH non-AGREE or edit-round review merge.'''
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
    changed, files = all_changed_files(root, base), changed_code_files(root, base)
    result: Dict[str, object] = {'branch': branch, 'base_branch': base, 'merged': False}
    suite = dict(SKIPPED_SUITE)
    if changed:
        report = (arbiter or host.default_arbiter)(str(root), files) if files else {'verdict': 'PASS', 'findings': []}
        report = report if allow_test_deletion else apply_test_ratchet(root, files, report, base)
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
    review, peer_verdict, edit_round = latest_review(root, merge)
    result.update(peer_review=review, peer_verdict=peer_verdict, peer_review_allow_edits=edit_round)
    if merge and review != 'FRESH':
        return host.EXIT_FAIL, dict(result, verdict='NO_PEER_DEBATE' if review == 'NONE' else 'STALE_PEER_REVIEW',
                                    exit_code=host.EXIT_FAIL)
    if merge and (edit_round or peer_verdict != 'AGREE'):
        if not override:
            return host.EXIT_FAIL, dict(result, verdict='PEER_DISAGREEMENT', exit_code=host.EXIT_FAIL,
                                        detail=disagreement_detail(peer_verdict, edit_round))
        result.update(override_disagreement=override, overridden_verdict=peer_verdict,
                      override_lesson=record_override(root, override, peer_verdict, live_root))
    stat = git_lines(root, 'diff', '--stat', base + '...HEAD') + git_lines(root, 'diff', '--stat', 'HEAD')
    result.update(changed_files=files, diff_stat='\n'.join(stat[:host.DIFF_STAT_LINES]), arbiter_findings=[],
                  arbiter='PASS' if files else 'SKIPPED',
                  lesson_recorded=record_lesson(root, lesson_topic, lesson_text, lesson_source, live_root))
    if not merge:
        return host.EXIT_OK, dict(result, verdict='READY_FOR_MERGE', exit_code=host.EXIT_OK)
    return merge_into_base(root, branch, base, result)
