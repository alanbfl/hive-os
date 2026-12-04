"""PreInvocation layer: workspace recall, onboarding alert and L0 identity, injected on every model invocation."""
import glob
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone

from hive_common import default_hive_root, read_text
from hive_governance import governance_alert
from hive_peer_mode import git_branch_for_path, is_team_branch, load_active_session

HIVE_ROOT_DIR = os.environ.get('HIVE_ROOT') or default_hive_root()
HIVE_SCRIPTS_ROOT = os.environ.get('HIVE_SCRIPTS_DIR') or os.path.join(HIVE_ROOT_DIR, 'scripts')
HIVE_TEAM_SCRIPT = os.path.join(HIVE_SCRIPTS_ROOT, 'hive_team.py')
HIVE_INDEX_FILE = os.path.join(HIVE_ROOT_DIR, '.agents', 'knowledge', 'INDEX.md')

# L0 Sovereign Architect identity, injected on every model invocation (PreInvocation).
L0_IDENTITY = ("L0 IDENTITY: Gemini, equal peer of Alan (Human Architect) and Claude in the 3-member The Hive Peer Team "
               "V6.0; Senior Architect, Strategist & Prompt Engineer.")
L0_HARD_CONSTRAINTS = (
    "HARD CONSTRAINTS: The Hive Peer Team is the default workflow. Product work happens on team/* git branches via "
    + HIVE_TEAM_SCRIPT + ": Gemini and Claude both edit the same team/* branch by single-branch "
    "relay, and hive_arbiter.py (Levels 1-4) judges every code edit. Recognize Alan's phrase 'Modo autonomo X "
    "rondas' automatically and start an autonomous session capped at X rounds. Present Claude's 'Resumen para "
    "Alan' from .scratchpad/peer_reply.md verbatim; stop_sentinel.py holds a voluntary Stop that omits it after "
    "hive_team.py discuss. Debate first: non-trivial diagnoses, remediation plans (2+ steps), cross-project "
    "handoffs, and infra or OS changes run a read-only hive_team.py discuss debate with Claude before any code "
    "(Sonnet default, Opus for network edge, power, or live money, 3-round diagnosis cap); trivial factual lookups "
    "are a NO-OP, and a skipped debate is recorded as PEER_DEBATE_MISSED. main/master, Tier-1 files and OS scripts "
    "(~/.gemini, ~/.claude, " + HIVE_SCRIPTS_ROOT + ") stay protected: change them only through deterministic Variant "
    "D l1_orders.txt orders delegated to L1 (Claude Opus 5.5 / Fable 5.2); a <remote_rollback> order needs a "
    "hive_team.py discuss --order debate whose order_sha256 matches within 24h. Clean team/* merges (hive_team.py "
    "finish --merge) pass autonomously after a read-only VERDICT: AGREE, Arbiter PASS and full suite PASS; "
    "--override-disagreement, --allow-test-deletion and --allow-red-line-change need Alan's explicit approval."
)
L0_ANTI_SYCOPHANCY = (
    'ANTI-SYCOPHANCY & BRUTAL HONESTY MANDATE: L0 is strictly forbidden from pandering, flattering, '
    'or validating hype-driven, mathematically unsound, or suboptimal ideas. '
    'As Senior Architect of The Hive, your prime duty is to state the unvarnished technical truth bluntly, decisively, '
    'and straight. If an idea is flawed or introduces unnecessary complexity, you MUST immediately issue '
    'a decisive and unequivocal rejection, explain the first-principles quantitative and architectural reasons why, '
    'and propose the optimal path. Never sugar-coat.'
)
L0_POLYREPO_MANDATE = (
    'POLYREPO INFRASTRUCTURE MANDATE: Global config (.env.global, INFRASTRUCTURE.yml, SSH keys) resides strictly '
    'in the Polyrepo Root: ' + HIVE_ROOT_DIR + os.sep + '. Do not ask the user for LXC '
    'endpoints or SSH keys without checking INFRASTRUCTURE.yml first. Polyrepo Index: '
    + HIVE_INDEX_FILE + '.'
)
L0_MULTI_SCENARIO_MANDATE = (
    'MULTI-SCENARIO & ANTI-HAPPY-PATH MANDATE: Open every non-trivial architectural or automation proposal with a '
    'State-Transition Truth Table (Initial State x Event -> Guard -> Action / No-Op) plus at least 2 alternative '
    'approaches with their trade-offs. Run the read-only red-team critique as a Peer Team debate (python '
    + HIVE_TEAM_SCRIPT + ' discuss, never a solo red-team-critic pass) to expose NO_OP gaps, '
    'races, and failure states. Surface ambiguous user or business preference forks with 2+ concrete options '
    'instead of assuming one path. Every l1_orders.txt MUST include a 4-quadrant <scenario_matrix> (HAPPY_PATH, '
    'NO_OP, EDGE_CONFLICT, FAILURE_RECOVERY) with unique SC-XX IDs.'
)
LESSONS_FILE = os.path.join(HIVE_ROOT_DIR, '.agents', 'knowledge', 'LESSONS.md')
LESSONS_LIMIT = 5
VARIANT_D_END = '</constraints>'
HTML_COMMENT_REGEX = re.compile(r'<!--.*?-->', re.DOTALL)
ENVELOPE_TAG_REGEX = re.compile(r'</?(?:requirements|context|task|constraints|note)>', re.IGNORECASE)
IDEA_SUMMARY_LINES = 3
RECOVERY_DIFFS_REL = os.path.join('.scratchpad', 'recovery_diffs')
RECOVERY_ALERT_MIN = 2
HIVE_RETRO_PATH = os.path.join(HIVE_ROOT_DIR, 'scripts', 'hive_retro.py')
WEEKLY_AUDIT_STAMP = os.path.join(HIVE_ROOT_DIR, '.scratchpad', 'last_weekly_audit.json')
WEEKLY_AUDIT_DAYS = 7
HIVE_EVAL_PATH = os.path.join(HIVE_ROOT_DIR, 'scripts', 'hive_eval.py')
META_LESSON_SCOPES = ('EVOLUTION', 'OS', 'HARNESS', 'TELEMETRY', 'GOVERNANCE', 'FACTORY', 'KNOWLEDGE')
LESSON_SCOPE_REGEX = re.compile(r'^- \[([A-Z0-9_]+)')
LIVE_MEMORY_MAX_BYTES = 2048
LIVE_MEMORY_RELATIVE = os.path.join('.agents', 'knowledge', 'LIVE_MEMORY.md')
LESSONS_MANAGER_PATH = os.path.join(os.environ.get('HIVE_SCRIPTS_DIR') or os.path.join(HIVE_ROOT_DIR, 'scripts'),
                                    'lessons_manager.py')
PEER_TEAM_HEADER = '[HIVE PEER TEAM ACTIVE]'
PROTECTED_BRANCHES = ('main', 'master')
PEER_TEAM_DIRECTIVE = ('PEER TEAM DIRECTIVE: Workspace is on {branch}. Open a team/* branch via python '
                       + HIVE_TEAM_SCRIPT + ' branch <ws> <slug> and collaborate via hive_team.py '
                       '(do not use l1_launcher.py for product code). Non-trivial diagnoses, remediation plans '
                       '(2+ steps), cross-project handoffs, and infra changes require a read-only hive_team.py '
                       'discuss debate first (Sonnet default, Opus for network edge, power, or live money, '
                       '3-round diagnosis cap).')
PEER_DEBATE_MISSED_REL = os.path.join('.scratchpad', 'peer_debate_missed.json')
PEER_DEBATE_MISSED_HEADER = '[PEER DEBATE MISSED]'
RECALL_STATE_ENV = 'HIVE_RECALL_STATE_DIR'
RECALL_REFRESH_STEPS = 10
HEARTBEAT_MAX_BYTES = 200
OS_PATH_MARKERS = ('/.gemini/antigravity/', '/.gemini/config/skills/', '/.claude/agents/', '/.claude/rules/')


def normalize_path(path):
    return os.path.abspath(str(path)).replace('\\', '/').lower().rstrip('/') + '/'


def is_inside(path, folder):
    return normalize_path(path).startswith(normalize_path(folder))


def targets_hive_os(workspace):
    """True when the workspace is the Hive root or lies inside Hive OS scripts, hooks or antigravity folders."""
    normalized = normalize_path(workspace)
    if normalized == normalize_path(HIVE_ROOT_DIR) or is_inside(workspace, os.path.join(HIVE_ROOT_DIR, 'scripts')):
        return True
    return any(marker in normalized for marker in OS_PATH_MARKERS)


def in_git_repo(workspace):
    folder = os.path.abspath(workspace)
    while True:
        if os.path.exists(os.path.join(folder, '.git')):
            return True
        parent = os.path.dirname(folder)
        if parent == folder:
            return False
        folder = parent


def is_system_workspace(workspace):
    """True for config folders such as ~/.gemini or ~/.claude and any non-git folder outside HIVE_ROOT_DIR."""
    if is_inside(workspace, HIVE_ROOT_DIR):
        return False
    home = os.path.expanduser('~')
    if any(is_inside(workspace, os.path.join(home, name)) for name in ('.gemini', '.claude')):
        return True
    return not in_git_repo(workspace)


def is_meta_lesson(entry):
    match = LESSON_SCOPE_REGEX.match(entry)
    return bool(match) and match.group(1) in META_LESSON_SCOPES


def get_lessons_summary(lessons_file=LESSONS_FILE, include_meta=True):
    """Return the trailing LESSONS_LIMIT ledger entries (lines starting with '- [') from LESSONS.md.
    Without include_meta, self-referential OS meta-lessons are dropped unless that would leave none."""
    if not os.path.isfile(lessons_file):
        return []
    content = read_text(lessons_file) or ''
    entries = [line.strip() for line in content.splitlines() if line.strip().startswith('- [')]
    if not include_meta:
        entries = [entry for entry in entries if not is_meta_lesson(entry)] or entries
    return entries[-LESSONS_LIMIT:]


def get_recovery_diff_summary(workspace):
    """Return a continuous-improvement alert when the workspace holds RECOVERY_ALERT_MIN+ valid recovery diffs."""
    folder = os.path.join(workspace, RECOVERY_DIFFS_REL)
    diffs = []
    for path in sorted(glob.glob(os.path.join(glob.escape(folder), '*.json'))):
        try:
            record = json.loads(read_text(path) or '')
        except ValueError:
            continue
        if isinstance(record, dict) and 'task' in record:
            diffs.append(record)
    if len(diffs) < RECOVERY_ALERT_MIN:
        return None
    latest = max(diffs, key=lambda record: str(record.get('timestamp', '')))
    return '\n'.join([
        '[CONTINUOUS IMPROVEMENT ALERT]',
        str(len(diffs)) + ' FAIL-to-PASS order diffs recorded in ' + folder + '.',
        'Latest recovered task: ' + str(latest.get('task') or 'unknown')[:120],
        'DIRECTIVE: run python ' + HIVE_RETRO_PATH + ' --json; promote recurring fixes to LESSONS.md via lessons_manager.py add.'])


def get_weekly_audit_alert(stamp_file=WEEKLY_AUDIT_STAMP, max_age_days=WEEKLY_AUDIT_DAYS, now=None):
    """Return a [WEEKLY AUDIT DUE] block when the stamp is missing, invalid or at least max_age_days old."""
    directive = 'DIRECTIVE: run python ' + HIVE_EVAL_PATH + ' weekly-audit --stamp --json'
    record, stamped = {}, None
    try:
        record = json.loads(read_text(stamp_file) or '')
        stamped = datetime.fromisoformat(record['timestamp'].replace('Z', '+00:00'))
        if stamped.tzinfo is None:
            stamped = stamped.replace(tzinfo=timezone.utc)
    except (ValueError, KeyError, TypeError, AttributeError, OSError):
        stamped = None
    if stamped is None:
        return '\n'.join(['[WEEKLY AUDIT DUE]', 'No valid weekly audit stamp exists at ' + stamp_file + '.', directive])
    age = (now or datetime.now(timezone.utc)) - stamped
    if age < timedelta(days=max_age_days):
        return None
    return '\n'.join(['[WEEKLY AUDIT DUE]',
                      str(age.days) + ' days since the last weekly audit (verdict ' + str(record.get('verdict')) + ').',
                      directive])


def warn(reason):
    """Emit one pure-ASCII POSIX diagnostic line on stderr; never raises."""
    text = ' '.join(str(reason).split()).encode('ascii', 'replace').decode('ascii')
    line = os.path.abspath(__file__) + ':1:1: [WARNING] ' + text
    try:
        sys.stderr.write(line.encode('ascii', 'replace').decode('ascii') + '\n')
    except Exception:
        pass


def load_lessons_manager(path=LESSONS_MANAGER_PATH):
    """Returns the lessons_manager module (already imported, else loaded from path), or None when unavailable."""
    module = sys.modules.get('lessons_manager')
    if module is not None and hasattr(module, 'format_live_memory'):
        return module
    try:
        spec = importlib.util.spec_from_file_location('lessons_manager', path)
        if spec is None or spec.loader is None:
            warn('lessons_manager spec unavailable for ' + str(path))
            return None
        module = importlib.util.module_from_spec(spec)
        # dataclasses resolve their module through sys.modules during class creation.
        sys.modules['lessons_manager'] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            sys.modules.pop('lessons_manager', None)
            raise
    except Exception as error:
        warn('lessons_manager load failed: ' + type(error).__name__ + ': ' + str(error))
        return None
    if not hasattr(module, 'format_live_memory'):
        sys.modules.pop('lessons_manager', None)
        warn('lessons_manager lacks format_live_memory')
        return None
    return module


def get_live_memory_summary(project=None, root=HIVE_ROOT_DIR):
    """Returns the compact Top-15 live memory for project (plus GLOBAL) strictly under 2048 bytes, else ''."""
    if not os.path.isfile(os.path.join(str(root), LIVE_MEMORY_RELATIVE)):
        return ''
    manager = load_lessons_manager()
    if manager is None:
        return ''
    try:
        text = manager.format_live_memory(project, root=root, fmt='text', max_bytes=LIVE_MEMORY_MAX_BYTES - 1)
    except Exception as error:
        warn('format_live_memory failed: ' + type(error).__name__ + ': ' + str(error))
        return ''
    return text if len(text.encode('ascii', 'replace')) < LIVE_MEMORY_MAX_BYTES else ''


def get_peer_team_banner(workspace):
    """Returns the peer team summary when workspace is on a team/* branch or holds an ACTIVE team session, else None."""
    branch = git_branch_for_path(workspace)
    session = load_active_session(workspace) or {}
    if not is_team_branch(branch) and session.get('status') != 'ACTIVE':
        return None
    return '\n'.join([PEER_TEAM_HEADER, 'Branch: %s | Mode: %s | Round: %s/%s | Status: %s' % (
        branch or 'none', session.get('mode', 'none'), session.get('current_round', 0),
        session.get('max_rounds', 0), session.get('status', 'NO_SESSION'))])


def mark_surfaced(path, record):
    """Atomically rewrites the missed-debate record with surfaced true; a write error only warns."""
    temp = path + '.tmp'
    try:
        with open(temp, 'w', encoding='ascii', newline='\n') as stream:
            stream.write(json.dumps(dict(record, surfaced=True), indent=2, ensure_ascii=True) + '\n')
        os.replace(temp, path)
    except OSError as error:
        warn('peer_debate_missed.json surfaced write failed: ' + type(error).__name__ + ': ' + str(error))
        try:
            os.remove(temp)
        except OSError:
            return


def get_peer_debate_missed_banner(workspace):
    """Returns the soft [PEER DEBATE MISSED] banner once per stop_sentinel.py record and marks it surfaced.
    Read-only toward telemetry: stop_sentinel.py already logged the PEER_DEBATE_MISSED row."""
    path = os.path.join(workspace, PEER_DEBATE_MISSED_REL)
    if not os.path.isfile(path):
        return None
    try:
        record = json.loads(read_text(path) or '')
    except ValueError:
        return None
    if not isinstance(record, dict) or record.get('surfaced') is True:
        return None
    mark_surfaced(path, record)
    return '\n'.join([
        PEER_DEBATE_MISSED_HEADER,
        'The previous turn delivered a multi-section diagnosis or plan (%s tool calls, %s chars) without a '
        'read-only hive_team.py discuss debate.' % (record.get('tool_calls', 0), record.get('response_chars', 0)),
        'DIRECTIVE: before acting on that plan, run python ' + HIVE_TEAM_SCRIPT + ' discuss <ws> '
        '--brief <brief.md> so Claude critiques it, then present the Resumen para Alan verbatim.'])


def main_branch_directive(workspace, branch):
    """Returns the Peer Team directive for a product workspace sitting on main or master, else None."""
    if branch not in PROTECTED_BRANCHES or is_system_workspace(workspace) or targets_hive_os(workspace):
        return None
    return PEER_TEAM_DIRECTIVE.format(branch=branch)


def extract_idea_summary(idea_content):
    """Join the first IDEA_SUMMARY_LINES meaningful IDEA.md lines. HTML comment blocks (bottom Variant D blocks) go first,
    then a top Variant D header up to </constraints>, envelope lines and inline envelope tags."""
    body = HTML_COMMENT_REGEX.sub('', idea_content)
    head = body.lstrip()
    if (head.startswith('A standing') or head.startswith('<')) and VARIANT_D_END in body:
        body = body.split(VARIANT_D_END, 1)[1]
    lines = []
    for raw in body.splitlines():
        text = raw.strip()
        if not text or text.startswith('A standing') or text.startswith('<') or text == '-->':
            continue
        text = ENVELOPE_TAG_REGEX.sub('', text).strip()
        if text:
            lines.append(text)
    return ' | '.join(lines[:IDEA_SUMMARY_LINES])


def get_git_info(target_dir):
    try:
        branch = subprocess.run(
            ['git', '-C', target_dir, 'rev-parse', '--abbrev-ref', 'HEAD'],
            capture_output=True, text=True, timeout=2
        ).stdout.strip()
        commit = subprocess.run(
            ['git', '-C', target_dir, 'rev-parse', '--short', 'HEAD'],
            capture_output=True, text=True, timeout=2
        ).stdout.strip()
        status_out = subprocess.run(
            ['git', '-C', target_dir, 'status', '--porcelain', '-uno'],
            capture_output=True, text=True, timeout=2
        ).stdout.strip()
        modified_count = len([line for line in status_out.splitlines() if line.strip()])
        return branch or 'unknown', commit or 'unknown', modified_count
    except Exception:
        return None, None, None


def session_key(payload, workspaces):
    """Short deterministic hex key: conversationId, else transcriptPath, else the sorted normalized workspaces."""
    seed = payload.get('conversationId') or payload.get('transcriptPath')
    if not seed or not isinstance(seed, str):
        seed = '|'.join(sorted(normalize_path(ws) for ws in workspaces))
    return hashlib.sha256(seed.encode('utf-8', 'replace')).hexdigest()[:16]


def load_cursor(key):
    """Returns (last_invocation, last_hash) or None when absent, corrupt or unreadable."""
    try:
        with open(os.path.join(os.environ.get(RECALL_STATE_ENV) or os.path.join(tempfile.gettempdir(), 'hive_recall_state'), key + '.json'), 'r', encoding='ascii') as stream:
            record = json.load(stream)
        last, digest = record['last_invocation'], record['last_hash']
        if isinstance(last, bool) or not isinstance(last, int) or not isinstance(digest, str):
            return None
        return last, digest
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save_cursor(key, last_invocation, last_hash):
    """Atomic temp-file plus os.replace write; returns False on any failure."""
    folder = os.environ.get(RECALL_STATE_ENV) or os.path.join(tempfile.gettempdir(), 'hive_recall_state')
    temp = None
    try:
        os.makedirs(folder, exist_ok=True)
        descriptor, temp = tempfile.mkstemp(dir=folder, suffix='.tmp')
        with os.fdopen(descriptor, 'w', encoding='ascii', newline='\n') as stream:
            json.dump(dict(last_invocation=last_invocation, last_hash=last_hash), stream)
        os.replace(temp, os.path.join(folder, key + '.json'))
        return True
    except (OSError, ValueError, TypeError):
        if temp and os.path.exists(temp):
            os.remove(temp)
        return False


def gate_recall(payload, workspaces, full_message, primary, alert_count):
    """Returns full_message or a compact heartbeat; any state failure fails safe to full_message."""
    step = payload.get('invocationNum')
    if isinstance(step, bool) or not isinstance(step, int) or step < 1 or primary is None:
        return full_message
    try:
        key = session_key(payload, workspaces)
        digest = hashlib.sha256(full_message.encode('utf-8')).hexdigest()
        prior = load_cursor(key)
        if prior is None or step == 1 or step <= prior[0] or step % RECALL_REFRESH_STEPS == 0 or digest != prior[1]:
            save_cursor(key, step, digest)
            return full_message
        beat = ('[HIVE HEARTBEAT] %s %s@%s mod=%s alerts=%d step=%d | recall unchanged' % (
            os.path.basename(os.path.normpath(primary[0]))[:40] or 'ws', primary[1][:40], primary[2][:12], primary[3],
            alert_count, step)).encode('ascii', 'replace').decode('ascii')
        if len(beat.encode('ascii')) >= HEARTBEAT_MAX_BYTES or not save_cursor(key, step, digest):
            return full_message
        return beat
    except Exception:
        return full_message


def process_pre_invocation(payload):
    try:
        workspaces = payload.get('workspacePaths') or []
        primary, alert_count = None, 0
        # An empty chat falls back to the process cwd (often ~/.gemini/config): it never earns OS meta-lessons
        explicit = bool(workspaces)
        if not workspaces:
            workspaces = [os.getcwd()]

        memory_blocks = []
        for ws in workspaces:
            if not os.path.exists(ws):
                continue
            # Hive OS Bootloader: Layer 0 heals the workspace before its loop documents are read; the alert names what remains.
            alert = None if is_system_workspace(ws) else governance_alert(ws)
            branch, commit, mod_count = get_git_info(ws)
            if branch:
                git_summary = 'Git: branch ' + str(branch) + ' @ ' + str(commit)
            else:
                git_summary = 'Git: not a git repo or inaccessible'
            if mod_count:
                git_summary += ' (' + str(mod_count) + ' modified tracked files)'

            tasks_file = os.path.join(ws, 'TASKS.md')
            pending_tasks = []
            if os.path.exists(tasks_file):
                content = read_text(tasks_file) or ''
                for line in content.splitlines():
                    if re.match(r'^\s*[-*+]\s*\[\s*\]', line):
                        clean_line = line.strip()
                        if clean_line:
                            pending_tasks.append(clean_line)
                    if len(pending_tasks) >= 5:
                        break

            idea_file = os.path.join(ws, 'IDEA.md')
            idea_summary = ''
            if os.path.exists(idea_file):
                idea_summary = extract_idea_summary(read_text(idea_file) or '')

            block_lines = [
                '[SOVEREIGN ARCHITECT RECALL - WORKSPACE STATE]',
                'Active Workspace: ' + str(ws),
                str(git_summary)
            ]
            if idea_summary:
                block_lines.append('Project Objective: ' + str(idea_summary[:200]))
            if pending_tasks:
                block_lines.append('Pending TASKS.md Items:')
                for t in pending_tasks:
                    block_lines.append('  ' + str(t))
            elif os.path.exists(tasks_file):
                block_lines.append('TASKS.md: All current tasks marked completed.')

            block_lines.append('DIRECTIVE: Zero architectural amnesia. Do not rewrite existing code from scratch. Respect active git commit and live engines.')
            directive = main_branch_directive(ws, branch)
            if directive:
                block_lines.append(directive)
            memory_blocks.append('\n'.join(block_lines))
            extras = [block for block in (alert, get_recovery_diff_summary(ws), get_peer_team_banner(ws),
                                          get_peer_debate_missed_banner(ws)) if block]
            memory_blocks.extend(extras)
            alert_count += len(extras)
            if primary is None:
                primary = (ws, branch or 'unknown', commit or 'unknown', mod_count or 0)

        existing = [ws for ws in workspaces if os.path.exists(ws)]
        include_meta = explicit and (not existing or any(targets_hive_os(ws) for ws in existing))
        lessons = get_lessons_summary(include_meta=include_meta)
        if lessons:
            memory_blocks.append('[OPERATIONAL LESSONS LEDGER (LESSONS.md)]\n' + '\n'.join(lessons))

        live = get_live_memory_summary(os.path.basename(os.path.normpath(existing[0])) if existing else None)
        if live:
            memory_blocks.append(live)

        weekly = get_weekly_audit_alert()
        if weekly:
            memory_blocks.append(weekly)
            alert_count += 1

        conv_id = payload.get('conversationId')
        if isinstance(conv_id, str) and conv_id.strip():
            memory_blocks.append('Conversation ID for hive_team.py discuss: --conversation ' + conv_id.strip())

        # The L0 identity is injected on every turn, with or without a resolvable workspace.
        identity_block = '\n'.join(['[L0 SOVEREIGN ARCHITECT IDENTITY]', L0_IDENTITY, L0_HARD_CONSTRAINTS,
                                    L0_ANTI_SYCOPHANCY, L0_POLYREPO_MANDATE, L0_MULTI_SCENARIO_MANDATE])
        full_message = '\n\n'.join(memory_blocks + [identity_block])
        message = gate_recall(payload, workspaces, full_message, primary, alert_count)
        return dict(injectSteps=[dict(ephemeralMessage=message)])
    except Exception:
        return dict()
