"""Terminal Sterilization (WoW V10): closes every channel by which L0 could write or mutate source from the shell."""
import os
import re

from hive_common import default_hive_root, deny, fold
from hive_shell_text import join_line_continuations, split_statements, split_statements_all, strip_shell_comments

# Source-file extensions L0 must never create or mutate from the terminal (documents .md/.txt are deliberately excluded).
CODE_FILE_EXT_GROUP = (
    r'(?:py|pyw|pyi|ipynb|js|jsx|mjs|cjs|ts|tsx|mts|cts|vue|svelte|html?|css|scss|'
    r'go|rs|c|h|cpp|cc|hpp|cs|java|kt|scala|swift|rb|php|pl|lua|dart|sql|'
    r'sh|bash|zsh|ps1|psm1|bat|cmd|vbs)'
)
# Output redirection that writes a source file: `> foo.py`, `>> dir/bar.ts`; fd forms (`2>&1`, `1>log`) are excluded.
REDIRECT_TO_CODE_REGEX = r'(?<![0-9&])>>?\s*[^|\n;&>]*?\.' + CODE_FILE_EXT_GROUP + r'\b'
# In-place stream edit of a source file: `sed -i ... foo.py` (sed scripts use `|` as a delimiter, so only
# statement separators end the match, not a pipe).
SED_INPLACE_TO_CODE_REGEX = r'\bsed\b[^\n;&]*?-i\b[^\n;&]*?\.' + CODE_FILE_EXT_GROUP + r'\b'
# `tee` writing a source file.
TEE_TO_CODE_REGEX = r'\btee\b[^|\n;&]*?\.' + CODE_FILE_EXT_GROUP + r'\b'
# PowerShell / .NET / fs file-writing invocations aimed at a source file.
PS_WRITE_TO_CODE_REGEX = (
    r'(?:set-content|add-content|out-file|writeallbytes|writealllines|writealltext|'
    r'writefilesync|writefile|\.write(?:line|lines|alltext)?\s*\()[^|\n;&]*?\.'
    + CODE_FILE_EXT_GROUP + r'\b'
)
# Raw inline interpreter execution (native or via wsl/cmd/ssh): `python -c`, `node -e`, ...
# The bare `py` launcher is deliberately excluded: `\bpy\b` would collide with the `.py` file extension.
INLINE_INTERP_REGEX = r'\b(?:python3?|node|nodejs|deno|bun|ruby|perl)(?:\.exe)?\s+-\s*(?:c|e)\b'
# Persistent environment writes aimed at HIVE_* variables: `setx HIVE_X`, [Environment]::SetEnvironmentVariable('HIVE_X'),
# `reg add HKCU\Environment /v HIVE_X`.
HIVE_ENV_WRITE_REGEXES = (
    r'\bsetx(?:\.exe)?\s+(?:/\w+\s+)*["\x27]?HIVE_',
    r'\bSetEnvironmentVariable\s*\(\s*["\x27]?HIVE_',
    r'\breg(?:\.exe)?\s+add\b(?=[^\n;&|]*\bEnvironment\b)(?=[^\n;&|]*\bHIVE_)',
)
# Any raw interpreter run (scripts included); permitted only for a genuine pytest invocation or an approved helper script.
RAW_INTERP_REGEX = r'\b(?:python3?|node|nodejs|deno|bun)(?:\.exe)?\b'
# A genuine pytest invocation at statement head: `pytest`, `py.test`, or `python -m pytest`.
PYTEST_INVOKE_REGEX = (
    r'^\s*(?:(?:&|\.)\s+)?(?:(?:py\.test|pytest)(?:\.exe)?'
    r'|(?:(?:["\']?[^\s"\']*[\\/])?python3?(?:\.exe)?["\']?\s+-m\s+(?:py\.test|pytest)))(?=\s|$)'
)

# Helper scripts L0 may run, pinned to their live location: skill-native scripts in their skill directory and the
# canonical Hive tools in the single Hive scripts directory (HIVE_SCRIPTS_DIR, else HIVE_ROOT\scripts).
SKILLS_DIR = os.path.join(os.path.expanduser("~"), ".gemini", "config", "skills")
def default_scripts_dir(os_name=None):
    return os.environ.get("HIVE_SCRIPTS_DIR") or os.path.join(
        os.environ.get("HIVE_ROOT") or default_hive_root(os_name), "scripts")


HIVE_SCRIPTS_DIR = default_scripts_dir()
HELPER_SCRIPTS = (
    ("l1-order-compiler", "snapshot_manager.py"),
    ("ast-quality-auditor", "ast_checker.py"),
    ("ast-quality-auditor", "query_session_events.py"),
    ("l1-order-compiler", "l1_launcher.py"),
)
CANONICAL_HELPER_SCRIPTS = ("hive_retro.py", "hive_doctor.py", "hive_eval.py", "hive_arbiter.py", "hive_team.py")
# hive_eval.py is approved read-only: its scorecard writer (--out) and live model runs (--mode live) stay denied to L0.
HIVE_EVAL_WRITE_REGEX = r'\bhive_eval\.py\b[^\n;&|]*?(?:--out\b|--mode[\s=]+["\']?live\b)'
APPROVED_HELPER_PATHS = tuple(os.path.join(SKILLS_DIR, skill, "scripts", script) for skill, script in HELPER_SCRIPTS) + tuple(
    os.path.join(HIVE_SCRIPTS_DIR, script) for script in CANONICAL_HELPER_SCRIPTS)
# hive_os_reconciler.py is approved read-only: only `reconcile ... --no-heal` within one shell statement.
RECONCILER_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "hive_os_reconciler.py")
READ_ONLY_RECONCILER_ARGS = (r'(?<!\S)reconcile(?!\S)', r'(?<!\S)--no-heal(?!\S)')
STATEMENT_END_REGEX = r'[;|&\n]'
# A python interpreter followed directly by its script path (quoted or bare). An interpreter option in between never matches.
HELPER_RUN_REGEX = r'\bpython3?(?:\.exe)?["\']?[ \t]+(?:"([^"\n]*)"|\'([^\'\n]*)\'|([^\s"\'|;&<>()`]+))'

STERILIZATION_REASON = "TERMINAL STERILIZATION (WoW V10): L0 is the Architect and must never write or mutate source code from the terminal. Delegate every code mutation to L1 (Claude). Details: "
ZERO_TRUST_HANDOFF_REASON = (
    "THE ZERO-TRUST HANDOFF (WoW V10): Terminal Sterilization. L0 is strictly forbidden from running raw python/node scripts to bypass file permissions. You must use pytest for isolated testing, or Claude for executing mutations. "
    "The only approved helper scripts run as `python <absolute script path> <args>`, without interpreter options: " + ", ".join(APPROVED_HELPER_PATHS) + ", and " + RECONCILER_PATH
    + " strictly as `reconcile <workspace> --no-heal`."
)


def is_statement_pytest(stmt):
    return bool(re.search(PYTEST_INVOKE_REGEX, str(stmt or ""), re.IGNORECASE))

def is_genuine_pytest(cmdline):
    stmts = split_statements(strip_shell_comments(cmdline))
    found = False
    for stmt in stmts:
        if is_statement_pytest(stmt):
            found = True
        elif re.search(RAW_INTERP_REGEX, without_helper_runs(stmt), re.IGNORECASE):
            return False
    return found

def has_unapproved_interpreter(cmdline):
    """True when any statement (or backtick sub-segment) runs an interpreter that is neither helper nor pytest."""
    stmts = list(split_statements_all(cmdline))
    if re.search(r"\\['\"]|\^['\"]|\$['\"]", cmdline):
        stmts.extend(re.split(r'[;|&\r\n]+', cmdline))
    for stmt in stmts:
        for seg in stmt.split('`'):
            if re.search(RAW_INTERP_REGEX, without_helper_runs(seg), re.IGNORECASE) and not is_statement_pytest(seg):
                return True
    return False

def read_only_reconciler(cmdline, match):
    """True when the shell statement holding a reconciler run carries both `reconcile` and `--no-heal`."""
    statement = re.split(STATEMENT_END_REGEX, cmdline[match.end():], maxsplit=1)[0]
    return all(re.search(pattern, statement) for pattern in READ_ONLY_RECONCILER_ARGS)

def without_helper_runs(cmdline):
    """Blanks every approved helper run (interpreter + script path) and every read-only reconciler run; their arguments
    and the rest of the command stay to be judged."""
    approved = {fold(path) for path in APPROVED_HELPER_PATHS}
    reconciler = fold(RECONCILER_PATH)

    def blank(match):
        script = fold(next(group for group in match.groups() if group is not None))
        allowed = script in approved or (script == reconciler and read_only_reconciler(cmdline, match))
        return " " * len(match.group(0)) if allowed else match.group(0)

    return re.sub(HELPER_RUN_REGEX, blank, cmdline, flags=re.IGNORECASE)

def check_terminal_sterilization(cmdline):
    """Denies every terminal channel for writing or mutating source code.

    Deny rules inspect both raw and comment-stripped text (so comment-stripper quirks can never bypass).
    Allow-side evidence (pytest, approved helpers) inspects stripped statements one by one.
    """
    raw = str(cmdline or "")
    stripped = strip_shell_comments(raw)
    joined = join_line_continuations(raw)
    views = tuple(dict.fromkeys((raw, stripped, joined, strip_shell_comments(joined))))

    if any(re.search(REDIRECT_TO_CODE_REGEX, v, re.IGNORECASE) for v in views):
        return deny(STERILIZATION_REASON + "shell redirection (>, >>) writing a source file is forbidden.")

    for pattern, label in (
        (SED_INPLACE_TO_CODE_REGEX, "in-place stream edit (sed -i) of a source file"),
        (TEE_TO_CODE_REGEX, "tee writing a source file"),
        (PS_WRITE_TO_CODE_REGEX, "an inline file-writing invocation (Set-Content/Out-File/WriteAllBytes/open().write) targeting a source file"),
    ):
        if any(re.search(pattern, v, re.IGNORECASE) for v in views):
            return deny(STERILIZATION_REASON + label + " is forbidden.")

    if any(re.search(pattern, v, re.IGNORECASE) for v in views for pattern in HIVE_ENV_WRITE_REGEXES):
        return deny(STERILIZATION_REASON + "persistent environment-variable writes (setx, SetEnvironmentVariable, reg add) targeting HIVE_* are forbidden.")

    if any(re.search(HIVE_EVAL_WRITE_REGEX, v, re.IGNORECASE) for v in views):
        return deny(STERILIZATION_REASON + "hive_eval.py --out and --mode live write files; L0 runs hive_eval.py read-only.")

    if any(re.search(INLINE_INTERP_REGEX, v, re.IGNORECASE) for v in views):
        return deny(STERILIZATION_REASON + "raw `python -c` / `node -e` execution is forbidden (it is the classic code-mutation backdoor).")

    # Every statement (across raw, stripped, and line-joined views) running a raw interpreter must be pytest or helper.
    if any(has_unapproved_interpreter(v) for v in views):
        return deny(ZERO_TRUST_HANDOFF_REASON)

    return None
