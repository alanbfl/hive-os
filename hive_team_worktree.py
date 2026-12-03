'''Worktree brick of The Hive Peer Team: team/<slug> worktrees outside the live repo, linked-worktree and primary
checkout resolution, base cleanliness, cumulative base-to-HEAD diff inspection (changed files, changed lines, hunk
line ranges, security or verifier touches) and the fast-forward-only merge. Stdlib only.'''
from __future__ import annotations

import datetime as dt
import json
import re
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from hive_paths import resolve_hive_root
from hive_team_git import (CODE_EXTS, SCRATCH_PREFIX, TEAM_PREFIX, TeamError, current_branch, git, git_z,
                           require_workspace, untracked_files, working_tree_changes)

__all__ = ('resolve_hive_root',)


def default_worktrees_root() -> Path:
    return resolve_hive_root(Path(__file__).resolve().parent) / '.worktrees'


DEFAULT_WORKTREES = default_worktrees_root()
HIVE_SECURITY_FILES = frozenset((
    'hive_arbiter.py', 'hive_paths.py', 'hive_test_ratchet.py', 'hive_test_integrity.py', 'hive_suite.py',
    'ui_quality_gate.py', 'error_sanitizer.py',
    'hive_enforcer.py', 'hive_git_guard.py', 'hive_sterilization.py', 'hive_peer_mode.py', 'hive_worktree_guard.py',
    'hive_deploy_verbs.py', 'hive_loopback_http.py', 'hive_plain_report.py',
    'hive_shell_lex.py', 'hive_shell_text.py', 'hive_ssh_probe.py', 'hive_deploy_gate.py',
    'hive_common.py', 'hive_project.py', 'hive_governance.py', 'hive_order_gates.py', 'hive_os_reconciler.py',
    'hive_team.py', 'hive_team_git.py', 'hive_team_finish.py', 'hive_team_worktree.py', 'hive_team_audit.py',
    'hive_order_hash.py', 'hive_peer_telemetry.py', 'hive_rate_limit.py', 'lessons_manager.py', 'telemetry_db.py',
    'stop_sentinel.py', 'hive_recall.py'))
TEST_CONFIG_FILES = frozenset(('conftest.py', 'pytest.ini'))
SECURITY_FILES = HIVE_SECURITY_FILES | TEST_CONFIG_FILES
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
    return {'files': files, 'total_lines': total, 'hunks': hunks, 'security_files': security,
            'security_arch': bool(security), 'hive_security_files': hive_security,
            'hive_security_arch': bool(hive_security)}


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
    return {'files': files, 'total_lines': total, 'hunks': hunks, 'security_files': security,
            'security_arch': bool(security), 'hive_security_files': hive_security,
            'hive_security_arch': bool(hive_security)}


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


def _parse_worktree_porcelain(raw: str) -> List[Dict[str, Any]]:
    entries: List[Dict[str, Any]] = []
    current: Dict[str, Any] = {}
    for line in (raw or '').splitlines() + ['']:
        if not line.strip():
            if current.get('path'):
                entries.append(current)
            current = {}
        elif line.startswith('worktree '):
            current['path'] = line[9:].strip()
        elif line.startswith('branch '):
            ref = line[7:].strip()
            current['branch'] = ref[len('refs/heads/'):] if ref.startswith('refs/heads/') else ref
        elif line == 'locked' or line.startswith('locked '):
            current['locked'] = True
        elif line == 'detached':
            current['detached'] = True
    return entries


def _under_root_no_symlink(candidate: Path, allowed_root: Path) -> bool:
    try:
        resolved_root = allowed_root.resolve()
        candidate.resolve().relative_to(resolved_root)
        cur = candidate
        while True:
            if cur.is_symlink():
                return False
            if cur.resolve() == resolved_root:
                return True
            if cur.parent == cur:
                return False
            cur = cur.parent
    except (OSError, ValueError):
        return False


PRUNABLE_SESSION_STATUSES = frozenset(('STOPPED', 'MERGED'))


def _session_blocks_prune(wt_path: Path) -> Optional[str]:
    '''Allows prune only when no session file exists or its status is strictly STOPPED or MERGED.'''
    session_file = wt_path / '.scratchpad' / 'team_session.json'
    if not session_file.is_file():
        return None
    try:
        data = json.loads(session_file.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return 'SESSION_UNREADABLE'
    status = data.get('status') if isinstance(data, dict) else None
    if status not in PRUNABLE_SESSION_STATUSES:
        return 'ACTIVE_OR_PAUSED_SESSION:' + str(status or 'UNKNOWN')
    return None


def _has_dirty_outside_scratchpad(wt_path: Path) -> Optional[str]:
    code, out = git(wt_path, 'status', '--porcelain', '--untracked-files=all')
    if code != 0:
        return 'STATUS_FAILED'
    for line in out.splitlines():
        if len(line) < 4:
            continue
        rel = line[3:].strip().strip('"').replace('\\', '/')
        if ' -> ' in rel:
            rel = rel.split(' -> ', 1)[1].strip('"')
        if rel and not rel.startswith(SCRATCH_PREFIX) and rel != '.scratchpad':
            return 'DIRTY_WORKTREE'
    return None


def _archive_scratchpad(wt_path: Path, primary: Path) -> Optional[str]:
    src = wt_path / '.scratchpad'
    if not src.is_dir():
        return None
    has_files = any(src.rglob('*'))
    dest: Optional[Path] = None
    if has_files:
        stamp = dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        dest = primary / '.scratchpad' / 'worktree_archive' / (wt_path.name + '_' + stamp)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src, dest, dirs_exist_ok=True)
    shutil.rmtree(src)
    return str(dest) if dest is not None else None


def prune_merged_worktrees(workspace: str, worktrees_root: Optional[str] = None, base: Optional[str] = None,
                           dry_run: bool = False) -> Dict[str, Any]:
    '''Safely removes clean, verified-merged team/* linked worktrees inside HIVE_ROOT/.worktrees without --force.'''
    primary = primary_root(require_workspace(workspace))
    base_ref = base or current_branch(primary) or 'main'
    if git(primary, 'rev-parse', '--verify', '--quiet', base_ref)[0] != 0:
        raise TeamError('base ref not found for prune: %s' % base_ref)
    allowed_root = (Path(worktrees_root) if worktrees_root else default_worktrees_root()).resolve()
    code, raw = git(primary, 'worktree', 'list', '--porcelain')
    if code != 0:
        raise TeamError('git worktree list failed: %s' % detail_of(raw), 1)
    removed: List[Dict[str, str]] = []
    skipped: List[Dict[str, str]] = []
    archived: List[str] = []
    for entry in _parse_worktree_porcelain(raw):
        wt_path = Path(entry['path'])
        branch = str(entry.get('branch') or '')
        if wt_path.exists() and wt_path.resolve() == primary.resolve():
            continue
        if not wt_path.exists():
            skipped.append({'path': str(wt_path), 'branch': branch, 'reason': 'MISSING_PATH'})
            continue
        if not _under_root_no_symlink(wt_path, allowed_root):
            skipped.append({'path': str(wt_path), 'branch': branch, 'reason': 'OUTSIDE_WORKTREES_ROOT'})
            continue
        if entry.get('locked'):
            skipped.append({'path': str(wt_path), 'branch': branch, 'reason': 'LOCKED'})
            continue
        if entry.get('detached') or not branch.startswith(TEAM_PREFIX):
            skipped.append({'path': str(wt_path), 'branch': branch, 'reason': 'NOT_TEAM_BRANCH'})
            continue
        session_block = _session_blocks_prune(wt_path)
        if session_block:
            skipped.append({'path': str(wt_path), 'branch': branch, 'reason': session_block})
            continue
        dirty_block = _has_dirty_outside_scratchpad(wt_path)
        if dirty_block:
            skipped.append({'path': str(wt_path), 'branch': branch, 'reason': dirty_block})
            continue
        if git(primary, 'merge-base', '--is-ancestor', branch, base_ref)[0] != 0:
            skipped.append({'path': str(wt_path), 'branch': branch, 'reason': 'UNMERGED_OR_SQUASHED'})
            continue
        if dry_run:
            removed.append({'path': str(wt_path), 'branch': branch})
            continue
        saved = _archive_scratchpad(wt_path, primary)
        if saved:
            archived.append(saved)
        rm_code, rm_out = git(primary, 'worktree', 'remove', str(wt_path))
        if rm_code != 0:
            skipped.append({'path': str(wt_path), 'branch': branch, 'reason': 'REMOVE_FAILED: ' + detail_of(rm_out)})
            continue
        br_code, br_out = git(primary, 'branch', '-d', branch)
        note = '' if br_code == 0 else ('branch_delete_skipped: ' + detail_of(br_out))
        removed.append({'path': str(wt_path), 'branch': branch, 'note': note} if note else {'path': str(wt_path), 'branch': branch})
    verdict = 'DRY_RUN' if dry_run else ('PRUNED' if removed else 'NO_OP')
    return {'verdict': verdict, 'base_branch': base_ref, 'dry_run': dry_run,
            'removed': removed, 'skipped': skipped, 'archived': archived}
