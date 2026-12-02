"""Project Governance Gate: a project must be onboarded (local CLAUDE.md, root AGENTS.md, modular rules, loop documents) before its code is mutated."""
import importlib
import os
import re
import sys

from hive_common import fold, read_text
from hive_project import LOOP_FILES, governing_project, is_monorepo_root

CLAUDE_FILE = "CLAUDE.md"
AGENTS_FILE = "AGENTS.md"
RULES_DIR = ".claude/rules"
RULES_LABEL = RULES_DIR + "/"
RULE_EXT = ".md"

# Orders files named by a launch command (quoted or bare): the text Claude will receive.
ORDERS_PATH_REGEX = r'"([^"\n]*l1_orders[\w\-]*\.txt)"|\'([^\'\n]*l1_orders[\w\-]*\.txt)\'|([^\s"\'|;<>()]*l1_orders[\w\-]*\.txt)'
# `TARGET: <path>` lines of a Variant D order.
TARGET_LINE_REGEX = r'(?im)^[ \t]*(?:[-*][ \t]*)?TARGET[ \t]*:[ \t]*(.+?)[ \t\r]*$'
TARGET_WRAPPERS = '`\'" \t'
# `TARGETS:` bullet items inside `<task>` (the boundaries of l1_post_verify.target_paths), quotes and `(notes)` stripped.
TASK_BLOCK_REGEX = re.compile(r'<task>(.*?)</task>', re.DOTALL | re.IGNORECASE)
TARGETS_LABEL_REGEX = re.compile(r'^\s*TARGETS\s*:', re.IGNORECASE)
TARGET_ITEM_REGEX = re.compile(r'^\s*(?:[-*]\s+)?[`\'"]?((?:[A-Za-z]:)?[\w.\-\\/]*\.\w+)[`\'"]?(?:\s+\([^)]*\))?\s*$')
# Directories a command may commit in besides Cwd: `git -C <dir>` and `cd <dir>` / `Set-Location <dir>`.
GIT_DIR_REGEX = r'(?<![\w\-])-C\s+(?:"([^"\n]+)"|\'([^\'\n]+)\'|([^\s"\'|;&]+))'
CHDIR_REGEX = (
    r'(?im)(?:^|[;&|({])\s*(?:cd|chdir|pushd|sl|set-location|push-location)\s+(?:/d\s+|-(?:literal)?path\s+)?'
    r'(?:"([^"\n]+)"|\'([^\'\n]+)\'|([^\s"\';&|)]+))'
)

# How an order target relates to a project: its Claude configuration, a loop document, or anything else inside it.
CONFIG, LOOP, APPLICATION = "config", "loop", "application"

ALERT_HEADER = "[PROJECT GOVERNANCE ALERT: ONBOARDING REQUIRED]"
ALERT_DIRECTIVE = (
    "DIRECTIVE: This workspace has not been onboarded to The Hive AI Architecture. L0 must initiate project onboarding "
    "(deep context ingestion of INFRASTRUCTURE.yml, entrypoints, and APIs; synthesize IDEA.md/TASKS.md; and scaffold local "
    "CLAUDE.md, root AGENTS.md and modular .claude/rules/ in one atomic Mode 1 order via L1) before attempting application code modifications."
)
UNCONFIGURED_REASON_HEAD = "PROJECT GOVERNANCE VIOLATION: Cannot mutate application code in an unconfigured project ("
UNCONFIGURED_REASON_TAIL = "). You must onboard the project first by creating its local CLAUDE.md, root AGENTS.md and .claude/rules/ based on deep contextual analysis."
COMMIT_REASON = "PROJECT GOVERNANCE VIOLATION: Cannot commit in a project missing local CLAUDE.md, AGENTS.md or .claude/rules/."
UPGRADE_ENV, UPGRADE_STATE, RECONCILER, FINDINGS_LIMIT = "HIVE_ENFORCE_OS_UPGRADE", "UPGRADE_REQUIRED", "hive_os_reconciler", 10
HERE = os.path.dirname(os.path.abspath(__file__))
UPGRADE_HEADER = "[PROJECT GOVERNANCE ALERT: OS UPGRADE REQUIRED]"
UPGRADE_DIRECTIVE = ("DIRECTIVE: This workspace runs outdated Hive OS governance. L0 must execute project-onboarder Mode 2 (OS Governance "
                     "Upgrade) on CLAUDE.md, AGENTS.md, IDEA.md, or .claude/rules/, through one L1 order, before mutating application code.")
UPGRADE_HEAD = "PROJECT GOVERNANCE UPGRADE VIOLATION: Cannot "


def has_modular_rules(project_dir):
    rules_dir = os.path.join(project_dir, RULES_DIR)
    try:
        return os.path.isdir(rules_dir) and any(name.lower().endswith(RULE_EXT) for name in os.listdir(rules_dir))
    except OSError:
        return False

def missing_claude_config(project_dir):
    """Returns the local configuration a project lacks, in order: CLAUDE.md, root AGENTS.md, and .claude/rules/ holding at least one .md rule."""
    missing = [name for name in (CLAUDE_FILE, AGENTS_FILE) if not os.path.isfile(os.path.join(project_dir, name))]
    if not has_modular_rules(project_dir):
        missing.append(RULES_LABEL)
    return missing

def missing_governance(project_dir):
    """Returns every governance artifact a project lacks: its Claude configuration and its loop documents."""
    return missing_claude_config(project_dir) + [name for name in LOOP_FILES if not os.path.isfile(os.path.join(project_dir, name))]

def upgrade_scope(project_dir):
    """True for a direct Hive subproject (its parent is the monorepo root), or for any project when HIVE_ENFORCE_OS_UPGRADE is 1."""
    return is_monorepo_root(os.path.dirname(os.path.abspath(project_dir))) or os.environ.get(UPGRADE_ENV) == "1"

def reconcile_findings(project_dir, auto_heal=True):
    """Returns the POSIX findings of an UPGRADE_REQUIRED project in upgrade scope, else []. hive_os_reconciler imports this
    module at top level, so it is imported lazily here. A reconciler failure fails closed as one ERROR finding."""
    if not project_dir or not os.path.isdir(project_dir) or not upgrade_scope(project_dir):
        return []
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    try:
        outcome = importlib.import_module(RECONCILER).reconcile_workspace(project_dir, auto_heal=auto_heal)
        return [str(line) for line in outcome.get("posix", [])] if outcome.get("state") == UPGRADE_STATE else []
    except Exception as exc:
        return [f"{project_dir}:1:1: [ERROR] {RECONCILER} failed: {type(exc).__name__}: {exc}"]

def governance_alert(workspace):
    """Returns the onboarding alert block of an unonboarded workspace, the OS upgrade alert block of an UPGRADE_REQUIRED one
    (after Layer 0 healing), or None when it is HEALTHY or is the monorepo root."""
    if is_monorepo_root(workspace):
        return None
    missing = missing_governance(workspace)
    if missing:
        return "\n".join([ALERT_HEADER, "Workspace: " + str(workspace), "Missing Components: " + ", ".join(missing), ALERT_DIRECTIVE])
    findings = reconcile_findings(workspace, auto_heal=True)
    if not findings:
        return None
    return "\n".join([UPGRADE_HEADER, "Workspace: " + str(workspace), "Findings:"] + ["  " + line for line in findings[:FINDINGS_LIMIT]] + [UPGRADE_DIRECTIVE])

def absolute(path, base):
    return path if os.path.isabs(path) or not base else os.path.join(base, path)

def governed_projects(paths):
    """Returns the distinct projects owning the paths. Paths outside any project (or under the bare monorepo root) own none."""
    projects = []
    for path in paths:
        if path and os.path.isabs(path):
            project_dir = governing_project(path)
            if project_dir and project_dir not in projects:
                projects.append(project_dir)
    return projects

def task_targets(orders):
    """Returns the bullet paths under each TARGETS: label of the <task> blocks, stopping at the first non-path line."""
    paths = []
    for block in TASK_BLOCK_REGEX.finditer(orders):
        lines = block.group(1).splitlines()
        for index in [index for index, line in enumerate(lines) if TARGETS_LABEL_REGEX.match(line)]:
            for item in map(TARGET_ITEM_REGEX.match, lines[index + 1:]):
                if item is None:
                    break
                paths.append(item.group(1))
    return paths

def read_orders(cmdline, cwd, directories=()):
    """Returns the orders files a launch command names, the ones that cannot be read, and the TARGET lines and TARGETS:
    items they declare."""
    named, unreadable, targets = [], [], []
    for match in re.finditer(ORDERS_PATH_REGEX, cmdline, flags=re.IGNORECASE):
        orders_file = absolute(next(group for group in match.groups() if group), cwd)
        if orders_file not in named:
            named.append(orders_file)
    if not named:
        for directory in directories:
            if directory and os.path.isabs(directory):
                candidate = os.path.join(directory, ".scratchpad", "l1_orders.txt")
                if os.path.isfile(candidate) and candidate not in named:
                    named.append(candidate)
    for orders_file in named:
        orders = read_text(orders_file)
        if orders is None:
            unreadable.append(orders_file)
            continue
        for target in [line.strip(TARGET_WRAPPERS) for line in re.findall(TARGET_LINE_REGEX, orders)] + task_targets(orders):
            targets.append(absolute(target, cwd))
    return named, unreadable, targets

def artifact_kind(target, project_dir):
    """Classifies an order target against a project: CONFIG (CLAUDE.md, root AGENTS.md, .claude/rules/), LOOP, APPLICATION
    (everything else inside it, retired .agents/rules/ included), or None when it lies outside the project."""
    path, root = fold(target), fold(project_dir)
    if not path.startswith(root + "/"):
        return None
    relative = path[len(root) + 1:]
    if relative.rsplit("/", 1)[-1] == CLAUDE_FILE.lower() or relative == AGENTS_FILE.lower():
        return CONFIG
    if relative == RULES_DIR or (relative.startswith(RULES_LABEL) and os.path.splitext(relative)[1] in ("", RULE_EXT)):
        return CONFIG
    if relative in [name.lower() for name in LOOP_FILES]:
        return LOOP
    return APPLICATION

def onboarding_findings(project_dir, named, unreadable, targets):
    """Returns why a launch is not the atomic onboarding of project_dir: empty only when its orders touch no APPLICATION
    target there and cover every component missing_claude_config still reports."""
    if not named:
        return ["the command names no l1_orders file, so the order cannot be verified"]
    if unreadable:
        return [f"{', '.join(unreadable)} cannot be read from disk"]
    kinds = [(target, artifact_kind(target, project_dir)) for target in targets]
    application = [target for target, kind in kinds if kind == APPLICATION]
    if application:
        return [f"the orders target {', '.join(application)}"]
    if not any(kind == CONFIG for _, kind in kinds):
        return [f"the orders declare no TARGET for the {CLAUDE_FILE}, {AGENTS_FILE} or {RULES_LABEL} of this project"]
    uncovered = [label for label in missing_claude_config(project_dir) if not any(covers(label, target, project_dir) for target in targets)]
    if uncovered:
        return [f"the orders declare no TARGET for the missing {', '.join(uncovered)} of this project (Mode 1 onboarding is one atomic order)"]
    return []

def covers(label, target, project_dir):
    """True when target creates the missing component label: root CLAUDE.md, root AGENTS.md, or a .claude/rules/*.md rule."""
    path, root = fold(target), fold(project_dir)
    if not path.startswith(root + "/"):
        return False
    relative = path[len(root) + 1:]
    if label == RULES_LABEL:
        return relative.startswith(RULES_LABEL) and relative.endswith(RULE_EXT)
    return relative == label.lower()

def upgrade_findings_denied(project_dir, named, unreadable, targets):
    """Returns why a launch is not a governance upgrade of project_dir (empty when its targets there are only CONFIG or LOOP)."""
    if not named or unreadable:
        return onboarding_findings(project_dir, named, unreadable, targets)
    kinds = [(target, artifact_kind(target, project_dir)) for target in targets]
    application = [target for target, kind in kinds if kind == APPLICATION]
    if application:
        return [f"the orders target {', '.join(application)}"]
    if not any(kind in (CONFIG, LOOP) for _, kind in kinds):
        return [f"the orders declare no TARGET for the {CLAUDE_FILE}, {AGENTS_FILE}, IDEA.md or {RULES_LABEL} of this project"]
    return []

def launch_violation(directories, cmdline, cwd):
    """Governance gate of a Claude launch. Every project the launch reaches (its --add-dir and Cwd directories and the
    TARGET paths of its orders) must be configured, unless the orders are the onboarding of that very project.
    An UPGRADE_REQUIRED Hive subproject only accepts orders that remediate its governance. Returns the denial reason, or None."""
    named, unreadable, targets = read_orders(cmdline, cwd, directories)
    for project_dir in governed_projects(list(directories) + targets):
        missing = missing_claude_config(project_dir)
        findings = onboarding_findings(project_dir, named, unreadable, targets) if missing else []
        if findings:
            return f"{UNCONFIGURED_REASON_HEAD}{project_dir}{UNCONFIGURED_REASON_TAIL} Details: missing {', '.join(missing)}; {'; '.join(findings)}."
        upgrade = [] if missing else reconcile_findings(project_dir, auto_heal=False)
        denied = upgrade_findings_denied(project_dir, named, unreadable, targets) if upgrade else []
        if denied:
            return (f"{UPGRADE_HEAD}mutate application code in a workspace with outdated governance ({project_dir}). Remediate "
                    f"CLAUDE.md, AGENTS.md, IDEA.md, or .claude/rules/ first. Details: {'; '.join(upgrade[:FINDINGS_LIMIT])}; {'; '.join(denied)}.")
    return None

def commit_dirs(cmdline, cwd):
    """Returns every directory a command may commit in: Cwd, `git -C <dir>` and `cd <dir>` targets."""
    directories = [cwd]
    for pattern in (GIT_DIR_REGEX, CHDIR_REGEX):
        for match in re.finditer(pattern, cmdline):
            directories.append(absolute(next(group for group in match.groups() if group), cwd))
    return directories

def commit_violation(cmdline, cwd):
    """Governance gate of `git commit`: no commit in a project lacking its local Claude configuration
    or in an UPGRADE_REQUIRED Hive subproject. Returns the denial reason, or None."""
    for project_dir in governed_projects(commit_dirs(cmdline, cwd)):
        missing = missing_claude_config(project_dir)
        if missing:
            return f"{COMMIT_REASON} Details: {project_dir} lacks {', '.join(missing)}."
        upgrade = reconcile_findings(project_dir, auto_heal=False)
        if upgrade:
            return f"{UPGRADE_HEAD}commit in a workspace with outdated governance ({project_dir}). Details: {'; '.join(upgrade[:FINDINGS_LIMIT])}."
    return None
