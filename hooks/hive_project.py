"""Project topology: where a subproject starts and which directories a Claude invocation names."""
import os
import re

ADD_DIR_REGEX = r'--add-dir[=\s]+[\\`]*(?:"([^"]+?)[\\`]*"|\'([^\']+)\'|([^\s"\'|;>]+))'
LAUNCHER_DIR_REGEX = r'l1_launcher\.py["\']?[ \t]+(?:"([^"\n]+?)[\\`]*"|\'([^\'\n]+)\'|([^\s"\'|;&<>]+))'

# Persistence Loop (Idea -> Task List -> Audit)
LOOP_FILES = ("IDEA.md", "TASKS.md", "AUDIT.md")
MONOREPO_ROOT_MARKERS = (".env.global", "INFRASTRUCTURE.yml")
REPOSITORY_MARKER = ".git"


def is_monorepo_root(directory):
    return any(os.path.isfile(os.path.join(directory, marker)) for marker in MONOREPO_ROOT_MARKERS)

def holds_loop_document(directory):
    return any(os.path.isfile(os.path.join(directory, name)) for name in LOOP_FILES)

def holds_repository(directory):
    return os.path.exists(os.path.join(directory, REPOSITORY_MARKER))

def is_hive_os_scripts(directory):
    """True for a direct scripts folder of a monorepo root: Hive OS tooling, not a product subproject."""
    current = os.path.normpath(directory)
    parent = os.path.dirname(current)
    return parent != current and os.path.basename(current).lower() == "scripts" and is_monorepo_root(parent)

def nearest_project_dir(start_dir, qualifies):
    """Returns the nearest directory at or above start_dir accepted by qualifies. Neither the monorepo root nor its
    direct scripts folder (Hive OS tooling) ever qualifies."""
    current = os.path.normpath(start_dir)
    while True:
        if is_monorepo_root(current) or is_hive_os_scripts(current):
            return None
        if qualifies(current):
            return current
        parent = os.path.dirname(current)
        if parent == current:
            return None
        current = parent

def find_project_dir(start_dir):
    """Returns the nearest directory at or above start_dir holding a loop document. The monorepo root never qualifies."""
    return nearest_project_dir(start_dir, holds_loop_document)

def governing_project(path):
    """Returns the project that owns a path: the nearest loop-document directory, else the nearest repository."""
    return find_project_dir(path) or nearest_project_dir(path, holds_repository)

def invocation_dirs(raw_cmdline, cwd):
    """Returns the directories a Claude invocation names: every --add-dir, l1_launcher target, then Cwd."""
    candidates = []
    for pattern in (ADD_DIR_REGEX, LAUNCHER_DIR_REGEX):
        for match in re.finditer(pattern, raw_cmdline, flags=re.IGNORECASE):
            value = next((group for group in match.groups() if group), "").strip().rstrip("\\`/")
            if value and not os.path.isabs(value) and cwd:
                value = os.path.join(cwd, value)
            candidates.append(value)
    candidates.append(cwd)
    return candidates

def resolve_project_dir(raw_cmdline, cwd):
    """Returns the target subproject of a Claude invocation: the first --add-dir (then Cwd) inside a project with loop documents."""
    for candidate in invocation_dirs(raw_cmdline, cwd):
        if candidate and os.path.isabs(candidate):
            project_dir = find_project_dir(candidate)
            if project_dir:
                return project_dir
    return None
