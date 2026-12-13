"""db.py — SQLite: WAL, ретраи, бэкапы, база знаний."""
import os
import sqlite3
import time

import config as C

_conn = None
_READY = set()

FUNNEL = ("country", "basis", "has", "lic", "cats", "age", "exp", "target", "geo",
          "phone", "price_sent", "docs", "miss", "fix", "confirm_sent", "pay_sent",
          "human_until", "score")

# числовые счётчики: при сбросе обнуляются, а не в NULL
ZERO = {"price_sent", "docs", "miss", "fix", "confirm_sent", "pay_sent", "human_until", "score"}


def conn():
    global _conn
    if _conn is None:
        os.makedirs(os.path.dirname(C.DB_PATH) or ".", exist_ok=True)
        _conn = sqlite3.connect(C.DB_PATH, check_same_thread=False, timeout=15)
        _conn.row_factory = sqlite3.Row
        _conn.execute("PRAGMA journal_mode=WAL")
        _conn.execute("PRAGMA busy_timeout=15000")
        _conn.execute("PRAGMA synchronous=NORMAL")
    return _conn


def _write(sql, args=()):
    last = None
    for i in range(3):
        try:
            c = conn()
            c.execute("PRAGMA busy_timeout=15000")
            c.execute(sql, args)
            c.commit()
            return
        except sqlite3.OperationalError as e:
            last = e
            if "locked" not in str(e).lower() or i == 2:
                raise
            time.sleep(0.5 * (i + 1))
    if last:
        raise last


def _ensure(table, ddl):
    if table in _READY:
        return
    conn().execute(ddl)
    _READY.add(table)


def _cols():
    try:
        return {r[1] for r in conn().execute("PRAGMA table_info(leads)")}
    except Exception:
        return set()


def init():
    c = conn()
    c.execute("""CREATE TABLE IF NOT EXISTS leads(
        uid INTEGER PRIMARY KEY, uname TEXT, name TEXT, stage TEXT DEFAULT 'country',
        country TEXT, basis TEXT, has INTEGER, cats TEXT, age INTEGER, exp INTEGER,
        target TEXT, geo TEXT, phone TEXT, price_sent INTEGER DEFAULT 0,
        docs INTEGER DEFAULT 0, miss INTEGER DEFAULT 0, fix INTEGER DEFAULT 0,
        sim INTEGER DEFAULT 0, status TEXT DEFAULT 'bot', human_until INTEGER DEFAULT 0,
        score INTEGER DEFAULT 0, created INTEGER, updated INTEGER)""")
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
    c.execute("CREATE INDEX IF NOT EXISTS idx_log_uid ON log(uid)")
    c.commit()


def migrate():
    cols = _cols()
    for k, t in (("phone", "TEXT"), ("status", "TEXT DEFAULT 'bot'"), ("score", "INTEGER DEFAULT 0"),
                 ("human_until", "INTEGER DEFAULT 0"), ("confirm_sent", "INTEGER DEFAULT 0"),
                 ("pay_sent", "INTEGER DEFAULT 0"), ("taken_by", "TEXT"), ("lic", "TEXT")):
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
        c.execute("INSERT INTO leads(uid, created, updated) VALUES(?,?,?)", (uid, now, now))
        c.commit()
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


def kb_find(tow):
    low = (tow or "").lower()
    if not low:
        return None
    for r in conn().execute("SELECT a, keys FROM kb ORDER BY id DESC LIMIT 300"):
        for k in (r["keys"] or "").split(","):
            k = k.strip().lower()
            if k and k in low:
                return r["a"]
    return None


def kb_all(limit=200):
    return [dict(r) for r in conn().execute("SELECT * FROM kb ORDER BY id DESC LIMIT ?", (limit,))]


def kb_add(q, a, keys):
    _write("INSERT INTO kb(q, a, keys, created) VALUES(?,?,?,?)", (q, a, keys, int(time.time())))


def kb_count():
    return conn().execute("SELECT COUNT(*) FROM kb").fetchone()[0]


def kb_del(i):
    _write("DELETE FROM kb WHERE id=?", (i,))


def backup():
    import datetime
    import glob
    os.makedirs(C.BACKUP_DIR, exist_ok=True)
    conn().execute("PRAGMA wal_checkpoint(TRUNCATE)")
    name = os.path.join(C.BACKUP_DIR, "bot-" + datetime.datetime.now().strftime("%Y%m%d-%H%M") + ".db")
    dst = sqlite3.connect(name)
    conn().backup(dst)
    dst.close()
    for f in sorted(glob.glob(os.path.join(C.BACKUP_DIR, "bot-*.db")))[:-14]:
        os.remove(f)
    return name
