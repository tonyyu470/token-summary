# 首次使用：访问与授权

安装 token-summary 技能不等于登录各个平台。普通使用者无需完成插件发布者的开发者认证。本插件复用 Codex 官方登录，或读取用户提供的本地用量记录；不提供跨平台账号绑定页。

## 先判断需要哪一种访问

| 平台与任务 | 首次需要什么 | 插件内是否需要新增授权 |
| --- | --- | --- |
| Codex 账号累计、本周与峰值日 | 可调用的官方 Codex CLI，已有适用于 ChatGPT 账号服务的登录，查询时可联网 | 复用官方登录；未登录时由用户完成 `codex login` |
| Codex 本机记录统计 | 可读取所选 `CODEX_HOME` 中的会话记录 | 不需要账号累计权限；未登录、API key 模式或缺少 CLI 均不阻止本机记录统计 |
| WorkBuddy 已记录范围 | `~/.workbuddy/projects`、`~/.workbuddy-ai/projects` 中的兼容 transcript JSONL，或用户指定的兼容文件 | 无新增 OAuth；只需本地文件访问 |
| TRAE 已记录范围 | 用户有权使用的官方企业用量 JSON，或兼容的明文 `chat_turn` SQLite 快照 | 本地导入无新增授权；获取企业导出可能需企业角色与平台侧 `statistics:read` 权限 |
| Cursor 已记录范围 | 官方 Dashboard 的 Usage 页导出的 CSV | 导出时由用户登录 Cursor；本插件不需要 OAuth、API key 或 Cursor CLI 登录 |

Codex 官方区分 ChatGPT 登录与 API key 登录，并提供 `codex login status` 查询当前认证方式；本插件的 API key 限制仅针对 ChatGPT 账号累计查询，不限制本机文件统计。[Codex 认证说明](https://learn.chatgpt.com/docs/auth)

WorkBuddy 官方用量页面说明了登录官网后查看套餐与积分明细的入口；这些积分不会被本插件换算为 token。本插件的 transcript 读取是本地文件能力，并非连接官网用量 API。[WorkBuddy 用量说明](https://www.workbuddy.cn/docs/workbuddy/Usage)

TRAE 企业用量接口明确要求 `statistics:read` 和 Bearer 访问令牌；凭据、角色和令牌的获取与保管均由用户或管理员在平台侧处理，插件只接收导出的数据文件。[按成员查询用量明细](https://docs.trae.cn/enterprise_query-usage-details-by-member?lang=zh)、[TRAE 企业鉴权](https://docs.trae.cn/enterprise_authentication?lang=zh)

Cursor 社区官方支持回复给出的导出路径是 Dashboard > Usage > Export，包含逐请求明细。当前插件只支持这一 CSV 数据路线，不推断其他登录或 API 能力。[Cursor CSV 导出说明](https://forum.cursor.com/t/usage-dashboard-w-pricing/156473)

## 技能首次使用步骤

1. 首次使用、切换平台或数据目录、访问状态不明时，调用 `access_status(platforms=...)`。CLI 对应 `access-status --platforms ...`。只检查用户选择的平台；`all`/`auto` 会列出所有支持平台，缺失项不代表必须安装。
2. 简要说明所选平台的数据路线和需要用户完成的步骤。只读检查不执行登录、退出登录、安装、导入或同步，不读取凭据文件、浏览器 Cookie、系统钥匙串或第三方认证缓存。
3. **Codex 账号查询**：`ready` 时继续实际账号查询；它仅表示识别到登录方式，不保证账号权限、网络或服务端接口一定可用。`login_required` 时，请用户在插件配置的同一 `CODEX_HOME` 下自行运行官方 `codex login` 并完成浏览器登录。`api_key_unsupported` 时解释账号累计不受支持，仍可继续本机统计；不要求用户粘贴 key，也不替用户改登录模式。`unknown` 时先排查官方 CLI 的状态、访问权限与版本，不能把命令错误或超时说成“未登录”。`cli_missing` 只影响账号查询，不强制安装才能继续其他工作。
4. **WorkBuddy**：有可读本地 transcript 时直接使用；其他位置用 `import_platform_usage(platform="workbuddy", path=...)` 指定文件、项目目录或安装数据根目录。已持有兼容记录无需登录官网或安装 WorkBuddy。没有记录时再说明来源要求；不要索取账号密码或创建 OAuth 流程。
5. **TRAE**：用 `import_platform_usage(platform="trae", path=...)` 指定官方企业 JSON 或明文 SQLite 快照；也可将导出放入插件数据目录的 `imports/trae`。企业数据由有权限的用户或管理员先在官方平台获取；插件不接收 `app_secret`、Bearer token 或其他凭据，不自动调用企业 API、不解密本地数据库。不要把不同来源的重叠快照混合累计。
6. **Cursor**：按 [便捷接入步骤](cursor-connect.md) 优先利用宿主已有浏览器与下载能力协助官方网页导出，再调用 `import_platform_usage(platform="cursor", path=...)`。没有浏览器能力时，由用户提供 CSV 路径；也可放入插件数据目录的 `imports/cursor`。仅导入用户有权使用的导出，不读取本机认证库、不提取 Cookie，不为 CSV 导入安装或登录 Cursor CLI。官方按 Agent 的 SDK/Cloud 用量接口不代表全部 IDE 历史，团队 API 需要相应角色；本版未实现这些直接 API 数据源。
7. 用户完成必要步骤后，重新检查并继续原先请求的统计或分享图。已有兼容导出或已导入账本可直接使用；无需要求每台电脑都安装源应用。一个可选平台缺失时继续其他平台，并明确其缺口。未知用量保持未知，不能填零或用已记录范围冒充账号累计。

## 检查结果的含义

`access_status` 返回 `read_only=true`、逐平台 `platforms` 和提示 `warnings`。每个平台包含 `status`、`access_mode`、`source_available`、`source_validation`、`next_steps`。

- Codex 的 `status` 仅为 `ready`、`login_required`、`api_key_unsupported`、`unknown`、`cli_missing`。命令原文、账号邮箱、工作区标识与密钥片段均不返回、不打印。通过官方 CLI 状态识别已存在的访问令牌或工作负载身份时，同样不会读取或收集令牌。
- 外部平台的 `status` 为 `ready`、`source_required` 或 `unknown`。`source_available=true` 仅表示找到可读的候选文件或已导入记录。`source_validation="not_checked"` 表示尚未校验文件内容，必须由正式导入器验证；`previously_imported` 表示本地账本已有记录。不可读或正在变更的数据不能被判定为没有数据。
- 此检查不证明历史完整，不读取实际账号用量，也不将 token 换算为账单或剩余额度。

以上平台入口与说明核验于 2026-12-07；以当前官方页面为准。Codex 状态分类还参照了[官方 CLI 登录实现](https://github.com/openai/codex/blob/main/codex-rs/cli/src/login.rs)。
