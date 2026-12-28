from control import *
import tempfile

tmp = tempfile.TemporaryDirectory()
os.environ.update(FM_DING_HOME=tmp.name, FM_DING_TENANT="test")


def event(i=1, c="cidA"):
    return dict(
        robotCode="sample",
        conversationId=c,
        msgId=str(i),
        text=dict(content="测试 token=abc"),
    )


j, s = ingest(event(), "round1")
assert s == "observed" and ingest(event(), "round1")[1] == "duplicate"
with tx() as d:
    rid = d.execute("select id from rooms").fetchone()[0]
    assert "abc" not in d.execute("select q from jobs").fetchone()[0]
    d.execute("create table inbox(id,status)")
    d.execute("insert into inbox values('old','delivered')")
legacy(home() / "control.db")
with tx() as d:
    assert d.execute("select v from config").fetchone()[0] == "delivered"
print("P0 OK")
from web import api, discover
import sys, subprocess

if os.getenv("LIVE_DISCOVERY"):
    discover()
    with tx() as d:
        for src, dst in zip(
            os.environ["LIVE_DISCOVERY"].split(","), ["DSH", "Secondary"]
        ):
            assert (
                d.execute("update bots set name=? where name=?", (dst, src)).rowcount
                == 1
            )
else:
    with tx() as d:
        for n in ["DSH", "Secondary"]:
            d.execute("insert into bots(name,uid) values(?,?)", (n, n))
for n in ["DSH", "Secondary"]:
    api(dict(action="grant", room=rid, bot=n, enabled=True, level=3, cap="问答"))
    register(n, home() / n)
api(dict(action="mode", mode="auto", room=rid, bot="DSH"))
jid, _ = ingest(event(2), "round1")


def call(n, op, **args):
    data = json.dumps(
        dict(
            id=1,
            method="tools/call",
            params=dict(name="ding_" + op, arguments=dict(room=rid, **args)),
        )
    )
    out = json.loads(
        subprocess.check_output(
            [sys.executable, str(Path(__file__).with_name("server.py")), home() / n],
            input=data + "\n",
            text=True,
        )
    )
    return json.loads(out["result"]["content"][0]["text"]) if "result" in out else None


assert call("DSH", "claim", epoch=1)["epoch"] == 2
assert call("DSH", "transfer", epoch=2, target="Secondary")["epoch"] == 3
assert not call("DSH", "reply", epoch=2, job=jid, answer="old")
assert call("Secondary", "view")["next"]["id"] == jid
assert call("Secondary", "reply", epoch=3, job=jid, answer="ok")
assert call("Secondary", "release", epoch=3)
assert not call("Secondary", "reply", epoch=3, job=jid, answer="again")
print("P2 OK")
from worker import *

out = []
flush(lambda x: out.append(x) or {"ok": True})
flush(lambda x: out.append(x))
assert len(out) == 1
from concurrent.futures import ThreadPoolExecutor

with ThreadPoolExecutor(2) as pool:
    assert (
        sum(
            bool(x)
            for x in pool.map(lambda n: call(n, "claim", epoch=4), ["DSH", "Secondary"])
        )
        == 1
    )
with tx() as d:
    d.execute("update rooms set owner='',until=0")
jid, _ = ingest(event(3), "round1")
wakes = []
schedule(lambda n, r: wakes.append(n))
assert wakes == ["DSH"]
with tx() as d:
    d.execute("update rooms set until=0")
schedule(lambda n, r: wakes.append(n))
assert wakes == ["DSH", "Secondary"]
v = call("Secondary", "view")["session"]["epoch"]
assert call("Secondary", "reply", job=jid, answer="ok", epoch=v)
try:
    flush(lambda row: sys.exit())
except SystemExit:
    pass
recover()
flush(lambda row: out.append(row))
assert len(out) == 1 and call("Secondary", "view")["history"][0]["state"] == "unknown"
api(dict(action="reconcile", state="delivered", job=jid))
ingest(event(1, "cidB"), "round2")
with tx() as d:
    other = d.execute("select id from rooms where id!=?", (rid,)).fetchone()[0]
try:
    invoke((home() / "Secondary").read_text(), "view", dict(room=other))
except PermissionError:
    pass
else:
    raise AssertionError()
print("P3 OK")
# Bindings fence old leases and invalidate the previous round's grants.
ingest(event(4), "round2")
assert not call("DSH", "view")
with tx() as d:
    assert (
        d.execute("select mode from rooms where id=?", (rid,)).fetchone()[0]
        == "observe"
    )
    assert d.execute("pragma user_version").fetchone()[0] == 2
print("Binding reset OK")
api(dict(action="grant", room=rid, bot="DSH", enabled=True, level=1, cap="问答"))
assert len(call("DSH", "view")["history"]) == 1
assert not call("DSH", "claim", epoch=1)
print("History scope OK")
