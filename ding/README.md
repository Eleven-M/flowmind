# 钉钉 Mission Control 预览版

此可选组件仅处理钉钉机器人收到的群内 @ 文本。要求 Python 3.10+、本机 Orca CLI 和已有的可信钉钉 Bridge。安装包不会启动监听、发消息、授权或修改系统服务。单机 SQLite，不支持多机共享目录。

## 本机管理

从已安装包的 ding 目录运行下列命令。所有组件应使用同一个专属数据目录，每个租户和钉钉机器人单独部署。目录 0700，凭证文件 0600。只在可信账号下运行，不能让不可信 Bot 直接访问宿主文件、其他 Bot 的密钥、钉钉发送工具或管理员终端。共享 Unix 账号下的任意代码执行可绕过进程内权限控制。

```sh
export FM_DING_HOME="$HOME/.flowmind/ding"
export FM_DING_TENANT="your-tenant"
python3 check.py
python3 web.py 18762
```

访问 http://127.0.0.1:18762/ ，从数据目录 admin 文件取得管理口令。只允许本机，不要反向代理。浏览器 POST / 使用同源 Origin、X-Mission 值 1 和 X-Admin 管理口令。空 JSON 对象查询概览，action 可选 discover、grant、mode、settings、reconcile。界面展示最近 500 条消息、80 项操作。旧收件箱可在 ding 目录执行以下命令导入终态统计，旧库仅以只读方式打开，不导入历史正文。

```sh
python3 -c 'from control import legacy; import sys; legacy(sys.argv[1])' /path/to/pack-inbox.sqlite
```

## 宿主接入

使用与宿主版本匹配的独立适配补丁。通用接入顺序如下。

1. 保持原 Stream 单例、群和发送者准入、审批卡隔离。配置 FM_DING_MODULE 指向本目录。在原监听取得锁后用后台线程启动 worker.run(config, transport)，仅在开关打开时运行。
2. 授权之后、任何模型或工具之前调用 control.receive(config,event,transport,cancelled)。字典返回值即终态，立即返回。字符串是观察票据，用 control.ObserveTransport(transport,ticket) 包装原发送器，执行原流程后调用 control.observed(ticket,result)。依赖宿主 group_entry 提供 resolve、event_text、redact、markdown。首次真实入站后按群和绑定轮次创建会话。绑定变化暂停自动处理并清除授权。
3. 在机器人与群绑定页刷新 Orca，选择群。在工具箱按群指定只读、认领转交或含回复权限。能力填写问答、查询或两者。未绑定群不能授权。发布与业务写入不在 Bot 工具范围。
4. 对每个已启用且授权的 Bot 分别运行下列注册和启动命令。首次注册写入新文件，轮换时改用新路径，旧凭证失效。将第二条命令作为该 Bot 专属的 MCP stdio 启动命令，把 skill/SKILL.md 作为配套 Skill。不要把密钥本身放入命令参数。MCP 进程需常驻以维持心跳。

```sh
python3 server.py register BOT_NAME /private/path/bot.key
python3 server.py /private/path/bot.key
```

5. 确认心跳后按群选择自动接管。默认首选 DSH，按能力、心跳和并发负载选择，单 Bot 上限 3。租约默认 90 秒，5 次无人完成后检查审计 alert:no_capacity，手动认领或切回观察。只有已接管的队首问答进入发件箱。提交时检查版本，出箱时复核授权和绑定；入箱后释放会话不会撤销已批准的回复。发送中崩溃视为未知，停止该群后续发送，核对平台记录再在会话页确认送达或关闭失败。不要盲重试。
6. 回退前先将各群切回观察，检查 held 和未知回执，等待在途请求结束。停止宿主后备份完整数据目录，取消 FM_DING_MODULE、还原适配补丁并按原方式重启。SQLite user_version 2 自动创建新增表；回退到旧程序使用原备份，不降级写库。数据仅在本机存储，清理周期由管理员管理。

## 验证范围

check.py 在临时目录运行两个独立 MCP 客户端调用序列和假发送器。它不会向钉钉群发消息。自动 handoff 需要具备相应权限的 Orca 宿主。未连接真实机器人时只能验证本地协议和队列。审计为本机数据库记录，不具备防篡改保证。
