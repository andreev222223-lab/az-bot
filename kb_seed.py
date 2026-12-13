"""kb_seed.py — загрузчик стартовой базы знаний.

Текстов здесь нет, они в kb_seed.json. Структура записи: q, a, keys, note.
Файл существует, чтобы admin.py не знал, откуда берутся данные.
"""
import json
import os

_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kb_seed.json")


def load():
    try:
        with open(_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return []
    return [x for x in data if isinstance(x, dict) and x.get("q") and x.get("a")]


KB = load()
