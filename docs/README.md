# 文档导航 (`docs/`)

本目录保留 OntoLens（格物镜）的 10 篇核心架构、协议、评测与运维文档；快速离线体验请先看根目录 [START_HERE.md](../START_HERE.md)。

## 架构与规则

| 文档 | 内容 |
| --- | --- |
| [02-rules.md](02-rules.md) | 7 类合规核验规则定义与裁决优先级 |
| [03-architecture.md](03-architecture.md) | 三层解耦架构（编排交互、本地确定性内核、不可变证据存储） |
| [12-data-contract.md](12-data-contract.md) | 六类台账字段契约、`SHA256` 原文绑定与只增不改约束 |
| [34-human-review-workflow.md](34-human-review-workflow.md) | `needs_review` 缺件停判与 `append-only` 人工复核流转 |

## 集成与部署

| 文档 | 内容 |
| --- | --- |
| [17-nexent-package.md](17-nexent-package.md) | ModelEngine Nexent 三层 Skill × 8 个只读 MCP 工具集成说明 |
| [23-model-protocols.md](23-model-protocols.md) | 可插拔决策模型（通用结构化协议 / OpenAI / Anthropic / JEV）适配边界 |
| [36-source-layout.md](36-source-layout.md) | 源码发布白名单目录规范与运行目录隔离约束 |
| [38-operational-deployment.md](38-operational-deployment.md) | 业务工作区部署、四角色 RBAC、冷备迁移、Docker 与反代配置 |

## 评测与校验

| 文档 | 内容 |
| --- | --- |
| [32-evidence-export-verification.md](32-evidence-export-verification.md) | 独立 JSON 证据包格式与脱离数据库离线重算校验 |
| [42-evolution-evaluation.md](42-evolution-evaluation.md) | 本体进化 `v1`（96 条）与 `v2`（30 题非对称基准 `27/30`, 高危 `0/11`）完整协议 |
