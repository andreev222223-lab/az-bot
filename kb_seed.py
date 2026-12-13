"""kb_seed.py — сборка стартовой базы знаний.

Текстов здесь нет: kb_seed.json хранит только q / src / keys / note,
ответ берётся из config.TXT по ключу src. Источник формулировок — config.py.
"""
import json
import os

import config as C

_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kb_seed.json")


def load():
    try:
        with open(_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return []
    out = []
    for x in data:
        if not isinstance(x, dict) or not x.get("q"):
            continue
        a = (C.TXT.get(x.get("src") or "") or "").strip()
        if not a:
            continue
        out.append({"q": x["q"], "a": a, "keys": x.get("keys") or "", "note": x.get("note") or ""})
    return out


KB = load()
