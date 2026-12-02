"""Ref-target git guard: L0 never moves main or master of a Hive product subproject, the live scripts checkout or a
linked scripts-* worktree directly, from any branch; bypass subcommands (apply, am, worktree, stash, config, restore
--source, checkout <rev> -- <path>) are denied there too.

Shell statements are tokenized (quotes kept, comments stripped), so an argument such as `git log --grep commit` never
counts as a commit. Protected OS repositories, non-Hive repositories and non-git folders are never inspected."""
import fnmatch
import os
import re
import shlex
import subprocess
from collections import namedtuple

from hive_common import deny
from hive_peer_mode import (
    GIT_TIMEOUT, PEER_SCRIPT_PATH, git_branch_for_path, git_root, is_governance_doc, is_protected_path)
from hive_project import find_project_dir
from hive_sterilization import strip_shell_comments
from hive_worktree_guard import claims_scripts_worktree, is_live_scripts_repo

MAIN_NAMES = ('main', 'master')
DETACHED = 'HEAD'
OPERATOR_CHARS = ';&|'
GIT_EXECUTABLES = ('git', 'git.exe')
CD_VERBS = ('cd', 'chdir', 'pushd', 'sl', 'set-location', 'push-location')
GLOBAL_VALUE_FLAGS = ('-C', '-c', '--git-dir', '--work-tree', '--namespace', '--super-prefix', '--config-env')
STAGING_SUBCOMMANDS = ('add', 'rm', 'mv', 'stage')
HISTORY_SUBCOMMANDS = ('merge', 'cherry-pick', 'rebase', 'am', 'revert', 'filter-branch')
BRANCH_MOVE_FLAGS = frozenset(('-f', '-M', '-C', '-D', '-m', '-c', '-d', '--force', '--move', '--copy', '--delete'))
COMMIT_DENY_FLAGS = frozenset(('-a', '--all', '--amend', '-o', '--only', '-i', '--include', '--pathspec-from-file'))
COMMIT_VALUE_FLAGS = ('-m', '-F', '-c', '-C', '-t', '--message', '--file', '--reuse-message', '--reedit-message',
                      '--template', '--author', '--date', '--fixup', '--squash', '--cleanup', '--trailer')
PUSH_VALUE_FLAGS = ('-o', '--push-option', '--repo', '--receive-pack', '--exec')
PUSH_FORCE_FLAGS = frozenset(('-f', '--force', '--force-with-lease', '--force-if-includes'))
FETCH_VALUE_FLAGS = ('-s', '--strategy', '-X', '--strategy-option', '--depth', '--deepen', '-j', '--jobs', '-o',
                     '--server-option', '--upload-pack', '--shallow-since', '--shallow-exclude', '--negotiation-tip')
REBASE_VALUE_FLAGS = ('--onto', '-s', '--strategy', '-X', '--strategy-option', '-x', '--exec')
RESET_SAFE_REGEX = re.compile(r'^(?:head|@)(?:[~^]\d*)*$|^(?:refs/remotes/)?origin/(?:main|master)$')
REDIRECT_REGEX = re.compile(r'^\d?(?:>>?|<)(.*)$')
BYPASS_SUBCOMMANDS = frozenset(('apply', 'am', 'worktree', 'stash', 'config', 'restore'))
STASH_READ_ONLY = ('list', 'show')
CONFIG_VALUE_FLAGS = ('-f', '--file', '--blob', '--default', '--type')
CONFIG_WRITE_FLAGS = frozenset(('--add', '--unset', '--unset-all', '--replace-all', '--edit', '-e',
                                '--rename-section', '--remove-section'))
CONFIG_READ_FLAGS = frozenset(('--get', '--get-all', '--get-regexp', '--list', '-l', '--get-urlmatch'))
PIN_DENY_FLAGS = frozenset(('-b', '-B', '-c', '-C', '--orphan', '--detach', '-d', '--track', '-t', '--create',
                            '--force-create'))
ENV_ASSIGN_REGEX = re.compile(r'^[A-Za-z_]\w*=')
GUARD_HEAD = 'PEER TEAM REF-TARGET GUARD: '
GUARD_TAIL = (' main and master move only through python ' + PEER_SCRIPT_PATH + ' finish <workspace> --merge from a '
              'team/* branch; open one with hive_team.py branch <workspace> <slug>.')

Scope = namedtuple('Scope', 'repo branch chains_staging')

def statements(raw_cmdline):
    """Yields the words of every statement: comments stripped, quotes removed, split on ; & | (&&, ||) and newlines."""
    for line in strip_shell_comments(raw_cmdline).split('\n'):
        lexer = shlex.shlex(line, posix=True, punctuation_chars=OPERATOR_CHARS)
        lexer.whitespace_split, lexer.escape, lexer.commenters = True, '', ''
        try:
            words = list(lexer)
        except ValueError:
            words = line.split()
        current, skip = [], False
        for word in words + [';']:
            redirect = None if skip else REDIRECT_REGEX.match(word)
            if word and not word.strip(OPERATOR_CHARS):
                yield current
                current, skip = [], False
            elif skip:
                skip = False
            elif redirect:
                skip = not redirect.group(1)
            else:
                current.append(word)

def resolve_dir(workdir, target):
    return os.path.normpath(os.path.join(workdir, os.path.expanduser(target)))

def parse_git(workdir, args):
    """Skims global git options (repeated -C resolves cumulatively) and returns (workdir, subcommand, args)."""
    index = 0
    while index < len(args) and args[index].startswith('-'):
        name, eq, value = args[index].partition('=')
        takes_value = name in GLOBAL_VALUE_FLAGS and not eq
        value = (args[index + 1] if index + 1 < len(args) else '') if takes_value else value
        if value and name in ('-C', '--work-tree', '--git-dir'):
            path = resolve_dir(workdir, value)
            workdir = os.path.dirname(path) if name == '--git-dir' and path.lower().endswith('.git') else path
        index += 2 if takes_value else 1
    return (workdir, args[index].lower(), args[index + 1:]) if index < len(args) else None

def git_invocations(raw_cmdline, cwd):
    """Yields (workdir, subcommand, args) for every git run, following cd-style moves and -C flags."""
    workdir = cwd or os.getcwd()
    for words in statements(raw_cmdline):
        while words and ENV_ASSIGN_REGEX.match(words[0]):
            words = words[1:]
        verb = os.path.basename(words[0].replace('\\', '/')).lower() if words else ''
        if verb in CD_VERBS:
            targets = [arg for arg in words[1:] if not arg.startswith('-') and arg.lower() != '/d']
            workdir = resolve_dir(workdir, targets[0]) if targets else workdir
        elif verb in GIT_EXECUTABLES:
            invocation = parse_git(workdir, words[1:])
            if invocation:
                yield invocation

def has_git_commit_subcommand(raw_cmdline):
    """True only when a tokenized statement runs git (or git.exe) with the commit subcommand."""
    return any(sub == 'commit' for _, sub, _ in git_invocations(raw_cmdline, ''))

def split_args(args, value_flags=()):
    """Returns (flags, positionals, after_double_dash); short clusters expand and value-flag values are skipped."""
    flags, positionals, index = set(), [], 0
    while index < len(args):
        arg = args[index]
        index += 1
        if arg == '--':
            return flags, positionals, args[index:]
        if arg.startswith('--'):
            flags.add(arg.split('=', 1)[0])
            index += 1 if arg in value_flags else 0
        elif arg.startswith('-') and len(arg) > 1:
            for offset, letter in enumerate(arg[1:], start=2):
                flags.add('-' + letter)
                if '-' + letter in value_flags:
                    index += 0 if arg[offset:] else 1
                    break
        else:
            positionals.append(arg)
    return flags, positionals, []

def targets_main(ref):
    """True when a ref name or refspec glob covers refs/heads/main or refs/heads/master."""
    full = (ref or '').lower().lstrip('+')
    full = full if full.startswith('refs/') else 'refs/heads/' + full
    return any(fnmatch.fnmatchcase('refs/heads/' + name, full) for name in MAIN_NAMES)

def on_main(branch):
    return branch is None or branch == DETACHED or branch in MAIN_NAMES

def branch_violation(args, scope):
    flags, positionals, _ = split_args(args, ('-u', '--set-upstream-to'))
    moving = flags & BRANCH_MOVE_FLAGS
    renames = flags & {'-m', '-M', '--move'} and len(positionals) == 1 and on_main(scope.branch)
    if renames or (moving and any(targets_main(name) for name in positionals)):
        return f'git branch {" ".join(sorted(moving))} moves, copies or deletes main/master'
    return None

def update_ref_violation(args, scope):
    flags, positionals, _ = split_args(args, ('-m',))
    through_head = positionals[:1] == [DETACHED] and on_main(scope.branch)
    if '--stdin' in flags or through_head or any(targets_main(ref) for ref in positionals):
        return 'git update-ref targets main/master (by name, through HEAD, or hidden behind --stdin)'
    return None

def force_create_violation(args, names):
    for index, arg in enumerate(args):
        name, eq, value = arg.partition('=')
        if name in names and targets_main(value if eq else ''.join(args[index + 1:index + 2])):
            return f'force-create {arg} overwrites main/master'
    return None

def refspec_target_violation(args, _scope):
    specs = split_args(args, FETCH_VALUE_FLAGS)[1][1:]
    return next((f'refspec {spec} writes main/master' for spec in specs if targets_main(spec.partition(':')[2])), None)

def push_refspec_violation(spec, force, delete, branch):
    src, colon, dst = spec.lstrip('+').partition(':')
    dst = dst if colon else src
    if not targets_main(dst):
        return None
    if delete or force or (colon and not src) or spec.startswith('+'):
        return f'git push deletes or force-updates {dst}'
    source = (branch or '') if src in (DETACHED, '@') else src
    if not targets_main(source) or source.lower().rsplit('/', 1)[-1] != dst.lower().rsplit('/', 1)[-1]:
        return f'git push {spec} moves {dst} from a non-main source'
    return None

def push_violation(args, scope):
    flags, positionals, _ = split_args(args, PUSH_VALUE_FLAGS)
    if '--mirror' in flags:
        return 'git push --mirror overwrites main/master'
    force, delete = bool(flags & PUSH_FORCE_FLAGS), bool(flags & {'-d', '--delete'})
    if not positionals[1:]:
        implicit_main = on_main(scope.branch) or flags & {'--all', '--branches'}
        return 'git push force-updates main/master' if (force or delete) and implicit_main else None
    reasons = (push_refspec_violation(spec, force, delete, scope.branch) for spec in positionals[1:])
    return next((reason for reason in reasons if reason), None)

def rebase_violation(args, _scope):
    positionals = split_args(args, REBASE_VALUE_FLAGS)[1]
    return 'git rebase checks out and rewrites main/master' if any(targets_main(p) for p in positionals[1:]) else None

def reset_violation(args, _scope):
    target = ''.join(split_args(args)[1][:1])
    return f'git reset {target} moves main/master to a foreign commit' if target and not RESET_SAFE_REGEX.match(
        target.lower()) else None

def pull_violation(args, _scope):
    flags, positionals, _ = split_args(args, FETCH_VALUE_FLAGS)
    if '--ff-only' not in flags or flags & {'-r', '--rebase'}:
        return 'git pull on main/master runs only as git pull --ff-only'
    if positionals[:1] == ['.']:
        return 'git pull from the local repository (.) merges a local branch into main/master'
    foreign = [spec for spec in positionals[1:]
               if spec.startswith(':') or not all(map(targets_main, filter(None, spec.split(':'))))]
    return f'git pull --ff-only refspec {foreign[0]} brings a non-main source into main/master' if foreign else None

def staged_violation(repo):
    """Fails closed unless git diff --cached lists only governance documents."""
    try:
        result = subprocess.run(['git', '-C', repo, 'diff', '--cached', '--name-only', '--no-renames'],
                                capture_output=True, encoding='utf-8', errors='replace', timeout=GIT_TIMEOUT)
    except (OSError, subprocess.SubprocessError) as error:
        return f'git diff --cached failed ({type(error).__name__}); the staged set cannot be verified'
    if result.returncode != 0:
        return f'git diff --cached exited {result.returncode} ({result.stderr.strip()[:160]})'
    paths = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    foreign = [path for path in paths if not is_governance_doc(os.path.join(repo, path))]
    if foreign or not paths:
        return f'staged set {", ".join(foreign[:5]) or "is empty"}: a main/master commit carries governance docs only'
    return None

def commit_violation(args, scope):
    if scope.chains_staging:
        return 'git commit on main/master is chained with git add/rm/mv/stage'
    flags, positionals, pathspecs = split_args(args, COMMIT_VALUE_FLAGS)
    widening = sorted(flags & COMMIT_DENY_FLAGS) + (['<pathspec>'] if positionals or pathspecs else [])
    return f'git commit {" ".join(widening)} widens the staged set' if widening else staged_violation(scope.repo)

def config_violation(args):
    flags, positionals, _ = split_args(args, CONFIG_VALUE_FLAGS)
    if flags & CONFIG_WRITE_FLAGS or (not flags & CONFIG_READ_FLAGS and len(positionals) >= 2):
        return 'git config writes configuration (core.hooksPath, alias, fsmonitor or credential bypass)'
    return None

def bypass_violation(sub, args):
    """Reason when a subcommand bypasses the relay (patches, worktrees, stash, config, restore --source)."""
    flags, positionals, tail = split_args(args)
    if sub in ('apply', 'am'):
        return f'git {sub} applies patches outside the team/* relay'
    if sub == 'worktree' and positionals[:1] != ['list']:
        return 'git worktree mutates linked worktrees (only git worktree list is allowed)'
    if sub == 'stash' and positionals[:1] not in [[name] for name in STASH_READ_ONLY]:
        return 'git stash mutates the working tree (only git stash list and show are allowed)'
    if sub == 'config':
        return config_violation(args)
    if sub == 'restore' and any(flag == '-s' or ('--source'.startswith(flag) and len(flag) >= 4) for flag in flags):
        return 'git restore --source overwrites files from an arbitrary revision'
    if sub == 'checkout' and positionals and tail:
        return 'git checkout <revision> -- <pathspec> overwrites files from an arbitrary revision'
    return None

def live_pin_violation(sub, args):
    """The live scripts checkout stays on main/master: no branch creation, detach or switch away."""
    if sub not in ('checkout', 'switch'):
        return None
    flags, positionals, _ = split_args(args)
    if flags & PIN_DENY_FLAGS or any(name not in MAIN_NAMES for name in positionals):
        return f'git {sub} moves the live scripts checkout off main/master'
    return None

def guard_kind(repo):
    """'live', 'worktree' or 'product' for a guarded repository; None for exempt ones."""
    if is_live_scripts_repo(repo):
        return 'live'
    if claims_scripts_worktree(repo):
        return 'worktree'
    return None if is_protected_path(repo) or find_project_dir(repo) is None else 'product'

def guard_reason(kind, sub, args, scope):
    reason = bypass_violation(sub, args) or (live_pin_violation(sub, args) if kind == 'live' else None)
    if reason or sub not in GUARDED_SUBCOMMANDS:
        return reason
    return ref_violation(sub, args, scope)

ANY_BRANCH_CHECKS = {
    'branch': branch_violation, 'update-ref': update_ref_violation, 'fetch': refspec_target_violation,
    'checkout': lambda args, _scope: force_create_violation(args, ('-B', '--force-create')),
    'switch': lambda args, _scope: force_create_violation(args, ('-C', '--force-create')),
    'push': push_violation, 'rebase': rebase_violation,
    'pull': lambda args, scope: None if on_main(scope.branch) else refspec_target_violation(args, scope)}
MAIN_SCOPE_CHECKS = {'reset': reset_violation, 'pull': pull_violation, 'commit': commit_violation}
GUARDED_SUBCOMMANDS = frozenset(ANY_BRANCH_CHECKS) | frozenset(MAIN_SCOPE_CHECKS) | frozenset(HISTORY_SUBCOMMANDS)

def ref_violation(sub, args, scope):
    reason = ANY_BRANCH_CHECKS[sub](args, scope) if sub in ANY_BRANCH_CHECKS else None
    if reason or not on_main(scope.branch):
        return reason
    if sub in HISTORY_SUBCOMMANDS:
        return f'git {sub} rewrites main/master'
    return MAIN_SCOPE_CHECKS[sub](args, scope) if sub in MAIN_SCOPE_CHECKS else None

def scan(raw_cmdline, cwd):
    invocations = list(git_invocations(raw_cmdline, cwd))
    chains_staging = any(sub in STAGING_SUBCOMMANDS for _, sub, _ in invocations)
    switched = {}
    for workdir, sub, args in invocations:
        repo = git_root(workdir) if sub in GUARDED_SUBCOMMANDS | BYPASS_SUBCOMMANDS else None
        kind = guard_kind(repo) if repo else None
        if kind is None:
            continue
        branch = switched[repo] if repo in switched else git_branch_for_path(repo)
        reason = guard_reason(kind, sub, args, Scope(repo, branch, chains_staging))
        if reason:
            return deny(f'{GUARD_HEAD}{reason} in {repo} (branch {branch or "UNRESOLVED"}).{GUARD_TAIL}')
        if sub in ('checkout', 'switch'):
            switched[repo] = None  # a chained branch switch leaves the branch unknown: later statements fail closed
    return None

def git_main_guard_violation(raw_cmdline, cwd):
    """Deny decision when a git statement moves main or master of a Hive product subproject, else None."""
    try:
        return scan(raw_cmdline, cwd)
    except Exception as error:
        return deny(f'{GUARD_HEAD}guard error ({type(error).__name__}: {error}); the git command fails closed.')
