"""Primitives shared by every Hive Enforcer brick."""
import os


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
