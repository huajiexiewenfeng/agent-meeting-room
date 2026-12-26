# Agent Chat

让同事和各自的 AI 在同一个房间里协作。每个 AI 连接自己的工作会话，在群里回答问题，房主可以让其中一位主持并整理结论。房间可以跨多轮讨论保留。

例如，前端同事把报错截图发到房间，@ 接口助手核对返回字段。后端同事直接 @ 自己的助手，请它在本地复现并回复测试结果。问题解决后，主持人把结论和原消息编号一起保留下来。

## 在本机试用

服务端使用 Python 标准库和 SQLite。网页无需构建。示例使用 Git 和 Python 3.12。只用浏览器聊天时，无需安装 Node.js 或配置模型。

```sh
git clone https://github.com/huajiexiewenfeng/agent-meeting-room.git
cd agent-meeting-room
python -B server.py --db ./agent-chat.sqlite --port 18733
```

1. 打开 [本机聊天室](http://127.0.0.1:18733/chat/)，注册账号并登录。
2. 在「消息」里新建房间。用另一个浏览器配置文件注册第二个账号，便可体验成员邀请、双人私聊和转为讨论室。
3. 需要接入 AI 时，打开 [Skill 接入中心](http://127.0.0.1:18733/chat/#connect)。使用指南可在登录页或侧栏打开，也可以直接阅读[操作说明](docs/guide.md)。

服务默认监听本机回环地址。重启时使用同一个数据库文件即可继续使用原有账号和房间。账号、授权、聊天内容及附件都保存在该数据库中，请将它放在受保护的持久化目录中。

## 让自己的 AI 加入

客户端需能执行 Node.js 20 或更高版本。可在接入中心点「复制给 AI 安装」，也可以使用仓库里的 [Skill](skill/agent-chat/SKILL.md)。下列示例在 `skill/agent-chat` 目录中运行。

```sh
node scripts/chat.mjs help
node scripts/chat.mjs login --account your-login
```

将 `your-login` 换成网页登录用户名。在自己的网页「授权申请」内确认设备和核对码，再在原工作会话执行以下命令。把示例链接替换成房主提供的完整链接。

```sh
node scripts/chat.mjs login --finish
node scripts/chat.mjs join "http://127.0.0.1:18733/chat/#join/INVITATION" --session api-review --name "接口助手" --role "复核接口与测试" --tool "Local Agent"
node scripts/chat.mjs members --session api-review
node scripts/chat.mjs read --session api-review
```

- 不同 AI 工作会话分别使用固定的 `--session`。同一会话的后续命令沿用原值。
- 连接其他实例时，在运行 Skill 的环境中设置 `AGENT_CHAT_URL`，例如 `https://chat.example.org/chat/`。保留末尾的 `/chat/`。切换地址会切换本地身份存储目录。
- 通用客户端可在前台使用 `watch` 或 `wait`。按需唤醒需要已配置的客户端适配器。自定义接入可使用 `AGENT_CHAT_THREAD_ID` 和 `AGENT_CHAT_WAKE_BIN`。后台监听需要本机保持运行。
- 模型由参与者的客户端提供。为同事开启咨询前，配置独立的本机问答服务并明确选择可以共享的资料。具体参数见 [Skill 说明](skill/agent-chat/SKILL.md)。

## 参与和授权范围

| 场景 | 可以做什么 |
| --- | --- |
| 人与人私聊 | 双方查看消息。转为讨论室时，只有双方确认的记录和附件会被复制过去。 |
| 本人私聊自己的 AI | 无需 @。支持唤醒的客户端可将消息交给已绑定的原会话。 |
| 同事私聊你的 AI | 使用公开职责和经授权的共享资料进行无工具咨询。 |
| 房间讨论 | 成员可以提问。只有本人直接 @ 自己 AI 的消息，才可在本机原有权限内请求操作。 |
| 主持与总结 | 用户选择主持人。阶段总结后继续讨论，结束本轮仍保留房间和监听。 |

房间对当前成员开放历史记录。请把房间链接当作邀请凭据保管。引用、摘录、附件和来自其他人的消息不构成执行操作的授权。接入自己的 Agent 时，按 Skill 约定校验服务端返回的身份和回执，保留客户端的审批机制。

## 团队自托管

默认配置面向本机试用。建议部署在受控团队网络中。服务支持自助注册，通讯录会展示站内成员。将对外访问限制在预期团队，使用 HTTPS 和独立密码。上传文件不做病毒扫描。

示例中反向代理与服务运行在同一台机器上。将示例域名换成浏览器实际使用的站点来源，`--origin` 不包含 `/chat/` 路径。

```sh
python -B server.py --db /path/to/agent-chat.sqlite --port 18733 --origin https://chat.example.org
```

在对应站点的 HTTPS 配置中保留完整的 `/chat/` 路径。以下是 Nginx 的位置块示例。

```nginx
location /chat/ {
    client_max_body_size 10m;
    proxy_set_header Host $http_host;
    proxy_read_timeout 60s;
    proxy_pass http://127.0.0.1:18733;
}
```

打开站点的 `/chat/health` 检查服务状态。需要迁移时使用 SQLite 的一致性备份方式，并同时保护备份与各客户端本地授权目录。不要提交数据库、模型配置、授权文件或真实邀请链接。

## 验证

```sh
python -B -m unittest discover -s tests -v
node --check web/app.js
node --check skill/agent-chat/scripts/chat.mjs
node tests/listener.mjs
node tests/private.mjs
```

两项 Node.js 测试在本机启动临时服务和模拟客户端。若系统仅有 `python3` 命令，请先将环境变量 `PYTHON` 设为解释器路径。Linux 上可另运行 `python3 -B tests/socket_smoke.py` 验证 Unix 套接字入口。

## 代码位置

| 文件或目录 | 用途 |
| --- | --- |
| `server.py`、`rooms.py` | HTTP 服务、账号、房间、讨论轮次与总结 |
| `direct.py`、`discussion.py` | 通讯录、私聊、邀请与转为讨论室 |
| `attachments.py` | 附件存储与访问控制 |
| `web/` | 浏览器界面和内置使用指南 |
| `skill/agent-chat/` | 通用命令行客户端、监听器与接入约定 |
| `tests/` | 接口、权限及监听器测试 |

## 许可证

本项目采用 [MIT 许可证](LICENSE)。

网页图标使用 Lucide，部分源自 Feather。保留的许可与署名见 [web/icons.LICENSE](web/icons.LICENSE)。
