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

def log(uid, who, txt):
    _write("INSERT INTO log(uid,who,txt,ts) VALUES(?,?,?,?)", (uid, who, txt, int(time.time())))

def reset(uid, sim=0):
    _write("""UPDATE leads SET stage='country', country=NULL, basis=NULL, has=NULL, cats=NULL,
              age=NULL, exp=NULL, target=NULL, geo=NULL, phone=NULL, price_sent=0, docs=0,
              miss=0, fix=0, sim=? WHERE uid=?""", (sim, uid))

def fresh():
    return [dict(r) for r in conn().execute(
        "SELECT * FROM leads WHERE stage NOT IN ('done','handoff') AND sim=0 "
        "AND status!='archived' ORDER BY updated DESC LIMIT 50")]

def transcript(uid):
    return [dict(r) for r in conn().execute("SELECT * FROM log WHERE uid=? ORDER BY ts", (uid,))]

def backup():
    import datetime, glob
    d = os.path.join(os.path.dirname(C.DB_PATH) or ".", "backups")
    os.makedirs(d, exist_ok=True)
    conn().execute("PRAGMA wal_checkpoint(TRUNCATE)")
    name = os.path.join(d, "bot-" + datetime.datetime.now().strftime("%Y%m%d-%H%M") + ".db")
    dst = sqlite3.connect(name)
    conn().backup(dst)
    dst.close()
    for f in sorted(glob.glob(os.path.join(d, "bot-*.db")))[:-14]:
        os.remove(f)
    return name

def integrity():
    return conn().execute("PRAGMA integrity_check").fetchone()[0]

def files_add(uid, path, kind):
    _write("INSERT INTO files(uid,path,kind,ts) VALUES(?,?,?,?)", (uid, path, kind, int(time.time())))

def files_of(uid):
    return [dict(r) for r in conn().execute("SELECT * FROM files WHERE uid=?", (uid,))]

def kb_find(text):
    low = text.lower()
    for r in conn().execute("SELECT * FROM kb WHERE active=1"):
        for k in (r["keys"] or "").split(","):
            k = k.strip().lower()
            if k and k in low:
                return r["a"]
    return None

def kb_all():
    return [dict(r) for r in conn().execute("SELECT * FROM kb ORDER BY id DESC")]

def kb_add(q, a, keys):
    _write("INSERT INTO kb(q,a,keys,created) VALUES(?,?,?,?)", (q, a, keys, int(time.time())))

def set_meta(k, v):
    _write("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, str(v)))

def get_meta(k):
    r = conn().execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
    return r["v"] if r else None

def touch_stage(uid, stage):
    _write("INSERT OR IGNORE INTO stage_log(uid,stage,ts) VALUES(?,?,?)", (uid, stage, int(time.time())))

def stats():
    return {r["stage"]: r["c"] for r in conn().execute("SELECT stage, COUNT(*) c FROM stage_log GROUP BY stage")}

def total_leads():
    return conn().execute("SELECT COUNT(*) c FROM leads WHERE sim=0").fetchone()["c"]

def by_tier(tier=None, status=None, q=None):
    sql = "SELECT * FROM leads WHERE 1=1"
    args = []
    if status:
        sql += " AND status=?"
        args.append(status)
    else:
        sql += " AND status!='archived'"
    if q:
        sql += " AND (phone LIKE ? OR name LIKE ? OR uname LIKE ?)"
        args += ["%" + q + "%"] * 3
    rows = [dict(r) for r in conn().execute(sql + " ORDER BY score DESC, updated DESC LIMIT 200", args)]
    if tier == "hot":
        return [r for r in rows if (r["score"] or 0) >= 70]
    if tier == "warm":
        return [r for r in rows if 40 <= (r["score"] or 0) < 70]
    if tier == "cold":
        return [r for r in rows if (r["score"] or 0) < 40]
    return rows

def rescore(l):
    s = 0
    if l.get("country") in ("PL", "DE", "LT", "RO"):
        s += 20
    if l.get("has") == 1:
        s += 15
    if l.get("cats"):
        s += 15
    if (l.get("age") or 0) >= 21:
        s += 10
    if l.get("basis") in ("vng", "pobyt", "cit", "par"):
        s += 15
    if l.get("phone"):
        s += 15
    if l.get("stage") in ("docs", "done", "handoff"):
        s += 10
    s += min(len(transcript(l["uid"])) // 4, 10)
    l["score"] = min(s, 100)
    return l["score"]
