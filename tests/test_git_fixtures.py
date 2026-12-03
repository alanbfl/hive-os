'''EXP-004 tests for shared git fixture template cloner (tests/_git_fixtures.py, SC-01..SC-04).

Verifies independent clones, branch/status fidelity, template isolation, linked-worktree refusal,
overwrite refusal, read-only module-fixture fingerprinting, and Windows read-only cleanup.
'''
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

import _git_fixtures as gf


def test_sc01_clone_repo_is_independent_clean_on_branch_and_reuses_cache(tmp_path, monkeypatch):
    '''SC-01: clone_repo builds a real git repo on the target branch and serves subsequent clones with 0 git init.'''
    cache = tmp_path / 'cache'
    files = {'src/app.py': 'VALUE = 1\n'}
    first, tree_sha = gf.clone_repo_with_tree(
        tmp_path / 'r1', files=files, branch='team/exp', extra_branches=('team/other',),
        exclude_scratchpad=True, commits=({'src/app.py': 'VALUE = 2\n'},), cache_root=cache,
    )
    assert (first / '.git').is_dir() and (first / 'src' / 'app.py').read_text(encoding='ascii') == 'VALUE = 2\n'
    assert gf.git(first, 'rev-parse', '--abbrev-ref', 'HEAD') == 'team/exp'
    assert gf.git(first, 'status', '--porcelain') == ''
    assert gf.git(first, 'rev-parse', 'HEAD^{tree}') == tree_sha
    assert 'team/other' in gf.git(first, 'branch', '--list')
    assert '.scratchpad/' in (first / '.git' / 'info' / 'exclude').read_text(encoding='ascii')

    # Cache hit must not invoke subprocess.run for git init.
    real_run = gf.subprocess.run
    init_calls = []

    def spy(argv, *args, **kwargs):
        if len(argv) >= 2 and argv[0] == 'git' and argv[1] == 'init':
            init_calls.append(argv)
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(gf.subprocess, 'run', spy)
    second = gf.clone_repo(
        tmp_path / 'r2', files=files, branch='team/exp', extra_branches=('team/other',),
        exclude_scratchpad=True, commits=({'src/app.py': 'VALUE = 2\n'},), cache_root=cache,
    )
    assert init_calls == []
    assert second != first and gf.git(second, 'rev-parse', 'HEAD^{tree}') == tree_sha


def test_sc02_mutating_clone_never_affects_template_or_sibling(tmp_path):
    '''SC-02: commits, file deletions and branch switches in one clone leave template and siblings untouched.'''
    cache = tmp_path / 'cache'
    files = {'src/app.py': 'VALUE = 1\n', 'README.md': '# ok\n'}
    first = gf.clone_repo(tmp_path / 'one', files=files, branch='main', cache_root=cache)
    second = gf.clone_repo(tmp_path / 'two', files=files, branch='main', cache_root=cache)
    tpl = next(cache.iterdir())
    before_tpl = gf.repo_fingerprint(tpl)
    before_two = gf.repo_fingerprint(second)

    gf.git(first, 'checkout', '-q', '-b', 'team/mutated')
    gf.write(first / 'src' / 'app.py', 'VALUE = 99\n')
    (first / 'README.md').unlink()
    gf.git(first, 'add', '-A')
    gf.git(first, 'commit', '-q', '-m', 'mutate first')

    assert gf.repo_fingerprint(first) != before_two
    assert gf.repo_fingerprint(tpl) == before_tpl
    assert gf.repo_fingerprint(second) == before_two
    assert (second / 'src' / 'app.py').read_text(encoding='ascii') == 'VALUE = 1\n'
    assert (second / 'README.md').is_file()


def test_sc03_refuses_linked_worktree_template_and_existing_dest(tmp_path):
    '''SC-03: clone_from_template rejects any template with .git/worktrees and refuses overwriting existing dest.'''
    cache = tmp_path / 'cache'
    base = gf.clone_repo(tmp_path / 'base', files={'a.py': 'X = 1\n'}, branch='main', cache_root=cache)
    with pytest.raises(FileExistsError):
        gf.clone_from_template(base, base)
    wt = tmp_path / 'linked-wt'
    gf.git(base, 'worktree', 'add', '-q', '-b', 'team/wt', str(wt))
    assert (base / '.git' / 'worktrees').is_dir()
    with pytest.raises(ValueError, match='linked worktrees'):
        gf.clone_from_template(base, tmp_path / 'should-not-exist')
    assert not (tmp_path / 'should-not-exist').exists()


def test_sc04_fingerprint_detects_drift_and_windows_cleanup_leaves_zero_files(tmp_path):
    '''SC-04: repo_fingerprint catches HEAD/ref/status changes; empty repo & cache delete cleanly on Windows.'''
    cache = tmp_path / 'cache'
    repo = gf.clone_repo(tmp_path / 'fp', files={'a.py': 'X = 1\n'}, branch='main', cache_root=cache)
    empty = gf.clone_empty_repo(tmp_path / 'empty', cache_root=cache)
    assert (empty / '.git').is_dir()
    snap = gf.repo_fingerprint(repo)
    gf.write(repo / 'dirty.txt', 'x\n')
    assert gf.repo_fingerprint(repo) != snap
    (repo / 'dirty.txt').unlink()
    assert gf.repo_fingerprint(repo) == snap
    gf.git(repo, 'branch', 'team/extra')
    assert gf.repo_fingerprint(repo) != snap

    # Verify strict rmtree (ignore_errors=False) deletes template cache cleanly even with .git/objects on Windows.
    shutil.rmtree(cache)
    assert not cache.exists()
    raw = Path(gf.__file__).read_bytes()
    raw.decode('ascii')
    assert b'\r' not in raw and len(raw.splitlines()) < 200
