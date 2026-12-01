"""Deterministic governance knowledge linter and IDEA status compactor.

lint reports dead absolute path references, root AGENTS.md map defects, CLAUDE.md
protocol drift, Current Status bloat and onboarding contradictions read-only; compact-idea archives overflow
Current Status bullet blocks losslessly into numbered .scratchpad/archive chunks.
"""
import argparse
import json
import os
import re
import sys
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional, Tuple

Block = List[str]
Report = Dict[str, Any]

STATUS_HEADING = '## Current Status'
CONTRADICTION_TEXT = 'lacks the hive dual-agent governance layer'
RULE_DIRS = ('.claude',)
AGENTS_FILE = 'AGENTS.md'
AGENTS_MAX_BYTES = 4096
LOCAL_RULE_REF_RE = re.compile(r'(?<![\w./\\:-])\.claude/rules/([\w.\-]+\.md)')
PATH_RE = re.compile(r'(?<![A-Za-z0-9])[A-Za-z]:[\\/]\S*')
CUT_CHARS = '`|\'",;()*'
TRAIL_CHARS = '.:'
PLACEHOLDERS = ('path/to', '<', '>', '.scratchpad')
ARCHIVE_RE = re.compile(r'IDEA_status_archive_(\d{3,})\.md')
ARCHIVE_NAME = 'IDEA_status_archive_%03d.md'


@dataclass(frozen=True)
class Finding:
    """One governance diagnostic."""
    file: str
    line: int
    col: int
    code: str
    message: str

    def posix(self) -> str:
        """Render the finding as PATH:LINE:COL: [CODE] MSG."""
        return '%s:%d:%d: [%s] %s' % (self.file, self.line, self.col, self.code, self.message)


def read_lines(path: str) -> List[str]:
    """Read a text file as lines without terminators."""
    with open(path, 'r', encoding='utf-8', errors='replace') as handle:
        return handle.read().splitlines()


def read_bytes(path: str) -> bytes:
    """Read a file as raw bytes."""
    with open(path, 'rb') as handle:
        return handle.read()


def write_lines(path: str, lines: List[str]) -> None:
    """Write lines as pure ASCII with LF endings."""
    text = '\n'.join(lines) + '\n' if lines else ''
    with open(path, 'w', encoding='ascii', errors='backslashreplace', newline='\n') as handle:
        handle.write(text)


def to_ascii(lines: Block) -> Block:
    """Return lines with non-ASCII characters backslash-escaped."""
    return [text.encode('ascii', 'backslashreplace').decode('ascii') for text in lines]


def extract_ref(token: str) -> Optional[str]:
    """Trim markdown punctuation from a path token; None for placeholders."""
    end = len(token)
    for char in CUT_CHARS:
        pos = token.find(char)
        if pos != -1:
            end = min(end, pos)
    ref = token[:end].rstrip(TRAIL_CHARS)
    probe = ref.lower().replace('\\', '/')
    if len(ref) <= 3 or any(mark in probe for mark in PLACEHOLDERS):
        return None
    return ref


def check_dead_paths(file_path: str, workspace: Optional[str] = None) -> List[Finding]:
    """Flag absolute drive-letter paths in a Markdown file that are missing."""
    base = workspace or os.path.dirname(os.path.abspath(file_path))
    findings: List[Finding] = []
    for line_no, text in enumerate(read_lines(file_path), 1):
        for match in PATH_RE.finditer(text):
            ref = extract_ref(match.group(0))
            if ref and not os.path.exists(os.path.normpath(os.path.join(base, ref))):
                findings.append(Finding(file_path, line_no, 1, 'DEAD_REF',
                                        'referenced path does not exist: ' + ref))
    return findings


def md_names(folder: str) -> List[str]:
    """Sorted Markdown file names directly inside folder."""
    if not os.path.isdir(folder):
        return []
    return sorted(name for name in os.listdir(folder)
                  if name.endswith('.md') and os.path.isfile(os.path.join(folder, name)))


def check_agents_md(workspace: str) -> List[Finding]:
    """Validate the root AGENTS.md map: present once governance exists, pure ASCII, LF only,
    under 4096 bytes, no YAML frontmatter, every local .claude/rules/<name>.md link on disk, and Peer Team markers."""
    path = os.path.join(workspace, AGENTS_FILE)
    rules = os.path.join(workspace, '.claude', 'rules')
    if not os.path.isfile(path):
        governed = os.path.isfile(os.path.join(workspace, 'CLAUDE.md')) or bool(md_names(rules))
        return [Finding(path, 1, 1, 'AGENTS_MD_MISSING', 'root AGENTS.md rules map is missing')] if governed else []
    data = read_bytes(path)
    findings: List[Finding] = []
    if any(byte > 0x7F for byte in data):
        findings.append(Finding(path, 1, 1, 'AGENTS_MD_INVALID', 'AGENTS.md is not pure ASCII'))
    if b'\r' in data:
        findings.append(Finding(path, 1, 1, 'AGENTS_MD_INVALID', 'AGENTS.md has CR line endings (LF only)'))
    if len(data) >= AGENTS_MAX_BYTES:
        findings.append(Finding(path, 1, 1, 'AGENTS_MD_BLOAT', 'AGENTS.md has %d bytes (limit < %d)'
                                % (len(data), AGENTS_MAX_BYTES)))
    lines = data.decode('ascii', 'replace').splitlines()
    if lines and lines[0].strip() == '---':
        findings.append(Finding(path, 1, 1, 'AGENTS_MD_INVALID', 'AGENTS.md carries YAML frontmatter'))
    for line_no, text in enumerate(lines, 1):
        for match in LOCAL_RULE_REF_RE.finditer(text):
            if not os.path.isfile(os.path.join(rules, match.group(1))):
                findings.append(Finding(path, line_no, match.start() + 1, 'DEAD_REF',
                                        'referenced rule does not exist: .claude/rules/' + match.group(1)))
    findings.extend(missing_peer_team(path, data.decode('ascii', 'replace').lower()))
    return findings


PEER_TEAM_MARKERS = ('hive_team.py', 'team/*')


def missing_peer_team(path: str, corpus: str) -> List[Finding]:
    """Flag every Peer Team governance marker absent from a lowercase governance corpus."""
    return [Finding(path, 1, 1, 'PROTOCOL_DRIFT', 'missing required Peer Team reference: ' + marker)
            for marker in PEER_TEAM_MARKERS if marker not in corpus]


def status_bounds(lines: List[str]) -> Optional[Tuple[int, int]]:
    """Index of the Current Status heading and of the next level-2 heading."""
    start = next((index for index, text in enumerate(lines)
                  if text.rstrip().startswith(STATUS_HEADING)), -1)
    if start < 0:
        return None
    end = next((index for index in range(start + 1, len(lines))
                if lines[index].startswith('## ')), len(lines))
    return start, end


def check_idea_health(idea_path: str, max_status_bullets: int = 12) -> List[Finding]:
    """Detect Current Status bloat and obsolete onboarding contradictions."""
    if not os.path.isfile(idea_path):
        return []
    lines = read_lines(idea_path)
    findings: List[Finding] = []
    bounds = status_bounds(lines)
    if bounds is not None:
        start, end = bounds
        count = sum(1 for text in lines[start + 1:end] if text.startswith('- '))
        if count > max_status_bullets:
            findings.append(Finding(
                idea_path, start + 1, 1, 'STATUS_BLOAT',
                'Current Status has %d top-level bullets (limit %d); run compact-idea'
                % (count, max_status_bullets)))
    folder = os.path.dirname(os.path.abspath(idea_path))
    if os.path.isfile(os.path.join(folder, 'CLAUDE.md')):
        for line_no, text in enumerate(lines, 1):
            if CONTRADICTION_TEXT in text.lower():
                findings.append(Finding(
                    idea_path, line_no, 1, 'CONTRADICTION',
                    'IDEA.md claims workspace lacks governance layer while CLAUDE.md is present'))
    return findings


def split_section(body: List[str]) -> List[Tuple[str, Block]]:
    """Split section lines into ordered bullet blocks and plain text lines."""
    items: List[Tuple[str, Block]] = []
    for text in body:
        if text.startswith('- '):
            items.append(('block', [text]))
        elif text.startswith('  ') and items and items[-1][0] == 'block':
            items[-1][1].append(text)
        else:
            items.append(('text', [text]))
    return items


def archive_chunks(archive_dir: str) -> List[Tuple[int, str]]:
    """Existing archive chunk numbers and paths in ascending order."""
    if not os.path.isdir(archive_dir):
        return []
    found = []
    for name in os.listdir(archive_dir):
        match = ARCHIVE_RE.fullmatch(name)
        if match:
            found.append((int(match.group(1)), os.path.join(archive_dir, name)))
    return sorted(found)


def append_archive(archive_dir: str, blocks: List[Block],
                   max_lines: int) -> Tuple[int, List[str]]:
    """Append blocks missing from the archive; return count and written paths."""
    os.makedirs(archive_dir, exist_ok=True)
    existing = archive_chunks(archive_dir)
    numbers = [number for number, _ in existing] or [1]
    chunks = [read_lines(path) for _, path in existing] or [[]]
    corpus = '\n' + '\n'.join('\n'.join(chunk) for chunk in chunks) + '\n'
    fresh = [block for block in blocks if '\n' + '\n'.join(block) + '\n' not in corpus]
    touched = set()
    for block in fresh:
        if chunks[-1] and max_lines - len(chunks[-1]) < len(block) <= max_lines:
            chunks.append([])
            numbers.append(numbers[-1] + 1)
        for text in block:
            if len(chunks[-1]) >= max_lines:
                chunks.append([])
                numbers.append(numbers[-1] + 1)
            chunks[-1].append(text)
            touched.add(len(chunks) - 1)
    written = []
    for index in sorted(touched):
        path = os.path.join(archive_dir, ARCHIVE_NAME % numbers[index])
        write_lines(path, chunks[index])
        written.append(path)
    return len(fresh), written


def compact_idea(workspace: str, keep_status: int = 10, max_lines: int = 449) -> Report:
    """Keep the newest keep_status bullet blocks and archive the overflow."""
    idea_path = os.path.join(workspace, 'IDEA.md')
    report: Report = {'file': idea_path, 'status': 'unchanged', 'before': 0,
                      'after': 0, 'archived_blocks': 0, 'chunks': []}
    if not os.path.isfile(idea_path):
        report['status'] = 'missing'
        return report
    lines = read_lines(idea_path)
    bounds = status_bounds(lines)
    if bounds is None:
        return report
    start, end = bounds
    items = split_section(lines[start + 1:end])
    blocks = [block for kind, block in items if kind == 'block']
    report['before'] = report['after'] = len(blocks)
    if len(blocks) <= keep_status:
        return report
    archive_dir = os.path.join(workspace, '.scratchpad', 'archive')
    overflow = [to_ascii(block) for block in blocks[keep_status:]]
    archived, written = append_archive(archive_dir, overflow, max_lines)
    kept: Block = []
    seen = 0
    for kind, chunk in items:
        if kind == 'block':
            seen += 1
            if seen > keep_status:
                continue
        kept.extend(chunk)
    write_lines(idea_path, lines[:start + 1] + kept + lines[end:])
    report.update(status='compacted', after=keep_status,
                  archived_blocks=archived, chunks=written)
    return report


ENVELOPE_MARKERS = ('a standing instruction from the user:', '<context>', '<task>', '<constraints>')
OBSOLETE_MARKERS = ('inbox: tasks.md', 'status: status.md')
SESSION_ARTIFACTS = ('l1_orders.txt', 'l1_response.md')


def check_claude_protocol(claude_path: str) -> List[Finding]:
    """Flag Variant D envelopes, obsolete order flow markers, missing session artifacts and Peer Team markers."""
    if not os.path.isfile(claude_path):
        return []
    lines = read_lines(claude_path)
    findings: List[Finding] = []
    for line_no, text in enumerate(lines, 1):
        lowered = text.lower()
        for marker in ENVELOPE_MARKERS:
            if marker in lowered:
                findings.append(Finding(claude_path, line_no, 1, 'PROTOCOL_DRIFT',
                                        'raw Variant D envelope wrapper: ' + marker))
        for marker in OBSOLETE_MARKERS:
            if marker in lowered:
                findings.append(Finding(claude_path, line_no, 1, 'PROTOCOL_DRIFT',
                                        'obsolete order flow marker: ' + marker))
    corpus = '\n'.join(lines).lower()
    for name in SESSION_ARTIFACTS:
        if name not in corpus:
            findings.append(Finding(claude_path, 1, 1, 'PROTOCOL_DRIFT',
                                    'missing required session artifact reference: ' + name))
    findings.extend(missing_peer_team(claude_path, corpus))
    return findings


def governance_files(workspace: str) -> List[str]:
    """CLAUDE.md, AGENTS.md, IDEA.md and every .claude/rules Markdown file that exists."""
    files = [os.path.join(workspace, name) for name in ('CLAUDE.md', AGENTS_FILE, 'IDEA.md')]
    for name in RULE_DIRS:
        folder = os.path.join(workspace, name, 'rules')
        files.extend(os.path.join(folder, item) for item in md_names(folder))
    return [path for path in files if os.path.isfile(path)]


FOSSIL_MARKERS = ('## interleaved thinking', 'direct tool calls are capped at 6',
                  'l1 never runs them directly')


def check_prompt_hygiene(file_path: str, max_claude_lines: int = 200) -> List[Finding]:
    """Flag fossil prompt instructions and CLAUDE.md token bloat."""
    if not os.path.isfile(file_path):
        return []
    lines = read_lines(file_path)
    findings: List[Finding] = []
    for line_no, text in enumerate(lines, 1):
        lowered = text.lower()
        for marker in FOSSIL_MARKERS:
            if marker in lowered:
                findings.append(Finding(file_path, line_no, 1, 'FOSSIL_PROMPT',
                                        'fossil prompt instruction: ' + marker))
    if os.path.basename(file_path) == 'CLAUDE.md' and len(lines) > max_claude_lines:
        findings.append(Finding(file_path, 1, 1, 'TOKEN_BLOAT',
                                'CLAUDE.md has %d lines (budget %d)' % (len(lines), max_claude_lines)))
    return findings


def lint_workspace(workspace: str, max_status_bullets: int = 12) -> Report:
    """Run every read-only governance check and score the workspace."""
    files = governance_files(workspace)
    findings: List[Finding] = []
    for path in files:
        findings.extend(check_dead_paths(path, workspace))
        findings.extend(check_prompt_hygiene(path))
    findings.extend(check_agents_md(workspace))
    findings.extend(check_claude_protocol(os.path.join(workspace, 'CLAUDE.md')))
    findings.extend(check_idea_health(os.path.join(workspace, 'IDEA.md'), max_status_bullets))
    score = round(max(0.0, 1.0 - 0.1 * len(findings)), 4) if findings else 1.0
    return {'workspace': workspace, 'files_checked': files, 'score': score,
            'verdict': 'FAIL' if findings else 'PASS',
            'findings': [asdict(finding) for finding in findings]}


def build_parser() -> argparse.ArgumentParser:
    """Command line interface definition."""
    parser = argparse.ArgumentParser(description='Governance knowledge linter and IDEA compactor.')
    commands = parser.add_subparsers(dest='command', required=True)
    lint = commands.add_parser('lint', help='read-only governance lint')
    lint.add_argument('--max-status-bullets', type=int, default=12)
    compact = commands.add_parser('compact-idea', help='archive overflow status bullets')
    compact.add_argument('--keep-status', type=int, default=10)
    compact.add_argument('--max-lines', type=int, default=449)
    for sub in (lint, compact):
        sub.add_argument('workspace')
        sub.add_argument('--json', action='store_true')
    return parser


def usage_error(path: str, message: str) -> int:
    """Report an invalid invocation in POSIX form and return exit code 2."""
    sys.stderr.write('%s:1:1: [ERROR] %s\n' % (path, message))
    return 2


def run_lint(workspace: str, max_status_bullets: int, as_json: bool) -> int:
    """Execute the lint subcommand."""
    if max_status_bullets < 0:
        return usage_error(workspace, '--max-status-bullets must be >= 0')
    report = lint_workspace(workspace, max_status_bullets)
    findings = report['findings']
    if as_json:
        print(json.dumps(report, indent=2))
    else:
        for item in findings:
            print(Finding(**item).posix())
        print('%s:1:1: [%s] score=%s findings=%d' % (
            workspace, report['verdict'], report['score'], len(findings)))
    return 0 if report['verdict'] == 'PASS' else 1


def run_compact(workspace: str, keep_status: int, max_lines: int, as_json: bool) -> int:
    """Execute the compact-idea subcommand."""
    if keep_status < 0 or max_lines < 1:
        return usage_error(workspace, '--keep-status must be >= 0, --max-lines >= 1')
    report = compact_idea(workspace, keep_status, max_lines)
    if as_json:
        print(json.dumps(report, indent=2))
    else:
        print('%s:1:1: [INFO] status=%s before=%d after=%d archived=%d' % (
            report['file'], report['status'], report['before'],
            report['after'], report['archived_blocks']))
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    """Entry point; returns the process exit code."""
    args = build_parser().parse_args(argv)
    workspace = os.path.abspath(args.workspace)
    if not os.path.isdir(workspace):
        return usage_error(workspace, 'workspace directory not found')
    if args.command == 'lint':
        return run_lint(workspace, args.max_status_bullets, args.json)
    return run_compact(workspace, args.keep_status, args.max_lines, args.json)


if __name__ == '__main__':
    sys.exit(main())
