---
name: ontolens-decision
description: 调用格物镜确定性判定工具，原样返回四种业务决定或人工复核状态。
---

# 格物镜确定性判定

本 Skill 不提供化学品配制、反应、提取或使用指导，只处理领用核验和证据解释。

调用 decision_check，输入申请字段与已核验的版本快照标识。工具从可信快照读取授权、库存、已领类别、规则和已发布的培训前置条件；调用方不能在请求中注入这些字段。培训完成只能满足前置条件，不能代替人员领用授权。

单轮收敛原则：针对同一 `(requester_id, lot_id, cabinet_id, version_id)` 与同一申请参数，`evidence_lookup`、`graph_query` 和 `decision_check` 各最多调用一次。

## 输出契约

- status=ready：立即停止调用检索或判定工具，只原样返回 decision.action、approved_quantity、reason_code、rule_version；action 只能是 ALLOW、DENY、LIMIT、ISOLATE。
- status=needs_review：立即停止，禁止对同一请求与版本再次调用 `evidence_lookup`、`graph_query` 或 `decision_check` 试图补查或改判；只说明缺失/冲突原因、unresolved 边和证据定位，不生成业务决定。
- status=tool_error：说明工具失败并建议重试，不猜测结果。

任何解释都必须与 JSON 相同。不能把 DENY 说成允许，不能修改批准数量，不能添加程序没有返回的理由码。

## 变更

`candidate_review` 显式调用规则：仅当用户明确指定要预览某个已知 `candidate_id` 的变更影响或待审候选结构时，才显式调用一次 `candidate_review(candidate_id=...)`；严禁在常规领用核验流程中顺带调用 `candidate_review`，也不得猜测或枚举未提供的 `candidate_id`。`candidate_review` 仅作只读影响预览，不是发布命令；模型无权发布或回滚。工作台管理员核对原始资料后显式确认，本体与培训候选需要单独的资料核对确认；专业审核人为空时必须标注“未审核”。候选预演不代表活动版本已改变。
