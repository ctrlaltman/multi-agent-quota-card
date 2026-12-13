# 多 Agent 额度卡 Skill

把多个 Agent 的订阅额度、模型额度和 API 余额放在同一张卡片上。剩余额度、自动重置、重置卡、订阅到期各有标签，头像帮助识别 Agent。卡片也可显示主控当前由哪个模型执行。

将此仓库复制到支持 `SKILL.md` 的工具的技能目录，保留目录结构。也可以请 Agent 阅读 [SKILL.md](SKILL.md)，先用演示数据排一张卡。

> 用 multi-agent-quota-card 根据合成数据搭一张多 Agent 额度卡。保留每个窗口的单位，把重置卡到期和订阅到期分别写清楚。用字母头像，检查窄屏、零余额和旧数据。

- [卡片设计与字段规范](references/card-design.md)
- [Gemini 与 Codex 互备、DeepSeek 代理故障恢复](references/model-failover-and-recovery.md)
- [合成快照](assets/quota-demo.json)
- [飞书 Card JSON 2.0 静态示例](assets/feishu-card-demo.json)

示例数值、日期和账号均为虚构。接入真实额度时，选择有权读取的来源，并通过自己的账户和展示渠道管理访问权限。
