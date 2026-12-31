# 语音对话体验优化方案 · 独立设计评审

[当前设计方案](voice-conversation.md) · [本次评审的原稿](https://github.com/huajiexiewenfeng/agent-meeting-room/blob/9c649e121d41b914b91f1b00193aa7e93d7cbce1/docs/voice-conversation.md) · [1.20.0 实现基线](https://github.com/huajiexiewenfeng/agent-meeting-room/tree/27134dab3e0f4fe4cadcb4c3bec977dafcf5f329)

**2026-12-31 ｜ 有条件通过 ｜ 静态评审**

建议保留现有模型、Agent 原会话和授权边界，先完善设计，再决定开发范围。本文核对了 1.20.0 的代码，未运行新增测试、真实麦克风或多人弱网实验。下列三项是新设计与现有实现衔接时需要验证的风险，均未认定为线上故障。

## 评审结论

最值得保留的设计是分开管理原始发言、问题修订、Agent 核对和语音播报。检验标准可以用一场联调会说明。接口助手查资料需要 20 秒，提问人能否在此期间补充日期、排除退款，再去问页面助手，最后只听到符合最新条件的结论？

| 编号 | 优先级 | 需要在设计中回答的问题 | 建议决策 |
| --- | --- | --- | --- |
| R01 | P0 | 旧版已领取时，新版如何穿过两端的去重检查？ | 定义从投递到结果提交的版本规则 |
| R02 | P0 | 原声已取走、宿主接收情况未知时，补充依附哪一轮？ | 先明确能力边界和失败提示，暂缓无法确认的自动合并 |
| R03 | P1 | 多个听众进度不同，主持人点“继续听”后从哪段开始？ | 首版保留全场打断，分开设计私聊与会议恢复 |

## R01　同一问题改口后，最新版可能被当作重复投递

**已核实的行为。** 现版同一 AI 仍有待答问题时，自动点名会返回 `busy`。[服务端接收提问](https://github.com/huajiexiewenfeng/agent-meeting-room/blob/27134dab3e0f4fe4cadcb4c3bec977dafcf5f329/calls.py#L267-L289)与[领取逻辑](https://github.com/huajiexiewenfeng/agent-meeting-room/blob/27134dab3e0f4fe4cadcb4c3bec977dafcf5f329/calls.py#L313-L340)按消息号 `ref` 关联问题。空闲时，[Skill 上报上次处理的编号](https://github.com/huajiexiewenfeng/agent-meeting-room/blob/27134dab3e0f4fe4cadcb4c3bec977dafcf5f329/skill/agent-chat/scripts/chat.mjs#L1360-L1364)，[服务端发出新邀约](https://github.com/huajiexiewenfeng/agent-meeting-room/blob/27134dab3e0f4fe4cadcb4c3bec977dafcf5f329/rooms.py#L895-L903)和 [Skill 启动答复](https://github.com/huajiexiewenfeng/agent-meeting-room/blob/27134dab3e0f4fe4cadcb4c3bec977dafcf5f329/skill/agent-chat/scripts/chat.mjs#L1396-L1406)都比较 `ref`。

**风险推演。** 提问人发出 Q1/v1，接口助手已经领取。提问人连续补充日期和退款条件，服务端记录 v2、v3。宿主仅支持整轮处理，v1 结束后应再处理 v3。若新版继续以根问题的 `ref` 投递，且两端仍只按该值去重，v3 可能一直没有被领取。此时旧答复失去播报资格，提问人也等不到新结论。

**需要独立核实。** 原稿已有根引用、修订号和独立答复凭据。请沿“等待通知 → 领取 → 结果提交 → 待播”核对每一步实际比较的标识。若最新发言有独立消息号，且两端始终以该编号投递和去重，请用时序说明为什么不会误判，无需为此额外增加字段。

**最小设计建议。** 分清三个职责，字段名称和存储形式由实现决定。

| 标识 | 建议语义 |
| --- | --- |
| `questionId` | 稳定引用同一问题及其原始发言 |
| `revision` | 标记本次核对包含哪些补充，独立于会议阶段版本 |
| `deliveryId` | 标记一次逻辑投递。同一次重试复用，另行派发新版时可区分。可复用满足条件的消息号或组合键 |

修订与领取应在同一事务或同一受保护的状态变更中完成。结果提交和排入播报前复核当前版本及权限。旧凭据只能结束旧轮。领取回执丢失时先查状态，无法确认时显示待确认，避免再次唤醒或改走普通点名。

**建议扩展 T01、T09。** 分别在领取前、领取后连续追加两条补充，再模拟领取回执丢失和重连。领取前只核对 v3。领取后在整轮模式下允许 v1 完成，v2 不单独派发，v3 只领取一次。若 v1 已发表但尚未播放，保留旧文字并撤下旧播报。重连不重复发表，不丢失仍有效的 v3。

## R02　原声已被领取，补充可能失去可确认的原问题

**已核实的行为。** 原声通过[临时内存中转](https://github.com/huajiexiewenfeng/agent-meeting-room/blob/27134dab3e0f4fe4cadcb4c3bec977dafcf5f329/direct.py#L471-L487)，[领取时从待取集合移除](https://github.com/huajiexiewenfeng/agent-meeting-room/blob/27134dab3e0f4fe4cadcb4c3bec977dafcf5f329/direct.py#L561-L577)。[数据库中的原声消息](https://github.com/huajiexiewenfeng/agent-meeting-room/blob/27134dab3e0f4fe4cadcb4c3bec977dafcf5f329/direct.py#L420-L437)以时长标记代替音频正文。[宿主提交原声](https://github.com/huajiexiewenfeng/agent-meeting-room/blob/27134dab3e0f4fe4cadcb4c3bec977dafcf5f329/skill/agent-chat/scripts/chat.mjs#L673-L698)会校验提交标识，后续取证不会重复附带音频。[原声结果未知时](https://github.com/huajiexiewenfeng/agent-meeting-room/blob/27134dab3e0f4fe4cadcb4c3bec977dafcf5f329/skill/agent-chat/scripts/chat.mjs#L1910-L1922)，现版已有不自动重发的提示。

**风险推演。** 本人原声询问“六月底少了几条订单”，宿主可能已收到录音，但确认消息丢失。此时用户选择“补充上一问”，输入“排除退款”。若直接将这句话发出，AI 可能缺少原问题。如果重新发送录音，又可能造成重复处理。服务端已移除音频这一事实，无法证明宿主是否仍能引用原回合。

**需要独立核实。** 区分服务端已交付录音、宿主已接纳、宿主仍可引用原回合三个状态。核对不同宿主能提供什么证据，以及断线、重启、切换会话或模型后这些证据是否仍有效。

**最小设计建议。** 用户已明确选中原问题、宿主能确认原回合且服务端复核身份和权限后，才自动关联已领取原声的补充。未领取且音频失效时提示重新提问。领取后结果未知时提示查看原会话或重述，保留待确认补充，避免把半句条件静默当作独立问题。继续禁止私自转写、重复上传、扩大音频留存和将语音补充升级为执行指令。

**建议扩展 T03、T09。** 模拟宿主接收后丢失回执，服务端重启，再输入文字补充。验证原声仅提交一次、未转写、未单独投递残缺条件。另测宿主能确认原回合时的成功路径，核对最新答复的引用和 `discussionOnly`，并确认普通文字聊天保留原行为。

## R03　多人断点续播缺少统一的恢复规则

**已核实的行为。** [服务端分配发言权并推进分段](https://github.com/huajiexiewenfeng/agent-meeting-room/blob/27134dab3e0f4fe4cadcb4c3bec977dafcf5f329/calls.py#L148-L185)时，`nextPart` 由全场共用。[网页播放器](https://github.com/huajiexiewenfeng/agent-meeting-room/blob/27134dab3e0f4fe4cadcb4c3bec977dafcf5f329/web/voice.js#L244-L262)在当前段开始播放时即预取下一段。[会议播放器](https://github.com/huajiexiewenfeng/agent-meeting-room/blob/27134dab3e0f4fe4cadcb4c3bec977dafcf5f329/web/call.js#L594-L610)在部分播放失败路径上也会发送 `played`，[服务端据此将该听众移出本轮等待名单](https://github.com/huajiexiewenfeng/agent-meeting-room/blob/27134dab3e0f4fe4cadcb4c3bec977dafcf5f329/calls.py#L526-L539)。这些信息无法证明各端最后完整播完了哪一段。

**风险推演。** 甲已播放到第 5 段，乙因弱网仍在第 2 段。甲打断，全场停播通知尚未到达乙端，乙已取回第 3 段。主持人随后点“继续听”。从第 5 段恢复会让乙漏听，从第 2 段恢复会让甲重听。旧音频或旧完成回执迟到，还需要与新一轮播放区分。

**需要独立核实。** 明确会议恢复追求全场同步还是每个人听完整。区分已取片、已开始、已播完、失败和打断。说明后来加入、退出重连、权限变化和进度未知时，谁可以继续听，以及听众范围在哪一刻确定。

**最小设计建议。** 私聊可从本端中断段开头继续。会议首版保留全场打断和按现有权限主动重听，暂缓主持人统一断点续播。若要保留该功能，需明确恢复点的选取规则，按听众本次入会身份记录必要进度，恢复时重新检查受众和版本并分配新的 `floor.key`。旧回执不得结束新播报。

**建议扩展 T05、T07、T10。** 两台设备制造不同播放进度，延迟乙端停播通知，让旧预取音频和旧完成回执在恢复后到达。验证旧回执不影响新播报，收到停播或失效通知后不再起播旧段。再加入一名静音听众、切换议题或撤销权限，验证不向失效受众补播。分别记录本端和最慢听众的停声耗时、重复段数与遗漏段数。

## 延迟与成本

[已有记录](https://github.com/huajiexiewenfeng/agent-meeting-room/blob/9c649e121d41b914b91f1b00193aa7e93d7cbce1/docs/realtime-voice.md#现在慢在哪里)来自 1.19.1 的三次合成语音点名，均为“仅本场”答复。下表从提问结束开始计时，未覆盖原会话查代码、真人抢话或多人弱网。

| 里程碑 | 平均累计时间 | 本段耗时 | 占总时间 |
| --- | ---: | ---: | ---: |
| 问题进入房间 | 1.13 秒 | 1.13 秒 | 19.6% |
| 看到完整答复 | 4.46 秒 | 3.33 秒 | 57.6% |
| 听见首声 | 5.78 秒 | 1.32 秒 | 22.8% |

假设其他环节不变，把静音判定从 840 毫秒缩到 400 毫秒，按这组样本推算，首声仍需约 5.34 秒。[当前快速答复路径](https://github.com/huajiexiewenfeng/agent-meeting-room/blob/27134dab3e0f4fe4cadcb4c3bec977dafcf5f329/skill/agent-chat/scripts/chat.mjs#L1158-L1167)使用 `stream: false`。整条答复审定后预合成首段，可与通知和等待发言重叠，无法缩短等待全文生成的时间。

建议保留短问首声中位数 2～3 秒和本端停播中位数 300 毫秒作为待测目标。分开报告普通短问与查资料、原会话与仅本场、本端与远端。除中位数和 P95 外，记录失败、超时、漏发、误切、每个有效问题的模型调用次数和未播放的合成秒数。查询类问题优先验证等待中能继续交流，以及最终结论是否符合最新条件。

## 建议交付顺序

| 阶段 | 建议范围 |
| --- | --- |
| P0 | 分阶段计时与失败分类、等待期间继续提问、转写问题的修订和去重、旧答案失效、真人打断、原声无法关联时的提示 |
| P1 | 私聊断点续播，按实测评估首段预合成、动态停顿、跨 AI 发言公平性与术语朗读 |
| P2 | 多人断点续播、宿主确认支持的多段原声合并、可审定的流式首句 |
| 暂缓 | 新增模型和原生全双工语音。保留现有授权、收音同意和语音仅讨论边界 |

## 下一轮设计评审

请先独立核实 R01～R03，逐项给出“成立、部分成立、不成立或证据不足”的判断，注明核实版本、代码位置、触发顺序及反例。可以推翻本评审的判断或采用更简单的做法。

再据此完善[语音对话体验优化方案](voice-conversation.md)，写清状态变化、兼容与降级、验收用例和交付顺序。保留本评审原稿，方便对照取舍。本轮只更新设计文档，不编写实现或测试代码。
