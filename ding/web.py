from control import *
import subprocess, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def discover():
    data = json.loads(
        subprocess.check_output(
            [os.getenv("ORCA_CLI_COMMAND", "orca"), "bot", "list", "--json"], timeout=10
        )
    )
    bots = data["result"]["bots"]
    with tx() as d:
        d.execute("update bots set paused=1")
        for b in bots:
            n = b["name"]
            if not re.fullmatch("[a-zA-Z0-9_一-龥-]+", n):
                continue
            old = d.execute("select uid from bots where name=?", (n,)).fetchone()
            if old and old[0] != b["id"]:
                d.execute("delete from grants where bot=?", (n,))
                d.execute("delete from bots where name=?", (n,))
            d.execute(
                "insert into bots(name,uid,paused) values(?,?,?) on conflict(name) do update set paused=excluded.paused",
                (n, b["id"], int(b["paused"])),
            )
        audit(d, "admin", "discover", str(len(bots)))


def api(x):
    action = x.get("action", "")
    if action == "discover":
        discover()
    with tx() as d:
        r = x.get("room", "")
        n = x.get("bot", "")
        if action == "grant":
            level = int(x["level"])
            if (
                level not in range(4)
                or not d.execute(
                    "select 1 from rooms where id=? and binding!=''", (r,)
                ).fetchone()
            ):
                raise ValueError()
            if not d.execute("select 1 from bots where name=?", (n,)).fetchone():
                raise ValueError()
            d.execute("insert or replace into grants values(?,?,?)", (n, r, level))
            d.execute(
                "update bots set enabled=?,cap=? where name=?",
                (int(bool(x["enabled"])), x["cap"][:80], n),
            )
        elif action == "mode":
            if x["mode"] not in ["observe", "auto"]:
                raise ValueError()
            if x["mode"] == "observe":
                d.execute(
                    "update outbox set state='held' where id in (select id from jobs where room=? and state='ready')",
                    (r,),
                )
                d.execute(
                    "update jobs set state='held' where room=? and state in ('queued','ready')",
                    (r,),
                )
            d.execute(
                "update rooms set mode=?,preferred=?,epoch=epoch+1,owner='',until=0 where id=? and binding!=''",
                (x["mode"], n, r),
            )
        elif action == "settings":
            d.execute(
                "insert or replace into config values('ttl',?)",
                (str(max(15, min(600, int(x["ttl"])))),),
            )
        elif action == "reconcile":
            if x["state"] not in ["delivered", "failed"]:
                raise ValueError()
            r = x["job"]
            if not d.execute(
                "update outbox set state=? where id=? and state='unknown'",
                (x["state"], r),
            ).rowcount:
                raise ValueError()
            d.execute("update jobs set state=? where id=?", (x["state"], r))
        elif action not in ["", "discover"]:
            raise ValueError()
        if action:
            audit(
                d,
                "admin",
                action,
                json.dumps(
                    {
                        k: x[k]
                        for k in (
                            "room",
                            "bot",
                            "level",
                            "enabled",
                            "mode",
                            "job",
                            "state",
                            "ttl",
                        )
                        if k in x
                    },
                    ensure_ascii=False,
                )[:500],
            )

        def rows(s):
            return list(map(dict, d.execute(s)))

        return dict(
            rooms=rows("select * from rooms"),
            bots=rows(
                "select name,enabled,paused,beat,cap,digest is not null registered from bots"
            ),
            grants=rows("select * from grants"),
            jobs=rows("select * from jobs order by rowid desc limit 500"),
            audit=rows("select * from audit order by rowid desc limit 80"),
            old=rows(
                "select v,count(*) total from config where k like 'legacy:%' group by v"
            ),
            ttl=dict(d.execute("select * from config where k='ttl'")).get("ttl", "90"),
        )


class UI(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def output(self, b, t):
        self.send_response(200)
        self.send_header("Content-Type", t + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'",
        )
        self.end_headers()
        self.wfile.write(b)

    def valid(self):
        return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

    def do_GET(self):
        if not self.valid() or self.path != "/":
            return self.send_error(403)
        self.output(Path(__file__).with_name("index.html").read_bytes(), "text/html")

    def do_POST(self):
        if (
            not self.valid()
            or self.headers.get("Origin") != "http://" + self.headers.get("Host", "")
            or self.headers.get("X-Mission") != "1"
        ):
            return self.send_error(403)
        if not secrets.compare_digest(
            self.headers.get("X-Admin", ""), self.server.admin
        ):
            return self.send_error(401)
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size < 4096:
                raise ValueError()
            self.output(
                json.dumps(api(json.loads(self.rfile.read(size)))).encode(),
                "application/json",
            )
        except Exception:
            self.send_error(400)


if __name__ == "__main__":
    init()
    http = ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), UI)
    auth = home() / "admin"
    if not auth.exists():
        with os.fdopen(
            os.open(auth, os.O_EXCL | os.O_WRONLY | os.O_CREAT, 0o600), "w"
        ) as f:
            f.write(secrets.token_urlsafe(32))
    http.admin = auth.read_text().strip()
    if not http.admin:
        raise PermissionError()
    http.serve_forever()
