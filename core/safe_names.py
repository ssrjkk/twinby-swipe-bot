import os
import re


def safe_filename(value: str | os.PathLike[str]) -> str:
    raw = os.fspath(value)
    if raw != os.path.basename(raw) or "/" in raw or "\\" in raw:
        raise ValueError("Ожидалось только имя файла")
    name = raw.casefold()
    if not re.fullmatch(r"[a-z0-9_-]+(?:\.[a-z0-9]+)?", name):
        raise ValueError("Некорректное имя файла")
    # Win32 device names remain special even when a filename has an extension.
    # Reject them on every platform so exported profiles remain portable.
    stem = name.split(".", 1)[0]
    if re.fullmatch(r"con|prn|aux|nul|com[1-9]|lpt[1-9]", stem):
        raise ValueError("Reserved device name")
    return name
