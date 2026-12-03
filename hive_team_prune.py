'''Safe worktree pruning brick of The Hive Peer Team: removes only clean, verified-merged, unlocked, non-active
team/* worktrees inside HIVE_ROOT/.worktrees without --force, archiving .scratchpad/ first. Stdlib only.'''
from __future__ import annotations

import datetime as dt
import json
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional

from hive_team_git import SCRATCH_PREFIX, TEAM_PREFIX, TeamError, current_branch, git, require_workspace
from hive_team_worktree import default_worktrees_root, detail_of, primary_root

PRUNABLE_SESSION_STATUSES = frozenset(('STOPPED', 'MERGED'))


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


def register_prune_parser(add_cmd, sub) -> None:
    tree = add_cmd(sub, 'worktree')
    tree.add_argument('slug')
    tree.add_argument('--worktrees-root', default=None)
    prune = add_cmd(sub, 'prune-worktrees')
    prune.add_argument('--base', default=None)
    prune.add_argument('--worktrees-root', default=None)
    prune.add_argument('--dry-run', action='store_true')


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
