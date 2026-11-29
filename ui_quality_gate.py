"""Static UI quality gate for the Hive Global UI/UX package.

Usage: python ui_quality_gate.py <path> [<path> ...] [--json]

Directories are walked recursively for .tsx, .jsx, .css, .html and .htm files. Rules:
    no_native_dialogs     window.alert( / window.confirm( / window.prompt( in .tsx/.jsx
    no_slop_transitions   transition: all, including custom properties such as --transition-fast: all,
                          in every scanned file
    no_ai_slop_palette    generic indigo/purple/violet and neon glow hexes (6 or 8 digits), from-/via-/to-
                          indigo/purple/violet gradient classes and neon-glow/glassmorphism/bento-grid/
                          aurora-gradient/mesh-gradient tokens in every scanned file, unless the line carries
                          ui-gate-allow-palette
    no_ai_copy_slop       generic AI marketing cliches and futuristic/sci-fi/AI-imagery tropes in
                          .tsx/.jsx/.html/.htm, unless the line carries ui-gate-allow-copy
    no_inline_hex_in_tsx  raw #RGB/#RRGGBB/#RRGGBBAA in .tsx/.jsx outside token
                          definitions, SVG artwork and lines marked // ui-gate-allow-hex
    interactive_states    .css defining .btn or button lacks :hover, :active or :focus-visible
    tabular_nums          .css defining .price/.metric/.kpi/.amount/.coord/.tabular lacks
                          tabular-nums

Default output is one POSIX line per violation: PATH:LINE:COL: [UI_GATE] rule_id: MSG.
--json prints {'score': float, 'verdict': 'PASS'|'FAIL', 'results': [{'path', 'violations'}]}.
The score is the fraction of scanned files without violations.

Exit codes: 0 PASS, 1 FAIL, 2 usage error (no paths or a nonexistent path).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Iterator, List, Optional, Sequence

SCRIPT_SUFFIXES = ('.tsx', '.jsx')
CSS_SUFFIXES = ('.css',)
HTML_SUFFIXES = ('.html', '.htm')
SCANNED_SUFFIXES = SCRIPT_SUFFIXES + CSS_SUFFIXES + HTML_SUFFIXES
COPY_SUFFIXES = SCRIPT_SUFFIXES + HTML_SUFFIXES
ALLOW_HEX_MARKER = '// ui-gate-allow-hex'
ALLOW_PALETTE_MARKER = 'ui-gate-allow-palette'
ALLOW_COPY_MARKER = 'ui-gate-allow-copy'
DIALOG_PATTERN = re.compile(r'\bwindow\.(alert|confirm|prompt)\s*\(')
TRANSITION_PATTERN = re.compile(r'transition[\w-]*[\'"]?\s*:\s*[\'"`]?\s*all\b', re.IGNORECASE)
SLOP_HEXES = ('4f46e5', '4338ca', '6366f1', '818cf8', '7c3aed', '8b5cf6', 'a855f7', '9333ea')
NEON_HEXES = ('00ffff', '00f0ff', 'ff00ff', '39ff14')
SLOP_TOKENS = ('neon-glow', 'glassmorphism', 'bento-grid', 'aurora-gradient', 'mesh-gradient')
PALETTE_PATTERN = re.compile(r'#(?:%s)(?:[0-9a-fA-F]{2})?(?![0-9a-fA-F])'
                             r'|(?<![\w-])(?:from|via|to)-(?:indigo|purple|violet)-'
                             r'|(?<![\w-])(?:%s)(?![0-9a-zA-Z_])'
                             % ('|'.join(SLOP_HEXES + NEON_HEXES), '|'.join(SLOP_TOKENS)), re.IGNORECASE)
COPY_CLICHES = ('potencia tu', 'revoluciona', 'impulsado por ia', 'powered by ai', 'unlock your', 'next-gen',
                'siguiente nivel', 'cutting-edge', 'game-changer', 'seamless experience')
COPY_TROPES = ('futuristic', 'futurista', 'cyberpunk', 'holographic', 'holografico', 'hologr\u00e1fico', 'sci-fi',
               'military-grade', 'grado militar', 'ai-generated', 'midjourney', 'dalle', 'dall-e')
COPY_PATTERN = re.compile(r'(?<!\w)(?:%s)|(?<!\w)(?:%s)(?!\w)'
                          % ('|'.join(re.escape(phrase) for phrase in COPY_CLICHES),
                             '|'.join(re.escape(word) for word in COPY_TROPES)), re.IGNORECASE)
HEX_PATTERN = re.compile(r'(?<![\w&])#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3})(?![0-9a-zA-Z_])')
TOKEN_DEFINITION_PATTERN = re.compile(r'--[\w-]+\s*:\s*[\'"]?#')
CSS_COMMENT_PATTERN = re.compile(r'/\*.*?\*/', re.DOTALL)
SELECTOR_PATTERN = re.compile(r'([^{}]+)\{')
BUTTON_SELECTOR = re.compile(r'(?<![\w-])(?:\.btn[\w-]*|button)(?![\w-])')
NUMERIC_SELECTOR = re.compile(r'(?<![\w-])\.(?:price|metric|kpi|amount|coord|tabular)(?![\w-])')
REQUIRED_STATES = (':hover', ':active', ':focus-visible')


def violation(path_str: str, line: int, col: int, rule: str, message: str) -> dict:
    """Builds one violation record."""
    return {'path': path_str, 'line': line, 'col': col, 'rule': rule, 'message': message}


def format_violation(item: dict) -> str:
    """Formats a violation as PATH:LINE:COL: [UI_GATE] rule_id: MSG."""
    return '%s:%d:%d: [UI_GATE] %s: %s' % (
        item['path'], item['line'], item['col'], item['rule'], item['message'])


def scan_dialogs(path_str: str, lines: Sequence[str]) -> List[dict]:
    """Flags native window.alert/confirm/prompt calls."""
    found = []
    for number, line in enumerate(lines, start=1):
        for match in DIALOG_PATTERN.finditer(line):
            found.append(violation(path_str, number, match.start() + 1, 'no_native_dialogs',
                                   'window.%s() is forbidden; use the project dialog component'
                                   % match.group(1)))
    return found


def scan_transitions(path_str: str, lines: Sequence[str]) -> List[dict]:
    """Flags transition: all in CSS rules and JS style objects."""
    found = []
    for number, line in enumerate(lines, start=1):
        for match in TRANSITION_PATTERN.finditer(line):
            found.append(violation(path_str, number, match.start() + 1, 'no_slop_transitions',
                                   'transition: all is forbidden; name each property with a '
                                   'cubic-bezier deceleration curve'))
    return found


def scan_marked(path_str: str, lines: Sequence[str], pattern: re.Pattern, marker: str, rule: str,
                message: str) -> List[dict]:
    """Flags every pattern match on lines that do not carry the allow marker."""
    found = []
    for number, line in enumerate(lines, start=1):
        if marker in line:
            continue
        for match in pattern.finditer(line):
            found.append(violation(path_str, number, match.start() + 1, rule, message % match.group(0)))
    return found


def scan_palette(path_str: str, lines: Sequence[str]) -> List[dict]:
    """Flags generic AI indigo/purple/violet and neon hexes, gradient classes and slop style tokens."""
    return scan_marked(path_str, lines, PALETTE_PATTERN, ALLOW_PALETTE_MARKER, 'no_ai_slop_palette',
                       'generic AI palette %s; derive brand colors from the design_spec tokens')


def scan_copy(path_str: str, lines: Sequence[str]) -> List[dict]:
    """Flags generic AI marketing cliches and futuristic/AI-imagery tropes in user-facing copy."""
    return scan_marked(path_str, lines, COPY_PATTERN, ALLOW_COPY_MARKER, 'no_ai_copy_slop',
                       'generic AI copy cliche "%s"; write concrete product copy')


def svg_depth_after(line: str, depth: int) -> int:
    """Returns the SVG nesting depth after the line is processed."""
    opened = line.count('<svg')
    closed = line.count('</svg')
    self_closed = len(re.findall(r'<svg\b[^>]*/>', line))
    return max(0, depth + opened - closed - self_closed)


def hex_exempt(line: str, in_svg: bool) -> bool:
    """Tells whether hex literals on the line are exempt from the inline hex rule."""
    return (in_svg or '<svg' in line or ALLOW_HEX_MARKER in line
            or TOKEN_DEFINITION_PATTERN.search(line) is not None)


def scan_inline_hex(path_str: str, lines: Sequence[str]) -> List[dict]:
    """Flags raw hex color literals in TSX/JSX outside exempt contexts."""
    found = []
    depth = 0
    for number, line in enumerate(lines, start=1):
        if not hex_exempt(line, depth > 0):
            for match in HEX_PATTERN.finditer(line):
                found.append(violation(path_str, number, match.start() + 1, 'no_inline_hex_in_tsx',
                                       'raw hex %s; use a CSS custom property token'
                                       % match.group(0)))
        depth = svg_depth_after(line, depth)
    return found


def strip_css_comments(text: str) -> str:
    """Blanks CSS comments while keeping every offset and newline in place."""
    return CSS_COMMENT_PATTERN.sub(lambda match: re.sub(r'[^\n]', ' ', match.group(0)), text)


def first_selector_match(text: str, pattern: re.Pattern) -> Optional[int]:
    """Returns the offset of the first selector token matching the pattern, if any."""
    for block in SELECTOR_PATTERN.finditer(text):
        hit = pattern.search(block.group(1))
        if hit is not None:
            return block.start(1) + hit.start()
    return None


def offset_position(text: str, offset: int) -> tuple:
    """Converts a character offset into a 1-based (line, col) pair."""
    line = text.count('\n', 0, offset) + 1
    col = offset - (text.rfind('\n', 0, offset) + 1) + 1
    return line, col


def scan_interactive_states(path_str: str, text: str) -> List[dict]:
    """Flags CSS defining buttons without :hover, :active and :focus-visible states."""
    offset = first_selector_match(text, BUTTON_SELECTOR)
    if offset is None:
        return []
    line, col = offset_position(text, offset)
    return [violation(path_str, line, col, 'interactive_states',
                      'button selector without %s state' % state)
            for state in REQUIRED_STATES if state not in text]


def scan_tabular_nums(path_str: str, text: str) -> List[dict]:
    """Flags CSS defining numeric display classes without tabular-nums."""
    offset = first_selector_match(text, NUMERIC_SELECTOR)
    if offset is None or 'tabular-nums' in text:
        return []
    line, col = offset_position(text, offset)
    return [violation(path_str, line, col, 'tabular_nums',
                      'numeric display selector without font-variant-numeric: tabular-nums')]


def scan_text(path_str: str, text: str) -> List[dict]:
    """Runs every rule that applies to the file suffix and returns the violations."""
    suffix = Path(path_str).suffix.lower()
    lines = text.splitlines()
    found = []
    if suffix in SCRIPT_SUFFIXES:
        found += scan_dialogs(path_str, lines)
        found += scan_inline_hex(path_str, lines)
    if suffix in SCANNED_SUFFIXES:
        found += scan_transitions(path_str, lines)
        found += scan_palette(path_str, lines)
    if suffix in COPY_SUFFIXES:
        found += scan_copy(path_str, lines)
    if suffix in CSS_SUFFIXES:
        clean = strip_css_comments(text)
        found += scan_interactive_states(path_str, clean)
        found += scan_tabular_nums(path_str, clean)
    return sorted(found, key=lambda item: (item['line'], item['col'], item['rule']))


def iter_files(paths: Sequence[str]) -> Iterator[Path]:
    """Yields every scannable file, walking directories recursively in sorted order."""
    for raw in paths:
        path = Path(raw)
        if path.is_dir():
            yield from sorted(item for item in path.rglob('*')
                              if item.is_file() and item.suffix.lower() in SCANNED_SUFFIXES)
        elif path.suffix.lower() in SCANNED_SUFFIXES:
            yield path


def scan_file(path: Path) -> dict:
    """Reads one file and returns its result entry."""
    path_str = str(path)
    with open(path, 'r', encoding='utf-8', errors='replace') as handle:
        text = handle.read()
    return {'path': path_str, 'violations': scan_text(path_str, text)}


def scan_paths(paths: Sequence[str]) -> dict:
    """Scans files and directories and returns the scored report."""
    results = [scan_file(path) for path in iter_files(paths)]
    clean = sum(1 for result in results if not result['violations'])
    score = round(clean / len(results), 4) if results else 1.0
    verdict = 'PASS' if clean == len(results) else 'FAIL'
    return {'score': score, 'verdict': verdict, 'results': results}


def usage_error(target: str, message: str) -> int:
    """Prints a POSIX usage diagnostic on stderr and returns exit code 2."""
    print('%s:1:1: [ERROR] %s' % (target, message), file=sys.stderr)
    return 2


def build_parser() -> argparse.ArgumentParser:
    """Builds the command line parser."""
    parser = argparse.ArgumentParser(description='Static UI quality gate for .tsx/.jsx/.css/.html files.')
    parser.add_argument('paths', nargs='*', metavar='path', help='file or directory to scan')
    parser.add_argument('--json', action='store_true', help='print the JSON report')
    return parser


def render(report: dict, as_json: bool) -> str:
    """Renders the report as JSON or as POSIX diagnostic lines."""
    if as_json:
        return json.dumps(report, indent=2)
    lines = [format_violation(item) for result in report['results'] for item in result['violations']]
    lines.append('ui_quality_gate:1:1: [INFO] score %.4f verdict %s'
                 % (report['score'], report['verdict']))
    return '\n'.join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Parses arguments, runs the gate, prints the report and returns the exit code."""
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exc:
        return int(exc.code or 0)
    if not args.paths:
        return usage_error('ui_quality_gate', 'no paths given')
    missing = [raw for raw in args.paths if not Path(raw).exists()]
    if missing:
        return usage_error(missing[0], 'path does not exist')
    report = scan_paths(args.paths)
    print(render(report, args.json))
    return 0 if report['verdict'] == 'PASS' else 1


if __name__ == '__main__':
    sys.exit(main())
