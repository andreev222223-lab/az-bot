import os, sqlite3, time

import config as C

_conn = None

def conn():
    global _conn
    if _conn is None:
        os.makedirs(os.path.dirname(C.DB_PATH) or ".", exist_ok=True)
        _conn = sqlite3.connect(C.DB_PATH, check_same_thread=False, timeout=15)
        _conn.row_factory = sqlite3.Row
        _conn.execute("PRAGMA busy_timeout=15000")
        _conn.execute("PRAGMA journal_mode=WAL")
        _conn.execute("PRAGMA synchronous=NORMAL")
        _conn.execute("PRAGMA wal_autocheckpoint=1000")
    return _conn

def _write(sql, args=()):
    for i in range(3):
        try:
            c = conn()
            c.execute(sql, args)
            c.commit()
            return
        except sqlite3.OperationalError as e:
            if "locked" not in str(e).lower() or i == 2:
                raise
            time.sleep(0.5 * (i + 1))

def init():
    c = conn()
    c.execute("""CREATE TABLE IF NOT EXISTS leads(
        uid INTEGER PRIMARY KEY, uname TEXT, name TEXT, stage TEXT DEFAULT 'country',
        country TEXT, basis TEXT, has INTEGER, cats TEXT, age INTEGER, exp INTEGER,
        target TEXT, geo TEXT, price_sent INTEGER DEFAULT 0, docs INTEGER DEFAULT 0,
        miss INTEGER DEFAULT 0, fix INTEGER DEFAULT 0, sim INTEGER DEFAULT 0,
        created INTEGER, updated INTEGER)""")
    c.execute("""CREATE TABLE IF NOT EXISTS log(
        id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER, who TEXT, txt TEXT, ts INTEGER)""")
    c.commit()

def migrate():
    c = conn()
    cols = {r["name"] for r in c.execute("PRAGMA table_info(leads)")}
    add = {"phone": "TEXT", "status": "TEXT DEFAULT 'bot'", "taken_by": "TEXT",
           "target": "TEXT", "geo": "TEXT", "cats": "TEXT", "basis": "TEXT",
           "country": "TEXT", "has": "INTEGER", "age": "INTEGER", "exp": "INTEGER",
           "ai_summary": "TEXT", "ai_tier": "TEXT", "ai_flags": "TEXT",
           "score": "INTEGER DEFAULT 0", "human_until": "INTEGER DEFAULT 0"}
    for k, v in add.items():
        if k not in cols:
            c.execute("ALTER TABLE leads ADD COLUMN " + k + " " + v)
    c.execute("""CREATE TABLE IF NOT EXISTS files(
        id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER, path TEXT, kind TEXT, ts INTEGER)""")
    c.execute("CREATE TABLE IF NOT EXISTS kb(id INTEGER PRIMARY KEY AUTOINCREMENT, q TEXT, a TEXT, keys TEXT, active INTEGER DEFAULT 1, created INTEGER)")
    c.execute("CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS stage_log(uid INTEGER, stage TEXT, ts INTEGER, UNIQUE(uid,stage))")
    c.commit()

def get(uid):
    c = conn()
    r = c.execute("SELECT * FROM leads WHERE uid=?", (uid,)).fetchone()
    if r is None:
        now = int(time.time())
        _write("INSERT INTO leads(uid,created,updated) VALUES(?,?,?)", (uid, now, now))
        r = c.execute("SELECT * FROM leads WHERE uid=?", (uid,)).fetchone()
    return dict(r)

def save(l):
    l["updated"] = int(time.time())
    keys = [k for k in l if k != "uid"]
    _write("UPDATE leads SET " + ",".join(k + "=?" for k in keys) + " WHERE uid=?",
           [l[k] for k in keys] + [l["uid"]])

# --- служебное: проверка целостности и метаданные ---

def integrity():
    try:
        r = conn().execute("PRAGMA integrity_check").fetchone()
        return (r[0] if r else "") or "unknown"
    except Exception as e:
        return "%s: %s" % (type(e).__name__, e)


def set_meta(k, v):
    _write("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, str(v)))


def get_meta(k):
    r = conn().execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
    return r["v"] if r else None
