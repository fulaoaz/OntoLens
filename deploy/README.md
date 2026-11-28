# OntoLens v0.5.0rc2 业务容器

本目录提供带身份认证与隔离持久化的生产容器编排，入口为 `ontolens.web:create_app`，环境变量前缀 `ONTOLENS_*`，鉴权请求头 `X-OntoLens-Token`。账户、权限矩阵与备份细则见 [部署指南](../docs/38-operational-deployment.md)。

## 1. 准备本地管理员账户

在源码根目录初始化环境并生成管理员账户（不自动启动服务）：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\start-operational.ps1 -Bootstrap -CheckOnly
.\.venv\Scripts\python.exe scripts/manage_access.py --auth-file .runtime/operational/accounts.json set-password admin
```

初始密码仅写在本机 `.runtime/operational/initial-admin.txt`，改密登录确认无误后建议删除。账户文件只存哈希，严禁写入镜像、`.env.example` 或命令行参数。

## 2. 构建与启动

```powershell
docker compose -f deploy/compose.yaml config
docker compose -f deploy/compose.yaml build ontolens
docker compose -f deploy/compose.yaml up -d ontolens
docker compose -f deploy/compose.yaml ps
```

- 默认监听 `http://127.0.0.1:8768/`，可通过 `ONTOLENS_PORT` 调整宿主机端口。
- 如需将本地 RapidOCR 模型打包进镜像离线运行，构建前设置 `ONTOLENS_INSTALL_OCR=true`。
- 容器默认非 root 运行，工作库与会话库挂载于 `/state` 命名卷，账户配置以只读方式挂载至 `/config/accounts.json`；日常停机使用 `docker compose -f deploy/compose.yaml stop ontolens` 保留数据卷。

## 3. 公网反代与可选 Nexent 联调

- **HTTPS 反代**：配置 TLS 反向代理，启用 `ONTOLENS_COOKIE_SECURE=true` 并锁定精确的 `ONTOLENS_ALLOWED_HOSTS`（禁止通配符）。
- **挂载 Nexent 网络**：准备 `nexent_network` 与凭证后运行：
  ```powershell
  docker compose -f deploy/compose.yaml -f deploy/compose.nexent.yaml up -d ontolens
  ```
  容器内对应 Agent 为 `ontolens_compliance_review`，MCP 服务为 `ontolens-local`；解释实例 `ontolens_result_explainer` 不挂载工具与 Skill，只接收摘要，不能改写业务决定。

## 4. 冷备恢复与安全边界

停机后应同步备份 `/state` 命名卷、账户目录及 SQLite 伴生文件；在独立容器迁移恢复时，需同时校验活动快照版本、`SHA256` 证据包完整性及会话失效状态（参见 [容器收据](../artifacts/operational-deployment-20261009-ontolens.json)）。容器健康检查只表示 HTTP 端口可用，不替代真实台账上线验收。
