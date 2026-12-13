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


def set_meta(k, v):
    _write("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, str(v)))


def get_meta(k):
    r = conn().execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
    return r["v"] if r else None

# --- совместимость: базовый API лидов ---

_READY = set()
_FUNNEL = ("country", "basis", "has", "cats", "age", "exp", "target", "geo",
           "phone", "price_sent", "docs", "miss", "fix", "confirm_sent",
           "pay_sent", "human_until", "score")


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
    _ensure("log", "CREATE TABLE IF NOT EXISTS log("
                   "id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER, who TEXT, txt TEXT, ts INTEGER)")
    _write("INSERT INTO log(uid, who, txt, ts) VALUES(?,?,?,?)",
           (uid, who, str(txt or "")[:4000], int(time.time())))


def reset(uid, sim=0):
    cols = _cols()
    clear = [k for k in _FUNNEL if k in cols]
    sets = "stage='country'"
    if clear:
        sets += "," + ",".join(k + "=NULL" for k in clear)
    sets += ",sim=?"
    _write("UPDATE leads SET " + sets + " WHERE uid=?", (sim, uid))


def fresh():
    return [dict(r) for r in conn().execute(
        "SELECT * FROM leads WHERE stage NOT IN ('done','handoff') AND sim=0 "
        "ORDER BY updated DESC LIMIT 50")]


def transcript(uid):
    _ensure("log", "CREATE TABLE IF NOT EXISTS log("
                   "id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER, who TEXT, txt TEXT, ts INTEGER)")
    return [dict(r) for r in conn().execute("SELECT * FROM log WHERE uid=? ORDER BY id", (uid,))]


def stats():
    try:
        return {r[0]: r[1] for r in conn().execute("SELECT stage, COUNT(*) FROM leads GROUP BY stage")}
    except Exception:
        return {}


def touch_stage(uid, stage):
    _ensure("stage_log", "CREATE TABLE IF NOT EXISTS stage_log("
                         "id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER, stage TEXT, ts INTEGER)")
    _write("INSERT OR IGNORE INTO stage_log(uid, stage, ts) VALUES(?,?,?)", (uid, stage, int(time.time())))



def files_add(uid, path, kind):
    _ensure("files", "CREATE TABLE IF NOT EXISTS files("
                     "id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER, path TEXT, kind TEXT, ts INTEGER)")
    _write("INSERT INTO files(uid, path, kind, ts) VALUES(?,?,?,?)", (uid, path, kind, int(time.time())))


def files_of(uid):
    try:
        return [dict(r) for r in conn().execute("SELECT * FROM files WHERE uid=?", (uid,))]
    except Exception:
        return []

# --- база знаний ---

def _ensure_kb():
    _ensure("kb", "CREATE TABLE IF NOT EXISTS kb("
                  "id INTEGER PRIMARY KEY AUTOINCREMENT, q TEXT, a TEXT, keys TEXT, created INTEGER)")


def kb_find(tow):
    _ensure_kb()
    low = (tow or "").lower()
    if not low:
        return None
    for r in conn().execute("SELECT a, keys FROM kb ORDER BY id DESC"):
        for k in (r["keys"] or "").split(","):
            k = k.strip().lower()
            if k and k in low:
                return r["a"]
    return None


def kb_all():
    _ensure_kb()
    return [dict(r) for r in conn().execute("SELECT * FROM kb ORDER BY id DESC")]


def kb_add(q, a, keys):
    _ensure_kb()
    _write("INSERT INTO kb(q, a, keys, created) VALUES(?,?,?,?)", (q, a, keys, int(time.time())))


def kb_count():
    _ensure_kb()
    try:
        return conn().execute("SELECT COUNT(*) FROM kb").fetchone()[0]
    except Exception:
        return 0


def kb_del(i):
    _ensure_kb()
    _write("DELETE FROM kb WHERE id=?", (i,))
