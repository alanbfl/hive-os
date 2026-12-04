"""Order-text gates for l1_orders.txt written by L0.

Each gate inspects the content an orders file will hold after a write and
returns a deny reason string, or None when the order honours the gate.
"""
import os
import re

ORDERS_FILE_NAME = "l1_orders.txt"
VARIANT_D_ELEMENTS = [
    "A standing instruction from the user:",
    "<context>",
    "<task>",
    "<requirements>",
    "<constraints>"
]

# Rule 3.5 Anti-Code Dictation: literal code is never allowed inside execution orders
CODE_DICTATION_REGEXES = (
    r'^[ \t]*(?:```|~~~)[ \t]*(?:typescript|javascript|python|powershell|bash|ts|js|py|tsx|jsx|sql|html|css|sh|ps1)\b',
    r'^[ \t]*(?:export[ \t]+)?(?:const|let|var)[ \t]+[A-Za-z_$][\w$]*[ \t]*(?:=|:)',
    r'^[ \t]*(?:export[ \t]+)?(?:default[ \t]+)?(?:async[ \t]+)?function\*?[ \t]*[\w$]*[ \t]*\(',
    r'^[ \t]*(?:export[ \t]+)?(?:default[ \t]+)?(?:abstract[ \t]+)?class[ \t]+[A-Za-z_$][\w$]*[ \t]*(?:\{|\(|:|extends\b|implements\b|$)',
    r'^[ \t]*import[ \t]+(?:[\w$*{][^\n]*?[ \t]+from[ \t]+)?[\'`][^\n\'`]+[\'`]|^[ \t]*import[ \t]+[\w$*{][^\n]*?[ \t]+from[ \t]+\S+|^[ \t]*import[ \t]+[\w.]+[ \t]*(?:;|$)|^[ \t]*from[ \t]+[\w.]+[ \t]+import[ \t]+\S',
    r'^[ \t]*export[ \t]+(?:default\b|\{|\*|(?:async[ \t]+)?(?:const|let|var|function|class|type|interface|enum)\b)',
)
CODE_DICTATION_REASON = "ANTI-CODE DICTATION VIOLATION (Rule 3.5): L0 is strictly forbidden from writing code, pseudo-code, variable assignments, function declarations, or syntax blocks inside l1_orders.txt. Formulate instructions exclusively as functional specifications, state machines, and acceptance criteria; delegate all code generation to L1."

CANONICAL_AST_CHECKER = os.path.join(
    os.path.expanduser("~"), ".gemini", "config", "skills", "ast-quality-auditor", "scripts", "ast_checker.py")
BARE_AST_CHECKER_REGEX = r'(?<![\\/\w.-])ast_checker\.py'
CRYPTO_AST_CHECKER_REGEX = r'crypto[\\/]+scripts[\\/]+ast_checker\.py'

# Rule 6.6 Anti-Slop UI/UX: an order whose <task> targets UI source must carry a design contract
UI_TARGET_EXTS = (".tsx", ".jsx", ".css")
TASK_BLOCK_REGEX = r'<task>(.*?)</task>'
DESIGN_SPEC_REGEX = r'<design_spec>(.*?)</design_spec>'
TARGET_TRAILING_CHARS = " \t.,;:!?'\"`)]}>"
DESIGN_SPEC_REASON = "DESIGN SPEC VIOLATION (Rule 6.6): the <task> of l1_orders.txt targets a .tsx, .jsx, or .css file but the order carries no non-empty <design_spec> block. Declare the Archetype, Surface/Tokens, Typography, and Interaction Physics before delegating UI work to L1."

# Binary Target Gate: post-run verification audits TARGETS as text sources, so a binary target forces a rollback
BINARY_TARGET_EXTS = (".db", ".sqlite", ".sqlite3", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".ico", ".pdf",
                      ".zip", ".tar", ".gz", ".7z", ".exe", ".dll", ".so", ".pyc", ".whl", ".parquet", ".pkl",
                      ".h5", ".keras", ".tflite", ".npz", ".npy", ".bin")
BINARY_TARGET_REASON = "BINARY TARGET VIOLATION: the <task> TARGETS: of l1_orders.txt lists a binary file. Post-run TARGETS verification audits every target as a text source, so a binary target forces an avoidable rollback. List only the text sources L1 edits and describe databases, images, and archives in <requirements>."
# Rule 3.8 Multi-Scenario: every order enumerates its happy path and the non-happy-path states L1 must prove
REQUIRED_SCENARIO_QUADRANTS = ("HAPPY_PATH", "NO_OP", "EDGE_CONFLICT", "FAILURE_RECOVERY")
SCENARIO_MATRIX_REGEX = r'<scenario_matrix>(.*?)</scenario_matrix>'
SCENARIO_LINE_REGEX = r'^\s*[-*]\s*SC-(\d+)\s*(?:\[([^\]]*)\])?\s*:(.*)$'
SCENARIO_PLACEHOLDERS = ("", "tbd", "todo", "n/a", "na", "none", "pending", "-", "...")
SCENARIO_MIN_WORDS = 3
SINGLE_QUOTED_REGEX = r"(?<!\w)'[^'\n]*'(?!\w)"
TARGETS_HEADER_REGEX = r'^TARGETS?(?:\s*:(.*)|\s*)$'
# L0 Order Robustness Gate: an order names its blast radius, invariants, limits, absolute targets, and executable proof
ROBUSTNESS_BLOCKS = ("blast_radius", "invariants", "negative_constraints", "runtime_verification")
ABSOLUTE_TARGET_REGEX = r'^(?:[a-z]:[\\/]|/(?!/)[^\s/]+/[^\s]+)'
VERIFICATION_COMMAND_REGEX = (r'(?<![\w-])(?:pytest|py\.test|unittest|python3?|npm|npx|vitest|jest|tsc|curl|docker|pct|qm'
                              r'|ha|wrangler|supabase|cargo|go\s+test|pwsh|powershell)(?![\w-])')
WEASEL_PHRASES = ("works properly", "works correctly", "works as expected", "handles errors cleanly",
                  "handles errors properly", "appropriate error", "and so on", "etc.")
ROBUSTNESS_REASON = "ORDER ROBUSTNESS VIOLATION: l1_orders.txt must carry non-empty <blast_radius>, <invariants>, <negative_constraints>, and <runtime_verification> blocks, absolute TARGETS: paths inside <task>, an executable verification command, and concrete specs free of vague weasel phrases."
# L0 Anti-Slop Input Gate: generic AI palettes, layout tropes, futuristic hype, and marketing filler never reach L1
SLOP_ALLOW_MARKER = "allow-slop-term"
AI_SLOP_TERMS = ("#4f46e5", "#4338ca", "#6366f1", "#818cf8", "#7c3aed", "#8b5cf6", "#a855f7", "from-indigo-",
                 "from-purple-", "from-violet-", "glassmorphism", "bento grid", "bento-grid", "neon glow", "neon-glow",
                 "cyberpunk", "futuristic", "futurista", "holographic", "holografico", "sci-fi", "scifi", "glowing orb",
                 "aurora gradient", "mesh gradient", "floating particles", "ai-generated hero", "ai generated image",
                 "stock ai", "midjourney", "dalle", "military-grade", "military grade", "grado militar", "potencia tu",
                 "revoluciona", "impulsado por ia", "powered by ai", "unlock your", "next-gen", "siguiente nivel",
                 "cutting-edge", "game-changer", "seamless experience")
AI_SLOP_REASON = "AI-SLOP INPUT VIOLATION (Rule 6.6): the <task>, <design_spec>, or <requirements> of l1_orders.txt carries a generic AI-slop palette, layout trope, futuristic hype, or marketing filler term. Specify the real domain look, or quote the term in single quotes or backticks, or mark the line allow-slop-term."
# R2 Hybrid Two-Phase Deploy Gate: local code ships in Phase 1, live deployment in a Phase 2 order with a rollback contract
REMOTE_DEPLOY_REGEX = (r'(?<![\w-])(?:pct\s+exec|pct\s+push|qm\s|docker\s+compose\s+up|docker\s+compose\s+down'
                       r'|wrangler\s+deploy|pages\s+deploy|supabase\s+db\s+push|apply_migration|systemctl\s+restart|ssh\s)')
SOURCE_TARGET_EXTS = (".py", ".ts", ".tsx", ".js", ".jsx", ".css", ".html", ".htm", ".sql", ".sh", ".ps1")
REMOTE_ROLLBACK_FIELDS = ("STRATEGY", "PRE_SNAPSHOT", "HEALTH_CHECK", "ROLLBACK_CMD")
REMOTE_STRATEGIES = ("AUTO_SNAPSHOT", "FORWARD_STAGED")
DESTRUCTIVE_REMEDIATION_REGEX = r'\bdrop\s+table\b|\bsupabase\s+db\s+reset\b'
MIXED_DEPLOY_REASON = "TWO-PHASE DEPLOY VIOLATION (MIXED_LOCAL_REMOTE): l1_orders.txt lists local source TARGETS and live remote deployment commands in one order. Ship Phase 1 (local code plus tests) first, then a separate Phase 2 deploy order with a <remote_rollback> contract."
REMOTE_ROLLBACK_REASON = "R2 REMOTE ROLLBACK VIOLATION (REMOTE_ROLLBACK_REQUIRED): a live deployment order must carry a <remote_rollback> block declaring STRATEGY: AUTO_SNAPSHOT or FORWARD_STAGED, PRE_SNAPSHOT:, HEALTH_CHECK:, and ROLLBACK_CMD:."
SCENARIO_MATRIX_REASON = "SCENARIO MATRIX VIOLATION (Rule 3.8): l1_orders.txt must carry a non-empty <scenario_matrix> block of unique SC-XX bullets covering HAPPY_PATH, NO_OP, EDGE_CONFLICT, and FAILURE_RECOVERY, each with a concrete spec of at least 3 words after the colon."


def replacement_chunks(args: dict) -> list[dict]:
    """Return the edit chunks of a replace tool call (a single-chunk call is normalized to a list)."""
    chunks = args.get("ReplacementChunks")
    if not isinstance(chunks, list) or not chunks:
        chunks = [{
            "TargetContent": args.get("TargetContent") or args.get("Target") or "",
            "ReplacementContent": args.get("ReplacementContent") or args.get("Replacement") or ""
        }]
    return [c for c in chunks if isinstance(c, dict)]


def incoming_content(args: dict) -> str:
    """Return the text the tool call is about to write (whole file, or the replacement text of an edit)."""
    code_content = args.get("CodeContent") or args.get("Content")
    if code_content:
        return str(code_content)
    return "\n".join(str(c.get("ReplacementContent", "") or "") for c in replacement_chunks(args))


def resolve_resulting_content(tool_name: str, target_file: str, args: dict) -> str:
    """Return the content the file will hold after the tool call (falls back to the raw replacement text)."""
    if tool_name in ("write_to_file", "write_file"):
        return str(args.get("CodeContent") or args.get("Content") or "")

    chunks = replacement_chunks(args)
    raw_replacement = "\n".join(str(c.get("ReplacementContent", "") or "") for c in chunks)

    try:
        with open(target_file, "r", encoding="utf-8") as f:
            content = f.read()
    except Exception:
        return raw_replacement

    for chunk in chunks:
        target = str(chunk.get("TargetContent", "") or "")
        if not target or target not in content:
            return raw_replacement  # Edit cannot be simulated, judge the replacement alone
        content = content.replace(target, str(chunk.get("ReplacementContent", "") or ""))
    return content


def contains_code_dictation(content: str) -> bool:
    """Return True when the order contains literal code (Rule 3.5)."""
    return any(re.search(pattern, content, re.MULTILINE) for pattern in CODE_DICTATION_REGEXES)


def missing_variant_d_elements(content: str) -> list[str]:
    """Return the Variant D template elements absent from the order."""
    return [element for element in VARIANT_D_ELEMENTS if element not in (content or "")]


def planning_body(content: str) -> str:
    """Return the content without the Variant D envelope and with whitespace collapsed, so boilerplate carries no weight."""
    body = re.sub(r'(?m)^' + re.escape(VARIANT_D_ELEMENTS[0]) + r'.*$', '', content)
    body = re.sub(r'(?i)</?(?:context|task|requirements|constraints)>', '', body)
    return re.sub(r'\s+', ' ', body).strip()


def global_tooling_violation(normalized_target: str, content: str) -> str | None:
    """Return a deny reason when an order outside crypto/ names a non-canonical AST checker."""
    if '/crypto/' in normalized_target:
        return None
    lowered = (content or "").lower()
    if re.search(BARE_AST_CHECKER_REGEX, lowered) or re.search(CRYPTO_AST_CHECKER_REGEX, lowered):
        return f"CANONICAL GLOBAL TOOLING VIOLATION: l1_orders.txt names a bare or subproject-local ast_checker.py (crypto/scripts/ast_checker.py is crypto-only). Use the canonical global auditor path: {CANONICAL_AST_CHECKER}"
    return None


def task_lines(content: str) -> list[str]:
    """Return every <task> block line stripped of whitespace and trailing punctuation."""
    task = re.search(TASK_BLOCK_REGEX, content or "", re.IGNORECASE | re.DOTALL)
    return [line.strip().rstrip(TARGET_TRAILING_CHARS) for line in task.group(1).splitlines()] if task else []


def task_targets_ui(content: str) -> bool:
    """Return True when a line of the <task> block ends with a UI source extension."""
    return any(line.lower().endswith(UI_TARGET_EXTS) for line in task_lines(content))


def binary_target_violation(content: str) -> str | None:
    """Return a deny reason naming the first <task> line that ends with a binary file extension."""
    for line in task_lines(content):
        if line.lower().endswith(BINARY_TARGET_EXTS):
            return BINARY_TARGET_REASON + " Offending target: " + line
    return None


def has_design_spec(content: str) -> bool:
    """Return True when the order carries a <design_spec> block with non-whitespace content."""
    return any(block.strip() for block in re.findall(DESIGN_SPEC_REGEX, content or "", re.IGNORECASE | re.DOTALL))


def design_spec_violation(content: str) -> str | None:
    """Return a deny reason when the <task> targets .tsx, .jsx, or .css without a non-empty <design_spec>."""
    if task_targets_ui(content) and not has_design_spec(content):
        return DESIGN_SPEC_REASON
    return None


def has_scenario_matrix(content: str) -> bool:
    """Return True when the order carries a <scenario_matrix> block with non-whitespace content."""
    return any(block.strip() for block in re.findall(SCENARIO_MATRIX_REGEX, content or "", re.IGNORECASE | re.DOTALL))


def scenario_rows(content: str) -> list[tuple[str, str, str]]:
    """Return (normalized SC-XX id, quadrant, spec) for every scenario bullet of the <scenario_matrix> blocks."""
    rows = []
    for block in re.findall(SCENARIO_MATRIX_REGEX, content or "", re.IGNORECASE | re.DOTALL):
        for line in block.splitlines():
            match = re.match(SCENARIO_LINE_REGEX, line, re.IGNORECASE)
            if match:
                quadrant = re.sub(r'[\s-]+', '_', (match.group(2) or "").strip().upper())
                rows.append(("SC-%02d" % int(match.group(1)), quadrant, match.group(3).strip()))
    return rows


def is_placeholder_spec(spec: str) -> bool:
    """Return True when a scenario spec is a placeholder or holds fewer than SCENARIO_MIN_WORDS words."""
    words = re.findall(r'[A-Za-z0-9]+', spec)
    return (spec.strip().lower() in SCENARIO_PLACEHOLDERS or len(words) < SCENARIO_MIN_WORDS
            or all(word.lower() in SCENARIO_PLACEHOLDERS for word in words))


def scenario_matrix_violation(content: str) -> str | None:
    """Return a deny reason naming missing quadrants, duplicate SC-XX ids, or placeholder specs (Rule 3.8)."""
    if not has_scenario_matrix(content):
        return SCENARIO_MATRIX_REASON + " Missing: <scenario_matrix> block."
    rows = scenario_rows(content)
    ids = [row[0] for row in rows]
    quadrants = {row[1] for row in rows}
    problems = []
    missing = [quadrant for quadrant in REQUIRED_SCENARIO_QUADRANTS if quadrant not in quadrants]
    if missing:
        problems.append("Missing quadrants: " + ", ".join(missing) + ".")
    duplicates = sorted({sid for sid in ids if ids.count(sid) > 1})
    if duplicates:
        problems.append("Duplicate scenario IDs: " + ", ".join(duplicates) + ".")
    placeholders = [row[0] for row in rows if is_placeholder_spec(row[2])]
    if placeholders:
        problems.append("Placeholder specs: " + ", ".join(placeholders) + ".")
    return SCENARIO_MATRIX_REASON + " " + " ".join(problems) if problems else None


def block_texts(content: str, name: str) -> list[str]:
    """Return the inner text of every <name>...</name> block of the order."""
    return re.findall(r'<' + name + r'>(.*?)</' + name + r'>', content or "", re.IGNORECASE | re.DOTALL)


def strip_literals(text: str) -> str:
    """Blank inline backtick spans and single-quoted literals so quoted rule terms never match as prose."""
    return re.sub(SINGLE_QUOTED_REGEX, " ", re.sub(r'`[^`\n]*`', " ", text or ""))


def scoped_lines(content: str, names: tuple[str, ...]) -> list[tuple[str, str]]:
    """Return (raw line, literal-stripped lowered line) for every line of the named blocks."""
    return [(line, strip_literals(line).lower()) for name in names for block in block_texts(content, name)
            for line in block.splitlines()]


def declared_targets(content: str) -> list[str]:
    """Return every path listed under TARGETS: or TARGET: inside <task> (inline value or following bullets)."""
    targets, collecting = [], False
    for line in task_lines(content):
        header = re.match(TARGETS_HEADER_REGEX, line, re.IGNORECASE)
        if header:
            collecting = True
            if (header.group(1) or "").strip():
                targets.append(header.group(1).strip())
        elif collecting and re.match(r'^[-*]\s+\S', line):
            targets.append(re.sub(r'^[-*]\s+', '', line).strip())
        elif line:
            collecting = False
    return targets


def order_robustness_violation(content: str) -> str | None:
    """Return a deny reason for missing robustness blocks, relative or absent TARGETS, a runtime_verification
    without an executable command, or weasel phrases in <scenario_matrix> or <requirements>."""
    missing = [name for name in ROBUSTNESS_BLOCKS if not any(b.strip() for b in block_texts(content, name))]
    if missing:
        return ROBUSTNESS_REASON + " Missing or empty blocks: " + ", ".join("<" + name + ">" for name in missing) + "."
    targets = declared_targets(content)
    if not targets:
        return ROBUSTNESS_REASON + " The <task> declares no TARGETS: paths."
    relative = [path for path in targets if not re.match(ABSOLUTE_TARGET_REGEX, path, re.IGNORECASE)]
    if relative:
        return ROBUSTNESS_REASON + " Relative TARGETS: " + ", ".join(relative) + "."
    if not re.search(VERIFICATION_COMMAND_REGEX, " ".join(block_texts(content, "runtime_verification")).lower()):
        return ROBUSTNESS_REASON + " <runtime_verification> names no executable verification command."
    for _, line in scoped_lines(content, ("scenario_matrix", "requirements")):
        weasel = next((phrase for phrase in WEASEL_PHRASES if re.search(r'\b' + re.escape(phrase), line)), None)
        if weasel:
            return ROBUSTNESS_REASON + " Vague weasel phrase: " + weasel + "."
    return None


def ai_slop_input_violation(content: str) -> str | None:
    """Return a deny reason when <task>, <design_spec>, or <requirements> prose carries AI-slop or futuristic hype."""
    for raw, line in scoped_lines(content, ("task", "design_spec", "requirements")):
        if SLOP_ALLOW_MARKER in raw:
            continue
        term = next((term for term in AI_SLOP_TERMS if term in line), None)
        if term:
            return AI_SLOP_REASON + " Offending term: " + term + "."
    return None


def remote_deploy_command(content: str) -> str | None:
    """Return the first live remote deployment command named in <task> or <requirements> prose."""
    for _, line in scoped_lines(content, ("task", "requirements")):
        match = re.search(REMOTE_DEPLOY_REGEX, line)
        if match:
            return match.group(0).strip()
    return None


def remote_rollback_fields(content: str) -> dict[str, str]:
    """Return the STRATEGY, PRE_SNAPSHOT, HEALTH_CHECK, and ROLLBACK_CMD values of the <remote_rollback> blocks."""
    fields: dict[str, str] = {key: "" for key in REMOTE_ROLLBACK_FIELDS}
    for block in block_texts(content, "remote_rollback"):
        for line in block.splitlines():
            match = re.match(r'^\s*[-*]?\s*(' + "|".join(REMOTE_ROLLBACK_FIELDS) + r')\s*:\s*(.*?)\s*$', line)
            if match and not fields[match.group(1)]:
                fields[match.group(1)] = match.group(2)
    return fields


def remote_deploy_violation(content: str) -> str | None:
    """Return a deny reason for an order mixing local source TARGETS with live deployment (Two-Phase Deploy), or a
    deploy order without a complete R2 <remote_rollback> contract (REMOTE_ROLLBACK_REQUIRED)."""
    command = remote_deploy_command(content)
    if command is None:
        return None
    sources = [path for path in declared_targets(content) if path.lower().endswith(SOURCE_TARGET_EXTS)]
    if sources:
        return MIXED_DEPLOY_REASON + " Deploy command: " + command + ". Source target: " + sources[0] + "."
    if not any(block.strip() for block in block_texts(content, "remote_rollback")):
        return REMOTE_ROLLBACK_REASON + " Missing: <remote_rollback> block."
    fields = remote_rollback_fields(content)
    empty = [name for name in REMOTE_ROLLBACK_FIELDS if fields[name].strip().lower() in SCENARIO_PLACEHOLDERS]
    if empty:
        return REMOTE_ROLLBACK_REASON + " Empty fields: " + ", ".join(empty) + "."
    strategy = fields["STRATEGY"].strip("`' ").upper()
    if strategy not in REMOTE_STRATEGIES:
        return REMOTE_ROLLBACK_REASON + " STRATEGY must be AUTO_SNAPSHOT or FORWARD_STAGED, got: " + strategy + "."
    if strategy == "FORWARD_STAGED" and re.search(DESTRUCTIVE_REMEDIATION_REGEX, fields["ROLLBACK_CMD"], re.IGNORECASE):
        return REMOTE_ROLLBACK_REASON + " FORWARD_STAGED forbids a destructive ROLLBACK_CMD (DROP TABLE, supabase db reset)."
    return None


def order_violation(normalized_target: str, content: str) -> str | None:
    """Run every l1_orders.txt gate in enforcement order and return the first deny reason, or None."""
    if normalized_target.endswith(ORDERS_FILE_NAME):
        missing = missing_variant_d_elements(content)
        if missing:
            return f"VARIANT D ENFORCEMENT FAILURE: Every .txt/.md file written or edited by L0 must contain the exact Variant D Template elements. Missing: {', '.join(missing)}. Required: {', '.join(VARIANT_D_ELEMENTS)}."
        if contains_code_dictation(content):
            return CODE_DICTATION_REASON
    if ORDERS_FILE_NAME not in normalized_target:
        return None
    # Sandwich Defense Gate: every order closes its task with an <invariants_post> attention lock.
    if '<invariants_post>' not in content:
        return 'SANDWICH DEFENSE VIOLATION: l1_orders.txt must contain an <invariants_post> block right before <constraints> (Rule 3.7).'
    # The launch macro expands the orders inside claude -p "...": a nested double quote cuts the argument
    if '"' in content:
        return 'POWERSHELL ARGUMENT SAFETY VIOLATION: l1_orders.txt contains double quotes. In Windows PowerShell, nested double quotes break cmd.exe and Node argument parsing when expanded into -p. Use single quotes for all nested strings.'
    # Canonical Global Tooling Gate: global audits use the global AST auditor, never a subproject-local checker
    # Rule 3.8 Scenario Matrix Gate precedes the Robustness, Anti-Slop, and R2 Deploy gates so earlier precedence holds
    return (global_tooling_violation(normalized_target, content) or binary_target_violation(content)
            or design_spec_violation(content) or scenario_matrix_violation(content)
            or order_robustness_violation(content) or ai_slop_input_violation(content)
            or remote_deploy_violation(content))
