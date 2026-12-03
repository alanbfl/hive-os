#!/usr/bin/env python3
'''Manage the atomic lessons ledger at .agents/knowledge/LESSONS.md.

Usage:
    python lessons_manager.py add --scope PLATFORM:WINDOWS --lesson TEXT [--root PATH]
    python lessons_manager.py query [--scope PREFIX] [--limit 5] [--format order|raw|json] [--root PATH]
    python lessons_manager.py record --project NAME|global --topic SLUG --source ALAN|ARBITER|TEAM_DEBATE --lesson TEXT
    python lessons_manager.py promote --project NAME|global --topic SLUG --gate GATE_REF
    python lessons_manager.py live [--project NAME] [--format text|json] [--root PATH]

Each lesson is one line: - [SCOPE] YYYY-MM-DD | lesson text
Live memory: - [PROJECT|TOPIC|SOURCE] YYYY-MM-DD | rule text in LIVE_MEMORY.md, under 2048 bytes.
Writes go through a temp file and os.replace, so readers never see a partial ledger.
'''
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import List, Optional, Sequence

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
import hive_paths


def resolve_hive_root() -> Path:
    '''Return HIVE_ROOT env or the polyrepo root, delegating to hive_paths.resolve_hive_root.'''
    return hive_paths.resolve_hive_root(Path(__file__).resolve().parent)


HIVE_ROOT = resolve_hive_root()
LEDGER_RELATIVE = Path('.agents') / 'knowledge' / 'LESSONS.md'
SCOPE_RE = re.compile(r'^[A-Z0-9_]+(?::[A-Z0-9_]+)*$')
DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
ENTRY_RE = re.compile(
    r'^- \[(?P<scope>[A-Z0-9_]+(?::[A-Z0-9_]+)*)\] (?P<date>\d{4}-\d{2}-\d{2}) \| (?P<lesson>\S.*)$'
)
FORMATS = ('order', 'raw', 'json')
LEDGER_HEADER = '''# The Hive Lessons Ledger

Canonical, append-only memory of verified lessons. Managed by scripts/lessons_manager.py.

## Atomic Format

Each lesson is exactly one line:

    - [SCOPE] YYYY-MM-DD | lesson text

- SCOPE: uppercase segments joined by colons, general to specific (PLATFORM:WINDOWS:PERMISSIONS).
- YYYY-MM-DD: date the lesson was recorded.
- lesson text: one self-contained, actionable statement in pure ASCII on a single line.
- Entries of the same scope stay adjacent; a new scope is appended after the last entry.
- Duplicate scope and text pairs are rejected; the ledger is rewritten atomically.
- Add: python scripts/lessons_manager.py add --scope PLATFORM:WINDOWS --lesson TEXT
- Query: python scripts/lessons_manager.py query --scope PLATFORM --limit 5 --format order

## Ledger

'''


class LedgerError(ValueError):
    '''Invalid ledger input.'''


@dataclass(frozen=True)
class Lesson:
    scope: str
    date: str
    lesson: str

    def to_line(self) -> str:
        return f'- [{self.scope}] {self.date} | {self.lesson}'

    def to_order_line(self) -> str:
        return f'- [{self.scope}] {self.lesson}'


def ledger_path(root: Optional[Path] = None) -> Path:
    return Path(root if root is not None else HIVE_ROOT) / LEDGER_RELATIVE


def normalize_scope(scope: str) -> str:
    value = (scope or '').strip().strip('[]').strip().upper()
    if not SCOPE_RE.match(value):
        raise LedgerError(f'invalid scope {scope!r}: use UPPER_CASE segments joined by colons')
    return value


def normalize_lesson(text: str) -> str:
    value = ' '.join((text or '').split())
    if not value:
        raise LedgerError('lesson text is empty')
    if not value.isascii():
        raise LedgerError('lesson text must be pure ASCII')
    return value


def parse_ledger(text: str) -> List[Lesson]:
    lessons: List[Lesson] = []
    for line in text.splitlines():
        match = ENTRY_RE.match(line.rstrip())
        if match:
            lessons.append(Lesson(match['scope'], match['date'], match['lesson']))
    return lessons


def read_lessons(path: Path) -> List[Lesson]:
    if not path.exists():
        return []
    return parse_ledger(path.read_text(encoding='utf-8'))


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.lessons-', suffix='.tmp', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'w', encoding='ascii', newline='\n') as handle:
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _entry_scope(line: str) -> Optional[str]:
    match = ENTRY_RE.match(line.rstrip())
    return match['scope'] if match else None


def add_lesson(scope: str, lesson: str, root: Optional[Path] = None,
               today: Optional[str] = None) -> bool:
    '''Insert one lesson next to its scope; return False when it already exists.'''
    date = today or dt.date.today().isoformat()
    if not DATE_RE.match(date):
        raise LedgerError(f'invalid date {date!r}: use YYYY-MM-DD')
    entry = Lesson(normalize_scope(scope), date, normalize_lesson(lesson))
    path = ledger_path(root)
    text = path.read_text(encoding='utf-8') if path.exists() else LEDGER_HEADER
    if any(item.scope == entry.scope and item.lesson == entry.lesson for item in parse_ledger(text)):
        return False
    lines = text.splitlines()
    scopes = [_entry_scope(line) for line in lines]
    same = [index for index, value in enumerate(scopes) if value == entry.scope]
    entries = [index for index, value in enumerate(scopes) if value is not None]
    anchor = same or entries
    if anchor:
        lines.insert(anchor[-1] + 1, entry.to_line())
    else:
        lines.append(entry.to_line())
    _atomic_write(path, '\n'.join(lines) + '\n')
    return True


def _normalize_prefix(scope: Optional[str]) -> Optional[str]:
    value = (scope or '').strip().strip('[]').strip().rstrip(':')
    return normalize_scope(value) if value else None


def query_lessons(scope: Optional[str] = None, limit: int = 5,
                  root: Optional[Path] = None) -> List[Lesson]:
    '''Return up to limit lessons under scope, most recent first.'''
    if limit < 0:
        raise LedgerError('limit must be zero or positive')
    prefix = _normalize_prefix(scope)
    lessons = read_lessons(ledger_path(root))
    if prefix:
        lessons = [item for item in lessons
                   if item.scope == prefix or item.scope.startswith(prefix + ':')]
    ranked = sorted(enumerate(lessons), key=lambda pair: (pair[1].date, pair[0]), reverse=True)
    return [item for _, item in ranked[:limit]]


def format_lessons(lessons: Sequence[Lesson], fmt: str = 'order') -> str:
    if fmt == 'order':
        return '\n'.join(['<lessons>'] + [item.to_order_line() for item in lessons] + ['</lessons>'])
    if fmt == 'raw':
        return '\n'.join(item.to_line() for item in lessons)
    if fmt == 'json':
        return json.dumps([asdict(item) for item in lessons], indent=2)
    raise LedgerError(f'unknown format {fmt!r}: choose one of {FORMATS}')


LIVE_MEMORY_RELATIVE = Path('.agents') / 'knowledge' / 'LIVE_MEMORY.md'
COLD_ARCHIVE_RELATIVE = Path('.scratchpad') / 'archive' / 'lessons_cold.md'
LIVE_SOURCES = ('ALAN', 'ARBITER', 'TEAM_DEBATE')
PINNED_SOURCE = 'ALAN'
GLOBAL_PROJECT = 'GLOBAL'
MAX_PROJECT_RULES = 15
MAX_GLOBAL_RULES = 10
MAX_LIVE_BYTES = 2048
MAX_ALL_PROJECTS_LIVE_BYTES = MAX_LIVE_BYTES - 1
LIVE_FORMATS = ('text', 'json')
LIVE_HEADER_LINE = '[HIVE LIVE MEMORY (Top-15, ALAN pinned)]'
PROJECT_RE = re.compile(r'[^A-Z0-9_-]+')
TOPIC_RE = re.compile(r'[^a-z0-9_-]+')
LIVE_ENTRY_RE = re.compile(
    r'^- \[(?P<project>[A-Z0-9_-]+)\|(?P<topic>[a-z0-9_-]+)\|(?P<source>[A-Z_]+)\] '
    r'(?P<date>\d{4}-\d{2}-\d{2}) \| (?P<lesson>\S.*)$')
LIVE_FILE_HEADER = '''# The Hive Live Memory

Compact Top-15 live rules per project (Top-10 GLOBAL), managed by scripts/lessons_manager.py.
ALAN rules are pinned and never auto-pruned; superseded, pruned and promoted rules move to
.scratchpad/archive/lessons_cold.md.

    - [PROJECT|TOPIC|SOURCE] YYYY-MM-DD | rule text

## Live Rules

'''


@dataclass(frozen=True)
class LiveLesson:
    project: str
    topic: str
    source: str
    date: str
    lesson: str

    def to_line(self) -> str:
        return f'- [{self.project}|{self.topic}|{self.source}] {self.date} | {self.lesson}'

    def to_brief_line(self) -> str:
        return f'- [{self.project}|{self.topic}|{self.source}] {self.lesson}'


def normalize_project(project: str) -> str:
    value = PROJECT_RE.sub('_', (project or '').strip().upper()).strip('_-')
    if not value:
        raise LedgerError(f'invalid project {project!r}: use a project name or global')
    return value


def normalize_topic(topic: str) -> str:
    value = TOPIC_RE.sub('-', (topic or '').strip().lower()).strip('-_')
    if not value:
        raise LedgerError(f'invalid topic {topic!r}: use a slug of [a-z0-9_-]')
    return value


def normalize_source(source: str) -> str:
    value = (source or '').strip().upper()
    if value not in LIVE_SOURCES:
        raise LedgerError(f'invalid source {source!r}: choose one of {LIVE_SOURCES}')
    return value


def live_path(root: Optional[Path] = None) -> Path:
    return Path(root if root is not None else HIVE_ROOT) / LIVE_MEMORY_RELATIVE


def cold_path(root: Optional[Path] = None) -> Path:
    return Path(root if root is not None else HIVE_ROOT) / COLD_ARCHIVE_RELATIVE


def read_live(root: Optional[Path] = None) -> List[LiveLesson]:
    path = live_path(root)
    if not path.exists():
        return []
    entries: List[LiveLesson] = []
    for line in path.read_text(encoding='utf-8').splitlines():
        match = LIVE_ENTRY_RE.match(line.rstrip())
        if match and match['source'] in LIVE_SOURCES:
            entries.append(LiveLesson(match['project'], match['topic'], match['source'], match['date'],
                                      match['lesson']))
    return entries


def _write_live(entries: Sequence[LiveLesson], root: Optional[Path]) -> None:
    _atomic_write(live_path(root), LIVE_FILE_HEADER + ''.join(item.to_line() + '\n' for item in entries))


def _archive_cold(records: Sequence[str], root: Optional[Path]) -> None:
    if not records:
        return
    path = cold_path(root)
    text = path.read_text(encoding='utf-8') if path.exists() else '# The Hive Cold Lessons Archive\n\n'
    _atomic_write(path, text + ''.join(record + '\n' for record in records))


def _today(today: Optional[str]) -> str:
    date = today or dt.date.today().isoformat()
    if not DATE_RE.match(date):
        raise LedgerError(f'invalid date {date!r}: use YYYY-MM-DD')
    return date


def _prune(entries: List[LiveLesson], project: str, date: str) -> List[str]:
    '''Moves the oldest non-ALAN rules of project beyond its cap out of entries; returns the cold records.'''
    cap = MAX_GLOBAL_RULES if project == GLOBAL_PROJECT else MAX_PROJECT_RULES
    records: List[str] = []
    while sum(1 for item in entries if item.project == project) > cap:
        candidates = [(item.date, index) for index, item in enumerate(entries)
                      if item.project == project and item.source != PINNED_SOURCE]
        if not candidates:
            break
        victim = entries.pop(min(candidates)[1])
        records.append(f'[PRUNED] {date} {victim.to_line()}')
    return records


def _render_live_bytes(entries: Sequence[LiveLesson]) -> int:
    if not entries:
        return 0
    indexed = list(enumerate(entries))
    pinned = [p for p in indexed if p[1].source == PINNED_SOURCE]
    others = [p for p in indexed if p[1].source != PINNED_SOURCE]
    ordered = (sorted(pinned, key=lambda pair: (pair[1].date, pair[0]), reverse=True)
               + sorted(others, key=lambda pair: (pair[1].date, pair[0]), reverse=True))
    lines = [LIVE_HEADER_LINE] + [item.to_brief_line() for _, item in ordered]
    return len('\n'.join(lines).encode('ascii'))


def _prune_by_bytes(entries: List[LiveLesson], date: str,
                    max_bytes: int = MAX_ALL_PROJECTS_LIVE_BYTES) -> List[str]:
    '''Moves oldest non-ALAN entries across all projects to cold archive until all-project view fits max_bytes.'''
    records: List[str] = []
    while _render_live_bytes(entries) > max_bytes:
        candidates = [(item.date, index) for index, item in enumerate(entries) if item.source != PINNED_SOURCE]
        if not candidates:
            raise LedgerError('ALAN pinned rules exceed live memory byte budget (%d > %d)' % (
                _render_live_bytes(entries), max_bytes))
        victim = entries.pop(min(candidates)[1])
        records.append(f'[PRUNED_BUDGET] {date} {victim.to_line()}')
    return records


def record_live_lesson(project: str, topic: str, source: str, lesson: str,
                       root: Optional[Path] = None, today: Optional[str] = None,
                       dry_run: bool = False, max_total_bytes: Optional[int] = None) -> dict:
    '''Adds or fuses one live rule keyed by (project, topic); optional max_total_bytes prunes oldest non-ALAN rules.'''
    date = _today(today)
    entry = LiveLesson(normalize_project(project), normalize_topic(topic), normalize_source(source), date,
                       normalize_lesson(lesson))
    entries = read_live(root)
    records: List[str] = []
    index = next((i for i, item in enumerate(entries)
                  if (item.project, item.topic) == (entry.project, entry.topic)), None)
    if index is None:
        entries.append(entry)
        action = 'ADDED'
    else:
        previous = entries[index]
        if previous.source == PINNED_SOURCE and entry.source != PINNED_SOURCE:
            entry = LiveLesson(entry.project, entry.topic, PINNED_SOURCE, entry.date, entry.lesson)
        entries[index] = entry
        records.append(f'[SUPERSEDED] {date} {previous.to_line()}')
        action = 'FUSED'
    pruned = _prune(entries, entry.project, date)
    if max_total_bytes is not None:
        pruned += _prune_by_bytes(entries, date, max_bytes=max_total_bytes)
    if not dry_run:
        _write_live(entries, root)
        _archive_cold(records + pruned, root)
    return {'action': action, 'project': entry.project, 'topic': entry.topic,
            'active_count': sum(1 for item in entries if item.project == entry.project),
            'pruned_count': len(pruned)}


def promote_live_lesson(project: str, topic: str, gate_ref: str,
                        root: Optional[Path] = None, today: Optional[str] = None) -> bool:
    '''Moves one live rule to the cold archive as promoted to gate_ref; False (no-op) when it is absent.'''
    key = (normalize_project(project), normalize_topic(topic))
    gate = normalize_lesson(gate_ref)
    date = _today(today)
    entries = read_live(root)
    index = next((i for i, item in enumerate(entries) if (item.project, item.topic) == key), None)
    if index is None:
        return False
    promoted = entries.pop(index)
    _write_live(entries, root)
    _archive_cold([f'[PROMOTED -> {gate}] {date} {promoted.to_line()}'], root)
    return True


def query_live_memory(project: Optional[str] = None, root: Optional[Path] = None) -> List[LiveLesson]:
    '''Returns project plus GLOBAL rules (every rule without project): ALAN pinned first, then newest first.'''
    entries = list(enumerate(read_live(root)))
    if project is not None:
        scope = {normalize_project(project), GLOBAL_PROJECT}
        entries = [pair for pair in entries if pair[1].project in scope]
    pinned = [pair for pair in entries if pair[1].source == PINNED_SOURCE]
    others = [pair for pair in entries if pair[1].source != PINNED_SOURCE]
    ordered = (sorted(pinned, key=lambda pair: (pair[1].date, pair[0]), reverse=True)
               + sorted(others, key=lambda pair: (pair[1].date, pair[0]), reverse=True))
    return [item for _, item in ordered]


def format_live_memory(project: Optional[str] = None, root: Optional[Path] = None, fmt: str = 'text',
                       max_bytes: int = MAX_LIVE_BYTES) -> str:
    '''Renders live memory; text output never exceeds max_bytes ASCII bytes and is empty without rules.'''
    lessons = query_live_memory(project, root)
    if fmt == 'json':
        return json.dumps([asdict(item) for item in lessons], indent=2)
    if fmt != 'text':
        raise LedgerError(f'unknown format {fmt!r}: choose one of {LIVE_FORMATS}')
    if not lessons:
        return ''
    lines = [LIVE_HEADER_LINE]
    size = len(LIVE_HEADER_LINE)
    for item in lessons:
        line = item.to_brief_line()
        if size + 1 + len(line) > max_bytes:
            continue
        lines.append(line)
        size += 1 + len(line)
    return '\n'.join(lines) if len(lines) > 1 else ''


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog='lessons_manager', description='Manage the atomic lessons ledger.')
    sub = parser.add_subparsers(dest='command', required=True)
    add = sub.add_parser('add', help='append one atomic lesson')
    add.add_argument('--scope', required=True, help='scope such as PLATFORM:WINDOWS:PERMISSIONS')
    add.add_argument('--lesson', required=True, help='single-line lesson text')
    add.add_argument('--root', type=Path, default=None, help='Hive root; defaults to the Hive root')
    query = sub.add_parser('query', help='list lessons under a scope prefix')
    query.add_argument('--scope', default=None, help='scope prefix filter, segment aware')
    query.add_argument('--limit', type=int, default=5, help='maximum lessons returned')
    query.add_argument('--format', choices=FORMATS, default='order', dest='fmt')
    query.add_argument('--root', type=Path, default=None, help='Hive root; defaults to the Hive root')
    record = sub.add_parser('record', help='add or fuse one compact live-memory rule')
    record.add_argument('--project', required=True, help='project name or global')
    record.add_argument('--topic', required=True, help='topic slug; one live rule per project and topic')
    record.add_argument('--source', required=True, choices=LIVE_SOURCES)
    record.add_argument('--lesson', required=True, help='single-line rule text')
    record.add_argument('--root', type=Path, default=None, help='Hive root; defaults to the Hive root')
    promote = sub.add_parser('promote', help='move a live rule to the cold archive as promoted to a gate')
    promote.add_argument('--project', required=True, help='project name or global')
    promote.add_argument('--topic', required=True, help='topic slug')
    promote.add_argument('--gate', required=True, help='gate reference that now enforces the rule')
    promote.add_argument('--root', type=Path, default=None, help='Hive root; defaults to the Hive root')
    live = sub.add_parser('live', help='print the compact live memory')
    live.add_argument('--project', default=None, help='project name; GLOBAL rules are always included')
    live.add_argument('--format', choices=LIVE_FORMATS, default='text', dest='fmt')
    live.add_argument('--root', type=Path, default=None, help='Hive root; defaults to the Hive root')
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == 'add':
            added = add_lesson(args.scope, args.lesson, root=args.root)
            state = 'ADDED' if added else 'SKIPPED duplicate'
            sys.stdout.write(f'{state} [{normalize_scope(args.scope)}] {ledger_path(args.root)}\n')
            return 0
        if args.command == 'record':
            result = record_live_lesson(args.project, args.topic, args.source, args.lesson, root=args.root)
            sys.stdout.write(json.dumps(result) + '\n')
            return 0
        if args.command == 'promote':
            promoted = promote_live_lesson(args.project, args.topic, args.gate, root=args.root)
            sys.stdout.write(('PROMOTED' if promoted else 'NO_OP missing') + f' [{normalize_project(args.project)}|'
                             f'{normalize_topic(args.topic)}] {live_path(args.root)}\n')
            return 0
        if args.command == 'live':
            sys.stdout.write(format_live_memory(args.project, root=args.root, fmt=args.fmt) + '\n')
            return 0
        lessons = query_lessons(args.scope, args.limit, root=args.root)
        sys.stdout.write(format_lessons(lessons, args.fmt) + '\n')
        return 0
    except (LedgerError, OSError) as exc:
        sys.stderr.write(f'lessons_manager: error: {exc}\n')
        return 2


if __name__ == '__main__':
    sys.exit(main())
