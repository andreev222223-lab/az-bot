"""admin.py — панель лидов в стиле amoCRM. FastAPI + HTTPBasic, троттлинг по IP.

Текстов здесь нет. База знаний наполняется из kb_seed.py.
Страницы: / (канбан по этапам), /list (список), /lead/{uid} (карточка),
/stats (воронка), /kb (база знаний), /export.csv, /backup.
"""
import csv
import html
import io
import os
import secrets
import sqlite3
import time
from datetime import datetime, timezone

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials

import config as C
import db
from kb_seed import KB

app = FastAPI(title="az-bot admin", docs_url=None, redoc_url=None)
security = HTTPBasic(auto_error=False)

MAX_FAILS = 8
LOCK_SEC = 600
FAILS = {}
REVIEWS = {}

ORDER = list(C.ORDER)
# Необязательно: в config.py можно задать STAGE_TITLES = {"geo": "Страна", ...}
STAGE_TITLES = dict(getattr(C, "STAGE_TITLES", {}) or {})
STATUSES = ["bot", "new", "active", "handoff", "done", "dead"]
STATUS_TITLES = {"bot": "бот", "new": "новый", "active": "в работе", "handoff": "передан",
                 "done": "успешно", "dead": "закрыт"}
# Цвет полоски под заголовком колонки — как этапы воронки в amoCRM
COL_COLORS = ["#99ccff", "#ffff99", "#ffcc66", "#ff9966", "#ccff66", "#87f2c0",
              "#f9deff", "#deff81", "#ffc8c8", "#c1e0ff"]


def _esc(x):
    return html.escape("" if x is None else str(x))


def _d(row):
    try:
        return dict(row)
    except Exception:
        return {}


def _ts(x):
    if not x:
        return ""
    if isinstance(x, (int, float)):
        try:
            return datetime.fromtimestamp(x, timezone.utc).strftime("%d.%m %H:%M")
        except Exception:
            return str(x)
    return str(x)[:16]


def _stage_title(s):
    return STAGE_TITLES.get(s, s or "без этапа")


def _plural(n, one, few, many):
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def _fail(ip):
    rec = FAILS.setdefault(ip, [0, 0.0])
    rec[0] += 1
    if rec[0] >= MAX_FAILS:
        rec[1] = time.time() + LOCK_SEC


def auth(request: Request, cred: HTTPBasicCredentials | None = Depends(security)):
    ip = request.client.host if request.client else "?"
    rec = FAILS.get(ip)
    if rec and rec[1] > time.time():
        raise HTTPException(429, "слишком много попыток, подожди %d с" % int(rec[1] - time.time()))
    if cred is None:
        _fail(ip)
        raise HTTPException(401, "нужен пароль", headers={"WWW-Authenticate": 'Basic realm="az-bot"'})
    if not (secrets.compare_digest(cred.username, C.ADMIN_USER)
            and secrets.compare_digest(cred.password, C.ADMIN_PASS)):
        _fail(ip)
        raise HTTPException(401, "неверный пароль", headers={"WWW-Authenticate": 'Basic realm="az-bot"'})
    FAILS.pop(ip, None)
    return True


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
}


def _icon(name, cls=""):
    return f'<svg class="i {cls}" viewBox="0 0 24 24" aria-hidden="true">{ICONS[name]}</svg>'


CSS = """
*{box-sizing:border-box}
body{margin:0;background:#fff;color:#313942;font:13px/1.4 "PT Sans",Arial,sans-serif}
a{color:#1375ab;text-decoration:none}a:hover{text-decoration:underline}
.i{width:28px;height:28px;fill:none;stroke:currentColor;stroke-width:1.5;stroke-linecap:round;stroke-linejoin:round}
/* сайдбар */
.side{position:fixed;left:0;top:0;bottom:0;width:78px;background:#1e3a55;
  background:linear-gradient(180deg,#203f5c,#18324a);display:flex;flex-direction:column;z-index:20}
.logo{height:64px;display:flex;align-items:center;justify-content:center;background:#2d86d6;
  color:#fff;font:italic 700 16px/1 "PT Sans",Arial;letter-spacing:-.02em}
.nav a{display:flex;flex-direction:column;align-items:center;gap:4px;padding:13px 4px 11px;
  color:#8ea6bd;font-size:11px;text-align:center;line-height:1.15;text-decoration:none}
.nav a:hover{color:#fff;background:rgba(255,255,255,.05)}
.nav a.on{color:#fff;font-weight:700}
.nav a.on .i{stroke-width:1.9}
/* верхняя панель */
.wrap{margin-left:78px}
.top{position:sticky;top:0;z-index:10;height:64px;display:flex;align-items:stretch;background:#fff;
  border-bottom:1px solid #e1e4e6}
.ttl{display:flex;align-items:center;gap:16px;padding:0 22px 0 24px;border-right:1px solid #e1e4e6}
.ttl h1{margin:0;font-size:15px;font-weight:700;letter-spacing:.05em;text-transform:uppercase;white-space:nowrap}
.vt{display:flex;gap:6px}.vt a{color:#c4cacf;display:flex}.vt a.on{color:#4c8bf5}.vt .i{width:20px;height:20px}
.srch{flex:1;display:flex;align-items:center;gap:8px;padding:0 20px;color:#92989b}
.srch .i{width:18px;height:18px}
.srch input{flex:1;border:0;outline:0;font:15px "PT Sans",Arial;color:#313942;background:transparent}
.srch input::placeholder{color:#92989b}
.cnt{display:flex;align-items:center;padding:0 22px;color:#92989b;font-size:15px;white-space:nowrap}
.cnt b{color:#313942;font-weight:400;margin-left:4px}
.acts{display:flex;align-items:center;gap:10px;padding:0 16px 0 18px;border-left:1px solid #e1e4e6}
.btn{height:40px;padding:0 16px;display:inline-flex;align-items:center;gap:6px;border-radius:3px;cursor:pointer;
  border:1px solid #d4d5d8;background:#fff;color:#313942;font:700 13px "PT Sans",Arial;
  letter-spacing:.03em;text-transform:uppercase;text-decoration:none;white-space:nowrap}
.btn:hover{text-decoration:none;border-color:#b5bbc0}
.btn.blue{background:#4c8bf5;border-color:#4c8bf5;color:#fff}.btn.blue:hover{background:#3b7be6}
/* канбан */
.board{display:flex;align-items:flex-start;overflow:auto;height:calc(100vh - 64px);background:#f5f5f5;padding:0 6px}
.col{flex:0 0 268px;padding:0 5px 30px}
.colh{position:sticky;top:0;z-index:3;background:#f5f5f5;text-align:center;padding:17px 4px 11px;margin-bottom:10px;
  border-bottom:2px solid var(--c)}
.colh b{display:block;font-size:13px;letter-spacing:.04em;text-transform:uppercase;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.colh span{color:#6b7177;font-size:14px}
.card{display:block;background:#fff;border:1px solid #dbdedf;border-radius:2px;padding:8px 11px 9px;margin-bottom:6px;
  box-shadow:0 1px 2px rgba(0,0,0,.04);color:inherit;position:relative}
.card:hover{text-decoration:none;border-color:#aeb7be;box-shadow:0 2px 6px rgba(0,0,0,.07)}
.c1{display:flex;justify-content:space-between;gap:8px;font-size:13px;color:#313942}
.c1 span{overflow:hidden;white-space:nowrap;text-overflow:ellipsis}
.c1 time{color:#92989b;font-size:12px;white-space:nowrap}
.c2{color:#1375ab;font-size:14.5px;margin:1px 0 4px;overflow:hidden;white-space:nowrap;text-overflow:ellipsis}
.c3{display:flex;flex-wrap:wrap;gap:4px;align-items:center;color:#6b7177;font-size:12px;padding-right:12px}
.tag{display:inline-block;border:1px solid #d4d5d8;border-radius:2px;padding:0 4px;font-size:11px;line-height:16px;color:#6b7177;background:#fff}
.dot{position:absolute;right:10px;bottom:11px;width:6px;height:6px;border-radius:50%}
.d-handoff{background:#f9a24b}.d-dead{background:#f37575}.d-done{background:#4fbf6b}.d-new{background:#4c8bf5}
.empty{border:1px dashed #c8cdd1;color:#92989b;text-align:center;padding:14px;font-size:13px}
/* список */
.tbl{width:100%;border-collapse:collapse;font-size:13.5px}
.tbl th{position:sticky;top:64px;background:#fff;text-align:left;font-size:12px;font-weight:700;color:#92989b;
  text-transform:uppercase;letter-spacing:.04em;padding:12px 12px;border-bottom:1px solid #e1e4e6;white-space:nowrap}
.tbl td{padding:10px 12px;border-bottom:1px solid #eceeef;vertical-align:top}
.tbl tr:hover td{background:#f7f8f9}
.muted{color:#92989b}
.st{display:inline-block;padding:1px 7px;border-radius:2px;font-size:12px;background:#eef1f3;color:#4d565e}
.st-handoff{background:#fff1e0;color:#b4691d}.st-dead{background:#fde8e8;color:#b84747}
.st-done{background:#e3f6e8;color:#2c8a45}.st-new,.st-active,.st-bot{background:#e8f0fe;color:#2f6bd1}
/* карточка лида */
.lead{display:flex;min-height:calc(100vh - 64px)}
.lside{width:390px;flex:0 0 390px;border-right:1px solid #e1e4e6;background:#fff}
.lhead{padding:22px 24px 18px;background:#f5f6f7;border-bottom:1px solid #e1e4e6}
.lhead .back{font-size:13px;color:#92989b}
.lhead h2{margin:8px 0 4px;font-size:22px;font-weight:700;color:#313942;word-break:break-word}
.lhead .sub{color:#92989b;font-size:13px}
.stagebar{display:flex;gap:2px;margin-top:14px}
.stagebar i{flex:1;height:5px;background:#dfe3e6;border-radius:1px}
.stagebar i.on{background:var(--c)}
.stagename{margin-top:6px;font-size:13px;font-weight:700}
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
/* общие блоки */
.page{padding:22px 24px;background:#f5f5f5;min-height:calc(100vh - 64px)}
.box{background:#fff;border:1px solid #dbdedf;border-radius:2px;padding:16px 18px;margin-bottom:14px}
.box h3{margin:0 0 12px;font-size:13px;text-transform:uppercase;letter-spacing:.05em}
.kpis{display:flex;gap:14px;margin-bottom:14px;flex-wrap:wrap}
.kpi{background:#fff;border:1px solid #dbdedf;border-radius:2px;padding:14px 18px;min-width:180px}
.kpi b{display:block;font-size:28px;font-weight:400;color:#313942;line-height:1.1}
.kpi span{color:#92989b;font-size:13px}
.fn td{padding:7px 10px 7px 0;font-size:13.5px;vertical-align:middle}
.bar{height:22px;background:var(--c);border-radius:1px;min-width:2px}
.inp{width:100%;border:1px solid #d4d5d8;border-radius:3px;padding:9px 10px;font:14px "PT Sans",Arial;color:#313942;outline:0;margin-bottom:10px}
.inp:focus{border-color:#4c8bf5}
textarea.inp{height:90px;resize:vertical}
.hide{display:none!important}
"""


def page(title, body, active="", head="", counter="", actions="", search=False, views=None):
    nav = [("board", "/", "Сделки"), ("list", "/list", "Список"), ("stats", "/stats", "Аналитика"),
           ("kb", "/kb", "База знаний"), ("csv", "/export.csv", "Экспорт"), ("backup", "/backup", "Бэкап")]
    nav_html = "".join(
        f'<a href="{u}" class="{"on" if k == active else ""}">{_icon(k)}<span>{t}</span></a>' for k, u, t in nav)
    vt = ""
    if views:
        vt = '<div class="vt">' + "".join(
            f'<a href="{u}" title="{t}" class="{"on" if k == active else ""}">{_icon(k)}</a>'
            for k, u, t in (("board", "/", "воронка"), ("list", "/list", "список"))) + "</div>"
    srch = (f'<label class="srch">{_icon("search")}'
            '<input id="q" placeholder="Поиск и фильтр" autocomplete="off"></label>' if search
            else '<div class="srch"></div>')
    cnt = f'<div class="cnt">{counter}</div>' if counter else ""
    act = f'<div class="acts">{actions}</div>' if actions else ""
    js = ("""<script>
const q=document.getElementById('q');
if(q){q.addEventListener('input',()=>{const v=q.value.trim().toLowerCase();
document.querySelectorAll('[data-s]').forEach(e=>e.classList.toggle('hide',v&&!e.dataset.s.includes(v)));});}
</script>""" if search else "")
    return HTMLResponse(f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{_esc(title)}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=PT+Sans:ital,wght@0,400;0,700;1,700&display=swap" rel="stylesheet">
<style>{CSS}</style></head><body>
<aside class="side"><div class="logo">az-bot</div><nav class="nav">{nav_html}</nav></aside>
<div class="wrap"><header class="top"><div class="ttl"><h1>{_esc(head or title)}</h1>{vt}</div>{srch}{cnt}{act}</header>
<main>{body}</main></div>{js}</body></html>""")


def _search_key(d):
    parts = [d.get("uid"), d.get("name"), d.get("uname"), d.get("phone"), d.get("country"), d.get("geo"),
             d.get("stage"), d.get("status")]
    return _esc(" ".join(str(x) for x in parts if x).lower())


def _who(d):
    return d.get("name") or (("@" + d["uname"]) if d.get("uname") else "") or str(d.get("uid") or "—")


def _leads_and_counts():
    c = db.conn()
    leads = [_d(r) for r in c.execute("SELECT * FROM leads ORDER BY updated DESC LIMIT 300").fetchall()]
    try:
        counts = {r[0]: r[1] for r in c.execute("SELECT uid, COUNT(*) FROM log GROUP BY uid")}
    except sqlite3.OperationalError:
        counts = {}
    return leads, counts


# ---------------------------------------------------------------- база знаний

@app.get("/kb", response_class=HTMLResponse)
def kb_list(_=Depends(auth)):
    rows = [_d(r) for r in db.kb_all(300)]
    trs = "".join(
        f'<tr data-s="{_esc((str(r["q"]) + " " + str(r["a"]) + " " + str(r["keys"])).lower())}">'
        f'<td class="muted">{_esc(r["id"])}</td><td>{_esc(r["q"])}</td>'
        f'<td style="white-space:pre-wrap">{_esc(r["a"])}</td>'
        f'<td>{"".join(f"<span class=tag>{_esc(k.strip())}</span> " for k in str(r["keys"] or "").split(",") if k.strip())}</td>'
        f'<td><a class="btn" style="height:30px;padding:0 10px;font-size:11px" href="/kb/del/{r["id"]}" '
        f'onclick="return confirm(\'Удалить запись {r["id"]}?\')">удалить</a></td></tr>' for r in rows)
    body = ('<div class="page"><div class="box" id="add"><h3>Новая запись</h3><form method="post" action="/kb/add">'
            '<input class="inp" name="q" placeholder="Вопрос клиента">'
            '<textarea class="inp" name="a" placeholder="Ответ"></textarea>'
            '<input class="inp" name="keys" placeholder="Ключи через запятую">'
            '<button class="btn blue">Сохранить</button></form></div>'
            '<div class="box" style="padding:0"><table class="tbl"><thead><tr><th>id</th><th>вопрос</th><th>ответ</th>'
            '<th>ключи</th><th></th></tr></thead>'
            f'<tbody>{trs or "<tr><td colspan=5 class=muted>пусто — нажми «Заполнить из kb_seed»</td></tr>"}</tbody></table></div></div>')
    actions = ('<a class="btn" href="/kb/seed">Заполнить из kb_seed</a>'
               '<a class="btn blue" href="#add">+ Новая запись</a>')
    n = len(rows)
    return page("база знаний", body, "kb", "База знаний",
                f'{n} {_plural(n, "запись", "записи", "записей")}', actions, search=True)


@app.post("/kb/add")
async def kb_add(request: Request, _=Depends(auth)):
    f = await request.form()
    q = (f.get("q") or "").strip()
    a = (f.get("a") or "").strip()
    k = (f.get("keys") or "").strip()
    if q and a:
        db.kb_add(q, a, k)
    return RedirectResponse("/kb", status_code=303)


@app.get("/kb/del/{i}")
def kb_del(i: int, _=Depends(auth)):
    db.kb_del(i)
    return RedirectResponse("/kb", status_code=303)


@app.get("/kb/seed")
def kb_seed(_=Depends(auth)):
    if db.kb_count() == 0:
        for x in KB:
            db.kb_add(x["q"], x["a"], x["keys"])
    return RedirectResponse("/kb", status_code=303)


@app.get("/health")
def health():
    return {"ok": True, "ts": int(time.time())}


# ---------------------------------------------------------------- лиды

def _card(d, counts):
    uid = d.get("uid")
    st = (d.get("status") or "bot").lower()
    geo = " / ".join(x for x in [d.get("country"), d.get("geo")] if x)
    line1 = " · ".join(x for x in [d.get("phone"), geo] if x) or ("@" + d["uname"] if d.get("uname") else f"id {uid}")
    n = counts.get(uid, 0)
    tags = f'<span class="tag">{_esc(STATUS_TITLES.get(st, st))}</span>'
    if d.get("country"):
        tags += f'<span class="tag">{_esc(d["country"])}</span>'
    dot = f'<i class="dot d-{st}"></i>' if st in ("new", "handoff", "done", "dead") else ""
    return (f'<a class="card" href="/lead/{_esc(uid)}" data-s="{_search_key(d)}">'
            f'<div class="c1"><span>{_esc(line1)}</span><time>{_esc(_ts(d.get("updated") or d.get("created")))}</time></div>'
            f'<div class="c2">{_esc(_who(d))}</div>'
            f'<div class="c3"><span>{n} {_plural(n, "реплика", "реплики", "реплик")}</span>{tags}</div>{dot}</a>')


@app.get("/", response_class=HTMLResponse)
def index(_=Depends(auth)):
    leads, counts = _leads_and_counts()
    stages = list(ORDER)
    for d in leads:
        s = d.get("stage") or ""
        if s not in stages:
            stages.append(s)
    cols = []
    for i, s in enumerate(stages):
        items = [d for d in leads if (d.get("stage") or "") == s]
        reps = sum(counts.get(d.get("uid"), 0) for d in items)
        n = len(items)
        cards = "".join(_card(d, counts) for d in items) or '<div class="empty">Нет лидов</div>'
        cols.append(f'<section class="col" style="--c:{COL_COLORS[i % len(COL_COLORS)]}">'
                    f'<div class="colh"><b>{_esc(_stage_title(s))}</b>'
                    f'<span>{n} {_plural(n, "лид", "лида", "лидов")}: {reps} {_plural(reps, "реплика", "реплики", "реплик")}</span></div>'
                    f'{cards}</section>')
    total = len(leads)
    reps = sum(counts.get(d.get("uid"), 0) for d in leads)
    counter = f'{total} {_plural(total, "лид", "лида", "лидов")}:<b>{reps} {_plural(reps, "реплика", "реплики", "реплик")}</b>'
    actions = '<a class="btn" href="/export.csv">Экспорт CSV</a>'
    return page("лиды", f'<div class="board">{"".join(cols)}</div>', "board", "Лиды", counter, actions,
                search=True, views=True)


@app.get("/list", response_class=HTMLResponse)
def leads_list(_=Depends(auth)):
    leads, counts = _leads_and_counts()
    trs = []
    for d in leads:
        uid = d.get("uid")
        st = (d.get("status") or "bot").lower()
        cls = " st-" + st if st in STATUSES else ""
        geo = " / ".join(x for x in [d.get("country"), d.get("geo")] if x)
        trs.append(
            f'<tr data-s="{_search_key(d)}"><td><a href="/lead/{_esc(uid)}">{_esc(_who(d))}</a>'
            f'<div class="muted" style="font-size:12px">id {_esc(uid)}</div></td>'
            f'<td>{_esc(d.get("phone") or "")}</td><td>{_esc(geo)}</td>'
            f'<td>{_esc(_stage_title(d.get("stage") or ""))}</td>'
            f'<td><span class="st{cls}">{_esc(STATUS_TITLES.get(st, st))}</span></td>'
            f'<td>{_esc(counts.get(uid, 0))}</td>'
            f'<td class="muted">{_esc(_ts(d.get("updated") or d.get("created")))}</td></tr>')
    body = ('<table class="tbl"><thead><tr><th>лид</th><th>телефон</th><th>страна</th><th>этап</th>'
            '<th>статус</th><th>реплик</th><th>обновлён</th></tr></thead><tbody>'
            + ("".join(trs) or '<tr><td colspan="7" class="muted">пусто</td></tr>') + "</tbody></table>")
    total = len(leads)
    return page("лиды — список", body, "list", "Лиды", f'{total} {_plural(total, "лид", "лида", "лидов")}',
                '<a class="btn" href="/export.csv">Экспорт CSV</a>', search=True, views=True)


@app.get("/stats", response_class=HTMLResponse)
def stats(_=Depends(auth)):
    c = db.conn()
    by_stage = {k: 0 for k in ORDER}
    for stage, n in c.execute("SELECT stage, COUNT(*) FROM leads GROUP BY stage"):
        by_stage[stage or "—"] = n
    by_status = {r[0] or "—": r[1] for r in c.execute("SELECT status, COUNT(*) FROM leads GROUP BY status")}
    try:
        msgs = c.execute("SELECT COUNT(*) FROM log").fetchone()[0]
    except sqlite3.OperationalError:
        msgs = 0
    total = c.execute("SELECT COUNT(*) FROM leads").fetchone()[0]
    peak = max(list(by_stage.values()) + [1])
    bars = "".join(
        f'<tr style="--c:{COL_COLORS[i % len(COL_COLORS)]}"><td style="width:200px">{_esc(_stage_title(k))}</td>'
        f'<td style="width:50px;text-align:right">{_esc(v)}</td><td>'
        f'<div class="bar" style="width:{int(100 * v / peak)}%"></div></td></tr>'
        for i, (k, v) in enumerate(by_stage.items()))
    st_rows = "".join(
        f'<tr><td style="width:200px"><span class="st st-{_esc(k)}">{_esc(STATUS_TITLES.get(k, k))}</span></td>'
        f'<td>{_esc(v)}</td></tr>' for k, v in sorted(by_status.items()))
    ai_kpi = ""
    try:
        import ai
        st_ai = ai.state()
        ai_kpi = (f'<div class="kpi"><b style="color:{"#2c8a45" if st_ai["ok"] else "#b84747"}">'
                  f'{"работает" if st_ai["ok"] else "выключен"}</b><span>AI · ошибок подряд: {st_ai["hits"]}'
                  + (f' · до включения {st_ai["left"]} с' if st_ai["left"] else "") + "</span></div>")
    except Exception:
        ai_kpi = ""
    body = (f'<div class="page"><div class="kpis"><div class="kpi"><b>{total}</b><span>лидов</span></div>'
            f'<div class="kpi"><b>{msgs}</b><span>реплик</span></div>{ai_kpi}</div>'
            f'<div class="box"><h3>Воронка по этапам</h3><table class="fn" style="width:100%">{bars}</table></div>'
            f'<div class="box"><h3>Статусы</h3><table class="fn">{st_rows or "<tr><td>пусто</td></tr>"}</table></div></div>')
    return page("аналитика", body, "stats", "Аналитика")


@app.get("/export.csv")
def export_csv(_=Depends(auth)):
    rows = [_d(r) for r in db.conn().execute("SELECT * FROM leads ORDER BY uid")]
    cols = []
    for r in rows:
        for k in r:
            if k not in cols:
                cols.append(k)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols or ["uid"], extrasaction="ignore")
    w.writeheader()
    for r in rows:
        w.writerow(r)
    name = "leads-" + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M") + ".csv"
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


@app.get("/lead/{uid}", response_class=HTMLResponse)
def lead(uid: int, _=Depends(auth)):
    c = db.conn()
    row = c.execute("SELECT * FROM leads WHERE uid=?", (uid,)).fetchone()
    if not row:
        raise HTTPException(404, "нет такого лида")
    d = _d(row)
    msgs = [_d(r) for r in c.execute("SELECT * FROM log WHERE uid=? ORDER BY id", (uid,))]
    skip = {"uid", "name"}
    fields = "".join(f'<div class="f"><span>{_esc(k)}</span>'
                     f'<b>{_esc(_ts(v) if k in ("created", "updated", "ts") else v)}</b></div>'
                     for k, v in d.items() if k not in skip and v not in (None, ""))
    stage = d.get("stage") or ""
    stages = ORDER if stage in ORDER else ORDER + [stage]
    pos = stages.index(stage) if stage in stages else -1
    color = COL_COLORS[pos % len(COL_COLORS)] if pos >= 0 else "#99ccff"
    bar = "".join(f'<i class="{"on" if i <= pos else ""}"></i>' for i in range(len(stages)))
    lines = []
    for m in msgs:
        user = (m.get("who") or "") in ("u", "user")
        lines.append(f'<div class="msg {"" if user else "bot"}"><div class="b"><span class="m">'
                     f'{"клиент" if user else "бот"} · {_esc(_ts(m.get("ts")))}</span>{_esc(m.get("txt"))}</div></div>')
    rev = REVIEWS.get(uid)
    rev_html = (f'<div class="note"><div class="m">Разбор AI · {_esc(_ts(rev[0]))}</div><pre>{_esc(rev[1])}</pre></div>'
                if rev else "")
    st = (d.get("status") or "bot").lower()
    body = (f'<div class="lead"><aside class="lside"><div class="lhead" style="--c:{color}">'
            f'<a class="back" href="/">← к воронке</a><h2>{_esc(_who(d))}</h2>'
            f'<div class="sub">id {uid} · <span class="st st-{_esc(st)}">{_esc(STATUS_TITLES.get(st, st))}</span></div>'
            f'<div class="stagebar">{bar}</div><div class="stagename">{_esc(_stage_title(stage))}</div></div>'
            f'<div class="fields">{fields or "<span class=muted>полей нет</span>"}</div></aside>'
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
