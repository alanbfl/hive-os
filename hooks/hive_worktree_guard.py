"""Worktree brick: linked scripts-* worktree verification, live scripts checkout detection, active EDITING lock and
protected evidence file and shell guards. Every git, symlink or JSON failure fails closed."""
import fnmatch
import json
import os
import re
import subprocess
import sys

from hive_common import default_hive_root, deny, fold
from hive_sterilization import APPROVED_HELPER_PATHS, HELPER_RUN_REGEX, strip_shell_comments

GIT_TIMEOUT = 3
TEAM_PREFIX = 'team/'
WORKTREE_PREFIX = 'scripts-'
WORKTREES_FOLDER = '.worktrees'
SESSION_RELATIVE = os.path.join('.scratchpad', 'team_session.json')
EDITING = 'EDITING'
CODE_EXTS = ('.py', '.pyw', '.pyi', '.js', '.jsx', '.mjs', '.cjs', '.ts', '.tsx', '.sh', '.ps1', '.bat', '.cmd')
GIT_PRIVATE_ENV = ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_COMMON_DIR', 'GIT_INDEX_FILE')
GITDIR_REGEX = re.compile(r'gitdir:\s*(.+)$')
SCRATCH_FILES = ('budget_state.json', 'statusline_snapshot.json', 'proactive_alerts.json', 'claude_quota.json')
KNOWLEDGE_FILES = ('live_memory.md', 'lessons.md')
LEDGER_FILE = 'experiments.md'
TELEMETRY_DB = 'hive_telemetry.db'
TELEMETRY_SUFFIXES = ('-wal', '-shm', '-journal')
EVIDENCE_NAMES = SCRATCH_FILES + KNOWLEDGE_FILES + (LEDGER_FILE, TELEMETRY_DB) + tuple(
    TELEMETRY_DB + suffix for suffix in TELEMETRY_SUFFIXES)
EVIDENCE_REGEX = re.compile(
    r'budget_state\.json|statusline_snapshot\.json|proactive_alerts\.json|claude_quota\.json|hive_telemetry\.db|'
    r'live_memory\.md|lessons\.md|experiments\.md|'
    r'(?:budget|status|proact|hive_t|live_m|lesson|experi)[^\s\\/"\']*~\d|\bclaude~\d', re.IGNORECASE)
TOKEN_REGEX = re.compile(r'"[^"]*"|\'[^\']*\'|\S+')
PIPELINE_END_REGEX = r'[;&\n]'
SHELL_EXEC_REGEX = re.compile(r'[<>(){}`]')
READ_ONLY_VERBS = ('get-content', 'cat', 'type', 'select-string')
GLOB_CHARS = '*?['
EDIT_LOCK_REASON = ("PEER TEAM EDIT ROUND LOCK: Claude owns the active edit round (.scratchpad/team_session.json "
                    "status EDITING) in this repository; direct file writes by Gemini are forbidden until it ends. ")
EVIDENCE_REASON = ("PROTECTED EVIDENCE: budget_state.json, statusline_snapshot.json, proactive_alerts.json, "
                   "hive_telemetry.db*, LIVE_MEMORY.md and LESSONS.md are machine-owned and never written directly. "
                   "Read them with Get-Content, cat, type or Select-String without redirection. Details: ")
LEDGER_REASON = ("EXPERIMENT LEDGER GATE: .agents/knowledge/EXPERIMENTS.md changes (pre-registration or closure) "
                 "need Alan's explicit approval. Details: ")


def hive_root(os_name=None):
    return os.environ.get('HIVE_ROOT') or default_hive_root(os_name)


def live_scripts_dir():
    """Live scripts checkout, read at call time: hive_peer_mode.HIVE_SCRIPTS_DIR, else the environment, else default."""
    module = sys.modules.get('hive_peer_mode')
    return (getattr(module, 'HIVE_SCRIPTS_DIR', None) or os.environ.get('HIVE_SCRIPTS_DIR')
            or os.path.join(hive_root(), 'scripts'))


def canon(path):
    return os.path.normcase(os.path.realpath(str(path)))


def is_under(path, folder):
    return (canon(path) + os.sep).startswith(canon(folder) + os.sep)

def find_git_root(path):
    folder = os.path.abspath(str(path))
    if not os.path.isdir(folder):
        folder = os.path.dirname(folder)
    while True:
        if os.path.exists(os.path.join(folder, '.git')):
            return folder
        parent = os.path.dirname(folder)
        if parent == folder:
            return None
        folder = parent


def is_live_scripts_repo(repo):
    """True when the git root repo is the live HIVE_SCRIPTS_DIR checkout."""
    return bool(repo) and canon(repo) == canon(live_scripts_dir())


def run_git(repo, *args):
    """Stripped stdout of a successful git run in repo, else None (error, timeout, empty output)."""
    env = {key: value for key, value in os.environ.items() if key not in GIT_PRIVATE_ENV}
    try:
        result = subprocess.run(['git', '-C', str(repo)] + list(args), capture_output=True, text=True,
                                timeout=GIT_TIMEOUT, env=env)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() or None if result.returncode == 0 else None


def linked_gitdir(repo):
    """Resolved gitdir of a regular .git pointer file, else None (directory, symlink, unreadable or malformed)."""
    pointer = os.path.join(str(repo), '.git')
    if os.path.islink(pointer) or not os.path.isfile(pointer):
        return None
    try:
        with open(pointer, encoding='utf-8') as handle:
            lines = [line.strip() for line in handle.read(4096).splitlines() if line.strip()]
    except (OSError, ValueError):
        return None
    match = GITDIR_REGEX.match(lines[0]) if len(lines) == 1 else None
    if not match:
        return None
    target = match.group(1).strip()
    return os.path.normpath(target if os.path.isabs(target) else os.path.join(str(repo), target))


def points_into_live(repo):
    gitdir = linked_gitdir(repo)
    return gitdir is not None and is_under(gitdir, os.path.join(live_scripts_dir(), '.git', 'worktrees'))


def in_scripts_zone(path):
    """True for any path under HIVE_ROOT/.worktrees/scripts-*."""
    base = canon(os.path.join(hive_root(), WORKTREES_FOLDER))
    target = canon(path)
    inside = (target + os.sep).startswith(base + os.sep)
    return inside and target[len(base):].lstrip(os.sep).split(os.sep)[0].startswith(WORKTREE_PREFIX)


def claims_scripts_worktree(path):
    """True when path lies in the scripts-* worktree zone or in a worktree linked to the live scripts repository."""
    try:
        root = find_git_root(path)
        return in_scripts_zone(path) or (root is not None and points_into_live(root))
    except (OSError, ValueError):
        return True


def verify_scripts_worktree(path):
    root = find_git_root(path)
    if root is None or is_live_scripts_repo(root):
        return False
    real = os.path.realpath(root)
    if os.path.normcase(os.path.dirname(real)) != canon(os.path.join(hive_root(), WORKTREES_FOLDER)):
        return False
    if not os.path.basename(real).lower().startswith(WORKTREE_PREFIX) or not points_into_live(root):
        return False
    common = run_git(root, 'rev-parse', '--git-common-dir')
    if common is None or canon(os.path.join(root, common)) != canon(os.path.join(live_scripts_dir(), '.git')):
        return False
    branch = run_git(root, 'rev-parse', '--abbrev-ref', 'HEAD')
    return bool(branch) and branch.startswith(TEAM_PREFIX) and len(branch) > len(TEAM_PREFIX)


def is_verified_scripts_worktree(path):
    """True only for a linked worktree of the live scripts repo directly under HIVE_ROOT/.worktrees as scripts-* on
    team/*; any failure returns False."""
    try:
        return bool(path) and verify_scripts_worktree(path)
    except (OSError, ValueError):
        return False


def edit_lock_decision(target):
    """Deny while the repository holding target runs an EDITING session or holds an unreadable team_session.json
    (the latter only for executable code and linked worktrees); None otherwise."""
    try:
        root = find_git_root(target) if target else None
        session_path = os.path.join(root, SESSION_RELATIVE) if root else None
        if not session_path or not os.path.exists(session_path):
            return None
        try:
            with open(session_path, encoding='utf-8-sig') as handle:
                session = json.load(handle)
        except (OSError, ValueError):
            session = None
        if isinstance(session, dict):
            if str(session.get('status')).upper() == EDITING:
                return deny(EDIT_LOCK_REASON + 'direct write of ' + str(target) + ' is forbidden.')
            return None
        if str(target).lower().endswith(CODE_EXTS) or linked_gitdir(root) is not None:
            return deny(EDIT_LOCK_REASON + 'team_session.json is unreadable, so ' + str(target) + ' fails closed.')
        return None
    except Exception as error:
        return deny(EDIT_LOCK_REASON + 'guard error (' + type(error).__name__ + '); ' + str(target) + ' fails closed.')


def evidence_kind(path):
    """'machine' for machine-owned evidence files, 'ledger' for EXPERIMENTS.md, else None."""
    parts = fold(os.path.abspath(str(path))).split('/')
    name = parts[-1].split(':')[0].rstrip(' .')
    parent = parts[-2].rstrip(' .') if len(parts) > 1 else ''
    grand = parts[-3] if len(parts) > 2 else ''
    if name == TELEMETRY_DB or (name.startswith(TELEMETRY_DB + '-') and name[len(TELEMETRY_DB):] in TELEMETRY_SUFFIXES):
        return 'machine'
    if parent == '.scratchpad' and name in SCRATCH_FILES:
        return 'machine'
    if (grand, parent) == ('.agents', 'knowledge'):
        return 'machine' if name in KNOWLEDGE_FILES else 'ledger' if name == LEDGER_FILE else None
    return None


def evidence_file_decision(target):
    """deny for machine-owned evidence files, force_ask for EXPERIMENTS.md, else None."""
    kind = evidence_kind(target) if target else None
    if kind == 'machine':
        return deny(EVIDENCE_REASON + 'direct write of ' + str(target) + ' is forbidden.')
    if kind == 'ledger':
        return {'decision': 'force_ask', 'reason': LEDGER_REASON + 'direct write of ' + str(target) + '.'}
    return None


def references_evidence(segment):
    if EVIDENCE_REGEX.search(segment):
        return True
    for token in TOKEN_REGEX.findall(segment):
        name = re.split(r'[\\/]', token.strip('"\''))[-1].lower()
        if any(char in name for char in GLOB_CHARS) and any(fnmatch.fnmatchcase(known, name)
                                                           for known in EVIDENCE_NAMES):
            return True
    return False


def is_approved_helper_run(segment):
    match = re.match(HELPER_RUN_REGEX, segment.strip(), flags=re.IGNORECASE)
    script = next((group for group in match.groups() if group is not None), '') if match else ''
    return bool(script) and fold(script) in {fold(path) for path in APPROVED_HELPER_PATHS}


def is_read_only_viewer(segment):
    tokens = [token.strip('"\'') for token in TOKEN_REGEX.findall(segment)]
    return bool(tokens) and re.split(r'[\\/]', tokens[0])[-1].lower() in READ_ONLY_VERBS


def evidence_shell_violation(raw_cmdline):
    """Denies a shell pipeline naming a protected evidence file or EXPERIMENTS.md unless every segment is a read-only
    viewer or an approved Hive helper run, with no redirection or subexpression."""
    cmd = strip_shell_comments(raw_cmdline)
    for pipeline in re.split(PIPELINE_END_REGEX, cmd):
        if not references_evidence(pipeline):
            continue
        safe = all(is_approved_helper_run(part) or is_read_only_viewer(part) for part in pipeline.split('|') if part.strip())
        if SHELL_EXEC_REGEX.search(pipeline) or not safe:
            return deny(EVIDENCE_REASON + 'command ' + ' '.join(pipeline.split())[:200] + ' may mutate it.')
    return None
