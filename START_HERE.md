# 格物镜 · OntoLens 3 分钟离线复现指南

下列所有命令均可在仓库根目录直接执行，**全程无需外网连接或外部模型 API Key**，用于快速复现确定性裁决、离线证据重算、多模态 OCR 与本体进化基准。

> 环境前提：Python 3.11+（Windows 示例使用 `.venv\Scripts\python.exe`，Linux/macOS 请替换为 `.venv/bin/python`）。运行前先设置隔离环境变量：
> ```powershell
> $env:ONTOLENS_LOAD_ENV = "false"
> $env:PYTHONPATH = "$PWD/src;$PWD"
> ```

---

## 1. 一键闭环核验、OCR 与本地工作台（约 1 分钟）

1. **自动跑完 `ALLOW → 候选影响预览 → 发布后 DENY → 回滚恢复 ALLOW + 证据包重算`**：
   ```powershell
   .\.venv\Scripts\python.exe scripts/verify_competition_demo.py
   ```
   结果写入 `.runtime/competition-demo/run-*/`，可检查 `report.json` 与前后校验文件均返回 `"passed": true`。

2. **图片 OCR 识别与多模态对照（需安装可选 `[ocr]` 依赖）**：
   ```powershell
   .\.venv\Scripts\python.exe -m pytest -q tests/test_workbench.py -k "ocr or local_engine"
   .\.venv\Scripts\python.exe scripts/evaluate_multimodal.py
   ```

3. **打开交互式合成工作台或录制端到端演示（可选）**：
   ```powershell
   $env:ONTOLENS_WORKSPACE_MODE = "synthetic"
   $env:ONTOLENS_DB = ".runtime/demo/workbench.sqlite3"
   .\.venv\Scripts\python.exe -m uvicorn ontolens.web:create_app --factory --host 127.0.0.1 --port 8767
   ```
   浏览器访问 `http://127.0.0.1:8767/`，也可运行 `.venv\Scripts\python.exe scripts/record_demo_video.py` 自动录制 `1280×720` 操作演示视频到 `.runtime/demo-video/`。

---

## 2. 离线重放本体进化评测（v1 96 条对照 + v2 30 题非对称基准）（约 1 分钟）

1. **v1 冻结基准离线审计与 96 条模型收据重放**：
   ```powershell
   .\.venv\Scripts\python.exe scripts/evaluate_evolution.py --manifest data/evaluation/evolution/manifest.json --output .runtime/judge-replay/v1-offline.json
   .\.venv\Scripts\python.exe scripts/evaluate_evolution.py --replay ..\evidence\model-current\evaluation.json --manifest data/evaluation/evolution/manifest.json --output .runtime/judge-replay/v1-replay.json
   ```
   关键对照：24 题评估任务中，`fixed_ontology` 为 `15/24`，三种学习方案均 `21/24`（0 回归）；按风险等级分层后，`full` 方案在 `critical+high` 高危层拦截 **6/6（100%）**，高于 `retrieval_assisted` 和 `without_impact_ranking` 的 **3/6（50%）**。

2. **v2 非对称基准（30 题 / 4 组）离线审计与实测回执重放**：
   ```powershell
   # 离线固定基线与防泄漏隔离校验：
   .\.venv\Scripts\python.exe scripts/evaluate_evolution.py --manifest data/evaluation/evolution-v2/manifest.json --output .runtime/judge-replay/v2-offline.json
   # 如目录下已附带真实收据 evaluation-v2-live.json（或审阅包内对应路径），可纯离线确定重算：
   .\.venv\Scripts\python.exe scripts/evaluate_evolution.py --replay <path-to-evaluation-v2-live.json> --manifest data/evaluation/evolution-v2/manifest.json --output .runtime/judge-replay/v2-replay.json
   ```
   2026-11-28 在 `gpt-6.1-sol` 共享候选池下完成 `v2` 实测：`fixed_ontology` 为 `16/30`（高危 `0/11`），`retrieval_assisted` 为 `19/30`（高危 `0/11`），`without_impact_ranking` 为 `24/30`（高危 `6/11, 54.5%`），完整影响排序 `full` 达到 **`27/30`（高危 `11/11 = 100%`，`0` 漏放，`precision=1.0`, `recall=1.0`, `regressed=0`）**。

---

## 3. 全量工程回归、证据包 SHA256 与源码防泄漏检查（约 1 分钟）

1. **校验脱离数据库证据包的完整性与确定性重算**：
   ```powershell
   .\.venv\Scripts\python.exe scripts/verify_evidence_export.py artifacts/ontolens-evidence-export-ready.json
   .\.venv\Scripts\python.exe scripts/verify_evidence_export.py artifacts/ontolens-evidence-export-needs-review.json
   ```

2. **核对 Nexent 轨迹契约、源码白名单与全量 827 项测试**：
   ```powershell
   .\.venv\Scripts\python.exe -m pytest -q
   .\.venv\Scripts\python.exe scripts/check_source_release.py
   ```
   如有完整审阅压缩包，可执行 `.venv\Scripts\python.exe scripts/check_submission.py <package.zip>` 核对包内逐文件 `SHA256`。

---

**口径说明**：本卡片离线复现流程采用合成台账、开发者编写评测标签与公开制度短摘录，用于验证规则核验、版本回滚、OCR 校订与证据溯源闭环，不代表真实医院/高校现场盲测准确率，也不执行物理出库。
