"""ai.py — Venice: разбор реплики и живая подводка."""
import json
import time

import httpx

import config as C
import db

URL = "https://api.venice.ai/api/v1/chat/completions"
FIELDS = ["country", "basis", "has", "cats", "age", "exp", "geo", "phone"]

SYS = ("Ты Юлия, менеджер агентства водительских прав. Разбираешь сообщение и пишешь "
       "короткую подводку. Верни только JSON.")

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


def history(uid, skip_last=False, limit=100, per=300, cap=12000):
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


async def _post(prompt, temperature, hist=None):
    msgs = [{"role": "system", "content": SYS}]
    if hist:
        msgs.extend(hist)
    msgs.append({"role": "user", "content": prompt})
    try:
        async with httpx.AsyncClient(timeout=12) as cl:
            r = await cl.post(URL, headers={"Authorization": "Bearer " + C.VENICE_KEY},
                              json={"model": C.AI_MODEL, "messages": msgs,
                                    "temperature": temperature})
            r.raise_for_status()
            out = r.json()["choices"][0]["message"]["content"]
        _ok()
        return out
    except Exception:
        _bad()
        raise


def _ctx(lead):
    known = ", ".join("%s=%s" % (k, lead.get(k)) for k in FIELDS if lead.get(k) not in (None, ""))
    return "Этап: " + str(lead["stage"]) + ". Известно: " + (known or "ничего")


async def turn(text, lead, found, question, facts, hist=None, empties=None):
    empty_line = ("\nПустые поля для перехода: " + ", ".join(empties)) if empties else ""
    prompt = (
        "Схема: country (PL|DE|LT|RO|MD|UA|BY|KZ|RU|OTHER), basis (vng|pobyt|cit|par|rez|other), "
        "has (0|1), cats (A|B|C|D|CE|B,C), age (число), exp (число лет), geo (PL|LT|RO|DE), "
        "phone (строка). intent: price|scam|docs|pause|refund|registry|exchange|noexam|reqs|"
        "guarantee|paystage|terms|friend|referral|meta|dunno|none. conf 0..1.\n"
        + _ctx(lead)
        + "\nКод уже распознал: " + (json.dumps(found, ensure_ascii=False) if found else "нет")
        + "\nСледующий вопрос: " + (question or "нет")
        + empty_line
        + ("\nФакты, приводи дословно: " + facts if facts else "")
        + "\nСообщение клиента: " + text + "\n"
        "reply — подводка 1–2 фразы, женские формы, без вопроса в конце, без «предоплаты», "
        "новых цифр не выдумывать. Если сказать нечего — пустая строка.\n"
        "next — одно поле из списка пустых, если по смыслу пора его спросить, иначе null.\n"
        "{\"country\":null,\"basis\":null,\"has\":null,\"cats\":null,\"age\":null,\"exp\":null,"
        "\"geo\":null,\"phone\":null,\"intent\":\"none\",\"conf\":0,\"reply\":\"\",\"next\":null}"
    )
    try:
        raw = await _post(prompt, 0.4, hist)
        d = json.loads(raw[raw.find("{"):raw.rfind("}") + 1])
        d["conf"] = float(d.get("conf") or 0)
        return d
    except Exception:
        return None
