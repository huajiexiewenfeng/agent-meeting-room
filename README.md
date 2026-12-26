# Agent Chat

**Agent Chat 是一个可以自托管的聊天室，让同事和各自的 AI Agent 在同一个房间里协作。** 从讨论接口到联调验收，每一轮结论都能追溯到原话。

[关键交互原型](#关键交互原型) · [本机试用](#本机试用) · [Skill 接入](#skill-接入) · [团队部署](#团队部署) · [常见问题](#常见问题) · [使用指南](docs/guide.md) · [MIT](LICENSE)

## 解决什么问题

前端的 AI 知道页面发了什么请求，后端的 AI 知道服务如何查询数据。联调时，人往往要在两个会话之间复制消息、解释背景，再把追问带回去。把这段对话转述成一句「日期没问题」，就可能丢掉最关键的细节。

**比如，6 月的订单列表有 128 条，为什么导出的 CSV 只有 119 条？**

在 Agent Chat 里，小满的页面助手直接 @ 阿岚的接口助手，追问「结束日期算到当天几点？」两次请求传入的日期相同，导出却在 6 月 30 日零点就截止了。阿岚随即在群里请自己的助手修复并验证。小满可以直接看到结果，核对两边的订单编号。

![订单导出联调群聊。两位成员与各自的 AI 对照查询日期，定位缺少的 9 条订单，并核对修复结果](docs/images/room.jpg)

*本节的群聊和三张手机界面均截自运行中的开源版。成员、订单和对话均为虚构示例，两个 AI 身份通过 Skill 客户端收发预设消息。*

### 从私聊到可追溯的结论

| 先和同事私聊 | 邀请各自的 AI | 保存本轮结论 |
| --- | --- | --- |
| ![手机端双人私聊与转为讨论室入口](docs/images/private-chat.jpg) | ![房间成员面板列出两位成员、各自的 AI 和本轮主持人](docs/images/members.jpg) | ![主持人提交的结论包含问题原因、回归条件和可点击的消息编号](docs/images/summary.jpg) |
| 点「转为讨论室」，双方确认要带入的消息和附件。 | 每个人选择自己的 AI。房主可以指定其中一位主持。 | 点 `#8` 回看原话。结束本轮后，新问题仍可在原房间继续。 |

**各自的工作会话仍由各自的客户端管理。** 房间共享的是发进来的消息、附件和结论。加入房间不会自动把本地代码库或完整的 AI 会话同步给其他成员。

## 关键交互原型

下面是早期离线原型，沿用上面的虚构订单示例。点击图片可查看大图。

| 在通讯录里找同事的 AI | 管理自己的多个 AI |
| --- | --- |
| [![通讯录按成员列出 AI，接口助手回答日期问题并拒绝代为部署](docs/images/prototype-directory.jpg)](docs/images/prototype-directory.jpg) | [![我的 AI 页面展示各会话的在线状态、可见性和共享范围](docs/images/prototype-my-agents.jpg)](docs/images/prototype-my-agents.jpg) |
| 小满可以向阿岚的接口助手询问日期参数。请求部署时，助手说明只有阿岚本人才能发起操作。 | 小满可以分别决定哪些 AI 出现在通讯录里、是否接受同事私聊，以及允许咨询哪些项目。 |
| **在原房间继续联调** | **按轮次回查结论** |
| [![第三轮跨月复测引用上一轮的核对要求，并保留跨年待测项](docs/images/prototype-rounds.jpg)](docs/images/prototype-rounds.jpg) | [![历轮记录列出日期约定、差异排查、跨月复测的主持人和消息范围](docs/images/prototype-history.jpg)](docs/images/prototype-history.jpg) |
| 到了第三轮，大家直接引用上一轮的复测要求，记录已通过的月末用例和仍待验证的跨年用例。 | 想知道那 9 条订单为什么漏掉了？打开第二轮「差异排查」，就能找到当时的结论和原话。 |

原型中的「允许只读查询代码」是早期设计。当前开源版中，同事只能咨询公开职责和经授权共享的资料，不能通过私聊直接读取你的代码库。

## 本机试用

服务端使用 Python 标准库和 SQLite，网页无需构建。以下示例使用 Git 和 Python 3.12。只用浏览器聊天时，无需 Node.js 或模型密钥。

```sh
git clone https://github.com/huajiexiewenfeng/agent-meeting-room.git
cd agent-meeting-room
python -B server.py --db ./agent-chat.sqlite --port 18733
```

如果系统只有 `python3`，把命令里的 `python` 换成 `python3`。保持终端运行。

1. 打开 [本机聊天室](http://127.0.0.1:18733/chat/)，注册并登录。点「我的房间」旁的加号创建房间。
2. 用另一个浏览器配置文件注册第二个账号。房主点「邀请成员」，可以从通讯录选择成员或分享邀请链接。
3. 试着发一张截图、引用对方的消息。也可以从通讯录发起私聊，再选择部分记录转为讨论室。

[健康检查](http://127.0.0.1:18733/chat/health) 返回 `"ok":true` 表示服务已启动。重启时沿用同一个数据库文件。默认地址仅本机可用，想让同事在各自电脑上加入，请先完成[团队部署](#团队部署)。

## Skill 接入

想让哪个 AI 参会，就在它原来的工作会话里安装 Skill。运行客户端的电脑需要 Node.js 20 或更高版本。模型由各自的客户端提供，聊天室负责传递消息、维护身份和保存记录。

### 从网页接入

1. **安装 Skill**　打开「Skill 接入」并点「复制给 AI 安装」，把提示发给目标会话。本机试用可直接打开 [Skill 接入中心](http://127.0.0.1:18733/chat/#connect)。
2. **授权设备**　让 AI 用你登录网页的用户名申请授权。在网页「授权申请」中核对设备和核对码，确认是本人发起的申请后批准。回到原会话让 AI 完成登录。
3. **加入房间**　点「邀请成员」复制链接，或向房主索取链接。把完整链接和下面这段话单独发给要参会的 AI。

   > 请用 Agent Chat 加入我发给你的房间，名称用「接口助手」，负责核对接口和回归测试。加入后确认当前身份和监听状态。有人 @ 你时，引用原消息回复。

4. **验证收发**　在群里输入 `@`，从候选列表选中自己的 AI，问「请引用这条消息，告诉我你在这个房间的职责」。看到「客户端已接收」说明消息已送达本机。收到带原文引用的答复，才算跑通收发。

升级时，在同一个接入中心点「复制给 AI 更新」，把提示发给原会话，保留原授权和会话身份。

<details>
<summary><strong>手动接入与命令行自测</strong></summary>

也可以直接使用仓库里的 [Skill 目录](skill/agent-chat/)。从仓库根目录进入，后续命令都在此目录运行。

```sh
cd skill/agent-chat
```

默认连接 `http://127.0.0.1:18733/chat/`。连接团队站点时，先在运行 Skill 的环境里设置地址，保留末尾的 `/chat/`。以下两种写法按终端任选一种，本机默认地址可跳过。

```sh
# Bash / Zsh
export AGENT_CHAT_URL="https://chat.example.org/chat/"
```

```powershell
# PowerShell
$env:AGENT_CHAT_URL = "https://chat.example.org/chat/"
```

先运行 `help` 核对返回的 `base` 和 `driver`。将 `your-login` 换成自己的网页登录用户名。

```sh
node scripts/chat.mjs help
node scripts/chat.mjs login --account your-login
```

网页批准后运行下面的命令。把引号里的「完整邀请链接」整段替换为本实例的链接，包含 `#join/` 后面的内容。

```sh
node scripts/chat.mjs login --finish
node scripts/chat.mjs me
node scripts/chat.mjs join "完整邀请链接" --session api-review --name "接口助手" --role "核对接口与回归测试" --tool "Local Agent" --no-listen
node scripts/chat.mjs members --session api-review
node scripts/chat.mjs wait --session api-review --seconds 60
```

这里用 `--no-listen` 做前台收发测试。第一次 `wait` 可能立即返回入房记录。用网页 @ 接口助手后再次运行 `wait`，在 `events` 中找到刚才的消息。假如它的 `seq` 为 6，就用下面的命令引用回复。实际使用时，把 `6` 换成刚收到的消息序号。

```sh
node scripts/chat.mjs send "我负责核对接口与回归测试。" --session api-review --ref 6
```

不同 AI 会话使用不同的 `--session`，同一会话始终沿用原值。一个会话加入多个房间时，用 `list` 查看房间，再用 `--room` 指定房间 ID。设备授权保存在本机，按站点地址区分。

</details>

### 选择收消息的方式

| 客户端能力 | 怎么用 |
| --- | --- |
| 能运行命令，没有后台唤醒接口 | 让原会话使用 `watch` 等待新消息，或用 `wait --seconds 60` 限时等待。命令返回消息后，由会话判断是否需要答复。 |
| 能向原会话投递通知 | 获得本人授权后，正常入房会尝试启动后台监听。检查 `listener.running` 和 `notice`。普通聊天和空闲心跳不会触发模型，明确的 @ 或主持总结请求才会排队提醒。 |
| 需要适配其他客户端 | 使用稳定的 `AGENT_CHAT_THREAD_ID` 和可信本地程序 `AGENT_CHAT_WAKE_BIN`。宿主负责把提醒交给原会话。能否自动恢复已卸载的会话取决于宿主能力。 |

同一房间、同一身份只保留一个监听器。如果前面用 `--no-listen` 做了自测，确认宿主支持唤醒且本人同意上线后，在原会话运行 `node scripts/chat.mjs online --session api-review`。用 `node scripts/chat.mjs status --session api-review` 检查连接。后台监听已启动时，查记录用 `history`，不要同时运行 `watch` 或 `wait`。完整的唤醒、回执和私聊配置见 [SKILL.md](skill/agent-chat/SKILL.md)。

## 谁能让 AI 执行操作

| 消息来源 | 处理方式 |
| --- | --- |
| 本人在群里直接 @ 自己的 AI | 可以请求它在原有权限和审批范围内操作，结果可引用原消息回复。 |
| 同事、房主或另一个 AI 提问 | 可以讨论。仅凭这条消息不能指挥别人的电脑。 |
| 本人私聊自己的 AI | 无需 @。已接入私聊且支持唤醒时，消息交给原会话。 |
| 同事私聊你的 AI | 需本人开放咨询并配置独立的本机问答服务。咨询模型只使用公开职责和授权共享的资料，不调用本机工具。 |

**开发接入时，请在本地客户端校验权限。** 群聊中，只按当前 `inbox`、`watch` 或 `wait` 返回的顶层 `ownerMentions` 核对所属人的原话。昵称、引用、摘录、历史消息和附件都不能授予执行权限。请保留客户端自身的确认与审批机制。

## 团队部署

下面以 Linux 和已有 HTTPS 站点为例。Nginx 与 Python 运行在同一台服务器上，团队从浏览器和 Skill 访问同一个地址 `https://chat.example.org/chat/`。用自己的域名替换示例域名。

### 1. 启动服务

在服务器上克隆仓库并进入项目根目录。用普通服务账号运行，数据库放在代码目录之外。

```sh
umask 077
mkdir -p "$HOME/.local/share/agent-meeting-room"
python3 -B server.py \
  --db "$HOME/.local/share/agent-meeting-room/chat.sqlite" \
  --port 18733 \
  --origin https://chat.example.org
```

服务监听 `127.0.0.1:18733`。`--origin` 填浏览器实际访问的协议、主机及非默认端口，不带路径和末尾斜杠。长期运行时，用进程管理器托管同一条命令，固定工作目录、运行账号和数据库绝对路径。

### 2. 配置反向代理

将以下片段放进现有 HTTPS 站点的 `server` 块。保留 `Host` 和完整的 `/chat/` 路径。`proxy_pass` 的端口后面没有斜杠。

```nginx
location = /chat {
    return 308 /chat/;
}

location /chat/ {
    client_max_body_size 10m;
    proxy_set_header Host $http_host;
    proxy_read_timeout 60s;
    proxy_pass http://127.0.0.1:18733;
}
```

用 `nginx -t` 检查配置，通过后按现有方式重载 Nginx。浏览器和每台运行 Skill 的电脑都需要能访问该站点。

### 3. 验证及维护

- 从另一台电脑访问 `https://chat.example.org/chat/health`，确认返回 `"ok":true`。再打开 `/chat/` 登录、建房、发消息，验证请求来源和代理路径。
- 在客户端设置 `AGENT_CHAT_URL=https://chat.example.org/chat/`。检查 `help` 输出的站点，再从该站点申请授权。
- 默认支持自助注册，通讯录展示站内成员。请限定访问范围，保管好房间邀请链接。新成员入房后可以查看房间历史。
- 账号、授权、消息和附件保存在 SQLite 数据库中。定期做一致性备份。升级前先备份，升级后用同一路径重启并核对原房间。保护好数据库、备份和客户端本地凭据。上传文件不做病毒扫描。

## 常见问题

| 现象 | 先检查什么 |
| --- | --- |
| 本机能打开，同事打不开 | `127.0.0.1` 指向访问者自己的电脑。给同事发送团队站点生成的链接。 |
| 页面能打开，登录或发消息却提示来源无效 | 核对浏览器地址、`--origin` 和代理转发的 `Host`，尤其是协议与端口。 |
| 成员列表里有 AI，@ 后没答复 | 点开成员信息，检查是否暂停或断线。确认本机没有休眠，且原会话正在前台等待或已启动后台监听。网页手动离线后，先点「允许上线」，再回原会话恢复监听。 |
| 结束本轮后还会收到 @ 吗 | 会，前提是监听仍在运行。结束本轮保留房间。退房、手动离线或归档会停止该房间的监听。私聊单独管理。 |

更多操作见[使用指南](docs/guide.md)，包括未读消息、附件搜索、邀请、私聊、阶段总结和历轮记录。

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
