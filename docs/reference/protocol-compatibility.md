# Codex 协议兼容性

[文档目录](../README.md) · **简体中文** / [English](protocol-compatibility.en.md)

Codex 的 rollout、SQLite 和结构化日志属于上游内部实现。CodexDeck 通过生产环境读取器与保守回退机制兼容已观测到的记录族，不承诺未来所有 Codex 版本都维持稳定的内部 Schema。

## 已验证滚动窗口

仓库维护两个带标签的夹具窗口：

- 当前已验证夹具次版本：Codex CLI `0.145.x`；
- 上一已验证夹具次版本：Codex CLI `0.144.x`。

这里的“当前”指仓库当前验证的夹具窗口，不一定对应上游最新发布版。每个窗口都要通过生产环境的增量 rollout 读取器、规范化器、重放器、SQLite 读取器、状态机和终端关联存储的完整验证。

`codexdeck doctor` 会报告实际观测到的 CLI 版本、已知/未知记录族计数、Schema 能力以及仓库已验证的夹具次版本。

## 记录族注册表

已知记录族必须有单一的生产代码归属者以及至少一个匿名化夹具。纯诊断处理器可以对未知结构计数或做摘要，但不得宣称生命周期或归属。计数器具有有界基数，并配有显式的 `other` 桶。

## 新增上游结构流程

1. 记录产生该样本的 Codex CLI 版本。
2. 将样本精简为最小结构化记录。
3. 移除正文、路径、端点、ID、凭据与本地项目名。
4. 在修改规范化器前，先将其加入兼容性清单。
5. 裁定该结构对生命周期、待处理交互、终端及不确定性的影响。
6. 用生产环境的增量/分块读取器（含半行读取）重放验证。
7. 补充下游快照与机器输出预期。
8. 更新记录族归属与滚动窗口文档。

禁止在引擎层或展示层添加临时字符串匹配。

## 兼容性策略

各机器输出面的 Schema 版本独立管理：

- 核心 JSON/NDJSON（`codexdeck monitor --format json|ndjson`）：`schema_version: 1`；
- 诊断报告（`codexdeck doctor --format json`）：`doctor_schema_version: 2`；
- 单会话导出（`codexdeck export --session ...`）：`export_schema_version: 3`。

带有明确隐私边界与大小上限的可空新增字段可沿用当前 Schema 版本；删除字段、重命名字段、变更字段类型或可空性，或改变字段语义，都必须递增对应的 Schema 版本号。

自 CodexDeck `1.0.0` 起，机器输出契约在 `1.x` 系列版本内保持向后兼容，不会引入未公告的破坏性变更；任何破坏性 Schema 调整都必须递增相应 Schema 版本号并在发布说明中明确列出。重放清单属于仓库测试资产，而非公开 API。

## 报告兼容性问题

提交问题时请附上 CodexDeck 版本、Codex CLI 版本、受影响的命令/输出面，以及经过人工复核脱敏的 `codexdeck doctor --format json` 摘要。切勿附加原始 rollout 文件、终端输出正文、令牌、端点或未脱敏的 Home 路径。
