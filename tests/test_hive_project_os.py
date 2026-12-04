"""Regression tests: a direct scripts folder of a monorepo root is Hive OS tooling, not a product subproject."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

HOOKS_DIR = Path(__file__).resolve().parents[1] / 'hooks'
if str(HOOKS_DIR) not in sys.path:
    sys.path.insert(0, str(HOOKS_DIR))

import hive_governance
import hive_project

LIVE_SCRIPTS = Path(__file__).resolve().parents[1]
MARKERS = ('INFRASTRUCTURE.yml', '.env.global')


def build_root(base, marker):
    """Creates a monorepo root holding a git-initialized scripts folder and a sibling repo; returns (root, scripts, repo)."""
    root = Path(base) / 'monorepo'
    scripts = root / 'scripts'
    repo = root / 'product_repo'
    for folder in (scripts / '.git', scripts / 'tests', repo / '.git', repo / 'scripts' / '.git'):
        folder.mkdir(parents=True)
    (root / marker).write_text('', encoding='ascii')
    return root, scripts, repo


class TestHiveOsScripts(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.holder = holder.name

    def test_sc01_scripts_is_not_a_project(self):
        """SC-01: HAPPY_PATH scripts under a monorepo root resolves to None and passes both governance gates."""
        for marker in MARKERS:
            with self.subTest(marker=marker):
                root, scripts, _ = build_root(os.path.join(self.holder, marker), marker)
                (scripts / 'tool.py').write_text('', encoding='ascii')
                self.assertTrue(hive_project.is_hive_os_scripts(str(scripts)))
                for path in (scripts, scripts / 'tool.py', scripts / 'tests', scripts / 'tests' / 'test_x.py'):
                    self.assertIsNone(hive_project.governing_project(str(path)))
                tool = str(scripts / 'tool.py')
                self.assertIsNone(hive_governance.launch_violation([str(scripts)], '', str(scripts)))
                self.assertIsNone(hive_governance.launch_violation([tool], '', tool))
                self.assertIsNone(hive_governance.commit_violation('git commit -m x', str(scripts)))

    def test_sc01_live_hive_scripts(self):
        """SC-01: the live C:/The_Hive/scripts and its tests folder resolve to None."""
        if not (LIVE_SCRIPTS / '.git').exists():
            self.fail('live C:/The_Hive/scripts is not git-initialized')
        for path in (LIVE_SCRIPTS, LIVE_SCRIPTS / 'tests', LIVE_SCRIPTS / 'hive_arbiter.py'):
            self.assertIsNone(hive_project.governing_project(str(path)))
        self.assertIsNone(hive_governance.commit_violation('git commit -m x', str(LIVE_SCRIPTS)))

    def test_sc02_sibling_repo_still_governed(self):
        """SC-02: NO_OP a sibling product repository keeps resolving to itself."""
        for marker in MARKERS:
            with self.subTest(marker=marker):
                root, _, repo = build_root(os.path.join(self.holder, marker), marker)
                self.assertEqual(hive_project.governing_project(str(repo)), str(repo))
                self.assertEqual(hive_project.governing_project(str(repo / 'file.py')), str(repo))
                self.assertIsNone(hive_project.governing_project(str(root)))
                self.assertFalse(hive_project.is_hive_os_scripts(str(repo)))
                self.assertIsNotNone(hive_governance.commit_violation('git commit -m x', str(repo)))

    def test_sc03_nested_scripts_in_product_repo(self):
        """SC-03: EDGE_CONFLICT repo/scripts (with its own .git) is not Hive OS scripts."""
        for marker in MARKERS:
            with self.subTest(marker=marker):
                _, _, repo = build_root(os.path.join(self.holder, marker), marker)
                nested = repo / 'scripts'
                self.assertFalse(hive_project.is_hive_os_scripts(str(nested)))
                self.assertEqual(hive_project.governing_project(str(nested / 'tool.py')), str(nested))
                (nested / '.git').rmdir()
                self.assertEqual(hive_project.governing_project(str(nested / 'tool.py')), str(repo))

    def test_sc04_degenerate_paths(self):
        """SC-04: FAILURE_RECOVERY empty, missing, root and case-variant paths are deterministic and never raise."""
        root, _, _ = build_root(self.holder, 'INFRASTRUCTURE.yml')
        anchor = os.path.splitdrive(self.holder)[0] + os.sep
        for path in ('', str(Path(self.holder) / 'missing' / 'x.py'), anchor, os.sep):
            with self.subTest(path=path):
                self.assertFalse(hive_project.is_hive_os_scripts(path))
                hive_project.governing_project(path)
        self.assertFalse(hive_project.is_hive_os_scripts(anchor))
        upper = str(root / 'SCRIPTS')
        self.assertTrue(hive_project.is_hive_os_scripts(upper))
        self.assertIsNone(hive_project.governing_project(str(root / 'scripts')))
        self.assertFalse(hive_project.is_hive_os_scripts(str(root / 'missing' / 'scripts')))


if __name__ == '__main__':
    unittest.main()
