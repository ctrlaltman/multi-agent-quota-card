# 多 Agent 额度卡

在同一张飞书卡片上查看 Codex 订阅、Gemini 模型窗口、Grok 订阅、DeepSeek API 余额和 TAG 剩余流量。卡片显示上次查询以来的变化，以及各来源可读的重置和到期时间。

![飞书 AI 额度速览实卡截图，包含 Codex、Gemini、Grok、DeepSeek 和 TAG](assets/feishu-quota-screenshot.jpg)

## 安装和查询

将仓库克隆到 Agent 的技能目录，保留目录结构。也可以直接从仓库根目录运行查询脚本。脚本使用 Python 3.9+ 标准库，适用于 macOS 和 Linux。TAG 的 Chrome 读取依赖 macOS。

```bash
git clone https://github.com/ctrlaltman/multi-agent-quota-card.git
cd multi-agent-quota-card
python3 scripts/quota_status.py --card --no-save > /tmp/feishu-quota-card.json
```

默认输出文本，`--json` 输出结构化数据，`--card` 输出飞书 Card JSON 2.0。去掉 `--no-save` 后，查询成功的读数保存至 `~/.local/state/botmux-quota/snapshots.json`。使用稳定且独立的 `--actor`（如 `--actor work`）区分账户配置或查询者。换号时使用新的标识。可用 `--state` 指定状态文件。

| 来源 | 本机配置 |
| --- | --- |
| Codex | 登录 Codex CLI。可用 `CODEX_BIN` 指定可执行文件。重置卡和订阅到期以 CLI 与本机登录能读到的数据为准。 |
| Gemini | 登录 Google Antigravity CLI，确认 `agy usage --json` 可用。可用 `ANTIGRAVITY_BIN` 指定可执行文件。 |
| Grok | 登录支持 `grok agent stdio` 的 Grok CLI。可用 `GROK_BIN` 指定可执行文件。 |
| DeepSeek | 设置 `DEEPSEEK_API_KEY`，或用 `DEEPSEEK_API_KEY_FILE` 指向权限为 `600` 的密钥文件。默认密钥文件路径为 `~/.config/botmux-quota/deepseek-api-key`。 |
| TAG | 在 macOS 的 Chrome 登录 TAG 用户中心，允许「来自 Apple 事件的 JavaScript」。将 `OPENCLASH_SSH_HOST` 设为可通过非交互 SSH 访问的 OpenClash 路由器地址或别名。 |

TAG 从用户中心读取流量，以 OpenClash 配置中的订阅信息核对账户。账单接口、登录态或依赖不可用时，对应区块会显示原因。密钥与额度历史应留在本机。

## 在飞书中使用

由自己的飞书应用发送脚本输出的卡片 JSON。[SKILL.md](SKILL.md) 说明了如何核验请求者身份、校验卡片并通过 `lark-cli` 回复。使用截图中的头像布局时，先由发送卡片的飞书应用上传有权使用的头像，再设置 `FEISHU_CODEX_IMAGE_KEY`、`FEISHU_GEMINI_IMAGE_KEY`、`FEISHU_GROK_IMAGE_KEY` 或 `FEISHU_DEEPSEEK_IMAGE_KEY`。各服务也可独立使用纯文字区块。

## 演示和扩展

可将 [飞书静态卡片](assets/feishu-card-demo.json) 放入搭建工具预览，也可用 [合成快照](assets/quota-demo.json) 调整版式。

- [卡片设计与字段规范](references/card-design.md)
- [Gemini 与 Codex 互备、DeepSeek 代理故障恢复](references/model-failover-and-recovery.md)

脚本沿用本地 Python 查询实现。Codex 和飞书部分分别依据 [Codex Quota 的 App Server 调用](https://github.com/1larity/codex-quota/blob/public/lib/appserver.js) 和 [飞书 Card JSON 2.0 校验器](https://github.com/lageev/feishu_msg_card_skill/blob/main/scripts/validate_card.py) 核对协议与结构。
