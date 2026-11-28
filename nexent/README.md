# 格物镜 · OntoLens Nexent 编排模板

本目录按华为 ModelEngine Nexent 官方导出格式整理，包含 Agent 模板与三层渐进式 Skill 子包。导入后需绑定本地 `ontolens-local` MCP 服务与模型配置，不能在无本地服务下声称完成联调。

## 目录结构

| 文件 | 用途 |
| --- | --- |
| `agent.json` | `ontolens_compliance_review` 智能体模板（`model_ids` 默认留空，按部署实际绑定） |
| `mcp-service.local.json` | Nexent 与本机工作台同机运行时的 MCP 注册模板 |
| `mcp-service-docker.json` | Nexent 运行在 Docker 容器中时连接宿主机的 MCP 模板（需配置 `ONTOLENS_MCP_TOKEN`） |
| `skills/ontolens-intake/SKILL.md` | 一阶：收齐六要素、拒绝自填授权、同组合限单轮收敛 |
| `skills/ontolens-evidence/SKILL.md` | 二阶：图谱路径与原文摘录检索，严格透传 `source_id` / `SHA256`，缺件即停 |
| `skills/ontolens-decision/SKILL.md` | 三阶：调用 `decision_check` 原样输出裁决，拿到 `ready` 立即停判，含候选只读门控 |

## 接入步骤

本地已配置演示环境可直接运行根目录 `start-demo.ps1`。首次接入合成演练工作台的顺序如下（正式业务库请按 [部署指南](../docs/38-operational-deployment.md) 启用账户认证）：

1. 启动合成工作台（`http://127.0.0.1:8765/api/status` 返回 `mode=synthetic_demo`）：
   ```powershell
   $env:ONTOLENS_WORKSPACE_MODE = "synthetic"
   .\start-workbench.ps1
   ```
2. 在 Nexent MCP 仓库添加 `mcp-service.local.json`（容器化时换用 `mcp-service-docker.json`），先扫描工具再导入 `artifacts/ontolens-nexent-agent.zip`（含完整 3 个 Skill 子包）。
3. 在工具页依次验证 8 个受限只读工具：`asset_recognition`、`evidence_lookup`、`graph_query`、`candidate_suggestions`、`candidate_review`、`decision_check`、`evidence_review`、`evidence_rerank_jev`。其中 `evidence_review` 为可插拔决策模型中性引用核对入口（通过 `ONTOLENS_DECISION_PROVIDER` 适配通用结构化协议或可选 JEV），`evidence_rerank_jev` 为 JEV 兼容入口；二者 MCP 入口均默认坚守离线只读核对，不隐式发外网请求。
4. 仅展示 `decision_check` 返回的结构化裁决；遇到 `needs_review` 或工具异常时，严禁模型自行猜测四种业务决定。

## 实测基线与约束

- `gpt-6.1-sol` 在 `ALLOW` / `DENY` / `needs_review` 三类真实编排中产出 **15 条**成功工具收据，38 个 MCP 文件与冻结源码逐字节匹配；`skills/*/SKILL.md` 已完成单轮收敛与停判条件加固（契约测试见 `tests/test_nexent_trace.py` 与 `tests/test_nexent_package.py`）。
- 团队安全红线：Agent 不提供任何危化品配制、反应或使用指导；全部规则发布、回滚、SQL 读写与物理出库操作均不向 MCP 工具暴露。
