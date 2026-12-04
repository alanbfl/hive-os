'''Worktree brick of The Hive Peer Team: team/<slug> worktrees outside the live repo, linked-worktree and primary
checkout resolution, base cleanliness, cumulative base-to-HEAD diff inspection (changed files, changed lines, hunk
line ranges, security or verifier touches) and the fast-forward-only merge. Stdlib only.'''
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from hive_paths import resolve_hive_root
from hive_team_git import (CODE_EXTS, TEAM_PREFIX, TeamError, current_branch, git, git_z,
                           require_workspace, untracked_files, working_tree_changes)

__all__ = ('resolve_hive_root',)


def default_worktrees_root() -> Path:
    return resolve_hive_root(Path(__file__).resolve().parent) / '.worktrees'


DEFAULT_WORKTREES = default_worktrees_root()
HIVE_SECURITY_FILES = frozenset((
    'hive_arbiter.py', 'hive_paths.py', 'hive_test_ratchet.py', 'hive_test_integrity.py', 'hive_suite.py',
    'hive_suite_collect.py', 'hive_suite_parallel.py', 'ui_quality_gate.py', 'error_sanitizer.py',
    'hive_enforcer.py', 'hive_git_guard.py', 'hive_sterilization.py', 'hive_peer_mode.py', 'hive_worktree_guard.py',
    'hive_deploy_verbs.py', 'hive_loopback_http.py', 'hive_plain_report.py', 'hive_debate_gate.py',
    'hive_context_pack.py', 'hive_infra_truth.py', 'hive_redact.py', 'hive_shell_lex.py', 'hive_shell_text.py',
    'hive_ssh_probe.py', 'hive_deploy_gate.py', 'hive_deploy_safety.py',
    'hive_common.py', 'hive_project.py', 'hive_governance.py', 'hive_order_gates.py', 'hive_os_reconciler.py',
    'hive_team.py', 'hive_team_git.py', 'hive_team_finish.py', 'hive_team_worktree.py', 'hive_team_prune.py',
    'hive_team_audit.py', 'hive_order_hash.py', 'hive_peer_telemetry.py', 'hive_rate_limit.py', 'lessons_manager.py',
    'telemetry_db.py', 'stop_sentinel.py', 'hive_recall.py', 'hive_experiment_core.py', 'hive_pareto_gate.py'))
TEST_CONFIG_FILES = frozenset(('conftest.py', 'pytest.ini', '_git_fixtures.py'))
SECURITY_FILES = HIVE_SECURITY_FILES | TEST_CONFIG_FILES
RED_LINE_FILES = frozenset((
    'hive_peer_mode.py', 'hive_deploy_gate.py', 'hive_deploy_safety.py', 'hive_deploy_verbs.py',
    'hive_shell_lex.py', 'hive_shell_text.py', 'hive_loopback_http.py', 'hive_ssh_probe.py',
    'hive_enforcer.py', 'hive_worktree_guard.py', 'hive_git_guard.py', 'hive_common.py',
    'hive_order_gates.py', 'hive_order_hash.py', 'hive_sterilization.py', 'hive_project.py',
    'hive_governance.py', 'hive_recall.py', 'hive_team_finish.py', 'hive_team_worktree.py',
    'hive_team_audit.py', 'hive_team.py', 'hive_debate_gate.py', 'hive_team_git.py',
    'hive_rate_limit.py', 'hive_peer_telemetry.py', 'hive_team_prune.py', 'lessons_manager.py',
    'hive_arbiter.py', 'hive_paths.py', 'hive_context_pack.py', 'hive_infra_truth.py',
    'hive_plain_report.py', 'hive_redact.py', 'hive_test_ratchet.py', 'hive_test_integrity.py',
    'hive_suite.py', 'conftest.py', 'pytest.ini', '_git_fixtures.py', 'test_red_lines.py',
    'hive_experiment_core.py', 'hive_pareto_gate.py'))
SECURITY_SUFFIXES = ('.hive/suite.json',)
PROTECTED = ('main', 'master', 'head')
HUNK_RE = re.compile(r'^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@')
SLUG_RE = re.compile(r'[^a-z0-9_-]+')
DETAIL_CHARS = 200


def detail_of(text: str) -> str:
    return ' '.join((text or '').split())[:DETAIL_CHARS] or 'git failed'


def clean_slug(slug: str) -> str:
    value = (slug or '').strip().lower()
    value = value[len(TEAM_PREFIX):] if value.startswith(TEAM_PREFIX) else value
    value = re.sub(r'-{2,}', '-', SLUG_RE.sub('-', value)).strip('-_')
    if not value or value in PROTECTED:
        raise TeamError('invalid team slug %r: use [a-z0-9_-] and never main or master' % slug)
    return value


def git_dirs(root: Path) -> Tuple[Path, Path]:
    '''(git dir, common git dir) of root, both absolute.'''
    found = [git(root, 'rev-parse', flag) for flag in ('--git-dir', '--git-common-dir')]
    if any(code != 0 for code, _ in found):
        raise TeamError('not a git repository: %s' % root)
    first, second = ((Path(root) / out.strip()).resolve() for _, out in found)
    return first, second


def is_linked_worktree(root: Path) -> bool:
    git_dir, common = git_dirs(root)
    return git_dir != common


def primary_root(root: Path) -> Path:
    '''The primary live checkout that owns root (root itself unless root is a linked worktree).'''
    git_dir, common = git_dirs(root)
    return Path(root).resolve() if git_dir == common else common.parent


def base_dirty(primary: Path) -> List[str]:
    '''Modified, deleted and untracked paths of the primary checkout outside .scratchpad/.'''
    return working_tree_changes(primary)


def create_worktree(workspace: str, slug: str, worktrees_root: Optional[str] = None) -> dict:
    '''Creates branch team/<slug> in a new worktree outside the live repo; a dirty primary base is refused.'''
    primary = primary_root(require_workspace(workspace))
    dirty = base_dirty(primary)
    if dirty:
        raise TeamError('worktree refused: dirty base %s: %s' % (primary, ', '.join(dirty[:10])))
    name = clean_slug(slug)
    branch, base = TEAM_PREFIX + name, current_branch(primary)
    target = Path(worktrees_root) if worktrees_root else default_worktrees_root()
    target = (target / ('%s-%s' % (primary.name, name))).resolve()
    if target.exists() or git(primary, 'rev-parse', '--verify', '--quiet', 'refs/heads/' + branch)[0] == 0:
        raise TeamError('worktree refused: %s or branch %s already exists' % (target, branch))
    target.parent.mkdir(parents=True, exist_ok=True)
    code, out = git(primary, 'worktree', 'add', '-b', branch, str(target), 'HEAD')
    if code != 0:
        raise TeamError('git worktree add failed: %s' % detail_of(out), 1)
    return {'verdict': 'WORKTREE_CREATED', 'branch': branch, 'base_branch': base, 'worktree': str(target),
            'primary': str(primary), 'base_head': git(primary, 'rev-parse', 'HEAD')[1].strip()}


def is_hive_security_path(relpath: str) -> bool:
    path = relpath.replace('\\', '/')
    return path.rsplit('/', 1)[-1] in HIVE_SECURITY_FILES or path.endswith(SECURITY_SUFFIXES)


def is_security_path(relpath: str) -> bool:
    path = relpath.replace('\\', '/')
    return path.rsplit('/', 1)[-1] in SECURITY_FILES or path.endswith(SECURITY_SUFFIXES)


def is_red_line_path(relpath: str) -> bool:
    path = relpath.replace('\\', '/')
    return path.rsplit('/', 1)[-1] in RED_LINE_FILES


def parse_hunks(diff_text: str) -> Tuple[Dict[str, List[Tuple[int, int]]], int]:
    hunks: Dict[str, List[Tuple[int, int]]] = {}
    current, header, total = None, False, 0
    for line in diff_text.splitlines():
        if line.startswith('diff --git '):
            current, header = None, True
            continue
        if header and not line.startswith('@@'):
            if line.startswith('+++ b/'):
                current = line[6:]
                hunks.setdefault(current, [])
            continue
        header = False
        match = HUNK_RE.match(line)
        if match and current is not None:
            start, size = int(match.group(1)), int(match.group(2) if match.group(2) is not None else 1)
            hunks[current].append((start, start + max(size, 1) - 1))
        elif line[:1] in ('+', '-'):
            total += 1
    return hunks, total


def inspect_diff(root: Path, base: str) -> Dict[str, Any]:
    '''Cumulative base...HEAD diff: files, total changed lines, new-side hunk line ranges per file and the
    security or verifier files touched (security_arch is True when any exist).'''
    files = git_z(root, 'diff', '--name-only', '-z', '--no-renames', base + '...HEAD')
    code, out = git(root, 'diff', '-U0', '--no-renames', '--no-color', base + '...HEAD')
    hunks, total = parse_hunks(out if code == 0 else '')
    security = [name for name in files if is_security_path(name)]
    hive_security = [name for name in files if is_hive_security_path(name)]
    red_lines = [name for name in files if is_red_line_path(name)]
    return {'files': files, 'total_lines': total, 'hunks': hunks, 'security_files': security,
            'security_arch': bool(security), 'hive_security_files': hive_security,
            'hive_security_arch': bool(hive_security), 'red_line_files': red_lines,
            'red_line_change': bool(red_lines)}


def inspect_working_diff(root: Path, base: str) -> Dict[str, Any]:
    '''Working-tree diff against merge-base(base, HEAD) plus untracked code files, matching working_tree_hash.'''
    mb_code, mb_out = git(root, 'merge-base', base, 'HEAD')
    anchor = mb_out.strip() if mb_code == 0 and mb_out.strip() else base
    files = git_z(root, 'diff', '--name-only', '-z', '--no-renames', anchor)
    code, out = git(root, 'diff', '-U0', '--no-renames', '--no-color', anchor)
    hunks, total = parse_hunks(out if code == 0 else '')
    for rel in untracked_files(root):
        if rel not in files:
            files.append(rel)
        if rel.endswith(CODE_EXTS) and rel not in hunks:
            try:
                lines = len((root / rel).read_text(encoding='utf-8', errors='replace').splitlines())
            except OSError:
                lines = 1
            hunks[rel] = [(1, max(lines, 1))]
            total += max(lines, 1)
    security = [name for name in files if is_security_path(name)]
    hive_security = [name for name in files if is_hive_security_path(name)]
    red_lines = [name for name in files if is_red_line_path(name)]
    return {'files': files, 'total_lines': total, 'hunks': hunks, 'security_files': security,
            'security_arch': bool(security), 'hive_security_files': hive_security,
            'hive_security_arch': bool(hive_security), 'red_line_files': red_lines,
            'red_line_change': bool(red_lines)}


def merge_ff_only(root: Path, branch: str, base: str) -> Tuple[bool, str, str]:
    '''Fast-forwards base to branch in the primary live checkout; works from a regular checkout (HEAD ends on base)
    and from a linked worktree. Returns (ok, MERGED | DIRTY_BASE | STALE_PEER_REVIEW | MERGE_FAILED, detail);
    on any refusal the primary base is untouched.'''
    root = Path(root).resolve()
    primary = primary_root(root)
    dirty = base_dirty(primary)
    if dirty:
        return False, 'DIRTY_BASE', 'primary checkout %s has uncommitted changes: %s' % (primary, ', '.join(dirty[:10]))
    code, out = git(root, 'merge-base', '--is-ancestor', base, branch)
    if code == 1:
        return False, 'STALE_PEER_REVIEW', '%s is not an ancestor of %s: base drifted after review' % (base, branch)
    if code != 0:
        return False, 'MERGE_FAILED', detail_of(out)
    if primary == root:
        code, out = git(root, 'checkout', base)
        code, out = git(root, 'merge', '--ff-only', branch) if code == 0 else (code, out)
        if code != 0:
            git(root, 'checkout', branch)
    elif current_branch(primary) == base:
        code, out = git(primary, 'merge', '--ff-only', branch)
    else:
        tip = git(root, 'rev-parse', '--verify', branch)[1].strip()
        old = git(primary, 'rev-parse', '--verify', 'refs/heads/' + base)[1].strip()
        code, out = git(primary, 'update-ref', 'refs/heads/' + base, tip, old)
    if code != 0:
        return False, 'MERGE_FAILED', detail_of(out)
    return True, 'MERGED', ''
