from control import *
import sys

fields = {
    "list": [],
    "view": ["room"],
    "claim": ["room", "epoch"],
    "renew": ["room", "epoch"],
    "release": ["room", "epoch"],
    "transfer": ["room", "epoch", "target"],
    "reply": ["room", "epoch", "job", "answer"],
}


def rpc(m, secret):
    method = m["method"]
    if method == "initialize":
        return dict(
            protocolVersion="2024-11-05",
            capabilities={"tools": {}},
            serverInfo=dict(name="ding-control", version="1.0"),
        )
    if method == "ping":
        return {}
    if method == "tools/list":
        return dict(
            tools=[
                dict(
                    name="ding_" + name,
                    description=desc,
                    inputSchema=dict(
                        type="object",
                        properties={
                            f: dict(type="integer" if f == "epoch" else "string")
                            for f in fs
                        },
                        required=fs,
                        additionalProperties=False,
                    ),
                )
                for (name, fs), desc in zip(
                    fields.items(),
                    [
                        "授权会话",
                        "最近问答及队首",
                        "认领",
                        "续租",
                        "释放",
                        "转交目标 Bot",
                        "队首回复入箱",
                    ],
                )
            ]
        )
    if method != "tools/call":
        raise ValueError()
    p = m["params"]
    op = p["name"].removeprefix("ding_")
    args = p.get("arguments", {})
    if set(args) != set(fields[op]):
        raise ValueError()
    return dict(
        content=[
            dict(
                type="text",
                text=json.dumps(invoke(secret, op, args), ensure_ascii=False),
            )
        ]
    )


if __name__ == "__main__":
    if sys.argv[1] == "register":
        register(*sys.argv[2:])
    else:
        secret = Path(sys.argv[1]).read_text().strip()
        import threading

        def beat():
            while True:
                with tx() as d:
                    d.execute(
                        "update bots set beat=? where digest=?",
                        (time.time(), key(secret)),
                    )
                time.sleep(5)

        threading.Thread(target=beat, daemon=True).start()
        for line in sys.stdin:
            m = {}
            try:
                m = json.loads(line)
                if "id" not in m:
                    continue
                res = {"result": rpc(m, secret)}
            except Exception:
                res = {
                    "error": dict(code=-32602, message="请求无效、权限不足或租约已变更")
                }
            print(json.dumps(dict(jsonrpc="2.0", id=m.get("id"), **res)), flush=True)
