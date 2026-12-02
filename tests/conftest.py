'''Pytest bootstrap: put the Hive script directories on sys.path and isolate telemetry.

Test modules import the Hive scripts, the L1 launcher, the global AST
auditor, and the hive enforcer by module name; this file makes those
directories importable before collection. The autouse fixture points
HIVE_TELEMETRY_DB at a per-test path so no test, and no subprocess a
test spawns, writes rows to the production hive_telemetry.db.
'''
import sys
from pathlib import Path

import pytest

TELEMETRY_ENV = 'HIVE_TELEMETRY_DB'
QUOTA_ENV = 'HIVE_QUOTA_FILE'

SKILLS_DIR = Path.home() / '.gemini' / 'config' / 'skills'
IMPORT_DIRS = (
    Path(__file__).resolve().parent.parent,
    SKILLS_DIR / 'l1-order-compiler' / 'scripts',
    SKILLS_DIR / 'ast-quality-auditor' / 'scripts',
    Path.home() / '.gemini' / 'antigravity',
    Path(__file__).resolve().parent.parent / 'hooks',
)


def add_import_dirs(dirs: tuple[Path, ...]) -> list[str]:
    '''Insert each directory at the front of sys.path unless already present.

    Returns the directory strings that were newly inserted.
    '''
    added = []
    for directory in dirs:
        entry = str(directory)
        if entry not in sys.path:
            sys.path.insert(0, entry)
            added.append(entry)
    return added


add_import_dirs(IMPORT_DIRS)


@pytest.fixture(autouse=True)
def isolated_telemetry_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    '''Route every telemetry and quota write of the test to isolated paths inside tmp_path.'''
    path = tmp_path / '.isolated_telemetry' / 'hive_telemetry.db'
    monkeypatch.setenv(TELEMETRY_ENV, str(path))
    monkeypatch.setenv(QUOTA_ENV, str(tmp_path / '.isolated_telemetry' / 'claude_quota.json'))
    return path
