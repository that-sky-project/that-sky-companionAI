"""Shared minigame switches for chat, room controller and local settings UI."""
import os
from pathlib import Path
import stat
import tempfile


_DEFAULTS = {"allow_others": True, "autojoin": False}


def _read(pose_path, key):
    override = os.getenv("CLAUDEWORK_MINIGAME_" + key.upper())
    if override is not None:
        return override == "1", "env"
    if pose_path is None:
        return _DEFAULTS[key], "default"
    path = Path(pose_path).with_name("minigame_" + key)
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            return False, "invalid"
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(path, flags), "rb") as f:
            opened = os.fstat(f.fileno())
            if not stat.S_ISREG(opened.st_mode):
                return False, "invalid"
            if not getattr(os, "O_NOFOLLOW", 0) and not os.path.samestat(opened, path.lstat()):
                return False, "invalid"
            raw = f.read(17)
    except FileNotFoundError:
        return _DEFAULTS[key], "default"
    except OSError:
        return False, "invalid"
    if len(raw) > 16 or raw.strip() not in (b"0", b"1"):
        return False, "invalid"
    return raw.strip() == b"1", "file"


def allow_others(pose_path):
    return _read(pose_path, "allow_others")[0]


def autojoin(pose_path):
    return _read(pose_path, "autojoin")[0]


def read_settings(pose_path):
    result = {"ok": True, "source": {}}
    for key in _DEFAULTS:
        result[key], result["source"][key] = _read(pose_path, key)
    return result


def save_setting(pose_path, doc):
    """One checkbox per write: never replace the other preference or pose.json."""
    if type(doc) is not dict or len(doc) != 1:
        raise ValueError("每次只设置一个小游戏开关")
    key, value = next(iter(doc.items()))
    if key not in _DEFAULTS or type(value) is not bool:
        raise ValueError("小游戏开关只接受布尔值")
    path = Path(pose_path).with_name("minigame_" + key)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, mode="wb", prefix=".minigame-", delete=False) as f:
            tmp = Path(f.name)
            f.write(b"1" if value else b"0")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
    return read_settings(pose_path)
