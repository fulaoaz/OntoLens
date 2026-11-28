# 本体增量影响排序评测协议

日期：2026-11-26（2026-11-27 增补 v1 风险分层分析与 v2 非对称工作负载基准）。协议版本：`paired-pool-scheduling-v1`。数据版本：`synthetic-evolution-2026-11-26-v1` / `synthetic-evolution-asymmetric-2026-11-27-v2`。本协议面向受控工程评测，所有来源与标签由开发者基于虚构实验室场景编写；默认离线模式不发起模型调用，在线分数严格来源于显式 `--live` 物理收据。

## 当前执行记录

2026-11-27 使用同一冻结源码、清单、协议和预算重新完成真实对照。三次生成请求均HTTP200、无重试，输入16202、输出2138 tokens、生成耗时合计36609 ms。四个方案96条比较记录与离线重放一致，结果仍为下表的15/24与三个21/24。当前完整报告对应本地归档 `.runtime/eval/v1-evaluation.json`（SHA256：`634dd5e498b48577a6f49d2c71beaa4b9dc9b6e8d873664571f8640616cfde5e`）。`--replay`接收完整报告，不能传仅含calls的检查点文件。

本轮记录是新的实际运行。下述11月26日两轮历史结论保留，但其精确调用原文尚未恢复，不将新记录命名为旧001/002，也不以历史摘要替代可重放输入。

新运行中检索辅助选择B/C组、完整方案选择B/A组、取消影响排序选择C/A组，所选候选组合不同；三个方案仍均正确21题、修复6题，不能沿用历史“应用集合相同”的解释。总体正确数相同也不表示逐题结果完全一致，具体差异保留于96条比较记录。

### v1 风险分层拆解（11 月 27 日 96 条记录）

进一步按各任务的危害等级（`eval-b` 为 `OXIDIZER / critical`，`eval-a` 为 `FLAMMABLE / high`，`eval-c` 为 `ACID / medium`）统计 96 条记录的拦截表现，可以解释为何三种学习方案在 v1 对称设计（每组 8 题，其中培训缺口题各 3 题、预算为 2）下总分同为 21/24，却在高危拦截能力上存在明显分化：

| 方案 | 所选来源组（预算 2） | 总体正确 / 24 | 正确修复 | `critical+high` 误放行拦截 | 说明 |
| --- | --- | ---: | ---: | ---: | --- |
| `fixed_ontology` | 无 | 15 | 0 | 0 / 6 (0%) | `critical+high` 与 `medium` 培训缺口均未拦截，共 9 次错误放行 |
| `full` | `eval-b` (critical) + `eval-a` (high) | 21 | 6 | **6 / 6 (100%)** | 按风险层与影响计数优先覆盖全部高危缺口，仅余 `eval-c` 中危 3 题 |
| `retrieval_assisted` | `eval-b` (critical) + `eval-c` (medium) | 21 | 6 | 3 / 6 (50%) | 受词频匹配影响选中 `eval-c`，漏放 `eval-a` 高危 3 题 |
| `without_impact_ranking` | `eval-c` (medium) + `eval-a` (high) | 21 | 6 | 3 / 6 (50%) | 按候选哈希 ID 升序选中 `eval-c` 与 `eval-a`，漏放 `eval-b` 极高危 3 题 |

因此，v1 总体准确数在 21/24 持平主要由“三组对称 3×8 分布”导致；在风险分层口径下，`full` 已显示 100% vs 50% 的高危误放行拦截优势。相关统计口径仍受限于开发者编写的合成标签，不代表独立行业评测。

## v2 非对称工作负载基准（2026-11-28 在线实测完成，支持离线 `--replay`）

为消除 v1 对称任务布局对调度算法区分度的掩盖，仓库冻结了非对称基准 `data/evaluation/evolution-v2/manifest.json`（数据集版本：`synthetic-evolution-asymmetric-2026-11-27-v2`，状态：`developer_authored_unreviewed`，预算仍为 `review_candidates: 2`、`examples: 0`）。

- **评估集共 30 题（4 个非对称来源组）**：`asym-ox`（`OXIDIZER` / `critical`，10 题含 6 题培训缺口，条款简洁）、`asym-flam`（`FLAMMABLE` / `high`，9 题含 5 题培训缺口，条款简洁）、`asym-acid`（`ACID` / `medium`，6 题含 2 题培训缺口，条款冗余重复检索词以抬高词频分）与 `asym-gen`（`GENERAL` / `low`，5 题含 1 题培训缺口，检索词频最高）。
- **开发集共 6 题（2 组）**：`asym-dev-base`（`BASE`，3 题）与 `asym-dev-toxic`（`TOXIC`，3 题），与评估集及 v1 在原件标识、SHA256 与规范化文本上严格隔离。
- **实测结果（2026-11-28，`gpt-6.1-sol` 共享候选池）**：完整实测报告对应本地归档 `.runtime/eval/v2-evaluation.json`（SHA256：`67b13e679be65664b203fe8047250d31eacd358e88b040ff0ab2dd05b28355c5`），所有学习方案使用同一批生产候选池（`precision=1.0`、`recall=1.0`、`citation_correctness=1.0`、`regressed=0`）：

| 方案 | 总体正确 / 30 | 正确修复 | 错误放行 | 高危 (`critical+high`) 拦截 / 11 | 说明 |
| --- | ---: | ---: | ---: | ---: | --- |
| `fixed_ontology` | 16 | 0 | 14 | 0 / 11 (0%) | `critical` 漏 6、`high` 漏 5、中低危漏 3 |
| `retrieval_assisted` | 19 | 3 | 11 | 0 / 11 (0%) | 被高频词条款诱导修复 `asym-acid` + `asym-gen`，高危全漏 |
| `without_impact_ranking` | 24 | 8 | 6 | 6 / 11 (54.5%) | 仅靠字典序选中 `asym-ox` + `asym-acid`，漏放 `asym-flam` 高危 5 题 |
| `full`（完整影响排序） | **27** | **11** | 3 | **11 / 11 (100%)** | 在 2 候选预算下优先选中 `asym-ox` + `asym-flam`，高危 **0 漏放** |

> **离线审计与重算命令**：无需外网即可执行固定基线审计；若本地保留上述实测回执文件，亦可用 `--replay` 逐题确定重算全部 30 道题裁决与分层统计：

```powershell
$env:ONTOLENS_LOAD_ENV = 'false'
$env:PYTHONPATH = "$PWD/src;$PWD"
.venv/Scripts/python.exe scripts/evaluate_evolution.py --manifest data/evaluation/evolution-v2/manifest.json --output .runtime/judge-replay/v2-offline.json
.venv/Scripts/python.exe scripts/evaluate_evolution.py --replay .runtime/eval/v2-evaluation.json --manifest data/evaluation/evolution-v2/manifest.json --output .runtime/judge-replay/v2-replay.json
```

2026-11-26 首轮在线运行已完成，模型为 `auto/gpt-6.1-sol`，3次物理请求，接口报告共15914输入tokens与2006输出tokens。三组候选均被来源/结构门控拒绝，完整方案没有修复任务，不能据此声称方法收益；当时逐题96条方案结果已离线重放一致。原记录路径为 `evaluation/evolution-live-001.json`，当前仅保留历史摘要，不声明该原始附件仍完整可用。

随后使用开发组 `dev-a` 定位到模型把多个本体标识符及多个行定位拼成单个字符串。已明确提示的单值合同；不放宽门控，不修改评测标签、排序或预算。后续运行必须使用新的收据身份并保留首轮结果。因已观察过评测输出，这些运行属于开发对照，不能改称未见测试集或盲评。

开发组验证通过后，第二轮 `evolution-live-002.json` 实际执行3次请求，输入16202、输出1924 tokens，生成耗时合计33235毫秒；3组各生成1个通过门控的候选，逐题结果离线重放一致。审核预算仍为2个候选，结果如下：

| 方案 | 正确任务 / 24 | 正确修复 | 回退 | 错误放行 |
| --- | ---: | ---: | ---: | ---: |
| 固定本体 | 15 | 0 | 0 | 9 |
| 检索辅助 | 21 | 6 | 0 | 3 |
| 完整方案 | 21 | 6 | 0 | 3 |
| 去影响排序 | 21 | 6 | 0 | 3 |

该轮次验证了“补充受约束培训前置条件能稳定修复合成任务中的缺件漏放行”；在总正确数（21/24）层面，由于 v1 三组各含 3 题培训缺口、预算为 2，任意选中两组均可修复 6 题，从而掩盖了总体精度差异。三个学习方案共享 3 次物理模型调用，成本通过 `paired_call_ids` 去重记账而非简单乘以三倍。此外，上述分析属于受控开发对照，后续真实试点仍须引入独立领域标注。

## 数据与隔离

冻结入口为 `data/evaluation/evolution/manifest.json`，包含 24 个评测任务、6 个开发任务、12 份合成原始文件和6份独立基础快照。`eval-a/b/c` 分别覆盖易燃、氧化剂和酸类，`dev-a/b/c` 覆盖碱、有毒和一般类别，均属于同一虚构研发实验室资料核验场景。人员、制度和培训文件明确标为虚构。基础 schema 作为共同先验单独冻结；评测标签、目标约束、任务结果均不送入模型。

每个来源保存原件身份、来源组、开发/评测 split、原件或派生关系、SHA256、媒体类型和编写来源说明。加载时首先核对字节哈希，再检查原件身份、派生链、原始字节重复和 NFKC/大小写/空白规范化文本重复是否跨 split。原件的 OCR、转录和截图派生输入必须继承相同组，不允许以文件名不同规避检查。此检查能发现已声明的衍生关系及字节/文本重复，不能证明未声明的跨模态图片不存在语义重复；本冻结集只有直接可检查的 TXT/CSV。

标签状态固定为 `developer_authored_unreviewed`。三组评测各8题，覆盖正常放行、培训缺失、培训过期、培训类别不匹配、权限不足、禁止人员、数量限制和批次隔离。`expected` 同时冻结结果、原因码和批准数量，准确任务数要求三者都正确。标签并非从评测程序输出反向生成。

## 排序接口

`rank_review_queue(candidates, impact, policy)` 输入只接受候选身份、风险层、可选候选类型和来源引用；影响信息只接受申请 ID 和证据缺口 ID。决定、标签和任意不透明附加字段均不在允许字段内。函数不改变输入，按以下顺序稳定排序：

1. 风险层：`critical > high > medium > low`。
2. 受影响申请的去重计数，降序。
3. 证据缺口的去重计数，降序。
4. 候选 ID，升序。

返回保留候选身份，并附风险层、影响计数、缺口计数、位置、排序理由和配置 SHA256。冻结风险映射中氧化剂/有毒为 `critical`，易燃为 `high`，酸/碱为 `medium`，一般为 `low`；这是实验参数，不是专业风险分级。影响计算读取原始申请、候选约束适用期和原始培训事实，排序阶段不读取正确结果标签。

## 方案与公平条件

| 方案 | 候选来源与共同门控 | 审核顺序 |
| --- | --- | --- |
| `fixed_ontology` | 保持冻结本体/目录，不增加新培训约束；模型调用为0 | 无增量候选 |
| `retrieval_assisted` | 同模型、同上下文产生的有限候选，保留同一生产来源/类型门控 | 按冻结检索词在引用原文中的出现次数降序，再按 ID |
| `full` | 同一模型候选池和同一门控 | 风险→影响数→缺口→ID |
| `without_impact_ranking` | 精确复用完整方案的候选池和门控 | 稳定 ID，不读取风险或影响 |

模型候选池通过生产 `generate_schema_candidates` 生成，三个学习方案精确共享同一批输出，以控制模型随机性、提示、示例、上下文和调用差异。检索辅助基线在本轮采用通用的词频证据排序，且获得与完整方案相同的有限 schema 表达能力；因此本轮主要隔离审核调度差异，不能单凭此实验声称候选提取器优于所有 RAG 或本体学习方法，也不能把共享候选池的多个结果算成独立模型运行。无去门控实验。

各方案可用的模型、资料和上限相同。固定本体方案实际不消费调用预算，不能将其成本写成与在线方案相同。三个学习方案按各自逻辑消费同样的候选生成调用/token，物理请求仅执行一份并由 `paired_call_ids` 标明复用关系，不将共享请求相加为三倍实际账单。

每个来源组上限为2请求、12000输入字符、1600输出 tokens、60秒；生成器当前每组执行1次，无隐藏重试。三个评测组正常总计3个物理请求，上限6请求。全评测集的模拟审核预算为2个候选，示例数为0。原始培训 CSV 对所有方案可用；只有采纳了对应培训约束的快照才应用其前置条件。各来源组是同一场景的独立快照，候选不跨组发布。

模拟审核只表示选择前2个通过生产门控的候选，在内存中模拟确认并重新核验，不代表真实人工审核或真实发布。应用失败仍消耗该候选名额并留在 `applications` 中，不以补抽候选改善结果。没有人工记录时，不报告“人工审核时间节省”或人员效率。

## 冻结与在线入口

数据、指标、排序、示例和预算已写入清单。默认 `model_binding: null` 明示模型尚未绑定。正式在线运行前，由执行者选定同一个模型和协议，在显式私有配置中填入清单字节的 SHA256。脚本先写 `*.protocol.json` 固定模型、协议、端点哈希、提示哈希、清单哈希和预算，再发出第一个请求；每组结束追加到 `*.calls.json`。相同输出身份已有收据时拒绝重跑，以避免覆盖失败证据。不得在看过评测输出后修改预算或模型并只保留最佳运行。

私有 JSON 配置示意如下；`api_key` 是人工提供给执行者的配置值，不能从项目 `.env` 自动获取。此文件只存受控运行目录，不能放入交付附件：

```json
{
  "allow_live": true,
  "expected_manifest_sha256": "运行前计算的清单字节SHA256",
  "base_url": "经确认的模型端点",
  "model": "事先选定的模型ID",
  "protocol": "chat_completions",
  "api_key": "私有配置"
}
```

```powershell
$env:ONTOLENS_LOAD_ENV = 'false'
$env:PYTHONPATH = "$PWD/src;$PWD"
.venv/Scripts/python.exe scripts/evaluate_evolution.py --manifest data/evaluation/evolution/manifest.json --output .runtime/eval/evolution-offline.json

# 仅在实际模型配置和调用已获安排时执行：
.venv/Scripts/python.exe scripts/evaluate_evolution.py --live --model-config .runtime/eval/model-config.json --manifest data/evaluation/evolution/manifest.json --output .runtime/eval/evolution-live-new.json

# 使用已取得的完整收据离线重算，不发网络请求：
.venv/Scripts/python.exe scripts/evaluate_evolution.py --replay .runtime/eval/v1-evaluation.json --manifest data/evaluation/evolution/manifest.json --output .runtime/eval/evolution-replay-new.json
```

附件中的完整报告位于 `evidence/model-current/evaluation.json`；在解压后的 `source/` 目录运行时，将上述 `--replay` 参数换为 `../evidence/model-current/evaluation.json`。每次运行使用新的输出文件名，保留此前结果。

脚本不加载 dotenv，不读取环境密钥，不接触业务数据库；确定性核验使用生产 `Workspace._calculate`，配套 SQLite 位于临时独立目录，结束后清理。所有输出必须位于冻结数据目录之外。

## 指标与收据

主自动指标为固定候选审核预算内“正确修复任务数”：基础快照错误、候选后结果/原因/数量均正确的任务数。同时保留正确任务总数和原本正确却被改错的回退数。它是自动预算模拟，不能替代真实人工审核收益。

辅助指标包括候选精确率/召回率、引用有效性、错误放行、误拒、模型延迟、请求数、输入/输出 tokens 和成本。候选精确率分母包含模型返回后被门控拒绝的候选；候选正确要求包含与冻结目标匹配的培训约束且引用合成制度的支持条款 L2。召回率按三组目标中至少命中一项的组数计算。引用有效性只统计通过门控候选的原字节哈希和定位，不等价于独立人工语义审核；其统计范围直接写在指标旁。

错误放行指预期为 `DENY`/`ISOLATE`/`needs_review`，结果却为 `ALLOW`/`LIMIT`；误拒指预期可 `ALLOW`/`LIMIT`，结果却进入其余状态。具体决定和原因同时逐任务保存，避免只看聚合值。模型超时、非法 JSON、错误引用、未知操作和 token 超限均保留调用状态与24题结果，不能删除失败样本。供应商不提供的 tokens 记 null，没有价目与账单依据的货币成本记 null。

默认离线报告只重算固定本体结果，其他方案的 `prediction` 与 `metrics` 为 null，`comparison_status` 为 `not_run_offline`。单元测试中的 HTTP 替身只验证程序合同，不能作为模型性能证据；测试数字不得搬入提交材料作为实测效果。

在线收据保存逐任务输入/输出、基础结果、来源组、快照哈希、候选身份、排序理由、配置哈希、拒绝项、调用状态和成本。离线重放重新验证候选和清单、调用来源/预算并重算全部决定。重放证明给定收据可以复算；普通 JSON 没有供应商数字签名，因此 `receipt_authenticity_attested=false`，不能单凭任意外部提供的 JSON 证明模型确实调用成功。

## 适用范围与下一阶段演进

当前实验结果均建立在开发者编写的合成台账与受控基准之上，不预设单一方案在所有真实行业场景均无条件占优。在 11 月 27 日 v1 重放的 96 条比较记录中，完整方案在 `critical+high` 高危层拦截 `6/6（100%）`（两类对照为 `3/6`）；在 11 月 28 日完成的 `v2` 30 题非对称基准实测中，`full` 进一步实现 `27/30` 通过与 `11/11（100%，0 漏放）` 高危拦截。下一步计划是在 `v2` 冻结基准上横向对比 Qwen、DeepSeek 等多模型表现，并在正式试点阶段接入脱敏高校真实台账、独立领域专家盲评与真人复核计时测试。
