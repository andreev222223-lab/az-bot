import asyncio, logging, os, re, time
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import (Message, FSInputFile, ErrorEvent,
                           ReplyKeyboardMarkup, KeyboardButton, ReplyKeyboardRemove)
from aiogram.client.default import DefaultBotProperties
from PIL import Image

import config as C
import db
import ai

logging.basicConfig(level=logging.INFO)

UKR = str.maketrans({"і": "и", "ї": "и", "є": "е", "ґ": "г", "щ": "ш",
                     "І": "И", "Ї": "И", "Є": "Е", "Ґ": "Г", "Щ": "Ш"})

def norm(t):
    return t.translate(UKR)

COUNTRY = [
    ("PL", r"польш|польск|варшав|краков|познан|вроцлав|гдан|люблин|(^|[\s,.])pl(?![a-z])"),
    ("DE", r"германи|берлин|мюнхен|гамбург|франкфурт|кёльн|кельн|штутгарт|дюссельдорф|(^|[\s,.])de(?![a-z])"),
    ("LT", r"литв|вильнюс|каунас|кладйпед|(^|[\s,.])lt(?![a-z])"),
    ("RO", r"румын|бухарест|клуж|тимшоар|(^|[\s,.])ro(?![a-z])"),
    ("MD", r"молдов|кишинёв|кишинев|приднестров|тираспол"),
    ("UA", r"украин|киев|харьков|одесс|львов|(^|[\s,.])ua(?![a-z])"),
    ("BY", r"беларус|минск|(^|[\s,.])by(?![a-z])"),
    ("KZ", r"казахстан|алматы|астан|(^|[\s,.])kz(?![a-z])"),
    ("RU", r"росси|москв|питер|санкт|(^|[\s,.])рф(?![а-яё])|(^|[\s,.])ru(?![a-z])"),
]
LIVE = re.compile(r"живу|прожива|нахожусь|находит|я в |из |граждан|родом|приехал|переехал|переехала|живём|живем|прописан|мельдун|работаю в ", re.I)
HASWORD = re.compile(r"прав|ву|удостоверен|посвидчен|водийськ", re.I)
LIC = re.compile(r"права|прав нет|ву|в/у|удостоверен|посвидчен|водийськ|(^|[\s,.])(рф|ru|by|kz|ua|узб)(?![a-zа-яё])", re.I)
NO_LIC = re.compile(r"прав нет|нет прав|не имею прав|без прав|прав не было|не получал|не сдавал|никогда не было|нема", re.I)
PAST = re.compile(r"с \d{4}|с \d{2} года|давно|стаж|категория есть|есть кат", re.I)
YES_LIC = re.compile(r"есть права|права есть|имеются|есть ву|есть в/у", re.I)
BASIS = [(r"внж|вид на жительство|карт[аы] побыту|побыт|мельдун|прописк", "vng"),
         (r"гражданств|паспорт ес|гражданин ес|немецкое гражданство|польское гражданство", "cit"),
         (r"параграф|§\s*24|24 парагр", "par"),
         (r"резидент|пмж|долгосрочн|синяя карта|голубая карта|blau", "rez")]
TOKB, TOKC = r"(?:бэ|бе|би|б|b)", r"(?:цэ|це|си|с|ц|c)"
PAIR = re.compile(TOKB + r"\s*[и+,]\s*" + TOKC + r"|" + TOKC + r"\s*[и+,]\s*" + TOKB, re.I)
ORDRE = re.compile(r"(перв|втор|трет|четвёрт|четверт|пят)(ая|ую|ой|ей)", re.I)
ORDMAP = {"перв": "A", "втор": "B", "трет": "C", "четвёрт": "D", "четверт": "D", "пят": "CE"}
CATNUM = re.compile(r"(?:категори[яюи]|открыть|нужна|нужно|хочу|на)\s*([2-6])(?!\d)", re.I)
CATMAP = {"2": "A", "3": "B", "4": "C", "5": "D", "6": "CE"}
CATLIKE = re.compile(r"как у (жен|муж|супруг|брат|сестр|сын|дочер|отц|матер|друг|знаком)", re.I)
CATDESC = [("CE", re.compile(r"с прицепом|еврофур|фур[аы] с прицеп|(^|[\s,.])(се|ce)(?![а-яёa-z])", re.I)),
           ("D", re.compile(r"автобус|пассажирск|(^|[\s,.])(д|d)(?![а-яёa-z])", re.I)),
           ("C", re.compile(r"грузов|фур[аы]|грузовик|цэ|(^|[\s,.])(ц|c)(?![а-яё])", re.I)),
           ("A", re.compile(r"мото|байк|(^|[\s,.])(а|a)(?![а-яёa-z])", re.I)),
           ("B", re.compile(r"легков|бэ|(^|[\s,.])[вb](?![а-яёa-z])", re.I))]
GEOP = [("LT", re.compile(r"литв|вильнюс|каунас|regitra|регитр", re.I)),
        ("RO", re.compile(r"румын|бухарест", re.I)),
        ("PL", re.compile(r"польш|варшав", re.I)),
        ("DE", re.compile(r"германи|берлин", re.I))]
NEGW = re.compile(r"не |нет |нема|кроме |без ", re.I)

PAUSE = re.compile(r"передума|позже|потом|не сейчас|не готов|подождём|подождем|отлож", re.I)
CALLQ = re.compile(r"не удобно говорить|неудобно говорить|хочу тут|хочу здесь|напишите здесь|перезвон|не могу говорить", re.I)
INFO = re.compile(r"больше узнать|что входит|подробнее|как это работает|расскаж|что за", re.I)
REFUND = re.compile(r"возврат|вернёте|вернете|деньги обратно|вернуть", re.I)
FRIEND = re.compile(r"друг|жена|муж|вдвоём|вдвоем|вместе|брат|сестр|сын|дочь|знаком|два человека|нас двое", re.I)
REFERRAL = re.compile(r"реферал|партнёрк|партнерк|приведу|бонус за", re.I)
EXCHANGE = re.compile(r"заберут|изымут|обмен|код 70|останутся ли|заберёте|заберете", re.I)
ORIG = re.compile(r"оригинал|настоящ|подлинн|не подделк|фальшив", re.I)
NOEXAM = re.compile(r"без экзамен|не сдавать|экзамены обязательн", re.I)
REQS = re.compile(r"реквизит|куда платить|счёт|счет|iban|карту пришлите", re.I)
REGISTRY = re.compile(r"проверьте|проверить можно|regitra|регитр|проб[её]рк|база", re.I)
SCAM = re.compile(r"кинет|обман|лохотрон|развод|мошенн|доверять|не верю", re.I)
OFFENCE = re.compile(r"откаж|отказ|лишен|лишён|штраф|нарушен", re.I)
MED = re.compile(r"медкомис|мед ?справк|врач|психотест|психо", re.I)
DOCSQ = re.compile(r"какие документ|документы|список документ", re.I)
CONTRACT = re.compile(r"договор", re.I)
GUARANTEE = re.compile(r"гарант|точно полу|получу ли|100 ?%", re.I)
PAYSTAGE = re.compile(r"как оплат|оплат[аеу]|платеж|платёж|рассрочк|частями", re.I)
PRICEQ = re.compile(r"стои|цена|цен[аыу]|сколько сто|почём|почем|прайс|скільк|кошту", re.I)
TERMS = re.compile(r"сколько дней|сколько по времени|как долго|сроки|срок|когда буду|за сколько сдела", re.I)
METAQ = re.compile(r"это как|как это|не понял|что делать|объясни|что нужно|что от меня|что ввести|что писать|не понятно|непонятно", re.I)
DUNNO = re.compile(r"не знаю|не уверен|не помню|хз", re.I)
READY = re.compile(r"готов|давайте|поехали|оформля|начина", re.I)
YES = re.compile(r"^\s*(да|ага|верно|всё верно|все верно|подтверждаю|ок|окей)\b", re.I)
NOPE = re.compile(r"^\s*(нет|неа|не верно|неверно|не так)\b", re.I)
GREET = re.compile(r"^\s*(привет|здравствуй|здорово|добрый|хай|доброе|вітаю|привіт)", re.I)
THANKS = re.compile(r"спасибо|благодар|спс|дякую", re.I)
HANDOFF = re.compile(r"менеджер|человек[ау]?|позовите|соедините|оператор", re.I)
RESTART = re.compile(r"заново|с начала|сброс|другой клиент|спочатку", re.I)

FIELDS = ("country", "basis", "has", "cats", "age", "exp", "target", "geo", "phone")
ONB = ("country", "basis", "has", "cats", "age", "exp", "target", "geo")
RATE, FLOOD_SAID = {}, {}

ACK = {"country": "Записала.", "basis": "Поняла.", "has": "Приняла.",
       "age": "Приняла.", "exp": "Поняла.", "target": "Записала.",
       "geo": "Записала.", "phone": "Записала номер."}

LOCKS = {}
SEEN = {}
SEEN_TTL = 600


def lock_for(uid):
    lk = LOCKS.get(uid)
    if lk is None:
        lk = asyncio.Lock()
        LOCKS[uid] = lk
    return lk


def seen(uid, mid):
    return mid in (SEEN.get(uid) or {})


def mark(uid, mid):
    now = time.time()
    box = SEEN.setdefault(uid, {})
    if len(box) > 60:
        for k in [k for k, v in box.items() if now - v > SEEN_TTL]:
            box.pop(k, None)
    box[mid] = now
  
WARN21 = "Учтите: на C и D берут с 21. Можно сначала B, потом профессиональную — так быстрее."
HARD_INTENT = {"price", "scam", "refund", "registry", "exchange", "noexam", "reqs",
               "guarantee", "paystage", "terms", "friend", "referral", "pause"}

ORDER = ["country", "basis", "has", "cats", "age", "exp", "target", "geo",
         "confirm", "price", "ask", "commit", "phone", "docs", "done"]

ENUM_COUNTRY = {"PL", "DE", "LT", "RO", "MD", "UA", "BY", "KZ", "RU", "OTHER"}
ENUM_BASIS = {"vng", "pobyt", "cit", "par", "rez", "other"}
ENUM_CATS = {"A", "B", "C", "D", "CE", "B,C"}
ENUM_GEO = {"PL", "LT", "RO", "DE"}
ALLOWED = {"country": {"country", "geo"}, "basis": {"basis"}, "has": {"has", "cats"},
           "cats": {"cats", "has"}, "age": {"age"}, "exp": {"exp"},
           "target": {"target", "geo"}, "geo": {"geo"}, "phone": {"phone"}}

def clean(got):
    out = {}
    v = got.get("country")
    if isinstance(v, str) and v.upper() in ENUM_COUNTRY:
        out["country"] = v.upper()
    v = got.get("basis")
    if isinstance(v, str) and v in ENUM_BASIS:
        out["basis"] = v
    v = got.get("has")
    if v in (0, 1, "0", "1"):
        out["has"] = int(v)
    v = got.get("cats")
    if isinstance(v, str):
        k = v.upper().replace(" ", "")
        if k in ENUM_CATS:
            out["cats"] = k
    for f, lo, hi in (("age", 16, 75), ("exp", 0, 50)):
        v = got.get(f)
        try:
            n = int(str(v).strip())
        except Exception:
            continue
        if lo <= n <= hi:
            out[f] = n
    v = got.get("geo")
    if isinstance(v, str) and v.upper() in ENUM_GEO:
        out["geo"] = v.upper()
    v = got.get("phone")
    if isinstance(v, str):
        d = re.sub(r"[^\d+]", "", v)
        if 9 <= len(re.sub(r"\D", "", d)) <= 15:
            out["phone"] = d
    return out

def rl(uid):
    now = time.time()
    b = RATE.setdefault(uid, [0, now, 0.0])
    if now - b[1] > 60:
        b[0] = 0
        b[1] = now
    if b[0] >= 15:
        return "flood"
    if now - b[2] < 0.3:
        return "gap"
    b[0] += 1
    b[2] = now
    return None

def lbl(f, v):
    return (C.LAB.get(f) or {}).get(v, v) or "—"

def prof(l):
    return bool(l.get("cats")) and bool(re.search(r"C|D", l["cats"]))

def cats_from(t):
    if PAIR.search(t):
        return "B,C"
    m = ORDRE.search(t)
    if m:
        return ORDMAP.get(m.group(1).lower())
    m = CATNUM.search(t)
    if m:
        return CATMAP.get(m.group(1))
    if re.search(r"категори[яюи]\s*[вb](?![а-яёa-z])", t, re.I):
        return "B"
    if re.fullmatch(r"\s*[вb]\s*", t, re.I):
        return "B"
    hits = []
    for v, rx in CATDESC:
        m = rx.search(t)
        if not m:
            continue
        i = m.start()
        after = t[i + 1:].lstrip()
        if v == "A" and re.match(r"(грузов|легков|мото|ц|б|с)\b", after, re.I):
            continue
        hits.append((v, bool(NEGW.search(t[max(0, i - 5):i]))))
    pos = [h for h in hits if not h[1]]
    if pos:
        return pos[0][0]
    return hits[0][0] if hits else None

def parse(l, t):
    ov = bool(l["fix"])
    live = bool(LIVE.search(t))
    if (not l["country"] or ov) and not (HASWORD.search(t) and not live):
        for v, rx in COUNTRY:
            if re.search(rx, t, re.I):
                l["country"] = v
                break
    if not l["basis"] or ov:
        for rx, v in BASIS:
            if re.search(rx, t, re.I):
                l["basis"] = v
                break
    if l["has"] is None or ov:
        if NO_LIC.search(t) and not PAST.search(t):
            l["has"] = 0
        elif PAST.search(t) or YES_LIC.search(t) or LIC.search(t):
            l["has"] = 1
        elif re.match(r"^нет\b", t, re.I):
            l["has"] = 0
    if not l["cats"] or ov or re.search(r"не нужн|только|не надо", t, re.I):
        c = cats_from(t)
        if c:
            l["cats"] = c
    if l["has"] == 0 and l["cats"] and re.search(r"есть", t, re.I):
        l["has"] = 1
    if prof(l) and (l["age"] is None or ov):
        m = re.search(r"(^|[^\d])(1[6-9]|[2-6]\d|7[0-5])(?![\d])", t)
        if m:
            l["age"] = int(m.group(2))
    if prof(l) and (l["exp"] is None or ov):
        if re.search(r"стаж\w*\s+нет|нет стаж|без стаж|не вожу|не водил", t, re.I):
            l["exp"] = 0
        else:
            m = re.search(r"(\d{1,2})\s*(год|года|лет)", t, re.I)
            if m:
                l["exp"] = int(m.group(1))
    if (not l["target"] or ov) and re.search(r"германи|берлин|de(?![a-z])", t, re.I):
        l["target"] = "DE"
    if not l["geo"] or ov:
        for v, rx in GEOP:
            m = rx.search(t)
            if m:
                l["geo"] = v
                if NEGW.search(t[max(0, m.start() - 6):m.start()]):
                    l["geo"] = None
                break
    if not l["phone"] or ov:
        m = re.search(r"(\+?\d[\d\s\-()]{8,})", t)
        if m:
            l["phone"] = re.sub(r"[^\d+]", "", m.group(1))
    l["fix"] = 0

def confirm_text(l):
    rows = [("страна проживания", "country"), ("статус", "basis"), ("права", "has"),
            ("категория", "cats"), ("возраст", "age"), ("стаж", "exp"),
            ("страна выдачи", "target"), ("оформление", "geo"), ("телефон", "phone")]
    out = ["Проверю, что записала:"]
    for name, k in rows:
        v = l[k]
        if v is not None and v != "":
            out.append("· " + name + " — " + lbl(k, v))
    out += ["", "Всё верно?"]
    return "\n".join(out)

def price_text(l):
    c = l["geo"] or l["country"]
    p = C.PRICE.get(c, C.PRICE["OTHER"])
    name = lbl("geo", c) if l["geo"] else lbl("country", c)
    s = ("По оформлению (" + name + "): " + p +
         " €. Это полная сумма под ключ — школа, экзамен, оформление, доставка. "
         "Больше ничего не доплачиваете.")
    if prof(l):
        s += " Профессиональная категория считается отдельно, от 6500 € по Германии."
    return s

def advance(l):
    cur = l["stage"]
    if cur not in ORDER:
        cur = "country"
    skip_target = cur == "target" and l.get("country") not in ("DE", "BE", "NL") and not l.get("target")
    empty = cur in FIELDS and (l[cur] is None or l[cur] == "")
    need = cur in ("age", "exp") and not prof(l)
    if empty and not need and not skip_target:
        return [C.ASK[cur]]
    for s in ORDER[ORDER.index(cur) + 1:]:
        if s in ("age", "exp") and not prof(l):
            continue
        if s in FIELDS and l.get(s) not in (None, ""):
            continue
        if s == "target" and l.get("country") not in ("DE", "BE", "NL") and not l.get("target"):
            continue
        l["stage"] = s
        if s == "confirm":
            return [confirm_text(l)]
        if s == "price":
            l["price_sent"] = 1
            return [C.TXT["value"], price_text(l)]
        if s == "ask":
            return [C.ASK["ask"]]
        if s == "docs":
            return [C.TXT["docs"]]
        if s == "done":
            return ["Все три на месте."]
        return [C.ASK[s]]
    l["stage"] = "done"
    return []

def stage_hit(l, t):
    s = l["stage"]
    if s == "country":
        return any(re.search(rx, t, re.I) for _, rx in COUNTRY)
    if s == "basis":
        return any(re.search(rx, t, re.I) for rx, _ in BASIS)
    if s == "has":
        return bool(NO_LIC.search(t) or YES_LIC.search(t) or LIC.search(t))
    if s == "cats":
        return bool(cats_from(t))
    if s == "geo":
        return any(rx.search(t) for _, rx in GEOP)
    return False

async def answer(l, t):
    low = t.lower().strip()
    logging.info("in uid=%s stage=%s text=%r", l["uid"], l["stage"], t[:120])
    if l.get("status") == "human":
        return []
    if (l.get("human_until") or 0) > time.time():
        return []

    if RESTART.search(low):
        db.reset(l["uid"])
        db._write("UPDATE leads SET status='bot', human_until=0 WHERE uid=?", (l["uid"],))
        l.update(stage="country", country=None, basis=None, has=None, cats=None, age=None,
                 exp=None, target=None, geo=None, phone=None, price_sent=0, docs=0, miss=0, fix=0)
        return ["Начнём заново. В какой стране вы живёте?"]
    if GREET.search(low) and len(low) < 25:
        return ["Здравствуйте! Слушаю. " + C.ASK.get(l["stage"], C.ASK["country"])]
    if THANKS.search(low) and len(low) < 30:
        return ["Пожалуйста. Если готовы — идём дальше: " + C.ASK.get(l["stage"], "")]
    if CALLQ.search(low):
        return ["Всё можно здесь, звонок не обязателен. " + C.ASK.get(l["stage"], "")]
    if PAUSE.search(low) and not PRICEQ.search(low):
        return [C.TXT["pause"]]
    if HANDOFF.search(low):
        if l["stage"] == "handoff":
            return ["Менеджер уже подключится."]
        l["stage"] = "handoff"
        return ["__handoff__"]

    cur = l["stage"]
    before = {k: l[k] for k in FIELDS}
    parse(l, t)
    found = {k: l[k] for k in FIELDS if l[k] != before[k]}
    hit = bool(found) or stage_hit(l, t)
    if found:
        logging.info("hit uid=%s %s", l["uid"], ",".join(found))

    q = None
    if cur == "confirm" and hit:
        q = confirm_text(l)
    elif cur in FIELDS:
        if hit or l.get(cur) not in (None, ""):
            l["miss"] = 0
            q = advance(l)[0]
        else:
            q = C.ASK[cur]

    if cur == "confirm" and hit:
        back = "\n\n" + q
    elif cur in ONB and q:
        back = "\n\n" + q
    else:
        back = ""

    warn = WARN21 if (l["age"] is not None and l["age"] < 21 and prof(l)) else ""
    facts = price_text(l) if l["price_sent"] else ""

    if cur == "confirm":
        if NOPE.search(low) or re.search(r"не верно|исправ", low):
            l["fix"] = 1
            return ["Поправила. Как верно?"]
        if YES.search(low):
            l["price_sent"] = 1
            l["stage"] = "ask"
            return [C.TXT["value"], price_text(l), C.ASK["ask"]]

    if cur == "ask" and (READY.search(low) or YES.search(low)) and not PRICEQ.search(low):
        l["stage"] = "commit"
        return [C.ASK["commit"]]

    if cur == "commit":
        if NOPE.search(low):
            l["stage"] = "ask"
            return ["Поняла. Что ещё смущает?"]
        if YES.search(low) or READY.search(low):
            l["stage"] = "phone"
            return ["Отлично. " + C.ASK["phone"]]

    if cur == "docs" and re.search(r"фото|паспорт|прописк|мельдун|права", low):
        l["docs"] += 1
        if l["docs"] < 3:
            return ["Приняла, " + str(l["docs"]) + "/3. Ещё " + str(3 - l["docs"]) + "."]
        l["stage"] = "done"
        return ["Все три на месте. Передаю менеджеру на проверку — она напишет по договору и оплате."]

    if INFO.search(low) and cur not in ("confirm", "docs", "done"):
        return [C.TXT["value"] + back]

    if PRICEQ.search(low) and not l["price_sent"] and cur not in ("ask", "commit", "confirm", "docs", "done"):
        return ["Входит школа, экзамен через доверенное лицо, оформление и доставка. " + price_text(l) + back]

    for rx, key in [(REFUND, "refund"), (EXCHANGE, "exchange"), (ORIG, "orig"),
                    (NOEXAM, "noexam"), (REQS, "reqs"), (REGISTRY, "registry"), (SCAM, "scam"),
                    (OFFENCE, "offence"), (MED, "med"), (DOCSQ, "docs"),
                    (CONTRACT, "contract"), (GUARANTEE, "guarantee"), (PAYSTAGE, "paystage")]:
        if rx.search(low):
            return [C.TXT[key] + back]

    if FRIEND.search(low) and cur != "country":
        return [C.TXT["friend"] + back]
    if REFERRAL.search(low):
        return [C.TXT["referral"] + back]
    if TERMS.search(low) and not PRICEQ.search(low):
        return [C.TXT["terms"] + back]
    if CATLIKE.search(low) and cur == "cats" and not l["cats"] and not cats_from(low):
        return [C.TXT["catlike"] + back]
    kb = db.kb_find(low)
    if kb:
        return [kb + back]
    if METAQ.search(low) and cur != "confirm":
        return [C.META.get(cur, "Уточню у менеджера.") + back]
    if DUNNO.search(low):
        return ["Ничего, подскажу. " + C.META.get(cur, C.ASK.get(cur, ""))]

    if C.VENICE_KEY and cur not in ("docs", "done", "handoff") and ai.allow(l["uid"]):
        try:
            await bot.send_chat_action(l["uid"], "typing")
        except Exception:
            pass
        hist = ai.history(l["uid"], skip_last=True)
        empties = [f for f in FIELDS if l.get(f) in (None, "")]
        got = await ai.turn(t, l, found, q or C.ASK.get(cur, C.ASK["ask"]), facts, hist, empties)
        logging.info("ai uid=%s conf=%s", l["uid"], (got or {}).get("conf"))
        if got:
            if got.get("conf", 0) >= 0.55:
                allow = ALLOWED.get(cur, set(FIELDS))
                for f, v in clean(got).items():
                    if f in allow and (l[f] is None or l[f] == ""):
                        l[f] = v
                        if not hit:
                            hit = True
                            l["miss"] = 0
                            q = advance(l)[0]
                            back = ("\n\n" + q) if (cur in ONB and q) else ""
            nxt = got.get("next")
            if isinstance(nxt, str) and nxt in FIELDS and l.get(nxt) in (None, "") and nxt != cur:
                l["stage"] = nxt
                q = C.ASK[nxt]
                back = "\n\n" + q
            elif hit:
                q = advance(l)[0]
                back = ("\n\n" + q) if q else ""
            it = got.get("intent")
            prefer_field = bool(found) and len(low) <= 8
            if it and it in HARD_INTENT and it in C.TXT and not prefer_field:
                return [C.TXT[it] + back]
            if it == "docs" and not hit:
                return [C.TXT["docs"] + back]
            if hit:
                rep = (got.get("reply") or "").strip()
                if not rep:
                    rep = (ACK.get(cur, "") + back).strip()
                return ["\n\n".join([x for x in (warn, rep) if x])]
            rep = (got.get("reply") or "").strip()
            if rep:
                l["miss"] = 0
                return [rep]
    if hit:
        return ["\n\n".join([x for x in (warn, ACK.get(cur, ""), back.strip()) if x])]

    l["miss"] += 1
    logging.info("miss uid=%s n=%d", l["uid"], l["miss"])
    if cur == "handoff":
        return ["Менеджер уже подключится. Если вопрос срочный — напишите «менеджер» ещё раз."]
    if l["miss"] >= 3:
        l["stage"] = "handoff"
        return ["__handoff__"]
    tail = C.META.get(cur)
    return ["Не уловила. " + ("Мне нужно: " + tail if tail else C.ASK.get(cur, "Уточните, пожалуйста."))]

def card(l):
    rows = [("ID", l["uid"]), ("Имя", l.get("name")), ("Юзер", l.get("uname")),
            ("страна", lbl("country", l["country"]) if l["country"] else None),
            ("статус", lbl("basis", l["basis"]) if l["basis"] else None),
            ("права", ("есть" if l["has"] == 1 else "нет") if l["has"] is not None else None),
            ("категория", l["cats"]), ("возраст", l["age"]), ("стаж", l["exp"]),
            ("выдача", lbl("target", l["target"]) if l["target"] else None),
            ("оформление", lbl("geo", l["geo"]) if l["geo"] else None), ("телефон", l.get("phone"))]
    return "ЛИД\n" + "\n".join(str(a) + ": " + str(b) for a, b in rows if b not in (None, ""))

bot = Bot(C.BOT_TOKEN, default=DefaultBotProperties(parse_mode=None))
dp = Dispatcher()

phone_kb = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text="Отправить номер", request_contact=True)]],
    resize_keyboard=True, one_time_keyboard=True)

async def send_all(m, texts, markup=None):
    for i, t in enumerate(texts):
        await m.answer(t, reply_markup=markup if i == len(texts) - 1 else None)
        await asyncio.sleep(0.3)

async def do_handoff(m, l):
    l["stage"] = "handoff"
    db.save(l)
    try:
        await bot.send_message(C.MANAGER_CHAT_ID or C.OWNER_ID, card(l))
    except Exception as e:
        logging.warning("handoff: %s", e)
    await m.answer("Передаю менеджеру — она свяжется и подтвердит детали.")

@dp.message(Command("debug"))
async def on_debug(m: Message):
    if m.from_user.id != C.OWNER_ID:
        return
    l = db.get(m.from_user.id)
    await m.answer("stage=" + str(l["stage"]) + " country=" + str(l["country"]) +
                   " has=" + str(l["has"]) + " cats=" + str(l["cats"]) + " geo=" + str(l["geo"]) +
                   " miss=" + str(l["miss"]) + " fix=" + str(l["fix"]) +
                   " status=" + str(l["status"]) + " until=" + str(l["human_until"]) +
                   " sim=" + str(l["sim"]))

async def save_photo(m, uid):
    if (m.photo[-1].file_size or 0) > 12 * 1024 * 1024:
        return None
    d = "/data/files/" + str(uid)
    os.makedirs(d, exist_ok=True)
    f = await bot.get_file(m.photo[-1].file_id)
    raw = await bot.download_file(f.file_path)
    img = Image.open(raw).convert("RGB")
    img.thumbnail((1600, 1600))
    path = d + "/" + str(int(time.time())) + ".jpg"
    img.save(path, "JPEG", quality=75, optimize=True)
    return path

@dp.message(CommandStart())
async def on_start(m: Message):
    l = db.get(m.from_user.id)
    db.log(m.from_user.id, "u", "/start")
    db.touch_stage(m.from_user.id, l["stage"])
    filled = sum(1 for k in FIELDS if l.get(k) not in (None, ""))

    if l.get("status") == "human":
        await m.answer("Здравствуйте! Мы уже в диалоге — менеджер ответит вам здесь же.")
        return
    if filled == 0:
        db.reset(m.from_user.id)
        await m.answer("Здравствуйте! Меня зовут Юлия, Европейский центр. " + C.ASK["country"])
        return
    if l["stage"] in ("done", "handoff"):
        await m.answer("Здравствуйте! Заявка уже принята в работу, менеджер свяжется. "
                       "Если нужно что-то добавить — напишите здесь.")
        return
    await m.answer("Здравствуйте! Продолжим с того места, где остановились.")
    await m.answer(C.ASK.get(l["stage"], C.ASK["country"]))

@dp.message(Command("sim"))
async def on_sim(m: Message):
    if m.from_user.id != C.OWNER_ID:
        return
    db.get(m.from_user.id)
    db.reset(m.from_user.id, sim=1)
    await m.answer("Режим теста. " + C.ASK["country"])

@dp.message(Command("reset"))
async def on_reset(m: Message):
    if m.from_user.id != C.OWNER_ID:
        return
    db.get(m.from_user.id)
    db.reset(m.from_user.id, sim=0)
    db._write("UPDATE leads SET status='bot', human_until=0 WHERE uid=?", (m.from_user.id,))
    RATE.pop(m.from_user.id, None)
    FLOOD_SAID.pop(m.from_user.id, None)
    await m.answer("Сброшено. " + C.ASK["country"])

@dp.message(Command("id"))
async def on_id(m: Message):
    await m.answer(str(m.chat.id))

@dp.message(Command("leads"))
async def on_leads(m: Message):
    if m.from_user.id != C.OWNER_ID:
        return
    rows = db.fresh()
    await m.answer("\n".join(str(r["uid"]) + " · " + str(r["stage"]) + " · " + (r.get("uname") or "—")
                             for r in rows) or "Пусто.")

@dp.message(Command("card"))
async def on_card(m: Message):
    if m.from_user.id != C.OWNER_ID:
        return
    p = m.text.split()
    if len(p) < 2 or not p[1].isdigit():
        await m.answer("Формат: /card 123456")
        return
    await m.answer(card(db.get(int(p[1]))))

@dp.message(F.photo)
async def on_photo(m: Message):
    l = db.get(m.from_user.id)
    path = await save_photo(m, m.from_user.id)
    if path:
        db.files_add(m.from_user.id, path, "doc")
    if l["stage"] != "docs":
        await m.answer("Фото вижу.")
        return
    l["docs"] += 1
    if l["docs"] < 3:
        db.save(l)
        await m.answer("Приняла, " + str(l["docs"]) + "/3. Ещё " + str(3 - l["docs"]) + ".")
        return
    l["stage"] = "done"
    db.save(l)
    await m.answer("Все три на месте. Передаю менеджеру на проверку — она напишет по договору и оплате.")
    await do_handoff(m, l)

@dp.message(F.contact)
async def on_contact(m: Message):
    l = db.get(m.from_user.id)
    if l["stage"] != "phone":
        await m.answer("Номер записала.", reply_markup=ReplyKeyboardRemove())
        return
    l["phone"] = re.sub(r"[^\d+]", "", m.contact.phone_number)
    db.save(l)
    db.rescore(l)
    await m.answer("Записала номер.", reply_markup=ReplyKeyboardRemove())
    await send_all(m, advance(l))

@dp.message(F.voice)
async def on_voice(m: Message):
    await m.answer(C.TXT["voice"])

@dp.message(F.text)
async def on_text(m: Message):
    uid = m.from_user.id
    if seen(uid, m.message_id):
        return
    r = rl(uid)
    if r == "flood":
        if time.time() - FLOOD_SAID.get(uid, 0) > 45:
            FLOOD_SAID[uid] = time.time()
            await m.answer("Не успеваю — давайте по одному сообщению.")
        return
    async with lock_for(uid):
        if seen(uid, m.message_id):
            return
        mark(uid, m.message_id)
        l = db.get(uid)
        l["name"] = m.from_user.full_name
        l["uname"] = ("@" + m.from_user.username) if m.from_user.username else None
        db.log(uid, "u", m.text)
        try:
            texts = await answer(l, m.text)
        except Exception as e:
            logging.exception("answer failed uid=%s", uid)
            if uid == C.OWNER_ID:
                import traceback
                texts = ["ERR " + traceback.format_exc()[-700:]]
            else:
                texts = ["Секунду, уточню и вернусь."]
        db.save(l)
        if texts == ["__handoff__"]:
            await do_handoff(m, l)
            return
        await send_all(m, texts)

@dp.errors()
async def on_error(event: ErrorEvent):
    logging.exception("handler")
    try:
        await bot.send_message(C.OWNER_ID, "Сбой: " + str(event.exception)[:300])
    except Exception:
        pass
    return True

async def daily_backup():
    while True:
        await asyncio.sleep(86400)
        try:
            logging.info("backup: %s", db.backup())
        except Exception as e:
            logging.warning("backup: %s", e)

async def weekly_backup():
    while True:
        await asyncio.sleep(7 * 86400)
        try:
            p = db.backup()
            await bot.send_document(C.OWNER_ID, FSInputFile(p), caption="Недельный бэкап")
        except Exception as e:
            logging.warning("offsite: %s", e)

async def heartbeat():
    while True:
        db.set_meta("hb", int(time.time()))
        await asyncio.sleep(300)

async def alive_ping():
    while True:
        await asyncio.sleep(6 * 3600)
        try:
            await bot.send_message(C.OWNER_ID, "Работаю. Лидов в работе: " + str(len(db.fresh())))
        except Exception as e:
            logging.warning("ping: %s", e)

async def main():
    db.init()
    db.migrate()
    chk = db.integrity()
    logging.info("integrity: %s", chk)
    asyncio.create_task(daily_backup())
    asyncio.create_task(weekly_backup())
    asyncio.create_task(heartbeat())
    asyncio.create_task(alive_ping())
    try:
        await bot.send_message(C.OWNER_ID, "Бот запущен. integrity: " + chk)
    except Exception:
        pass
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
