'''Shared fast git-repo template cloner for C:\\The_Hive\\scripts\\tests (stdlib only, zero assertions).

Builds each distinct base repository layout once per worker process inside pytest's own temp folder
(basetemp) using real git commands, strips Windows read-only attributes on .git files so cleanup
leaves zero artifacts, and hands each test an isolated real git repository via shutil.copytree.
Refuses to clone any template containing linked worktrees (.git/worktrees) or overwrite dest.
'''
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path
from typing import Dict, Mapping, Optional, Sequence, Tuple

GIT_IDENTITY: Tuple[Tuple[str, str], ...] = (
    ('user.name', 'Hive Test'),
    ('user.email', 'hive@test.invalid'),
    ('commit.gpgsign', 'false'),
    ('core.autocrlf', 'false'),
)
_CACHE_ROOT: Optional[Path] = None
_TEMPLATES: Dict[str, Tuple[Path, str]] = {}


def git(repo: Path, *args: str) -> str:
    '''Runs git -C <repo> <args> with check=True and returns stripped stdout.'''
    result = subprocess.run(
        ['git', '-C', str(repo)] + list(args),
        capture_output=True, text=True, check=True,
    )
    return result.stdout.strip()


def write(path: Path, text: str) -> None:
    '''Writes pure-ASCII LF text, creating parent directories as needed.'''
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='ascii', newline='\n')


def _make_writable(root: Path) -> None:
    '''Clears Windows read-only bits (e.g. .git/objects/*) so pytest/shutil cleanup never leaks.'''
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            target = os.path.join(dirpath, name)
            try:
                mode = os.stat(target).st_mode
                if not (mode & stat.S_IWRITE):
                    os.chmod(target, mode | stat.S_IWRITE)
            except OSError:
                continue


def _resolve_cache_root(dest: Path) -> Path:
    '''Picks pytest basetemp (or closest pytest-* ancestor) so cache stays shard-isolated and auto-cleaned.'''
    global _CACHE_ROOT
    if _CACHE_ROOT is not None and _CACHE_ROOT.is_dir():
        return _CACHE_ROOT
    anchor = dest.resolve()
    base: Optional[Path] = None
    for parent in anchor.parents:
        if parent.name == 'basetemp' or parent.name.startswith('pytest-'):
            base = parent
            break
    if base is None:
        base = anchor.parent.parent if len(anchor.parents) >= 2 else anchor.parent
    folder = base / ('_hive_git_tpl_%d' % os.getpid())
    folder.mkdir(parents=True, exist_ok=True)
    _CACHE_ROOT = folder
    return folder


def _template_key(files: Mapping[str, str], branch: str, extra_branches: Sequence[str],
                  exclude_scratchpad: bool, commits: Sequence[Mapping[str, str]]) -> str:
    payload = {
        'files': sorted((str(k), str(v)) for k, v in files.items()),
        'branch': branch,
        'extra_branches': list(extra_branches),
        'exclude_scratchpad': bool(exclude_scratchpad),
        'commits': [sorted((str(k), str(v)) for k, v in step.items()) for step in commits],
    }
    raw = json.dumps(payload, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()[:20]


def _init_template(tpl: Path, files: Mapping[str, str], branch: str, extra_branches: Sequence[str],
                   exclude_scratchpad: bool, commits: Sequence[Mapping[str, str]]) -> str:
    '''Creates a real git repository on main using standard git commands and returns HEAD^{tree} SHA.'''
    tpl.mkdir(parents=True, exist_ok=True)
    for relpath, text in files.items():
        write(tpl / relpath, text)
    subprocess.run(['git', 'init', '-q', '-b', 'main', str(tpl)], check=True, capture_output=True)
    for key, value in GIT_IDENTITY:
        git(tpl, 'config', key, value)
    if exclude_scratchpad:
        write(tpl / '.git' / 'info' / 'exclude', '.scratchpad/\n')
    if files:
        git(tpl, 'add', '-A')
        git(tpl, 'commit', '-q', '-m', 'init')
        for name in extra_branches:
            if name and name != 'main':
                git(tpl, 'branch', name)
        if branch and branch != 'main':
            if branch in extra_branches:
                git(tpl, 'checkout', '-q', branch)
            else:
                git(tpl, 'checkout', '-q', '-b', branch)
        for step in commits:
            for relpath, text in step.items():
                write(tpl / relpath, text)
            git(tpl, 'add', '-A')
            git(tpl, 'commit', '-q', '-m', 'edit')
        tree_sha = git(tpl, 'rev-parse', 'HEAD^{tree}')
    else:
        tree_sha = ''
    _make_writable(tpl)
    return tree_sha


def clone_from_template(template: Path, dest: Path) -> Path:
    '''Copies a clean git template into dest; refuses linked worktrees or existing dest.'''
    if (template / '.git' / 'worktrees').exists():
        raise ValueError('refusing to clone template containing linked worktrees: %s' % template)
    if dest.exists():
        raise FileExistsError('clone destination already exists: %s' % dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(template, dest)
    return dest.resolve()


def clone_repo(
    dest: Path,
    files: Optional[Mapping[str, str]] = None,
    branch: str = 'main',
    extra_branches: Sequence[str] = (),
    exclude_scratchpad: bool = False,
    commits: Sequence[Mapping[str, str]] = (),
    cache_root: Optional[Path] = None,
) -> Path:
    '''Returns an independent real git repo at dest cloned from a cached template (0 git spawns on cache hit).'''
    return clone_repo_with_tree(dest, files, branch, extra_branches, exclude_scratchpad, commits, cache_root)[0]


def _marker_path(folder: Path, key: str) -> Path:
    return folder / ('tpl_' + key + '.ready')


def _valid_tree_sha(text: str, expect_tree: bool) -> bool:
    if not expect_tree:
        return text == ''
    return len(text) == 40 and all(ch in '0123456789abcdef' for ch in text.lower())


def _write_marker_atomic(marker: Path, tree_sha: str) -> None:
    fd, tmp_name = tempfile.mkstemp(dir=str(marker.parent), prefix='.ready-', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='ascii', newline='\n') as handle:
            handle.write(tree_sha + '\n')
        os.replace(tmp_name, marker)
    except BaseException:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _ensure_template(
    folder: Path,
    key: str,
    base_files: Mapping[str, str],
    branch: str,
    extra_branches: Sequence[str],
    exclude_scratchpad: bool,
    commits: Sequence[Mapping[str, str]],
) -> Tuple[Path, str]:
    '''Builds or reuses a verified template repo under folder; rebuilds any incomplete template cleanly.'''
    tpl = folder / ('tpl_' + key)
    marker = _marker_path(folder, key)
    expect_tree = bool(base_files)
    if marker.is_file() and (tpl / '.git').is_dir():
        cached_sha = marker.read_text(encoding='ascii', errors='replace').strip()
        if _valid_tree_sha(cached_sha, expect_tree):
            return tpl, cached_sha
    if tpl.exists():
        _make_writable(tpl)
        shutil.rmtree(tpl)
    if marker.exists():
        marker.unlink()
    tree_sha = _init_template(tpl, base_files, branch, extra_branches, exclude_scratchpad, commits)
    _write_marker_atomic(marker, tree_sha)
    return tpl, tree_sha


def clone_repo_with_tree(
    dest: Path,
    files: Optional[Mapping[str, str]] = None,
    branch: str = 'main',
    extra_branches: Sequence[str] = (),
    exclude_scratchpad: bool = False,
    commits: Sequence[Mapping[str, str]] = (),
    cache_root: Optional[Path] = None,
) -> Tuple[Path, str]:
    '''Like clone_repo, also returning the pre-computed HEAD^{tree} SHA of the template (0 git spawns on cache hit).'''
    base_files = dict(files or {})
    key = _template_key(base_files, branch, extra_branches, exclude_scratchpad, commits)
    if cache_root is not None:
        folder = Path(cache_root)
        folder.mkdir(parents=True, exist_ok=True)
        tpl, tree_sha = _ensure_template(folder, key, base_files, branch, extra_branches, exclude_scratchpad, commits)
        return clone_from_template(tpl, dest), tree_sha
    cached = _TEMPLATES.get(key)
    if (
        cached is not None
        and (cached[0] / '.git').is_dir()
        and _marker_path(cached[0].parent, key).is_file()
        and _valid_tree_sha(cached[1], bool(base_files))
    ):
        return clone_from_template(cached[0], dest), cached[1]
    folder = _resolve_cache_root(dest)
    tpl, tree_sha = _ensure_template(folder, key, base_files, branch, extra_branches, exclude_scratchpad, commits)
    _TEMPLATES[key] = (tpl, tree_sha)
    return clone_from_template(tpl, dest), tree_sha


def clone_empty_repo(dest: Path, cache_root: Optional[Path] = None) -> Path:
    '''Returns an empty git-initialized directory (no commits) cloned from a cached template.'''
    return clone_repo(dest, files={}, branch='main', cache_root=cache_root)


def repo_fingerprint(repo: Path) -> Tuple[str, str, str, str, str]:
    '''Logical repo state (HEAD, refs, status+ignored, local config, worktrees) for RO module fixture teardown.'''
    return (
        git(repo, 'rev-parse', 'HEAD'),
        git(repo, 'for-each-ref'),
        git(repo, 'status', '--porcelain', '--ignored'),
        git(repo, 'config', '--local', '--list'),
        git(repo, 'worktree', 'list', '--porcelain'),
    )
