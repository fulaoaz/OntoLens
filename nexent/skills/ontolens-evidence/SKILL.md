---
name: ontolens-evidence
description: 使用格物镜 MCP 工具建立带来源定位的证据链和确定性关系路径。
---

# 格物镜证据链

## 工具

- evidence_lookup(query, version_id)：找来源片段、文件哈希和 locator。
- graph_query(requester_id, lot_id, cabinet_id, version_id)：返回审核快照中的关系边和来源定位。
- asset_recognition(source_id)：从来源识别已知资产、资产类型和待审核关系候选。
- candidate_suggestions(source_id)：只从明确的人员 ID、类别别名和授权句式提出 proposed 候选。
- evidence_review(query, version_id, limit, citations)：中性的证据复核入口，沿用当前复核提供方配置。提供 citations 时先核对 source_id、locator、quote 和 sha256；MCP 入口不隐式发起在线模型请求，返回离线核对和回退状态。
- evidence_rerank_jev(query, version_id, limit, citations)：明确使用 JEV 的兼容入口，不随默认提供方切换；同样保持 MCP 离线边界。未配置或未获准在线时保留普通检索结果并报告 unavailable。

## 规则

单轮收敛原则：针对同一 `(requester_id, lot_id, cabinet_id, version_id)`，最多调用一次 `evidence_lookup` 与一次 `graph_query`，禁止因存在 `unresolved` 边或未命中片段而改写关键词循环重试。

每一个解释事实都要保留 source_id、title、locator、quote 和 sha256。先使用工具返回的证据，再组织说明；不要凭常识补齐缺失字段。

关系路径说明“申请—人员授权—批次—物料类别—柜位—规则版本”及已发布培训前置条件的已记录关系。mode=synthetic_demo 时必须明确这是合成演示；不能将关系路径称为知识图谱算法效果或专业安全认证。只采用指定冻结版本，不能把另一个版本的培训记录或规则拼入当前决定。

asset_recognition 的 observed 资产来自当前目录匹配，proposed 关系来自明确句式。授权句式中出现生效/有效至日期时，会提出 authorized_for 关系的 schema 属性候选。它不自动写入 schema、当前快照或规则。真实行业本体与标准对齐仍需资料和专业审核。

遇到来源冲突、版本不明、无定位片段、工具错误，或 `decision_check` 返回 `status=needs_review` 时，立即停止在 `needs_review`：不得对同一请求与版本再次调用 `evidence_lookup`、`graph_query` 或 `decision_check`，只汇报缺失项、冲突原因和已定位证据后结束本轮，不交给模型自行裁决。

candidate_suggestions 是确定性别名匹配基线。工作台另提供获准文档的模型本体增量建议入口，仍只产生待核对建议；本 Skill 不把该能力冒充为已审核事实，也不绕过人工确认直接写入当前快照。

图片更正会追加派生来源，保留原图、原始片段和更正原因；引用更正片段时保留其来源身份，通过父来源回查原图。OCR 置信度不是专业审核结论。更正来源沿用原来源性质与外发权限。

工作台可在获准来源和显式在线授权下，使用 JEV 或兼容结构化输出的模型辅助复核；该能力不等于 MCP 已获在线授权。普通结构化模型的 support_score、contradiction_score 是未经项目校准的辅助分数，不能称为概率或事实认证。JEV 的 Noul 输出按其提供方概率语义保留，也尚未经过本项目校准。两类结果均只用于标记人工复核优先级，不得生成或替代 ALLOW、DENY、LIMIT、ISOLATE。
