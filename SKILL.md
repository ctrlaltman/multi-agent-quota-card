---
name: multi-agent-quota-card
description: 查询 Codex、Gemini、DeepSeek、Grok 与 TAG 额度并生成飞书卡片。适用于当前额度、查余额、TAG 流量，以及设计多 Agent 额度卡、故障状态展示或脱敏演示。
license: MIT
---

# 多 Agent 额度只读卡片

## 查询并回复飞书卡片

1. 使用飞书会话提供的已验证 `open_id` 识别请求者。仅在部署方已授权该请求者和会话受众查看相关账户的额度时查询和回复。使用已配置的稳定 `--actor` 标识保存比较记录，每个账户配置使用独立标识。
2. 从技能目录运行 `python3 scripts/quota_status.py --actor <标识> --card`。预览或验证时加 `--no-save`。[README](README.md#安装和查询) 列出了各来源的依赖和配置方法。
3. 使用 `lark-cli skills read lark-im` 和 `lark-cli skills read lark-im/references/card/lark-im-card-create.md` 核对发送流程。确认输出是可解析的 Card JSON 2.0，包含五个额度区块。先对发送命令执行 `--dry-run`。
4. 用 `lark-cli im +messages-reply --as bot --msg-type interactive --content <卡片JSON> --message-id <目标消息ID>` 回复。群话题用根消息 ID 并加 `--reply-in-thread`。普通群聊和私聊用查询消息 ID。发送成功以返回的 `message_id` 为准，结果不明时先检查回执和原会话。

Gemini 显示 Antigravity 模型共享窗口。DeepSeek 读取开放平台 API 余额。TAG 通过已登录的 Chrome 用户中心读取流量，并与路由器订阅核对账户。登录失效或读取失败时展示当前查询状态。如需重新登录，请由用户在本机完成。

## 设计额度卡

服务商适配器读取经授权的额度数据，按白名单生成标准快照，再由渲染层输出卡片。接入前确认每个来源支持的计量口径和账户范围。参阅[字段和版式](references/card-design.md)，用[合成快照](assets/quota-demo.json)先跑通展示。飞书接入可对照 [Card JSON 2.0 示例](assets/feishu-card-demo.json)。

## 数据与展示规则

- **分桶独立。** 分别呈现订阅额度、模型额度和 API 钱包，保留各自原有单位。
- **窗口与变化。** 展示剩余额度的单位、周期窗口及观察时间，短窗与周窗并排或堆叠排布。同一账户、同一桶在同窗内的变化以百分点表示，确认周期一致后再计算变化。
- **独立标签。** 自然重置时间、重置卡库存及最近一张卡的到期日、订阅权益截止日分别使用独立标签。
- **状态区分。** 明确区分真实为 0、未知、尚未采集、来源报错与旧快照；无权限时遮盖旧值，暂不可读时按照已设定的新鲜度和权限显示旧数据或暂无数据。
- **严格只读。** 重置卡仅展示已确认的可用张数与到期时间。

## 互备和故障状态

需要显示 Gemini 主控、Codex 接管或 DeepSeek 处理代理故障时，从控制器和维修回执读取已核验状态。额度快照记录读数，运行状态以执行回执为准。参阅[互备和故障恢复](references/model-failover-and-recovery.md)。

## 美工规范

主数字优先阅读，头像用于识别身份，统一裁切尺寸与留白。可为公开演示使用原创图形、字母占位或纯文字。颜色区分必须搭配文字说明，并保持适当对比度。

## 安全与脱敏边界

可用合成快照和授权素材制作公开演示。发布实卡截图前，确认拥有截图中数据与素材的发布权限，并检查文件和发布历史。认证由读取适配器在本地处理，渲染输入仅保留展示字段。检查零余额、查询失败、换账号、已重置和头像缺失时的卡片表现。
