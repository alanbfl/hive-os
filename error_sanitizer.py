#!/usr/bin/env python3
'''Reduce pytest, Python traceback, and node/vitest output to application diagnostics.

Framework and library frames (site-packages, lib/python, node_modules, pytest,
unittest, runner internals) are discarded. Each failure is reported once at its
innermost application frame in POSIX diagnostic format:

    PATH:LINE:COL: [FAIL] MESSAGE

Usage:
    python error_sanitizer.py [PATH] [--json]

PATH defaults to stdin (-). Exit code 0 means no failure was detected, 1 means at
least one failure was reported, 2 means the input could not be read.
'''
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence

ANSI_RE = re.compile(r'\x1b\[[0-9;?]*[A-Za-z]')
PY_FRAME_RE = re.compile(
    r'^\s*File \x22(?P<path>[^\x22]+)\x22, line (?P<line>\d+)(?:, in (?P<func>.+?))?\s*$'
)
PYTEST_LOC_RE = re.compile(
    r'^(?P<path>(?:[A-Za-z]:)?[^\s:][^:]*?\.py):(?P<line>\d+):(?:\s(?P<msg>.*))?$'
)
PYTEST_E_RE = re.compile(r'^E\s+(?P<text>.*)$')
PYTEST_SNIPPET_RE = re.compile(r'^>\s+(?P<code>.*)$')
SUMMARY_RE = re.compile(
    r'^(?:FAILED|ERROR)\s+(?P<path>(?:[A-Za-z]:)?[^\s:]+)'
    r'(?:::(?P<test>\S+))?(?:\s+-\s+(?P<msg>.*))?\s*$'
)
BOUNDARY_RE = re.compile(r'^\s*(?:_{4,}|={4,})')
JS_FRAME_RE = re.compile(
    r'^\s*at\s+(?:(?P<func>.*?)\s+\()?'
    r'(?P<path>(?:node:|file:(?://)?/?)?(?:[A-Za-z]:)?[^:()]+?)'
    r':(?P<line>\d+):(?P<col>\d+)\)?\s*$'
)
VITEST_FRAME_RE = re.compile(
    r'^\s*(?:\u276f|>)\s+(?P<path>(?:[A-Za-z]:)?[^\s:]+):(?P<line>\d+):(?P<col>\d+)\s*$'
)
ERROR_RE = re.compile(
    r'^\s*(?:Uncaught\s+)?'
    r'(?P<name>(?:[A-Za-z_]\w*\.)*(?:[A-Z]\w*(?:Error|Exception|Exit|Interrupt|Failure)|Error))'
    r'(?:\s*\[[^\]]*\])?(?::\s*(?P<msg>.*?))?\s*$'
)
EXC_NAME_RE = re.compile(r'^[A-Za-z_][\w.]*$')
STDLIB_WIN_RE = re.compile(r'/python[\d.]*/lib/')
EXTERNAL_SEGMENTS = frozenset({
    'site-packages', 'dist-packages', 'node_modules', '_pytest', 'pytest',
    'pluggy', 'unittest', 'vitest', '@vitest', 'jest-circus', 'jest-runner',
    'runpy.py',
})
EXTERNAL_PREFIXES = ('node:', '<frozen', 'internal/', '<anonymous>')


def clean_path(path: str) -> str:
    '''Strip file:// URL prefixes from a stack frame path.'''
    path = path.strip()
    if path.startswith('file://'):
        path = path[len('file://'):]
        if re.match(r'^/[A-Za-z]:', path):
            path = path[1:]
    return path


def is_external(path: str) -> bool:
    '''Return True for framework, library, and runtime frames.'''
    norm = clean_path(path).replace('\\', '/').lower()
    if norm.startswith(EXTERNAL_PREFIXES):
        return True
    if 'lib/python' in norm or STDLIB_WIN_RE.search(norm):
        return True
    return any(part in EXTERNAL_SEGMENTS for part in norm.split('/'))


@dataclass
class Frame:
    path: str
    line: int
    col: Optional[int] = None
    func: str = ''
    snippet: str = ''

    @property
    def external(self) -> bool:
        return is_external(self.path)

    def describe(self) -> str:
        text = f'{self.path}:{self.line}'
        if self.col:
            text += f':{self.col}'
        if self.func:
            text += f' in {self.func}'
        if self.snippet:
            text += f': {self.snippet}'
        return text


@dataclass
class Failure:
    file: str
    line: int
    column: int
    error: str
    context: List[str] = field(default_factory=list)

    def to_posix(self) -> str:
        return f'{self.file}:{self.line}:{self.column}: [FAIL] {self.error}'

    def to_dict(self) -> Dict[str, object]:
        return {
            'status': 'FAIL',
            'file': self.file,
            'line': self.line,
            'column': self.column,
            'error': self.error,
            'context': list(self.context),
        }


class _Parser:
    '''Line-driven state machine over mixed pytest, Python, and JS failure output.'''

    def __init__(self) -> None:
        self.failures: List[Failure] = []
        self.frames: List[Frame] = []
        self.e_lines: List[str] = []
        self.snippet = ''
        self.awaiting: Optional[Frame] = None
        self.js_error: Optional[str] = None
        self.js_frames: List[Frame] = []
        self.summary: list = []

    def feed(self, raw: str) -> None:
        line = ANSI_RE.sub('', raw).rstrip()
        awaiting, self.awaiting = self.awaiting, None
        if not line.strip():
            return
        match = PY_FRAME_RE.match(line)
        if match:
            self._push(Frame(match['path'], int(match['line']), func=(match['func'] or '').strip()))
            return
        if awaiting is not None and line[:1].isspace() and not awaiting.snippet:
            awaiting.snippet = line.strip()
            return
        match = SUMMARY_RE.match(line)
        if match:
            self.summary.append(match)
            return
        if BOUNDARY_RE.match(line):
            self.flush()
            return
        match = PYTEST_E_RE.match(line)
        if match:
            self.e_lines.append(match['text'].strip())
            return
        match = JS_FRAME_RE.match(line) or VITEST_FRAME_RE.match(line)
        if match:
            self._js_frame(match)
            return
        match = PYTEST_LOC_RE.match(line)
        if match:
            self._pytest_location(match)
            return
        match = PYTEST_SNIPPET_RE.match(line)
        if match:
            self.snippet = match['code'].strip()
            return
        match = ERROR_RE.match(line)
        if match:
            self._error(match)

    def flush(self) -> None:
        if self.e_lines and self.frames:
            self._emit(self.frames, self._pytest_error(''), innermost_last=True)
        self.frames, self.e_lines, self.snippet = [], [], ''
        self._flush_js()

    def finish(self) -> List[Failure]:
        self.flush()
        if not self.failures:
            for match in self.summary:
                message = match['msg'] or ((match['test'] or 'test') + ' failed')
                self.failures.append(Failure(match['path'], 1, 1, ' '.join(message.split())))
        unique: List[Failure] = []
        seen = set()
        for failure in self.failures:
            key = (failure.file, failure.line, failure.error)
            if key not in seen:
                seen.add(key)
                unique.append(failure)
        return unique

    def _push(self, frame: Frame) -> None:
        self.frames.append(frame)
        self.awaiting = frame

    def _pytest_location(self, match) -> None:
        frame = Frame(match['path'], int(match['line']), snippet=self.snippet)
        self.snippet = ''
        self._push(frame)
        msg = (match['msg'] or '').strip()
        if not msg or msg.startswith('in '):
            frame.func = msg[3:].strip()
            return
        self._emit(self.frames, self._pytest_error(msg), innermost_last=True)
        self.frames, self.e_lines = [], []

    def _pytest_error(self, msg: str) -> str:
        detail = next((text for text in self.e_lines if text), '')
        if not detail:
            return msg
        if msg and EXC_NAME_RE.match(msg) and not detail.startswith(msg):
            return msg + ': ' + detail
        return detail

    def _js_frame(self, match) -> None:
        if self.js_error is None:
            return
        func = (match.groupdict().get('func') or '').strip()
        path = clean_path(match['path'])
        self.js_frames.append(Frame(path, int(match['line']), int(match['col']), func))

    def _error(self, match) -> None:
        msg = (match['msg'] or '').strip()
        text = match['name'] + (': ' + msg if msg else '')
        if self.frames:
            self._emit(self.frames, text, innermost_last=True)
            self.frames, self.e_lines = [], []
            return
        self._flush_js()
        self.js_error = text

    def _flush_js(self) -> None:
        if self.js_error is not None:
            self._emit(self.js_frames, self.js_error, innermost_last=False)
        self.js_error, self.js_frames = None, []

    def _emit(self, frames: List[Frame], error: str, innermost_last: bool) -> None:
        if not frames:
            return
        app = [frame for frame in frames if not frame.external]
        pool = app or list(frames)
        primary = pool[-1] if innermost_last else pool[0]
        message = ' '.join(error.split()) or 'failure'
        context = [frame.describe() for frame in app]
        self.failures.append(Failure(primary.path, primary.line, primary.col or 1, message, context))


def sanitize(text: str) -> List[Failure]:
    '''Parse raw tool output and return application-level failures.'''
    parser = _Parser()
    for raw in text.splitlines():
        parser.feed(raw)
    return parser.finish()


def format_posix(failures: Sequence[Failure]) -> str:
    text = '\n'.join(failure.to_posix() for failure in failures)
    return text.encode('ascii', 'backslashreplace').decode('ascii')


def format_json(failures: Sequence[Failure]) -> str:
    if not failures:
        return json.dumps({'status': 'PASS', 'failures': []}, indent=2)
    payload: Dict[str, object] = dict(failures[0].to_dict())
    payload['failures'] = [failure.to_dict() for failure in failures]
    return json.dumps(payload, indent=2)


def read_input(source: str) -> str:
    if source == '-':
        buffer = getattr(sys.stdin, 'buffer', None)
        if buffer is not None:
            return buffer.read().decode('utf-8', errors='replace')
        return sys.stdin.read()
    return Path(source).read_text(encoding='utf-8', errors='replace')


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog='error_sanitizer',
        description='Reduce test and runtime failure output to POSIX diagnostics.',
    )
    parser.add_argument('source', nargs='?', default='-', help='file to read; stdin when omitted or -')
    parser.add_argument('--json', action='store_true', dest='as_json', help='emit structured JSON')
    args = parser.parse_args(argv)
    try:
        text = read_input(args.source)
    except OSError as exc:
        sys.stderr.write(f'error_sanitizer: cannot read {args.source}: {exc.strerror or exc}\n')
        return 2
    failures = sanitize(text)
    output = format_json(failures) if args.as_json else format_posix(failures)
    if output:
        sys.stdout.write(output + '\n')
    return 1 if failures else 0


if __name__ == '__main__':
    sys.exit(main())
