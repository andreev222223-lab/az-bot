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
    ("BE", r"бельги|брюссел|антверпен|(^|[\s,.])be(?![a-z])"),
    ("NL", r"нидерланд|голланди|амстердам|роттердам|гаага|(^|[\s,.])nl(?![a-z])"),
    ("LT", r"литв|вильнюс|каунас|кладйпед|(^|[\s,.])lt(?![a-z])"),
    ("RO", r"румын|бухарест|клуж|тимшоар|(^|[\s,.])ro(?![a-z])"),
    ("MD", r"молдов|кишинёв|кишинев|приднестров|тираспол"),
    ("UA", r"украин|киев|харьков|одесс|львов|(^|[\s,.])ua(?![a-z])"),
    ("BY", r"беларус|минск|(^|[\s,.])by(?![a-z])"),
    ("KZ", r"казахстан|алматы|астан|(^|[\s,.])kz(?![a-z])"),
    ("RU", r"росси|москв|питер|санкт|(^|[\s,.])(рф)(?![а-яё])|(^|[\s,.])ru(?![a-z])"),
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

PAUSE = re.compile(r"подума|передума|позже|потом|не сейчас|не готов|подождём|подождем|отлож", re.I)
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
HANDOFF = re.compile(r"живой человек|живого человека|позовите|соедините|переключите|"
                     r"(хочу|дайте|нужен|нужна) (с )?менеджер|свяжите (меня )?с менеджер|перезвоните", re.I)
QSTART = re.compile(r"^\s*(да|ок|ага|хорошо)?[,.\s]*(а|и|ну|скажите|подскажите)?[,\s]*"
                    r"(как|сколько|когда|где|что|почему|зачем|можно|какой|какая|какие|каким|"
                    r"нужно ли|надо ли|есть ли|будет ли)\b", re.I)
LATER = re.compile(r"позже|попозже|потом|завтра|не сейчас|вечером|на днях|как будет|когда будет|"
                   r"чуть позже|сейчас нет|нет под рукой|не дома", re.I)
SAFE_REPLY = re.compile(r"\d|€|евро|eur|гарант|бесплатн|скидк", re.I)
TAKEME = re.compile(r"без разниц|где скаж|решай|не важно|неважно|люб(ая|ую|ое)|сами реш|на ваше усмотр", re.I)
RESTART = re.compile(r"начать заново|начн[её]м заново|с начала|другой клиент|спочатку", re.I)

# тема вопроса без LLM: регэкспы, которые раньше лежали без дела
TOPIC_RX = [
    ("price", PRICEQ),
    ("diff", re.compile(r"разниц|почему дороже|где дешевле|дешевле всего", re.I)),
    ("scam", SCAM),
    ("refund", REFUND),
    ("noexam", NOEXAM),
    ("orig", ORIG),
    ("registry", REGISTRY),
    ("exchange", EXCHANGE),
    ("guarantee", GUARANTEE),
    ("med", MED),
    ("contract", CONTRACT),
    ("paystage", PAYSTAGE),
    ("payhow", re.compile(r"как платить|куда платить|на карту|переводом|способы оплаты", re.I)),
    ("reqs", REQS),
    ("docsq", DOCSQ),
    ("terms", TERMS),
    ("hours", re.compile(r"во сколько|до скольки|режим работ|график работ|часы работ|в какое время|выходн", re.I)),
    ("call", re.compile(r"позвон|созвон|по телефону|голосом|набер", re.I)),
    ("who", re.compile(r"кто вы|кто такие|что за (фирм|контор|компан)|есть офис|ваш офис", re.I)),
    ("kids", re.compile(r"ребён|ребен|дет(и|ям|ей|ский)|подрост|сын|дочь|дочер", re.I)),
    ("friend", FRIEND),
    ("referral", REFERRAL),
    ("lang", re.compile(r"на русском|по-русски|какой язык", re.I)),
    ("included", re.compile(r"что входит|что включ", re.I)),
    ("eu", re.compile(r"в европе|по европе|в других странах", re.I)),
    ("stazh", re.compile(r"стаж", re.I)),
    ("fail", re.compile(r"не сдам|если не сдаст", re.I)),
    ("value", re.compile(r"что я получа|какие права", re.I)),
]

FIELDS = ("country", "basis", "has", "lic", "cats", "age", "exp", "target", "geo", "phone")
RATE, FLOOD_SAID = {}, {}

ACK = {"country": "Записала.", "basis": "Поняла.", "has": "Приняла.", "lic": "Записала.",
       "cats": "Поняла.", "age": "Приняла.", "exp": "Поняла.", "target": "Записала.",
       "geo": "Записала.", "phone": "Записала номер."}

WARN21 = "Учтите: на C и D берут с 21. Можно сначала B, потом профессиональную — так быстрее."


def warn21(l):
    """Категория C или D при возрасте меньше 21: предупредить один раз, но не блокировать."""
    try:
        age = int(l.get("age") or 0)
    except (TypeError, ValueError):
        return False
    if not age or age >= 21:
        return False
    return bool(re.search(r"[CD]", str(l.get("cats") or "")))


def topic_of(t):
    for name, rx in TOPIC_RX:
        if rx.search(t):
            return name
    return None


ORDER = list(C.ORDER)
if "lic" not in ORDER and "has" in ORDER:            # страна текущих прав — сразу после «права есть?»
    ORDER.insert(ORDER.index("has") + 1, "lic")
ASK_LIC = "Какой страны у вас права сейчас — украинские, польские, немецкие или другие?"
if "lic" not in C.ASK:
    C.ASK["lic"] = ASK_LIC

ENUM_COUNTRY = {"PL", "DE", "LT", "RO", "MD", "UA", "BY", "KZ", "RU", "BE", "NL", "OTHER"}
ENUM_BASIS = {"vng", "pobyt", "cit", "par", "rez", "other"}
ENUM_CATS = {"A", "B", "C", "D", "CE", "B,C"}
ENUM_GEO = {"PL", "LT", "RO", "DE"}
ENUM_TARGET = {"DE", "BE", "NL", "PL", "LT", "RO"}
ENUM_LIC = ENUM_COUNTRY | {"BE", "NL"}
ALLOWED = {"country": {"country", "geo"}, "basis": {"basis"}, "has": {"has", "cats"},
           "cats": {"cats", "has"}, "age": {"age"}, "exp": {"exp"},
           "target": {"target", "geo"}, "geo": {"geo"}, "phone": {"phone"}}

GEO_OK = {"PL", "LT", "RO", "DE"}
LIC_ADJ = [("UA", re.compile(r"украинск|укр\b|українськ", re.I)),
           ("MD", re.compile(r"молдав|молдов", re.I)),
           ("BY", re.compile(r"белорус", re.I)),
           ("KZ", re.compile(r"казах", re.I)),
           ("RU", re.compile(r"российск|русск|рф\b", re.I))]
ADJ = [("DE", re.compile(r"немецк|германск", re.I)),
       ("LT", re.compile(r"литовск", re.I)),
       ("PL", re.compile(r"польск", re.I)),
       ("RO", re.compile(r"румынск", re.I))]
TARGET_EXTRA = ADJ + [("BE", re.compile(r"бельги|брюссел|антверпен", re.I)),
                      ("NL", re.compile(r"нидерланд|голланд|амстердам|роттердам", re.I))]

LOCKS, SEEN = {}, {}
SEEN_TTL = 600


def human_on(l):
    h = l.get("human_until") or 0
    return l.get("status") == "human" and (h == 0 or time.time() < h)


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


def dedupe_reply(uid, texts):
    if not texts:
        return texts
    try:
        rows = db.transcript(uid)
    except Exception:
        return texts
    last = ""
    for r in reversed(rows):
        if (r.get("who") or "") in ("b", "bot"):
            last = (r.get("txt") or "").strip()
            break
    if not last or texts[-1].strip() != last or not last.endswith("?"):
        return texts
    tail = texts[-1].strip().split("\n\n")[-1]
    return texts[:-1] + ["Не расслышала — " + tail]


def clean(got):
    out = {}
    v = got.get("country")
    if isinstance(v, str) and v.upper() in ENUM_COUNTRY:
        out["country"] = v.upper()
    v = got.get("basis")
    if isinstance(v, str):
        k = v.strip().lower()
        if k not in ENUM_BASIS:
            k = next((code for rx, code in BASIS if re.search(rx, k, re.I)), None)
        if k in ENUM_BASIS:
            out["basis"] = k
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
    v = got.get("lic")
    if isinstance(v, str) and v.strip().upper() in ENUM_LIC:
        out["lic"] = v.strip().upper()
    v = got.get("target")
    if isinstance(v, str) and v.upper() in ENUM_TARGET:
        out["target"] = v.upper()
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
    lab = C.LAB.get(f) or (C.LAB.get("country") if f == "lic" else None) or {}
    r = lab.get(v, v)
    return str(r) if r not in (None, "") else "—"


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
    if (not l["phone"] or ov) and l["stage"] in ("commit", "phone", "confirm"):
        m = re.search(r"(\+?\d[\d\s\-()]{8,})", t)
        if m:
            l["phone"] = re.sub(r"[^\d+]", "", m.group(1))
    l["fix"] = 0


def confirm_text(l):
    rows = [("страна проживания", "country"), ("статус", "basis"), ("права", "has"),
            ("права выданы", "lic"),
            ("категория", "cats"), ("возраст", "age"), ("стаж", "exp"),
            ("страна выдачи", "target"), ("оформление", "geo"), ("телефон", "phone")]
    out = ["Проверю, что записала:"]
    for name, k in rows:
        v = l[k]
        if v is not None and v != "":
            out.append("· " + name + " — " + lbl(k, v))
    call = (getattr(C, "TXT", {}) or {}).get("call")
    out += ["", call, "", "Всё верно?"] if call else ["", "Всё верно?"]
    return "\n".join(out)


def price_text(l):
    c = l["geo"] or l["country"]
    p = str(C.PRICE.get(c, C.PRICE.get("OTHER", "")) or "").strip()
    name = lbl("geo", c) if l["geo"] else lbl("country", c)
    if not p:   # в config пустая строка = цену называет менеджер
        s = ("Стоимость для вашего варианта (" + name + ") точно назовёт менеджер — "
             "она зависит от деталей оформления.")
        if prof(l):
            s += " Профессиональная категория считается отдельно, от 6500 € по Германии."
        return s
    s = "По оформлению (" + name + "): " + p + " €."
    if "–" in p or "-" in p:
        s += " Вилка зависит от школы и города, точную назовёт менеджер."
    else:
        s += " Это полная сумма под ключ — школа, экзамен, оформление, доставка."
    s += " Больше ничего не доплачиваете."
    if prof(l):
        s += " Профессиональная категория считается отдельно, от 6500 € по Германии."
    return s


def advance(l):
    cur = l["stage"]
    if cur not in ORDER:
        cur = "country"
    skip_target = cur == "target" and l.get("country") not in ("DE", "BE", "NL") and not l.get("target")
    empty = cur in FIELDS and (l[cur] is None or l[cur] == "")
    need = (cur in ("age", "exp") and not prof(l)) or (cur == "lic" and l.get("has") != 1)
    if empty and not need and not skip_target:
        return [C.ASK[cur]]
    for s in ORDER[ORDER.index(cur) + 1:]:
        if s in ("age", "exp") and not prof(l):
            continue
        if s == "lic" and l.get("has") != 1:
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


def step_regex(cur, t):
    if cur == "geo":
        for v, rx in GEOP + ADJ:
            if rx.search(t):
                return v
        for v, rx in COUNTRY:
            if v in GEO_OK and re.search(rx, t, re.I):
                return v
    if cur in ("country", "lic") and re.search(r"^\s*друг(ая|ой|ие)", t, re.I):
        return "OTHER"
    if cur == "country":
        for v, rx in COUNTRY + [(c, r.pattern) for c, r in TARGET_EXTRA if c in ("BE", "NL")]:
            if re.search(rx, t, re.I):
                return v
    if cur == "target":
        for v, rx in TARGET_EXTRA:
            if rx.search(t):
                return v
        for v, rx in COUNTRY:
            if v in ENUM_TARGET and re.search(rx, t, re.I):
                return v
    if cur == "lic":
        for v, rx in LIC_ADJ + TARGET_EXTRA:
            if rx.search(t):
                return v
        for v, rx in COUNTRY:
            if re.search(rx, t, re.I):
                return v
    if cur == "basis":
        for rx, v in BASIS:
            if re.search(rx, t, re.I):
                return v
    short = len(t.split()) <= 3
    if cur == "has" and short:
        if re.match(r"^\s*(нет|неа|нема|не[тм]у|пока нет|только собира|собира)", t, re.I) or NO_LIC.search(t):
            return 0
        if re.match(r"^\s*(да|есть|имеются|є)\b", t, re.I) or YES_LIC.search(t):
            return 1
    if cur == "cats" and short:
        return cats_from(t)
    return None


def last_bot_texts(uid, n=3):
    try:
        rows = [r.get("txt") or "" for r in db.transcript(uid) if (r.get("who") or "") in ("b", "bot")]
        return rows[-n:]
    except Exception:
        return []


def follow_up(uid, back):
    """Не повторяем вопрос шага после каждого ответа:
    1-й раз — полностью, 2-й — коротко (только сам вопрос), дальше — не повторяем."""
    q = (back or "").strip()
    if not q:
        return ""
    m = re.search(r"[^.?!\n]*\?", q)
    short = m.group(0).strip() if m else q
    seen_n = sum(1 for t in last_bot_texts(uid) if short in t)
    if seen_n == 0:
        return q
    if seen_n == 1:
        return short
    return ""


def overlaps(a, b, k=0.4):
    """Ответ модели повторяет готовый текст? (доля общих слов от 4 букв)"""
    wa = set(re.findall(r"\w{4,}", (a or "").lower()))
    wb = set(re.findall(r"\w{4,}", (b or "").lower()))
    return bool(wa) and len(wa & wb) / len(wa) >= k


def numbers_ok(text, facts):
    nums = re.findall(r"\d+", (text or "").replace(" ", ""))
    src = re.sub(r"\s", "", facts or "")
    return all(n in src for n in nums)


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


async def reply_to_question(l, question, topic, low, hist):
    """Ответ на вопрос клиента: цена → свои тексты → база знаний через LLM."""
    if topic == "price":
        if l["geo"]:
            l["price_sent"] = 1
            return price_text(l)
        return "Цена зависит от страны оформления — назову точно, как только определимся."
    if topic and topic in C.TXT:
        return C.TXT[topic]
    kb = "\n".join("В: " + (r.get("q") or "") + "\nО: " + (r.get("a") or "")
                   for r in db.kb_all())
    facts = (kb + "\n" if kb else "") + "\n".join(str(x) for x in C.TXT.values())
    if l["price_sent"]:
        facts = price_text(l) + "\n" + facts
    ans = await ai.answer(question, l, facts, hist)
    if not numbers_ok(ans, facts):
        logging.warning("answer: invented numbers: %s", ans)
        ans = "Уточню у коллеги и вернусь с точным ответом."
    return ans or db.kb_find(low) or ""


async def answer(l, t):
    low = t.lower().strip()
    uid = l["uid"]
    cur = l["stage"]

    if not low:
        return [C.ASK.get(cur, "")]

    if cur == "hello":
        l["stage"] = cur = "country"
        if re.search(r"пропуст|без номера|не хочу|не дам|не буду|позже|потом", low):
            return ["Хорошо, без проблем.\n\n" + C.ASK["country"]]
        m_ph = re.search(r"(\+?\d[\d\s\-()]{8,})", t)
        if m_ph and 9 <= len(re.sub(r"\D", "", m_ph.group(1))) <= 15:
            l["phone"] = re.sub(r"[^\d+]", "", m_ph.group(1))
            return ["Спасибо, записала номер.\n\nТеперь пара вопросов. " + C.ASK["country"]]
        # клиент сразу пишет по делу («я из Германии», «сколько стоит?») — идём дальше как обычно

    if RESTART.search(low) and len(low.split()) <= 4:
        db.reset(uid)
        l.update(db.get(uid))
        return [C.ASK["country"]]

    if HANDOFF.search(low) and cur not in ("done", "handoff"):
        l["stage"] = "handoff"
        return ["__handoff__"]

    before = {k: l[k] for k in FIELDS}
    was_fix = bool(l["fix"])
    allowed = sorted(FIELDS)
    hist = []
    data = None
    if (ai.enabled() and cur not in ("done", "handoff", "price")
            and ai.healthy() and ai.allow(uid)):
        hist = ai.history(uid, skip_last=True)
        try:
            await bot.send_chat_action(uid, "typing")
        except Exception:
            pass
        data = await ai.extract(t[:1200], l, cur, allowed, hist)

    question = ""
    topic = None
    reply = ""
    if data:
        for f, v in clean(data.get("fields") or {}).items():
            if l.get(f) in (None, "") or was_fix:
                l[f] = v
        if was_fix:
            l["fix"] = 0
        question = (data.get("question") or "").strip()
        topic = data.get("topic")
        reply = (data.get("reply") or "").strip()
        if data.get("wants_human") and cur not in ("done", "handoff"):
            l["stage"] = "handoff"
            return ["__handoff__"]
        if cur in FIELDS and l.get(cur) in (None, ""):
            v = step_regex(cur, t)
            if v is not None:
                l[cur] = v
        m_ph = re.search(r"(\+?\d[\d\s\-()]{8,})", t)
        if m_ph and not l["phone"] and cur in ("commit", "phone", "confirm"):
            l["phone"] = re.sub(r"[^\d+]", "", m_ph.group(1))
    else:
        parse(l, t)
        # без LLM — та же подстраховка для текущего шага («да», «нет», «ВНЖ», «B»)
        if cur in FIELDS and l.get(cur) in (None, ""):
            v = step_regex(cur, t)
            if v is not None:
                l[cur] = v

    found = {k: l[k] for k in FIELDS if l[k] != before[k]}
    step_done = cur in FIELDS and before.get(cur) in (None, "") and l.get(cur) not in (None, "")
    if step_done and "?" not in t:
        question, topic = "", None
    ack = ACK.get(cur, "") if step_done else ""
    # модель не всегда помечает вопрос — знак «?» надёжнее
    if not question and ("?" in t or QSTART.search(low)) and not (step_done and len(t.split()) <= 2):
        question = t.strip()
    # тема: от LLM, а если её нет — по регэкспам
    if not topic and question:
        topic = topic_of(low)
    hit = bool(found) or (data is None and stage_hit(l, t))

    pre = ""
    if THANKS.search(low):
        pre = "Пожалуйста."
    elif GREET.search(low) and cur == "country":
        pre = "Здравствуйте!"
    if warn21(l) and not l.get("warn21_sent"):
        l["warn21_sent"] = 1
        pre = (pre + "\n\n" + WARN21) if pre else WARN21

    if cur == "confirm" and was_fix:
        return [confirm_text(l)]

    if cur == "confirm":
        if NOPE.search(low) or re.search(r"не верно|исправ", low):
            if data:
                for f, v in clean(data.get("fields") or {}).items():
                    l[f] = v
            else:
                l["fix"] = 1
                parse(l, t)
            if any(l[k] != before[k] for k in FIELDS):
                l["fix"] = 0
                return [confirm_text(l)]
            l["fix"] = 1
            return ["Что поправить?"]
        concrete = bool(question) and (QSTART.search(low) or not re.search(r"вопрос|\bно\b|уточн", low))
        if YES.search(low) and not concrete and re.search(r"\?|вопрос|\bно\b|уточн", low):
            return ["Конечно, спрашивайте — отвечу. А когда всё будет понятно, напишите «да»."]
        if YES.search(low):
            l["price_sent"] = 1
            l["stage"] = "ask" if "ask" in ORDER else "commit"
            price = price_text(l)
            value = (C.TXT.get("value") or "").strip()
            parts = ["Отлично, всё записала 👍"] + ([value] if value else []) + [price]
            if concrete and topic not in ("price",):
                ans = await reply_to_question(l, question, topic, low, hist)
                # не дублируем: если ответ пересказывает уже сказанное — пропускаем
                if ans and not overlaps(ans, " ".join(parts)):
                    parts.append(ans)
            parts.append(C.ASK.get(l["stage"]) or "Что-то ещё уточнить — или оформляем?")
            return ["\n\n".join(parts)]

    # «Что-то ещё уточнить — или оформляем?» / «Тогда оформляем?»
    if cur in ("ask", "commit") and not question:
        if PAUSE.search(low) and "pause" in C.TXT:
            l["miss"] = 0
            return [C.TXT["pause"]]
        if (YES.search(low) or READY.search(low)) and not PAUSE.search(low):
            l["stage"] = "commit"
            cur = "commit"
        elif cur == "ask":
            return advance(l) or [C.ASK.get("commit", "Тогда оформляем?")]

    if cur == "commit" and (YES.search(low) or READY.search(low)) and not PAUSE.search(low):
        if l["phone"]:
            return advance(l) or ["Спасибо, всё записала."]
        l["stage"] = "phone"
        return [C.ASK["phone"]]

    if cur == "geo" and not l.get("geo") and TAKEME.search(low) and not question:
        l["geo"] = "PL"
        l["miss"] = 0
        return ["\n\n".join(["Тогда предложу Польшу — дешевле и быстрее всего."] + advance(l))]

    if cur == "docs" and not question:
        left = 3 - (l["docs"] or 0)
        if left <= 0:
            return ["Все документы уже получила — менеджер скоро напишет."]
        l["miss"] = 0
        if LATER.search(low):
            return ["Конечно, без спешки — присылайте, когда будет удобно. "
                    "Если появятся вопросы, пишите, я на связи 🙂"]
        if reply and "?" not in reply and not SAFE_REPLY.search(reply):
            return [reply + "\n\nДокументы можно прислать в любой момент."]
        soft = ("Хорошо 🙂 Документы можно прислать в любой момент (фото или файлом), "
                "а если есть вопросы — спрашивайте.")
        try:
            last = next((r.get("txt") or "" for r in reversed(db.transcript(uid))
                         if (r.get("who") or "") in ("b", "bot")), "")
        except Exception:
            last = ""
        return ["👍" if last.strip() in (soft, "👍") else soft]

    nxt = []
    if hit:
        l["miss"] = 0
        nxt = advance(l)
    else:
        q0 = C.ASK.get(cur)
        if q0:
            nxt = [q0]

    back = ("\n\n" + "\n\n".join(nxt)) if nxt else ""
    if not back and cur == "confirm":
        back = "\n\nЕсли по данным всё верно — напишите «да»."
    if cur == "docs":
        back = ""          # на этапе документов не напоминаем после каждого ответа
        if LATER.search(low):
            pre = (pre + "\n\n" if pre else "") + "Конечно, присылайте документы, когда будет удобно."

    if topic == "pause" and not question and "pause" in C.TXT:
        l["miss"] = 0
        return [C.TXT["pause"]]

    if question:
        ans = await reply_to_question(l, question, topic, low, hist)
        if not ans:
            logging.warning("no answer for question: %r", question)
            ans = "Хороший вопрос — уточню у коллеги и вернусь с ответом."
        if ans:
            parts = [x for x in (pre, ack, ans) if x]
            fu = follow_up(uid, back) if not ack else back.strip()
            if fu:
                parts.append(fu)
            l["miss"] = 0
            return ["\n\n".join(parts)]

    if hit:
        parts = [x for x in (pre, ack) if x]
        if nxt:
            parts.extend(nxt)
        return ["\n\n".join(parts)] if parts else [C.ASK.get(cur, "")]

    if reply and "?" not in reply and not SAFE_REPLY.search(reply):
        l["miss"] = 0
        fu = follow_up(uid, back)
        return [reply + ("\n\n" + fu if fu else "")]

    l["miss"] = (l["miss"] or 0) + 1
    if l["miss"] >= 3:
        l["stage"] = "handoff"
        return ["__handoff__"]
    m0 = C.META.get(cur, "")
    return [m0 if m0 else (back.strip() or C.ASK.get(cur, ""))]


def card(l):
    rows = [("ID", l["uid"]), ("Имя", l.get("name")), ("Юзер", l.get("uname")),
            ("страна", lbl("country", l["country"]) if l["country"] else None),
            ("статус", lbl("basis", l["basis"]) if l["basis"] else None),
            ("права", ("есть" if l["has"] == 1 else "нет") if l["has"] is not None else None),
            ("права выданы", lbl("lic", l["lic"]) if l.get("lic") else None),
            ("категория", l["cats"]), ("возраст", l["age"]), ("стаж", l["exp"]),
            ("выдача", lbl("target", l["target"]) if l["target"] else None),
            ("оформление", lbl("geo", l["geo"]) if l["geo"] else None), ("телефон", l.get("phone"))]
    return "ЛИД\n" + "\n".join(str(a) + ": " + str(b) for a, b in rows if b not in (None, ""))


bot = Bot(C.BOT_TOKEN, default=DefaultBotProperties(parse_mode=None))
dp = Dispatcher()

phone_kb = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text="Отправить номер", request_contact=True)]],
    resize_keyboard=True, one_time_keyboard=True)

DEFAULT_OPT = {}
USE_OPT_BUTTONS = False   # кнопки-варианты из config.OPT выключены; кнопка «номер» остаётся


def kb_for(stage):
    """Кнопки-подсказки для текущего шага из C.OPT (клиент может и написать текстом)."""
    if stage == "phone":
        return phone_kb
    rows = DEFAULT_OPT.get(stage) if USE_OPT_BUTTONS else None
    if USE_OPT_BUTTONS and not rows:
        rows = (getattr(C, "OPT", None) or {}).get(stage)
    if not rows:
        return ReplyKeyboardRemove()
    return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=str(x)) for x in row] for row in rows],
                               resize_keyboard=True, one_time_keyboard=True)


hello_kb = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text="📱 Поделиться номером", request_contact=True)]],
    resize_keyboard=True, one_time_keyboard=True)

HELLO_TEXT = ("Здравствуйте! Меня зовут Юлия, Европейский центр 👋\n\n"
              "Помогу подобрать, как вам получить права в ЕС — это займёт 2–3 минуты.\n\n"
              "Чтобы менеджер не потерял вашу заявку, если переписка прервётся, "
              "оставьте номер — это одна кнопка ниже 👇 Звонить без вашего согласия не будем.")


async def start_hello(m, uid, sim=None):
    """Новый диалог: сброс анкеты и первый шаг — номер (по желанию)."""
    if sim is None:
        db.reset(uid)
    else:
        db.reset(uid, sim=sim)
    l = db.get(uid)
    l["stage"] = "hello"
    db.save(l)
    await say(m, HELLO_TEXT, hello_kb)


async def say(m, text, markup=None):
    await m.answer(text, reply_markup=markup)
    try:
        db.log(m.chat.id, "b", text)
    except Exception:
        pass


async def send_all(m, texts, markup=None):
    texts = [t for t in texts if t and str(t).strip()]
    for i, t in enumerate(texts):
        await say(m, t, markup if i == len(texts) - 1 else None)
        await asyncio.sleep(0.3)


async def do_handoff(m, l):
    l["stage"] = "handoff"
    l["status"] = "human"
    l["human_until"] = int(time.time()) + 24 * 3600
    db.save(l)
    try:
        await bot.send_message(C.MANAGER_CHAT_ID or C.OWNER_ID,
                               ("ТЕСТ · " if l.get("sim") else "") + card(l))
    except Exception as e:
        logging.warning("handoff: %s", e)
    await say(m, "Передаю менеджеру — она свяжется и подтвердит детали.")


@dp.message(Command("debug"))
async def on_debug(m: Message):
    if m.from_user.id != C.OWNER_ID:
        return
    l = db.get(m.from_user.id)
    await m.answer("stage=" + str(l["stage"]) + " country=" + str(l["country"]) +
                   " has=" + str(l["has"]) + " cats=" + str(l["cats"]) + " geo=" + str(l["geo"]) +
                   " miss=" + str(l["miss"]) + " fix=" + str(l["fix"]) +
                   " w21=" + str(l.get("warn21_sent")) +
                   " status=" + str(l["status"]) + " until=" + str(l["human_until"]) +
                   " sim=" + str(l["sim"]))


async def save_photo(m, uid):
    if (m.photo[-1].file_size or 0) > 12 * 1024 * 1024:
        return None
    d = os.path.join(C.DATA_DIR, "files", str(uid))
    os.makedirs(d, exist_ok=True)
    f = await bot.get_file(m.photo[-1].file_id)
    raw = await bot.download_file(f.file_path)
    img = Image.open(raw).convert("RGB")
    img.thumbnail((1600, 1600))
    path = os.path.join(d, str(int(time.time())) + ".jpg")
    img.save(path, "JPEG", quality=75, optimize=True)
    return path


@dp.message(CommandStart(), F.chat.type == "private")
async def on_start(m: Message):
    l = db.get(m.from_user.id)
    db.log(m.from_user.id, "u", "/start")
    db.touch_stage(m.from_user.id, l["stage"])
    filled = sum(1 for k in FIELDS if l.get(k) not in (None, ""))

    if human_on(l):
        await say(m, "Здравствуйте! Мы уже в диалоге — менеджер ответит вам здесь же.")
        return
    if filled == 0:
        await start_hello(m, m.from_user.id)
        return
    if l["stage"] in ("done", "handoff"):
        await say(m, "Здравствуйте! Заявка уже принята в работу, менеджер свяжется. "
                     "Если нужно что-то добавить — напишите здесь.")
        return
    if l["stage"] == "hello":
        await say(m, HELLO_TEXT, hello_kb)
        return
    await say(m, "Здравствуйте! Продолжим с того места, где остановились.")
    await say(m, C.ASK.get(l["stage"], C.ASK["country"]), kb_for(l["stage"]))


@dp.message(Command("ai"))
async def on_ai(m: Message):
    if m.from_user.id != C.OWNER_ID:
        return
    await m.answer(await ai.diagnose(m.from_user.id))


@dp.message(Command("sim"))
async def on_sim(m: Message):
    """Тестовый режим: пометить лид sim=1, чтобы заявка ушла с префиксом ТЕСТ."""
    db.get(m.from_user.id)
    await say(m, "Режим теста.")
    await start_hello(m, m.from_user.id, sim=1)


@dp.message(Command("reset"))
async def on_reset(m: Message):
    """Перезапуск диалога. Флаг теста сохраняется, чтобы тестер не выпадал из режима."""
    uid = m.from_user.id
    l = db.get(uid)
    sim = l.get("sim") or 0
    db.reset(uid, sim=sim)
    RATE.pop(uid, None)
    FLOOD_SAID.pop(uid, None)
    await say(m, "Сброшено.")
    await start_hello(m, uid, sim=sim)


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


@dp.message(F.photo, F.chat.type == "private")
async def on_photo(m: Message):
    uid = m.from_user.id
    async with lock_for(uid):
        if seen(uid, m.message_id):
            return
        mark(uid, m.message_id)
        l = db.get(uid)
        path = await save_photo(m, uid)
        if path:
            db.files_add(uid, path, "doc")
        if human_on(l):
            try:
                await bot.send_message(C.MANAGER_CHAT_ID or C.OWNER_ID,
                                       "Фото от " + (l.get("name") or str(uid)))
                await m.forward(C.MANAGER_CHAT_ID or C.OWNER_ID)
            except Exception:
                pass
            return
        if l["stage"] != "docs":
            await say(m, "Фото вижу.")
            return
        l["docs"] = (l["docs"] or 0) + 1
        if l["docs"] < 3:
            db.save(l)
            await say(m, "Приняла, " + str(l["docs"]) + "/3. Ещё " + str(3 - l["docs"]) + ".")
            return
        l["stage"] = "done"
        db.save(l)
        await say(m, "Все три на месте. Передаю менеджеру на проверку — она напишет по договору и оплате.")
        await do_handoff(m, l)


@dp.message(F.contact, F.chat.type == "private")
async def on_contact(m: Message):
    uid = m.from_user.id
    async with lock_for(uid):
        if seen(uid, m.message_id):
            return
        mark(uid, m.message_id)
        l = db.get(uid)
        if human_on(l):
            l["phone"] = re.sub(r"[^\d+]", "", m.contact.phone_number)
            db.save(l)
            try:
                await bot.send_message(C.MANAGER_CHAT_ID or C.OWNER_ID,
                                       "Номер от " + (l.get("name") or str(uid)) + ": " + l["phone"])
            except Exception:
                pass
            await say(m, "Записала номер, передала менеджеру.", ReplyKeyboardRemove())
            return
        if l["stage"] == "hello":
            l["phone"] = re.sub(r"[^\d+]", "", m.contact.phone_number)
            l["stage"] = "country"
            db.save(l)
            db.rescore(l)
            await say(m, "Спасибо, записала номер 🙌\n\nТеперь пара вопросов. " + C.ASK["country"],
                      kb_for("country"))
            return
        if l["stage"] != "phone":
            if not l.get("phone"):
                l["phone"] = re.sub(r"[^\d+]", "", m.contact.phone_number)
                db.save(l)
                db.rescore(l)
            await say(m, "Номер записала.", ReplyKeyboardRemove())
            return
        l["phone"] = re.sub(r"[^\d+]", "", m.contact.phone_number)
        db.save(l)
        db.rescore(l)
        await say(m, "Записала номер.", ReplyKeyboardRemove())
        texts = advance(l)
        db.save(l)
        await send_all(m, texts, kb_for(l["stage"]))


@dp.message(F.document, F.chat.type == "private")
async def on_document(m: Message):
    uid = m.from_user.id
    async with lock_for(uid):
        if seen(uid, m.message_id):
            return
        mark(uid, m.message_id)
        l = db.get(uid)
        if human_on(l):
            try:
                await m.forward(C.MANAGER_CHAT_ID or C.OWNER_ID)
            except Exception:
                pass
            return
        doc = m.document
        if (doc.file_size or 0) > 19 * 1024 * 1024:
            await say(m, "Файл слишком большой — пришлите, пожалуйста, фото.")
            return
        try:
            d = os.path.join(C.DATA_DIR, "files", str(uid))
            os.makedirs(d, exist_ok=True)
            ext = os.path.splitext(doc.file_name or "")[1].lower()
            if ext not in (".pdf", ".jpg", ".jpeg", ".png", ".heic", ".webp"):
                ext = ".bin"
            path = os.path.join(d, str(int(time.time())) + "_" + str(m.message_id) + ext)
            await bot.download(doc, destination=path)
            db.files_add(uid, path, "doc")
        except Exception as e:
            logging.warning("document: %s", e)
        if l["stage"] != "docs":
            await say(m, "Файл получила.")
            return
        l["docs"] = (l["docs"] or 0) + 1
        if l["docs"] < 3:
            db.save(l)
            await say(m, "Приняла, " + str(l["docs"]) + "/3. Ещё " + str(3 - l["docs"]) + ".")
            return
        l["stage"] = "done"
        db.save(l)
        await say(m, "Все три на месте. Передаю менеджеру на проверку — она напишет по договору и оплате.")
        await do_handoff(m, l)


@dp.message(F.voice, F.chat.type == "private")
async def on_voice(m: Message):
    await say(m, C.TXT["voice"])


@dp.message(F.text, F.chat.type == "private")
async def on_text(m: Message):
    uid = m.from_user.id
    if seen(uid, m.message_id):
        return
    r = rl(uid)
    if r == "flood":
        if time.time() - FLOOD_SAID.get(uid, 0) > 45:
            FLOOD_SAID[uid] = time.time()
            await say(m, "Не успеваю — давайте по одному сообщению.")
        return
    async with lock_for(uid):
        if seen(uid, m.message_id):
            return
        mark(uid, m.message_id)
        l = db.get(uid)
        l["name"] = m.from_user.full_name
        l["uname"] = ("@" + m.from_user.username) if m.from_user.username else None
        db.log(uid, "u", m.text)
        if human_on(l):
            try:
                await bot.send_message(C.MANAGER_CHAT_ID or C.OWNER_ID,
                                       "Клиент " + (l.get("name") or str(uid)) + ": " + m.text)
            except Exception:
                pass
            return
        if l.get("status") == "human":
            l["status"] = "bot"
            l["human_until"] = 0
        if l["stage"] in ("handoff", "done"):
            l["status"] = "human"
            l["human_until"] = int(time.time()) + 24 * 3600
            db.save(l)
            try:
                await bot.send_message(C.MANAGER_CHAT_ID or C.OWNER_ID,
                                       "Клиент " + (l.get("name") or str(uid)) + " (" + str(uid) + "): " + m.text)
            except Exception:
                pass
            await say(m, "Передала ваше сообщение менеджеру — она ответит здесь.")
            return
        was_hello = l["stage"] == "hello"
        try:
            texts = await answer(l, m.text)
        except Exception:
            logging.exception("answer failed uid=%s", uid)
            if uid == C.OWNER_ID:
                import traceback
                texts = ["ERR " + traceback.format_exc()[-700:]]
            else:
                texts = ["Секунду, уточню и вернусь."]
        texts = dedupe_reply(uid, texts)
        db.save(l)
        if texts == ["__handoff__"]:
            await do_handoff(m, l)
            return
        kb = kb_for(l["stage"])
        await send_all(m, texts, kb)


@dp.message(F.chat.type == "private")
async def on_other(m: Message):
    l = db.get(m.from_user.id)
    if human_on(l):
        try:
            await m.forward(C.MANAGER_CHAT_ID or C.OWNER_ID)
        except Exception:
            pass
        return
    await say(m, "Я понимаю текст, фото и файлы. Напишите, пожалуйста, текстом.")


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
