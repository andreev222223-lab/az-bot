import json, time
import httpx
import config as C
import db

URL = "https://api.venice.ai/api/v1/chat/completions"
FIELDS = ["country", "basis", "has", "cats", "age", "exp", "geo", "phone"]

SYS = ("Ты Юлия, менеджер агентства водительских прав. Разбираешь сообщение и пишешь "
       "короткую живую реплику. Верни только JSON.")

def allow(uid):
    if not C.VENICE_KEY:
        return False
    key = "ai:%s:%s" % (uid, time.strftime("%Y%m%d"))
    n = int(db.get_meta(key) or 0)
    if n >= C.AI_DAILY:
        return False
    db.set_meta(key, n + 1)
    return True

async def _post(prompt, temperature):
    async with httpx.AsyncClient(timeout=12) as cl:
        r = await cl.post(URL, headers={"Authorization": "Bearer " + C.VENICE_KEY},
                          json={"model": C.AI_MODEL,
                                "messages": [{"role": "system", "content": SYS},
                                             {"role": "user", "content": prompt}],
                                "temperature": temperature})
        return r.json()["choices"][0]["message"]["content"]

def _ctx(lead):
    known = ", ".join("%s=%s" % (k, lead.get(k)) for k in FIELDS if lead.get(k) not in (None, ""))
    return "Этап: " + str(lead["stage"]) + ". Известно: " + (known or "ничего")

def history(uid, limit=100, skip_last=False):
    rows = db.transcript(uid)
    if skip_last:
        rows = rows[:-1]
    out, total = [], 0
    for m in rows[-limit:]:
        who = "КЛИЕНТ" if m["who"] == "u" else ("БОТ" if m["who"] == "b" else "МЕНЕДЖЕР")
        txt = (m["txt"] or "").replace("\n", " ")[:300]
        out.append(who + ": " + txt)
        total += len(txt)
        if total > 12000:
            break
    return "\n".join(out)

async def turn(text, lead, found, question, facts, hist, empties):
    prompt = (
        "Схема: country (PL|DE|LT|RO|MD|UA|BY|KZ|RU|OTHER), basis (vng|pobyt|cit|par|rez|other), "
        "has (0|1), cats (A|B|C|D|CE|B,C), age (число), exp (число лет), geo (PL|LT|RO|DE), "
        "phone (строка). intent: price|scam|docs|pause|refund|registry|exchange|noexam|reqs|"
        "guarantee|paystage|terms|friend|referral|meta|dunno|none. conf 0..1.\n"
        "Опечатки и сокращения приводи к схеме: «внж», «вид на жительство», «карта побыту» → basis; "
        "«прав нет», «без прав» → has 0; «б», «бэ», «легковая» → cats B. "
        "Если смысл понятен — заполняй поле, conf ставь выше 0.7.\n"
        "Приоритет: если сообщение отвечает на текущий вопрос — заполняй поле, а intent ставь none. "
        "Короткие ответы вроде «РФ», «Б», «24», «да» — это поля, не темы.\n"
        "Не пересказывай то, что уже известно, и не задавай вопрос, если он уже в блоке «Суть вопроса».\n"
        + _ctx(lead)
        + "\nНезаполненные поля: " + (", ".join(empties) or "нет")
        + "\nИстория диалога (для связности; цифры и факты бери из блока Факты):\n"
        + (hist or "нет")
        + "\nКод уже распознал: " + (json.dumps(found, ensure_ascii=False) if found else "нет")
        + "\nСуть вопроса, которым нужно закончить: " + (question or "нет")
        + ("\nФакты, приводи дословно: " + facts if facts else "")
        + "\nСообщение клиента: " + text + "\n"
        "next — какое из незаполненных полей спросить следующим, ровно одно имя, или null.\n"
        "reply — 1–2 фразы, женские формы, живо. Вопрос можно переформулировать своими словами, "
        "но смысл сохранить и закончить именно им. Без «предоплаты», новых цифр не выдумывать. "
        "Если вопроса нет — короткая реакция без вопроса.\n"
        "{\"country\":null,\"basis\":null,\"has\":null,\"cats\":null,\"age\":null,\"exp\":null,"
        "\"geo\":null,\"phone\":null,\"next\":null,\"intent\":\"none\",\"conf\":0,\"reply\":\"\"}"
    )
    try:
        raw = await _post(prompt, 0.4)
        d = json.loads(raw[raw.find("{"):raw.rfind("}") + 1])
        d["conf"] = float(d.get("conf") or 0)
        return d
    except Exception:
        return None
