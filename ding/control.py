import os, sqlite3, time, json, hashlib, secrets, re
from pathlib import Path
from contextlib import contextmanager, closing

schema = """
create table if not exists rooms(id text primary key,tenant text,robot text,cid text,binding text,mode text default 'observe',owner text default '',epoch integer default 0,until real default 0,preferred text default 'DSH',unique(tenant,robot,cid));
create table if not exists jobs(id text primary key,room text,q text,state text,answer text default '',created real,tries integer default 0);
create index if not exists pending on jobs(room,state);
create table if not exists bots(name text primary key,uid text,enabled integer default 0,beat real default 0,cap text default '问答',digest text,paused integer default 0);
create table if not exists grants(bot text,room text,level integer,primary key(bot,room));
create table if not exists audit(at real,actor text,action text,target text);
create table if not exists config(k text primary key,v text);
create table if not exists outbox(id text primary key,state text,at real);
create table if not exists approvals(id text primary key,actor text,epoch integer);
create table if not exists notifications(room text primary key,owner text,epoch integer);
pragma user_version=2;
"""


def home():
    return Path(os.getenv("FM_DING_HOME", Path.home() / ".flowmind" / "ding"))


def init():
    p = home()
    p.mkdir(parents=True, exist_ok=True, mode=0o700)
    if p.stat().st_mode & 0o077:
        raise PermissionError("目录须为 0700")
    with closing(sqlite3.connect(p / "control.db")) as d:
        if d.execute("pragma user_version").fetchone()[0] > 2:
            raise ValueError("版本过高")
        d.executescript("begin immediate;" + schema + "commit;")


@contextmanager
def tx():
    init()
    with closing(sqlite3.connect(home() / "control.db", timeout=10)) as d, d:
        d.row_factory = sqlite3.Row
        d.execute("begin immediate")
        yield d


def audit(d, a, x, t):
    d.execute("insert into audit values(?,?,?,?)", (time.time(), a, x, t))


def key(*args):
    return hashlib.sha256(json.dumps(args).encode()).hexdigest()


def clean(s):
    return re.sub(
        r"(?i)(?:bearer|token|password|secret|api[_-]?key|签名|密码)[ :=]+\S+|https?://\S+|1\d{10}",
        "[隐藏]",
        str(s),
    )[:6000]


def ingest(e, binding, state="observed", tenant=None):
    t = tenant or os.environ["FM_DING_TENANT"]
    r, c = e["robotCode"], e["conversationId"]
    rid = key(t, r, c)
    jid = key(t, r, c, e["msgId"])
    with tx() as d:
        d.execute(
            "insert or ignore into rooms(id,tenant,robot,cid,binding) values(?,?,?,?,?)",
            (rid, t, r, c, binding),
        )
        room = d.execute("select * from rooms where id=?", (rid,)).fetchone()
        if d.execute("select 1 from jobs where id=?", (jid,)).fetchone():
            return jid, "duplicate"
        if binding != room["binding"]:
            d.execute(
                "update rooms set binding=?,mode='observe',owner='',epoch=epoch+1 where id=?",
                (binding, rid),
            )
            d.execute(
                "update jobs set state='held' where room=? and state in ('queued','ready')",
                (rid,),
            )
            d.execute("delete from grants where room=?", (rid,))
            d.execute(
                "insert or replace into config values(?,(select coalesce(max(rowid),0) from jobs))",
                ("cutoff:" + rid,),
            )
            audit(d, "bridge", "binding_changed", rid)
        if (
            state == "observed"
            and binding
            and binding == room["binding"]
            and room["mode"] == "auto"
        ):
            state = "queued"
        added = d.execute(
            "insert or ignore into jobs(id,room,q,state,created) values(?,?,?,?,?)",
            (jid, rid, clean(e["text"]["content"]), state, time.time()),
        ).rowcount
        if added:
            audit(d, "bridge", state, jid)
        return jid, state if added else "duplicate"


def legacy(path):
    with (
        closing(
            sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
        ) as old,
        tx() as d,
    ):
        for row in old.execute(
            "select id,status from inbox where status in ('delivered','blocked','delivery_unknown')"
        ):
            d.execute(
                "insert or ignore into config values(?,?)", ("legacy:" + row[0], row[1])
            )


def receive(config, event, transport, cancelled):
    import group_entry

    if re.fullmatch(
        r"(?:收到|好的|知悉|了解|明白)[。！!\s]*", group_entry.event_text(event).strip()
    ):
        return {"status": "receipt_only"}
    w = group_entry.resolve(Path(config["runtimeRoot"]).resolve(), event, transport)
    try:
        b = (
            json.dumps(
                [w.summary.get(k) for k in ("workspaceId", "roundId")],
                ensure_ascii=False,
            )
            if w and w.summary.get("workspaceId")
            else ""
        )
        if cancelled and cancelled.is_set():
            raise TimeoutError()
        safe = dict(
            event, text={"content": group_entry.redact(group_entry.event_text(event))}
        )
        jid, state = ingest(safe, b)
        if state != "observed":
            return {"status": state}
        return jid
    finally:
        if w:
            w.close()


def observed(jid, result):
    with tx() as d:
        d.execute("update jobs set state=? where id=?", (result["status"], jid))


def register(name, path):
    secret = secrets.token_urlsafe(36)
    with tx() as d:
        if not d.execute(
            "select 1 from bots join grants on name=bot where name=? and enabled and not paused and level>0",
            (name,),
        ).fetchone():
            raise PermissionError()
        with os.fdopen(
            os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w"
        ) as f:
            f.write(secret)
        d.execute(
            "update bots set digest=?,beat=? where name=?",
            (key(secret), time.time(), name),
        )
        audit(d, "admin", "register", name)


def allowed(d, n, r, l):
    return d.execute(
        "select 1 from bots join grants on name=bot where name=? and room=? and level>=? and enabled and not paused and digest is not null",
        (n, r, l),
    ).fetchone()


def ttl(d):
    return int(dict(d.execute("select * from config where k='ttl'")).get("ttl", 90))


def invoke(secret, op, args):
    n = "anonymous"
    r = str(args.get("room", ""))
    try:
        with tx() as d:
            bot = d.execute(
                "select name from bots where digest=? and enabled and not paused",
                (key(secret),),
            ).fetchone()
            if not bot:
                raise PermissionError()
            n = bot[0]
            now = time.time()
            d.execute("update bots set beat=? where name=?", (now, n))
            audit(d, n, op, r)
            if op == "list":
                return list(
                    map(
                        dict,
                        d.execute(
                            "select rooms.* from rooms join grants on id=room where bot=? and level>=1",
                            (n,),
                        ),
                    )
                )
            level = {
                "view": 1,
                "claim": 2,
                "renew": 2,
                "transfer": 2,
                "release": 2,
                "reply": 3,
            }[op]
            if not allowed(d, n, r, level):
                raise PermissionError()
            room = d.execute("select * from rooms where id=?", (r,)).fetchone()
            if op == "view":
                return dict(
                    session=dict(room),
                    history=list(
                        map(
                            dict,
                            d.execute(
                                "select id,q,state,answer from jobs where room=?1 and rowid>coalesce((select cast(v as integer) from config where k='cutoff:'||?1),0) order by rowid desc limit 12",
                                (r,),
                            ),
                        )
                    ),
                    next=dict(
                        d.execute(
                            "select id,q from jobs where room=? and state='queued' order by rowid limit 1",
                            (r,),
                        ).fetchone()
                        or {}
                    ),
                )
            if room["mode"] != "auto" or room["epoch"] != args.get("epoch"):
                raise PermissionError()
            if op == "claim":
                if room["owner"] and room["until"] > now:
                    raise PermissionError()
                owner = n
            else:
                if room["owner"] != n or room["until"] <= now:
                    raise PermissionError()
                if op == "reply":
                    pending = d.execute(
                        "select id from jobs where room=? and state='queued' order by rowid limit 1",
                        (r,),
                    ).fetchone()
                    answer = clean(args["answer"]).strip()
                    if not pending or pending[0] != args["job"] or not answer:
                        raise PermissionError()
                    d.execute(
                        "insert into approvals values(?,?,?)",
                        (pending[0], n, room["epoch"]),
                    )
                    d.execute(
                        "insert into outbox values(?,'ready',?)", (pending[0], now)
                    )
                    d.execute(
                        "update jobs set state='ready',answer=? where id=?",
                        (answer, pending[0]),
                    )
                    return {"state": "ready"}
                owner = {"transfer": args.get("target"), "release": "", "renew": n}[op]
                if op == "transfer" and not allowed(d, owner, r, 3):
                    raise PermissionError()
            epoch = room["epoch"] + int(op != "renew")
            d.execute(
                "update rooms set owner=?,epoch=?,until=? where id=?",
                (owner, epoch, now + ttl(d) if owner else 0, r),
            )
            if op == "transfer":
                d.execute(
                    "insert or replace into notifications values(?,?,?)",
                    (r, owner, epoch),
                )
            audit(d, n, op + ":" + owner, str(epoch))
            return dict(epoch=epoch, owner=owner)
    except Exception:
        with tx() as d:
            audit(d, n, "denied", key(r))
        raise


class ObserveTransport:
    def __init__(self, inner, jid):
        self.inner, self.jid = inner, jid

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def send(self, event, text):
        with tx() as d:
            d.execute("update jobs set answer=? where id=?", (clean(text), self.jid))
        return self.inner.send(event, text)
