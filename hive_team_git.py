'''Git workspace primitives of The Hive Peer Team, shared by hive_team.py: team/* branch guards, base branch
resolution, changed code and all changed files, filtered working-tree hashes, atomic round checkpoints, opt-in TCR revert and the Test-Count Ratchet merge.
TeamError carries the exit code of a usage or safety error.'''
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

TEAM_PREFIX = 'team/'
SCRATCH_PREFIX = '.scratchpad/'
CODE_EXTS = ('.py', '.ts', '.tsx', '.js', '.jsx', '.mjs')
GIT_TIMEOUT = 10
EXIT_USAGE = 2
FAILED_DIFF_RELATIVE = Path('.scratchpad') / 'last_failed_round.diff'
CHANGE_KINDS = ('behavioral', 'structural')
ENV_TEMPLATE_NAMES = ('.env.example', '.env.sample', '.env.template')


class TeamError(Exception):
    '''Usage or safety error reported as one POSIX line with its exit code.'''

    def __init__(self, message: str, code: int = EXIT_USAGE) -> None:
        super().__init__(message)
        self.code = code


def git(workspace: Path, *args: str, env: Optional[Dict[str, str]] = None) -> Tuple[int, str]:
    try:
        result = subprocess.run(['git', '-C', str(workspace)] + list(args), capture_output=True, text=True,
                                encoding='utf-8', errors='replace', timeout=GIT_TIMEOUT, env=env)
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)
    return result.returncode, (result.stdout or '') + (result.stderr if result.returncode else '')


def current_branch(workspace: Path) -> Optional[str]:
    for args in (('rev-parse', '--abbrev-ref', 'HEAD'), ('symbolic-ref', '--short', '-q', 'HEAD')):
        code, out = git(workspace, *args)
        if code == 0 and out.strip():
            return out.strip()
    return None


def is_team_branch(branch: Optional[str]) -> bool:
    return bool(branch) and str(branch).startswith(TEAM_PREFIX) and len(str(branch)) > len(TEAM_PREFIX)


def require_workspace(workspace: str) -> Path:
    path = Path(workspace).resolve()
    if not path.is_dir():
        raise TeamError('workspace directory not found: %s' % path)
    return path


def require_team_branch(workspace: Path, action: str) -> str:
    branch = current_branch(workspace)
    if not is_team_branch(branch):
        raise TeamError('PEER TEAM SAFETY: %s requires a team/* branch; %s is on %s'
                        % (action, workspace, branch or 'no git branch'))
    return str(branch)


def git_lines(workspace: Path, *args: str) -> List[str]:
    code, out = git(workspace, *args)
    return [line for line in out.splitlines() if line.strip()] if code == 0 else []


def changed_code_files(workspace: Path, base: Optional[str] = None) -> List[str]:
    '''Working-tree code changes; with base, also commits since base and untracked files outside .scratchpad/.'''
    names = git_lines(workspace, 'diff', '--name-only', 'HEAD')
    if base:
        names += git_lines(workspace, 'diff', '--name-only', base + '...HEAD')
        names += git_lines(workspace, 'ls-files', '--others', '--exclude-standard')
    paths = dict.fromkeys(str(workspace / name.strip()) for name in names
                          if name.strip().endswith(CODE_EXTS) and not name.startswith(SCRATCH_PREFIX))
    return [path for path in paths if os.path.isfile(path)]


def resolve_base(root: Path, base_branch: Optional[str]) -> str:
    '''Returns the explicit base branch, else main, else master, when that local branch exists.'''
    for name in [base_branch] if base_branch else ['main', 'master']:
        if git(root, 'rev-parse', '--verify', '--quiet', 'refs/heads/' + name)[0] == 0:
            return name
    raise TeamError('finish base branch not found in %s: %s' % (root, base_branch or 'main or master'))


def is_env_secret_name(relpath: str) -> bool:
    '''True for .env and .env.* secrets; .env.example, .env.sample and .env.template are templates.'''
    name = relpath.replace('\\', '/').rstrip('/').rsplit('/', 1)[-1].lower()
    return name == '.env' or (name.startswith('.env.') and name not in ENV_TEMPLATE_NAMES)


def outside_scratch(relpath: str) -> bool:
    return not (relpath.replace('\\', '/') + '/').startswith(SCRATCH_PREFIX)


def git_z(workspace: Path, *args: str) -> List[str]:
    code, out = git(workspace, *args)
    return [item for item in out.split('\0') if item] if code == 0 else []


def working_tree_changes(workspace: Path) -> List[str]:
    '''Modified, deleted, renamed and untracked paths outside .scratchpad/ from git status --porcelain.'''
    entries, names, index = git_z(workspace, 'status', '--porcelain', '-z', '--untracked-files=all'), [], 0
    while index < len(entries):
        names.append(entries[index][3:])
        if entries[index][:1] in ('R', 'C') and index + 1 < len(entries):
            index += 1
            names.append(entries[index])
        index += 1
    return [name for name in dict.fromkeys(names) if name and outside_scratch(name)]


def untracked_files(workspace: Path) -> List[str]:
    '''Untracked, non-ignored paths outside .scratchpad/ from git ls-files --others --exclude-standard.'''
    return [name for name in git_z(workspace, 'ls-files', '-z', '--others', '--exclude-standard')
            if outside_scratch(name)]


def all_changed_files(workspace: Path, base: str) -> List[str]:
    '''Repo-relative paths outside .scratchpad/ that differ from base: commits since base, working tree changes
    (deleted paths included) and untracked files.'''
    names = git_z(workspace, 'diff', '--name-only', '-z', '--no-renames', base + '...HEAD')
    names += working_tree_changes(workspace) + untracked_files(workspace)
    return [name for name in dict.fromkeys(names) if name and outside_scratch(name)]


def working_tree_hash(workspace: Path) -> Optional[str]:
    '''Exact git tree hash of the working tree filtered like checkpoint_round: a temporary index starts from HEAD,
    stages every working tree change outside .scratchpad/ except .env secrets and runs git write-tree. Returns None
    for a non-git folder or a failed git step; the temporary index is always removed.'''
    if git(workspace, 'rev-parse', '--git-dir')[0] != 0:
        return None
    folder = tempfile.mkdtemp(prefix='hive-tree-')
    env = dict(os.environ, GIT_INDEX_FILE=os.path.join(folder, 'index'))
    try:
        if git(workspace, 'rev-parse', '--verify', '--quiet', 'HEAD^{commit}')[0] == 0 and git(
                workspace, 'read-tree', 'HEAD', env=env)[0] != 0:
            return None
        paths = tuple(name for name in working_tree_changes(workspace) if not is_env_secret_name(name))
        if paths and git(workspace, 'add', '-A', '--', *paths, env=env)[0] != 0:
            return None
        code, out = git(workspace, 'write-tree', env=env)
        return out.strip() if code == 0 and out.strip() else None
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def head_tree(workspace: Path) -> Optional[str]:
    '''Returns the HEAD^{tree} hash, else None.'''
    code, out = git(workspace, 'rev-parse', 'HEAD^{tree}')
    return out.strip() if code == 0 and out.strip() else None


def checkpoint_round(workspace: Path, round_num: int, kind: str, verdict: str) -> Optional[str]:
    '''Commits the round changes outside .scratchpad/ and .env secrets as one atomic commit and returns its short
    SHA; returns None (no empty commit) when nothing is left to commit.'''
    paths = tuple(name for name in working_tree_changes(workspace) if not is_env_secret_name(name))
    if not paths:
        return None
    code, out = git(workspace, 'add', '-A', '--', *paths)
    if code == 0 and git(workspace, 'diff', '--cached', '--quiet', '--', *paths)[0] == 0:
        return None
    if code == 0:
        code, out = git(workspace, 'commit', '-q', '-m', 'team round-%02d [%s]: %s' % (round_num, kind, verdict),
                        '--', *paths)
    if code != 0:
        raise TeamError('checkpoint commit failed in %s: %s' % (workspace, ' '.join(out.split())[:200]), code=1)
    return git(workspace, 'rev-parse', '--short', 'HEAD')[1].strip()


def write_atomic(target: Path, text: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = target.with_name(target.name + '.tmp')
    staging.write_text(text, encoding='utf-8', newline='\n')
    os.replace(staging, target)


def new_file_patch(workspace: Path, name: str) -> str:
    try:
        lines = (workspace / name).read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        lines = []
    head = ['diff --git a/%s b/%s' % (name, name), 'new file mode 100644', '--- /dev/null', '+++ b/' + name,
            '@@ -0,0 +1,%d @@' % len(lines)]
    return '\n'.join(head + ['+' + line for line in lines]) + '\n'


def remove_and_prune(workspace: Path, name: str) -> None:
    '''Unlinks workspace/name and removes the empty folders it leaves behind, never the workspace itself.'''
    path = workspace / name
    try:
        path.unlink()
    except OSError:
        return
    folder = path.parent
    while folder != workspace and workspace in folder.parents:
        try:
            folder.rmdir()
        except OSError:
            return
        folder = folder.parent


def tcr_revert_round(workspace: Path, pre_untracked: Sequence[str]) -> Path:
    '''TCR revert of a failed round: archives the round diff to .scratchpad/last_failed_round.diff, restores tracked
    files to HEAD and removes untracked files created since pre_untracked. .scratchpad/ and .env secrets are never
    archived, reverted or removed.'''
    keep = set(pre_untracked)
    tracked = tuple(name for name in git_z(workspace, 'diff', '--name-only', '-z', '--no-renames', '--diff-filter=a',
                                           'HEAD') if outside_scratch(name) and not is_env_secret_name(name))
    fresh = [name for name in untracked_files(workspace) if name not in keep and not is_env_secret_name(name)]
    parts = [git(workspace, 'diff', '--no-renames', 'HEAD', '--', *tracked)[1]] if tracked else []
    target = workspace / FAILED_DIFF_RELATIVE
    write_atomic(target, ''.join(parts + [new_file_patch(workspace, name) for name in fresh]))
    if tracked:
        code, out = git(workspace, 'checkout', 'HEAD', '--', *tracked)
        if code != 0:
            raise TeamError('tcr revert failed in %s: %s' % (workspace, ' '.join(out.split())[:200]), code=1)
    for name in fresh:
        remove_and_prune(workspace, name)
    return target


def apply_test_ratchet(root: Path, files: Sequence[str], report: dict, base_ref: str) -> dict:
    '''Merges Test-Count Ratchet findings against base_ref into a PASS arbiter report; any finding forces FAIL. A
    report that already failed is returned unchanged, so its findings stay the root cause of the failure.'''
    if report.get('verdict') != 'PASS':
        return report
    import hive_arbiter
    found = [item['posix'] for item in hive_arbiter.check_test_ratchet(str(root), list(files), base_ref=base_ref)]
    if not found:
        return report
    return dict(report, verdict='FAIL', findings=[str(item) for item in report.get('findings') or []] + found)
