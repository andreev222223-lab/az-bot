"""ai.py — Venice: разбор реплики, ответ по фактам, предохранители."""
import asyncio
import json
import logging
import time

import httpx

import os

import config as C
import db

URL = "https://api.venice.ai/api/v1/chat/completions"
FIELDS = ["country", "basis", "has", "lic", "cats", "age", "exp", "target", "geo", "phone"]

SYS_EXTRACT = ("Ты Юлия, менеджер агентства водительских прав. Разбираешь сообщение "
               "и возвращаешь только JSON.")

SYS_ANSWER = ("Ты Юлия, менеджер агентства водительских прав. Отвечаешь коротко, "
              "по фактам, без выдумок.")

TOPICS = ("value", "price", "scam", "refund", "registry", "exchange", "orig",
          "noexam", "reqs", "guarantee", "paystage", "med", "contract", "docsq",
          "pause", "friend", "referral", "terms", "cats", "docs",
          "diff", "call", "who", "hours", "payhow", "kids",
          "lang", "included", "eu", "stazh", "fail", "ro")

ENUMS = ("\n"
         "country — страна, где клиент ЖИВЁТ: PL|DE|LT|RO|MD|UA|BY|KZ|RU|BE|NL|OTHER\n"
         "basis — основание проживания: vng (ВНЖ), pobyt (карта побыту), cit (гражданство ЕС), "
         "par (§24), rez (ПМЖ, резидент, голубая карта), other\n"
         "has — есть ли у клиента сейчас водительские права: 1 есть, 0 нет\n"
         "lic — какая страна выдала ТЕКУЩИЕ права клиента (только если права есть): "
         "UA|PL|DE|LT|RO|MD|BY|KZ|RU|BE|NL|OTHER («украинские» → UA)\n"
         "cats — какую категорию хочет открыть: A|B|C|D|CE|B,C\n"
         "age — возраст (16-75); exp — стаж вождения в годах (0-50)\n"
         "target — страна выдачи прав: DE|BE|NL|PL|LT|RO\n"
         "geo — страна, где клиенту удобнее оформляться: PL|LT|RO|DE\n"
         "phone — номер телефона\n"
         "Город → его страна: Варшава, Краков → PL; Вильнюс, Каунас → LT; Бухарест → RO; "
         "Берлин, Мюнхен → DE")

RETRY_CODES = (429, 500, 502, 503, 504, 529)

# Провайдер: если задан ANTHROPIC_KEY — Claude, иначе Venice.
ANTHROPIC_KEY = getattr(C, "ANTHROPIC_KEY", "") or os.getenv("ANTHROPIC_KEY", "")
# AI_PROVIDER=venice — временно сделать Venice основной, не удаляя ключ Claude
if os.getenv("AI_PROVIDER", "").strip().lower() == "venice" and C.VENICE_KEY:
    ANTHROPIC_KEY = ""
CLAUDE_MODEL = getattr(C, "CLAUDE_MODEL", "") or os.getenv("CLAUDE_MODEL", "claude-haiku-5-5")
ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"


def provider():
    return "claude" if ANTHROPIC_KEY else ("venice" if C.VENICE_KEY else "")


def enabled():
    return bool(provider())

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


def _json(raw):
    s = (raw or "").strip()
    if s.startswith("```"):
        s = s.strip("`")
        if s[:4].lower() == "json":
            s = s[4:]
    i = s.find("{")
    while i != -1:
        j = s.rfind("}")
        while j > i:
            try:
                d = json.loads(s[i:j + 1])
                if isinstance(d, dict):
                    return d
            except Exception:
                pass
            j = s.rfind("}", i, j)
        i = s.find("{", i + 1)
    return None


def history(uid, skip_last=False, limit=12, per=200, cap=6000):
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
    if not enabled() or not healthy():
        return False
    day = time.strftime("%Y%m%d")
    glob = int(db.get_meta("ai:g:" + day) or 0)
    if glob >= C.AI_GLOBAL_DAILY:
        return False
    key = "ai:%s:%s" % (uid, day)
    n = int(db.get_meta(key) or 0)
    if n >= C.AI_DAILY and uid != C.OWNER_ID:   # владелец тестирует без личного лимита
        return False
    db.set_meta("ai:g:" + day, glob + 1)
    db.set_meta(key, n + 1)
    return True


def _alternate(msgs):
    """Claude требует: начало с user, роли чередуются. Склеиваем подряд идущие."""
    out = []
    for m in msgs:
        if not out and m["role"] != "user":
            continue
        if out and out[-1]["role"] == m["role"]:
            out[-1]["content"] += "\n" + m["content"]
        else:
            out.append(dict(m))
    return out


async def _post_claude(prompt, temperature, hist, system, max_tokens):
    msgs = _alternate(list(hist or []) + [{"role": "user", "content": prompt}])
    # temperature для новых моделей Claude не передаём — API её отклоняет
    body = {"model": CLAUDE_MODEL, "max_tokens": max_tokens,
            "system": system or SYS_EXTRACT, "messages": msgs}
    headers = {"x-api-key": ANTHROPIC_KEY, "anthropic-version": "2023-06-01",
               "content-type": "application/json"}
    for attempt in range(2):
        try:
            async with httpx.AsyncClient(timeout=15) as cl:
                r = await cl.post(ANTHROPIC_URL, headers=headers, json=body)
            if r.status_code in RETRY_CODES and attempt == 0:
                await asyncio.sleep(0.7)
                continue
            if r.status_code >= 400:
                raise RuntimeError("Claude HTTP %s: %s" % (r.status_code, r.text[:300]))
            out = "".join(b.get("text", "") for b in r.json().get("content", [])
                          if b.get("type") == "text")
            _ok()
            return out
        except Exception:
            if attempt == 0:
                await asyncio.sleep(0.7)
                continue
            _bad()
            raise


async def _post(prompt, temperature, hist=None, system=None, max_tokens=400):
    """Основной — Claude; если он упал и есть ключ Venice — запасной Venice."""
    if ANTHROPIC_KEY:
        try:
            return await _post_claude(prompt, temperature, hist, system, max_tokens)
        except Exception as e:
            if not C.VENICE_KEY:
                raise
            logging.warning("claude failed, fallback to venice: %s", str(e)[:200])
    return await _post_venice(prompt, temperature, hist, system, max_tokens)


async def _post_venice(prompt, temperature, hist=None, system=None, max_tokens=400):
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
            if r.status_code >= 400:
                raise RuntimeError("Venice HTTP %s: %s" % (r.status_code, r.text[:300]))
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


async def diagnose(uid):
    """Для команды /ai: что с LLM прямо сейчас."""
    day = time.strftime("%Y%m%d")
    lines = ["Провайдер: " + (provider() or "НЕТ КЛЮЧА (ни ANTHROPIC_KEY, ни VENICE_KEY)"),
             "Модель: " + (CLAUDE_MODEL if ANTHROPIC_KEY else C.AI_MODEL),
             "Предохранитель: " + ("ок" if healthy() else "ВЫКЛЮЧЕН ещё %s сек" % state()["left"]),
             "Сегодня запросов: всего %s / %s, ваших %s / %s" % (
                 db.get_meta("ai:g:" + day) or 0, C.AI_GLOBAL_DAILY,
                 db.get_meta("ai:%s:%s" % (uid, day)) or 0, C.AI_DAILY)]
    if not enabled():
        return "\n".join(lines)
    test = ('Клиента спросили «Водительские права у вас уже есть?», он ответил «Да». '
            'Верни только JSON: {"fields":{"has":1}}')
    checks = []
    if ANTHROPIC_KEY:
        checks.append(("Claude (" + CLAUDE_MODEL + ")", _post_claude))
    if C.VENICE_KEY:
        checks.append(("Venice (" + C.AI_MODEL + ")" + (" — запасной" if ANTHROPIC_KEY else ""),
                       _post_venice))
    for name, fn in checks:
        t0 = time.time()
        try:
            raw = await fn(test, 0.0, None, SYS_EXTRACT, 60)
            lines.append("%s: ОК за %.1f c, ответ: %s" % (name, time.time() - t0, (raw or "")[:150]))
        except Exception as e:
            lines.append("%s: ОШИБКА — %s" % (name, str(e)[:300]))
    return "\n".join(lines)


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
        "- короткий ответ (1–3 слова) — это ответ на ТЕКУЩИЙ шаг: заполни поле " + stage + ", "
        "если значение подходит.\n"
        "- question — только если клиент сам что-то СПРОСИЛ (своими словами, одной строкой). "
        "Ответ на вопрос бота — не question. Иначе null.\n"
        "- topic — тема вопроса из списка: " + ", ".join(TOPICS) + ", иначе null.\n"
        "- reply — короткая реакция на слова клиента (1 фраза), женские формы. НИКОГДА не задавай "
        "вопросов и не предлагай своих вариантов (городов, стран, категорий) — следующий вопрос "
        "бот задаст сам. Если клиент просто ответил или нечего сказать — пустая строка.\n"
        "- wants_human, wants_restart — строго true или false.\n"
        "Примеры: «живу в Германии» → fields country=DE; «мне 35, стаж 10» → age=35, exp=10; "
        "«а если не сдам?» → question «что будет, если не сдам экзамен», topic noexam; "
        "«привет» → всё пусто, reply «Здравствуйте!».\n"
        "{\"fields\":{},\"question\":null,\"topic\":null,\"reply\":\"\","
        "\"wants_human\":false,\"wants_restart\":false}"
    )
    try:
        raw = await _post(prompt, 0.0, hist, SYS_EXTRACT, 350)
        logging.info("extract stage=%s text=%r raw=%s", stage, text[:80], (raw or "")[:400])
        d = _json(raw)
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
              "Если факта нет — скажи, что уточнишь у коллеги.\n"
              + _ctx(lead) + "\nФакты:\n" + facts[:8000]
              + "\nВопрос: " + (question or "")[:300])
    try:
        out = await _post(prompt, 0.3, hist, SYS_ANSWER, 220)
        return (out or "").strip()[:600]
    except Exception as e:
        logging.warning("answer: %s", e)
        return ""
