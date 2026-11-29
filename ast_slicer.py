'''Context compression: slice Python and TypeScript sources into structural stubs.

Python sources become .pyi-style stubs: imports, module and class docstrings,
class hierarchies, decorators, signatures, annotations and assignments are
kept, and every function body is reduced to its docstring plus an Ellipsis.
TypeScript and JavaScript sources become declaration-style stubs: imports,
interfaces, types, enums and exports are kept, and every function and method
body is replaced with an empty stub block.

Usage:
    python ast_slicer.py slice <file> [--out <output_file>] [--format py|ts|auto]
    python ast_slicer.py stats <source_file> <sliced_file>
'''
from __future__ import annotations

import argparse
import ast
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple, Union

FORMAT_CHOICES = ('py', 'ts', 'auto')
FORMAT_SUFFIXES = {
    '.py': 'py', '.pyi': 'py',
    '.ts': 'ts', '.tsx': 'ts', '.mts': 'ts', '.cts': 'ts',
    '.js': 'ts', '.jsx': 'ts', '.mjs': 'ts', '.cjs': 'ts',
}
FUNCTION_NODES = (ast.FunctionDef, ast.AsyncFunctionDef)
OPTIONAL_NODES = tuple(getattr(ast, name) for name in ('TypeAlias',) if hasattr(ast, name))
CLASS_KEEP = (ast.Assign, ast.AnnAssign, ast.ClassDef) + FUNCTION_NODES
MODULE_KEEP = (ast.Import, ast.ImportFrom) + CLASS_KEEP + OPTIONAL_NODES

TS_STUB = '{ /* stub */ }'
TS_MASK_RE = re.compile(
    r'//.*$|/\*.*?(?:\*/|$)|\x27(?:\\.|[^\x27\\])*\x27|\x22(?:\\.|[^\x22\\])*\x22|`(?:\\.|[^`\\])*`')
TS_IMPORT_RE = re.compile(r'^\s*(?:import\b|export\s+(?:type\s*)?(?:\*|\{))')
TS_DECL_RE = re.compile(
    r'^\s*(?:export\s+)?(?:default\s+)?(?:declare\s+)?'
    r'(?:interface|type|enum|const\s+enum|namespace|module)\b')
TS_CLASS_RE = re.compile(r'^\s*(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:abstract\s+)?class\b')
TS_FUNC_RE = re.compile(r'^\s*(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:async\s+)?function\b')
TS_ARROW_RE = re.compile(
    r'^\s*(?:export\s+)?(?:const|let|var)\s+[\w$]+[^=]*=\s*(?:async\s+)?(?:\(|[\w$]+\s*=>|function\b)')
TS_EXPORT_RE = re.compile(r'^\s*export\b')
TS_METHOD_RE = re.compile(
    r'^\s*(?:(?:public|private|protected|static|readonly|async|abstract|override|declare|get|set)\s+)*'
    r'\*?\s*[#\w$]+\??\s*(?:<[^>]*>)?\s*\(')
TS_ARROW_MEMBER_RE = re.compile(r'=\s*(?:async\s+)?(?:\([^)]*\)|[\w$]+)\s*(?::[^=]+)?=>')
TS_CONTINUE_END = ('=', '|', '&', ',', '(', '[', '{', '<', ':', '?', '+', '=>')
TS_CONTINUE_START = ('|', '&', '.', '?', ':', '=>', '{')
TS_OPENERS = '([{'
TS_CLOSERS = ')]}'

Stats = Dict[str, Union[int, float]]


class SlicerError(ValueError):
    '''Raised when a source cannot be sliced; carries a 1-based line and column.'''

    def __init__(self, message: str, line: int = 1, column: int = 1) -> None:
        super().__init__(message)
        self.line = line
        self.column = column


def _ellipsis() -> ast.Expr:
    return ast.Expr(value=ast.Constant(value=Ellipsis))


def _docstring_node(body: Sequence[ast.stmt]) -> Optional[ast.stmt]:
    if body and isinstance(body[0], ast.Expr):
        value = body[0].value
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            return body[0]
    return None


class StubTransformer(ast.NodeTransformer):
    '''Rewrites a module tree into its structural stub.'''

    def visit_Module(self, node: ast.Module) -> ast.Module:
        node.body = self._slice_body(node.body, MODULE_KEEP)
        return node

    def visit_ClassDef(self, node: ast.ClassDef) -> ast.ClassDef:
        doc = _docstring_node(node.body)
        body = self._slice_body(node.body, CLASS_KEEP)
        if len(body) == (0 if doc is None else 1):
            body.append(_ellipsis())
        node.body = body
        return node

    def visit_FunctionDef(self, node: ast.AST) -> ast.AST:
        doc = _docstring_node(node.body)
        node.body = ([] if doc is None else [doc]) + [_ellipsis()]
        return node

    visit_AsyncFunctionDef = visit_FunctionDef

    def _slice_body(self, body: Sequence[ast.stmt], keep: tuple) -> List[ast.stmt]:
        doc = _docstring_node(body)
        sliced = [] if doc is None else [doc]
        for stmt in body:
            if stmt is not doc and isinstance(stmt, keep):
                sliced.append(self.visit(stmt))
        return sliced


def slice_python(source: str) -> str:
    '''Returns the .pyi-style stub of a Python source; the result always parses.'''
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise SlicerError('invalid Python source: ' + str(exc.msg), exc.lineno or 1, exc.offset or 1)
    tree = ast.fix_missing_locations(StubTransformer().visit(tree))
    sliced = ast.unparse(tree)
    sliced = sliced + '\n' if sliced else ''
    try:
        ast.parse(sliced)
    except SyntaxError as exc:
        raise SlicerError('sliced output failed to parse: ' + str(exc.msg), exc.lineno or 1, exc.offset or 1)
    return sliced


def _mask(line: str) -> str:
    '''Blanks strings and comments while keeping column positions.'''
    return TS_MASK_RE.sub(lambda match: ' ' * len(match.group(0)), line)


def _ts_ends(masked: str, lines: Sequence[str], idx: int) -> bool:
    following = lines[idx].strip() if idx < len(lines) else ''
    return not masked.strip().endswith(TS_CONTINUE_END) and not following.startswith(TS_CONTINUE_START)


def _ts_collect(lines: Sequence[str], start: int) -> Tuple[List[str], int]:
    '''Returns one complete statement verbatim and the index after it.'''
    depth = 0
    idx = start
    while idx < len(lines):
        masked = _mask(lines[idx])
        depth += sum(masked.count(char) for char in TS_OPENERS)
        depth -= sum(masked.count(char) for char in TS_CLOSERS)
        idx += 1
        if depth <= 0 and _ts_ends(masked, lines, idx):
            break
    return list(lines[start:idx]), idx


def _ts_comment(lines: Sequence[str], start: int) -> Tuple[List[str], int]:
    idx = start
    while idx < len(lines) and '*/' not in lines[idx]:
        idx += 1
    end = min(idx + 1, len(lines))
    return list(lines[start:end]), end


def _ts_skip_body(lines: Sequence[str], idx: int, col: int) -> int:
    '''Returns the index after the line that closes the brace opened at idx, col.'''
    depth = 0
    masked = _mask(lines[idx])[col:]
    while True:
        for char in masked:
            if char == '{':
                depth += 1
            elif char == '}':
                depth -= 1
                if depth == 0:
                    return idx + 1
        idx += 1
        if idx >= len(lines):
            return idx
        masked = _mask(lines[idx])


def _ts_callable(lines: Sequence[str], start: int) -> Tuple[List[str], int]:
    '''Keeps a function or method signature and replaces its body with a stub.'''
    parens = 0
    idx = start
    while idx < len(lines):
        raw = lines[idx]
        masked = _mask(raw)
        for col, char in enumerate(masked):
            if char in '([':
                parens += 1
            elif char in ')]':
                parens -= 1
            elif parens == 0 and char == ';':
                return list(lines[start:idx + 1]), idx + 1
            elif parens == 0 and char == '{':
                head = list(lines[start:idx]) + [raw[:col].rstrip() + ' ' + TS_STUB]
                return head, _ts_skip_body(lines, idx, col)
        idx += 1
        if parens <= 0 and _ts_ends(masked, lines, idx):
            break
    return list(lines[start:idx]), idx


def _ts_members(lines: Sequence[str], start: int) -> Tuple[List[str], int]:
    out: List[str] = []
    idx = start
    while idx < len(lines):
        raw = lines[idx]
        stripped = raw.strip()
        if stripped.startswith('}'):
            out.append(raw)
            return out, idx + 1
        if not stripped or stripped.startswith('//'):
            idx += 1
            continue
        if stripped.startswith('/*'):
            block, idx = _ts_comment(lines, idx)
        elif TS_METHOD_RE.match(raw) or TS_ARROW_MEMBER_RE.search(raw):
            block, idx = _ts_callable(lines, idx)
        else:
            block, idx = _ts_collect(lines, idx)
        out.extend(block)
    return out, idx


def _ts_class(lines: Sequence[str], start: int) -> Tuple[List[str], int]:
    idx = start
    while idx < len(lines):
        col = _mask(lines[idx]).find('{')
        if col >= 0:
            break
        idx += 1
    if idx >= len(lines):
        return list(lines[start:]), len(lines)
    raw = lines[idx]
    if '}' in _mask(raw)[col + 1:]:
        return list(lines[start:idx + 1]), idx + 1
    body, end = _ts_members(lines, idx + 1)
    return list(lines[start:idx]) + [raw[:col + 1]] + body, end


def slice_typescript(source: str) -> str:
    '''Returns the declaration-style stub of a TypeScript or JavaScript source.'''
    lines = source.splitlines()
    out: List[str] = []
    idx = 0
    while idx < len(lines):
        raw = lines[idx]
        stripped = raw.strip()
        if not stripped or stripped.startswith('//'):
            idx += 1
            continue
        if stripped.startswith('/*'):
            block, idx = _ts_comment(lines, idx)
        elif TS_IMPORT_RE.match(raw) or TS_DECL_RE.match(raw):
            block, idx = _ts_collect(lines, idx)
        elif TS_CLASS_RE.match(raw):
            block, idx = _ts_class(lines, idx)
        elif TS_FUNC_RE.match(raw) or TS_ARROW_RE.match(raw):
            block, idx = _ts_callable(lines, idx)
        elif TS_EXPORT_RE.match(raw):
            block, idx = _ts_collect(lines, idx)
        else:
            idx = _ts_collect(lines, idx)[1]
            continue
        out.extend(block)
    return '\n'.join(out) + '\n' if out else ''


def detect_format(path: Union[str, Path]) -> str:
    '''Maps a file suffix to py or ts.'''
    suffix = Path(path).suffix.lower()
    if suffix not in FORMAT_SUFFIXES:
        raise SlicerError('unsupported file suffix: ' + (suffix or '<none>'))
    return FORMAT_SUFFIXES[suffix]


def slice_text(text: str, fmt: str) -> str:
    '''Slices text in the given format, py or ts.'''
    if fmt == 'py':
        return slice_python(text)
    if fmt == 'ts':
        return slice_typescript(text)
    raise SlicerError('unsupported format: ' + fmt)


def slice_file(path: Union[str, Path], fmt: str = 'auto') -> str:
    '''Reads and slices a source file; auto resolves the format from the suffix.'''
    resolved = detect_format(path) if fmt == 'auto' else fmt
    return slice_text(Path(path).read_text(encoding='utf-8-sig'), resolved)


def calculate_stats(original_text: str, sliced_text: str) -> Stats:
    '''Returns original_lines, sliced_lines and reduction_pct rounded to two decimals.'''
    original = len(original_text.splitlines())
    sliced = len(sliced_text.splitlines())
    reduction = round((1.0 - sliced / original) * 100.0, 2) if original else 0.0
    return {'original_lines': original, 'sliced_lines': sliced, 'reduction_pct': reduction}


def format_stats(stats: Stats) -> str:
    '''Renders stats as a single key=value line.'''
    return 'original_lines=%d sliced_lines=%d reduction_pct=%.2f' % (
        stats['original_lines'], stats['sliced_lines'], stats['reduction_pct'])


def diagnostic(path: str, line: int, column: int, severity: str, message: str) -> str:
    '''Formats a POSIX diagnostic line.'''
    return '%s:%d:%d: [%s] %s' % (path, line, column, severity, message)


def build_parser() -> argparse.ArgumentParser:
    '''Builds the slice and stats command line parser.'''
    parser = argparse.ArgumentParser(prog='ast_slicer.py', description='Slice sources into structural stubs.')
    commands = parser.add_subparsers(dest='command', required=True)
    slicer = commands.add_parser('slice', help='write the structural stub of a source file')
    slicer.add_argument('file')
    slicer.add_argument('--out', default=None)
    slicer.add_argument('--format', choices=FORMAT_CHOICES, default='auto')
    stats = commands.add_parser('stats', help='compare a source file with its sliced stub')
    stats.add_argument('source_file')
    stats.add_argument('sliced_file')
    return parser


def run_slice(args: argparse.Namespace) -> int:
    try:
        original = Path(args.file).read_text(encoding='utf-8-sig')
        fmt = detect_format(args.file) if args.format == 'auto' else args.format
        sliced = slice_text(original, fmt)
    except SlicerError as exc:
        sys.stderr.write(diagnostic(args.file, exc.line, exc.column, 'ERROR', str(exc)) + '\n')
        return 1
    except (OSError, UnicodeDecodeError) as exc:
        sys.stderr.write(diagnostic(args.file, 1, 1, 'ERROR', type(exc).__name__ + ': ' + str(exc)) + '\n')
        return 1
    if args.out is None:
        sys.stdout.write(sliced)
        return 0
    with open(args.out, 'w', encoding='utf-8', newline='\n') as handle:
        handle.write(sliced)
    sys.stderr.write('SLICED: ' + args.file + ' -> ' + args.out + ' '
                     + format_stats(calculate_stats(original, sliced)) + '\n')
    return 0


def run_stats(args: argparse.Namespace) -> int:
    texts = []
    for path in (args.source_file, args.sliced_file):
        try:
            texts.append(Path(path).read_text(encoding='utf-8-sig'))
        except (OSError, UnicodeDecodeError) as exc:
            sys.stderr.write(diagnostic(path, 1, 1, 'ERROR', type(exc).__name__ + ': ' + str(exc)) + '\n')
            return 1
    sys.stdout.write(format_stats(calculate_stats(texts[0], texts[1])) + '\n')
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    '''CLI entry point; returns the process exit code.'''
    args = build_parser().parse_args(argv)
    if args.command == 'slice':
        return run_slice(args)
    return run_stats(args)


if __name__ == '__main__':
    sys.exit(main())
