"""Keeps the AUDIT.md and TASKS.md loop documents of a workspace under a line budget.

Old blocks are archived losslessly and idempotently first into numbered chunks under the line budget,
migrating legacy single-file archives; all output is ASCII with LF endings."""
import argparse
import datetime
import json
import os
import re
import sys
import unicodedata
from typing import Dict, List, Optional, Tuple

Block = List[str]
Report = Dict[str, object]

TRANSLITERATIONS = {
    '\u2018': "'", '\u2019': "'", '\u201a': "'", '\u201c': '"', '\u201d': '"', '\u201e': '"',
    '\u2013': '-', '\u2014': '-', '\u2212': '-', '\u2192': '->', '\u2190': '<-', '\u21d2': '=>',
    '\u2026': '...', '\u00a0': ' ', '\u2022': '*', '\u2713': 'OK', '\u2714': 'OK', '\u2715': 'x',
}
AUDIT_NAME = 'AUDIT.md'
TASKS_NAME = 'TASKS.md'
AUDIT_BULLET = '- Audit Requirement:'
OPEN_TASK = '- [ ]'
DONE_TASK = '- [x]'
MIN_AUDIT_SECTIONS = 4
MIN_AUDIT_REQUIREMENTS = 1
MIN_DONE_TASKS = 1


def to_ascii(text: str) -> str:
    """Transliterates every non-ASCII character; unknown characters become '?'."""
    chars = []
    for char in text:
        if ord(char) < 128:
            chars.append(char)
        elif char in TRANSLITERATIONS:
            chars.append(TRANSLITERATIONS[char])
        else:
            base = unicodedata.normalize('NFKD', char).encode('ascii', 'ignore').decode('ascii')
            chars.append(base or '?')
    return ''.join(chars)


def read_lines(path: str) -> Block:
    """Reads a file as ASCII lines with CRLF and CR normalized to LF."""
    with open(path, encoding='utf-8', errors='replace', newline='') as handle:
        text = handle.read().replace('\r\n', '\n').replace('\r', '\n')
    text = to_ascii(text)
    if not text:
        return []
    return (text[:-1] if text.endswith('\n') else text).split('\n')


def write_text(path: str, text: str) -> None:
    """Writes ASCII text with LF line endings."""
    with open(path, 'w', encoding='ascii', newline='\n') as handle:
        handle.write(text)


def latest(blocks: List[Block], count: int) -> List[Block]:
    """Returns the last count blocks, or none when count is not positive."""
    return blocks[len(blocks) - count:] if count > 0 else []


def flatten(blocks: List[Block]) -> Block:
    """Concatenates blocks into one list of lines."""
    return [line for block in blocks for line in block]


def archive_file(doc_path: str, number: int = 0) -> str:
    """Returns archive chunk number of a loop document; 0 names the legacy un-numbered archive."""
    name = os.path.splitext(os.path.basename(doc_path))[0] + '_archive' + ('_%03d' % number if number else '')
    return os.path.join(os.path.dirname(os.path.abspath(doc_path)), '.scratchpad', 'archive', name + '.md')


def chunk_files(doc_path: str) -> List[Tuple[int, str]]:
    """Returns the existing archive chunks of a loop document as (number, path), in numeric order."""
    folder, stem = os.path.split(archive_file(doc_path)[:-3])
    names = os.listdir(folder) if os.path.isdir(folder) else []
    pattern = re.compile(re.escape(stem) + r'_(\d{3,})\.md$')
    return sorted((int(hit[1]), os.path.join(folder, hit[0])) for hit in map(pattern.match, names) if hit)


def pack(chunks: List[Block], units: List[Block], cap: int) -> List[Block]:
    """Appends units to the last chunk; a unit that does not fit spills, an oversized one splits on lines."""
    packed = [list(chunk) for chunk in chunks] or [[]]
    for unit in units:
        if packed[-1] and len(packed[-1]) + len(unit) > cap:
            packed.append([])
        for line in unit:
            if len(packed[-1]) >= cap:
                packed.append([])
            packed[-1].append(line)
    return packed


def migrate_legacy(doc_path: str, max_lines: int) -> int:
    """Moves a legacy archive losslessly ahead of any chunks, then deletes it; returns the lines migrated."""
    legacy = archive_file(doc_path)
    if not os.path.isfile(legacy):
        return 0
    files = chunk_files(doc_path)
    moved = read_lines(legacy)
    stream = moved + flatten([read_lines(path) for _, path in files])
    pieces = pack([], [stream], max(1, max_lines - 1)) if stream else []
    for number, lines in enumerate(pieces, 1):
        write_text(archive_file(doc_path, number), '\n'.join(lines) + '\n')
    for path in [path for number, path in files if number > len(pieces)] + [legacy]:
        os.remove(path)
    return len(moved)


def append_archive(doc_path: str, blocks: List[Block], max_lines: int = 450) -> int:
    """Appends blocks not yet archived to chunks strictly under max_lines; returns the number appended."""
    migrate_legacy(doc_path, max_lines)
    files = chunk_files(doc_path)
    before = [read_lines(path) for _, path in files]
    existing = '\n'.join(flatten(before))
    fresh: List[str] = []
    for block in blocks:
        core = '\n'.join(block).strip('\n')
        if core and core not in existing and core not in fresh:
            fresh.append(core)
    if not fresh:
        return 0
    source = os.path.basename(doc_path)
    stamp = '## Archived ' + datetime.date.today().isoformat() + ' from ' + source
    lead = ['', stamp, ''] if existing else ['# ' + source + ' archive', '', stamp, '']
    units = [lead + fresh[0].split('\n')] + [[''] + core.split('\n') for core in fresh[1:]]
    os.makedirs(os.path.dirname(archive_file(doc_path)), exist_ok=True)
    last = files[-1][0] if files else 0
    for index, lines in enumerate(pack(before, units, max(1, max_lines - 1))):
        if index >= len(before) or lines != before[index]:
            path = files[index][1] if index < len(files) else archive_file(doc_path, last + 1 + index - len(files))
            write_text(path, '\n'.join(lines) + '\n')
    return len(fresh)


def split_bullets(lines: Block) -> List[Block]:
    """Splits lines into top-level '- ' bullets, each with its continuation lines."""
    bullets: List[Block] = []
    for line in lines:
        if line.startswith('- ') or not bullets:
            bullets.append([line])
        else:
            bullets[-1].append(line)
    return bullets


def split_sections(lines: Block) -> Tuple[Block, List[Block]]:
    """Splits lines into a preamble and blocks that each start at a '## ' heading."""
    preamble: Block = []
    sections: List[Block] = []
    for line in lines:
        if line.startswith('## '):
            sections.append([line])
        elif sections:
            sections[-1].append(line)
        else:
            preamble.append(line)
    return preamble, sections


def parse_audit(lines: Block) -> Tuple[Block, List[Block], Block, List[Block]]:
    """Returns (head, requirement blocks, middle, sections) for an AUDIT.md wrapper."""
    if '<requirements>' in lines and '</requirements>' in lines:
        start, end = lines.index('<requirements>'), lines.index('</requirements>')
    else:
        start, end = -1, -1
    bullets = split_bullets(lines[start + 1:end]) if start < end else []
    first = next((i for i, b in enumerate(bullets) if b[0].startswith(AUDIT_BULLET)), len(bullets))
    head = lines[:start + 1] + flatten(bullets[:first])
    preamble, sections = split_sections(lines[max(end, 0):] if start < end else lines[len(head):])
    return head, bullets[first:], preamble, sections


def build_report(status: str, before: int, after: int, archived: int) -> Report:
    """Builds the per-file report entry."""
    return {'status': status, 'before': before, 'after': after, 'archived_blocks': archived}


def commit(path: str, kept: Block, removed: List[Block], before: int, max_lines: int) -> Report:
    """Archives removed blocks first, then rewrites the live document."""
    append_archive(path, removed, max_lines)
    write_text(path, '\n'.join(kept) + '\n')
    return build_report('compacted', before, len(kept), len(removed))


def load(path: str, max_lines: int) -> Tuple[Optional[Block], Optional[Report]]:
    """Migrates a legacy archive; returns the lines, or a final report when missing or within budget."""
    migrate_legacy(path, max_lines)
    if not os.path.isfile(path):
        return None, build_report('missing', 0, 0, 0)
    lines = read_lines(path)
    if len(lines) <= max_lines:
        return None, build_report('unchanged', len(lines), len(lines), 0)
    return lines, None


def compact_audit(path: str, max_lines: int, keep: int) -> Report:
    """Keeps the wrapper, the latest requirement blocks and the latest '## ' sections of AUDIT.md."""
    lines, report = load(path, max_lines)
    if lines is None:
        return report or build_report('missing', 0, 0, 0)
    head, requirements, middle, sections = parse_audit(lines)
    keep_req, keep_sec = keep, keep
    while True:
        kept = head + flatten(latest(requirements, keep_req)) + middle + flatten(latest(sections, keep_sec))
        if len(kept) <= max_lines or (keep_req <= MIN_AUDIT_REQUIREMENTS and keep_sec <= MIN_AUDIT_SECTIONS):
            break
        keep_req = max(MIN_AUDIT_REQUIREMENTS, keep_req - 1)
        keep_sec = max(MIN_AUDIT_SECTIONS, keep_sec - 1)
    removed = requirements[:max(0, len(requirements) - keep_req)] + sections[:max(0, len(sections) - keep_sec)]
    return commit(path, kept, removed, len(lines), max_lines)


def is_task(line: str) -> bool:
    """True for a top-level open or completed task line."""
    return line[:5].lower() in (OPEN_TASK, DONE_TASK)


def parse_tasks(lines: Block) -> Tuple[Block, List[Tuple[str, Block]]]:
    """Returns the header and ordered segments tagged 'open', 'done' or 'other'."""
    first = next((i for i, line in enumerate(lines) if is_task(line)), len(lines))
    segments: List[Tuple[str, Block]] = []
    for line in lines[first:]:
        if is_task(line):
            segments.append(('open' if line.startswith(OPEN_TASK) else 'done', [line]))
        elif segments[-1][0] == 'other' or not line.strip() or line[:1] in (' ', '\t'):
            segments[-1][1].append(line)
        else:
            segments.append(('other', [line]))
    return lines[:first], segments


def select_tasks(segments: List[Tuple[str, Block]], keep: int) -> List[bool]:
    """Flags kept segments: all open tasks, the latest completed ones, non-empty sections."""
    done = [i for i, (kind, _) in enumerate(segments) if kind == 'done']
    kept_done = set(done[len(done) - keep:] if keep > 0 else [])
    flags = [kind != 'done' or i in kept_done for i, (kind, _) in enumerate(segments)]
    next_is_task = False
    for i in range(len(segments) - 1, -1, -1):
        kind, block = segments[i]
        if not flags[i]:
            continue
        if kind == 'other':
            if not next_is_task and any(line.startswith('#') for line in block):
                flags[i] = False
                continue
            next_is_task = False
        else:
            next_is_task = True
    return flags


def compact_tasks(path: str, max_lines: int, keep: int) -> Report:
    """Keeps the header, every open task and the latest completed tasks of TASKS.md."""
    lines, report = load(path, max_lines)
    if lines is None:
        return report or build_report('missing', 0, 0, 0)
    header, segments = parse_tasks(lines)
    while True:
        flags = select_tasks(segments, keep)
        kept = header + flatten([block for flag, (_, block) in zip(flags, segments) if flag])
        if len(kept) <= max_lines or keep <= MIN_DONE_TASKS:
            break
        keep -= 1
    removed = [block for flag, (_, block) in zip(flags, segments) if not flag]
    return commit(path, kept, removed, len(lines), max_lines)


def compact_workspace(workspace: str, max_lines: int = 450, keep_audit: int = 12,
                      keep_tasks: int = 15) -> Dict[str, Report]:
    """Compacts AUDIT.md and TASKS.md of a workspace and returns the per-file report."""
    return {
        AUDIT_NAME: compact_audit(os.path.join(workspace, AUDIT_NAME), max_lines, keep_audit),
        TASKS_NAME: compact_tasks(os.path.join(workspace, TASKS_NAME), max_lines, keep_tasks),
    }


def main(argv: Optional[List[str]] = None) -> int:
    """CLI entry point; exits 2 on an invalid workspace or usage."""
    parser = argparse.ArgumentParser(description='Compact AUDIT.md and TASKS.md below a line budget.')
    parser.add_argument('workspace', help='workspace directory holding AUDIT.md and TASKS.md')
    parser.add_argument('--max-lines', type=int, default=450)
    parser.add_argument('--keep-audit', type=int, default=12)
    parser.add_argument('--keep-tasks', type=int, default=15)
    parser.add_argument('--json', action='store_true', help='print the report as JSON')
    args = parser.parse_args(argv)
    if not os.path.isdir(args.workspace):
        sys.stderr.write('%s:1:1: [ERROR] workspace directory not found\n' % args.workspace)
        return 2
    report = compact_workspace(args.workspace, args.max_lines, args.keep_audit, args.keep_tasks)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for name, entry in report.items():
            print('%s: %s (%s -> %s lines, %s blocks archived)' % (
                name, entry['status'], entry['before'], entry['after'], entry['archived_blocks']))
    return 0


if __name__ == '__main__':
    sys.exit(main())
