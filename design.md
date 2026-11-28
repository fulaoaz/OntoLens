# 格物镜 · OntoLens 设计规范

## Overview

`v0.5.0rc2 · 2026-11-27`。在完整保留业务空库/认证/六台账发布、可调宽侧栏、日期与选择器交互、OCR 原图框选与追加文字校订、受约束本体增量与培训补证流程的基础上，当前工作台围绕编辑级科研治理美学对视觉层级进行了系统升级，并新增本体演进风险分层与非对称基准概览卡片（`#evolution-benchmark-card`）。

本文件为设计系统唯一导航入口，规范层级说明见 [design/README.md](design/README.md)。精确颜色、字体与空间 token 由[基础规范](design/02-foundations.md)统一管理，工作台交互回归与工程校验结果统一记录于 `artifacts/workbench-select-interaction-report.json`、`artifacts/workbench-date-interaction-report.json` 与 `artifacts/local-validation-report.json`。

| 阅读主题 | 规范与依据 |
| --- | --- |
| 设计目录说明 | [设计目录导航](design/README.md) |
| 基础视觉与字体 Token | [02 基础规范](design/02-foundations.md) |
| 系统架构与边界 | [架构说明](docs/03-architecture.md) |
| 生产部署与权限说明 | [部署指南](docs/38-operational-deployment.md) |
| 前端工作台自动化回归 | [工作台测试集](tests/test_workbench.py) |

`MUST` 为必须、`SHOULD` 为建议、`MAY` 为可选；视觉升级保持所有既定 DOM ID、语义边界、数据隔离与无障碍保护不变。

## 视觉与信息层级规范

`src/ontolens/static/style.css` 与 `src/ontolens/static/index.html` 中落地了统一的企业级科研治理视觉系统：
- **画布、容器与深海蓝导航侧栏**：采用温润浅瓷灰画布（`#f4f6f9`）与分层阴影面板（`.panel`、`border-radius: 14px`）；`.app-sidebar` 采用深海蓝纵向渐变（`#16222e` → `#101923`），搭配品牌分隔线、10px 导航胶囊及带 `#7cc0ff` 左侧高亮条的激活状态。
- **平静状态反馈与版本徽章**：顶部 `#workspace-scope` 信息条（`演示沙箱模式` / `业务资料工作区`）采用平静靛蓝渐变（`#eef4fc` → `#f5f8fc`）替代高告警色调；`#connection-state` 采用翡翠绿状态胶囊，`.version-stamp` 采用独立卡片式徽章呈现当前生效快照。
- **KPI 概览与核验决定核心区**：`.overview-card` 采用圆角分层卡片并配以渐变图标徽章与等宽统计数字；主操作按钮（`.primary`）采用深海蓝渐变，快捷场景（`.presets`）采用分段胶囊样式；空状态 `.evidence-map` 采用深海蓝径向光晕画布与毛玻璃节点胶囊；裁决横幅（`.decision-banner`）配合语义渐变与高对比独立批准数量卡（`.quantity-result`），`.evidence-node` 采用独立圆角证据卡片。
- **来源、版本对比与基准实验卡片**：来源与历史条目采用 `.list-card` 卡片化边界，变更影响对比清晰区分 `.change-side` 前后状态；`基准实验` 视图内置 `#evolution-benchmark-card`，以 CSP 安全的进度条样式直观呈现 v1 96 条实测风险分层拦截率（100% vs 50% vs 0%）与 v2 30 题非对称基准结构总览。
- **无障碍与减少动效兜底**：保留 ≥44px 触控热区、全视口响应式拓扑（`320/390/760/1100/1440px` + 200% 缩放零横向溢出），并在样式表末尾显式保留 `@media (prefers-reduced-motion: reduce)` 对全部交互卡片与控件禁用动画、过渡与位移变换。

## 工程入口

实现与静态资产位于 `src/ontolens/`。发行包与主命令为 `ontolens`，环境变量前缀为 `ONTOLENS_*`，页面认证请求头为 `X-OntoLens-Token`。

公开工作台实景主图位于 [docs/assets/ontolens-workbench.png](docs/assets/ontolens-workbench.png)（1440×900 实景渲染，基于隔离合成演示沙箱）。README 与技术文档中的截图、指标均严格绑定对应来源性质与验证收据；真实试点环境下的多设备实测、原生读屏与领域专家盲评继续作为独立准入条件分项记录。
