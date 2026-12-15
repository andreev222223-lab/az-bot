"""admin.py — панель лидов в стиле amoCRM. FastAPI + HTTPBasic, троттлинг по IP.

Текстов здесь нет. База знаний наполняется из kb_seed.py.
Страницы: / (канбан по этапам), /list (список), /lead/{uid} (карточка),
/stats (аналитика), /kb (база знаний), /export.csv, /backup.
Фильтры (период, номер, статус, страна, этап, поиск) — через ?параметры, работают на /, /list, /stats, /export.csv.

Уведомления менеджеру: фоновая задача раз в 20 с ищет лидов, у которых появился номер,
и шлёт карточку в MANAGER_CHAT_ID через BOT_TOKEN. Кому уже отправили — хранится
в DATA_DIR/admin_notified.json (в базу бота ничего не пишется). При первом запуске
старые лиды с номером помечаются отправленными без рассылки.
Выключить: переменная NOTIFY_PHONE=0.
"""
import asyncio
import csv
import html
import io
import json
import logging
import os
import re
import secrets
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials

import config as C
import db
from kb_seed import KB

log = logging.getLogger("admin")
app = FastAPI(title="az-bot admin", docs_url=None, redoc_url=None)
security = HTTPBasic(auto_error=False)

MAX_FAILS = 8
LOCK_SEC = 600
FAILS = {}
REVIEWS = {}

ORDER = list(C.ORDER)
# Необязательно: в config.py можно задать STAGE_TITLES = {"geo": "Город", ...}
STAGE_TITLES = dict(getattr(C, "STAGE_TITLES", {}) or {})
STATUSES = ["bot", "new", "active", "handoff", "done", "dead"]
STATUS_TITLES = {"bot": "бот", "new": "новый", "active": "в работе", "handoff": "передан",
                 "done": "успешно", "dead": "закрыт"}
COL_COLORS = ["#99ccff", "#ffff99", "#ffcc66", "#ff9966", "#ccff66", "#87f2c0",
              "#f9deff", "#deff81", "#ffc8c8", "#c1e0ff"]
CARDS_PER_COL = 60

try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo(os.getenv("ADMIN_TZ", "Europe/Kyiv"))
except Exception:  # в образе нет tzdata
    TZ = timezone(timedelta(hours=2))

PERIODS = [("all", "За всё время"), ("today", "Сегодня"), ("yesterday", "Вчера"),
           ("7d", "Последние 7 дней"), ("30d", "Последние 30 дней"), ("custom", "Свой период")]
EMPTY_F = {"q": "", "period": "all", "from": "", "to": "", "by": "created", "phone": "",
           "status": [], "country": "", "stage": "", "sort": ""}


# ---------------------------------------------------------------- утилиты

def _esc(x):
    return html.escape("" if x is None else str(x))


def _d(row):
    try:
        return dict(row)
    except Exception:
        return {}


def _epoch(x):
    """Секунды UTC из числа (сек/мс) или строки ISO/'YYYY-MM-DD HH:MM:SS'. None, если не разобрать."""
    if x is None or x == "":
        return None
    if isinstance(x, (int, float)):
        return float(x) / 1000 if x > 1e11 else float(x)
    s = str(x).strip()
    try:
        v = float(s)
        return v / 1000 if v > 1e11 else v
    except ValueError:
        pass
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def _ts(x, short=False):
    e = _epoch(x)
    if e is None:
        return str(x)[:16] if x else ""
    dt = datetime.fromtimestamp(e, TZ)
    today = datetime.now(TZ).date()
    if dt.date() == today:
        return ("сегодня " if not short else "") + dt.strftime("%H:%M")
    if dt.date() == today - timedelta(days=1):
        return "вчера " + dt.strftime("%H:%M")
    if dt.year != today.year:
        return dt.strftime("%d.%m.%Y")
    return dt.strftime("%d.%m %H:%M")


def _stage_title(s):
    return STAGE_TITLES.get(s, s or "без этапа")


def _plural(n, one, few, many):
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def _n(n, one, few, many):
    return f"{n} {_plural(n, one, few, many)}"


def _has_phone(d):
    return len(re.sub(r"\D", "", str(d.get("phone") or ""))) >= 7


def _status(d):
    return (d.get("status") or "bot").lower()


def _who(d):
    return d.get("name") or (("@" + d["uname"]) if d.get("uname") else "") or str(d.get("uid") or "—")


def _pct(a, b):
    return f"{round(100 * a / b)}%" if b else "—"


# ---------------------------------------------------------------- доступ

def _fail(ip):
    rec = FAILS.setdefault(ip, [0, 0.0])
    rec[0] += 1
    if rec[0] >= MAX_FAILS:
        rec[1] = time.time() + LOCK_SEC


def auth(request: Request, cred: HTTPBasicCredentials | None = Depends(security)):
    if not C.ADMIN_PASS:
        raise HTTPException(503, "ADMIN_PASS не задан — вход закрыт")
    ip = request.client.host if request.client else "?"
    rec = FAILS.get(ip)
    if rec and rec[1] > time.time():
        raise HTTPException(429, "слишком много попыток, подожди %d с" % int(rec[1] - time.time()))
    if cred is None:
        _fail(ip)
        raise HTTPException(401, "нужен пароль", headers={"WWW-Authenticate": 'Basic realm="az-bot"'})
    if not (secrets.compare_digest(cred.username.encode(), C.ADMIN_USER.encode())
            and secrets.compare_digest(cred.password.encode(), C.ADMIN_PASS.encode())):
        _fail(ip)
        raise HTTPException(401, "неверный пароль", headers={"WWW-Authenticate": 'Basic realm="az-bot"'})
    FAILS.pop(ip, None)
    return True


# ---------------------------------------------------------------- данные и фильтры

def _all_leads():
    c = db.conn()
    leads = [_d(r) for r in c.execute("SELECT * FROM leads ORDER BY updated DESC").fetchall()]
    try:
        counts = {r[0]: r[1] for r in c.execute("SELECT uid, COUNT(*) FROM log GROUP BY uid")}
    except sqlite3.OperationalError:
        counts = {}
    return leads, counts


def _filters(request):
    q = request.query_params
    f = dict(EMPTY_F)
    for k in ("q", "period", "from", "to", "by", "phone", "country", "stage", "sort"):
        f[k] = (q.get(k) or "").strip()
    f["period"] = f["period"] if f["period"] in dict(PERIODS) else "all"
    f["by"] = f["by"] if f["by"] in ("created", "updated") else "created"
    f["phone"] = f["phone"] if f["phone"] in ("yes", "no") else ""
    f["status"] = [s for s in q.getlist("status") if s]
    return f


def _range(f):
    now = datetime.now(TZ)
    d0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    p = f["period"]
    if p == "today":
        return d0.timestamp(), None
    if p == "yesterday":
        return (d0 - timedelta(days=1)).timestamp(), d0.timestamp()
    if p == "7d":
        return (d0 - timedelta(days=6)).timestamp(), None
    if p == "30d":
        return (d0 - timedelta(days=29)).timestamp(), None
    if p == "custom":
        a = b = None
        try:
            a = datetime.strptime(f["from"], "%Y-%m-%d").replace(tzinfo=TZ).timestamp()
        except ValueError:
            pass
        try:
            b = (datetime.strptime(f["to"], "%Y-%m-%d").replace(tzinfo=TZ) + timedelta(days=1)).timestamp()
        except ValueError:
            pass
        return a, b
    return None, None


def _search_text(d):
    parts = [d.get("uid"), d.get("name"), d.get("uname"), d.get("phone"), d.get("country"), d.get("geo"),
             d.get("stage"), _stage_title(d.get("stage")), d.get("status"), STATUS_TITLES.get(_status(d))]
    return " ".join(str(x) for x in parts if x).lower()


def _apply(leads, f, ignore=()):
    a, b = (None, None) if "period" in ignore else _range(f)
    out = []
    for d in leads:
        if "phone" not in ignore:
            if f["phone"] == "yes" and not _has_phone(d):
                continue
            if f["phone"] == "no" and _has_phone(d):
                continue
        if "status" not in ignore and f["status"] and _status(d) not in f["status"]:
            continue
        if f["country"] and (d.get("country") or "") != f["country"]:
            continue
        if "stage" not in ignore and f["stage"] and (d.get("stage") or "") != f["stage"]:
            continue
        if a or b:
            e = _epoch(d.get(f["by"]) or d.get("created") or d.get("updated"))
            if e is None or (a and e < a) or (b and e >= b):
                continue
        if f["q"] and f["q"].lower() not in _search_text(d):
            continue
        out.append(d)
    return out


def _qs(f, **over):
    g = dict(f)
    g.update(over)
    items = []
    for k in ("q", "period", "from", "to", "by", "phone", "stage", "country", "sort"):
        v = g.get(k) or ""
        if not v or (k == "period" and v == "all") or (k == "by" and v == "created"):
            continue
        if k in ("from", "to") and g.get("period") != "custom":
            continue
        items.append((k, v))
    for s in g.get("status") or []:
        items.append(("status", s))
    return ("?" + urlencode(items)) if items else ""


def _all_stages(leads):
    st = list(ORDER)
    for d in leads:
        s = d.get("stage") or ""
        if s not in st:
            st.append(s)
    return st


# ---------------------------------------------------------------- оформление

ICONS = {
    "board": '<rect x="3" y="4" width="5" height="16" rx="1"/><rect x="10" y="4" width="5" height="11" rx="1"/>'
             '<rect x="17" y="4" width="4" height="7" rx="1"/>',
    "list": '<path d="M9 6h12M9 12h12M9 18h12"/><circle cx="4.5" cy="6" r="1.2"/><circle cx="4.5" cy="12" r="1.2"/>'
            '<circle cx="4.5" cy="18" r="1.2"/>',
    "stats": '<path d="M3 20h18"/><path d="M4 16l5-6 4 3 7-8"/><circle cx="20" cy="5" r="1.2"/>',
    "kb": '<path d="M5 4.5A1.5 1.5 0 0 1 6.5 3H19v15H6.5A1.5 1.5 0 0 0 5 19.5z"/><path d="M5 19.5A1.5 1.5 0 0 0 6.5 21H19"/>'
          '<path d="M9 7.5h6"/>',
    "csv": '<path d="M12 4v11"/><path d="M7.5 10.5 12 15l4.5-4.5"/><path d="M4 20h16"/>',
    "backup": '<ellipse cx="12" cy="6" rx="7.5" ry="2.8"/><path d="M4.5 6v6c0 1.5 3.4 2.8 7.5 2.8s7.5-1.3 7.5-2.8V6"/>'
              '<path d="M4.5 12v6c0 1.5 3.4 2.8 7.5 2.8s7.5-1.3 7.5-2.8v-6"/>',
    "search": '<circle cx="10.5" cy="10.5" r="6"/><path d="m15 15 5 5"/>',
    "phone": '<path d="M5 4h3.5l1.5 4-2 1.5a11 11 0 0 0 6.5 6.5l1.5-2 4 1.5V19a1.5 1.5 0 0 1-1.6 1.5A16 16 0 0 1 3.5 5.6 1.5 1.5 0 0 1 5 4z"/>',
    "nophone": '<path d="M5 4h3.5l1.5 4-2 1.5a11 11 0 0 0 6.5 6.5l1.5-2 4 1.5V19a1.5 1.5 0 0 1-1.6 1.5A16 16 0 0 1 3.5 5.6 1.5 1.5 0 0 1 5 4z"/><path d="M3 3l18 18"/>',
    "tg": '<path d="M21 4 3 11l6 2 2 6 3-4 5 4z"/><path d="m9 13 8-6"/>',
    "copy": '<rect x="8" y="8" width="12" height="12" rx="1.5"/><path d="M16 8V5.5A1.5 1.5 0 0 0 14.5 4h-9A1.5 1.5 0 0 0 4 5.5v9A1.5 1.5 0 0 0 5.5 16H8"/>',
    "price": '<path d="M3 12V4.5A1.5 1.5 0 0 1 4.5 3H12l9 9-9 9z"/><circle cx="7.5" cy="7.5" r="1.4"/>',
    "logs": '<path d="M5 4h14v16H5z"/><path d="M8 8h8M8 12h8M8 16h5"/>',
    "bell": '<path d="M6 16V11a6 6 0 0 1 12 0v5l1.5 2h-15z"/><path d="M10 20a2 2 0 0 0 4 0"/>',
}


def _icon(name, cls=""):
    return f'<svg class="i {cls}" viewBox="0 0 24 24" aria-hidden="true">{ICONS[name]}</svg>'


CSS = """
*{box-sizing:border-box}
body{margin:0;background:#fff;color:#313942;font:13px/1.4 "PT Sans",Arial,sans-serif}
a{color:#1375ab;text-decoration:none}a:hover{text-decoration:underline}
.i{width:28px;height:28px;fill:none;stroke:currentColor;stroke-width:1.5;stroke-linecap:round;stroke-linejoin:round;flex:none}
.side{position:fixed;left:0;top:0;bottom:0;width:78px;background:linear-gradient(180deg,#203f5c,#18324a);
  display:flex;flex-direction:column;z-index:30}
.logo{height:64px;display:flex;align-items:center;justify-content:center;background:#2d86d6;
  color:#fff;font:italic 700 16px/1 "PT Sans",Arial;letter-spacing:-.02em}
.nav a{display:flex;flex-direction:column;align-items:center;gap:4px;padding:13px 4px 11px;
  color:#8ea6bd;font-size:11px;text-align:center;line-height:1.15;text-decoration:none}
.nav a:hover{color:#fff;background:rgba(255,255,255,.05)}
.nav a.on{color:#fff;font-weight:700}.nav a.on .i{stroke-width:1.9}
.wrap{margin-left:78px}
.top{position:sticky;top:0;z-index:20;height:64px;display:flex;align-items:stretch;background:#fff;border-bottom:1px solid #e1e4e6}
.ttl{display:flex;align-items:center;gap:16px;padding:0 22px 0 24px;border-right:1px solid #e1e4e6}
.ttl h1{margin:0;font-size:15px;font-weight:700;letter-spacing:.05em;text-transform:uppercase;white-space:nowrap}
.vt{display:flex;gap:6px}.vt a{color:#c4cacf;display:flex}.vt a.on{color:#4c8bf5}.vt .i{width:20px;height:20px}
.srch{flex:1;display:flex;align-items:center;gap:8px;padding:0 20px;color:#92989b;position:relative;min-width:0}
.srch>.i{width:18px;height:18px}
.srch input#q{flex:1;min-width:120px;border:0;outline:0;font:15px "PT Sans",Arial;color:#313942;background:transparent}
.srch input#q::placeholder{color:#92989b}
.chips{display:flex;gap:6px;flex-wrap:nowrap;overflow:hidden}
.chip{display:inline-flex;align-items:center;gap:4px;white-space:nowrap;background:#e8f0fe;color:#2f6bd1;border-radius:3px;
  padding:3px 8px;font-size:13px}
.chip:hover{text-decoration:none;background:#d7e5fd}
.cnt{display:flex;align-items:center;padding:0 22px;color:#92989b;font-size:15px;white-space:nowrap}
.cnt b{color:#313942;font-weight:400;margin-left:4px}
.acts{display:flex;align-items:center;gap:10px;padding:0 16px 0 18px;border-left:1px solid #e1e4e6}
.btn{height:40px;padding:0 16px;display:inline-flex;align-items:center;gap:6px;border-radius:3px;cursor:pointer;
  border:1px solid #d4d5d8;background:#fff;color:#313942;font:700 13px "PT Sans",Arial;
  letter-spacing:.03em;text-transform:uppercase;text-decoration:none;white-space:nowrap}
.btn:hover{text-decoration:none;border-color:#b5bbc0}
.btn.blue{background:#4c8bf5;border-color:#4c8bf5;color:#fff}.btn.blue:hover{background:#3b7be6}
.btn.sm{height:32px;padding:0 11px;font-size:11.5px}.btn .i{width:16px;height:16px}
.btn[disabled]{opacity:.45;cursor:default}
/* выпадающий фильтр как в amo */
.fbox{display:none;position:absolute;top:63px;left:0;width:min(940px,calc(100vw - 110px));background:#fff;
  border:1px solid #d4d8db;box-shadow:0 8px 24px rgba(30,40,50,.16);color:#313942;cursor:default;z-index:40}
.fbox.open{display:grid;grid-template-columns:230px 1fr 230px}
.fpre{border-right:1px solid #e9ebec;padding:10px 0}
.fpre a{display:block;padding:13px 22px;color:#313942;font-size:15px;border-bottom:1px solid #eef0f1}
.fpre a:hover{text-decoration:none;color:#1375ab;background:#f7f9fa}
.fpre a.on{color:#1375ab}
.fpre a i{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:8px;vertical-align:1px}
.fcol{padding:18px 22px}
.fcol h4{margin:0 0 12px;font-size:12px;letter-spacing:.05em;text-transform:uppercase;color:#6b7177}
.fcol label.l{display:block;font-size:12px;color:#92989b;margin:0 0 4px}
.fcol select,.fcol input[type=date]{width:100%;height:38px;border:1px solid #d4d5d8;border-radius:3px;padding:0 10px;
  font:14px "PT Sans",Arial;color:#313942;background:#fff;margin-bottom:12px}
.dates{display:flex;gap:8px}
.ck{display:flex;align-items:center;gap:8px;padding:5px 0;font-size:14px;cursor:pointer}
.ck span{margin-left:auto;color:#92989b;font-size:13px}
.fbtns{grid-column:1/-1;display:flex;gap:10px;justify-content:flex-end;padding:12px 22px;border-top:1px solid #e9ebec;background:#fafbfb}
/* сводка над доской */
.sum{display:flex;gap:0;background:#fff;border-bottom:1px solid #e1e4e6;padding:0 14px;overflow-x:auto}
.sum a{display:flex;flex-direction:column;padding:10px 18px 9px;color:#313942;border-bottom:2px solid transparent;white-space:nowrap}
.sum a:hover{text-decoration:none;background:#f7f9fa}
.sum a.on{border-bottom-color:#4c8bf5}
.sum b{font-size:20px;font-weight:400;line-height:1.15}.sum span{font-size:12px;color:#92989b}
.sum .g b{color:#2c8a45}.sum .o b{color:#c9711d}
/* канбан */
.board{display:flex;align-items:flex-start;overflow:auto;height:calc(100vh - 64px - 59px);background:#f5f5f5;padding:0 6px}
.col{flex:0 0 268px;padding:0 5px 30px}
.col.e{flex-basis:170px}
.colh{position:sticky;top:0;z-index:3;background:#f5f5f5;text-align:center;padding:15px 4px 10px;margin-bottom:10px;
  border-bottom:2px solid var(--c)}
.colh b{display:block;font-size:13px;letter-spacing:.04em;text-transform:uppercase;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.colh span{color:#6b7177;font-size:13.5px}
.colh em{font-style:normal;color:#2c8a45}
.card{display:block;background:#fff;border:1px solid #dbdedf;border-radius:2px;padding:8px 11px 9px;margin-bottom:6px;
  box-shadow:0 1px 2px rgba(0,0,0,.04);color:inherit;position:relative}
.card:hover{text-decoration:none;border-color:#aeb7be;box-shadow:0 2px 6px rgba(0,0,0,.07)}
.c1{display:flex;justify-content:space-between;align-items:center;gap:8px;font-size:13px}
.c1 time{color:#92989b;font-size:12px;white-space:nowrap}
.ph{display:inline-flex;align-items:center;gap:4px;color:#2c8a45;font-weight:700;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ph .i{width:13px;height:13px;stroke-width:2}
.noph{display:inline-flex;align-items:center;gap:4px;color:#a1a8ae;white-space:nowrap}
.noph .i{width:13px;height:13px}
.c2{color:#1375ab;font-size:14.5px;margin:2px 0 4px;overflow:hidden;white-space:nowrap;text-overflow:ellipsis}
.c3{display:flex;flex-wrap:wrap;gap:4px;align-items:center;color:#6b7177;font-size:12px;padding-right:12px}
.tag{display:inline-block;border:1px solid #d4d5d8;border-radius:2px;padding:0 4px;font-size:11px;line-height:16px;color:#6b7177;background:#fff}
.dot{position:absolute;right:10px;bottom:11px;width:6px;height:6px;border-radius:50%}
.d-handoff{background:#f9a24b}.d-dead{background:#f37575}.d-done{background:#4fbf6b}.d-new{background:#4c8bf5}
.empty{border:1px dashed #c8cdd1;color:#a1a8ae;text-align:center;padding:12px;font-size:12.5px}
.more{display:block;text-align:center;padding:9px;color:#1375ab;font-size:13px}
/* список */
.tbl{width:100%;border-collapse:collapse;font-size:13.5px}
.tbl th{position:sticky;top:64px;background:#fff;text-align:left;font-size:12px;font-weight:700;color:#92989b;
  text-transform:uppercase;letter-spacing:.04em;padding:12px;border-bottom:1px solid #e1e4e6;white-space:nowrap;z-index:2}
.tbl th a{color:#92989b}.tbl th a.on{color:#313942}
.tbl td{padding:10px 12px;border-bottom:1px solid #eceeef;vertical-align:top}
.tbl tr:hover td{background:#f7f8f9}
.muted{color:#92989b}
.st{display:inline-block;padding:1px 7px;border-radius:2px;font-size:12px;background:#eef1f3;color:#4d565e;white-space:nowrap}
.st-handoff{background:#fff1e0;color:#b4691d}.st-dead{background:#fde8e8;color:#b84747}
.st-done{background:#e3f6e8;color:#2c8a45}.st-new,.st-active,.st-bot{background:#e8f0fe;color:#2f6bd1}
/* карточка лида */
.lead{display:flex;min-height:calc(100vh - 64px)}
.lside{width:390px;flex:0 0 390px;border-right:1px solid #e1e4e6;background:#fff}
.lhead{padding:20px 24px 18px;background:#f5f6f7;border-bottom:1px solid #e1e4e6}
.lhead .back{font-size:13px;color:#92989b}
.lhead h2{margin:8px 0 4px;font-size:22px;font-weight:700;color:#313942;word-break:break-word}
.lhead .sub{color:#92989b;font-size:13px}
.bigph{display:flex;align-items:center;gap:8px;margin:12px 0 4px;font-size:19px;font-weight:700;color:#2c8a45}
.bigph .i{width:20px;height:20px;stroke-width:2}
.bigph.no{color:#a1a8ae;font-weight:400;font-size:15px}
.lbtns{display:flex;gap:8px;flex-wrap:wrap;margin-top:10px}
.stagebar{display:flex;gap:2px;margin-top:16px}
.stagebar i{flex:1;height:5px;background:#dfe3e6;border-radius:1px}
.stagebar i.on{background:var(--c)}
.stagename{margin-top:6px;font-size:13px;display:flex;justify-content:space-between}
.stagename b{font-weight:700}.stagename span{color:#92989b}
.fields{padding:12px 24px 24px}
.f{display:flex;gap:10px;padding:7px 0;border-bottom:1px dotted #d4d8db;font-size:13.5px}
.f span{flex:0 0 130px;color:#92989b;overflow:hidden;text-overflow:ellipsis}
.f b{font-weight:400;word-break:break-word}
.feed{flex:1;background:#eef0f2;padding:20px 28px 40px;min-width:0}
.feedh{font-size:12px;color:#92989b;text-transform:uppercase;letter-spacing:.05em;margin:4px 0 14px;font-weight:700}
.msg{display:flex;margin-bottom:10px}
.msg .b{max-width:72%;background:#fff;border:1px solid #dde1e4;border-radius:3px;padding:8px 12px;white-space:pre-wrap;word-break:break-word;font-size:14px}
.msg .m{display:block;font-size:11.5px;color:#92989b;margin-bottom:3px}
.msg.bot{justify-content:flex-end}.msg.bot .b{background:#e5f0fc;border-color:#cfe0f5}
.note{background:#fffbe5;border:1px solid #f0e2a6;border-radius:3px;padding:12px 14px;margin-bottom:18px}
.note .m{font-size:11.5px;color:#a3891f;text-transform:uppercase;letter-spacing:.05em;font-weight:700;margin-bottom:6px}
.note pre{margin:0;white-space:pre-wrap;word-break:break-word;font:14px/1.45 "PT Sans",Arial}
/* аналитика */
.page{padding:22px 24px;background:#f5f5f5;min-height:calc(100vh - 64px)}
.box{background:#fff;border:1px solid #dbdedf;border-radius:2px;padding:16px 18px;margin-bottom:14px}
.box h3{margin:0 0 4px;font-size:13px;text-transform:uppercase;letter-spacing:.05em}
.box .hint{color:#92989b;font-size:13px;margin:0 0 14px}
.kpis{display:grid;grid-template-columns:repeat(auto-fill,minmax(190px,1fr));gap:12px;margin-bottom:14px}
.kpi{background:#fff;border:1px solid #dbdedf;border-radius:2px;padding:14px 18px;color:inherit}
a.kpi:hover{text-decoration:none;border-color:#aeb7be}
.kpi b{display:block;font-size:30px;font-weight:400;color:#313942;line-height:1.1}
.kpi span{color:#92989b;font-size:13px}.kpi small{color:#2c8a45;font-size:14px;margin-left:6px}
.two{display:grid;grid-template-columns:1fr 1fr;gap:14px}
.fn{width:100%;border-collapse:collapse}
.fn th{text-align:left;font-size:11.5px;color:#92989b;text-transform:uppercase;letter-spacing:.04em;font-weight:700;padding:0 10px 8px 0}
.fn td{padding:5px 10px 5px 0;font-size:13.5px;vertical-align:middle;white-space:nowrap}
.fn td.w{width:45%}
.track{background:#f1f3f4;border-radius:1px}
.bar{height:22px;background:var(--c);border-radius:1px;min-width:2px;display:flex;align-items:center;padding-left:7px;font-size:12.5px;color:#313942}
.bad{color:#c94848;font-weight:700}.ok{color:#2c8a45}
.days{display:flex;align-items:flex-end;gap:5px;height:190px;padding-top:18px}
.day{flex:1;display:flex;flex-direction:column;align-items:center;justify-content:flex-end;height:100%;min-width:0}
.day .v{font-size:11.5px;color:#6b7177;margin-bottom:3px}
.day .s{width:100%;max-width:38px;display:flex;flex-direction:column-reverse}
.day .s i{display:block;width:100%}
.day .s .p{background:#4fbf6b}.day .s .n{background:#c9d6e3}
.day .x{font-size:11px;color:#92989b;margin-top:5px;white-space:nowrap}
.legend{display:flex;gap:16px;font-size:12.5px;color:#6b7177;margin-top:10px}
.legend i{display:inline-block;width:10px;height:10px;margin-right:5px;vertical-align:-1px}
.inp{width:100%;border:1px solid #d4d5d8;border-radius:3px;padding:9px 10px;font:14px "PT Sans",Arial;color:#313942;outline:0;margin-bottom:10px}
.inp:focus{border-color:#4c8bf5}
textarea.inp{height:90px;resize:vertical}
.hide{display:none!important}
.cb{width:36px;text-align:center}.cb input{width:16px;height:16px;cursor:pointer;vertical-align:middle}
tr.kbr{cursor:pointer}tr.kbr.sel td{background:#eef4fe}
.dlg{border:0;border-radius:4px;padding:0;width:min(640px,92vw);box-shadow:0 12px 40px rgba(20,30,40,.3)}
.dlg::backdrop{background:rgba(20,32,45,.45)}
.dlg form{padding:22px 24px 18px}.dlg h3{margin:0 0 14px;font-size:16px}
.dlg label.l{display:block;font-size:12px;color:#92989b;margin:0 0 4px}
.dbtn{display:flex;justify-content:flex-end;gap:10px;margin-top:6px}
.flash{background:#e3f6e8;color:#2c8a45;border:1px solid #bfe5c9;border-radius:2px;padding:10px 14px;margin-bottom:14px;font-size:14px}
.flash.no{background:#fff7e0;color:#9a6b12;border-color:#f0dfa6}
tr.kbr:target td{background:#fffbe5}
.btn.red{background:#e5534b;border-color:#e5534b;color:#fff}.btn.red:hover{background:#d33f37}
.bulk{position:fixed;left:78px;right:0;bottom:0;height:58px;background:#1e3a55;color:#fff;display:flex;align-items:center;
  gap:12px;padding:0 24px;font-size:15px;transform:translateY(100%);transition:transform .15s;z-index:25}
.bulk.on{transform:none}
body:has(.bulk.on) .page{padding-bottom:80px}.bulk span{margin-right:auto}.bulk .btn:not(.red){background:transparent;color:#fff;border-color:#4d6a86}
.toast{position:fixed;bottom:20px;left:50%;transform:translateX(-50%);background:#313942;color:#fff;padding:9px 16px;border-radius:3px;font-size:14px;opacity:0;transition:opacity .2s;pointer-events:none}
.toast.on{opacity:1}
/* база знаний: вкладки, история, только-чтение */
.tabs2{display:flex;gap:2px;margin:0 0 12px}
.tabs2 a{display:inline-flex;align-items:center;gap:6px;padding:9px 16px;border:1px solid #dbdedf;border-bottom:0;
  border-radius:3px 3px 0 0;background:#fafbfb;color:#6b7177;font-size:13.5px}
.tabs2 a.on{background:#fff;color:#313942;font-weight:700}
.tabs2 a:hover{text-decoration:none;color:#1375ab}
.kbtabs{display:flex;gap:2px;border-bottom:1px solid #e1e4e6;margin-bottom:16px}
.kbtabs button{border:0;background:none;padding:9px 14px;font:700 13px "PT Sans",Arial;color:#92989b;cursor:pointer;
  border-bottom:2px solid transparent;text-transform:uppercase;letter-spacing:.03em}
.kbtabs button.on{color:#313942;border-bottom-color:#4c8bf5}
.ro{display:grid;grid-template-columns:110px 1fr;gap:4px 10px;font-size:13px;margin-bottom:14px;
  background:#f7f8f9;border:1px solid #e9ebec;border-radius:3px;padding:10px 12px}
.ro span{color:#92989b}.ro b{font-weight:400}
.hist{border:1px solid #e9ebec;border-radius:3px;max-height:340px;overflow:auto}
.hist .v{padding:10px 12px;border-bottom:1px solid #eef0f1;font-size:13px}
.hist .v:last-child{border-bottom:0}
.hist .vh{display:flex;align-items:center;gap:8px;margin-bottom:5px}
.hist .vh time{color:#92989b;font-size:12px}
.hist .vt2{font-size:11px;text-transform:uppercase;letter-spacing:.04em;font-weight:700;color:#6b7177;
  background:#eef1f3;border-radius:2px;padding:1px 6px}
.hist .vd{white-space:pre-wrap;word-break:break-word;color:#4d565e;font-size:12.5px;margin:0 0 6px}
.hist .del{color:#b84747;text-decoration:line-through}
.hist .dbtn{margin:0}
/* цены */
.pr-amt{font-size:16px;font-weight:700;white-space:nowrap}
.pr-conf{background:#f7f9fa;border:1px solid #e1e4e6;border-radius:3px;padding:14px 16px;margin:0 0 14px;font-size:15px}
.pr-conf .old{color:#92989b;text-decoration:line-through}.pr-conf .new{color:#2c8a45;font-weight:700}
.pr-conf .up{color:#c9711d}.pr-conf .down{color:#2f6bd1}
.pr-warn{background:#fde8e8;color:#b84747;border:1px solid #f3c2c2;border-radius:3px;padding:9px 12px;margin:0 0 14px;font-weight:700}
.tag.pr{border-color:#f0c48a;color:#b4691d;background:#fff7ec}
.err{background:#fde8e8;color:#b84747;border:1px solid #f3c2c2;border-radius:2px;padding:10px 14px;margin-bottom:14px;font-size:14px}
code.k{background:#eef1f3;border-radius:2px;padding:1px 5px;font-size:12.5px}
/* журнал */
.lg{width:100%;border-collapse:collapse;font-size:13.5px;background:#fff}
.lg td{padding:8px 12px;border-bottom:1px solid #eceeef;vertical-align:top}
.lg tr:hover td{background:#f7f8f9}
.lg .t{white-space:nowrap;color:#92989b;font-size:12.5px;width:110px}
.lg .w{white-space:nowrap;width:170px}
.lg .x{white-space:pre-wrap;word-break:break-word}
.who{display:inline-block;font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.04em;border-radius:2px;padding:1px 6px}
.who.u{background:#e8f0fe;color:#2f6bd1}.who.b{background:#eef1f3;color:#4d565e}.who.o{background:#fff1e0;color:#b4691d}
.lgbar{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:12px}
.lgbar select,.lgbar input{height:36px;border:1px solid #d4d5d8;border-radius:3px;padding:0 10px;font:14px "PT Sans",Arial;background:#fff}
.lgbar label{display:flex;align-items:center;gap:6px;color:#6b7177;font-size:13px;cursor:pointer}
.sys{display:grid;grid-template-columns:220px 1fr;gap:0;background:#fff;border:1px solid #dbdedf}
.sys span,.sys b{padding:10px 14px;border-bottom:1px solid #eef0f1;font-size:14px}.sys span{color:#92989b}.sys b{font-weight:400}
"""

KB_DIALOGS = """
<dialog id="dEdit" class="dlg"><form method="post" id="fEdit">
<div class="kbtabs"><button type="button" class="on" data-tab="ed">Правка</button>
<button type="button" data-tab="hi">История</button></div>
<div data-pane="ed">
<h3>Изменить запись <span class="muted" id="eid"></span></h3>
<div class="ro"><span>тип</span><b id="ekind">—</b><span>ключ</span><b id="ekey">—</b>
<span>дословно</span><b id="everb">—</b></div>
<label class="l">Вопрос клиента</label><input class="inp" name="q" required>
<label class="l">Ответ</label><textarea class="inp" name="a" style="height:200px" required></textarea>
<label class="l">Ключи через запятую</label><input class="inp" name="keys">
</div>
<div data-pane="hi" class="hide"><div class="hist" id="ehist"><div class="v muted">загружаю…</div></div></div>
<div class="dbtn"><button type="button" class="btn" data-close>Отмена</button><button class="btn blue">Сохранить</button></div>
</form></dialog>
<dialog id="dRep" class="dlg"><form method="post" action="/kb/replace" id="fRep">
<h3>Найти и заменить</h3><p class="muted" id="rscope" style="margin:0 0 14px"></p>
<label class="l">Найти (точно, с учётом регистра)</label><input class="inp" name="find" required>
<label class="l">Заменить на (пусто — просто удалить найденное)</label><input class="inp" name="repl">
<div style="display:flex;gap:18px;margin:2px 0 14px">
<label class="ck"><input type="checkbox" name="where" value="a" checked>в ответах</label>
<label class="ck"><input type="checkbox" name="where" value="q" checked>в вопросах</label>
<label class="ck"><input type="checkbox" name="where" value="keys">в ключах</label></div>
<p class="muted" id="rcount" style="margin:0 0 6px"></p><div id="rids"></div>
<div class="dbtn"><button type="button" class="btn" data-close>Отмена</button><button class="btn blue">Заменить</button></div>
</form></dialog>"""

KB_JS = """<script>
(()=>{const rows=[...document.querySelectorAll('tr.kbr')],all=document.getElementById('kball'),
bar=document.getElementById('bulk'),n=document.getElementById('bulkn');let last=null;
const boxes=()=>rows.map(r=>r.querySelector('input')).filter(b=>!b.disabled);
const vis=()=>rows.filter(r=>!r.classList.contains('hide')).map(r=>r.querySelector('input')).filter(b=>!b.disabled);
function upd(){const c=boxes().filter(b=>b.checked).length;n.textContent=c;bar.classList.toggle('on',c>0);
  rows.forEach(r=>r.classList.toggle('sel',r.querySelector('input').checked));
  const v=vis();all.checked=v.length>0&&v.every(b=>b.checked);all.indeterminate=!all.checked&&v.some(b=>b.checked);}
rows.forEach((r,i)=>{const b=r.querySelector('input');if(b.disabled)return;
  r.addEventListener('click',e=>{if(e.target.closest('a,button'))return;
    if(e.target!==b)b.checked=!b.checked;
    if(e.shiftKey&&last!==null){const [a,z]=[Math.min(last,i),Math.max(last,i)];
      for(let k=a;k<=z;k++){const x=rows[k].querySelector('input');
        if(!rows[k].classList.contains('hide')&&!x.disabled)x.checked=b.checked}}
    last=i;upd();});});
all&&all.addEventListener('change',()=>{vis().forEach(b=>b.checked=all.checked);upd();});
const off=document.getElementById('bulkoff');off&&(off.onclick=()=>{boxes().forEach(b=>b.checked=false);upd();});
const q=document.getElementById('q');q&&q.addEventListener('input',()=>setTimeout(upd,0));upd();
const dE=document.getElementById('dEdit'),fE=document.getElementById('fEdit'),hist=document.getElementById('ehist');
const KINDS={answer:'ответ',flow:'шаг воронки',note:'факт для модели'};
function tab(which){document.querySelectorAll('.kbtabs button').forEach(b=>b.classList.toggle('on',b.dataset.tab===which));
  document.querySelectorAll('[data-pane]').forEach(p=>p.classList.toggle('hide',p.dataset.pane!==which));}
document.querySelectorAll('.kbtabs button').forEach(b=>b.onclick=()=>tab(b.dataset.tab));
async function loadHist(id){hist.innerHTML='<div class="v muted">загружаю…</div>';
  try{const r=await fetch('/kb/hist/'+id);hist.innerHTML=await r.text();}catch(e){hist.innerHTML='<div class="v muted">не загрузилось</div>';}}
rows.forEach(r=>{const b=r.querySelector('[data-edit]');if(!b)return;b.addEventListener('click',()=>{const d=r.dataset;
  fE.action='/kb/edit/'+d.id;document.getElementById('eid').textContent='#'+d.id;
  document.getElementById('ekind').textContent=KINDS[d.kind]||d.kind||'—';
  document.getElementById('ekey').textContent=d.key||'—';
  document.getElementById('everb').textContent=d.verb?'да':'нет';
  fE.q.value=d.q;fE.a.value=d.a;fE.keys.value=d.k;tab('ed');loadHist(d.id);dE.showModal();fE.a.focus();});});
const dR=document.getElementById('dRep'),fR=document.getElementById('fRep'),rids=document.getElementById('rids');
const target=()=>{const s=rows.filter(r=>r.querySelector('input').checked);return s.length?s:null;};
function cnt(){const f=fR.find.value,w=[...fR.querySelectorAll('[name=where]:checked')].map(x=>x.value);
  const map={q:'q',a:'a',keys:'k'};const pool=target()||rows;
  const c=f?pool.filter(r=>w.some(k=>(r.dataset[map[k]]||'').includes(f))).length:0;
  document.getElementById('rcount').textContent=f?('Совпадение найдено в записях: '+c+(target()?'':' (видно первые 300)')):'';}
document.querySelectorAll('[data-replace]').forEach(b=>b.addEventListener('click',()=>{const t=target();
  rids.innerHTML='';(t||[]).forEach(r=>{const i=document.createElement('input');i.type='hidden';i.name='ids';i.value=r.dataset.id;rids.appendChild(i);});
  document.getElementById('rscope').textContent=t?('Только в выбранных записях: '+t.length):'Во всей базе знаний (ничего не выбрано)';
  cnt();dR.showModal();fR.find.focus();}));
fR.addEventListener('input',cnt);
fR.addEventListener('submit',e=>{if(!confirm('Заменить? Отменить будет нельзя.'))e.preventDefault();});
document.querySelectorAll('dialog [data-close]').forEach(b=>b.onclick=()=>b.closest('dialog').close());
document.querySelectorAll('dialog').forEach(d=>d.addEventListener('click',e=>{if(e.target===d)d.close();}));
})();
</script>"""

JS = """<script>
const ff=document.getElementById('ff'),fb=document.getElementById('fbox'),q=document.getElementById('q');
if(q&&fb){
  q.addEventListener('focus',()=>fb.classList.add('open'));
  document.addEventListener('mousedown',e=>{if(!ff.contains(e.target))fb.classList.remove('open')});
  const per=ff.querySelector('[name=period]'),dt=ff.querySelector('.dates');
  const sync=()=>{dt.style.display=per.value==='custom'?'flex':'none'};per.addEventListener('change',sync);sync();
  document.addEventListener('keydown',e=>{if(e.key==='Escape'){fb.classList.remove('open');q.blur()}});
  q.addEventListener('input',()=>{const v=q.value.trim().toLowerCase();
    document.querySelectorAll('[data-s]').forEach(e=>e.classList.toggle('hide',!!v&&!e.dataset.s.includes(v)));});
}
document.querySelectorAll('[data-copy]').forEach(b=>b.addEventListener('click',e=>{e.preventDefault();
  navigator.clipboard.writeText(b.dataset.copy).then(()=>{const t=document.getElementById('toast');
  t.textContent='Номер скопирован';t.classList.add('on');setTimeout(()=>t.classList.remove('on'),1400)})}));
</script>"""


def page(title, body, active="", head="", counter="", actions="", search="", views=False):
    nav = [("board", "/", "Сделки"), ("list", "/list", "Список"), ("stats", "/stats", "Аналитика"),
           ("kb", "/kb", "База знаний"), ("price", "/prices", "Цены"), ("logs", "/logs", "Журнал"), ("csv", "/export.csv", "Экспорт"), ("backup", "/backup", "Бэкап")]
    nav_html = "".join(
        f'<a href="{u}" class="{"on" if k == active else ""}">{_icon(k)}<span>{t}</span></a>' for k, u, t in nav)
    vt = ""
    if views:
        vt = '<div class="vt">' + "".join(
            f'<a href="{u}" title="{t}" class="{"on" if k == active else ""}">{_icon(k)}</a>'
            for k, u, t in (("board", "/", "воронка"), ("list", "/list", "список"))) + "</div>"
    cnt = f'<div class="cnt">{counter}</div>' if counter else ""
    act = f'<div class="acts">{actions}</div>' if actions else ""
    return HTMLResponse(f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{_esc(title)}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=PT+Sans:ital,wght@0,400;0,700;1,700&display=swap" rel="stylesheet">
<style>{CSS}</style></head><body>
<aside class="side"><div class="logo">az-bot</div><nav class="nav">{nav_html}</nav></aside>
<div class="wrap"><header class="top"><div class="ttl"><h1>{_esc(head or title)}</h1>{vt}</div>
{search or '<div class="srch"></div>'}{cnt}{act}</header>
<main>{body}</main></div><div class="toast" id="toast"></div>{JS}</body></html>""")


def _search_bar(f, leads, path):
    """Строка поиска + чипы активных фильтров + выпадающая панель как в amoCRM."""
    chips = []

    def chip(label, **reset):
        chips.append(f'<a class="chip" href="{path}{_qs(f, **reset)}" title="убрать фильтр">{_esc(label)} ×</a>')

    if f["period"] != "all":
        lbl = dict(PERIODS)[f["period"]]
        if f["period"] == "custom":
            lbl = f"{f['from'] or '…'} — {f['to'] or '…'}"
        chip(lbl + (" (активность)" if f["by"] == "updated" else ""), period="all")
    if f["phone"]:
        chip("с номером" if f["phone"] == "yes" else "без номера", phone="")
    if f["stage"]:
        chip("этап: " + _stage_title(f["stage"]), stage="")
    if f["country"]:
        chip(f["country"], country="")
    for s in f["status"]:
        chip(STATUS_TITLES.get(s, s), status=[x for x in f["status"] if x != s])

    presets = [("Все лиды", {}, ""), ("С номером", {"phone": "yes"}, "#4fbf6b"),
               ("Без номера", {"phone": "no"}, "#c9d6e3"), ("Новые сегодня", {"period": "today"}, "#4c8bf5"),
               ("Переданы менеджеру", {"status": ["handoff"]}, "#f9a24b"), ("Успешные", {"status": ["done"]}, "#4fbf6b"),
               ("Закрытые", {"status": ["dead"]}, "#f37575")]
    cur = _qs(f, q="", sort="")
    pre = "".join(
        f'<a href="{path}{_qs({**EMPTY_F, **p})}" class="{"on" if _qs({**EMPTY_F, **p}) == cur else ""}">'
        + (f'<i style="background:{c}"></i>' if c else "") + f"{t}</a>" for t, p, c in presets)

    def opt(v, t, curv):
        return f'<option value="{_esc(v)}"{" selected" if v == curv else ""}>{_esc(t)}</option>'

    per = "".join(opt(k, t, f["period"]) for k, t in PERIODS)
    by = opt("created", "по дате создания", f["by"]) + opt("updated", "по последней активности", f["by"])
    ph = opt("", "Все", f["phone"]) + opt("yes", "Только с номером", f["phone"]) + opt("no", "Только без номера", f["phone"])
    stg = opt("", "Все этапы", f["stage"]) + "".join(opt(s, _stage_title(s), f["stage"]) for s in _all_stages(leads))
    countries = sorted({d.get("country") for d in leads if d.get("country")})
    ctr = opt("", "Все страны", f["country"]) + "".join(opt(c, c, f["country"]) for c in countries)
    sc = {}
    for d in leads:
        sc[_status(d)] = sc.get(_status(d), 0) + 1
    sts = "".join(
        f'<label class="ck"><input type="checkbox" name="status" value="{s}"{" checked" if s in f["status"] else ""}>'
        f'{STATUS_TITLES.get(s, s)}<span>{sc.get(s, 0)}</span></label>' for s in STATUSES)
    hidden_sort = f'<input type="hidden" name="sort" value="{_esc(f["sort"])}">' if f["sort"] else ""
    return (f'<form class="srch" id="ff" method="get" action="{path}">{_icon("search")}'
            f'<div class="chips">{"".join(chips)}</div>'
            f'<input id="q" name="q" value="{_esc(f["q"])}" placeholder="Поиск и фильтр" autocomplete="off">{hidden_sort}'
            f'<div class="fbox" id="fbox"><div class="fpre">{pre}</div>'
            f'<div class="fcol"><h4>Свойства лидов</h4>'
            f'<label class="l">Период</label><select name="period">{per}</select>'
            f'<div class="dates"><div style="flex:1"><label class="l">с</label><input type="date" name="from" value="{_esc(f["from"])}"></div>'
            f'<div style="flex:1"><label class="l">по</label><input type="date" name="to" value="{_esc(f["to"])}"></div></div>'
            f'<label class="l">Считать период</label><select name="by">{by}</select>'
            f'<label class="l">Номер телефона</label><select name="phone">{ph}</select>'
            f'<label class="l">Этап</label><select name="stage">{stg}</select>'
            f'<label class="l">Страна</label><select name="country">{ctr}</select></div>'
            f'<div class="fcol" style="border-left:1px solid #e9ebec"><h4>Статус</h4>{sts}</div>'
            f'<div class="fbtns"><a class="btn" href="{path}">Сбросить</a><button class="btn blue">Применить</button></div>'
            f'</div></form>')


def _summary(f, leads, path):
    """Полоска быстрых фильтров с цифрами над доской/списком."""
    base = _apply(leads, f, ignore=("phone", "status"))
    total = len(base)
    with_ph = sum(1 for d in base if _has_phone(d))
    handoff = sum(1 for d in base if _status(d) == "handoff")
    d0 = datetime.now(TZ).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    today = sum(1 for d in base if (_epoch(d.get("created")) or 0) >= d0)
    items = [
        ("Всего", total, _qs(f, phone="", status=[]), not f["phone"] and not f["status"], ""),
        (f"с номером · {_pct(with_ph, total)}", with_ph, _qs(f, phone="yes", status=[]),
         f["phone"] == "yes" and not f["status"], "g"),
        ("без номера", total - with_ph, _qs(f, phone="no", status=[]), f["phone"] == "no" and not f["status"], ""),
        ("переданы менеджеру", handoff, _qs(f, phone="", status=["handoff"]), f["status"] == ["handoff"], "o"),
    ]
    html_ = "".join(f'<a href="{path}{u}" class="{c}{" on" if on else ""}"><b>{v}</b><span>{t}</span></a>'
                    for t, v, u, on, c in items)
    html_ += f'<a href="{path}{_qs(f, period="today")}"><b>{today}</b><span>новых сегодня</span></a>'
    return f'<div class="sum">{html_}</div>'


# ---------------------------------------------------------------- база знаний

KINDS = {"answer": "ответ", "flow": "шаг воронки", "note": "факт для модели"}
ACTIONS = {"edit": "правка", "replace": "замена", "archive": "в архив", "restore": "из архива",
           "revert": "откат версии", "delete": "удаление навсегда"}


def _kb_get(i):
    for r in db.kb_all(100000, None):
        if str(r.get("id")) == str(i):
            return r
    return None


def _flow_ids(ids):
    """flow-записи бот читает как шаги воронки — их нельзя ни в архив, ни в утиль."""
    return [r["id"] for r in db.kb_by_ids(ids) if (r.get("kind") or "") == "flow"]


def _flow_deny(flow):
    resp = page("нельзя",
                '<div class="page"><div class="box"><h3>Записи-шаги воронки</h3>'
                '<p class="hint">%s нельзя ни в архив, ни в удаление — бот читает их как шаги. '
                'Снимите с них выбор и повторите.</p>'
                '<a class="btn" href="/kb">Назад в базу знаний</a></div></div>'
                % ", ".join("#%s" % _esc(x) for x in flow), "kb", "База знаний")
    resp.status_code = 403
    return resp


def _same_site(request):
    # защита от подделки запроса с чужого сайта: браузер сам ставит этот заголовок
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "запрос с чужого сайта")


async def _ids_from(request):
    f = await request.form()
    out = [x for x in f.getlist("ids") if str(x).strip().isdigit()]
    if not out:
        raise HTTPException(400, "не выбрано ни одной записи")
    return out


PRICE_RE = re.compile(r"(\d[\d\s.,]*\s?(€|eur\b|евро|euro|грн|uah\b|usd\b|долл))|([$€]\s?\d)", re.I)


def _has_price(*texts):
    """Похоже на цену цифрами («1200 евро», «€ 900»). Подстановки {price_b} не считаются."""
    return any(PRICE_RE.search(re.sub(r"\{[^}]*\}", "", str(t or ""))) for t in texts)


FLASH = {"archived": "Убрано в архив: %d", "restored": "Возвращено из архива: %d",
         "purged": "Удалено навсегда: %d", "reverted": "Версия восстановлена"}


@app.get("/kb", response_class=HTMLResponse)
def kb_list(request: Request, _=Depends(auth)):
    tab = "arch" if request.query_params.get("tab") == "arch" else "all"
    rows = [_d(r) for r in db.kb_all(300, 1 if tab == "arch" else 0)]
    flash = ""
    code = request.query_params.get("done")
    if code in FLASH:
        n = request.query_params.get("n")
        txt = FLASH[code]
        flash = f'<div class="flash">{(txt % int(n)) if "%d" in txt and n and n.isdigit() else txt}</div>'
    if request.query_params.get("pricehint"):
        flash += ('<div class="flash no">Сохранено. Похоже, в ответе цена цифрами — лучше подставить '
                  '<code class="k">{price_…}</code> из раздела «Цены», тогда при смене цены текст обновится сам.</div>')
    if request.query_params.get("replaced") is not None:
        n = request.query_params.get("replaced")
        if n and n.isdigit():
            flash = (f'<div class="flash">Заменено в {_n(int(n), "записи", "записях", "записях")}</div>' if int(n)
                     else '<div class="flash no">Совпадений не найдено — ничего не изменилось</div>')
    trs = []
    for r in rows:
        flow = (r.get("kind") or "") == "flow"
        cb = (f'<input type="checkbox" name="ids" value="{_esc(r["id"])}" form="kbf" disabled title="шаг воронки">'
              if flow else f'<input type="checkbox" name="ids" value="{_esc(r["id"])}" form="kbf">')
        tags = f'<span class="tag">{_esc(KINDS.get(r.get("kind") or "", r.get("kind") or ""))}</span>'
        if r.get("key"):
            tags += f'<span class="tag">{_esc(r["key"])}</span>'
        if r.get("verbatim"):
            tags += '<span class="tag">дословно</span>'
        if _has_price(r.get("a")):
            tags += '<span class="tag pr" title="цена цифрами — замените на {price_…}">цена цифрами</span>'
        if tab == "arch":
            acts = (f'<button type="submit" class="btn sm" form="kb1" formaction="/kb/restore" '
                    f'name="ids" value="{_esc(r["id"])}">восстановить</button> '
                    f'<button type="submit" class="btn sm red" form="kb1" formaction="/kb/purge" '
                    f'name="ids" value="{_esc(r["id"])}" onclick="return confirm(\'Удалить навсегда? '
                    f'Восстановить будет невозможно.\')">удалить навсегда</button>')
        elif flow:
            acts = '<span class="muted" style="font-size:12px">шаг воронки</span>'
        else:
            acts = (f'<button type="submit" class="btn sm" form="kb1" formaction="/kb/archive" '
                    f'name="ids" value="{_esc(r["id"])}">в архив</button>')
        trs.append(
            f'<tr class="kbr" id="kb{_esc(r["id"])}" data-id="{_esc(r["id"])}" data-q="{_esc(r["q"])}" '
            f'data-a="{_esc(r["a"])}" data-k="{_esc(r["keys"])}" data-kind="{_esc(r.get("kind") or "")}" '
            f'data-key="{_esc(r.get("key") or "")}" data-verb="{1 if r.get("verbatim") else 0}" '
            f'data-s="{_esc((str(r["q"]) + " " + str(r["a"]) + " " + str(r["keys"])).lower())}">'
            f'<td class="cb">{cb}</td><td class="muted">{_esc(r["id"])}</td>'
            f'<td>{tags}</td><td>{_esc(r["q"])}</td>'
            f'<td style="white-space:pre-wrap">{_esc(r["a"])}</td>'
            f'<td>{"".join(f"<span class=tag>{_esc(k.strip())}</span> " for k in str(r["keys"] or "").split(",") if k.strip())}</td>'
            f'<td style="white-space:nowrap"><button type="button" class="btn sm" data-edit>изменить</button> '
            f'{acts}</td></tr>')
    tabs = (f'<div class="tabs2"><a href="/kb" class="{"on" if tab == "all" else ""}">Все записи</a>'
            f'<a href="/kb?tab=arch" class="{"on" if tab == "arch" else ""}">Архив '
            f'({db.kb_count(1)})</a></div>')
    if tab == "arch":
        bulk = ('<button type="submit" class="btn sm" form="kbf" formaction="/kb/restore">Восстановить</button>'
                '<button type="submit" class="btn sm red" form="kbf" formaction="/kb/purge" '
                'id="bulkdel" onclick="return confirm(\'Удалить навсегда выбранные записи: \'+'
                'document.getElementById(\'bulkn\').textContent+\'? Восстановить будет невозможно.\')">'
                'Удалить навсегда</button>')
    else:
        bulk = ('<button type="submit" class="btn sm" form="kbf" formaction="/kb/archive">В архив</button>'
                '<button type="button" class="btn sm" data-replace>Найти и заменить</button>')
    body = (f'<div class="page">{flash}{tabs}'
            '<div class="box" id="add"><h3 style="margin-bottom:12px">Новая запись</h3>'
            '<form method="post" action="/kb/add">'
            '<input class="inp" name="q" placeholder="Вопрос клиента">'
            '<textarea class="inp" name="a" placeholder="Ответ"></textarea>'
            '<input class="inp" name="keys" placeholder="Ключи через запятую">'
            '<button class="btn blue">Сохранить</button></form></div>'
            '<form id="kbf" method="post" action="/kb/archive"></form>'
            '<form id="kb1" method="post" action="/kb/archive"></form>'
            '<div class="box" style="padding:0"><table class="tbl"><thead><tr>'
            '<th class="cb"><input type="checkbox" id="kball" title="выбрать все видимые"></th>'
            '<th>id</th><th>метки</th><th>вопрос</th><th>ответ</th><th>ключи</th><th></th></tr></thead>'
            f'<tbody>{("".join(trs) or "<tr><td colspan=7 class=muted>пусто</td></tr>")}</tbody></table></div></div>'
            '<div class="bulk" id="bulk"><span>Выбрано: <b id="bulkn">0</b></span>'
            '<button type="button" class="btn sm" id="bulkoff">Снять выбор</button>'
            f'{bulk}</div>' + KB_DIALOGS + KB_JS)
    actions = ('<a class="btn" href="/kb/seed">Заполнить из kb_seed</a>'
               '<a class="btn blue" href="#add">+ Новая запись</a>')
    search = (f'<label class="srch">{_icon("search")}'
              '<input id="q" placeholder="Поиск по базе" autocomplete="off"></label>')
    head = "Архив базы знаний" if tab == "arch" else "База знаний"
    return page("база знаний", body, "kb", head, _n(len(rows), "запись", "записи", "записей"),
                actions, search=search)


@app.get("/kb/hist/{i}", response_class=HTMLResponse)
def kb_hist(i: int, _=Depends(auth)):
    if not _kb_get(i):
        raise HTTPException(404, "нет такой записи")
    vs = db.kb_versions(i)
    if not vs:
        return HTMLResponse('<div class="v muted">Версий пока нет — запись не менялась.</div>')
    out = []
    for v in vs:
        body = _esc(v.get("a") or "")
        if v.get("action") == "delete":
            body = f'<span class="del">{body}</span>'
        out.append(
            f'<div class="v"><div class="vh"><time>{_esc(_ts(v.get("ts")))}</time>'
            f'<span class="vt2">{_esc(ACTIONS.get(v.get("action") or "", v.get("action") or ""))}</span>'
            f'<button type="submit" class="btn sm" form="fEdit" formaction="/kb/revert/{i}" name="vid" '
            f'value="{_esc(v["id"])}" onclick="return confirm(\'Вернуть эту версию? Текущий текст уйдёт в историю.\')">'
            f'вернуть</button></div>'
            f'<p class="vd">{body}</p></div>')
    return HTMLResponse("".join(out))


@app.post("/kb/add")
async def kb_add(request: Request, _=Depends(auth)):
    f = await request.form()
    q = (f.get("q") or "").strip()
    a = (f.get("a") or "").strip()
    k = (f.get("keys") or "").strip()
    if q and a:
        db.kb_add(q, a, k)
        if _has_price(a):
            return RedirectResponse("/kb?pricehint=1", status_code=303)
    return RedirectResponse("/kb", status_code=303)


@app.post("/kb/edit/{i}")
async def kb_edit(i: int, request: Request, _=Depends(auth)):
    _same_site(request)
    f = await request.form()
    q = (f.get("q") or "").strip()
    a = (f.get("a") or "").strip()
    k = (f.get("keys") or "").strip()
    if q and a and _kb_get(i):
        db.kb_update(i, q, a, k)
        if _has_price(a):
            return RedirectResponse("/kb?pricehint=1#kb%d" % i, status_code=303)
    return RedirectResponse("/kb#kb%d" % i, status_code=303)


@app.post("/kb/revert/{i}")
async def kb_revert(i: int, request: Request, _=Depends(auth)):
    _same_site(request)
    f = await request.form()
    vid = (f.get("vid") or "").strip()
    v = db.kb_version(int(vid)) if vid.isdigit() else None
    if not v or v["kb_id"] != i:
        raise HTTPException(404, "нет такой версии")
    row = _kb_get(i)
    if not row or not db.kb_revert(int(vid)):
        raise HTTPException(404, "запись уже удалена")
    back = ("/kb?tab=arch&done=reverted#kb%d" % i if row.get("archived")
            else "/kb?done=reverted#kb%d" % i)
    return RedirectResponse(back, status_code=303)


@app.post("/kb/replace")
async def kb_replace(request: Request, _=Depends(auth)):
    _same_site(request)
    f = await request.form()
    find = f.get("find") or ""
    repl = f.get("repl") or ""
    where = list(set(f.getlist("where")) & {"q", "a", "keys"})
    ids = [x for x in f.getlist("ids") if str(x).strip().isdigit()]
    changed = db.kb_replace_text(find, repl, where, ids or None) if find and where else 0
    return RedirectResponse("/kb?replaced=%d" % changed, status_code=303)


@app.post("/kb/archive")
async def kb_archive(request: Request, _=Depends(auth)):
    _same_site(request)
    ids = await _ids_from(request)
    flow = _flow_ids(ids)
    if flow:
        return _flow_deny(flow)
    return RedirectResponse("/kb?done=archived&n=%d" % db.kb_archive(ids), status_code=303)


@app.post("/kb/restore")
async def kb_restore(request: Request, _=Depends(auth)):
    _same_site(request)
    ids = await _ids_from(request)
    return RedirectResponse("/kb?tab=arch&done=restored&n=%d" % db.kb_restore(ids), status_code=303)


@app.post("/kb/purge")
async def kb_purge(request: Request, _=Depends(auth)):
    _same_site(request)
    ids = await _ids_from(request)
    flow = _flow_ids(ids)
    if flow:
        return _flow_deny(flow)
    rows = db.kb_by_ids(ids)
    if any(not (r.get("archived") or 0) for r in rows):
        raise HTTPException(403, "удалить навсегда можно только из архива")
    return RedirectResponse("/kb?tab=arch&done=purged&n=%d" % db.kb_delete_hard(ids), status_code=303)


@app.get("/kb/del/{i}")
def kb_del(i: int, _=Depends(auth)):
    """Совместимость: старая ссылка «удалить» теперь отправляет в архив."""
    r = _kb_get(i)
    if not r:
        raise HTTPException(404, "нет такой записи")
    if (r.get("kind") or "") == "flow":
        return _flow_deny([i])
    db.kb_archive([i])
    return RedirectResponse("/kb?done=archived&n=1", status_code=303)


@app.get("/kb/seed")
def kb_seed(_=Depends(auth)):
    if db.kb_count(None) == 0:
        for x in KB:
            db.kb_add(x["q"], x["a"], x["keys"])
    return RedirectResponse("/kb", status_code=303)


# ---------------------------------------------------------------- цены

PR_ACTIONS = {"edit": "изменение", "revert": "откат"}

PRICE_DIALOG = """
<dialog id="dPr" class="dlg"><form method="post" id="fPr">
<h3>Изменить цену <span class="muted" id="pkey"></span></h3>
<div id="pstep1">
<label class="l">Название</label><input class="inp" name="title" required>
<div style="display:flex;gap:10px"><div style="flex:1"><label class="l">Цена (целое число)</label>
<input class="inp" name="amount" inputmode="numeric" required></div>
<div style="width:140px"><label class="l">Валюта</label><select class="inp" name="currency">%s</select></div></div>
</div>
<div id="pstep2" class="hide"><div class="pr-warn hide" id="pwarn"></div>
<div class="pr-conf">Ты меняешь цену в боте.<br>Было: <span class="old" id="pold"></span> → Стало: <span class="new" id="pnew"></span>
<span id="pdiff"></span></div></div>
<div class="dbtn"><button type="button" class="btn" data-close>Отмена</button>
<button type="button" class="btn hide" id="pback">Назад</button><button class="btn blue" id="pgo">Дальше</button></div>
</form></dialog>
<dialog id="dPh" class="dlg"><form method="post" id="fPh"><h3>История цены <span class="muted" id="phkey"></span></h3>
<div class="hist" id="phist"><div class="v muted">загружаю…</div></div>
<div class="dbtn" style="margin-top:14px"><button type="button" class="btn" data-close>Закрыть</button></div></form></dialog>"""

PRICE_JS = """<script>
(()=>{const SYM={EUR:'€',UAH:'грн',USD:'$'};
const fmt=(a,c)=>c==='USD'?'$'+a:a+' '+(SYM[c]||c);
const d=document.getElementById('dPr'),f=document.getElementById('fPr'),s1=document.getElementById('pstep1'),
s2=document.getElementById('pstep2'),go=document.getElementById('pgo'),back=document.getElementById('pback');let cur=null,step=1;
function show(n){step=n;s1.classList.toggle('hide',n!==1);s2.classList.toggle('hide',n!==2);back.classList.toggle('hide',n!==2);
  go.textContent=n===1?'Дальше':'Да, изменить';}
document.querySelectorAll('[data-pedit]').forEach(b=>b.addEventListener('click',()=>{cur=b.closest('tr').dataset;
  f.action='/prices/edit/'+cur.key;document.getElementById('pkey').textContent=cur.key;
  f.title.value=cur.title;f.amount.value=cur.amount;f.currency.value=cur.cur;show(1);d.showModal();f.amount.select();}));
back.onclick=()=>show(1);
f.addEventListener('submit',e=>{if(step===2)return;e.preventDefault();
  const a=parseInt(String(f.amount.value).replace(/\\s/g,''),10),o=parseInt(cur.amount,10);
  if(!(a>0)){alert('Цена должна быть целым числом больше 0');return;}
  if(a===o&&f.currency.value===cur.cur&&f.title.value===cur.title){d.close();return;}
  document.getElementById('pold').textContent=fmt(o,cur.cur);document.getElementById('pnew').textContent=fmt(a,f.currency.value);
  const pct=o?Math.round((a-o)/o*100):0,pd=document.getElementById('pdiff');
  pd.textContent=pct?(' ('+(pct>0?'+':'')+pct+'%)'):'';pd.className=pct>0?'up':'down';
  const w=document.getElementById('pwarn'),big=Math.abs(pct)>50||f.currency.value!==cur.cur;
  w.textContent=f.currency.value!==cur.cur?'Меняется валюта — проверь, что сумма в новой валюте.':'Большое изменение ('+(pct>0?'+':'')+pct+'%) — проверь нули.';
  w.classList.toggle('hide',!big);show(2);});
const dh=document.getElementById('dPh'),ph=document.getElementById('phist');
document.querySelectorAll('[data-phist]').forEach(b=>b.addEventListener('click',async()=>{const k=b.closest('tr').dataset.key;
  document.getElementById('phkey').textContent=k;ph.innerHTML='<div class="v muted">загружаю…</div>';dh.showModal();
  try{const r=await fetch('/prices/hist/'+encodeURIComponent(k));ph.innerHTML=await r.text();}catch(e){ph.innerHTML='<div class="v muted">не загрузилось</div>';}}));
document.querySelectorAll('dialog [data-close]').forEach(b=>b.onclick=()=>b.closest('dialog').close());
document.querySelectorAll('dialog').forEach(x=>x.addEventListener('click',e=>{if(e.target===x)x.close();}));
})();
</script>"""


def _cur_opts(sel=""):
    return "".join(f'<option value="{k}"{" selected" if k == sel else ""}>{k} ({v})</option>'
                   for k, v in db.CURRENCIES.items())


@app.get("/prices", response_class=HTMLResponse)
def prices(request: Request, _=Depends(auth)):
    qp = request.query_params
    flash = ""
    if qp.get("err"):
        flash = f'<div class="err">{_esc(qp.get("err"))}</div>'
    elif qp.get("done") == "edit":
        flash = '<div class="flash">Цена изменена</div>'
    elif qp.get("done") == "same":
        flash = '<div class="flash no">Ничего не поменялось</div>'
    elif qp.get("done") == "add":
        flash = '<div class="flash">Цена добавлена</div>'
    elif qp.get("done") == "revert":
        flash = '<div class="flash">Цена возвращена из истории</div>'
    rows = db.price_all()
    trs = "".join(
        f'<tr data-key="{_esc(r["key"])}" data-title="{_esc(r["title"])}" data-amount="{_esc(r["amount"])}" '
        f'data-cur="{_esc(r["currency"])}"><td>{_esc(r["title"])}</td><td><code class="k">{{{_esc(r["key"])}}}</code></td>'
        f'<td class="pr-amt">{_esc(db.price_fmt(r["amount"], r["currency"]))}</td>'
        f'<td class="muted">{_esc(_ts(r.get("updated_at")))}</td>'
        f'<td style="white-space:nowrap"><button type="button" class="btn sm" data-pedit>изменить</button> '
        f'<button type="button" class="btn sm" data-phist>история</button></td></tr>' for r in rows)
    body = (f'<div class="page">{flash}'
            '<div class="box" style="padding:0"><table class="tbl"><thead><tr><th>название</th><th>подстановка в текст</th>'
            '<th>цена</th><th>изменена</th><th></th></tr></thead><tbody>'
            + (trs or '<tr><td colspan="5" class="muted">Цен пока нет — добавь их ниже. '
                      'Значения берём из текущих текстов бота, ничего не придумываем.</td></tr>')
            + '</tbody></table></div>'
            '<div class="box" id="add"><h3 style="margin-bottom:6px">Добавить цену</h3>'
            '<p class="hint">В текстах базы знаний цена пишется как <code class="k">{ключ}</code>, '
            'например <code class="k">{price_b}</code>. Удалять цены нельзя — только менять.</p>'
            '<form method="post" action="/prices/add" style="display:flex;gap:10px;flex-wrap:wrap;align-items:flex-start">'
            '<input class="inp" name="key" placeholder="ключ, напр. price_b" style="width:180px" required>'
            '<input class="inp" name="title" placeholder="название, напр. Категория B" style="flex:1;min-width:200px">'
            '<input class="inp" name="amount" placeholder="цена" inputmode="numeric" style="width:120px" required>'
            f'<select class="inp" name="currency" style="width:130px">{_cur_opts("EUR")}</select>'
            '<button class="btn blue">Добавить</button></form></div></div>'
            + PRICE_DIALOG % _cur_opts() + PRICE_JS)
    return page("цены", body, "price", "Цены", _n(len(rows), "цена", "цены", "цен"))


def _back(err):
    return RedirectResponse("/prices?" + urlencode({"err": str(err)}), status_code=303)


@app.post("/prices/add")
async def prices_add(request: Request, _=Depends(auth)):
    _same_site(request)
    f = await request.form()
    try:
        db.price_add(f.get("key"), f.get("title"), f.get("amount"), f.get("currency"))
    except db.PriceError as e:
        return _back(e)
    return RedirectResponse("/prices?done=add", status_code=303)


@app.post("/prices/edit/{key}")
async def prices_edit(key: str, request: Request, _=Depends(auth)):
    _same_site(request)
    if not db.price_get(key):
        raise HTTPException(404, "нет такой цены")
    f = await request.form()
    try:
        n = db.price_set(key, f.get("title"), f.get("amount"), f.get("currency"))
    except db.PriceError as e:
        return _back(e)
    return RedirectResponse("/prices?done=" + ("edit" if n else "same"), status_code=303)


@app.get("/prices/hist/{key}", response_class=HTMLResponse)
def prices_hist(key: str, _=Depends(auth)):
    if not db.price_get(key):
        raise HTTPException(404, "нет такой цены")
    vs = db.price_versions(key)
    if not vs:
        return HTMLResponse('<div class="v muted">Цена ещё не менялась.</div>')
    cur = db.price_get(key)
    out = []
    for v in vs:
        out.append(
            f'<div class="v"><div class="vh"><time>{_esc(_ts(v.get("ts")))}</time>'
            f'<span class="vt2">{_esc(PR_ACTIONS.get(v.get("action") or "", v.get("action") or ""))}</span>'
            f'<button type="submit" class="btn sm" form="fPh" formaction="/prices/revert/{_esc(key)}" name="vid" '
            f'value="{_esc(v["id"])}" onclick="return confirm(\'Вернуть цену: '
            f'{_esc(db.price_fmt(cur["amount"], cur["currency"]))} → {_esc(db.price_fmt(v["amount"], v["currency"]))}?\')">'
            f'вернуть</button></div>'
            f'<p class="vd">было: <b>{_esc(db.price_fmt(v["amount"], v["currency"]))}</b> · {_esc(v.get("title") or "")}</p></div>')
    return HTMLResponse("".join(out))


@app.post("/prices/revert/{key}")
async def prices_revert(key: str, request: Request, _=Depends(auth)):
    _same_site(request)
    f = await request.form()
    vid = (f.get("vid") or "").strip()
    v = db.price_version(int(vid)) if vid.isdigit() else None
    if not v or v["key"] != key:
        raise HTTPException(404, "нет такой версии")
    try:
        db.price_revert(int(vid))
    except db.PriceError as e:
        return _back(e)
    return RedirectResponse("/prices?done=revert", status_code=303)


# ---------------------------------------------------------------- журнал

LOG_LIMIT = 300


def _who_tag(w):
    w = (w or "").lower()
    if w in ("u", "user"):
        return '<span class="who u">клиент</span>'
    if w in ("b", "bot", "ai", "assistant"):
        return '<span class="who b">бот</span>'
    return f'<span class="who o">{_esc(w or "?")}</span>'


def _logs_tabs(tab):
    items = [("dialogs", "Диалоги"), ("changes", "Изменения"), ("system", "Система")]
    return '<div class="tabs2">' + "".join(
        f'<a href="/logs?tab={k}" class="{"on" if k == tab else ""}">{t}</a>' for k, t in items) + "</div>"


@app.get("/logs", response_class=HTMLResponse)
def logs(request: Request, _=Depends(auth)):
    qp = request.query_params
    tab = qp.get("tab") if qp.get("tab") in ("dialogs", "changes", "system") else "dialogs"
    c = db.conn()
    if tab == "dialogs":
        who = qp.get("who") if qp.get("who") in ("u", "b") else ""
        q = (qp.get("q") or "").strip()
        uid = (qp.get("uid") or "").strip()
        live = qp.get("live") == "1"
        sql = ("SELECT l.id, l.uid, l.who, l.txt, l.ts, d.name, d.uname, d.phone FROM log l "
               "LEFT JOIN leads d ON d.uid = l.uid WHERE 1=1")
        args = []
        if who == "u":
            sql += " AND l.who IN ('u','user')"
        elif who == "b":
            sql += " AND (l.who IS NULL OR l.who NOT IN ('u','user'))"
        if uid.isdigit():
            sql += " AND l.uid = ?"
            args.append(int(uid))
        if q:
            sql += " AND l.txt LIKE ?"
            args.append("%" + q.replace("%", "").replace("_", "") + "%")
        sql += " ORDER BY l.id DESC LIMIT %d" % LOG_LIMIT
        try:
            rows = [_d(r) for r in c.execute(sql, args)]
        except sqlite3.OperationalError:
            rows = []
        trs = "".join(
            f'<tr><td class="t">{_esc(_ts(r.get("ts")))}</td>'
            f'<td class="w"><a href="/lead/{_esc(r.get("uid"))}">{_esc(_who(r))}</a>'
            + (f'<div class="muted" style="font-size:12px">{_esc(r.get("phone"))}</div>' if _has_phone(r) else "")
            + f'</td><td style="width:70px">{_who_tag(r.get("who"))}</td><td class="x">{_esc(r.get("txt"))}</td></tr>'
            for r in rows)

        def o(v, t):
            return f'<option value="{v}"{" selected" if v == who else ""}>{t}</option>'
        bar = (f'<form class="lgbar" method="get"><input type="hidden" name="tab" value="dialogs">'
               f'<select name="who">{o("", "Все сообщения")}{o("u", "Только клиенты")}{o("b", "Только бот")}</select>'
               f'<input name="q" value="{_esc(q)}" placeholder="Текст содержит…" style="width:240px">'
               f'<input name="uid" value="{_esc(uid)}" placeholder="id лида" style="width:110px" inputmode="numeric">'
               f'<label><input type="checkbox" name="live" value="1"{" checked" if live else ""} '
               f'onchange="this.form.submit()">обновлять каждые 15 с</label>'
               f'<button class="btn sm blue">Показать</button>'
               f'<a class="btn sm" href="/logs">Сбросить</a></form>')
        body = (_logs_tabs(tab) + bar
                + f'<p class="muted" style="margin:0 0 8px">Последние {LOG_LIMIT} сообщений, новые сверху. '
                  'Клик по имени — карточка лида с полным диалогом.</p>'
                + '<div class="box" style="padding:0"><table class="lg">'
                + (trs or '<tr><td class="muted">Сообщений нет</td></tr>') + '</table></div>')
        if live:
            body += '<script>setTimeout(()=>location.reload(),15000)</script>'
        counter = _n(len(rows), "сообщение", "сообщения", "сообщений")
    elif tab == "changes":
        ev = []
        try:
            for v in c.execute("SELECT v.kb_id, v.action, v.ts, v.q, v.a, k.a AS now_a FROM kb_versions v "
                               "LEFT JOIN kb k ON k.id = v.kb_id ORDER BY v.id DESC LIMIT 200"):
                v = _d(v)
                what = (f'<a href="/kb#kb{_esc(v["kb_id"])}">запись #{_esc(v["kb_id"])}</a> · {_esc(v.get("q") or "")}')
                det = ""
                if v.get("now_a") is not None and v.get("now_a") != v.get("a") and v["action"] in ("edit", "replace", "revert"):
                    det = (f'<div class="muted" style="font-size:12.5px">было: {_esc((v.get("a") or "")[:160])}</div>'
                           f'<div style="font-size:12.5px">сейчас: {_esc((v.get("now_a") or "")[:160])}</div>')
                ev.append((v["ts"] or 0, "База знаний", ACTIONS.get(v["action"], v["action"]), what + det))
        except sqlite3.OperationalError:
            pass
        try:
            for v in c.execute("SELECT v.key, v.action, v.ts, v.amount, v.currency, p.amount AS na, p.currency AS nc "
                               "FROM prices_versions v LEFT JOIN prices p ON p.key = v.key ORDER BY v.id DESC LIMIT 200"):
                v = _d(v)
                ev.append((v["ts"] or 0, "Цены", PR_ACTIONS.get(v["action"], v["action"]),
                           f'<code class="k">{{{_esc(v["key"])}}}</code> было {_esc(db.price_fmt(v["amount"], v["currency"]))}'
                           + (f' · сейчас {_esc(db.price_fmt(v["na"], v["nc"]))}' if v.get("na") is not None else "")))
        except sqlite3.OperationalError:
            pass
        ev.sort(key=lambda e: -e[0])
        trs = "".join(f'<tr><td class="t">{_esc(_ts(t))}</td><td class="w">{_esc(sec)}</td>'
                      f'<td style="width:150px"><span class="who o">{_esc(act)}</span></td><td class="x">{what}</td></tr>'
                      for t, sec, act, what in ev[:300])
        body = (_logs_tabs(tab) + '<p class="muted" style="margin:0 0 8px">Все правки базы знаний и цен, новые сверху. '
                'Вернуть старую версию — в самой записи, кнопка «история».</p>'
                + '<div class="box" style="padding:0"><table class="lg">'
                + (trs or '<tr><td class="muted">Изменений пока не было</td></tr>') + '</table></div>')
        counter = _n(len(ev[:300]), "событие", "события", "событий")
    else:
        def cnt(sql):
            try:
                return c.execute(sql).fetchone()[0]
            except sqlite3.OperationalError:
                return "—"
        ns = NOTIFY_STATE
        d0 = datetime.now(TZ).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        last = cnt("SELECT MAX(ts) FROM log")
        items = [
            ("Последнее сообщение в боте", _ts(last) if isinstance(last, (int, float)) else "—"),
            ("Сообщений сегодня", cnt("SELECT COUNT(*) FROM log WHERE ts >= %d" % int(d0))),
            ("Сообщений всего", cnt("SELECT COUNT(*) FROM log")),
            ("Лидов всего", cnt("SELECT COUNT(*) FROM leads")),
            ("Уведомления менеджеру", ("включены" if ns["on"] else "выключены") + f' · отправлено с запуска: {ns["sent"]}'),
            ("Ошибка уведомлений", ns["err"] or "нет"),
            ("Целостность базы", db.integrity()),
            ("Версия базы знаний", db.kb_version_no()),
            ("Записей в базе знаний", f'{cnt("SELECT COUNT(*) FROM kb WHERE archived=0")} активных · '
                                      f'{cnt("SELECT COUNT(*) FROM kb WHERE archived=1")} в архиве'),
            ("Последний бэкап", os.path.basename(_latest_backup() or "") or "нет"),
        ]
        body = (_logs_tabs(tab) + '<p class="muted" style="margin:0 0 8px">Если бот молчит, сначала смотри '
                '«Последнее сообщение в боте». Ошибки самого процесса бота — в Railway → Deploy Logs.</p>'
                + '<div class="sys">' + "".join(f"<span>{_esc(k)}</span><b>{_esc(v)}</b>" for k, v in items) + "</div>")
        counter = ""
    return page("журнал", f'<div class="page">{body}</div>', "logs", "Журнал", counter)


@app.get("/health")
def health():
    return {"ok": True, "ts": int(time.time())}


# ---------------------------------------------------------------- лиды

def _card(d, counts):
    uid = d.get("uid")
    st = _status(d)
    n = counts.get(uid, 0)
    if _has_phone(d):
        ph = f'<span class="ph">{_icon("phone")}{_esc(d.get("phone"))}</span>'
    else:
        ph = f'<span class="noph">{_icon("nophone")}без номера</span>'
    tags = f'<span class="tag">{_esc(STATUS_TITLES.get(st, st))}</span>'
    if d.get("country"):
        tags += f'<span class="tag">{_esc(d["country"])}</span>'
    created = _ts(d.get("created"))
    dot = f'<i class="dot d-{st}"></i>' if st in ("new", "handoff", "done", "dead") else ""
    return (f'<a class="card" href="/lead/{_esc(uid)}" data-s="{_esc(_search_text(d))}">'
            f'<div class="c1">{ph}<time title="последняя активность">{_esc(_ts(d.get("updated") or d.get("created")))}</time></div>'
            f'<div class="c2">{_esc(_who(d))}</div>'
            f'<div class="c3"><span>{_n(n, "реплика", "реплики", "реплик")}</span>{tags}'
            + (f'<span title="дата создания">· создан {_esc(created)}</span>' if created else "") + f"</div>{dot}</a>")


@app.get("/", response_class=HTMLResponse)
def index(request: Request, _=Depends(auth)):
    f = _filters(request)
    leads, counts = _all_leads()
    shown = _apply(leads, f)
    stages = [f["stage"]] if f["stage"] else _all_stages(leads)
    cols = []
    for i, s in enumerate(_all_stages(leads)):
        if s not in stages:
            continue
        items = [d for d in shown if (d.get("stage") or "") == s]
        n = len(items)
        nph = sum(1 for d in items if _has_phone(d))
        cards = "".join(_card(d, counts) for d in items[:CARDS_PER_COL]) or '<div class="empty">Нет лидов</div>'
        if n > CARDS_PER_COL:
            cards += f'<a class="more" href="/list{_qs(f, stage=s)}">ещё {n - CARDS_PER_COL} — открыть списком</a>'
        cols.append(f'<section class="col{" e" if not n else ""}" style="--c:{COL_COLORS[i % len(COL_COLORS)]}">'
                    f'<div class="colh"><b title="{_esc(_stage_title(s))}">{_esc(_stage_title(s))}</b>'
                    f'<span>{_n(n, "лид", "лида", "лидов")}' + (f' · <em>{nph} с ном.</em>' if nph else "")
                    + f'</span></div>{cards}</section>')
    total = len(shown)
    nph = sum(1 for d in shown if _has_phone(d))
    counter = f'{_n(total, "лид", "лида", "лидов")}:<b>{nph} с номером</b>'
    actions = f'<a class="btn" href="/export.csv{_qs(f)}">Экспорт CSV</a>'
    body = _summary(f, leads, "/") + f'<div class="board">{"".join(cols)}</div>'
    return page("лиды", body, "board", "Лиды", counter, actions, _search_bar(f, leads, "/"), views=True)


@app.get("/list", response_class=HTMLResponse)
def leads_list(request: Request, _=Depends(auth)):
    f = _filters(request)
    leads, counts = _all_leads()
    shown = _apply(leads, f)
    sort = f["sort"] or "updated"
    if sort in ("created", "updated"):
        shown.sort(key=lambda d: _epoch(d.get(sort)) or 0, reverse=True)
    elif sort == "msgs":
        shown.sort(key=lambda d: counts.get(d.get("uid"), 0), reverse=True)
    trs = []
    for d in shown:
        uid = d.get("uid")
        st = _status(d)
        cls = " st-" + st if st in STATUSES else ""
        geo = " / ".join(x for x in [d.get("country"), d.get("geo")] if x)
        ph = (f'<span class="ph">{_icon("phone")}{_esc(d.get("phone"))}</span>' if _has_phone(d)
              else '<span class="noph">—</span>')
        trs.append(
            f'<tr data-s="{_esc(_search_text(d))}"><td><a href="/lead/{_esc(uid)}">{_esc(_who(d))}</a>'
            f'<div class="muted" style="font-size:12px">id {_esc(uid)}</div></td>'
            f'<td>{ph}</td><td>{_esc(geo)}</td>'
            f'<td>{_esc(_stage_title(d.get("stage") or ""))}</td>'
            f'<td><span class="st{cls}">{_esc(STATUS_TITLES.get(st, st))}</span></td>'
            f'<td>{_esc(counts.get(uid, 0))}</td>'
            f'<td class="muted">{_esc(_ts(d.get("created")))}</td>'
            f'<td class="muted">{_esc(_ts(d.get("updated")))}</td></tr>')

    def th(label, key):
        return f'<th><a href="/list{_qs(f, sort=key)}" class="{"on" if sort == key else ""}">{label}{" ↓" if sort == key else ""}</a></th>'

    body = (_summary(f, leads, "/list") +
            '<table class="tbl"><thead><tr><th>лид</th><th>телефон</th><th>страна</th><th>этап</th>'
            f'<th>статус</th>{th("реплик", "msgs")}{th("создан", "created")}{th("активность", "updated")}</tr></thead><tbody>'
            + ("".join(trs) or '<tr><td colspan="8" class="muted">по этим фильтрам никого</td></tr>') + "</tbody></table>")
    total = len(shown)
    return page("лиды — список", body, "list", "Лиды", _n(total, "лид", "лида", "лидов"),
                f'<a class="btn" href="/export.csv{_qs(f)}">Экспорт CSV</a>', _search_bar(f, leads, "/list"),
                views=True)


@app.get("/stats", response_class=HTMLResponse)
def stats(request: Request, _=Depends(auth)):
    f = _filters(request)
    leads, counts = _all_leads()
    base = _apply(leads, f, ignore=("stage",))
    total = len(base)
    nph = sum(1 for d in base if _has_phone(d))
    handoff = sum(1 for d in base if _status(d) == "handoff")
    done = sum(1 for d in base if _status(d) == "done")
    msgs = sum(counts.get(d.get("uid"), 0) for d in base)

    kpis = (f'<div class="kpis"><a class="kpi" href="/{_qs(f)}"><b>{total}</b><span>лидов</span></a>'
            f'<a class="kpi" href="/{_qs(f, phone="yes")}"><b>{nph}<small>{_pct(nph, total)}</small></b>'
            f'<span>оставили номер</span></a>'
            f'<a class="kpi" href="/{_qs(f, status=["handoff"])}"><b>{handoff}</b><span>переданы менеджеру</span></a>'
            f'<a class="kpi" href="/{_qs(f, status=["done"])}"><b>{done}</b><span>успешно</span></a>'
            f'<div class="kpi"><b>{msgs}</b><span>реплик</span></div>')
    try:
        import ai
        st_ai = ai.state()
        kpis += (f'<div class="kpi"><b style="color:{"#2c8a45" if st_ai["ok"] else "#b84747"}">'
                 f'{"работает" if st_ai["ok"] else "выключен"}</b><span>AI · ошибок подряд: {st_ai["hits"]}'
                 + (f' · до включения {st_ai["left"]} с' if st_ai["left"] else "") + "</span></div>")
    except Exception:
        pass
    ns = NOTIFY_STATE
    kpis += (f'<div class="kpi"><b style="color:{"#2c8a45" if ns["on"] else "#92989b"}">'
             f'{"включены" if ns["on"] else "выключены"}</b><span>уведомления менеджеру · отправлено {ns["sent"]}'
             + (f'<br><span class="bad">{_esc(ns["err"])}</span>' if ns["err"] else "") + "</span></div></div>")

    # воронка: сколько дошли до каждого этапа (этап лида = самый дальний, куда он дошёл)
    idx = {s: i for i, s in enumerate(ORDER)}
    known = [d for d in base if (d.get("stage") or "") in idx]
    reached = [sum(1 for d in known if idx[d["stage"]] >= i) for i in range(len(ORDER))]
    here = [sum(1 for d in known if idx[d["stage"]] == i) for i in range(len(ORDER))]
    top = reached[0] if reached else 0
    worst = None
    for i in range(1, len(ORDER)):
        if reached[i - 1] >= 5:  # на маленьких цифрах проценты врут
            ratio = reached[i] / reached[i - 1]
            if worst is None or ratio < worst[2]:
                worst = (i, reached[i - 1] - reached[i], ratio)
    rows = []
    for i, s in enumerate(ORDER):
        conv = _pct(reached[i], reached[i - 1]) if i else "—"
        bad = i and reached[i - 1] >= 5 and reached[i] / reached[i - 1] < 0.6
        rows.append(
            f'<tr style="--c:{COL_COLORS[i % len(COL_COLORS)]}"><td>{_esc(_stage_title(s))}</td>'
            f'<td class="w"><div class="track"><div class="bar" style="width:{max(1, int(100 * reached[i] / top)) if top else 1}%">'
            f'{reached[i]}</div></div></td>'
            f'<td>{_pct(reached[i], top)}</td><td class="{"bad" if bad else ""}">{conv}</td>'
            f'<td><a href="/{_qs(f, stage=s)}">{here[i]}</a></td></tr>')
    hint = ("Лид считается дошедшим до этапа, если сейчас он на нём или дальше. "
            "«Стоят тут» — где лиды сейчас остановились, клик открывает их на доске.")
    if worst and worst[1] > 0:
        i = worst[0]
        hint += (f' <b class="bad">Самый слабый шаг: «{_esc(_stage_title(ORDER[i - 1]))}» → '
                 f'«{_esc(_stage_title(ORDER[i]))}» — проходят {round(100 * worst[2])}%, теряем {worst[1]}.</b>')
    funnel = (f'<div class="box"><h3>Воронка по этапам</h3><p class="hint">{hint}</p>'
              '<table class="fn"><thead><tr><th>этап</th><th>дошли</th><th>от входа</th><th>конверсия шага</th>'
              f'<th>стоят тут</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>')

    # лиды по дням: с номером / без
    ndays = 30 if f["period"] == "30d" else 14
    d_today = datetime.now(TZ).date()
    by_day = _apply(leads, f, ignore=("period", "stage"))
    buckets = {d_today - timedelta(days=k): [0, 0] for k in range(ndays)}
    for d in by_day:
        e = _epoch(d.get("created"))
        if e is None:
            continue
        day = datetime.fromtimestamp(e, TZ).date()
        if day in buckets:
            buckets[day][0 if _has_phone(d) else 1] += 1
    peak = max([a + b for a, b in buckets.values()] + [1])
    bars = ""
    for day in sorted(buckets):
        a, b = buckets[day]
        bars += (f'<div class="day" title="{day:%d.%m}: всего {a + b}, с номером {a}"><span class="v">{a + b or ""}</span>'
                 f'<div class="s"><i class="p" style="height:{int(150 * a / peak)}px"></i>'
                 f'<i class="n" style="height:{int(150 * b / peak)}px"></i></div>'
                 f'<span class="x">{"сег." if day == d_today else f"{day:%d.%m}"}</span></div>')
    days = (f'<div class="box"><h3>Новые лиды по дням</h3><p class="hint">Последние {ndays} дней, по дате создания.</p>'
            f'<div class="days">{bars}</div><div class="legend"><span><i style="background:#4fbf6b"></i>оставили номер</span>'
            f'<span><i style="background:#c9d6e3"></i>без номера</span></div></div>')

    # статусы и страны
    sc = {}
    for d in base:
        sc[_status(d)] = sc.get(_status(d), 0) + 1
    st_rows = "".join(
        f'<tr><td><a class="st st-{_esc(k)}" href="/{_qs(f, status=[k])}">{_esc(STATUS_TITLES.get(k, k))}</a></td>'
        f'<td class="w"><div class="track"><div class="bar" style="--c:#c1d8f7;width:{int(100 * v / max(total, 1))}%">{v}</div></div></td>'
        f'<td>{_pct(v, total)}</td></tr>' for k, v in sorted(sc.items(), key=lambda x: -x[1]))
    cc = {}
    for d in base:
        k = d.get("country") or "—"
        cc.setdefault(k, [0, 0])
        cc[k][0] += 1
        cc[k][1] += 1 if _has_phone(d) else 0
    c_rows = "".join(
        f'<tr><td>{_esc(k)}</td><td class="w"><div class="track"><div class="bar" style="--c:#d9e6f2;width:{int(100 * v[0] / max(total, 1))}%">{v[0]}</div></div></td>'
        f'<td class="ok">{_pct(v[1], v[0])} с ном.</td></tr>' for k, v in sorted(cc.items(), key=lambda x: -x[1][0])[:10])
    two = (f'<div class="two"><div class="box"><h3>Статусы</h3><p class="hint">Клик — открыть этих лидов.</p>'
           f'<table class="fn">{st_rows or "<tr><td>пусто</td></tr>"}</table></div>'
           f'<div class="box"><h3>Страны</h3><p class="hint">Топ-10 и доля оставивших номер.</p>'
           f'<table class="fn">{c_rows or "<tr><td>пусто</td></tr>"}</table></div></div>')
    body = f'<div class="page">{kpis}{funnel}{days}{two}</div>'
    return page("аналитика", body, "stats", "Аналитика", search=_search_bar(f, leads, "/stats"))


def _csv_safe(v):
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@") and not re.fullmatch(r"[+\-]?\d[\d\s()\-]*", s) else s


@app.get("/export.csv")
def export_csv(request: Request, _=Depends(auth)):
    f = _filters(request)
    rows = _apply([_d(r) for r in db.conn().execute("SELECT * FROM leads ORDER BY uid")], f)
    cols = []
    for r in rows:
        for k in r:
            if k not in cols:
                cols.append(k)
    buf = io.StringIO()
    buf.write("﻿")  # чтобы Excel открыл кириллицу
    w = csv.DictWriter(buf, fieldnames=cols or ["uid"], extrasaction="ignore")
    w.writeheader()
    for r in rows:
        w.writerow({k: _csv_safe(v) for k, v in r.items()})
    name = "leads-" + datetime.now(TZ).strftime("%Y%m%d-%H%M") + ".csv"
    return Response(buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="%s"' % name})


def _latest_backup():
    d = C.BACKUP_DIR
    if not os.path.isdir(d):
        return None
    files = [os.path.join(d, f) for f in os.listdir(d) if f.endswith(".db")]
    return max(files, key=os.path.getmtime) if files else None


@app.get("/backup")
def backup(_=Depends(auth)):
    try:
        path = db.backup()
    except Exception as e:
        return JSONResponse({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}, status_code=500)
    return JSONResponse({"ok": True, "file": os.path.basename(path),
                         "bytes": os.path.getsize(path), "url": "/backup/download"})


@app.get("/backup/download")
def backup_download(_=Depends(auth)):
    p = _latest_backup()
    if not p:
        raise HTTPException(404, "бэкапов нет")
    return FileResponse(p, filename=os.path.basename(p), media_type="application/octet-stream")


def _tg_link(d):
    if d.get("uname"):
        return "https://t.me/" + str(d["uname"]).lstrip("@")
    return "tg://user?id=%s" % d.get("uid")


@app.get("/lead/{uid}", response_class=HTMLResponse)
def lead(uid: int, _=Depends(auth)):
    c = db.conn()
    row = c.execute("SELECT * FROM leads WHERE uid=?", (uid,)).fetchone()
    if not row:
        raise HTTPException(404, "нет такого лида")
    d = _d(row)
    msgs = [_d(r) for r in c.execute("SELECT * FROM log WHERE uid=? ORDER BY id", (uid,))]
    skip = {"uid", "name", "phone", "stage", "status", "created", "updated"}
    fields = "".join(f'<div class="f"><span>{_esc(k)}</span><b>{_esc(v)}</b></div>'
                     for k, v in d.items() if k not in skip and v not in (None, ""))
    ce, ue = _epoch(d.get("created")), _epoch(d.get("updated"))
    dates = ""
    if ce:
        dates += f'<div class="f"><span>создан</span><b>{_esc(_ts(ce))}</b></div>'
    if ue:
        dates += f'<div class="f"><span>активность</span><b>{_esc(_ts(ue))}</b></div>'
    if ce:
        days = max(0, int((time.time() - ce) // 86400))
        dates += f'<div class="f"><span>в воронке</span><b>{_n(days, "день", "дня", "дней") if days else "меньше дня"}</b></div>'
    stage = d.get("stage") or ""
    stages = ORDER if stage in ORDER else ORDER + [stage]
    pos = stages.index(stage) if stage in stages else -1
    color = COL_COLORS[pos % len(COL_COLORS)] if pos >= 0 else "#99ccff"
    bar = "".join(f'<i class="{"on" if i <= pos else ""}" title="{_esc(_stage_title(s))}"></i>' for i, s in enumerate(stages))
    if _has_phone(d):
        phone = str(d.get("phone"))
        tel = re.sub(r"[^\d+]", "", phone)
        ph = (f'<div class="bigph">{_icon("phone")}{_esc(phone)}</div>'
              f'<div class="lbtns"><a class="btn sm blue" href="tel:{_esc(tel)}">{_icon("phone")}Позвонить</a>'
              f'<a class="btn sm" href="#" data-copy="{_esc(phone)}">{_icon("copy")}Копировать</a>'
              f'<a class="btn sm" href="{_esc(_tg_link(d))}" target="_blank">{_icon("tg")}Telegram</a></div>')
    else:
        ph = (f'<div class="bigph no">{_icon("nophone")}номер не оставил</div>'
              f'<div class="lbtns"><a class="btn sm" href="{_esc(_tg_link(d))}" target="_blank">{_icon("tg")}Написать в Telegram</a></div>')
    lines = []
    for m in msgs:
        user = (m.get("who") or "") in ("u", "user")
        lines.append(f'<div class="msg {"bot" if not user else ""}"><div class="b"><span class="m">'
                     f'{"клиент" if user else "бот"} · {_esc(_ts(m.get("ts")))}</span>{_esc(m.get("txt"))}</div></div>')
    rev = REVIEWS.get(uid)
    rev_html = (f'<div class="note"><div class="m">Разбор AI · {_esc(_ts(rev[0]))}</div><pre>{_esc(rev[1])}</pre></div>'
                if rev else "")
    st = _status(d)
    body = (f'<div class="lead"><aside class="lside"><div class="lhead" style="--c:{color}">'
            f'<a class="back" href="/">← к воронке</a><h2>{_esc(_who(d))}</h2>'
            f'<div class="sub">id {uid} · <span class="st st-{_esc(st)}">{_esc(STATUS_TITLES.get(st, st))}</span></div>'
            f'{ph}<div class="stagebar">{bar}</div>'
            f'<div class="stagename"><b>{_esc(_stage_title(stage))}</b>'
            + (f'<span>этап {pos + 1} из {len(stages)}</span>' if pos >= 0 else "") + '</div></div>'
            f'<div class="fields">{dates}{fields}</div></aside>'
            f'<section class="feed">{rev_html}<div class="feedh">Диалог · {len(msgs)}</div>'
            + ("".join(lines) or '<span class="muted">реплик нет</span>') + "</section></div>")
    actions = f'<a class="btn blue" href="/lead/{uid}/ai">Разобрать через AI</a>'
    return page("лид %d" % uid, body, "board", "Лид", actions=actions)


@app.get("/lead/{uid}/ai")
async def lead_ai(uid: int, _=Depends(auth)):
    c = db.conn()
    if not c.execute("SELECT 1 FROM leads WHERE uid=?", (uid,)).fetchone():
        raise HTTPException(404, "нет такого лида")
    msgs = [_d(r) for r in c.execute("SELECT who, txt FROM log WHERE uid=? ORDER BY id", (uid,))]
    if not msgs:
        REVIEWS[uid] = (time.time(), "Реплик нет.")
        return RedirectResponse("/lead/%d" % uid, status_code=303)
    text = "\n".join(("Клиент: " if (m.get("who") or "") in ("u", "user") else "Бот: ") + (m.get("txt") or "")
                     for m in msgs)
    if not C.VENICE_KEY:
        REVIEWS[uid] = (time.time(), "VENICE_KEY не задан.")
        return RedirectResponse("/lead/%d" % uid, status_code=303)
    payload = {"model": C.AI_MODEL, "temperature": 0.3, "max_tokens": 700,
               "messages": [{"role": "system", "content": (
                   "Ты аналитик продаж водительских прав ЕС. По транскрипту дай разбор: "
                   "1) готовность 1-10 и почему; 2) что упустил бот; 3) возражения дословно; "
                   "4) риск потерять лида; 5) следующий шаг менеджера. До 180 слов.")},
                   {"role": "user", "content": text[-9000:]}]}
    try:
        async with httpx.AsyncClient(timeout=60) as cl:
            r = await cl.post("https://api.venice.ai/api/v1/chat/completions",
                              headers={"Authorization": "Bearer " + C.VENICE_KEY}, json=payload)
            r.raise_for_status()
            out = r.json()["choices"][0]["message"]["content"]
    except Exception as e:
        out = "ошибка: %s: %s" % (type(e).__name__, e)
    REVIEWS[uid] = (time.time(), out)
    return RedirectResponse("/lead/%d" % uid, status_code=303)


# ---------------------------------------------------------------- уведомления менеджеру

NOTIFY_STATE = {"on": False, "sent": 0, "err": ""}
NOTIFY_EVERY = 20
TG_API = os.getenv("TG_API", "https://api.telegram.org")


def _notify_file():
    return os.path.join(getattr(C, "DATA_DIR", ".") or ".", "admin_notified.json")


def _notify_load():
    try:
        with open(_notify_file()) as fh:
            return set(str(x) for x in json.load(fh))
    except FileNotFoundError:
        return None
    except Exception:
        return set()


def _notify_save(seen):
    p = _notify_file()
    tmp = p + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(sorted(seen), fh)
    os.replace(tmp, p)


def _public_url():
    u = os.getenv("ADMIN_URL") or os.getenv("RAILWAY_PUBLIC_DOMAIN") or ""
    if u and not u.startswith("http"):
        u = "https://" + u
    return u.rstrip("/")


def _notify_text(d):
    e = html.escape
    lines = ["📞 <b>Новый номер от лида</b>", "",
             f"<b>{e(_who(d))}</b>",
             f"Телефон: <code>{e(str(d.get('phone')))}</code>"]
    geo = " / ".join(str(x) for x in [d.get("country"), d.get("geo")] if x)
    if geo:
        lines.append(f"Страна: {e(geo)}")
    lines.append(f"Этап: {e(_stage_title(d.get('stage') or ''))}")
    if d.get("uname"):
        lines.append(f"Telegram: @{e(str(d['uname']).lstrip('@'))}")
    url = _public_url()
    if url:
        lines += ["", f'<a href="{url}/lead/{d.get("uid")}">Открыть карточку в админке</a>']
    return "\n".join(lines)


async def _notify_loop():
    token = getattr(C, "BOT_TOKEN", "")
    chat = getattr(C, "MANAGER_CHAT_ID", 0)
    if os.getenv("NOTIFY_PHONE", "1").lower() in ("0", "false", "no", "off"):
        NOTIFY_STATE["err"] = "выключено переменной NOTIFY_PHONE=0"
        return
    if not token or not chat:
        NOTIFY_STATE["err"] = "не заданы BOT_TOKEN или MANAGER_CHAT_ID"
        return
    NOTIFY_STATE["on"] = True
    await asyncio.sleep(5)
    async with httpx.AsyncClient(timeout=20) as cl:
        while True:
            try:
                rows = await asyncio.to_thread(lambda: [_d(r) for r in db.conn().execute("SELECT * FROM leads")])
                with_ph = {str(d.get("uid")): d for d in rows if _has_phone(d)}
                seen = _notify_load()
                if seen is None:  # первый запуск: старых лидов не рассылаем
                    _notify_save(set(with_ph))
                    seen = set(with_ph)
                fresh = [d for u, d in with_ph.items() if u not in seen]
                for d in fresh[:20]:
                    r = await cl.post(f"{TG_API}/bot{token}/sendMessage",
                                      json={"chat_id": chat, "text": _notify_text(d), "parse_mode": "HTML",
                                            "disable_web_page_preview": True})
                    if r.status_code == 200:
                        seen.add(str(d.get("uid")))
                        NOTIFY_STATE["sent"] += 1
                        NOTIFY_STATE["err"] = ""
                    else:
                        NOTIFY_STATE["err"] = "Telegram ответил %s: %s" % (r.status_code, r.text[:120])
                        log.warning("notify: %s", NOTIFY_STATE["err"])
                        break
                    await asyncio.sleep(0.5)
                if fresh:
                    _notify_save(seen)
            except Exception as ex:
                NOTIFY_STATE["err"] = ("%s: %s" % (type(ex).__name__, ex)).replace(token, "***")[:200]
                log.warning("notify loop: %s", NOTIFY_STATE["err"])
            await asyncio.sleep(NOTIFY_EVERY)


@app.on_event("startup")
async def _start_notifier():
    try:
        db.init()
        db.migrate()
    except Exception as ex:          # гонка с ботом не должна ронять uvicorn
        log.warning("schema: %s", ex)
    asyncio.create_task(_notify_loop())
