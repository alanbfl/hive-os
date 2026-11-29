'''Tests for scripts/error_sanitizer.py.'''
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import error_sanitizer as es
import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent

SCRIPT = SCRIPTS_DIR / 'error_sanitizer.py'
POSIX_RE = re.compile(r'^(?P<path>.+):(?P<line>\d+):(?P<col>\d+): \[FAIL\] (?P<msg>.+)$')

PYTEST_LONG = '''============================= test session starts =============================
collected 1 item

tests/test_calc.py F                                                     [100%]

================================== FAILURES ===================================
__________________________________ test_div ___________________________________

    def test_div():
>       assert divide(4, 0) == 2

tests/test_calc.py:8:
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _

a = 4, b = 0

    def divide(a, b):
>       return helper.safe_div(a, b)

app/calc.py:12:
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _

    def safe_div(a, b):
>       return a / b
E       ZeroDivisionError: division by zero

/usr/lib/python3.11/site-packages/helper/core.py:40: ZeroDivisionError
=========================== short test summary info ===========================
FAILED tests/test_calc.py::test_div - ZeroDivisionError: division by zero
============================== 1 failed in 0.05s ==============================
'''

PYTEST_ASSERT = '''__________________________________ test_add ___________________________________

    def test_add():
>       assert add(1, 2) == 4
E       assert 3 == 4
E        +  where 3 = add(1, 2)

tests/test_math.py:5: AssertionError
'''

PYTEST_SHORT = '''_________________________________ test_add __________________________________
tests/test_math.py:5: in test_add
    assert add(1, 2) == 4
E   assert 3 == 4
E    +  where 3 = add(1, 2)
=========================== short test summary info ===========================
FAILED tests/test_math.py::test_add - assert 3 == 4
'''

PY_TRACEBACK = '''Traceback (most recent call last):
  File \x22/usr/lib/python3.11/runpy.py\x22, line 196, in _run_module_as_main
  File \x22/srv/app/main.py\x22, line 10, in <module>
    main()
  File \x22/srv/app/service.py\x22, line 22, in main
    return parse(cfg)
  File \x22/srv/venv/lib/python3.11/site-packages/yaml/__init__.py\x22, line 81, in load
    return loader.get_single_data()
KeyError: 'name'
'''

NODE_TRACE = '''TypeError: Cannot read properties of undefined (reading 'id')
    at getUserId (/home/dev/project/src/users.js:42:17)
    at Array.map (<anonymous>)
    at Object.handler (/home/dev/project/node_modules/express/lib/router/layer.js:95:5)
    at processTicksAndRejections (node:internal/process/task_queues:95:5)
'''

NODE_LIBRARY_FIRST = '''Error: connect ECONNREFUSED 127.0.0.1:5432
    at /repo/node_modules/pg/lib/client.js:132:73
    at Database.connect (/repo/src/db.ts:18:9)
    at node:internal/process/task_queues:95:5
'''

VITEST_ANSI = (
    '\x1b[31m FAIL \x1b[39m src/math.test.ts > add > adds numbers\n'
    '\x1b[31mAssertionError\x1b[39m: expected 3 to be 4 // Object.is equality\n'
    ' \x1b[36m\u276f\x1b[39m src/math.test.ts:5:17\n'
    '      3| test(\x27adds\x27, () => {\n'
)

PYTEST_PASS = '''============================= test session starts ==============================
platform win32 -- Python 3.12.1, pytest-8.3.2
collected 3 items

tests/test_math.py ...                                                   [100%]

============================== 3 passed in 0.02s ===============================
'''

VITEST_PASS = ' \u2713 src/math.test.ts (3 tests) 4ms\n Test Files  1 passed (1)\n      Tests  3 passed (3)\n'


def run_cli(text, *args):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        input=text, capture_output=True, text=True, encoding='utf-8', check=False,
    )


def test_pytest_long_traceback_strips_site_packages():
    failures = es.sanitize(PYTEST_LONG)
    assert len(failures) == 1
    failure = failures[0]
    assert (failure.file, failure.line, failure.column) == ('app/calc.py', 12, 1)
    assert failure.error == 'ZeroDivisionError: division by zero'
    assert failure.context == [
        'tests/test_calc.py:8: assert divide(4, 0) == 2',
        'app/calc.py:12: return helper.safe_div(a, b)',
    ]
    assert all('site-packages' not in line for line in failure.context)
    assert failure.to_posix() == 'app/calc.py:12:1: [FAIL] ZeroDivisionError: division by zero'


def test_pytest_assertion_prefixes_exception_name():
    failures = es.sanitize(PYTEST_ASSERT)
    assert [f.to_posix() for f in failures] == [
        'tests/test_math.py:5:1: [FAIL] AssertionError: assert 3 == 4'
    ]


def test_pytest_short_traceback_uses_e_lines():
    failures = es.sanitize(PYTEST_SHORT)
    assert len(failures) == 1
    assert (failures[0].file, failures[0].line, failures[0].error) == (
        'tests/test_math.py', 5, 'assert 3 == 4')
    assert failures[0].context == ['tests/test_math.py:5 in test_add: assert add(1, 2) == 4']


def test_pytest_summary_only_output():
    failures = es.sanitize('FAILED tests/test_x.py::test_a - assert 0\n1 failed in 0.01s\n')
    assert [f.to_posix() for f in failures] == ['tests/test_x.py:1:1: [FAIL] assert 0']


def test_python_traceback_filters_library_frames():
    failures = es.sanitize(PY_TRACEBACK)
    assert len(failures) == 1
    failure = failures[0]
    assert (failure.file, failure.line, failure.column) == ('/srv/app/service.py', 22, 1)
    assert failure.error == 'KeyError: \x27name\x27'
    assert failure.context == [
        '/srv/app/main.py:10 in <module>: main()',
        '/srv/app/service.py:22 in main: return parse(cfg)',
    ]


def test_multiple_tracebacks_report_each_failure():
    failures = es.sanitize(PY_TRACEBACK + PYTEST_ASSERT)
    assert [(f.file, f.line) for f in failures] == [('/srv/app/service.py', 22), ('tests/test_math.py', 5)]


def test_node_stack_strips_node_modules():
    failures = es.sanitize(NODE_TRACE)
    assert len(failures) == 1
    failure = failures[0]
    assert (failure.file, failure.line, failure.column) == ('/home/dev/project/src/users.js', 42, 17)
    assert failure.error == 'TypeError: Cannot read properties of undefined (reading \x27id\x27)'
    assert failure.context == ['/home/dev/project/src/users.js:42:17 in getUserId']


def test_node_stack_skips_leading_library_frame():
    failures = es.sanitize(NODE_LIBRARY_FIRST)
    assert [f.to_posix() for f in failures] == [
        '/repo/src/db.ts:18:9: [FAIL] Error: connect ECONNREFUSED 127.0.0.1:5432'
    ]


def test_vitest_output_with_ansi_codes():
    failures = es.sanitize(VITEST_ANSI)
    assert [f.to_posix() for f in failures] == [
        'src/math.test.ts:5:17: [FAIL] AssertionError: expected 3 to be 4 // Object.is equality'
    ]


@pytest.mark.parametrize('path, external', [
    ('/srv/venv/lib/python3.11/site-packages/requests/api.py', True),
    ('C:\\Python312\\Lib\\site-packages\\_pytest\\python.py', True),
    ('C:\\Python312\\Lib\\json\\decoder.py', True),
    ('/usr/lib/python3.11/unittest/case.py', True),
    ('/repo/node_modules/vitest/dist/runner.js', True),
    ('node:internal/process/task_queues', True),
    ('<frozen runpy>', True),
    ('/srv/app/service.py', False),
    ('tests/test_calc.py', False),
    ('file:///C:/repo/src/app.ts', False),
])
def test_is_external_classification(path, external):
    assert es.is_external(path) is external


def test_posix_format_cli():
    result = run_cli(PYTEST_LONG)
    assert result.returncode == 1
    lines = result.stdout.splitlines()
    assert len(lines) == 1
    match = POSIX_RE.match(lines[0])
    assert match is not None
    assert (match['path'], match['line'], match['col']) == ('app/calc.py', '12', '1')
    assert match['msg'] == 'ZeroDivisionError: division by zero'


def test_posix_column_defaults_to_one_and_uses_js_column():
    py_line = es.format_posix(es.sanitize(PY_TRACEBACK))
    js_line = es.format_posix(es.sanitize(NODE_TRACE))
    assert POSIX_RE.match(py_line)['col'] == '1'
    assert POSIX_RE.match(js_line)['col'] == '17'


def test_posix_output_is_ascii():
    output = es.format_posix([es.Failure('src/a.ts', 3, 1, 'expected \u2713')])
    assert output.isascii()


def test_json_format_cli():
    result = run_cli(NODE_TRACE, '--json')
    assert result.returncode == 1
    payload = json.loads(result.stdout)
    assert payload['status'] == 'FAIL'
    assert payload['file'] == '/home/dev/project/src/users.js'
    assert payload['line'] == 42
    assert payload['column'] == 17
    assert payload['error'].startswith('TypeError: Cannot read properties')
    assert isinstance(payload['context'], list) and payload['context']
    assert len(payload['failures']) == 1
    assert payload['failures'][0]['status'] == 'FAIL'


def test_file_path_argument(tmp_path):
    log = tmp_path / 'pytest.log'
    log.write_text(PYTEST_SHORT, encoding='utf-8')
    result = run_cli('', str(log))
    assert result.returncode == 1
    assert result.stdout.strip() == 'tests/test_math.py:5:1: [FAIL] assert 3 == 4'


@pytest.mark.parametrize('text', [PYTEST_PASS, VITEST_PASS, ''])
def test_clean_pass_exits_zero(text):
    assert es.sanitize(text) == []
    result = run_cli(text)
    assert result.returncode == 0
    assert result.stdout == ''


def test_clean_pass_json():
    result = run_cli(PYTEST_PASS, '--json')
    assert result.returncode == 0
    assert json.loads(result.stdout) == {'status': 'PASS', 'failures': []}


def test_missing_file_exits_two(tmp_path):
    result = run_cli('', str(tmp_path / 'absent.log'))
    assert result.returncode == 2
    assert 'cannot read' in result.stderr
