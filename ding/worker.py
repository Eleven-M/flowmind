from control import *
import subprocess


def wake(n, r):
    subprocess.run(
        [
            os.environ.get("ORCA_CLI_COMMAND", "orca"),
            "orchestration",
            "send",
            "--type",
            "handoff",
            "--to",
            "bot:" + n,
            "--subject",
            "钉钉授权会话",
            "--body",
            "使用 ding-control Skill 处理会话 " + r + "，先核验权限和租约。",
        ],
        check=True,
        capture_output=True,
        timeout=15,
    )


def schedule(dispatch=wake):
    todo = []
    with tx() as d:
        now = time.time()
        todo.extend(
            tuple(x)
            for x in d.execute(
                "select room_owner.owner,room_owner.room,room_owner.epoch from notifications room_owner join rooms r on r.id=room_owner.room and r.owner=room_owner.owner and r.epoch=room_owner.epoch where r.until>?",
                (now,),
            )
            if allowed(d, x[0], x[1], 3)
        )
        d.execute("delete from notifications")
        for room in d.execute("select * from rooms where mode='auto'").fetchall():
            r = room["id"]
            old = room["owner"]
            if old and room["until"] > now and allowed(d, old, r, 2):
                continue
            if old:
                d.execute(
                    "update rooms set owner='',epoch=epoch+1,until=0 where id=?", (r,)
                )
                audit(d, "system", "alert:expired", r)
            job = d.execute(
                "select * from jobs where room=? and state in ('queued','ready','sending','unknown') order by rowid limit 1",
                (r,),
            ).fetchone()
            if not job or job["state"] != "queued":
                continue
            cap = "查询" if re.search("查询|检索", job["q"]) else "问答"
            bot = d.execute(
                """select name,(select count(*) from rooms where owner=name and until>?) as load
             from bots join grants on bot=name where room=? and level=3 and enabled and not paused
             and digest is not null and beat>? and instr(cap,?)>0 and (select count(*) from rooms where owner=name and until>?)<3
             order by name=?,name!=?,load,beat desc limit 1""",
                (now, r, now - ttl(d), cap, now, old, room["preferred"]),
            ).fetchone()
            if not bot or bot["load"] >= 3 or job["tries"] >= 5:
                if not d.execute(
                    "select 1 from audit where target=? and action='alert:no_capacity' and at>?",
                    (r, now - 300),
                ).fetchone():
                    audit(d, "system", "alert:no_capacity", r)
                continue
            n = bot[0]
            d.execute(
                "update rooms set owner=?,epoch=epoch+1,until=? where id=?",
                (n, now + ttl(d), r),
            )
            d.execute("update jobs set tries=tries+1 where id=?", (job["id"],))
            audit(d, "system", "handoff:" + n, r)
            todo.append(
                (
                    n,
                    r,
                    d.execute("select epoch from rooms where id=?", (r,)).fetchone()[0],
                )
            )
    for n, r, epoch in todo:
        try:
            with tx() as d:
                if (
                    not allowed(d, n, r, 3)
                    or not d.execute(
                        "select 1 from rooms where id=? and owner=? and epoch=? and until>?",
                        (r, n, epoch, time.time()),
                    ).fetchone()
                ):
                    continue
            dispatch(n, r)
        except Exception:
            with tx() as d:
                d.execute("update rooms set until=0 where id=? and epoch=?", (r, epoch))
                audit(d, "system", "alert:handoff", r)


def flush(send):
    with tx() as d:
        row = d.execute("""select j.id,j.answer,r.cid,r.robot,r.tenant,r.binding from jobs j join rooms r on j.room=r.id
          where j.state='ready' and r.mode='auto' and not exists
          (select 1 from jobs x where x.room=j.room and x.rowid<j.rowid and x.state in ('queued','ready','sending','unknown'))
          order by j.rowid limit 1""").fetchone()
        if not row:
            return
        j = row["id"]
        auth = d.execute(
            "select actor,room from approvals join jobs using(id) where id=?", (j,)
        ).fetchone()
        if not auth or not allowed(d, auth[0], auth[1], 3):
            d.execute("update jobs set state='held' where id=?", (j,))
            d.execute("update outbox set state='held' where id=?", (j,))
            audit(d, "system", "alert:revoked", j)
            return
        d.execute("update jobs set state='sending' where id=?", (j,))
        d.execute("update outbox set state='sending',at=? where id=?", (time.time(), j))
    try:
        ok = send(dict(row)).get("ok") is True
    except Exception:
        ok = False
    finish(j, "delivered" if ok else "unknown")


def finish(j, state):
    with tx() as d:
        d.execute('update jobs set state=? where id=? and state="sending"', (state, j))
        d.execute(
            'update outbox set state=? where id=? and state="sending"', (state, j)
        )
        audit(d, "system", "alert:unknown" if state == "unknown" else state, j)


def recover():
    with tx() as d:
        ids = list(d.execute("select id from outbox where state='sending'"))
    for row in ids:
        finish(row[0], "unknown")


def run(config, transport):
    import group_entry, fcntl
    from web import discover

    init()
    with open(home() / "worker.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        recover()

        def send(row):
            if (
                row["tenant"] != os.environ["FM_DING_TENANT"]
                or row["robot"] != config["robotCode"]
            ):
                raise ValueError()
            event = dict(conversationId=row["cid"], robotCode=row["robot"])
            w = group_entry.resolve(
                Path(config["runtimeRoot"]).resolve(), event, transport
            )
            try:
                if (
                    not w
                    or json.dumps(
                        [w.summary.get(k) for k in ("workspaceId", "roundId")],
                        ensure_ascii=False,
                    )
                    != row["binding"]
                ):
                    raise PermissionError()
                return transport.send(event, group_entry.markdown(row["answer"], False))
            finally:
                if w:
                    w.close()

        last = 0
        while True:
            try:
                if time.time() - last > 30:
                    discover()
                    last = time.time()
                schedule()
                flush(send)
            except Exception as exc:
                with tx() as d:
                    audit(d, "system", "alert:worker", type(exc).__name__)
                time.sleep(15)
            time.sleep(2)
