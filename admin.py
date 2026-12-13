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
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
)
from fastapi.security import HTTPBasic, HTTPBasicCredentials

import config as C
import db

app = FastAPI(title="az-bot admin", docs_url=None, redoc_url=None)
security = HTTPBasic(auto_error=False)

MAX_FAILS = 8
LOCK_SEC = 600
FAILS: dict[str, list] = {}
REVIEWS: dict[int, tuple[float, str]] = {}

ORDER = list(getattr(C, "ORDER", [
    "country", "basis", "has", "cats", "age", "exp",
    "target", "geo", "confirm", "price", "ask",
    "commit", "phone", "docs", "done",
]))
STATUSES = ["new", "active", "handoff", "done", "dead"]


def _esc(x) -> str:
    return html.escape("" if x is None else str(x))


def _d(row) -> dict:
    try:
        return dict(row)
    except Exception:
        return {}


def _ts(x) -> str:
    if not x:
        return ""
    s = str(x)
    return s[:16].replace("T", " ") if len(s) > 16 else s


def _fail(ip: str) -> None:
    rec = FAILS.setdefault(ip, [0, 0.0])
    rec[0] += 1
    if rec[0] >= MAX_FAILS:
        rec[1] = time.time() + LOCK_SEC


def auth(request: Request, cred: HTTPBasicCredentials | None = Depends(security)):
    ip = request.client.host if request.client else "?"
    rec = FAILS.get(ip)
    if rec and rec[1] > time.time():
        raise HTTPException(429, f"слишком много попыток, подожди {int(rec[1] - time.time())} с")
    if cred is None:
        _fail(ip)
        raise HTTPException(401, "нужен пароль", headers={"WWW-Authenticate": 'Basic realm="az-bot"'})
    user = getattr(C, "ADMIN_USER", "admin")
    passwd = getattr(C, "ADMIN_PASS", "")
    if not (secrets.compare_digest(cred.username, user) and secrets.compare_digest(cred.password, passwd)):
        _fail(ip)
        raise HTTPException(401, "неверный пароль", headers={"WWW-Authenticate": 'Basic realm="az-bot"'})
    FAILS.pop(ip, None)
    return True


def page(title: str, body: str, extra: str = "") -> HTMLResponse:
    return HTMLResponse(f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_esc(title)}</title><style>
:root{{color-scheme:dark}}
*{{box-sizing:border-box}}
body{{margin:0;background:#0e1116;color:#d7dce3;font:14px/1.5 -apple-system,Segoe UI,Roboto,sans-serif}}
header{{display:flex;gap:14px;align-items:center;padding:12px 18px;background:#161b22;border-bottom:1px solid #232b36;position:sticky;top:0;z-index:2}}
header b{{color:#7ee0a8}}
header a{{color:#9fb0c4;text-decoration:none}}
header a:hover{{color:#fff}}
main{{padding:18px}}
table{{border-collapse:collapse;width:100%;font-size:13px}}
th,td{{padding:6px 8px;border-bottom:1px solid #1d242e;text-align:left;vertical-align:top}}
th{{color:#8b98a8;font-weight:600}}
tr:hover td{{background:#131922}}
a{{color:#6cb6ff}}
.pill{{display:inline-block;padding:1px 7px;border-radius:9px;font-size:11px;background:#1e2733;color:#a9b8c9}}
.s-new{{background:#1d2b1f;color:#8fe0a1}}
.s-handoff{{background:#2f2418;color:#f0b26b}}
.s-done{{background:#17283a;color:#79c0ff}}
.s-dead{{background:#2b1a1a;color:#e08a8a}}
.card{{background:#141a22;border:1px solid #232b36;border-radius:10px;padding:14px;margin-bottom:14px}}
.k{{color:#8b98a8;display:inline-block;min-width:160px}}
pre{{white-space:pre-wrap;word-break:break-word;background:#0b0f14;border:1px solid #1d242e;padding:10px;border-radius:8px;font-size:12.5px;margin:0}}
.u{{color:#9ad6a6}} .b{{color:#c9d3e0}}
.meta{{color:#6d7a8a;font-size:11.5px}}
.btn{{display:inline-block;padding:7px 12px;border-radius:8px;background:#1f6feb;color:#fff;text-decoration:none;border:0;cursor:pointer;font-size:13px}}
.btn.alt{{background:#22303f;color:#c9d3e0}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:10px;margin-bottom:16px}}
.stat{{background:#141a22;border:1px solid #232b36;border-radius:10px;padding:10px 12px}}
.stat b{{display:block;font-size:22px;color:#fff}}
.stat span{{color:#8b98a8;font-size:12px}}
.bar{{height:8px;background:#1f6feb;border-radius:4px;min-width:2px}}
</style></head><body>
<header><b>az-bot</b><a href="/">лиды</a><a href="/stats">воронка</a>
<a href="/export.csv">csv</a><a href="/backup">бэкап</a>
<span class="meta" style="margin-left:auto">{_esc(extra)}</span></header>
<main>{body}</main></body></html>""")


@app.get("/health")
def health():
    return {"ok": True, "ts": int(time.time())}


@app.get("/", response_class=HTMLResponse)
def index(_=Depends(auth)):
    with db.conn() as c:
        try:
            rows = c.execute("SELECT * FROM leads ORDER BY updated DESC, id DESC LIMIT 300").fetchall()
        except sqlite3.OperationalError:
            rows = c.execute("SELECT * FROM leads ORDER BY id DESC LIMIT 300").fetchall()
        leads = [_d(r) for r in rows]
        total = c.execute("SELECT COUNT(*) FROM leads").fetchone()[0]
        counts: dict = {}
        try:
            for lid, n in c.execute("SELECT lead_id, COUNT(*) FROM messages GROUP BY lead_id"):
                counts[lid] = n
        except sqlite3.OperationalError:
            pass

    trs = []
    for d in leads:
        lid = d.get("id")
        st = (d.get("status") or "new").lower()
        cls = f" s-{st}" if st in STATUSES else ""
        who = d.get("name") or d.get("username") or d.get("tg_id") or "—"
        geo = " / ".join(x for x in [d.get("country"), d.get("geo")] if x)
        trs.append(
            f"<tr><td><a href=\"/lead/{_esc(lid)}\">#{_esc(lid)}</a></td>"
            f"<td>{_esc(who)}</td>"
            f"<td>{_esc(d.get('phone') or '')}</td>"
            f"<td>{_esc(geo)}</td>"
            f"<td>{_esc(d.get('stage') or '')}</td>"
            f"<td><span class=\"pill{cls}\">{_esc(st)}</span></td>"
            f"<td>{_esc(counts.get(lid, 0))}</td>"
            f"<td class=\"meta\">{_esc(_ts(d.get('updated') or d.get('created')))}</td></tr>"
        )

    body = (
        f"<div class=\"grid\"><div class=\"stat\"><b>{total}</b><span>всего лидов</span></div>"
        f"<div class=\"stat\"><b>{len(leads)}</b><span>в выборке</span></div></div>"
        "<table><thead><tr><th>id</th><th>кто</th><th>телефон</th><th>страна</th>"
        "<th>шаг</th><th>статус</th><th>реплик</th><th>обновлён</th></tr></thead><tbody>"
        + ("".join(trs) or "<tr><td colspan=\"8\" class=\"meta\">пусто</td></tr>")
        + "</tbody></table>"
    )
    return page("лиды", body, f"всего {total}")


@app.get("/stats", response_class=HTMLResponse)
def stats(_=Depends(auth)):
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    with db.conn() as c:
        by_stage = {k: 0 for k in ORDER}
        try:
            for stage, n in c.execute("SELECT stage, COUNT(*) FROM leads GROUP BY stage"):
                if stage in by_stage:
                    by_stage[stage] = n
                else:
                    by_stage[stage or "—"] = n
        except sqlite3.OperationalError:
            pass
        by_status = {}
        try:
            for st, n in c.execute("SELECT status, COUNT(*) FROM leads GROUP BY status"):
                by_status[st or "—"] = n
        except sqlite3.OperationalError:
            pass
        try:
            today_n = c.execute("SELECT COUNT(*) FROM leads WHERE substr(created,1,10)=?", (today,)).fetchone()[0]
        except sqlite3.OperationalError:
            today_n = 0
        try:
            msgs_n = c.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        except sqlite3.OperationalError:
            msgs_n = 0
        total = c.execute("SELECT COUNT(*) FROM leads").fetchone()[0]

    peak = max(list(by_stage.values()) + [1])
    bars = "".join(
        f"<tr><td>{_esc(k)}</td><td>{_esc(by_stage.get(k, 0))}</td>"
        f"<td style=\"width:60%\"><div class=\"bar\" style=\"width:{int(100 * by_stage.get(k, 0) / peak)}%\"></div></td></tr>"
        for k in list(by_stage)
    )
    st_rows = "".join(
        f"<tr><td>{_esc(k)}</td><td>{_esc(v)}</td></tr>" for k, v in sorted(by_status.items())
    )
    body = (
        f"<div class=\"grid\"><div class=\"stat\"><b>{total}</b><span>лидов</span></div>"
        f"<div class=\"stat\"><b>{today_n}</b><span>за сегодня</span></div>"
        f"<div class=\"stat\"><b>{msgs_n}</b><span>реплик всего</span></div></div>"
        f"<div class=\"card\"><h3>воронка по шагам</h3><table>{bars}</table></div>"
        f"<div class=\"card\"><h3>статусы</h3><table>{st_rows or '<tr><td>пусто</td></tr>'}</table></div>"
    )
    return page("воронка", body)


@app.get("/export.csv")
def export_csv(_=Depends(auth)):
    with db.conn() as c:
        try:
            rows = [_d(r) for r in c.execute("SELECT * FROM leads ORDER BY id")]
        except sqlite3.OperationalError:
            rows = []
    cols: list[str] = []
    for r in rows:
        for k in r:
            if k not in cols:
                cols.append(k)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols or ["id"], extrasaction="ignore")
    w.writeheader()
    for r in rows:
        w.writerow(r)
    name = f"leads-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M')}.csv"
    return Response(
        buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


def _backup_dir() -> str:
    return getattr(C, "BACKUP_DIR", None) or os.path.join(os.path.dirname(getattr(C, "DB_PATH", ".")), "backup")


def _latest_backup() -> str | None:
    d = _backup_dir()
    if not os.path.isdir(d):
        return None
    files = [os.path.join(d, f) for f in os.listdir(d) if f.endswith(".db")]
    return max(files, key=os.path.getmtime) if files else None


@app.get("/backup")
def backup(_=Depends(auth)):
    try:
        path = db.backup()
    except Exception as e:
        return JSONResponse({"ok": False, "error": f"{type(e).__name__}: {e}"}, status_code=500)
    latest = path if path and os.path.exists(str(path)) else _latest_backup()
    size = os.path.getsize(latest) if latest else 0
    return JSONResponse({
        "ok": bool(latest),
        "file": os.path.basename(latest) if latest else None,
        "bytes": size,
        "url": "/backup/download",
    })


@app.get("/backup/download")
def backup_download(_=Depends(auth)):
    latest = _latest_backup()
    if not latest:
        raise HTTPException(404, "бэкапов нет")
    return FileResponse(latest, filename=os.path.basename(latest), media_type="application/octet-stream")


@app.get("/lead/{lid}", response_class=HTMLResponse)
def lead(lid: int, _=Depends(auth)):
    with db.conn() as c:
        row = c.execute("SELECT * FROM leads WHERE id=?", (lid,)).fetchone()
        if not row:
            raise HTTPException(404, "нет такого лида")
        d = _d(row)
        try:
            msgs = [_d(r) for r in c.execute("SELECT * FROM messages WHERE lead_id=? ORDER BY id", (lid,))]
        except sqlite3.OperationalError:
            msgs = []

    fields = "".join(
        f"<div><span class=\"k\">{_esc(k)}</span>{_esc(v)}</div>"
        for k, v in d.items()
        if k not in ("id",) and v not in (None, "")
    )
    lines = []
    for m in msgs:
        role = (m.get("role") or "").lower()
        cls = "u" if role == "user" else "b"
        who = "клиент" if role == "user" else "бот"
        lines.append(f"<div class=\"{cls}\"><span class=\"meta\">{_esc(who)} · {_esc(_ts(m.get('ts') or m.get('created')))}</span><br>{_esc(m.get('text'))}</div>")
    transcript = "<hr>".join(lines) or "<span class=\"meta\">реплик нет</span>"

    rev = REVIEWS.get(lid)
    rev_html = (
        f"<div class=\"card\"><h3>разбор AI</h3><div class=\"meta\">{_esc(_ts(datetime.fromtimestamp(rev[0], timezone.utc).isoformat()))}</div><pre>{_esc(rev[1])}</pre></div>"
        if rev else ""
    )

    body = (
        f"<p><a class=\"btn alt\" href=\"/\">← к списку</a> "
        f"<a class=\"btn\" href=\"/lead/{lid}/ai\">разобрать через AI</a></p>"
        f"<div class=\"card\"><h3>карточка #{lid}</h3>{fields}</div>"
        f"{rev_html}"
        f"<div class=\"card\"><h3>диалог</h3>{transcript}</div>"
    )
    return page(f"лид #{lid}", body, d.get("status") or "")


async def _ai_review(text: str) -> str:
    key = getattr(C, "VENICE_KEY", "")
    if not key:
        return "VENICE_KEY не задан — разбор недоступен."
    base = getattr(C, "AI_BASE", "https://api.venice.ai/api/v1")
    model = getattr(C, "AI_MODEL", "llama-3.3-70b")
    payload = {
        "model": model,
        "temperature": 0.3,
        "max_tokens": 700,
        "messages": [
            {
                "role": "system",
                "content": (
                    "Ты аналитик продаж водительских прав ЕС. По транскрипту диалога бота-онбордера "
                    "дай короткий разбор на русском, строго по пунктам:\n"
                    "1. Готовность лида (1-10) и почему.\n"
                    "2. Что упустил бот: вопросы без ответа, возражения без отработки.\n"
                    "3. Возражения клиента дословно.\n"
                    "4. Риск потерять лида: низкий/средний/высокий + причина.\n"
                    "5. Конкретный следующий шаг менеджера.\n"
                    "Без воды, максимум 180 слов."
                ),
            },
            {"role": "user", "content": text[-9000:]},
        ],
    }
    async with httpx.AsyncClient(timeout=60) as cl:
        r = await cl.post(
            f"{base}/chat/completions",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json=payload,
        )
        r.raise_for_status()
        data = r.json()
    return (data["choices"][0]["message"]["content"] or "").strip() or "модель вернула пустой ответ"


@app.get("/lead/{lid}/ai")
async def lead_ai(lid: int, _=Depends(auth)):
    with db.conn() as c:
        row = c.execute("SELECT * FROM leads WHERE id=?", (lid,)).fetchone()
        if not row:
            raise HTTPException(404, "нет такого лида")
        try:
            msgs = [_d(r) for r in c.execute("SELECT role, text FROM messages WHERE lead_id=? ORDER BY id", (lid,))]
        except sqlite3.OperationalError:
            msgs = []
    if not msgs:
        REVIEWS[lid] = (time.time(), "Реплик в диалоге нет — разбирать нечего.")
        return RedirectResponse(f"/lead/{lid}", status_code=303)
    text = "\n".join(f"{'Клиент' if (m.get('role') or '') == 'user' else 'Бот'}: {m.get('text') or ''}" for m in msgs)
    try:
        out = await _ai_review(text)
    except httpx.HTTPStatusError as e:
        out = f"Venice ответила {e.response.status_code}: {e.response.text[:300]}"
    except Exception as e:
        out = f"ошибка запроса: {type(e).__name__}: {e}"
    REVIEWS[lid] = (time.time(), out)
    return RedirectResponse(f"/lead/{lid}", status_code=303)
