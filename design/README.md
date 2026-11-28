# 设计规范 (`design/`)

工作台前端的视觉、交互、无障碍与状态行为由根目录 [design.md](../design.md) 统一规定，基础设计 Token 以本目录 [02-foundations.md](02-foundations.md) 的 frontmatter 为唯一权威来源。

所有界面与交互约束须配合 [tests/test_workbench.py](../tests/test_workbench.py) 及浏览器回归报告（`artifacts/workbench-select-interaction-report.json`、`artifacts/workbench-date-interaction-report.json`）共同验证，业务权限与生产部署约定见 [38-operational-deployment.md](../docs/38-operational-deployment.md)。
