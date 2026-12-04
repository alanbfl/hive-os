'''Stdlib-only Hive root path resolver shared by scripts and path-loaded tools (zero subprocesses, zero sibling deps).'''
from __future__ import annotations

import os
from pathlib import Path
from typing import Optional


def default_hive_root(os_name: Optional[str] = None) -> Path:
    '''Return HIVE_ROOT env or OS default root (C:\\The_Hive on nt, /opt/the_hive on POSIX).'''
    override = os.environ.get('HIVE_ROOT', '').strip()
    if override:
        return Path(override)
    name = os.name if os_name is None else os_name
    return Path('C:\\The_Hive' if name == 'nt' else '/opt/the_hive')


def resolve_hive_root(start_dir: Optional[Path] = None) -> Path:
    '''Return HIVE_ROOT env or the polyrepo root without spawning git, resolving linked worktrees via .git/commondir.'''
    override = os.environ.get('HIVE_ROOT')
    if override:
        return Path(override).resolve()
    scripts_dir = Path(start_dir).resolve() if start_dir is not None else Path(__file__).resolve().parent
    dot_git = scripts_dir / '.git'
    if dot_git.is_file():
        try:
            text = dot_git.read_text(encoding='utf-8', errors='replace').strip()
            if text.startswith('gitdir:'):
                git_dir = Path(text.split(':', 1)[1].strip())
                if not git_dir.is_absolute():
                    git_dir = (scripts_dir / git_dir).resolve()
                common_file = git_dir / 'commondir'
                if common_file.is_file():
                    rel = common_file.read_text(encoding='utf-8', errors='replace').strip()
                    return (git_dir / rel).resolve().parent.parent
        except OSError:
            pass
    return scripts_dir.parent
