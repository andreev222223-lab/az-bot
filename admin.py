"""admin.py — панель лидов. FastAPI + HTTPBasic, троттлинг по IP."""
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

app = FastAPI(title="az-bot admin", docs_url=None, redoc_url=None)
security = HTTPBasic(auto_error=False)

MAX_FAILS = 8
LOCK_SEC = 600
FAILS = {}
REVIEWS = {}

ORDER = list(C.ORDER)
STATUSES = ["bot", "new", "active", "handoff", "done", "dead"]

SEED = [
 ("Сколько по времени делается?", "Срок зависит от страны: от 4 недель до 3 месяцев.", "срок,долго,время,сколько ждать,когда будет"),
 ("Можно ли общаться на русском?", "Да, с менеджером и нашим человеком общаетесь на русском. Экзамен сдаёт он, вам говорить не нужно.", "русск,язык,по-русски"),
 ("Какие документы нужны?", "Паспорт, действующие права и подтверждение прописки. Три фото, по одному.", "документ,фото,список,что нужно прислать"),
 ("Как проходит оплата?", "Двумя частями: 400 € при старте, остальное после сдачи экзамена.", "оплат,платеж,платёж,частями,рассрочк,перевод"),
 ("Что входит в сумму?", "Школа, экзамен, медкомиссия, психотест, слот, оформление и доставка. Доплат нет.", "входит,включено,за что платить"),
 ("Вернёте деньги, если передумаю?", "Возврата нет — сумма сразу уходит в работу: медкомиссия, психотест, слот.", "возврат,вернёте,обратно,передума"),
 ("Права оригинальные?", "Да, документ изготавливает и регистрирует орган страны выдачи.", "оригинал,настоящ,подделк,фальшив"),
 ("Как проверить права?", "По номеру в реестре страны выдачи. Номер дам после оформления.", "провер,реестр,база,пробе"),
 ("Заберут ли мои старые права?", "Нет, остаются при вас. Код 70 касается только обмена, мы оформляем новые.", "заберут,изымут,обмен,код 70,старые права"),
 ("Нужно ли лететь на экзамен?", "Нет. Экзамен по доверенности сдаёт наш человек, вам присутствовать не нужно.", "лететь,присутств,поехать,экзамен сдавать"),
 ("Какая гарантия?", "Доводим до результата: если не выходит — заканчиваем без доплат.", "гарант,точно получу,100"),
 ("Договор будет?", "Да, подписываем до оплаты: сроки, сумма, обязательства.", "договор,бумаги,официально"),
 ("Пришлите реквизиты", "После договора и оплаты. Сейчас нужны только ответы на вопросы.", "реквизит,счёт,счет,iban,куда платить"),
 ("Медкомиссия обязательна?", "Да, входит в работу, 400 € покрывают её и слот.", "медкомис,врач,психотест,справка"),
 ("Можно вдвоём с мужем?", "Можно, условия те же, скидок нет.", "вдвоём,вдвоем,вместе,жена,муж,друг"),
 ("Есть реферальная программа?", "За приведённого человека платим 150 € после его экзамена.", "реферал,приведу,бонус,партнёрк"),
 ("Права будут действовать по всей Европе?", "Да, права ЕС работают во всех странах Союза и не требуют замены.", "европа,действ,работать,международн"),
 ("Нужен ли стаж?", "Стаж не обязателен. Если права уже были — скажите, сколько лет за рулём.", "стаж,опыт,сколько лет"),
 ("А если не сдам?", "Экзамен сдаёт наш человек, поэтому почти не случается. Если что-то идёт не так — доводим без доплат.", "не сдам,провал,не получится"),
 ("Сколько стоит по Румынии?", "По Румынии 2000 € под ключ, больше ничего не доплачиваете.", "румыни,румыния,бухарест"),
]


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


def page(title, body, extra=""):
    return HTMLResponse(f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{_esc(title)}</title><style>
:root{{color-scheme:dark}}*{{box-sizing:border-box}}
body{{margin:0;background:#0e1116;color:#d7dce3;font:14px/1.5 -apple-system,Segoe UI,Roboto,sans-serif}}
header{{display:flex;gap:14px;align-items:center;padding:12px 18px;background:#161b22;border-bottom:1px solid #232b36;position:sticky;top:0;z-index:2}}
header b{{color:#7ee0a8}}header a{{color:#9fb0c4;text-decoration:none}}header a:hover{{color:#fff}}
main{{padding:18px}}table{{border-collapse:collapse;width:100%;font-size:13px}}
th,td{{padding:6px 8px;border-bottom:1px solid #1d242e;text-align:left;vertical-align:top}}
th{{color:#8b98a8;font-weight:600}}tr:hover td{{background:#131922}}a{{color:#6cb6ff}}
.pill{{display:inline-block;padding:1px 7px;border-radius:9px;font-size:11px;background:#1e2733;color:#a9b8c9}}
.s-bot,.s-new,.s-active{{background:#1d2b1f;color:#8fe0a1}}.s-handoff{{background:#2f2418;color:#f0b26b}}
.s-done{{background:#17283a;color:#79c0ff}}.s-dead{{background:#2b1a1a;color:#e08a8a}}
.card{{background:#141a22;border:1px solid #232b36;border-radius:10px;padding:14px;margin-bottom:14px}}
.k{{color:#8b98a8;display:inline-block;min-width:160px}}
pre{{white-space:pre-wrap;word-break:break-word;background:#0b0f14;border:1px solid #1d242e;padding:10px;border-radius:8px;font-size:12.5px;margin:0}}
.u{{color:#9ad6a6}}.b{{color:#c9d3e0}}.meta{{color:#6d7a8a;font-size:11.5px}}
.btn{{display:inline-block;padding:7px 12px;border-radius:8px;background:#1f6feb;color:#fff;text-decoration:none;font-size:13px}}
.btn.alt{{background:#22303f;color:#c9d3e0}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:10px;margin-bottom:16px}}
.stat{{background:#141a22;border:1px solid #232b36;border-radius:10px;padding:10px 12px}}
.stat b{{display:block;font-size:22px;color:#fff}}.stat span{{color:#8b98a8;font-size:12px}}
.bar{{height:8px;background:#1f6feb;border-radius:4px;min-width:2px}}
</style></head><body><header><b>az-bot</b><a href="/">лиды</a><a href="/stats">воронка</a>
<a href="/kb">база</a><a href="/export.csv">csv</a><a href="/backup">бэкап</a>
<span class="meta" style="margin-left:auto">{_esc(extra)}</span></header><main>{body}</main></body></html>""")


@app.get("/kb", response_class=HTMLResponse)
def kb_list(_=Depends(auth)):
    rows = [_d(r) for r in db.kb_all(300)]
    trs = "".join(
        f'<tr><td>{_esc(r["id"])}</td><td>{_esc(r["q"])}</td><td>{_esc(r["a"])}</td>'
        f'<td class="meta">{_esc(r["keys"])}</td>'
        f'<td><a class="btn alt" href="/kb/del/{r["id"]}">удалить</a></td></tr>' for r in rows)
    body = ('<div class="card"><h3>добавить</h3><form method="post" action="/kb/add">'
            '<p><input name="q" placeholder="вопрос клиента" style="width:100%"></p>'
            '<p><textarea name="a" placeholder="ответ" style="width:100%;height:90px"></textarea></p>'
            '<p><input name="keys" placeholder="ключи через запятую" style="width:100%"></p>'
            '<p><button class="btn">сохранить</button></p></form></div>'
            '<table><thead><tr><th>id</th><th>вопрос</th><th>ответ</th><th>ключи</th><th></th></tr></thead>'
            f'<tbody>{trs or "<tr><td colspan=5 class=meta>пусто</td></tr>"}</tbody></table>')
    return page("база знаний", body, "%d записей" % len(rows))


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
        for q, a, k in SEED:
            db.kb_add(q, a, k)
    return RedirectResponse("/kb", status_code=303)


@app.get("/health")
def health():
    return {"ok": True, "ts": int(time.time())}


@app.get("/", response_class=HTMLResponse)
def index(_=Depends(auth)):
    c = db.conn()
    rows = c.execute("SELECT * FROM leads ORDER BY updated DESC LIMIT 300").fetchall()
    leads = [_d(r) for r in rows]
    counts = {r[0]: r[1] for r in c.execute("SELECT uid, COUNT(*) FROM log GROUP BY uid")}
    trs = []
    for d in leads:
        uid = d.get("uid")
        st = (d.get("status") or "bot").lower()
        cls = " s-" + st if st in STATUSES else ""
        who = d.get("name") or d.get("uname") or uid or "—"
        geo = " / ".join(x for x in [d.get("country"), d.get("geo")] if x)
        trs.append(
            f'<tr><td><a href="/lead/{_esc(uid)}">{_esc(uid)}</a></td><td>{_esc(who)}</td>'
            f'<td>{_esc(d.get("phone") or "")}</td><td>{_esc(geo)}</td>'
            f'<td>{_esc(d.get("stage") or "")}</td>'
            f'<td><span class="pill{cls}">{_esc(st)}</span></td>'
            f'<td>{_esc(counts.get(uid, 0))}</td>'
            f'<td class="meta">{_esc(_ts(d.get("updated") or d.get("created")))}</td></tr>')
    body = (f'<div class="grid"><div class="stat"><b>{len(leads)}</b><span>в выборке</span></div>'
            f'<div class="stat"><b>{sum(counts.values())}</b><span>реплик</span></div></div>'
            '<table><thead><tr><th>uid</th><th>кто</th><th>телефон</th><th>страна</th><th>шаг</th>'
            '<th>статус</th><th>реплик</th><th>обновлён</th></tr></thead><tbody>'
            + ("".join(trs) or '<tr><td colspan="8" class="meta">пусто</td></tr>') + "</tbody></table>")
    return page("лиды", body, "выборка %d" % len(leads))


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
        f'<tr><td>{_esc(k)}</td><td>{_esc(v)}</td><td style="width:60%">'
        f'<div class="bar" style="width:{int(100 * v / peak)}%"></div></td></tr>'
        for k, v in by_stage.items())
    st_rows = "".join(f"<tr><td>{_esc(k)}</td><td>{_esc(v)}</td></tr>" for k, v in sorted(by_status.items()))
    try:
        import ai
        st_ai = ai.state()
        ai_card = (f'<div class="card"><h3>AI</h3><p>{"работает" if st_ai["ok"] else "выключен"}'
                   f' · ошибок подряд: {st_ai["hits"]}'
                   + (f' · до включения {st_ai["left"]} с' if st_ai["left"] else "") + "</p></div>")
    except Exception:
        ai_card = ""
    body = (f'<div class="grid"><div class="stat"><b>{total}</b><span>лидов</span></div>'
            f'<div class="stat"><b>{msgs}</b><span>реплик</span></div></div>' + ai_card
            + f'<div class="card"><h3>воронка</h3><table>{bars}</table></div>'
            + f'<div class="card"><h3>статусы</h3><table>{st_rows or "<tr><td>пусто</td></tr>"}</table></div>')
    return page("воронка", body)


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
    fields = "".join(f'<div><span class="k">{_esc(k)}</span>{_esc(v)}</div>'
                     for k, v in d.items() if k != "uid" and v not in (None, ""))
    lines = []
    for m in msgs:
        cls = "u" if (m.get("who") or "") in ("u", "user") else "b"
        lines.append(f'<div class="{cls}"><span class="meta">'
                     f'{"клиент" if cls == "u" else "бот"} · {_esc(_ts(m.get("ts")))}</span><br>'
                     f'{_esc(m.get("txt"))}</div>')
    rev = REVIEWS.get(uid)
    rev_html = (f'<div class="card"><h3>разбор AI</h3><pre>{_esc(rev[1])}</pre></div>' if rev else "")
    body = (f'<p><a class="btn alt" href="/">← к списку</a> '
            f'<a class="btn" href="/lead/{uid}/ai">разобрать через AI</a></p>'
            f'<div class="card"><h3>карточка {uid}</h3>{fields}</div>{rev_html}'
            f'<div class="card"><h3>диалог</h3>'
            + ("<hr>".join(lines) or '<span class="meta">реплик нет</span>') + "</div>")
    return page("лид %d" % uid, body, d.get("status") or "")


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
