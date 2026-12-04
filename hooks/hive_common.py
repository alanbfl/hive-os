"""Primitives shared by every Hive Enforcer brick."""
import os
import re

URL_SCHEME_RE = re.compile(r'[a-z][a-z0-9+.-]*://\S*', re.IGNORECASE)
ABS_CMD_PATH_RE = re.compile(r'(?:(?<![a-z0-9_])[a-z]:[\\/]|(?:^|[\s"\'=:(])/(?:[a-z0-9._-]+/)+)', re.IGNORECASE)


def deny(reason):
    return {"decision": "deny", "reason": reason}

def read_text(file_path):
    try:
        with open(file_path, "r", encoding="utf-8-sig", errors="replace") as f:
            return f.read()
    except Exception:
        return None

def fold(path):
    # Folds a path into one comparable form: separators, case, no trailing separator
    return os.path.normpath(path).replace("\\", "/").rstrip("/").lower()

def default_hive_root(os_name=None):
    override = os.environ.get("HIVE_ROOT", "").strip()
    if override:
        return override
    name = os.name if os_name is None else os_name
    return "C:\\The_Hive" if name == "nt" else "/opt/the_hive"

def has_absolute_path_arg(cmdline):
    cleaned = URL_SCHEME_RE.sub("", str(cmdline or ""))
    return bool(ABS_CMD_PATH_RE.search(cleaned))
