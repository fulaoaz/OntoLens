<div align="center">
  <img src="src/ontolens/static/ontolens-symbol-d1-256.png" alt="OntoLens" width="76" height="76">
  <h1>格物镜 · OntoLens</h1>
  <p><strong>面向实验室危化品领用的可进化决策核验工作台。</strong></p>
  <p>
    <a href="CHANGELOG.md"><img src="https://img.shields.io/badge/version-v0.5.0rc2-18181b?style=flat-square" alt="Version"></a>
    <a href="pyproject.toml"><img src="https://img.shields.io/badge/python-3.11+-3776ab?style=flat-square&logo=python&logoColor=white" alt="Python 3.11+"></a>
    <a href="artifacts/local-validation-report.json"><img src="https://img.shields.io/badge/tests-827%20passed-166534?style=flat-square" alt="827 Passed"></a>
    <a href="docs/42-evolution-evaluation.md"><img src="https://img.shields.io/badge/high--risk%20leaks-0%20%2F%2011-166534?style=flat-square" alt="High-Risk Leaks 0/11"></a>
  </p>
  <p>
    <a href="START_HERE.md">3 分钟离线复现</a> ·
    <a href="#核心功能">核心功能</a> ·
    <a href="#系统架构">系统架构</a> ·
    <a href="#评测与工程实证">评测实证</a> ·
    <a href="#快速开始与部署">快速开始</a> ·
    <a href="docs/README.md">文档索引</a>
  </p>
</div>

<p align="center">
  <img src="docs/assets/ontolens-workbench.png" alt="OntoLens 工作台实景" width="92%">
</p>
<p align="center">
  <i>六类台账导入、确定性核验结论与原文 SHA256 定位联动回查（基于隔离合成数据演示）。</i>
</p>

实验室领用一瓶危化品，需要同时查验人员培训资质、批次库存、柜位容量限制、未归还记录、物料危险类别与动态制度。如果用纯检索（RAG）或直接靠模型改提示词，经常出现高危条款被长文冲淡、规则改动破坏旧裁决、出事后查不清当初审批依据的问题。

OntoLens 将**规则更新**与**核验裁决**严格拆开：大模型负责读取原文、提取受约束候选与辅助复核，最终决定全部由本地确定性内核在冻结快照下算出，每条结论都绑定原文出处、`SHA256` 摘要和规则版本号，并支持脱离数据库离线重算。

---

## 为什么做格物镜

| 对比维度 | 通用 RAG / 提示词 | 无门禁自改写 Agent | 格物镜 OntoLens |
| --- | --- | --- | --- |
| 裁决依据 | 概率文本拼接，缺字段硬校验 | 依赖模型自写的脚本或记忆 | 本地确定性内核裁决 + 原文行号定位 |
| 规则演进方式 | 手工改 Prompt，易修坏旧条文 | 直接写库或覆盖规则，缺回归检查 | `proposed` 候选 → 白名单检查 → 影响排序 → 人工发布 |
| 审计与回滚 | 每次响应随机波动，难复现旧态 | 覆盖后难以按版本原子回退 | 绑定 `version_id` + `expected_active` 并发发布与回滚 |
| 隐私控制 | 文本切片直接外发外部模型 | 缺乏来源分级硬阻断 | `private` 来源接口级禁止外发，断网照常本地核验 |
| `v2` 30 题实测 | `19 / 30` 通过 · 11 道高危全漏 | 无门禁校验 · 无法稳定复现 | **`27 / 30` 通过 · 11 道高危 `0` 漏放（`100%` 拦截）** |

---

## 系统架构

<p align="center">
  <img src="docs/assets/ontolens-submission-architecture.png" alt="OntoLens 三层架构图" width="90%">
</p>

| 层级 | 模块组成 | 核心约束 |
| --- | --- | --- |
| 交互与编排层 | 华为 ModelEngine Nexent 智能体（`ontolens_compliance_review`）、只读解释实例（`ontolens_result_explainer`）与原生 Web 工作台 | 模型与前端申请无法自填授权，无法改写 `action` 或批准额度 |
| 确定性裁决与本体内核 | Python 核验引擎（[checker.py](src/ontolens/checker.py)）、候选门禁（[schema_evolution.py](src/ontolens/schema_evolution.py)）、风险影响排序（[review_priority.py](src/ontolens/review_priority.py)） | `ALLOW` 等裁决全本地计算；修改申请表单字段后旧结论自动作废重算 |
| 不可变证据与存储层 | 6 类隔离台账快照、本地 RapidOCR 校订链（[image_ocr.py](src/ontolens/image_ocr.py)）、`SHA256` 闭包导出与离线重算校验器 | 原图与历史修订永久留痕（`append-only`），`private` 资料严格不出本地 |

---

## 核心功能

### 1. 确定性核验与原文证据闭包

每一次领用申请都在锁定快照版本下完成七要素核验，固定返回五类结构化状态之一：

| 核验结果 | 含义与处理方式 |
| --- | --- |
| `ALLOW` | 满足授权、批次余量、柜位限制、未归还记录与前置培训条件，按申请数量放行 |
| `DENY` | 明确违反资质、禁用或配伍禁忌，拒绝放行并输出原因码与原文出处 |
| `LIMIT` | 超过规则单次限额或可用余量时按最大允许值限额批准 |
| `ISOLATE` | 批次处于隔离状态，禁止出库流通 |
| `needs_review` | 资料缺失、条文冲突或关键凭证失效，`decision=null` 并返回结构化补件清单 |

工作台与导出接口共享同一份来源闭包，导出的 JSON 证据包（节选自 [ontolens-evidence-export-ready.json](artifacts/ontolens-evidence-export-ready.json)）封装了申请入参、裁决结果、规则版本和原文定位摘要：

```json
{
  "format": "ontolens-replay-1",
  "run": {
    "id": "run_4663788231db4cf4ba87",
    "request": {
      "requester_id": "stu01",
      "lot_id": "lot_eth",
      "destination_cabinet_id": "cab_flam",
      "quantity": 100,
      "unit": "mL",
      "as_of": "2026-09-23"
    },
    "result": {
      "decision": {
        "action": "ALLOW",
        "approved_quantity": 100.0,
        "reason_code": "ALLOWED",
        "rule_version": "v2"
      },
      "evidence": [
        {
          "title": "合成人员授权.json",
          "locator": "$.stu01",
          "relation": "授权类别",
          "sha256": "9b8ea74d43aa3c0ac5f122de43b99ede423321991cd8d54e69ec52387b22f0bc"
        },
        {
          "title": "合成物料属性.json",
          "locator": "$.ethanol",
          "relation": "危害类别",
          "sha256": "9320c06f9059fe033c5aadefe3750041561e5c231f5cb82b91853a8eeba19e3e"
        }
      ]
    }
  }
}
```

即使脱离后端服务与数据库，也可直接执行离线重算校验器核对哈希与裁决结果一致性：

```powershell
.\.venv\Scripts\python.exe scripts/verify_evidence_export.py artifacts/ontolens-evidence-export-ready.json
```

### 2. 受约束本体进化与风险影响排序

规则演进按固定四步收敛：
1. **抽取 `proposed` 草案**：模型从新增条文中提取培训前置等增量建议并附带原文行号，不能生成可执行代码或直接写库；
2. **白名单与逐字摘录校验**：检查单值要素 ID 白名单、归属快照哈希、原文精确匹配与日期区间；
3. **高危影响排序**：按 `critical > high > medium > low`、受影响待审申请去重数与证据缺口数排序，避免高危条文在有限审核预算下被高词频普通文档挤出前排；
4. **并发版本锁发布与原子回滚**：管理员预览差异后携带 `expected_active` 发布新快照，任何时刻可无损切回历史版本且保留全部审计记录。

> **11/26 门禁实测拦停记录**：首轮真实联调时模型曾把多个条件拼进复合字符串，白名单门禁在入库前将全批不合格候选拦截在库外（通过数停留在基线 `15/24`）；随后收紧单值契约并在开发集验证通过，重跑取得 `precision=1.0`、`recall=1.0`、`regressed=0`。

运行单条命令即可离线重演 `ALLOW → 规则增量预览与发布 → DENY → 回滚恢复 ALLOW` 全链路：

```powershell
.\.venv\Scripts\python.exe scripts/verify_competition_demo.py
```

### 3. 华为 ModelEngine Nexent 集成（3 层 Skill × 8 只读 MCP 工具）

为根除长系统提示导致的反复工具调用与幻觉猜测，Nexent 侧按渐进加载模式拆为 3 个独立子包（见 [nexent/README.md](nexent/README.md)）：

| Skill 阶段 | 核心职责 | 单轮收敛与停判规则 |
| --- | --- | --- |
| `ontolens-intake` | 核对人、批、柜、量、日期、单位六要素 | 拒绝自填授权，缺项立即提示补全，同组合限单轮收敛 |
| `ontolens-evidence` | 调取图谱路径与冻结版本原文摘录 | 严格透传 `source_id / locator / SHA256`，缺件或冲突立即停判 |
| `ontolens-decision` | 调用 `decision_check` 并只读预览候选 | 原样投影批准额度与原因码，拿到 `ready` 立即结束 |

底层 MCP 服务 `ontolens-local` 仅暴露以下 8 个强类型只读工具（全面屏蔽任意 SQL、任意文件读写、规则发布、版本回滚与物理出库）：

| 工具名 | 作用 | 工具名 | 作用 |
| --- | --- | --- | --- |
| `asset_recognition` | 识别图片/文档产出观测关系候选 | `candidate_review` | 显式门控只读预览历史影响 |
| `evidence_lookup` | 按冻结版本检索条款与行号定位 | `decision_check` | 确定性内核裁决并输出证据回执 |
| `graph_query` | 查询人-批-柜路径并显式标明未决边 | `evidence_review` | 可插拔决策模型中性只读复核（校验 SHA256 与归属） |
| `candidate_suggestions` | 提取培训规则增量并锁定 `proposed` 态 | `evidence_rerank_jev` | 决策模型兼容重排入口（兼容 JEV 适配器，坚守离线边界） |

> **可插拔决策模型层**：通过 `.env` 中 `ONTOLENS_DECISION_PROVIDER` 统一适配 OpenAI、Anthropic、通用结构化协议与可选 JEV 适配器（中性 HTTP 入口 `/api/evidence/review`），界面明确标示“未校准模型评分”；仅辅助证据排序与引用复核，不参与四种业务决定，服务未配置或不可用时自动退回确定性检索。

### 4. 本地 RapidOCR、追加校订与隐私红线

- **原件哈希冻结**：上传 PNG / JPEG 凭证后立即计算字节 `SHA256`，原图永不覆盖；
- **本地 OCR 坐标定位**：启用可选 `RapidOCR` 后在本地识别瓶标与扫描件文字并记录像素边框；
- **只增不改（`append-only`）校订**：人工修正OCR误读时以新增来源版本落库并保留修订说明，原图与初代识别结果始终可回查；
- **外发硬隔离**：标为 `private` 或未允许外发的本地台账在接口层禁止发送至任何外部大模型；可选模型服务未配置或超限时自动退回确定性检索与固定枚举。

运行 `.\.venv\Scripts\python.exe scripts/evaluate_multimodal.py` 可复现文本、CSV、OCR 与人工摘录对照。

### 5. 多角色权限、容器化与冷备恢复

- **四角色 RBAC**：业务工作区内置管理员、操作者、复核者、只读四角色，配套可撤销会话、CSRF 校验与登录身份审计；
- **非 root 容器**：`deploy/compose.yaml` 采用非 root 用户、能力裁剪与 `/state` 持久卷，账户目录 `/config` 只读挂载；
- **冷备无损验证**：在独立 Linux 容器完成 `101` 个应用文件与 `56` 个安装文件核验，并将数据库与会话迁入恢复卷重启后，活动版本、运行记录与 3 份证据包 `SHA256` 100% 一致。

---

## 评测与工程实证

### v2 非对称基准（30 题 / 4 组，gpt-6.1-sol 共享候选池）

为避免对称题目掩盖调度优先级差异，[v2 基准](data/evaluation/evolution-v2/manifest.json) 设计了高词频中低危长文与短句高危禁忌混合的 30 道评测任务；四种方案使用 `gpt-6.1-sol` 产出的同一份生产候选池与相同 2 条候选审核预算（完整协议与重放命令见 [docs/42-evolution-evaluation.md](docs/42-evolution-evaluation.md)）：

| 方案 | 总体正确 / 30 | 正确修复 | 高危拦截 (`critical+high`) / 11 | 实测表现分析 |
| --- | ---: | ---: | ---: | --- |
| `fixed_ontology` | 16 | 0 | 0 / 11 (0%) | 固定规则基线：`critical` 漏 6、`high` 漏 5、中低危漏 3 |
| `retrieval_assisted` | 19 | 3 | 0 / 11 (0%) | 受长篇低危条文词频诱导，11 道高危测试全部漏放 |
| `without_impact_ranking` | 24 | 8 | 6 / 11 (54.5%) | 按字典序挑候选，漏放 `asym-flam` 组 5 道高危题 |
| **`full`（完整影响排序）** | **27** | **11** | **11 / 11 (100%, 0 漏放)** | 优先选中 `asym-ox + asym-flam`，`precision=1.0` · `recall=1.0` · `regressed=0` |

### 工程校验与其余基准汇总

| 验证项目 | 结果摘要 | 证据入口 |
| --- | --- | --- |
| 七阶段本地回归 | `v0.5.0rc2` 基线上 `pytest 827 passed`（浏览器 `6/6`、MCP 8 工具、RapidOCR、决策模型离线预检、`pip check`、JS 语法检查全部 `exit=0`） | [local-validation-report.json](artifacts/local-validation-report.json) |
| 本体进化 `v1`（96 条） | `gpt-6.1-sol` 3 请求（16202 输入 / 2138 输出 tokens），总体 21/24 持平下，`full` 高危层 **`6/6 (100%)`** vs 两对照 `3/6 (50%)` | [docs/42-evolution-evaluation.md](docs/42-evolution-evaluation.md) |
| Nexent 真机编排 | `gpt-6.1-sol` 实测产出 `15` 条工具调用收据（覆盖 `ALLOW / DENY / needs_review`），38 个后端文件一致 | [test_nexent_trace.py](tests/test_nexent_trace.py) |
| 留出集与反事实变形 | 冻结合成留出集 **`60 / 60`**（`unsafe_release=0`）；21 项反事实单一事实变更 **`21 / 21`** | [合成评估](artifacts/synthetic-evaluation-report.json) · [反事实](artifacts/synthetic-counterfactual-report.json) |
| 浏览器交互回归 | 选择器与日期选择器跨视口 / 200% 缩放回归各 **`6 / 6`** 通过 | [选择器](artifacts/workbench-select-interaction-report.json) · [日期](artifacts/workbench-date-interaction-report.json) |
| 源码发布防泄漏审计 | `285` 个精简核心文件全部通过路径越界、归档白名单与零硬编码密钥检查 | [check_source_release.py](scripts/check_source_release.py) |

---

## 快速开始与部署

> 环境要求：Python `3.11+`、Git（Docker、RapidOCR 与 ModelEngine Nexent 为可选扩展，核心核验可纯离线运行）。

### 1. 3 分钟离线复现（无需外网或 API Key）

完整操作卡见 [START_HERE.md](START_HERE.md)：

```powershell
$env:ONTOLENS_LOAD_ENV = "false"
$env:PYTHONPATH = "$PWD/src;$PWD"
.\.venv\Scripts\python.exe scripts/verify_competition_demo.py
.\.venv\Scripts\python.exe scripts/evaluate_evolution.py --manifest data/evaluation/evolution-v2/manifest.json --output .runtime/judge-replay/v2-offline.json
.\.venv\Scripts\python.exe scripts/verify_evidence_export.py artifacts/ontolens-evidence-export-ready.json
.\.venv\Scripts\python.exe scripts/check_source_release.py
```

如需自动化录制 `1280×720` 端到端浏览器操作演示视频至 `.runtime/demo-video/`，可运行：

```powershell
.\.venv\Scripts\python.exe scripts/record_demo_video.py
```

### 2. 本地部署业务工作台

```bash
git clone https://github.com/fulaoaz/OntoLens.git
cd OntoLens
```

**Windows (PowerShell)**

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -c requirements/runtime-constraints.txt -c requirements/validation-constraints.txt -e ".[workbench,jev,test]"
powershell -NoProfile -ExecutionPolicy Bypass -File .\start-operational.ps1 -Bootstrap
```

**Linux / macOS**

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -c requirements/runtime-constraints.txt -c requirements/validation-constraints.txt -e '.[workbench,jev,test]'
.venv/bin/python scripts/run_operational.py --bootstrap --host 127.0.0.1 --port 8768
```

访问 `http://127.0.0.1:8768/` 登录，初始 `admin` 随机密码位于本机 `.runtime/operational/initial-admin.txt`。改密后可删除初始密码文件：

```powershell
.\.venv\Scripts\python.exe scripts/manage_access.py --auth-file .runtime/operational/accounts.json set-password admin
```

如仅想在隔离合成数据集上体验界面（与业务库完全分开），可直接启动合成演示沙箱：

```powershell
$env:ONTOLENS_WORKSPACE_MODE = "synthetic"
$env:ONTOLENS_DB = ".runtime/demo/workbench.sqlite3"
.\.venv\Scripts\python.exe -m uvicorn ontolens.web:create_app --factory --host 127.0.0.1 --port 8767
```

### 3. Docker 容器与 Nexent 联调

先按 [deploy/README.md](deploy/README.md) 准备好本机 `.runtime/operational/accounts.json`，然后启动容器：

```bash
# 如需把本地 RapidOCR 模型打进镜像离线运行，构建前设置 ONTOLENS_INSTALL_OCR=true
docker compose -f deploy/compose.yaml up -d --build
```

若需容器挂载至已有 `nexent_network` 与宿主 Nexent 服务联调：

```powershell
docker compose -f deploy/compose.yaml -f deploy/compose.nexent.yaml up -d ontolens
```

---

## 仓库结构与文档索引

```text
START_HERE.md          3 分钟离线复现与 --replay 检查入口
src/ontolens/          确定性核验、本体演进、证据闭包、RBAC、Web 与 MCP 服务
data/                  冻结基础快照、合成台账、v1/v2 进化基准与公开制度摘录
nexent/                ModelEngine Nexent Agent 模板与 3 层 Skill 子包
scripts/               本地启动、七阶段回归、评测重放、录屏与交付检查工具
tests/                 契约、完整性、Nexent 轨迹与浏览器回归测试
deploy/                非 root Docker / Compose 容器编排定义
design/                分篇视觉、交互与无障碍规范（主入口见 design.md）
docs/                  系统架构、部署、评测协议与 10 篇核心技术文档（docs/README.md）
artifacts/             经白名单筛选的核心验证收据与测试日志快照
```

| 推荐阅读 | 说明 |
| --- | --- |
| [START_HERE.md](START_HERE.md) | 无外网、无密钥快速复现全部核心指标 |
| [docs/README.md](docs/README.md) | 架构、数据契约、协议与评测文档索引（10 篇核心技术文档） |
| [docs/42-evolution-evaluation.md](docs/42-evolution-evaluation.md) | `v1`（96 条）与 `v2`（30 题非对称基准）完整实验协议与结果 |
| [docs/38-operational-deployment.md](docs/38-operational-deployment.md) | 账户、权限、冷备恢复、Docker 与公网反代部署规范 |
| [nexent/README.md](nexent/README.md) | Nexent 3 层 Skill 契约与 MCP 8 工具接入说明 |

---

## 使用边界与许可

- **工程定位与边界**：OntoLens 定位于高校或研发实验室危化品领用前的辅助合规核验与证据留痕工具，不直接控制物理库房硬件出库，也不替代安全管理人员审签。所有演练台账与 `v1`/`v2` 标签均为明示合成数据，未校准模型分仅作复核排序参考；多机构真实台账接入、领域专家盲评与倾斜扫描件适配列于后续试点规划。
- **隐私与目录隔离**：运行数据库、账户哈希、`.env` 与私有本地配置均保存在 `.runtime/` 下，不进入 Git 追踪。
- **许可说明**：本仓库公开用于技术交流与查阅，暂未授予商业再分发许可；第三方组件（[ModelEngine Nexent](https://github.com/ModelEngine-Group/nexent)、[RapidOCR](https://github.com/RapidAI/RapidOCR)）按其各自许可证使用。
