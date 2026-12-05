"""Peer Team brick: team/* branch write unlock, OS and Tier-1 protection, hive_team.py command gating, debate
record (team_session.json, peer_reply.md) write and shell protection, and the legacy l1_launcher.py gate for product
code and unreviewed <remote_rollback> orders."""
import fnmatch
import importlib.util
import json
import os
import re
import subprocess

from hive_common import deny, fold
from hive_deploy_safety import park_or_ask
from hive_order_gates import block_texts, declared_targets
from hive_worktree_guard import (
    claims_scripts_worktree, edit_lock_decision, evidence_file_decision,
    is_verified_scripts_worktree)
from hive_sterilization import HELPER_RUN_REGEX, HIVE_SCRIPTS_DIR, STATEMENT_END_REGEX, strip_shell_comments

TEAM_BRANCH_PREFIX = 'team/'
PEER_SCRIPT_NAME = 'hive_team.py'
PEER_SCRIPT_PATH = os.path.join(HIVE_SCRIPTS_DIR, PEER_SCRIPT_NAME)
SESSION_RELATIVE = os.path.join('.scratchpad', 'team_session.json')
GIT_TIMEOUT = 2
DEAD_LOOP_LIMIT = 3
ACTIVE = 'ACTIVE'
AUTONOMOUS = 'autonomous'
PAUSED_STATUSES = ('PAUSED_LIMIT', 'PAUSED_DEAD_LOOP', 'PAUSED_RATE_LIMIT', 'PAUSED_WEEKLY_CAP')
TIER_1_NAMES = ('gemini.md', 'infrastructure.yml', '.env.global', 'docker-compose.yml')
ENV_TEMPLATE_NAMES = ('.env.example', '.env.sample', '.env.template')
PROTECTED_HOME_DIRS = ('.gemini', '.claude', '.ssh')
ALLOW_EDITS_FLAG = '--allow-edits'
MERGE_FLAG = '--merge'
ALLOW_TEST_DELETION_FLAG = '--allow-test-deletion'
ALLOW_RED_LINE_FLAG = '--allow-red-line-change'
FINISH_COMMAND = 'finish'
TOKEN_REGEX = re.compile(r'"[^"]*"|\'[^\']*\'|\S+')
SAFETY_REASON = ("PEER TEAM SAFETY: hive_team.py --allow-edits and autonomous mode run only on a verified team/* git "
                 "branch. main, master, detached HEAD and non-git folders stay protected. Details: ")
BREAKER_REASON = ("PEER TEAM AUTONOMOUS BREAKER: the autonomous loop is paused for Alan (round cap reached or "
                  "3 identical arbiter errors). Approve this relay edit explicitly or restart the session. Details: ")
MERGE_REASON = ("PEER TEAM MERGE GATE: hive_team.py finish --merge merges a team/* branch into main or master "
                "and always needs Alan's explicit confirmation, even inside an active autonomous session. "
                "Details: ")
OVERRIDE_FLAG = '--override-disagreement'
OVERRIDE_REASON = ("PEER TEAM DISAGREEMENT OVERRIDE: hive_team.py finish --merge --override-disagreement merges past a "
                   "FRESH peer review that did not return a read-only AGREE and always needs Alan's explicit "
                   "confirmation, even inside an active autonomous session. ")
MERGE_SAFETY_REASON = ("PEER TEAM SAFETY: hive_team.py finish --merge runs only on a verified team/* git branch. "
                       "Details: ")
TEST_DELETION_REASON = ("PEER TEAM TEST RATCHET: hive_team.py --allow-test-deletion lets a round delete or disable "
                        "existing tests and always needs Alan's explicit approval, even inside an active autonomous "
                        "session. Details: ")
RED_LINE_REASON = ("PEER TEAM RED-LINE GATE: hive_team.py --allow-red-line-change permits merging changes to Hive OS "
                   "red-line security gates and always needs Alan's explicit approval. Details: ")
ORDERS_RELATIVE = os.path.join('.scratchpad', 'l1_orders.txt')
GOVERNANCE_DOC_NAMES = ('claude.md', 'agents.md', 'idea.md', 'tasks.md', 'audit.md')
GOVERNANCE_RULES_MARKER = '/.claude/rules/'
PEER_WORKFLOW_DENY_HEAD = 'PEER TEAM WORKFLOW ENFORCEMENT: '
PEER_WORKFLOW_REASON = ("l1_launcher.py is reserved for OS scripts (~/.gemini, ~/.claude, " + HIVE_SCRIPTS_DIR + "), Tier-1 "
                        "files, Mode 1 governance onboarding, and Phase 2 remote deploys carrying <remote_rollback>. "
                        "Product work runs on a team/* branch: python " + PEER_SCRIPT_PATH + " branch {workspace} <slug>, "
                        "then collaborate with Claude via python " + PEER_SCRIPT_PATH + " discuss {workspace}. "
                        "Product targets in {orders}: {targets}.")
PROTECTED_PEER_REASON = ("OS/TIER-1 PROTECTION: hive_team.py --allow-edits, autonomous mode, --allow-test-deletion "
                         "and finish --merge never run on ~/.gemini, ~/.claude, " + HIVE_SCRIPTS_DIR + " or Tier-1 "
                         "paths, even inside a git repository on a team/* branch. Change OS code through a Variant D "
                         "l1_orders.txt run by l1_launcher.py. Details: ")
DEBATE_RECORD_NAMES = ('team_session.json', 'peer_reply.md', 'discuss_attempts.json', 'deploy_ledger.jsonl',
                       'last_failure.posix')
DEBATE_RECORD_DIR = '.scratchpad'
DEBATE_RECORD_REGEX = re.compile(
    r'team_session\.json|peer_reply\.md|discuss_attempts\.json|deploy_ledger\.jsonl|last_failure\.posix|'
    r'(?:team_s|peer_r|discus|deploy|last_f)[^\s\\/"\']*~\d', re.IGNORECASE)
PIPELINE_END_REGEX = r'[;&\n]'
SHELL_EXEC_REGEX = re.compile(r'[<>(){}`]')
READ_ONLY_VERBS = ('get-content', 'cat', 'type', 'select-string')
GLOB_CHARS = ('*', '?', '[')
DEBATE_RECORD_REASON = ("PEER TEAM DEBATE RECORD PROTECTION: .scratchpad/team_session.json and .scratchpad/peer_reply.md "
                        "are written only by python " + PEER_SCRIPT_PATH + " (even on a team/* branch). Read them with "
                        "Get-Content, cat, type or Select-String without redirection. Details: ")
ORDER_HASH_FILE = 'hive_order_hash.py'
LAUNCHER_REQUIRED_MODELS = ('opus',)
REMOTE_REVIEW_DENY_HEAD = 'PEER TEAM REMOTE ORDER REVIEW: '
REMOTE_REVIEW_REASON = ("an l1_orders.txt carrying <remote_rollback> launches only after a read-only Peer Team review "
                        "of that exact order returned VERDICT: AGREE within 24h. Run python " + PEER_SCRIPT_PATH +
                        " discuss {workspace} --brief <brief.md> --order {orders}, then relaunch. Details: {detail}")
CHECKPOINT_REASON = ("PEER TEAM COLLABORATIVE CHECKPOINT: Alan approves each relay edit outside an active autonomous "
                     "session. Details: ")


def normalize_file(path):
    """Folds a path and drops the Windows trailing dot/space and NTFS stream suffixes of its file name."""
    folded = fold(os.path.abspath(str(path)))
    head, _, name = folded.rpartition('/')
    name = name.split(':')[0].rstrip(' .') if head else name
    return head + '/' + name if head else name


def git_root(path):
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


def git_branch_for_path(path):
    """Returns the current branch of the nearest git repository holding path, else None."""
    if not path:
        return None
    repo = git_root(path)
    if repo is None:
        return None
    for args in (('rev-parse', '--abbrev-ref', 'HEAD'), ('symbolic-ref', '--short', '-q', 'HEAD')):
        try:
            result = subprocess.run(['git', '-C', repo] + list(args), capture_output=True, text=True,
                                    timeout=GIT_TIMEOUT)
        except (OSError, subprocess.SubprocessError):
            return None
        branch = result.stdout.strip()
        if result.returncode == 0 and branch:
            return branch
    return None


def is_team_branch(branch):
    return isinstance(branch, str) and branch.startswith(TEAM_BRANCH_PREFIX) and len(branch) > len(TEAM_BRANCH_PREFIX)


def is_inside(path, folder):
    return (normalize_file(path) + '/').startswith(fold(os.path.abspath(folder)) + '/')


def is_ssh_path(target_file):
    """True for any path inside ~/.ssh (blocks writes to ~/.ssh/config, authorized_keys and keys)."""
    return bool(target_file) and is_inside(target_file, os.path.join(os.path.expanduser('~'), '.ssh'))


def is_protected_path(target_file):
    """True for Tier-1 files, real .env secrets, ~/.gemini, ~/.claude and the canonical Hive scripts folder."""
    normalized = normalize_file(target_file)
    name = normalized.rsplit('/', 1)[-1]
    if any(normalized.endswith(tier) for tier in TIER_1_NAMES):
        return True
    if name == '.env' or (name.startswith('.env.') and name not in ENV_TEMPLATE_NAMES):
        return True
    home = os.path.expanduser('~')
    if any(is_inside(target_file, os.path.join(home, folder)) for folder in PROTECTED_HOME_DIRS):
        return True
    return is_inside(target_file, HIVE_SCRIPTS_DIR)


def is_team_branch_writable(target_file):
    """True for a non-protected, non-evidence file not under the EDITING lock that sits inside a git repository on
    team/*, or inside a verified linked scripts-* worktree on team/* (never the live scripts checkout). Anything
    claiming to be a scripts worktree must verify."""
    if not target_file or is_protected_path(target_file):
        return False
    if evidence_file_decision(target_file) or edit_lock_decision(target_file):
        return False
    if claims_scripts_worktree(target_file):
        return is_verified_scripts_worktree(target_file)
    return is_team_branch(git_branch_for_path(target_file))


def load_active_session(workspace):
    """Returns the parsed <workspace>/.scratchpad/team_session.json dict, else None."""
    try:
        with open(os.path.join(str(workspace), SESSION_RELATIVE), encoding='utf-8') as handle:
            session = json.load(handle)
    except (OSError, ValueError):
        return None
    return session if isinstance(session, dict) else None


def as_int(value, default):
    return value if isinstance(value, int) and not isinstance(value, bool) else default


def breaker_open(session):
    """True when the session sits paused, at its round cap, or at the dead-loop error limit."""
    if session.get('status') in PAUSED_STATUSES:
        return True
    if as_int(session.get('current_round'), 0) >= as_int(session.get('max_rounds'), 0):
        return True
    return as_int(session.get('consecutive_same_errors'), 0) >= DEAD_LOOP_LIMIT


def is_autonomous_active(workspace):
    """True only on a team/* branch with an ACTIVE autonomous session below its round cap and error breaker."""
    if not is_team_branch(git_branch_for_path(workspace)):
        return False
    session = load_active_session(workspace)
    if not session or session.get('mode') != AUTONOMOUS or session.get('status') != ACTIVE:
        return False
    return not breaker_open(session)


def peer_statements(raw_cmdline):
    """Yields the argument tokens of every python run of the canonical hive_team.py."""
    cmd = strip_shell_comments(raw_cmdline)
    canonical = fold(PEER_SCRIPT_PATH)
    for match in re.finditer(HELPER_RUN_REGEX, cmd, flags=re.IGNORECASE):
        script = next(group for group in match.groups() if group is not None)
        if fold(script) != canonical:
            continue
        statement = re.split(STATEMENT_END_REGEX, cmd[match.end():], maxsplit=1)[0]
        yield [token.strip('"\'') for token in TOKEN_REGEX.findall(statement)]


def target_workspace(tokens, cwd):
    """Returns the absolute workspace positional of a hive_team.py command, else cwd."""
    index = 2 if tokens[:1] == ['session'] else 1
    candidate = tokens[index] if len(tokens) > index and not tokens[index].startswith('-') else ''
    if not candidate:
        return os.path.abspath(cwd or os.getcwd())
    return os.path.abspath(candidate if os.path.isabs(candidate) else os.path.join(cwd or os.getcwd(), candidate))


def requests_autonomous(tokens):
    lowered = [token.lower() for token in tokens]
    return '--mode=autonomous' in lowered or any(
        lowered[i] == '--mode' and lowered[i + 1] == AUTONOMOUS for i in range(len(lowered) - 1))


def team_force_ask(tokens, cwd, safety_reason, ask_reason):
    """Denies the command off a team/* branch, else stops it at Alan (force_ask)."""
    workspace = target_workspace(tokens, cwd)
    branch = git_branch_for_path(workspace)
    if not is_team_branch(branch):
        return deny(safety_reason + 'workspace ' + workspace + ' is on branch ' + str(branch) + '.')
    return {'decision': 'force_ask', 'reason': ask_reason + 'branch ' + str(branch) + ' in ' + workspace + '.'}


def override_reason(tokens):
    """Returns the --override-disagreement reason (space or equals form, '' when blank), else None when absent."""
    for index, token in enumerate(tokens):
        if token.lower().startswith(OVERRIDE_FLAG + '='):
            return token.split('=', 1)[1].strip('"\'').strip()
        if token.lower() == OVERRIDE_FLAG:
            following = tokens[index + 1] if index + 1 < len(tokens) else ''
            return '' if following.startswith('--') else following.strip()
    return None


def overridden_verdict(workspace):
    """Names the latest debate_log verdict of the session, EDIT_ROUND_SELF_APPROVAL, or UNAVAILABLE."""
    session = load_active_session(workspace)
    log = session.get('debate_log') if session else None
    entries = [entry for entry in log if isinstance(entry, dict)] if isinstance(log, list) else []
    if not entries:
        return 'UNAVAILABLE (team_session.json could not be read or has no debate_log)'
    latest = entries[-1]
    if latest.get('allow_edits') is not False:
        return 'EDIT_ROUND_SELF_APPROVAL (verdict ' + str(latest.get('verdict')) + ')'
    return str(latest.get('verdict'))


def override_force_ask(tokens, cwd, reason):
    """Stops finish --merge --override-disagreement at Alan, naming the verdict he overrides and his reason."""
    verdict = overridden_verdict(target_workspace(tokens, cwd))
    detail = 'Overridden verdict: ' + verdict + '. Override reason: ' + (reason or '(blank, will be rejected)') + '. '
    return team_force_ask(tokens, cwd, MERGE_SAFETY_REASON, OVERRIDE_REASON + detail)


ALLOWED_CLEAN_MERGE_FLAGS = frozenset(('--merge', '--json', '--base', '--lesson-topic', '--lesson-text',
                                       '--lesson-source'))
FINISH_VALUE_FLAGS = frozenset(('--base', '--lesson-topic', '--lesson-text', '--lesson-source',
                                '--override-disagreement'))


def _flag_names(tokens):
    flags, skip = [], False
    for tok in tokens:
        if skip:
            skip = False
            continue
        if not tok.startswith('-'):
            continue
        name = tok.split('=', 1)[0].lower()
        flags.append(name)
        if '=' not in tok and name in FINISH_VALUE_FLAGS:
            skip = True
    return flags


def peer_command_decision(raw_cmdline, cwd):
    """Gates hive_team.py runs: read-only commands, finish without --merge, and clean team/* finish --merge pass
    (None, verified inside hive_team_finish.py); protected OS/Tier-1 workspaces or off-team/* mutations deny;
    unknown/abbreviated flags on finish --merge deny; --allow-test-deletion, --allow-red-line-change and
    --override-disagreement always stop at Alan (or park in no-freeze mode); relay edits pass inside an active
    autonomous session and stop at Alan otherwise."""
    for tokens in peer_statements(raw_cmdline):
        flags = _flag_names(tokens)
        merge = tokens[:1] == [FINISH_COMMAND] and MERGE_FLAG in flags
        has_test_del = ALLOW_TEST_DELETION_FLAG in flags
        has_red_line = ALLOW_RED_LINE_FLAG in flags
        has_edits = ALLOW_EDITS_FLAG in flags
        if merge or requests_autonomous(tokens) or has_edits or has_test_del or has_red_line:
            workspace = target_workspace(tokens, cwd)
            if is_protected_path(workspace) or (claims_scripts_worktree(workspace)
                                                and not is_verified_scripts_worktree(workspace)):
                return deny(PROTECTED_PEER_REASON + 'workspace ' + workspace + ' is a protected OS path.')
        if has_test_del:
            return park_or_ask(team_force_ask(tokens, cwd, SAFETY_REASON, TEST_DELETION_REASON),
                               target_workspace(tokens, cwd))
        if has_red_line:
            return park_or_ask(team_force_ask(tokens, cwd, MERGE_SAFETY_REASON, RED_LINE_REASON),
                               target_workspace(tokens, cwd))
        if merge:
            override = override_reason(tokens)
            if override is not None:
                return park_or_ask(override_force_ask(tokens, cwd, override), target_workspace(tokens, cwd))
            unknown = [flag for flag in flags if flag not in ALLOWED_CLEAN_MERGE_FLAGS]
            if unknown:
                return deny(MERGE_SAFETY_REASON + 'unrecognized or abbreviated merge flags are forbidden: '
                            + ', '.join(unknown) + '.')
            workspace = target_workspace(tokens, cwd)
            branch = git_branch_for_path(workspace)
            if not is_team_branch(branch):
                return deny(MERGE_SAFETY_REASON + 'workspace ' + workspace + ' is on branch ' + str(branch) + '.')
            continue
        edits, autonomous = has_edits, requests_autonomous(tokens)
        if not edits and not autonomous:
            continue
        workspace = target_workspace(tokens, cwd)
        branch = git_branch_for_path(workspace)
        if not is_team_branch(branch):
            return deny(SAFETY_REASON + 'workspace ' + workspace + ' is on branch ' + str(branch) + '.')
        if not edits or is_autonomous_active(workspace):
            continue
        session = load_active_session(workspace)
        if session and breaker_open(session):
            return park_or_ask({'decision': 'force_ask', 'reason': BREAKER_REASON + 'session status '
                                + str(session.get('status')) + ', round ' + str(session.get('current_round'))
                                + '/' + str(session.get('max_rounds')) + '.'}, workspace)
        return park_or_ask({'decision': 'force_ask', 'reason': CHECKPOINT_REASON + 'branch ' + str(branch)
                            + ' in ' + workspace + '.'}, workspace)
    return None


def is_governance_doc(path):
    """True for loop and governance documents: CLAUDE.md, AGENTS.md, IDEA.md, TASKS.md, AUDIT.md, .claude/rules/."""
    normalized = normalize_file(path)
    return normalized.rsplit('/', 1)[-1] in GOVERNANCE_DOC_NAMES or GOVERNANCE_RULES_MARKER in normalized


def is_debate_record(path):
    """True for <dir>/.scratchpad/team_session.json and peer_reply.md across slashes, case, trailing dots and
    NTFS stream suffixes."""
    if not path:
        return False
    head, _, name = normalize_file(path).rpartition('/')
    return name in DEBATE_RECORD_NAMES and head.rsplit('/', 1)[-1].rstrip(' .') == DEBATE_RECORD_DIR


def references_debate_record(segment):
    """True when a shell segment names a debate record literally, by 8.3 short name, or through a matching glob."""
    if DEBATE_RECORD_REGEX.search(segment):
        return True
    for token in TOKEN_REGEX.findall(segment):
        name = re.split(r'[\\/]', token.strip('"\''))[-1].lower()
        if any(char in name for char in GLOB_CHARS) and any(fnmatch.fnmatchcase(record, name)
                                                           for record in DEBATE_RECORD_NAMES):
            return True
    return False


def is_canonical_peer_run(segment):
    match = re.match(HELPER_RUN_REGEX, segment.strip(), flags=re.IGNORECASE)
    script = next((group for group in match.groups() if group is not None), '') if match else ''
    return bool(script) and fold(script) == fold(PEER_SCRIPT_PATH)


def is_read_only_segment(segment):
    tokens = [token.strip('"\'') for token in TOKEN_REGEX.findall(segment)]
    verb = re.split(r'[\\/]', tokens[0])[-1].lower() if tokens else ''
    return verb in READ_ONLY_VERBS


def debate_record_shell_violation(raw_cmdline):
    """Denies a shell pipeline that names a debate record unless every segment is a canonical hive_team.py run or a
    Get-Content/cat/type/Select-String read, with no redirection, subexpression or mutating command."""
    cmd = strip_shell_comments(raw_cmdline)
    for pipeline in re.split(PIPELINE_END_REGEX, cmd):
        if not references_debate_record(pipeline):
            continue
        segments = [segment for segment in pipeline.split('|') if segment.strip()]
        if SHELL_EXEC_REGEX.search(pipeline) or not all(
                is_canonical_peer_run(segment) or is_read_only_segment(segment) for segment in segments):
            return deny(DEBATE_RECORD_REASON + 'command ' + ' '.join(pipeline.split())[:200] + ' may mutate it.')
    return None


def load_order_hash():
    """Loads hive_order_hash.py from HIVE_SCRIPTS_DIR on demand; never imported at module load."""
    path = os.path.join(HIVE_SCRIPTS_DIR, ORDER_HASH_FILE)
    spec = importlib.util.spec_from_file_location('hive_order_hash', path)
    if spec is None or spec.loader is None:
        raise ImportError('cannot load ' + path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def read_order(orders):
    """Returns (strict UTF-8 text or None, lenient text or None) of an l1_orders.txt."""
    try:
        with open(orders, 'rb') as handle:
            raw = handle.read()
    except OSError:
        return None, None
    lenient = raw.decode('utf-8-sig', errors='replace')
    try:
        return raw.decode('utf-8-sig'), lenient
    except ValueError:
        return None, lenient


def remote_review_violation(project_dir, orders, content):
    """Denies a <remote_rollback> launch without a 24h read-only AGREE on its canonical order hash; fails closed."""
    def refuse(detail):
        return deny(REMOTE_REVIEW_DENY_HEAD + REMOTE_REVIEW_REASON.format(workspace=project_dir, orders=orders,
                                                                          detail=detail))
    if content is None:
        return refuse('the order is not valid UTF-8 and cannot be hashed.')
    try:
        order_hash = load_order_hash()
        expected = order_hash.order_sha256(content)
    except Exception as exc:
        return refuse('hive_order_hash unavailable in ' + HIVE_SCRIPTS_DIR + ' (' + type(exc).__name__ + ': '
                      + ' '.join(str(exc).split())[:160] + ').')
    session = load_active_session(project_dir)
    if session is None:
        return refuse(os.path.join(str(project_dir), SESSION_RELATIVE) + ' is missing, unreadable or malformed.')
    try:
        approved, reason = order_hash.approval_status(session.get('debate_log'), expected,
                                                      required_models=LAUNCHER_REQUIRED_MODELS)
    except Exception as exc:
        return refuse('approval lookup failed (' + type(exc).__name__ + ').')
    return None if approved else refuse(str(reason) + ' (order_sha256 ' + expected + ').')


def is_opus_approved_launcher_order(project_dir):
    """True iff project_dir/.scratchpad/l1_orders.txt holds a fresh (<24h) read-only Opus AGREE on its canonical
    order_sha256, has no pre-planted <lessons>/<previous_failure> blocks, and targets zero Tier-1 sacred files."""
    if not project_dir:
        return False
    content, _ = read_order(os.path.join(str(project_dir), ORDERS_RELATIVE))
    session = load_active_session(project_dir) if content is not None else None
    if content is None or session is None:
        return False
    if re.search(r'<\s*(?:lessons|previous_failure)\b', content, re.IGNORECASE):
        return False
    if any(normalize_file(target).endswith(tier) for target in declared_targets(content) for tier in TIER_1_NAMES):
        return False
    try:
        order_hash = load_order_hash()
        approved, _ = order_hash.approval_status(
            session.get('debate_log'), order_hash.order_sha256(content), required_models=LAUNCHER_REQUIRED_MODELS)
    except Exception:
        return False
    return bool(approved)


def legacy_launcher_violation(project_dir):
    """Denies an L1 launch whose l1_orders.txt targets product code, or carries a non-empty <remote_rollback> block
    without a 24h read-only AGREE review of its order hash. A missing or unreadable non-remote order, no TARGETS, or
    targets that are all OS/Tier-1 or governance paths return None."""
    if not project_dir:
        return None
    orders = os.path.join(str(project_dir), ORDERS_RELATIVE)
    content, lenient = read_order(orders)
    if lenient is not None and any(block.strip() for block in block_texts(lenient, 'remote_rollback')):
        return remote_review_violation(str(project_dir), orders, content)
    if content is None:
        return None
    targets = [path if os.path.isabs(path) else os.path.join(str(project_dir), path)
               for path in declared_targets(content)]
    product = [path for path in targets if not is_protected_path(path) and not is_governance_doc(path)]
    if not product:
        return None
    return deny(PEER_WORKFLOW_DENY_HEAD + PEER_WORKFLOW_REASON.format(
        workspace=project_dir, orders=orders, targets=', '.join(product)))
