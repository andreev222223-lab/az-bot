"""db.py — SQLite: WAL, ретраи, бэкапы, база знаний (этап 2А: архив, история, версия)."""
import os
import sqlite3
import threading
import time

import config as C

_local = threading.local()
_READY = set()
_READY_LOCK = threading.Lock()

FUNNEL = ("country", "basis", "has", "lic", "cats", "age", "exp", "target", "geo",
          "phone", "price_sent", "docs", "miss", "fix", "confirm_sent", "pay_sent",
          "human_until", "score", "warn21_sent")

# числовые счётчики: при сбросе обнуляются, а не в NULL
ZERO = {"price_sent", "docs", "miss", "fix", "confirm_sent", "pay_sent", "human_until",
        "score", "warn21_sent"}

# новые колонки kb: только ADD COLUMN, повторный запуск безопасен
KB_COLS = (("kind", "TEXT DEFAULT 'answer'"), ("key", "TEXT"), ("verbatim", "INTEGER DEFAULT 0"),
           ("archived", "INTEGER DEFAULT 0"), ("updated_at", "INTEGER"))

# записи этих типов нельзя архивировать и удалять (тексты шагов воронки)
PROTECTED_KINDS = {"flow"}


def conn():
    """Соединение на поток: бот, uvicorn, threadpool и to_thread не мешают друг другу."""
    c = getattr(_local, "conn", None)
    if c is not None:
        return c
    os.makedirs(os.path.dirname(C.DB_PATH) or ".", exist_ok=True)
    c = sqlite3.connect(C.DB_PATH, check_same_thread=False, timeout=5,
                        isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA busy_timeout=5000")   # до WAL: переключение режима подождёт блокировку
    try:
        c.execute("PRAGMA journal_mode=WAL")
    except sqlite3.OperationalError:
        pass          # режим уже включён другим процессом и записан в файл
    c.execute("PRAGMA synchronous=NORMAL")
    _local.conn = c
    return c


def _retry(c, e, i):
    """Общая часть ретраев: True — пробуем ещё раз."""
    msg = str(e).lower()
    again = ("locked" in msg or "busy" in msg or "within a transaction" in msg
             or "cannot start" in msg)
    try:
        c.rollback()
    except Exception:
        pass
    return again and i < 2


def exec_write(sql, args=(), many=False):
    """Запись в транзакции BEGIN IMMEDIATE: блокировка берётся сразу, ожидание вместо падения."""
    last = None
    for i in range(3):
        c = conn()
        try:
            c.execute("BEGIN IMMEDIATE")
            try:
                if many:
                    c.executemany(sql, args)
                else:
                    c.execute(sql, args)
                c.commit()
                return
            except Exception:
                c.rollback()
                raise
        except sqlite3.OperationalError as e:
            last = e
            if not _retry(c, e, i):
                raise
            time.sleep(0.5 * (i + 1))
    if last:
        raise last


def _txn(fn):
    """Транзакция для правок kb: история, изменение и счётчик версии — либо всё, либо ничего.
    fn(c) возвращает число изменённых записей; версия растёт, только если что-то изменилось."""
    last = None
    for i in range(3):
        c = conn()
        try:
            c.execute("BEGIN IMMEDIATE")
            try:
                n = fn(c) or 0
                if n:
                    _kb_bump(c)
                c.commit()
                return n
            except Exception:
                c.rollback()
                raise
        except sqlite3.OperationalError as e:
            last = e
            if not _retry(c, e, i):
                raise
            time.sleep(0.5 * (i + 1))
    if last:
        raise last


def _write(sql, args=()):
    exec_write(sql, args)


def _ensure(table, ddl):
    with _READY_LOCK:
        if table in _READY:
            return
        conn().execute(ddl)
        _READY.add(table)


def _cols():
    try:
        return {r[1] for r in conn().execute("PRAGMA table_info(leads)")}
    except Exception:
        return set()


def _kb_cols():
    try:
        return {r[1] for r in conn().execute("PRAGMA table_info(kb)")}
    except Exception:
        return set()


def _kb_migrate():
    """Колонки этапа 2А. Вызывается и из init(), и из migrate(): кто бы ни стартовал первым —
    бот или админка — к моменту первого запроса колонка archived уже есть."""
    kb = _kb_cols()
    for k, t in KB_COLS:
        if k not in kb:
            try:
                conn().execute("ALTER TABLE kb ADD COLUMN " + k + " " + t)
            except sqlite3.OperationalError:
                pass      # колонку только что добавил другой процесс
    kb = _kb_cols()
    if "kind" in kb:
        conn().execute("UPDATE kb SET kind='answer' WHERE kind IS NULL OR kind=''")
    if "verbatim" in kb:
        conn().execute("UPDATE kb SET verbatim=0 WHERE verbatim IS NULL")
    if "archived" in kb:
        conn().execute("UPDATE kb SET archived=0 WHERE archived IS NULL")


def init():
    c = conn()
    c.execute("""CREATE TABLE IF NOT EXISTS leads(
        uid INTEGER PRIMARY KEY, uname TEXT, name TEXT, stage TEXT DEFAULT 'country',
        country TEXT, basis TEXT, has INTEGER, cats TEXT, age INTEGER, exp INTEGER,
        target TEXT, geo TEXT, phone TEXT, price_sent INTEGER DEFAULT 0,
        docs INTEGER DEFAULT 0, miss INTEGER DEFAULT 0, fix INTEGER DEFAULT 0,
        sim INTEGER DEFAULT 0, status TEXT DEFAULT 'bot', human_until INTEGER DEFAULT 0,
        score INTEGER DEFAULT 0, warn21_sent INTEGER DEFAULT 0,
        created INTEGER, updated INTEGER)""")
    c.execute("""CREATE TABLE IF NOT EXISTS log(
        id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER, who TEXT, txt TEXT, ts INTEGER)""")
    c.execute("CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT)")
    c.execute("""CREATE TABLE IF NOT EXISTS files(
        id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER, path TEXT, kind TEXT, ts INTEGER)""")
    c.execute("""CREATE TABLE IF NOT EXISTS stage_log(
        id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER, stage TEXT, ts INTEGER,
        UNIQUE(uid, stage))""")
    c.execute("""CREATE TABLE IF NOT EXISTS kb(
        id INTEGER PRIMARY KEY AUTOINCREMENT, q TEXT, a TEXT, keys TEXT, created INTEGER)""")
    c.execute("""CREATE TABLE IF NOT EXISTS kb_versions(
        id INTEGER PRIMARY KEY AUTOINCREMENT, kb_id INTEGER, q TEXT, a TEXT, keys TEXT,
        kind TEXT, key TEXT, verbatim INTEGER, archived INTEGER, ts INTEGER, action TEXT)""")
    c.execute("CREATE INDEX IF NOT EXISTS idx_log_uid ON log(uid)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_kbv ON kb_versions(kb_id)")
    c.execute("""CREATE TABLE IF NOT EXISTS prices(
        key TEXT PRIMARY KEY, title TEXT, amount INTEGER, currency TEXT, updated_at INTEGER)""")
    c.execute("""CREATE TABLE IF NOT EXISTS prices_versions(
        id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT, title TEXT, amount INTEGER, currency TEXT,
        ts INTEGER, action TEXT)""")
    c.execute("CREATE INDEX IF NOT EXISTS idx_pv ON prices_versions(key)")
    _kb_migrate()
    _prices_seed()
    c.commit()


def migrate():
    cols = _cols()
    for k, t in (("phone", "TEXT"), ("status", "TEXT DEFAULT 'bot'"), ("score", "INTEGER DEFAULT 0"),
                 ("human_until", "INTEGER DEFAULT 0"), ("confirm_sent", "INTEGER DEFAULT 0"),
                 ("pay_sent", "INTEGER DEFAULT 0"), ("taken_by", "TEXT"), ("lic", "TEXT"),
                 ("warn21_sent", "INTEGER DEFAULT 0")):
        if k not in cols:
            try:
                conn().execute("ALTER TABLE leads ADD COLUMN " + k + " " + t)
            except sqlite3.OperationalError:
                pass
    cols = _cols()
    for k in ZERO:
        if k in cols:
            conn().execute("UPDATE leads SET " + k + "=0 WHERE " + k + " IS NULL")
    conn().execute("UPDATE leads SET human_until=? "
                   "WHERE status='human' AND (human_until IS NULL OR human_until=0)",
                   (int(time.time()) + 24 * 3600,))
    _kb_migrate()
    _prices_seed()
    conn().commit()


def integrity():
    try:
        r = conn().execute("PRAGMA integrity_check").fetchone()
        return (r[0] if r else "") or "unknown"
    except Exception as e:
        return "%s: %s" % (type(e).__name__, e)


def get(uid):
    c = conn()
    r = c.execute("SELECT * FROM leads WHERE uid=?", (uid,)).fetchone()
    if r is None:
        now = int(time.time())
        c.execute("INSERT OR IGNORE INTO leads(uid, created, updated) VALUES(?,?,?)", (uid, now, now))
        r = c.execute("SELECT * FROM leads WHERE uid=?", (uid,)).fetchone()
    return dict(r)


def save(l):
    cols = _cols()
    l["updated"] = int(time.time())
    keys = [k for k in l if k != "uid" and k in cols]
    if not keys:
        return
    _write("UPDATE leads SET " + ",".join(k + "=?" for k in keys) + " WHERE uid=?",
           tuple([l[k] for k in keys] + [l["uid"]]))


def log(uid, who, txt):
    _write("INSERT INTO log(uid, who, txt, ts) VALUES(?,?,?,?)",
           (uid, who, str(txt or "")[:4000], int(time.time())))


def reset(uid, sim=0):
    cols = _cols()
    clear = [k for k in FUNNEL if k in cols]
    sets = "stage='country'"
    if "status" in cols:
        sets += ",status='bot'"
    if clear:
        sets += "," + ",".join(k + ("=0" if k in ZERO else "=NULL") for k in clear)
    sets += ",sim=?"
    _write("UPDATE leads SET " + sets + " WHERE uid=?", (sim, uid))


def fresh():
    return [dict(r) for r in conn().execute(
        "SELECT * FROM leads WHERE stage NOT IN ('done','handoff') AND sim=0 "
        "ORDER BY updated DESC LIMIT 50")]


def transcript(uid):
    return [dict(r) for r in conn().execute("SELECT * FROM log WHERE uid=? ORDER BY id", (uid,))]


def stats():
    try:
        return {r[0]: r[1] for r in conn().execute("SELECT stage, COUNT(*) FROM leads GROUP BY stage")}
    except Exception:
        return {}


def touch_stage(uid, stage):
    _write("INSERT OR IGNORE INTO stage_log(uid, stage, ts) VALUES(?,?,?)",
           (uid, stage, int(time.time())))


def files_add(uid, path, kind):
    _write("INSERT INTO files(uid, path, kind, ts) VALUES(?,?,?,?)",
           (uid, path, kind, int(time.time())))


def files_of(uid):
    return [dict(r) for r in conn().execute("SELECT * FROM files WHERE uid=? ORDER BY id", (uid,))]


def rescore(l):
    if "score" not in _cols():
        return
    s = 0
    if l.get("country"):
        s += 10
    if l.get("basis"):
        s += 15
    if l.get("has") is not None:
        s += 10
    if l.get("cats"):
        s += 15
    if l.get("age"):
        s += 10
    if l.get("phone"):
        s += 25
    _write("UPDATE leads SET score=? WHERE uid=?", (s, l["uid"]))


def set_meta(k, v):
    _write("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, str(v)))


def get_meta(k):
    r = conn().execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
    return r["v"] if r else None


# ---------------------------------------------------------------- база знаний

def _ids(ids):
    out = []
    for x in ids:
        try:
            out.append(int(x))
        except (TypeError, ValueError):
            continue
    return out


def _kb_row(c, i):
    r = c.execute("SELECT * FROM kb WHERE id=?", (i,)).fetchone()
    return dict(r) if r else None


def _protected(row):
    return (row.get("kind") or "answer") in PROTECTED_KINDS


def _kb_bump(c):
    r = c.execute("SELECT v FROM meta WHERE k='kb_version'").fetchone()
    try:
        n = int(r["v"]) if r else 0
    except (TypeError, ValueError):
        n = 0
    c.execute("INSERT INTO meta(k,v) VALUES('kb_version',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
              (str(n + 1),))


def _snap(c, row, action):
    c.execute("INSERT INTO kb_versions(kb_id,q,a,keys,kind,key,verbatim,archived,ts,action) "
              "VALUES(?,?,?,?,?,?,?,?,?,?)",
              (row["id"], row["q"], row["a"], row["keys"], row.get("kind"), row.get("key"),
               row.get("verbatim") or 0, row.get("archived") or 0, int(time.time()), action))


def kb_find(tow):
    low = (tow or "").lower()
    if not low:
        return None
    for r in conn().execute("SELECT a, keys FROM kb WHERE archived=0 ORDER BY id DESC LIMIT 300"):
        for k in (r["keys"] or "").split(","):
            k = k.strip().lower()
            if k and k in low:
                return r["a"]
    return None


def kb_all(limit=200, archived=0):
    """archived=0 — активные, 1 — архив, None — всё."""
    if archived is None:
        sql, args = "SELECT * FROM kb ORDER BY id DESC LIMIT ?", (limit,)
    else:
        sql, args = "SELECT * FROM kb WHERE archived=? ORDER BY id DESC LIMIT ?", (1 if archived else 0, limit)
    return [dict(r) for r in conn().execute(sql, args)]


def kb_by_ids(ids):
    clean = _ids(ids)
    if not clean:
        return []
    return [dict(r) for r in conn().execute(
        "SELECT * FROM kb WHERE id IN (%s)" % ",".join("?" * len(clean)), tuple(clean))]


def kb_add(q, a, keys, kind="answer", key=None, verbatim=0):
    now = int(time.time())

    def work(c):
        c.execute("INSERT INTO kb(q,a,keys,kind,key,verbatim,archived,created,updated_at) "
                  "VALUES(?,?,?,?,?,?,0,?,?)", (q, a, keys, kind, key, int(verbatim), now, now))
        return 1
    _txn(work)


def kb_count(archived=0):
    if archived is None:
        return conn().execute("SELECT COUNT(*) FROM kb").fetchone()[0]
    return conn().execute("SELECT COUNT(*) FROM kb WHERE archived=?", (1 if archived else 0,)).fetchone()[0]


def kb_update(i, q, a, keys, action="edit"):
    def work(c):
        row = _kb_row(c, i)
        if not row:
            return 0
        if (row["q"], row["a"], row["keys"]) == (q, a, keys):
            return 0          # ничего не поменялось — ни версии, ни записи в истории
        _snap(c, row, action)
        c.execute("UPDATE kb SET q=?, a=?, keys=?, updated_at=? WHERE id=?",
                  (q, a, keys, int(time.time()), i))
        return 1
    return _txn(work)


def kb_set_archived(ids, flag, action):
    """Возвращает число реально изменённых записей. Тексты воронки (flow) пропускаются."""
    clean = _ids(ids)
    want = 1 if flag else 0

    def work(c):
        n = 0
        for i in clean:
            row = _kb_row(c, i)
            if not row or (row.get("archived") or 0) == want:
                continue
            if want and _protected(row):
                continue
            _snap(c, row, action)
            c.execute("UPDATE kb SET archived=?, updated_at=? WHERE id=?",
                      (want, int(time.time()), i))
            n += 1
        return n
    return _txn(work)


def kb_archive(ids):
    return kb_set_archived(ids, 1, "archive")


def kb_restore(ids):
    return kb_set_archived(ids, 0, "restore")


def kb_delete_hard(ids):
    """Удаление навсегда: только из архива и никогда для текстов воронки."""
    clean = _ids(ids)

    def work(c):
        n = 0
        for i in clean:
            row = _kb_row(c, i)
            if not row or _protected(row) or not row.get("archived"):
                continue
            _snap(c, row, "delete")
            c.execute("DELETE FROM kb WHERE id=?", (i,))
            n += 1
        return n
    return _txn(work)


def kb_del(i):
    """Старое имя для «Удалить» в админке: теперь переносит в архив, а не стирает."""
    return kb_archive([i])


def kb_del_many(ids):
    """Массовое «Удалить»: тоже в архив."""
    return kb_archive(ids)


def kb_versions(kb_id):
    return [dict(r) for r in conn().execute(
        "SELECT * FROM kb_versions WHERE kb_id=? ORDER BY id DESC LIMIT 100", (kb_id,))]


def kb_version(vid):
    r = conn().execute("SELECT * FROM kb_versions WHERE id=?", (vid,)).fetchone()
    return dict(r) if r else None


def kb_revert(vid):
    v = kb_version(vid)
    if not v:
        return False

    def work(c):
        row = _kb_row(c, v["kb_id"])
        if not row:
            return 0
        _snap(c, row, "revert")
        # возвращаем только содержимое; архив/активность и тип записи (flow) не трогаем:
        # для этого есть «В архив»/«Восстановить», а откат текста не должен прятать запись от бота
        c.execute("UPDATE kb SET q=?, a=?, keys=?, verbatim=?, updated_at=? WHERE id=?",
                  (v["q"], v["a"], v["keys"], v.get("verbatim") or 0, int(time.time()), v["kb_id"]))
        return 1
    return bool(_txn(work))


def kb_version_no():
    r = conn().execute("SELECT v FROM meta WHERE k='kb_version'").fetchone()
    try:
        return int(r["v"]) if r else 0
    except (TypeError, ValueError):
        return 0


def kb_replace_text(find, repl, where, ids=None):
    """Массовая замена подстроки одной транзакцией. Возвращает число изменённых записей.
    Записи читаются внутри транзакции, чтобы не затереть чужую правку, сделанную секундой раньше."""
    where = [w for w in (where or []) if w in ("q", "a", "keys")]
    if not find or not where:
        return 0
    keep = {x for x in _ids(ids)} if ids else None

    def work(c):
        n = 0
        for r in [dict(x) for x in c.execute("SELECT * FROM kb")]:
            if keep is not None and r["id"] not in keep:
                continue
            if keep is None and r.get("archived"):
                continue          # «заменить во всей базе» = только активные записи, архив не трогаем
            new = {k: str(r.get(k) or "") for k in ("q", "a", "keys")}
            for k in where:
                new[k] = new[k].replace(find, repl)
            if not new["q"].strip() or not new["a"].strip():
                continue
            if any(new[k] != str(r.get(k) or "") for k in where):
                _snap(c, r, "replace")
                c.execute("UPDATE kb SET q=?, a=?, keys=?, updated_at=? WHERE id=?",
                          (new["q"], new["a"], new["keys"], int(time.time()), r["id"]))
                n += 1
        return n
    return _txn(work)


# ---------------------------------------------------------------- цены (этап 2Б)
# Одна цена — одна строка. Любая смена: снимок в prices_versions + kb_version+1 в той же транзакции.
# Бот в 2Б на них ещё не переключён (это 2Г): здесь только хранение, история и price_text().

CURRENCIES = {"EUR": "€", "UAH": "грн", "USD": "$"}
PRICE_MAX = 1_000_000

# пустой по смыслу ключ: цену называет менеджер, в таблице ему нечего хранить
PRICE_VIRTUAL = {"price_other"}

# начальные значения. INSERT OR IGNORE: на существующей базе уже правленые цены не затираются.
PRICE_SEED = (
    ("price_de", "Германия", 2650, "EUR"),
    ("price_be", "Бельгия", 2350, "EUR"),
    ("price_nl", "Нидерланды", 2450, "EUR"),
    ("price_pl_min", "Польша, от", 1800, "EUR"),
    ("price_pl_max", "Польша, до", 2200, "EUR"),
    ("price_lt", "Литва", 1600, "EUR"),
    ("price_ro", "Румыния", 1400, "EUR"),
    ("price_md", "Молдова", 1200, "EUR"),
    ("price_ua", "Украина", 900, "EUR"),
    ("price_by", "Беларусь", 1100, "EUR"),
    ("price_kz", "Казахстан", 1300, "EUR"),
    ("price_ru", "Россия", 1500, "EUR"),
    ("price_cap", "Надбавка", 200, "EUR"),
    ("price_prof", "Профессиональные права", 3500, "EUR"),
)


def _prices_seed():
    """Создаёт таблицы цен и добивает отсутствующие ключи. Повторный вызов ничего не ломает."""
    c = conn()
    c.execute("""CREATE TABLE IF NOT EXISTS prices(
        key TEXT PRIMARY KEY, title TEXT, amount INTEGER, currency TEXT, updated_at INTEGER)""")
    c.execute("""CREATE TABLE IF NOT EXISTS prices_versions(
        id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT, title TEXT, amount INTEGER, currency TEXT,
        ts INTEGER, action TEXT)""")
    c.execute("CREATE INDEX IF NOT EXISTS idx_pv ON prices_versions(key)")
    now = int(time.time())
    for k, t, a, cur in PRICE_SEED:
        try:
            c.execute("INSERT OR IGNORE INTO prices(key,title,amount,currency,updated_at) "
                      "VALUES(?,?,?,?,?)", (k, t, a, cur, now))
        except sqlite3.OperationalError:
            pass          # параллельный старт уже вставил строку


class PriceError(ValueError):
    pass


def price_clean(key, title, amount, currency):
    """Проверка ввода. Сервер не верит форме: 0, пусто, минус и мусор не пройдут."""
    key = (key or "").strip().lower()
    if not key or len(key) > 40 or not all(ch.isalnum() and ch.isascii() or ch == "_" for ch in key):
        raise PriceError("ключ: латиница, цифры и _ (например price_b)")
    title = (title or "").strip()[:120] or key
    try:
        amount = int(str(amount).replace(" ", "").replace("\u00a0", ""))
    except (TypeError, ValueError):
        raise PriceError("цена должна быть целым числом")
    if amount <= 0 or amount > PRICE_MAX:
        raise PriceError("цена должна быть больше 0 и меньше %d" % PRICE_MAX)
    currency = (currency or "").strip().upper()
    if currency not in CURRENCIES:
        raise PriceError("валюта: " + ", ".join(CURRENCIES))
    return key, title, amount, currency


def price_all():
    return [dict(r) for r in conn().execute("SELECT * FROM prices ORDER BY key")]


def price_get(key):
    r = conn().execute("SELECT * FROM prices WHERE key=?", (key,)).fetchone()
    return dict(r) if r else None


def _price_snap(c, row, action):
    c.execute("INSERT INTO prices_versions(key,title,amount,currency,ts,action) VALUES(?,?,?,?,?,?)",
              (row["key"], row["title"], row["amount"], row["currency"], int(time.time()), action))


def price_add(key, title, amount, currency):
    key, title, amount, currency = price_clean(key, title, amount, currency)

    def work(c):
        if c.execute("SELECT 1 FROM prices WHERE key=?", (key,)).fetchone():
            raise PriceError("цена с ключом %s уже есть" % key)
        c.execute("INSERT INTO prices(key,title,amount,currency,updated_at) VALUES(?,?,?,?,?)",
                  (key, title, amount, currency, int(time.time())))
        return 1
    return _txn(work)


def price_set(key, title, amount, currency, action="edit"):
    """Меняет существующую цену. Возвращает 1, если что-то поменялось, иначе 0."""
    key, title, amount, currency = price_clean(key, title, amount, currency)

    def work(c):
        r = c.execute("SELECT * FROM prices WHERE key=?", (key,)).fetchone()
        if not r:
            raise PriceError("нет цены %s" % key)
        row = dict(r)
        if (row["title"], row["amount"], row["currency"]) == (title, amount, currency):
            return 0          # значение то же — ни версии, ни записи в истории
        _price_snap(c, row, action)
        c.execute("UPDATE prices SET title=?, amount=?, currency=?, updated_at=? WHERE key=?",
                  (title, amount, currency, int(time.time()), key))
        return 1
    return _txn(work)


def price_versions(key):
    return [dict(r) for r in conn().execute(
        "SELECT * FROM prices_versions WHERE key=? ORDER BY id DESC LIMIT 100", (key,))]


def price_version(vid):
    r = conn().execute("SELECT * FROM prices_versions WHERE id=?", (vid,)).fetchone()
    return dict(r) if r else None


def price_revert(vid):
    v = price_version(vid)
    if not v:
        return 0
    return price_set(v["key"], v["title"], v["amount"], v["currency"], action="revert")


def price_fmt(amount, currency):
    """2650, EUR -> «2650 €». Ровно как печатает бот: без разрядов и без неразрывных пробелов."""
    n = int(amount)
    if currency == "USD":
        return "$%d" % n
    return "%d %s" % (n, CURRENCIES.get(currency, currency))


def price_text(key):
    """Готовая строка для подстановки {price_…}.
    Пустая строка — ключ не задан или цену называет менеджер (price_other)."""
    if not key or key in PRICE_VIRTUAL:
        return ""
    r = price_get(key)
    return price_fmt(r["amount"], r["currency"]) if r else ""


def backup():
    import datetime
    import glob
    os.makedirs(C.BACKUP_DIR, exist_ok=True)
    c = conn()
    try:
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except Exception:
        c.execute("PRAGMA wal_checkpoint(PASSIVE)")
    name = os.path.join(C.BACKUP_DIR, "bot-" + datetime.datetime.now().strftime("%Y%m%d-%H%M") + ".db")
    dst = sqlite3.connect(name)
    c.backup(dst)
    dst.close()
    for f in sorted(glob.glob(os.path.join(C.BACKUP_DIR, "bot-*.db")))[:-14]:
        os.remove(f)
    return name
