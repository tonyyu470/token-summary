# Cursor：减少手动接入步骤

本版支持官方 Usage CSV 的本地导入。宿主具备浏览器与下载能力时，可协助用户完成官方网页导出后直接导入，让用户无需自己写命令或寻找插件数据目录；没有浏览器能力时保留文件导入。此流程不等于后台账号同步，仍需取得用户有权使用的真实导出。

## 普通个人用户的默认流程

1. 调用 `access_status(platforms="cursor")`。已有账本且用户只要现有记录报告时直接使用；需要更新时再取得新导出。不要求安装 Cursor CLI。
2. 优先使用用户已打开的官方 Usage 页面；否则从 [Cursor Dashboard Usage](https://cursor.com/dashboard/usage) 进入。按照宿主浏览器工具的规则查看当前页面，不猜按钮选择器或调用隐藏接口。
3. 需要登录或多因素验证时，把浏览器控制权交还用户，由本人完成。无需用户向聊天粘贴密码、Cookie、访问令牌或 API key。不要切换其账号、修改账单/套餐/额度或运行 Agent。
4. 在官方 UI 中选用户所需的日期范围及本人记录，再使用页面的 Export。年度默认从所选年的 1 月 1 日到该年结束日或今天；若已有导出账本，应先了解覆盖范围，不能将不同重叠导出直接相加。没有本人筛选能力或无法判断账号归属时，不把整个团队导出当个人用量。
5. 仅使用下载工具实际返回的文件路径或用户明确指定的路径，调用 `import_platform_usage(platform="cursor",path=...,account=原别名)`。导出若是空文件、未知表头、积分或价格明细，应解释不支持；不要反推 Token。下载未成功或路径不可访问时，说明现状并让用户提供文件路径，不能假装已同步。
6. 导入成功后继续用户的年度总结/出图请求，说明导出范围及是否存在未知日期。重复导入相同快照不会多计；不同重叠快照会拒收并保留旧账本。需要修订完整历史时，可在用户指定的新独立数据目录核验一份完整一致导出，不能删除旧账本或将两份账本相加。

用户已经有导出时可以直接给文件路径。默认专用目录 `<data-dir>/imports/cursor` 会在年度查询刷新时自动读取，且已导入记录会保留；不扫描整个 Downloads，不猜“最新 CSV”，不保存新的任意来源绑定，也不宣称目录里的旧导出会自动更新。目录适合存放相同快照或不重叠的周期导出。

## 其他官方路线的边界

截至 2026-12-07，官方有更自动化的接口，但本版没有启用它们，不能把研究能力写成已经连接：

| 路线 | 能做什么 | 为什么不是默认的个人全部历史入口 |
| --- | --- | --- |
| SDK 官方浏览器登录 + `Agent.getUsage` | 官方登录后读取指定 Agent 的记账 Token | 本地能力按账号灰度；未核验能枚举全部旧 IDE/CLI 会话 |
| Cloud Agents API | 分页列出可访问 Cloud Agents，读取各 Agent 用量 | 只代表可访问云 Agent；不证明包含被删除或本地 IDE 历史 |
| Team Admin billing-items | 授权团队按用户/日期取得带稳定 ID 的 Token 明细 | 需要有权团队管理员、Team key 和具体接口权限，个人 key 不能替代 |
| OAuth Applications | 合作伙伴授权入口 | 目前为选定合作伙伴开放，并非普通 skill 可直接使用的通用连接 |

若用户明确要求接入这些接口，先说明范围与所需官方授权，单独实现和验证。不要让用户直接把密钥粘贴到聊天；不为统计运行 Agent 或触发付费推理；不要把 Cloud/SDK/API 与覆盖相同请求的 CSV 直接相加。

不能把本地 `state.vscdb` 的上下文计数、零占位、费用或套餐百分比当累计 Token。未核验的全历史数据保持未知。

## 官方依据

- [Usage 导出路径](https://forum.cursor.com/t/usage-dashboard-w-pricing/156473)，[历史个人 Usage API 答复](https://forum.cursor.com/t/usage-api-cli-command/160967)。后者发表于 2026-05，只说明当时状态，不能否定后来新增的 SDK/Cloud 能力。
- [SDK 登录和 Agent.getUsage](https://docs.grok.com/build/agents-window/sdk/typescript)、[Cloud API](https://docs.grok.com/build/agents-window/cloud-agent/api/endpoints)。
- [Team Admin API](https://docs.grok.com/build/agents-window/account/teams/admin-api)、[密钥权限](https://docs.grok.com/build/agents-window/security/api-keys)、[OAuth 开放范围](https://docs.grok.com/build/agents-window/security/oauth-applications)。
- [2026-11-30 官方品牌更名公告](https://forum.cursor.com/t/cursor-is-now-grok-build/179623) 解释了当前 Build 文档域名；这里不使用 Grok Chat 或通用模型 API 的用量作为 Cursor 历史。

公开文档已核验；本轮未登录用户 Cursor 账号，未在真实账号中点击导出或调用授权接口。以用户所在版本的实际页面和权限为准。
