'''Tests for scripts/ast_slicer.py and the l1_launcher lessons injection.'''
from __future__ import annotations

import ast
import importlib
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import ast_slicer
import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent

SLICER = SCRIPTS_DIR / 'ast_slicer.py'
LAUNCHER_DIR = Path(os.environ.get(
    'HIVE_L1_LAUNCHER_DIR',
    str(Path.home() / '.gemini' / 'config' / 'skills' / 'l1-order-compiler' / 'scripts')))
STRAY = LAUNCHER_DIR / 'ast_slicer.py'
LESSONS_BLOCK = '<lessons>\n- [HIVE:TEST] keep orders sliced\n</lessons>'

PY_CLASS = textwrap.dedent('''\
    """Geometry module."""
    import math
    from typing import List

    @dataclass(frozen=True)
    class Point(Base, metaclass=Meta):
        """A point."""
        x: int
        y: int = 0
        LABEL = 'pt'
        print('side effect')

        def norm(self) -> float:
            return math.hypot(self.x, self.y)

        @property
        def label(self) -> str:
            """Label text."""
            text = self.LABEL.upper()
            return text

        class Inner:
            def go(self):
                return 1

    class Empty:
        print('only statements')

    if __name__ == '__main__':
        print(Point(1, 2).norm())
    ''')

TS_SOURCE = textwrap.dedent('''\
    import { Foo } from './foo';
    import type { Bar } from './bar';

    export interface Shape {
      area(): number;
      name: string;
    }

    export type Id = string | number;

    export enum Color {
      Red,
      Green,
    }

    export function compute(a: number, b: number): number {
      const total = a + b;
      return total * 2;
    }

    export const double = (x: number): number => {
      return x * 2;
    };

    export class Circle implements Shape {
      name: string = 'circle';
      constructor(private radius: number) {
        this.radius = radius;
      }
      area(): number {
        return Math.PI * this.radius ** 2;
      }
      async load(url: string): Promise<void> {
        await fetch(url);
      }
    }

    const internal = 42;
    console.log(internal);
    ''')


def body_is_ellipsis(stmt):
    return isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and stmt.value.value is Ellipsis


def test_slice_python_function_simple():
    source = 'def add(a: int, b: int = 1) -> int:\n    total = a + b\n    return total\n'
    sliced = ast_slicer.slice_python(source)
    func = ast.parse(sliced).body[0]
    assert sliced.startswith('def add(a: int, b: int=1) -> int:')
    assert len(func.body) == 1 and body_is_ellipsis(func.body[0])
    assert 'return total' not in sliced


def test_slice_python_function_with_docstring():
    source = 'def add(a, b):\n    """Add numbers."""\n    total = a + b\n    return total\n'
    func = ast.parse(ast_slicer.slice_python(source)).body[0]
    assert ast.get_docstring(func) == 'Add numbers.'
    assert len(func.body) == 2 and body_is_ellipsis(func.body[1])


def test_slice_python_async_function():
    source = '@retry(3)\nasync def fetch(url: str) -> bytes:\n    data = await get(url)\n    return data\n'
    sliced = ast_slicer.slice_python(source)
    func = ast.parse(sliced).body[0]
    assert isinstance(func, ast.AsyncFunctionDef)
    assert 'async def fetch(url: str) -> bytes:' in sliced
    assert '@retry(3)' in sliced
    assert len(func.body) == 1 and body_is_ellipsis(func.body[0])


def test_slice_python_class():
    sliced = ast_slicer.slice_python(PY_CLASS)
    tree = ast.parse(sliced)
    assert ast.get_docstring(tree) == 'Geometry module.'
    assert [type(node).__name__ for node in tree.body[1:3]] == ['Import', 'ImportFrom']
    point = tree.body[3]
    assert 'class Point(Base, metaclass=Meta):' in sliced
    assert '@dataclass(frozen=True)' in sliced
    assert ast.get_docstring(point) == 'A point.'
    assert 'x: int' in sliced and 'y: int = 0' in sliced and "LABEL = 'pt'" in sliced
    methods = {node.name: node for node in point.body if isinstance(node, ast.FunctionDef)}
    assert set(methods) == {'norm', 'label'}
    assert body_is_ellipsis(methods['norm'].body[0])
    assert ast.get_docstring(methods['label']) == 'Label text.'
    assert body_is_ellipsis(methods['label'].body[1])
    inner = [node for node in point.body if isinstance(node, ast.ClassDef)][0]
    assert body_is_ellipsis(inner.body[0].body[0])
    empty = tree.body[4]
    assert empty.name == 'Empty' and len(empty.body) == 1 and body_is_ellipsis(empty.body[0])
    for fragment in ('side effect', 'math.hypot', 'upper()', 'return 1', '__main__', 'only statements'):
        assert fragment not in sliced


@pytest.mark.parametrize('path', sorted(SCRIPTS_DIR.glob('*.py')), ids=lambda path: path.name)
def test_sliced_python_valid_ast(path):
    original = path.read_text(encoding='utf-8-sig')
    sliced = ast_slicer.slice_file(path)
    ast.parse(sliced)
    assert ast_slicer.calculate_stats(original, sliced)['sliced_lines'] <= len(original.splitlines())


def test_slice_python_invalid_source_raises():
    with pytest.raises(ast_slicer.SlicerError) as info:
        ast_slicer.slice_python('def broken(:\n    return 1\n')
    assert info.value.line == 1


def test_slice_typescript_interface_and_function():
    sliced = ast_slicer.slice_typescript(TS_SOURCE)
    lines = sliced.splitlines()
    for kept in ("import { Foo } from './foo';", "import type { Bar } from './bar';",
                 'export interface Shape {', '  area(): number;', '  name: string;',
                 'export type Id = string | number;', 'export enum Color {', '  Red,',
                 'export function compute(a: number, b: number): number { /* stub */ }',
                 'export const double = (x: number): number => { /* stub */ }',
                 'export class Circle implements Shape {', "  name: string = 'circle';",
                 '  constructor(private radius: number) { /* stub */ }',
                 '  area(): number { /* stub */ }',
                 '  async load(url: string): Promise<void> { /* stub */ }'):
        assert kept in lines
    for dropped in ('return total', 'Math.PI', 'await fetch', 'internal', 'console.log', 'this.radius ='):
        assert dropped not in sliced
    assert len(lines) < len(TS_SOURCE.splitlines())


def test_slice_javascript_single_line_function():
    sliced = ast_slicer.slice_typescript('function hello(name) { return name; }\nhello(1);\n')
    assert sliced == 'function hello(name) { /* stub */ }\n'


@pytest.mark.parametrize('suffix,expected', sorted(ast_slicer.FORMAT_SUFFIXES.items()))
def test_detect_format_every_suffix(suffix, expected):
    assert ast_slicer.detect_format('module' + suffix) == expected


def test_detect_format_unknown_suffix_raises():
    with pytest.raises(ast_slicer.SlicerError):
        ast_slicer.detect_format('notes.txt')


def test_calculate_stats():
    stats = ast_slicer.calculate_stats('a\n' * 10, 'b\n' * 4)
    assert stats == {'original_lines': 10, 'sliced_lines': 4, 'reduction_pct': 60.0}
    assert ast_slicer.calculate_stats('', '')['reduction_pct'] == 0.0
    assert ast_slicer.calculate_stats('a\nb\nc\n', 'a\n')['reduction_pct'] == 66.67
    assert ast_slicer.format_stats(stats) == 'original_lines=10 sliced_lines=4 reduction_pct=60.00'


def run_cli(*args):
    return subprocess.run([sys.executable, str(SLICER)] + [str(arg) for arg in args],
                          capture_output=True, text=True)


@pytest.mark.parametrize('fmt,name,source', [
    ('py', 'geo.py', PY_CLASS),
    ('ts', 'shape.ts', TS_SOURCE),
    ('auto', 'geo.py', PY_CLASS),
    ('auto', 'shape.ts', TS_SOURCE),
])
def test_cli_slice(tmp_path, fmt, name, source):
    src = tmp_path / name
    src.write_text(source, encoding='utf-8')
    out = tmp_path / ('stub_' + name)
    result = run_cli('slice', src, '--out', out, '--format', fmt)
    assert result.returncode == 0, result.stderr
    expected = ast_slicer.slice_file(src)
    assert out.read_bytes() == expected.encode('utf-8')
    assert 'SLICED: ' in result.stderr and 'reduction_pct=' in result.stderr


def test_cli_slice_stdout_and_stats(tmp_path):
    src = tmp_path / 'geo.py'
    src.write_text(PY_CLASS, encoding='utf-8')
    result = run_cli('slice', src)
    assert result.returncode == 0
    assert result.stdout == ast_slicer.slice_python(PY_CLASS)
    stub = tmp_path / 'geo.pyi'
    stub.write_text(result.stdout, encoding='utf-8')
    stats = run_cli('stats', src, stub)
    expected = ast_slicer.calculate_stats(PY_CLASS, result.stdout)
    assert stats.returncode == 0
    assert stats.stdout.strip() == ast_slicer.format_stats(expected)


def test_cli_slice_reports_posix_diagnostic(tmp_path):
    src = tmp_path / 'broken.py'
    src.write_text('x = (\n', encoding='utf-8')
    result = run_cli('slice', src)
    assert result.returncode == 1
    assert result.stderr.startswith(str(src) + ':')
    assert ': [ERROR] invalid Python source' in result.stderr


def test_ast_slicer_file_invariants():
    '''SC-01: the single canonical ast_slicer.py is ASCII LF under 500 lines with no skill duplicate.'''
    assert not STRAY.exists()
    raw = SLICER.read_bytes()
    assert len(raw.splitlines()) < 500
    assert all(byte < 0x80 for byte in raw)
    assert b'\r\n' not in raw


@pytest.fixture
def launcher():
    if not (LAUNCHER_DIR / 'l1_launcher.py').is_file():
        pytest.skip('l1_launcher.py not present at ' + str(LAUNCHER_DIR))
    sys.path.insert(0, str(LAUNCHER_DIR))
    return importlib.import_module('l1_launcher')


class FakeLessons:
    def __init__(self, lessons=('keep orders sliced',), error=None):
        self.lessons = list(lessons)
        self.error = error
        self.calls = []

    def query_lessons(self, limit=5):
        self.calls.append(('query', limit))
        if self.error is not None:
            raise self.error
        return self.lessons

    def format_lessons(self, lessons, fmt='order'):
        self.calls.append(('format', fmt))
        return LESSONS_BLOCK


def write_orders(tmp_path, text):
    orders = tmp_path / 'l1_orders.txt'
    orders.write_text(text, encoding='utf-8')
    return orders


def test_lessons_injected_before_task(launcher, tmp_path, capsys):
    text = '<context>\nTask: demo\n</context>\n<task>\nEXECUTE\n</task>\n'
    orders = write_orders(tmp_path, text)
    manager = FakeLessons()
    enriched = launcher.enrich_orders(str(orders), text, manager)
    assert enriched == '<context>\nTask: demo\n</context>\n' + LESSONS_BLOCK + '\n<task>\nEXECUTE\n</task>\n'
    assert orders.read_text(encoding='utf-8') == enriched
    assert manager.calls == [('query', 5), ('format', 'order')]
    assert 'LESSONS INJECTED: Added operational lessons block to ' + str(orders) in capsys.readouterr().err


def test_lessons_injected_after_context_without_task(launcher, tmp_path):
    text = '<context>\nTask: demo\n</context>\nEXECUTE\n'
    orders = write_orders(tmp_path, text)
    enriched = launcher.enrich_orders(str(orders), text, FakeLessons())
    assert enriched == '<context>\nTask: demo\n</context>\n' + LESSONS_BLOCK + '\nEXECUTE\n'
    assert orders.read_text(encoding='utf-8') == enriched


@pytest.mark.parametrize('case', ['present', 'no_anchor', 'missing', 'failing', 'empty'])
def test_lessons_injection_skips(launcher, tmp_path, capsys, case):
    text = {'present': '<lessons>\nold\n</lessons>\n<task>\nX\n</task>\n',
            'no_anchor': 'plain order without anchors\n'}.get(case, '<task>\nX\n</task>\n')
    manager = {'missing': None, 'failing': FakeLessons(error=RuntimeError('ledger down')),
               'empty': FakeLessons(lessons=())}.get(case, FakeLessons())
    orders = write_orders(tmp_path, text)
    assert launcher.enrich_orders(str(orders), text, manager) == text
    assert orders.read_text(encoding='utf-8') == text
    err = capsys.readouterr().err
    assert 'LESSONS INJECTED' not in err
    if case == 'present':
        assert manager.calls == []
    if case in ('no_anchor', 'missing', 'failing'):
        assert 'WARNING: ' in err


def test_load_script_module_finds_lessons_manager(launcher, tmp_path):
    module = launcher.load_script_module('lessons_manager', (str(tmp_path), str(SCRIPTS_DIR)))
    assert callable(module.query_lessons) and callable(module.format_lessons)
    assert launcher.load_script_module('lessons_manager', (str(tmp_path),)) is None


def test_main_uses_enriched_orders(launcher, tmp_path, monkeypatch):
    fake_dir = tmp_path / 'fake_scripts'
    fake_dir.mkdir()
    (fake_dir / 'lessons_manager.py').write_text(textwrap.dedent('''\
        def query_lessons(scope=None, limit=5, root=None):
            return ['keep orders sliced'][:limit]


        def format_lessons(lessons, fmt='order'):
            return '<lessons>\\n- [HIVE:TEST] ' + lessons[0] + '\\n</lessons>'
        '''), encoding='ascii')
    workspace = tmp_path / 'ws'
    (workspace / '.scratchpad').mkdir(parents=True)
    orders = workspace / '.scratchpad' / 'l1_orders.txt'
    orders.write_text('<context>\nTask: injected\n</context>\n<task>\nX\n</task>\n', encoding='utf-8')
    recorded = []
    monkeypatch.setenv('HIVE_SCRIPTS_DIR', str(fake_dir))
    monkeypatch.setattr(launcher, 'record_telemetry', lambda *args: recorded.append(args))
    saved = sys.modules.get('lessons_manager')
    try:
        code = launcher.main(['l1_launcher.py', str(workspace)])
    finally:
        if saved is None:
            sys.modules.pop('lessons_manager', None)
        else:
            sys.modules['lessons_manager'] = saved
    assert code == launcher.SANDWICH_EXIT_CODE
    assert LESSONS_BLOCK + '\n<task>' in orders.read_text(encoding='utf-8')
    assert LESSONS_BLOCK in recorded[0][1]
