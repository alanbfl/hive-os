import sys
import json
import os
import re
import glob
from urllib.parse import unquote

# The bricks live beside this file. The hook is also loaded by path, so their directory is put on sys.path explicitly.
BRICK_DIR = os.path.dirname(os.path.abspath(__file__))
if BRICK_DIR not in sys.path:
    sys.path.insert(0, BRICK_DIR)

try:
    from hive_common import deny, fold, has_absolute_path_arg, read_text
    from hive_project import LOOP_FILES, governing_project, invocation_dirs, resolve_project_dir
    from hive_sterilization import (
        APPROVED_HELPER_PATHS, HIVE_SCRIPTS_DIR, check_terminal_sterilization, is_genuine_pytest,
        strip_shell_comments, without_helper_runs)
    from hive_governance import commit_violation, launch_violation
    from hive_git_guard import git_main_guard_violation, has_git_commit_subcommand
    from hive_recall import process_pre_invocation
    from hive_peer_mode import (
        DEBATE_RECORD_REASON, debate_record_shell_violation, is_debate_record, is_opus_approved_launcher_order,
        is_protected_path, is_ssh_path, is_team_branch_writable, legacy_launcher_violation, peer_command_decision)
    from hive_deploy_gate import deploy_command_decision
    from hive_deploy_safety import park_or_ask
    from hive_worktree_guard import edit_lock_decision, evidence_file_decision, evidence_shell_violation
    from hive_order_gates import (
        CANONICAL_AST_CHECKER, CODE_DICTATION_REASON, CODE_DICTATION_REGEXES, ORDERS_FILE_NAME, VARIANT_D_ELEMENTS,
        binary_target_violation, contains_code_dictation, design_spec_violation, global_tooling_violation, incoming_content,
        missing_variant_d_elements, order_violation, planning_body, replacement_chunks, resolve_resulting_content,
        scenario_matrix_violation, order_robustness_violation, ai_slop_input_violation, remote_deploy_violation)
except Exception as e:
    # A missing or broken brick fails closed: L0 is never left unguarded
    print(json.dumps({"decision": "deny", "reason": f"Enforcer crashed: {str(e)}"}))
    raise SystemExit(0) from None

# Order-gate names re-exported so hive_enforcer.<name> keeps resolving for importers.
__all__ = (
    'CANONICAL_AST_CHECKER', 'CODE_DICTATION_REASON', 'CODE_DICTATION_REGEXES', 'VARIANT_D_ELEMENTS',
    'binary_target_violation', 'contains_code_dictation', 'design_spec_violation', 'global_tooling_violation',
    'missing_variant_d_elements', 'replacement_chunks', 'scenario_matrix_violation', 'order_robustness_violation',
    'ai_slop_input_violation', 'remote_deploy_violation',
)


GEMINI_PATH = os.path.join(os.path.expanduser("~"), ".gemini", "config", "GEMINI.md")
TIER_1_FILES = [
    ".env.global",
    "INFRASTRUCTURE.yml",
    "docker-compose.yml",
    "GEMINI.md"
]
EXECUTABLE_EXTS = (
    ".py", ".pyw", ".pyi", ".ipynb",
    ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts", ".vue", ".svelte",
    ".html", ".htm", ".css", ".scss",
    ".go", ".rs", ".c", ".h", ".cpp", ".cc", ".hpp", ".cs", ".java", ".kt", ".scala", ".swift",
    ".rb", ".php", ".pl", ".lua", ".r", ".dart", ".sql",
    ".sh", ".bash", ".zsh", ".ps1", ".psm1", ".bat", ".cmd", ".vbs"
)
REGEX_EXEMPT_DOC_EXTS = (".md", ".txt")
WRITE_TOOLS = ("write_to_file", "replace_file_content", "multi_replace_file_content", "write_file", "edit_file")
GARBAGE_PREFIXES = ("patch_", "fix_", "test_", "check_", "update_", "drop_", "inject_")

# L0 -> L1 delegation
CLAUDE_CLI_REGEX = r'(?<!@anthropic-ai/)claude(?:\s|\.(?:exe|cmd|ps1|bat)\b|-code\b)'
# l1_launcher.py counts only as the script a Python interpreter executes, never as an argument of another tool
LAUNCHER_EXEC_REGEX = (r'(?:^|[\s;&|(\'"`])(?:"[^"\n]*[\\/]|\'[^\'\n]*[\\/]|[\w.:\\/~-]*[\\/])?'
                       r'(?:python[w]?(?:3(?:\.\d+)?)?|py)(?:\.exe)?[\'"]?(?:\s+-[\w-]+(?:[=:]\S+)?)*\s+[\'"]?'
                       r'(?:"[^"\n]*[\\/]|\'[^\'\n]*[\\/]|[^\s\'"]*[\\/])?l1_launcher\.py\b')
CLAUDE_INVOCATION_REGEX = r'(?:' + CLAUDE_CLI_REGEX + r'|' + LAUNCHER_EXEC_REGEX + r')'
# A pipe feeding the Claude executable is its stdin (orders piped in): `x | claude`, never the `||` operator
STDIN_PIPE_REGEX = r'(?<!\|)\|\s*(?:&\s*)?' + CLAUDE_CLI_REGEX
TEST_RESULT_ENTRY_TYPES = ('RUN_COMMAND', 'SYSTEM_MESSAGE', 'TOOL_RESPONSE', 'GENERIC')
TEST_EVIDENCE_REGEX = re.compile(
    r'\b(?:pytest|py\.test|unittest|vitest|jest|npm\s+test|npm\s+run\s+build|tsc\s+--noemit)\b|\b\d+\s+passed\b',
    re.IGNORECASE)

# Persistence Loop (Idea -> Task List -> Audit)
INTERACTION_ENTRY_TYPES = ('TOOL_RESPONSE', 'PLANNER_RESPONSE', 'GENERIC')

# Excellence & Depth (structural, never numeric: no line counts, no character minimums)
IDEA_REQUIRED_KEYWORDS = ("Context", "Problem", "Architecture")
TASKS_AUDIT_REGEX = r'audit requirement|auditor(?:i|\u00ed)a'

PERSISTENCE_REASON = "PERSISTENCE LOOP VIOLATION: You must read and update the localized IDEA.md, TASKS.md, and AUDIT.md within the target subproject before invoking Claude."
EXCELLENCE_REASON = "EXCELLENCE SHIELD VIOLATION: Your IDEA.md or TASKS.md is superficial, lacks deep context, or is missing strict audit criteria. Plan with architectural excellence."
# Rule blocks open with `1.1.` or a Markdown heading `## 1.1.`; deny tags pair with their nearest preceding filetype tag.
RULE_BLOCK_SPLIT_REGEX = r'\n(?=(?:#{1,6}[ \t]+)?\d+\.\d+\.)'
RULE_ID_REGEX = r'^\s*(?:#{1,6}[ \t]+)?(\d+\.\d+)\.'
RULE_TAG_REGEX = r'\[ENFORCER_DENY_REGEX(_FILETYPES)?:\s*"(.*?)"\]'
PYTEST_MODULE_REGEX = r'\bpython3?(?:\.exe)?["\']?[ \t]+-m[ \t]+pytest\b'
HITL_REASON = "HUMAN-IN-THE-LOOP SHIELD: L0 cannot invoke Claude autonomously. The Human Architect must explicitly click Proceed to authorize this execution. (NOTE: This freezes the execution state to prevent context degradation)."
HIVE_SCRIPTS_ROOT = HIVE_SCRIPTS_DIR
HIVE_TEAM_CMD = os.path.join(HIVE_SCRIPTS_ROOT, "hive_team.py")
OS_PROTECTION_REASON = ("L0/L1 ABSOLUTE SEGREGATION (OS/TIER-1 PROTECTION): executable code under ~/.gemini, ~/.claude, "
                        + HIVE_SCRIPTS_ROOT + " and Tier-1 paths is never writable from a file tool, not even on a team/* "
                        "branch. Write a Variant D order in .scratchpad/l1_orders.txt and run l1_launcher.py so Claude (L1) "
                        "applies it.")
PEER_BRANCH_REASON = ("PEER TEAM BRANCH PROTECTION: Do not edit code directly on main/master. Open a team/* branch via "
                      "python " + HIVE_TEAM_CMD + " branch <workspace> <slug> and collaborate with Claude "
                      "via hive_team.py and hive_arbiter.py (do not use l1_orders.txt for product code).")


def extract_rule(rule_number):
    try:
        with open(GEMINI_PATH, "r", encoding="utf-8") as f:
            content = f.read()
        rule_blocks = re.split(r'\n(?=\d+\.\d+\.)', content)
        for block in rule_blocks:
            if block.strip().startswith(rule_number + "."):
                return block.strip()
    except Exception:
        pass
    return f"Rule {rule_number} not found."

def parse_rule_file(path):
    rules = []
    try:
        with open(path, "r", encoding="utf-8") as f:
            content = f.read()

        for block in re.split(RULE_BLOCK_SPLIT_REGEX, content):
            id_match = re.search(RULE_ID_REGEX, block)
            if not id_match:
                continue
            filetypes_pattern = ".*"
            for tag in re.finditer(RULE_TAG_REGEX, block):
                if tag.group(1):
                    filetypes_pattern = tag.group(2)
                    continue
                rules.append({
                    "rule_type": "regex",
                    "rule_id": id_match.group(1),
                    "pattern": tag.group(2),
                    "filetypes_pattern": filetypes_pattern,
                    "full_text": block.strip()
                })
            # NOTE: numeric line-count rules ([ENFORCER_MAX_LINES]) are intentionally NOT loaded.
            # Line counting proves nothing about quality and only inflates the context window; it is banned.
    except Exception:
        pass
    return rules


def load_dynamic_rules(project_dir=None):
    dynamic_rules = parse_rule_file(GEMINI_PATH)
    if project_dir:
        try:
            for rule_file in sorted(glob.glob(os.path.join(project_dir, ".claude", "rules", "*.md"))):
                dynamic_rules.extend(parse_rule_file(rule_file))
        except Exception:
            pass
    return dynamic_rules

def load_transcript(transcript_path):
    """Returns the transcript entries (one JSON object per line), oldest first."""
    entries = []
    if not transcript_path or not os.path.exists(transcript_path):
        return entries
    try:
        with open(transcript_path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(data, dict):
                    entries.append(data)
    except Exception:
        pass
    return entries

def check_recent_tests(transcript_path):
    # Only command results count: viewing a file that quotes these markers proves nothing
    for entry in reversed(load_transcript(transcript_path)):
        if entry.get("type") not in TEST_RESULT_ENTRY_TYPES:
            continue
        content = str(entry.get("content", ""))
        # A bare ls or git status also exits 0; only a test or build run counts as verification
        if 'exited with code 0' in content and TEST_EVIDENCE_REGEX.search(content):
            return True
    return False

def is_tier_1_file(target_file):
    if not target_file:
        return False
    normalized_path = target_file.replace("\\", "/").lower()
    for t1 in TIER_1_FILES:
        if normalized_path.endswith(t1.lower()):
            return True
    return False

def normalize_target(target_file):
    normalized_path = (target_file or "").replace("\\", "/").lower()
    # Windows silently drops trailing dots/spaces and NTFS stream suffixes (foo.py. / foo.py::$DATA -> foo.py)
    head, _, file_name = normalized_path.rpartition("/")
    file_name = file_name.split(":")[0] if head else file_name
    normalized_path = f"{head}/{file_name}" if head else file_name
    return normalized_path.rstrip(" .")

def is_claude_invocation(cmdline):
    return bool(re.search(CLAUDE_INVOCATION_REGEX, (cmdline or "").lower()))

def loop_window(entries):
    """Returns the entries L0 still holds verbatim: everything after the last context checkpoint and the last executed Claude run."""
    start = 0
    for index, entry in enumerate(entries):
        entry_type = entry.get("type")
        if entry_type == "CHECKPOINT":
            start = index + 1
        elif entry_type in ("RUN_COMMAND", "GENERIC"):
            # Only executed commands leave a RUN_COMMAND result, denied attempts never reset the window
            task = re.search(r'Task Description:(.*)', str(entry.get("content", "") or ""))
            if task and is_claude_invocation(task.group(1)):
                start = index + 1
    return entries[start:]

def normalize_path_text(text):
    # Folds Windows paths and file:// URIs into one comparable form
    unquoted = unquote(str(text or "")).replace("\\", "/").lower()
    return re.sub(r'/+', '/', unquoted)

def touched_in_window(window, file_path):
    needle = re.compile(re.escape(normalize_path_text(file_path)) + r'(?![\w\-]|\.\w)')
    for entry in window:
        if entry.get("type") not in INTERACTION_ENTRY_TYPES or entry.get("error"):
            continue
        if needle.search(normalize_path_text(json.dumps(entry))):
            return True
    return False

def excellence_findings(project_dir):
    findings = []

    idea = read_text(os.path.join(project_dir, "IDEA.md"))
    if idea is None:
        findings.append("IDEA.md cannot be read from disk")
    else:
        body = planning_body(idea)
        missing_keywords = [keyword for keyword in IDEA_REQUIRED_KEYWORDS if keyword.lower() not in body.lower()]
        if missing_keywords:
            findings.append(f"IDEA.md lacks the structural keywords: {', '.join(missing_keywords)}")

    tasks = read_text(os.path.join(project_dir, "TASKS.md"))
    if tasks is None:
        findings.append("TASKS.md cannot be read from disk")
    else:
        if len(re.findall(TASKS_AUDIT_REGEX, tasks.lower())) == 0:
            findings.append("TASKS.md contains no 'Audit Requirement' criteria")

    return findings

def check_persistence_loop(project_dir, transcript_path):
    """Persistence Loop + Excellence & Depth shields. Returns a deny decision, or None when the loop is honoured."""
    if not project_dir:
        return deny(f"{PERSISTENCE_REASON} Details: no directory named by --add-dir or Cwd sits inside a subproject holding {', '.join(LOOP_FILES)} (the monorepo root does not count).")

    missing_files = [name for name in LOOP_FILES if not os.path.isfile(os.path.join(project_dir, name))]
    if missing_files:
        return deny(f"{PERSISTENCE_REASON} Details: missing in {project_dir}: {', '.join(missing_files)}.")

    if not transcript_path or not os.path.exists(transcript_path):
        return deny(f"{PERSISTENCE_REASON} Details: the transcript is not available, the interaction with the files in {project_dir} cannot be verified.")

    window = loop_window(load_transcript(transcript_path))
    untouched = [name for name in LOOP_FILES if not touched_in_window(window, os.path.join(project_dir, name))]
    if untouched:
        return deny(f"{PERSISTENCE_REASON} Details: no view or edit of {', '.join(untouched)} in {project_dir} since the last Claude run or context checkpoint.")

    findings = excellence_findings(project_dir)
    if findings:
        return deny(f"{EXCELLENCE_REASON} Details ({project_dir}): {'; '.join(findings)}.")

    return None

def check_dynamic_rules(target_file, code_content):
    project_dir = governing_project(target_file) if target_file else None
    for rule in load_dynamic_rules(project_dir):
        if rule.get("rule_type") == "regex":
            try:
                file_pattern = rule.get("filetypes_pattern", ".*")
                if target_file and not re.search(file_pattern, target_file):
                    continue # Exemption applies
                # Documentation quotes forbidden patterns (GEMINI.md embeds its own regex definitions): only an explicit filetype scope reaches it
                if file_pattern == ".*" and normalize_target(target_file).endswith(REGEX_EXEMPT_DOC_EXTS):
                    continue

                if rule.get("pattern") and re.search(rule["pattern"], code_content):
                    return deny(f"DYNAMIC CONSTITUTION VIOLATION (Rule {rule['rule_id']}): Your code matched a forbidden pattern.\n\n{rule['full_text']}")
            except re.error:
                pass
    return None

def check_file_write(tool_name, target_file, args):
    if is_tier_1_file(target_file):
        return {"decision": "force_ask", "reason": "CRITICAL PROTECTION: Attempting to modify a Tier 1 Sacred File."}

    if is_ssh_path(target_file):
        return deny("SSH PROTECTION: writing or editing files under ~/.ssh is forbidden to prevent SSH config/key injection.")

    # Debate records are written only by hive_team.py, even where a team/* branch unlocks writes
    if is_debate_record(target_file):
        return deny(DEBATE_RECORD_REASON + f"direct {tool_name} of {target_file} is forbidden.")

    # Active edit round lock and protected evidence: machine-owned files deny, the experiment ledger stops at Alan
    guarded = edit_lock_decision(target_file) or evidence_file_decision(target_file)
    if guarded:
        return guarded

    normalized_target = normalize_target(target_file)
    # Peer Team relay: a verified team/* branch unlocks code and test writes; Tier-1, .env, ~/.gemini and ~/.claude stay shut
    team_writable = is_team_branch_writable(target_file)

    # OS and Tier-1 executable code changes only through an L1 order; product code changes only on a team/* branch
    if normalized_target.endswith(EXECUTABLE_EXTS) and not team_writable:
        if is_protected_path(target_file):
            return deny(OS_PROTECTION_REASON)
        return deny(PEER_BRANCH_REASON)

    # Order gates: Variant D, Anti-Code Dictation, Sandwich Defense, quote safety, canonical tooling, design spec
    if ORDERS_FILE_NAME in normalized_target:
        order_reason = order_violation(normalized_target, resolve_resulting_content(tool_name, target_file, args))
        if order_reason:
            return deny(order_reason)

    raw_target = target_file.replace("\\", "/").lower()
    file_name = raw_target.split("/")[-1]

    if tool_name in ("write_to_file", "write_file"):
        if file_name.startswith(GARBAGE_PREFIXES) and not (".scratchpad" in raw_target or "/tests/" in raw_target):
            return deny(f"ZERO-GARBAGE PROTOCOL VIOLATION.\n\n{extract_rule('2.2')}")
    elif ("/tests/" in raw_target or file_name.startswith("test_")) and not team_writable:
        return {"decision": "force_ask", "reason": "TEST IMMUTABILITY SHIELD: Explicit User Approval required."}

    return None

def needs_vault(raw_cmdline):
    """True when a command runs python or docker beyond the approved OS helpers, the read-only reconciler and pytest."""
    residual = without_helper_runs(strip_shell_comments(raw_cmdline))
    if is_genuine_pytest(residual):
        residual = re.sub(PYTEST_MODULE_REGEX, " ", residual, flags=re.IGNORECASE)
    lowered = residual.lower()
    return "python" in lowered or "docker" in lowered

def is_single_literal_launcher_call(raw_cmdline, project_dir):
    """True iff raw_cmdline (comment-stripped) is strictly one literal `python <approved l1_launcher.py> <abs project_dir>`
    statement with zero shell metacharacters, chaining, redirection, or variable expansion."""
    cmd = strip_shell_comments(str(raw_cmdline or "")).strip()
    if not cmd or not project_dir or re.search(r'[;&|\r\n$`()<>]', cmd):
        return False
    match = re.fullmatch(
        r'(?:python3?(?:\.exe)?)[ \t]+(?:"([^"\n]+)"|\'([^\'\n]+)\'|([^\s"\']+))[ \t]+'
        r'(?:"([^"\n]+)"|\'([^\'\n]+)\'|([^\s"\']+))', cmd, flags=re.IGNORECASE)
    if not match:
        return False
    script = next(g for g in match.groups()[:3] if g is not None)
    workspace = next(g for g in match.groups()[3:] if g is not None)
    approved_launchers = {fold(p) for p in APPROVED_HELPER_PATHS if fold(p).endswith('/l1_launcher.py')}
    return (fold(script) in approved_launchers and os.path.isabs(workspace)
            and fold(os.path.abspath(workspace)) == fold(os.path.abspath(project_dir)))


def check_run_command(args, transcript_path, workspace_paths=None):
    raw_cmdline = str(args.get("CommandLine", "") or "")
    cmdline = raw_cmdline.lower()
    default_cwd = workspace_paths[0] if isinstance(workspace_paths, list) and workspace_paths else ""
    cwd = str(args.get("Cwd", "") or default_cwd or "")
    invokes_claude = is_claude_invocation(cmdline)

    # L0 -> L1 Execution Reminder
    if re.search(CLAUDE_CLI_REGEX, cmdline):
        if not re.search(r'--model\s+[\'"]?(opus|sonnet|haiku|fable|claude-fable-5-2)[\'"]?(\s|$)', cmdline):
            return deny("L1 DELEGATION FAILURE: You forgot to specify the model! You must include `--model \"sonnet\"` (default), `--model \"fable\"` (deep agentic / tier 4), or `--model \"opus\"` (tier 3) in your command.")
        if "$null |" not in cmdline and "< nul" not in cmdline and not re.search(STDIN_PIPE_REGEX, cmdline):
            return deny("L1 DELEGATION FAILURE: You forgot to pipe a null input to Claude! You must pipe the orders into it (`Get-Content <orders> -Raw | claude -p ...`) or prepend `$null | ` to prevent the CLI from hanging on TTY.")
        if "--dangerously-skip-permissions" not in cmdline:
            return deny("L1 DELEGATION FAILURE: You forgot to bypass permissions! You must include `--dangerously-skip-permissions`.")
        if "--add-dir" not in cmdline:
            return deny("L1 DELEGATION FAILURE: You forgot to whitelist the target directory! You must include `--add-dir \"<absolute_path>\"`.")

    # Ref-target guard: main/master of a Hive product subproject never moves directly, from any branch
    ref_guard = git_main_guard_violation(raw_cmdline, cwd)
    if ref_guard:
        return ref_guard

    if has_git_commit_subcommand(raw_cmdline):
        # Project Governance Gate: no commit in a project that was never onboarded
        governance = commit_violation(strip_shell_comments(raw_cmdline), cwd)
        if governance:
            return deny(governance)
        # Test-Driven Verification
        if not check_recent_tests(transcript_path):
            return deny("TEST-DRIVEN VERIFICATION FAILURE: No successful test run was found in the transcript (a pytest, unittest, vitest, jest, npm test, npm run build or tsc --noEmit command that exited with code 0). Run the isolated tests before committing.")

    if needs_vault(raw_cmdline):
        normalized_cwd = cwd.replace("\\", "/")
        if "the_hive/" in normalized_cwd.lower():
            if not os.path.exists(os.path.join(cwd, ".env")):
                return deny(f"VAULT DISTRIBUTION RULE VIOLATION.\n\n{extract_rule('2.3')}")

    # Terminal Sterilization: no redirection to code, no inline file writers, no raw python/node (except pytest).
    # The sanctioned `Get-Content orders | claude -p ...` pipeline carries none of these tokens and passes through.
    sterilization = (check_terminal_sterilization(raw_cmdline)
                     or deploy_command_decision(raw_cmdline, args.get("Cwd"), fallback_cwd=default_cwd))
    if sterilization:
        return sterilization
    peer = (debate_record_shell_violation(raw_cmdline) or evidence_shell_violation(raw_cmdline)
            or peer_command_decision(raw_cmdline, cwd))
    if peer:
        return peer

    # Absolute Context Law (Blindness Cure)
    if any(agent in cmdline for agent in ["claude", "aider", "swe-agent", "sweagent"]):
        if not has_absolute_path_arg(cmdline):
            return deny("THE ABSOLUTE CONTEXT LAW (Ley 6.9): Stateless agents suffer from spatial blindness. Your command must contain absolute paths (e.g. C:\\Users\\... or /opt/...).")

    if invokes_claude:
        # Project Governance Gate: an unconfigured project only accepts its own onboarding order
        governance = launch_violation(invocation_dirs(raw_cmdline, cwd), strip_shell_comments(raw_cmdline), cwd)
        if governance:
            return deny(governance)
        project_dir = resolve_project_dir(raw_cmdline, cwd)
        loop_violation = check_persistence_loop(project_dir, transcript_path)
        if loop_violation:
            return loop_violation
        # Peer Team default: product-code orders go through hive_team.py, never through the legacy launcher
        legacy = legacy_launcher_violation(project_dir)
        if legacy:
            return legacy
        # Single literal Opus-reviewed l1_launcher.py call passes autonomously (0 HITL popup); chained/Tier-1/CLI stop at Alan
        if is_single_literal_launcher_call(raw_cmdline, project_dir) and is_opus_approved_launcher_order(project_dir):
            return None
        # Every surviving invocation still stops at the Human Architect
        return {"decision": "force_ask", "reason": f"{HITL_REASON} Loop documents verified in: {project_dir}"}

    return None

def process_pre_tool(payload):
    tool_call = payload.get("toolCall") or {}
    tool_name = tool_call.get("name", "")
    args = tool_call.get("args")
    if not isinstance(args, dict):
        args = {}
    target_file = str(args.get("TargetFile") or args.get("Path") or "")

    # 1. TERMINAL LAYER
    workspace_paths = payload.get("workspacePaths")
    cwd_hint = str(args.get("Cwd") or (workspace_paths[0] if isinstance(workspace_paths, list) and workspace_paths else "") or "")
    if tool_name == "run_command":
        decision = check_run_command(args, payload.get("transcriptPath", ""), workspace_paths)
        if decision:
            return park_or_ask(decision, cwd_hint)

    # 2. DYNAMIC LAYER
    code_content = incoming_content(args)
    if code_content:
        decision = check_dynamic_rules(target_file, code_content)
        if decision:
            return park_or_ask(decision, cwd_hint)

    # 3. HARDCODED LAYER
    if tool_name in WRITE_TOOLS:
        decision = check_file_write(tool_name, target_file, args)
        if decision:
            return park_or_ask(decision, cwd_hint or os.path.dirname(target_file))

    return {"decision": "allow"}

def main():
    try:
        input_data = sys.stdin.buffer.read().decode("utf-8-sig", errors="replace")
        if not input_data.strip():
            print(json.dumps({"decision": "allow"}))
            return

        payload = json.loads(input_data)

        if "toolCall" in payload:
            result = process_pre_tool(payload)
            print(json.dumps(result))
        elif "invocationNum" in payload:
            result = process_pre_invocation(payload)
            print(json.dumps(result))
        else:
            print(json.dumps({"decision": "allow"}))

    except Exception as e:
        print(json.dumps({"decision": "deny", "reason": f"Enforcer crashed: {str(e)}"}))

if __name__ == "__main__":
    main()
