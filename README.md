# token summary

把 AI 创作留下来，生成你的年度总结与分享图。

支持 Codex、WorkBuddy、TRAE 和 Cursor 的已核验数据来源，提供**唱片、邮票、回声**三种可选设计。免费使用，在本机运行。

## 安装

在 Codex 中发送：

> 请使用 skill-installer，从 https://github.com/tonyyu470/token-summary/tree/main/skills/token-summary 安装 token-summary。

这个目录包含完整的 skill、运行脚本、字体和依赖清单，可单独安装。安装后下一轮聊天即可使用。已有同名 skill 或插件时，请先选择要保留的版本，避免重复入口。

也可从 [Releases](https://github.com/tonyyu470/token-summary/releases/latest) 下载 `token-summary-1.5.0-skill.zip`，将里面的 `token-summary` 文件夹放入宿主的 skills 目录。Codex 的 skill-installer 默认安装到 `$CODEX_HOME/skills`，未设置时为 `~/.codex/skills`。

需要 macOS 或 Linux、Python 3.11+，以及能够执行本地命令的宿主。首次生成图片时，skill 会指导安装固定版本的依赖到独立虚拟环境；不会修改系统 Python 包。当前未支持 Windows 或纯云端执行。

## 使用

```text
用 $token-summary 生成我的 AI 创作年度总结，使用邮票风格。
用 $token-summary 检查 Codex、WorkBuddy、TRAE 和 Cursor 的接入状态。
用 $token-summary 导入这份 Cursor 用量 CSV，然后生成回声风格的分享图。
用 $token-summary 分析我本周的 Codex 用量和最高用量任务。
```

一次年度出图生成三张 1080×1440 PNG、同一份 JSON，以及可离线使用的 HTML 预览。预览中可以切换样式、选择年度代表作并下载。

| 风格 | 名称 | 参数 |
| --- | --- | --- |
| 唱片 | 灵感有回响 | `rhythm` |
| 邮票 | 把想法慢慢收藏 | `collection` |
| 回声 | 想法的回声 | `echo` |

年度总结包含可取得的账号累计 Token、年度用量、有记录的活跃天数与连续天数、年度代表作候选、三个工作主题关键词。原始 Codex 报告另保留本周用量、峰值日、最高用量任务和可核实运行时长。

## 平台接入与统计范围

| 平台 | 当前支持的数据来源 | 登录或授权 | 范围 |
| --- | --- | --- | --- |
| Codex | 官方 `account/usage/read` + 本机任务记录 | 复用用户已登录且兼容该接口的 Codex CLI | 账号累计来自官方统计；任务、关键词和时长来自已有本机记录 |
| WorkBuddy | 兼容的本机 transcript JSONL | 文件访问权限，无额外 OAuth | 已记录用量，不代表账号全部历史 |
| TRAE | 中国企业版官方 JSON 导出、兼容明文 `chat_turn` SQLite 快照 | 企业导出由用户或管理员完成；本 skill 不收取访问令牌 | 导出范围；整会话快照不推算为年度或日用量 |
| Cursor | 官方 Dashboard Usage CSV | 用户在官方页面登录和导出 | CSV 覆盖范围；不推算任务、代表作或关键词 |

Cursor 接入可由具备浏览器与下载能力的宿主协助完成：打开官方用量页 → 用户登录 → 协助导出 → 导入实际下载文件。新增用量仍需更新导出，本版未启用 SDK、Cloud 或团队 API 自动同步。详见 [Cursor 接入流程](skills/token-summary/references/cursor-connect.md)。

**账号累计与导入记录分别列示。** 缺失累计不会用本机记录冒充，也不会显示为已验证的零。多平台只有全部选定账号都取得核验值时，才展示完整累计。重复快照去重；Cursor 不同且重叠的 CSV 导出会拒收，避免重复计算。

WorkBuddy、TRAE、Cursor 格式通过公开规范和合成样本验证，未覆盖所有实机版本。Token 不是账单、金额或剩余额度；运行时长包含等待，不等于人工工作时间。

## 隐私

- 本机账本和报告默认保存在 `$CODEX_HOME/token-summary`，未设置时为 `~/.codex/token-summary`。可通过 `TOKEN_SUMMARY_DATA_DIR` 指定位置。
- 默认隐藏原始任务标题；关键词来自任务标题的工作主题匹配，不是完整对话分析。
- 不读取密码、Cookie 或凭据文件，不上传原始任务日志，不自动发布分享图。汇总结果会返回当前聊天。
- Codex 官方账号查询需要联网；首次依赖安装会下载公开 Python 包。图片由本机渲染。
- GitHub 包不包含作者的真实报告、任务记录或账号数据。

## 本地命令

在仓库根目录执行：

```sh
python3 skills/token-summary/scripts/setup_runtime.py
python3 skills/token-summary/scripts/token_summary.py access-status --platforms all
python3 skills/token-summary/scripts/token_summary.py year-share --platforms auto --theme collection
```

`--codex-home`、`--data-dir` 是全局参数，放在子命令前；`--no-refresh` 只跳过本机日志刷新，不跳过 Codex 官方账号查询。详见 [SKILL.md](skills/token-summary/SKILL.md)。

## 开发与打包

```sh
python3 skills/token-summary/scripts/setup_runtime.py
~/.codex/token-summary/runtime-v1/bin/python -m unittest discover -s tests -v
python3 scripts/build_release.py
```

1.5.0 的 178 项测试覆盖计数、去重、隐私、接入状态、CLI/MCP 协议及图片边界。修改运行环境位置时，请用对应虚拟环境的 Python 执行测试。

字体附带 OFL 许可及来源说明：[Noto Sans SC](skills/token-summary/assets/fonts/OFL.txt)、[Libre Baskerville](skills/token-summary/assets/fonts/LibreBaskerville-OFL.txt)。平台标识仅用于注明统计来源，详见[素材来源](skills/token-summary/assets/brands/README.md)。本项目为独立工具。

问题反馈请使用 [GitHub Issues](https://github.com/tonyyu470/token-summary/issues)。发布说明见 [CHANGELOG](CHANGELOG.md)。
