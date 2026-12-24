<div align="center">

# CodexDeck

**非侵入式 Codex CLI 终端观测与多 Home 管理看板。**

**简体中文** · [English](README.en.md)

![Version](https://img.shields.io/badge/version-1.3.0-2563eb?style=flat-square)
![Platform](https://img.shields.io/badge/-Linux-334155?style=flat-square)
[![License](https://img.shields.io/badge/license-MIT-16845b?style=flat-square)](LICENSE)

[核心特点](#核心特点与差异) · [四个页面](#四个页面) · [安装](#安装) · [文档导航](#文档导航)

</div>

> [1.3.0 更新日志](CHANGELOG.md#130) · [Persistent 续跑](docs/homes-and-rotation.md) · [共享会话可见范围](docs/sessions-and-maintenance.md)

CodexDeck 面向同时运行多个 Codex CLI 终端的开发者：无需改变原有的终端与启动习惯，在一个看板里就能看清各工作区会话是在跑测试、等待审批还是遇到网络阻塞；安装可选管理组件后，还可以管理多个独立账号目录（Home）、在额度用尽时自动切换账号续接对话，并安全预览维护操作。

## 核心特点与差异

- **不接管终端，也不代理流量**：相比 PTY 包装器或网络中间层，CodexDeck 不附着或重写伪终端、不劫持已有窗口、不解密或转发 API 流量，也不会替换原生 `codex` 二进制文件。日常继续用原来的终端、tmux 或 SSH，关闭看板不影响正在运行的会话。
- **基于多源证据区分真实状态**：单靠进程存活或输出静默很容易把“安静跑测试”误判成卡死。CodexDeck 组合协议阶段、进程状态、已保存的命令输出、套接字流进展和 SQLite 元数据，把“等待审批”“工具执行中”“等待上游响应”和“确认网络阻塞”区分开来。
- **多 Home 隔离与自动续接**：简单的 `CODEX_HOME` 切换脚本只改变新启动的进程，额度用尽后仍需手动重开。CodexDeck 为每个账号目录（Home）隔离登录态、配置、额度和索引，同时共享会话正文；配合 `codexdeck auto`，在额度耗尽时按组内顺序恢复原对话（自动对齐跨账号的会话数据库索引、延续原有任务目标 Goal 并检查子代理状态），不影响其他终端窗口。
- **预览先行的会话库与守护清理**：比对直接 `pkill` 或手工删文件的脚本，F3 会话库按工作区组织父子线程树并对共享会话去重，将 24 小时内的空会话单列保护；索引对齐与清理操作默认先预览范围，写入前复核线程锁和活跃客户端。
- **双版本模块化与可脚本化输出**：监控核心可独立运行（Python 3.10+），提供 `monitor --once --format json`、`--watch --format ndjson`、`doctor` 与 `export`；完整管理版（Python 3.11+）作为可选包提供 F2–F4 与共用同一后端的轻量命令行。

> CodexDeck 是独立开源项目，与 OpenAI 无隶属关系。请仅将获准共用会话的 Home 放入同一组。续接时，对话内容可能发送到目标工作区。请遵守账号与工作区的使用限制，勿用轮换规避限额。

## 四个页面

| 页面                        | 主要用途                                                                                                         |
| --------------------------- | ---------------------------------------------------------------------------------------------------------------- |
| **F1 · 运行**        | 只读查看工作区会话、动态时间线、命令输出与子代理，按 `!` 定位待处理请求，按 `y` 复制来源终端线索             |
| **F2 · Home 与轮换** | 查看 5 小时与每周额度、按需唤醒（发送轻量 `hi` 提前开启新 5h 窗口）、创建和切换独立 Home 并管理轮换组          |
| **F3 · 会话库**      | 按工作区检索历史对话与父子关系，复制恢复命令，或单列检查与预览清理空会话                                         |
| **F4 · 维护**        | 在「共享配置」对照各 Home 的设置、复制预设或预览修改。在「维护工具」同步会话、对齐索引、回收存储或停止空闲服务。 |

## 安装

CodexDeck 支持原生 Linux 和 Windows 上的 WSL 环境，暂不支持在 Windows 或 macOS 上原生运行。

请使用运行 Codex 的同一用户安装。使用 WSL 时，请在同一发行版内安装；通过 SSH 使用时，请在远端主机安装。

监控版需 Python 3.10+ 与 `ps`（安装 `ss` 可补充套接字观测）；完整版需 Python 3.11+、`ps` 与官方 `codex` CLI。

以下命令安装 GitHub 上最新的正式版。

```bash
curl -fsSL https://raw.githubusercontent.com/Telecaster2147/CodexDeck/main/install.sh -o install.sh
sh install.sh
```

安装脚本从 GitHub Release 下载 wheel 并校验 SHA-256后装入用户隔离环境，默认将命令链接到 `~/.local/bin`。双语向导会检测环境、展示变更清单并询问是否继续。自动化安装可加 `--yes`。本地 wheel 离线安装、`uv` 源码安装、可选 Bash 接管（`--wrap-codex`）、升级与卸载方式见[安装与入门](docs/getting-started.md)。

完整版在同一入口提供 `codexdeck auto`（启动与续接）、`codexdeck sessions`（会话库）和 `codexdeck clean`（空闲服务维护）。原有命令行入口仍可使用。[CLI 参考](docs/cli-reference.md)

离线安装时，请将校验文件（如 `codexdeck-1.3.0-py3-none-any.whl.sha256`）与对应的 wheel 放在同一目录。

## 安全边界

- **监控保持只读**：F1 看板、`monitor`、`doctor` 与 `export` 不向会话写入输入、不发送进程信号、不改写 Codex 文件，且在 JSON 与导出报告中省略终端输出正文。
- **管理操作显式触发**：F2–F4 与管理命令作用于当前用户的 Home 和共享会话库。会话合并、索引对齐和维护清理默认预览，命令行加 `-e` / `--execute` 才会执行。
- **分享前检查**　诊断和导出报告可能包含本地路径、命令参数或未识别的令牌。公开前请手动脱敏，切勿上传 `auth.json`、`.env` 或私人会话日志。

## 使用前请注意

- **登录与凭证**　登录和凭证存储由原生 Codex 管理，额度查询通过其 App Server 完成。CodexDeck 会在本地保存额度快照和轮换记录，并在执行同步或清理时直接更新配置、会话文件或 SQLite 数据库。
- **额度与唤醒**　看板显示上次查询结果，查询失败时可能保留旧值。同一账号在多个 Home 登录不会增加实际额度。F2 的 `w`、`W` 和命令 `codex-a quota` 可能向符合条件的 Home 发送真实的 `hi` 并消耗额度。只想查额度时，在 F2 按 `r` 查当前标签，按 `R` 查选中行。
- **共享会话可见范围**　默认开启自动会话同步。使用 `codex-auto resume` 或已接管的 `codex resume` 时，受管列表可以显示同一共享库内其他账号的会话。运行 `codex-a session-sync off` 可恢复原生账号筛选。已共享的正文文件仍然共享。
- **跨账号续接**　共享会话在另一个 Home 续跑时，对话内容可能发送到目标账号所在的工作区。请只将获准共享内容的 Home 放进同一轮换组。切换账号后，同一会话可能无法复用先前的提示词缓存，导致额度消耗加快。长会话可尝试降低上下文上限，或适时使用 `/compact` 压缩上下文。
- **配置同步**　自动同步默认关闭。F4 批量同步覆盖所有受管 Home，包括组外成员。预设里的私人提示词和已同步字段的删除都可能传播，确认前请核对来源和目标。
- **磁盘占用**　会话正文可以共享，但每个 Home 仍有独立的 SQLite 索引和分页历史。含图片的长会话尤其占空间，全量补齐子代理历史还会增加同步耗时。可用 `codex-s history-stats` 查看各 Home 的占用。
- **清理与备份**　删除共享会话可能影响多个 Home。执行前请核对预览中的受影响范围并备份重要会话。若维护操作提示占用，请先退出相关客户端。删除记录后，SQLite 文件可能不会立即缩小。
- **重连与退出**　自动切换 Home 时，支持重连的原生窗口可保留 Tab 队列和草稿。彻底退出 CLI 后，`codex resume` 无法找回这些未发送的内容。

## 文档导航

| 主题                      | 简体中文                                                                         | English                                                                               |
| ------------------------- | -------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------- |
| 全部文档目录              | [文档目录](docs/README.md)                                                        | [Documentation Portal](docs/README.md)                                                 |
| 安装、升级与卸载          | [安装与入门](docs/getting-started.md)                                             | [Getting Started](docs/getting-started.en.md)                                          |
| F1 监控、快捷键与导出     | [使用指南](docs/guide.md)                                                         | [User Guide](docs/guide.en.md)                                                         |
| Home 管理与账号轮换       | [Home 与轮换](docs/homes-and-rotation.md)                                         | [Homes &amp; Rotation](docs/homes-and-rotation.en.md)                                  |
| 会话库、空会话与维护      | [会话与维护](docs/sessions-and-maintenance.md)                                    | [Sessions &amp; Maintenance](docs/sessions-and-maintenance.en.md)                      |
| 命令行、退出码与 XDG 路径 | [CLI 参考](docs/cli-reference.md)                                                 | [CLI Reference](docs/cli-reference.en.md)                                              |
| 版本发布说明              | [1.3.0 发布说明](https://github.com/Telecaster2147/CodexDeck/releases/tag/v1.3.0) | [1.3.0 Release Notes](https://github.com/Telecaster2147/CodexDeck/releases/tag/v1.3.0) |

遇到问题可先运行 `codexdeck doctor` 检查环境，或在 [GitHub Issues](https://github.com/Telecaster2147/CodexDeck/issues) 反馈。

## 许可证

[MIT](LICENSE)
