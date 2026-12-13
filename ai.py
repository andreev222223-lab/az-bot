"""ai.py — Venice: разбор реплики, ответ по фактам, предохранители."""
import asyncio
import json
import logging
import time

import httpx

import config as C
import db

URL = "https://api.venice.ai/api/v1/chat/completions"
FIELDS = ["country", "basis", "has", "cats", "age", "exp", "target", "geo", "phone"]

SYS_EXTRACT = ("Ты Юлия, менеджер агентства водительских прав. Разбираешь сообщение "
               "и возвращаешь только JSON.")

SYS_ANSWER = ("Ты Юлия, менеджер агентства водительских прав. Отвечаешь коротко, "
              "по фактам, без выдумок.")

TOPICS = ("value", "price", "scam", "refund", "registry", "exchange", "orig",
          "noexam", "reqs", "guarantee", "paystage", "med", "contract", "docsq",
          "pause", "friend", "referral", "terms", "cats", "docs")

ENUMS = ("country (PL|DE|LT|RO|MD|UA|BY|KZ|RU|OTHER), basis (vng|pobyt|cit|par|rez|other), "
         "has (0|1), cats (A|B|C|D|CE|B,C), age (16-75), exp (0-50), "
         "target (DE|BE|NL|PL|LT|RO), geo (PL|LT|RO|DE)")

RETRY_CODES = (429, 500, 502, 503, 504)

BREAK_LIMIT = 3
BREAK_SEC = 600
BREAK_HITS = 0
BREAK_UNTIL = 0.0


def healthy():
    return time.time() >= BREAK_UNTIL


def _ok():
    global BREAK_HITS
    BREAK_HITS = 0


def _bad():
    global BREAK_HITS, BREAK_UNTIL
    BREAK_HITS += 1
    if BREAK_HITS >= BREAK_LIMIT:
        BREAK_UNTIL = time.time() + BREAK_SEC
        BREAK_HITS = 0


def state():
    left = int(BREAK_UNTIL - time.time())
    return {"ok": left <= 0, "hits": BREAK_HITS, "left": max(left, 0)}


def _bool(v):
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "да", "так")


def history(uid, skip_last=False, limit=20, per=240, cap=10000):
    try:
        rows = db.transcript(uid)
    except Exception:
        return []
    if skip_last and rows:
        rows = rows[:-1]
    rows = rows[-limit:]
    out = []
    total = 0
    for r in reversed(rows):
        who = (r.get("who") or "").lower()
        role = "assistant" if who in ("b", "bot") else "user"
        txt = (r.get("txt") or "").strip()[:per]
        if not txt:
            continue
        total += len(txt)
        if total > cap:
            break
        out.append({"role": role, "content": txt})
    out.reverse()
    return out


def allow(uid):
    if not C.VENICE_KEY or not healthy():
        return False
    day = time.strftime("%Y%m%d")
    glob = int(db.get_meta("ai:g:" + day) or 0)
    if glob >= C.AI_GLOBAL_DAILY:
        return False
    key = "ai:%s:%s" % (uid, day)
    n = int(db.get_meta(key) or 0)
    if n >= C.AI_DAILY:
        return False
    db.set_meta("ai:g:" + day, glob + 1)
    db.set_meta(key, n + 1)
    return True


async def _post(prompt, temperature, hist=None, system=None, max_tokens=400):
    msgs = [{"role": "system", "content": system or SYS_EXTRACT}]
    if hist:
        msgs.extend(hist)
    msgs.append({"role": "user", "content": prompt})
    last = None
    for attempt in range(2):
        try:
            async with httpx.AsyncClient(timeout=12) as cl:
                r = await cl.post(URL, headers={"Authorization": "Bearer " + C.VENICE_KEY},
                                  json={"model": C.AI_MODEL, "messages": msgs,
                                        "temperature": temperature,
                                        "max_tokens": max_tokens,
                                        "venice_parameters": {"include_venice_system_prompt": False}})
            if r.status_code in RETRY_CODES and attempt == 0:
                await asyncio.sleep(0.7)
                continue
            r.raise_for_status()
            out = r.json()["choices"][0]["message"]["content"]
            _ok()
            return out
        except Exception as e:
            last = e
            if attempt == 0:
                await asyncio.sleep(0.7)
                continue
            _bad()
            raise
    if last:
        raise last


def _ctx(lead):
    known = ", ".join("%s=%s" % (k, lead.get(k)) for k in FIELDS if lead.get(k) not in (None, ""))
    return "Этап: " + str(lead["stage"]) + ". Известно: " + (known or "ничего")


async def extract(text, lead, stage, allowed, hist=None):
    prompt = (
        "Разбери сообщение клиента. Текущий шаг: " + stage + " — «" + C.ASK.get(stage, "") + "».\n"
        + _ctx(lead) + "\n"
        "Допустимые значения: " + ENUMS + ".\n"
        "Правила:\n"
        "- fields — только явно сказанное и только поля шага: " + (", ".join(allowed) or "нет") + ".\n"
        "- не уверен — не заполняй.\n"
        "- question — вопрос клиента своими словами одной строкой, иначе null.\n"
        "- topic — тема вопроса из списка: " + ", ".join(TOPICS) + ", иначе null.\n"
        "- reply — подводка 1–2 фразы, женские формы, без вопроса в конце; пусто, если нечего.\n"
        "- wants_human, wants_restart — строго true или false.\n"
        "Примеры: «живу в Германии» → fields country=DE; «мне 35, стаж 10» → age=35, exp=10; "
        "«а если не сдам?» → question «что будет, если не сдам экзамен», topic noexam; "
        "«привет» → всё пусто, reply «Здравствуйте!».\n"
        "{\"fields\":{},\"question\":null,\"topic\":null,\"reply\":\"\","
        "\"wants_human\":false,\"wants_restart\":false}"
    )
    try:
        raw = await _post(prompt, 0.0, hist, SYS_EXTRACT, 350)
        d = json.loads(raw[raw.find("{"):raw.rfind("}") + 1])
    except Exception as e:
        logging.warning("extract: %s", e)
        return None
    if not isinstance(d, dict):
        return None
    fields = d.get("fields")
    if not isinstance(fields, dict):
        fields = {}
    d["fields"] = {k: fields[k] for k in FIELDS if k in fields and (not allowed or k in allowed)}
    d["question"] = (d.get("question") or "").strip()[:300] or None
    d["reply"] = (d.get("reply") or "").strip()[:300]
    d["topic"] = d.get("topic") if d.get("topic") in TOPICS else None
    d["wants_human"] = _bool(d.get("wants_human"))
    d["wants_restart"] = _bool(d.get("wants_restart"))
    return d


async def answer(question, lead, facts, hist=None):
    prompt = ("Ответь на вопрос клиента 1–2 фразами, только фактами из блока «Факты». "
              "Новых цифр не выдумывай, без «предоплаты», женские формы. "
              "Если факта нет — скажи, что уточнишь у менеджера.\n"
              + _ctx(lead) + "\nФакты:\n" + facts[:8000]
              + "\nВопрос: " + (question or "")[:300])
    try:
        out = await _post(prompt, 0.3, hist, SYS_ANSWER, 220)
        return (out or "").strip()[:600]
    except Exception as e:
        logging.warning("answer: %s", e)
        return ""
