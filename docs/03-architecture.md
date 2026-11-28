# OntoLens 架构说明

版本：`v0.5.0rc2`（更新日期：2026-11-27）。系统基于 FastAPI、SQLite、确定性 Python 核验内核与原生前端工作台构建。生成模型提出受约束本体增量候选，可插拔决策模型辅助证据排序与引用复核，Nexent 通过版本锁定的 MCP 工具链编排核验任务。部署规范见[部署指南](38-operational-deployment.md)，前端视觉与交互合同见[设计规范](../design.md)。

## 数据闭包与确定性裁决

六类台账（`people`、`chemicals`、`lots`、`cabinets`、`issues`、`rules`）导入时同时留存原始字节、规范化事实、SHA256 摘要与行定位；所有导入与本体演进均先形成候选版本，经结构、引用、日期区间与影响预览校验后由管理员显式发布。发布与回滚通过 `expected_active` 执行乐观并发控制，拒绝覆盖未同步的活跃快照。历史核验记录永久绑定发生时的 `version_id` 与来源闭包。

领用申请仅包含申请人、批次、柜位、数量、单位与核验日期。人员授权、有效培训及同日已领类别全部由服务端可信快照查询注入，申请方无法伪造“已授权”字段。`decision_check` 调用 `ontolens.checker` 作为唯一业务决定来源；资料缺失、失效或矛盾时确定性停留于 `needs_review`（`decision=null`）。

## 核心模块职责

| 模块 | 职责 |
| --- | --- |
| `catalog` / `rules` / `checker` | 目录解析、规则快照评估、四类确定性裁决与缺件门禁 |
| `evaluate` / `gate` / `counterfactual` / `evaluate_evolution` | 合成留出集、升级门禁、反事实边界与 v1/v2 演进评测 |
| `workspace` / `ledger_import` | 原始来源存储、快照管理、六台账导入、候选预览与审计日志 |
| `schema_evolution` / `schema_extraction` | 受约束本体增量（`TrainingRecord` / `requires_valid_training`）、模型提取、培训补证与祖先回滚 |
| `image_ocr` / `transcript_revisions` | 本机 RapidOCR 识别、像素坐标映射与 `append-only` 追加文字校订派生链 |
| `access` / `web` / `mcp_app` | 四角色 RBAC、可撤销会话、CSRF 防护、HTTP 工作台与 MCP 服务 |
| `ontology` / `public_corpus` | 领域资产识别、待审映射关系与公开制度语料闭包校验 |
| `decision_models` / `jev` / `jev_replay` | 可插拔决策模型适配（JEV 与 OpenAI/Anthropic/通用结构化协议）、评分复核与离线回放 |
| `model_explain` / `nexent_runtime` / `nexent_trace` | 无工具受限解释、Nexent 平台接入与工具调用轨迹防伪造审计 |
| `review_priority` | 按风险层级（`critical > high > medium > low`）、受影响申请去重计数与缺口数排序候选队列 |
| `export_verification` / `review_verification` / `delivery` | 脱离数据库证据包重算、人工复核链校验与交付一致性审计 |

CLI 入口提供 `decide`、`eval` 与 `promote` 子命令；工作台版本发布与回滚由带身份鉴权的管理员 HTTP 接口统一承担。

## MCP 八工具与三层 Skill 约束编排

服务端通过 `ontolens-local`（MCP）向 Agent `ontolens_compliance_review` 暴露 **8 个版本锁定工具**：
- **感知与检索**：`asset_recognition`、`evidence_lookup`、`graph_query`；
- **演进辅助**：`candidate_suggestions`、`candidate_review`；
- **证据复核**：`evidence_review`（中性可替换模型接口）、`evidence_rerank_jev`（显式 JEV 兼容接口）；两个 MCP 入口默认仅核对本地引用，不隐式发起在线请求；
- **确定性裁决**：`decision_check`。

三层 Skill（`ontolens-intake`、`ontolens-evidence`、`ontolens-decision`）采用 **按需分阶加载**、**单轮收敛停判** 与 **人工复核确认** 机制：同一 `version_id` 与请求参数下 `evidence_lookup`、`graph_query` 与 `decision_check` 各最多调用一次，返回 `ready` 或 `needs_review` 后立即终止工具循环，且 `candidate_review` 仅在明确指令下触发。MCP 层有意屏蔽任意 SQL、任意路径读写、规则发布、版本回滚与物理出库能力。结果解释实例 `ontolens_result_explainer` 保持无工具、无 Skill 与无聊天元数据隔离。

## 受约束本体演进与多模态溯源

- **增量白名单与排序**：生成模型仅能提出有限类型集合的结构化 JSON 增量（当前可执行 `TrainingRecord` 实体与 `requires_valid_training` / `prerequisite_only` 约束），不执行任何模型生成代码。多候选队列由 `review_priority.rank_review_queue` 按风险层级与受影响任务去重计数排序；在 v1 96 条实测对比中，`full` 方案在 `critical+high` 高危层实现 6/6（100%）误放行拦截（高于对照基线的 50%），并已冻结 v2 30 题非对称基准用于后续压力评测。
- **培训补证与规范换版**：培训 CSV/JSON 补证留存原始文件与逐行定位，重解析须与导入记录严格一致；规范换版形成待审核候选，不静默替换现行条款。
- **图片 OCR 与派生校订链**：本机 RapidOCR 识别保存原图、识别引擎与模型文件 SHA256、文本片段及像素边界框。人工文字纠错以追加派生来源方式记录，不覆写原识别片段，并自动继承原资料的访问与外发限制。

## 信任边界、可插拔模型与离线降级

- **数据与指令隔离**：所有导入原文均视为不可信数据，不能驱动工具执行；本地引用核验先校验快照归属、SHA256、定位与完整原文，未通过校验前不向决策模型发起请求。
- **可插拔决策模型与隐私门禁**：通过 `ONTOLENS_DECISION_PROVIDER` 适配 JEV 及 OpenAI / Anthropic / 通用结构化接口；在线复核严格要求显式 `live=true`、非 `private` 来源及 `external_model_allowed=true`。界面与输出显式区分未校准模型评分语义；私有或未获外发许可资料在解释通道仅发送固定枚举与计数摘要。在线端点未配置或失败时，确定性核验、普通检索与证据导出自动保持独立可用。

## 持久化、部署与离线重算

SQLite 工作库保存来源、候选、版本、核验与审计记录；账户配置保存 RBAC 角色与密码派生值，会话库独立管理登录态与撤销。Docker 部署将工作库与会话库挂载至持久卷，账户配置以只读方式挂载，冷备须协同备份上述三类资源并在独立环境恢复校验后切换。

导出的 JSON 证据包完整包含申请、快照、规则、复核链及所需来源的原始字节；`scripts/verify_evidence_export.py` 可在无数据库、无网络条件下校验闭包完整性、哈希定位与复核绑定并独立重算决定。当前权限模型以工作区 RBAC 为主，面向真实试点的多租户组织隔离、复杂扫描 PDF 验收与跨主机长稳压测按后续试点规划推进。
