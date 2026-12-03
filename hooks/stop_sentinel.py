"""Stop hook of L0: holds a voluntary stop while a turn that ran hive_team.py discuss omits Claude's verbatim
'Resumen para Alan', and records telemetry-only PEER_DEBATE_MISSED events. A payload with fullyIdle false,
continuationActive true, or an integer executionNum > 0 yields allow at once, so Antigravity 2.0 reactive
background-task wakeup sleeps cleanly until the background run_command or subagent completes."""
import hashlib
import importlib.util
import json
import os
import re
import shlex
import sys
import tempfile
import unicodedata
from datetime import datetime, timezone

# The bricks live beside this file. The hook is also loaded by path, so their directory is put on sys.path explicitly.
BRICK_DIR = os.path.dirname(os.path.abspath(__file__))
if BRICK_DIR not in sys.path:
    sys.path.insert(0, BRICK_DIR)

try:
    from hive_common import read_text
except Exception:
    # A missing or broken brick fails open: a Stop hook that cannot decide never locks the agent
    print(json.dumps({"decision": "allow"}))
    raise SystemExit(0) from None

try:
    from hive_plain_report import plain_spanish_findings
except Exception:
    plain_spanish_findings = None
try:
    from hive_debate_gate import stop_debate_check
except Exception:
    stop_debate_check = None

# Only a stop the model chose is inspected. Errors, step limits and unknown reasons always pass.
VOLUNTARY_STOPS = ("notoolcall", "modelstop")
USER_INPUT = "USER_INPUT"
PLANNER_RESPONSE = "PLANNER_RESPONSE"
FULL_TRANSCRIPT = "transcript_full.jsonl"
TRUNCATION_REGEX = re.compile(r"<truncated \d+ bytes>")
DISCUSS_REGEX = re.compile(r"(?:^|[\s'\"\\/])hive_team\.py['\"]?\s+discuss(?=\s|$)(.*)", re.I | re.S)
COMMAND_BREAK_REGEX = re.compile(r"\r?\n|;|&&|\|\||\|")
DISCUSS_VALUE_FLAGS = ("--brief", "--order", "--model", "--kind", "--mode", "--topic", "--conversation", "--transcript")
DISCUSS_LIST_FLAGS = ("--arbiter-files",)
HELP_FLAGS = frozenset(("-h", "--help"))
CWD_KEYS = ("Cwd", "cwd", "WorkingDirectory")
COMMAND_KEYS = ("commandline", "command", "cmd")
MAX_UNWRAP = 3
PEER_REPLY_REL = os.path.join(".scratchpad", "peer_reply.md")
ATTEMPTS_REL = os.path.join(".scratchpad", "discuss_attempts.json")
RESUMEN_HEADING_REGEX = re.compile(r"^\s{0,3}(?:#{1,6}\s*)?[*_]*\s*resumen para alan\b[*_:\s]*(.*)$", re.I)
SECTION_END_REGEX = re.compile(r"^\s{0,3}(?:#{1,6}\s+\S|VERDICT:)", re.I)
RESUMEN_MIN_CHARS = 20
BULLET_REGEX = re.compile(r"^(?:\s*>)*\s*(?:[-*+]|\d+[.)])\s+")
MARKDOWN_CHARS_REGEX = re.compile(r"[*_`#>~|]")
MISSED_MIN_TOOL_CALLS = 3
MISSED_MIN_CHARS = 2500
MISSED_MIN_SECTIONS = 2
HEADING_REGEX = re.compile(r"^\s{0,3}#{1,6}\s+\S", re.M)
NUMBERED_STEP_REGEX = re.compile(r"^\s*\d+[.)]\s+\S", re.M)
PLAN_TERMS_REGEX = re.compile(r"\b(?:plan|diagnost|causa raiz|root cause|remedi|rollback|arquitect|architect|"
                              r"propuesta|proposal|migraci|migrat|opcion|option)")
PEER_DEBATE_MISSED = "PEER_DEBATE_MISSED"
MISSED_FILE_REL = os.path.join(".scratchpad", "peer_debate_missed.json")
HIVE_SCRIPTS_DEFAULT = os.path.dirname(BRICK_DIR)


def allow():
    return {"decision": "allow"}


def warn(reason):
    """Emit one ASCII POSIX diagnostic line on stderr; the JSON decision on stdout stays clean. Never raises."""
    text = " ".join(str(reason).split()).encode("ascii", "replace").decode("ascii")
    try:
        sys.stderr.write(os.path.abspath(__file__) + ":1:1: [WARNING] " + text + "\n")
    except Exception:
        pass


def is_voluntary_stop(termination_reason):
    """True for NO_TOOL_CALL (any case), legacy modelstop, or a payload that names no reason."""
    if termination_reason in (None, ""):
        return True
    if not isinstance(termination_reason, str):
        return False
    normalized = re.sub(r"[^a-z]", "", termination_reason.lower())
    return any(token in normalized for token in VOLUNTARY_STOPS)


def read_jsonl(path):
    """Returns the dict records of a JSONL file, skipping malformed lines; None when the file is unreadable."""
    if not isinstance(path, str) or not path.strip() or not os.path.isfile(path):
        return None
    content = read_text(path)
    if content is None:
        return None
    records = []
    for line in content.splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def split_turn(steps):
    """Returns (last USER_INPUT step_index, steps strictly after it); the whole transcript when no USER_INPUT exists."""
    last = None
    for position, step in enumerate(steps):
        if step.get("type") == USER_INPUT:
            last = position
    if last is None:
        return None, steps
    return steps[last].get("step_index", last), steps[last + 1:]


def unwrap(value):
    """Decodes JSON-encoded string arguments, such as the double-quoted CommandLine values of Antigravity 2.0."""
    for _ in range(MAX_UNWRAP):
        if not isinstance(value, str):
            break
        text = value.strip()
        if not text or text[0] not in "\"{[":
            break
        try:
            value = json.loads(text)
        except ValueError:
            break
    return value


def string_values(value):
    """Yields every string leaf of a decoded argument structure."""
    value = unwrap(value)
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from string_values(item)
    elif isinstance(value, list):
        for item in value:
            yield from string_values(item)


def split_args(segment):
    try:
        tokens = shlex.split(segment, posix=False)
    except ValueError:
        tokens = segment.split()
    return [token.strip("'\"") for token in tokens]


def discuss_positional(tokens):
    """Returns the first positional discuss argument, skipping flags and their option values."""
    skip, in_list = False, False
    for token in tokens:
        if skip:
            skip = False
            continue
        if token.startswith("-"):
            name = token.split("=", 1)[0].lower()
            in_list = name in DISCUSS_LIST_FLAGS and "=" not in token
            skip = name in DISCUSS_VALUE_FLAGS and "=" not in token
            continue
        if in_list or not token:
            continue
        return token
    return None


def discuss_targets(command):
    """Returns the workspace argument of every hive_team.py discuss debate in a command line ('' when absent);
    a --help invocation is not a debate."""
    targets = []
    for segment in COMMAND_BREAK_REGEX.split(command):
        match = DISCUSS_REGEX.search(segment)
        tokens = split_args(match.group(1)) if match else []
        if match and not HELP_FLAGS.intersection(tokens):
            targets.append(discuss_positional(tokens) or "")
    return targets


def resolve_target(target, args):
    if not target or os.path.isabs(target):
        return target
    for key in CWD_KEYS:
        cwd = unwrap(args.get(key)) if isinstance(args, dict) else None
        if isinstance(cwd, str) and cwd.strip():
            return os.path.normpath(os.path.join(cwd, target))
    return target


def command_texts(args):
    """Yields the shell command strings of a tool call; free-text fields such as summaries are never scanned."""
    if isinstance(args, dict):
        for key, value in args.items():
            if isinstance(key, str) and key.lower() in COMMAND_KEYS:
                yield from string_values(value)
    elif isinstance(args, str):
        yield args


def inspect_tool_calls(turn_steps):
    """Returns (tool call count, discuss workspace targets in call order) for the planner steps of the turn."""
    count, targets = 0, []
    for step in turn_steps:
        if step.get("type") != PLANNER_RESPONSE or not isinstance(step.get("tool_calls"), list):
            continue
        for call in step["tool_calls"]:
            count += 1
            args = unwrap(call.get("args")) if isinstance(call, dict) else None
            for text in command_texts(args):
                targets.extend(resolve_target(target, args) for target in discuss_targets(text))
    return count, targets


def step_content(step):
    content = step.get("content")
    if not isinstance(content, str) or content.strip() in ("", "None"):
        return None
    return content


def is_truncated(step, content):
    fields = step.get("truncated_fields")
    return (isinstance(fields, list) and "content" in fields) or bool(TRUNCATION_REGEX.search(content))


def full_content(transcript_path, step_index):
    """Returns the untruncated content of step_index from the sibling transcript_full.jsonl, else None."""
    sibling = os.path.join(os.path.dirname(os.path.abspath(transcript_path)), FULL_TRANSCRIPT)
    for record in read_jsonl(sibling) or []:
        if record.get("step_index") == step_index and record.get("type") == PLANNER_RESPONSE:
            return step_content(record)
    return None


def final_response(transcript_path, turn_steps):
    """Returns the content of the last PLANNER_RESPONSE with text, recovered from transcript_full.jsonl if truncated."""
    for step in reversed(turn_steps):
        if step.get("type") != PLANNER_RESPONSE:
            continue
        content = step_content(step)
        if content is None:
            continue
        if is_truncated(step, content) and step.get("step_index") is not None:
            content = full_content(transcript_path, step["step_index"]) or content
        return content
    return ""


def load_turn(transcript_path):
    """Returns the current-turn facts parsed from transcriptPath, or None when the transcript is unusable."""
    steps = read_jsonl(transcript_path)
    if not steps:
        return None
    user_index, turn_steps = split_turn(steps)
    tool_calls, discuss = inspect_tool_calls(turn_steps)
    return {"user_index": user_index, "tool_calls": tool_calls, "discuss": discuss,
            "response": final_response(transcript_path, turn_steps)}


def workspace_list(payload):
    paths = payload.get("workspacePaths")
    if not isinstance(paths, list):
        return []
    return [path for path in paths if isinstance(path, str) and path.strip()]


def extract_resumen(text):
    """Returns the body under the 'Resumen para Alan' heading up to the next heading or VERDICT line, else None."""
    lines = text.splitlines()
    for position, line in enumerate(lines):
        match = RESUMEN_HEADING_REGEX.match(line)
        if not match:
            continue
        body = [match.group(1)] if match.group(1).strip() else []
        for follow in lines[position + 1:]:
            if SECTION_END_REGEX.match(follow):
                break
            body.append(follow)
        return "\n".join(body).strip()
    return None


def normalize(text):
    """Folds markdown syntax, blockquote prefixes, bullets, case, and whitespace for a verbatim comparison."""
    text = unicodedata.normalize("NFKC", text)
    lines = [BULLET_REGEX.sub("", line) for line in text.splitlines()]
    return " ".join(MARKDOWN_CHARS_REGEX.sub("", " ".join(lines)).lower().split())


def peer_reply_path(discuss_targets_found, workspaces):
    """Returns the peer_reply.md of the latest discuss workspace, falling back to workspacePaths."""
    candidates = [target for target in reversed(discuss_targets_found) if target] + workspaces
    for folder in candidates:
        path = os.path.join(folder, PEER_REPLY_REL)
        if os.path.isfile(path):
            return path
    return None


def norm_folder(path):
    return os.path.normcase(os.path.abspath(str(path)))


def load_attempts(folder):
    """Returns the rolling discuss_attempts.json list of dicts, or None when absent or unreadable."""
    path = os.path.join(folder, ATTEMPTS_REL)
    if not os.path.isfile(path):
        return None
    try:
        data = json.loads(read_text(path) or "")
    except ValueError:
        return None
    if not isinstance(data, list):
        return None
    entries = [item for item in data if isinstance(item, dict)]
    return entries or None


def folder_discuss_succeeded(folder, discuss_targets_found):
    """True when at least one of the latest N attempts recorded for folder wrote a reply,
    or when discuss_attempts.json does not exist (preserves synthetic transcript behavior)."""
    attempts = load_attempts(folder)
    if attempts is None:
        return True
    target_norm = norm_folder(folder)
    matched = sum(1 for target in discuss_targets_found if not target or norm_folder(target) == target_norm)
    if matched == 0:
        return False
    return any(entry.get("ok") is True for entry in attempts[-matched:])


def verbatim_reason(turn, workspaces):
    """Returns the VERBATIM PEER VOICE continue reason when the final response omits the Resumen para Alan, else None."""
    explicit = [target for target in reversed(turn["discuss"]) if target]
    if explicit and any(load_attempts(folder) is not None for folder in explicit):
        candidates = explicit
    else:
        candidates = explicit + workspaces
    seen, path, matched_folder = set(), None, None
    for folder in candidates:
        key = norm_folder(folder)
        if key in seen:
            continue
        seen.add(key)
        candidate = os.path.join(folder, PEER_REPLY_REL)
        if os.path.isfile(candidate) and folder_discuss_succeeded(folder, turn["discuss"]):
            path, matched_folder = candidate, folder
            break
    if path is None or matched_folder is None:
        return None
    gate_reason, skip_verbatim = stop_debate_check(matched_folder, turn["response"]) if stop_debate_check else (None, False)
    if skip_verbatim:
        return gate_reason
    resumen, ver_reason = extract_resumen(read_text(path) or ""), None
    if resumen is not None and len("".join(resumen.split())) >= RESUMEN_MIN_CHARS:
        if normalize(resumen) in normalize(turn["response"]):
            if plain_spanish_findings is not None:
                jargon = plain_spanish_findings(resumen)
                if jargon:
                    warn("PLAIN_REPORT_JARGON in Resumen para Alan: " + "; ".join(jargon[:4]))
        else:
            ver_reason = ("STOP SENTINEL [VERBATIM PEER VOICE]: hive_team.py discuss ran in this turn, but the final response omits "
                          "Claude's 'Resumen para Alan' from " + path + ". Do not end the turn: present that section verbatim, "
                          "without editing or filtering it.")
    return " ".join(part for part in (gate_reason, ver_reason) if part) or None


def fold_accents(text):
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(char for char in decomposed if not unicodedata.combining(char)).lower()


def is_missed_debate(turn):
    """True when a turn with 3+ tool calls ended in a 2500+ char multi-section diagnosis or plan."""
    response = turn["response"]
    if turn["tool_calls"] < MISSED_MIN_TOOL_CALLS or len(response) < MISSED_MIN_CHARS:
        return False
    sections = (len(HEADING_REGEX.findall(response)) >= MISSED_MIN_SECTIONS
                or len(NUMBERED_STEP_REGEX.findall(response)) >= MISSED_MIN_SECTIONS)
    return sections and bool(PLAN_TERMS_REGEX.search(fold_accents(response)))


def turn_id_for(transcript_path, user_index):
    key = os.path.normcase(os.path.abspath(str(transcript_path))) + ":" + str(user_index)
    return hashlib.sha256(key.encode("utf-8", "replace")).hexdigest()[:32]


def load_telemetry_db():
    """Returns the telemetry_db module from sys.modules, HIVE_SCRIPTS_DIR, or C:\\The_Hive\\scripts."""
    module = sys.modules.get("telemetry_db")
    if module is not None and hasattr(module, "record_peer_event"):
        return module
    folder = os.environ.get("HIVE_SCRIPTS_DIR") or HIVE_SCRIPTS_DEFAULT
    spec = importlib.util.spec_from_file_location("telemetry_db", os.path.join(folder, "telemetry_db.py"))
    if spec is None or spec.loader is None:
        raise ImportError("telemetry_db spec unavailable in " + folder)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if not hasattr(module, "record_peer_event"):
        raise ImportError("telemetry_db lacks record_peer_event")
    return module


def write_json_atomic(path, record):
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    handle, temp = tempfile.mkstemp(prefix=".peer_debate_missed.", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(handle, "w", encoding="ascii", newline="\n") as stream:
            stream.write(json.dumps(record, indent=2, ensure_ascii=True) + "\n")
        os.replace(temp, path)
    except BaseException:
        if os.path.exists(temp):
            os.remove(temp)
        raise


def already_marked(path, turn_id):
    try:
        record = json.loads(read_text(path) or "")
    except ValueError:
        return False
    return isinstance(record, dict) and record.get("turn_id") == turn_id


def record_missed_debate(payload, turn, workspaces):
    """Records one deduplicated PEER_DEBATE_MISSED event and the next-turn banner file; telemetry only, fail-open."""
    turn_id = turn_id_for(payload.get("transcriptPath"), turn["user_index"])
    workspace = next((path for path in workspaces if os.path.isdir(path)), None)
    event_workspace = workspace or (workspaces[0] if workspaces else "")
    reason = "multi-section diagnosis or plan delivered without hive_team.py discuss"
    try:
        load_telemetry_db().record_peer_event(PEER_DEBATE_MISSED, event_workspace,
                                              turn_id=turn_id, tool_calls=turn["tool_calls"],
                                              response_chars=len(turn["response"]), reason=reason, dedupe=True)
    except Exception as error:
        warn("PEER_DEBATE_MISSED telemetry failed: " + type(error).__name__ + ": " + str(error))
    if workspace is None:
        return
    path = os.path.join(workspace, MISSED_FILE_REL)
    try:
        if already_marked(path, turn_id):
            return
        write_json_atomic(path, {"timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                 "workspace": workspace, "turn_id": turn_id, "tool_calls": turn["tool_calls"],
                                 "response_chars": len(turn["response"]), "surfaced": False})
    except Exception as error:
        warn("peer_debate_missed.json write failed: " + type(error).__name__ + ": " + str(error))


def is_continuation(execution_num):
    """True for an integer executionNum > 0; a bool is not an execution counter."""
    return isinstance(execution_num, int) and not isinstance(execution_num, bool) and execution_num > 0


def yields_at_once(payload):
    """True when the hook must not inspect the turn: a malformed payload, an active continuation, a Stop
    continuation turn, or pending background work that Antigravity 2.0 wakes the agent for on completion."""
    if not isinstance(payload, dict):
        return True
    return (payload.get("continuationActive") is True or is_continuation(payload.get("executionNum"))
            or payload.get("fullyIdle") is False)


def decide(payload):
    if yields_at_once(payload) or not is_voluntary_stop(payload.get("terminationReason")):
        return allow()
    turn = load_turn(payload.get("transcriptPath"))
    workspaces = workspace_list(payload)
    if turn is not None and turn["discuss"]:
        verbatim = verbatim_reason(turn, workspaces)
        if verbatim:
            return {"decision": "continue", "reason": verbatim}
    elif turn is not None and is_missed_debate(turn):
        record_missed_debate(payload, turn, workspaces)
    return allow()


def main():
    try:
        input_data = sys.stdin.buffer.read().decode("utf-8-sig", errors="replace")
        result = decide(json.loads(input_data))
    except Exception:
        # Fail open: an unreadable payload or any unexpected error lets the agent stop
        result = allow()
    print(json.dumps(result))


if __name__ == "__main__":
    main()
