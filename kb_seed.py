"""kb_seed.py — загрузчик заготовки базы знаний из kb_seed.json.

Ответ берётся из поля a. Если a нет, но есть src — из config.TXT по этому ключу.
"""
import json
import logging
import os

import config as C

_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kb_seed.json")


def load():
    try:
        with open(_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        logging.error("kb_seed: не прочитал %s: %s", _PATH, e)
        return []
    out = []
    for x in data:
        if not isinstance(x, dict) or not x.get("q"):
            continue
        a = (x.get("a") or "").strip()
        src = (x.get("src") or "").strip()
        if not a and src:
            a = (C.TXT.get(src) or "").strip()
        if not a:
            logging.warning("kb_seed: пустой ответ у записи %r", x.get("q"))
            continue
        out.append({"q": x["q"], "a": a, "keys": x.get("keys") or "", "note": x.get("note") or ""})
    if not out:
        logging.error("kb_seed: разобрано 0 записей — проверь %s", _PATH)
    return out


KB = load()
