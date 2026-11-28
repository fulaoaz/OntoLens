# OntoLens v0.5.0rc1 业务工作区部署与数据边界


本说明面向完整源码目录的实际启动和操作。默认业务库为空、登录后导入六类资料，不用合成数据替代业务事实。当前发布版本为 `v0.5.0rc2`，源码发布白名单 285 文件，全量七阶段离线验证均 exit 0（pytest 827 passed，详见 `artifacts/local-validation-report.json`）。Windows业务入口已提供；当前Linux业务与冷备恢复已有下述实测记录，新机冷启动和完整Nexent模型编排仍按各自证据判断，本文提供的命令不表示全部已执行。


## Windows首次启动

在源码根目录执行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -c requirements/runtime-constraints.txt -c requirements/validation-constraints.txt -e ".[workbench,jev,test]"
powershell -NoProfile -ExecutionPolicy Bypass -File .\start-operational.ps1 -Bootstrap
```

默认监听127.0.0.1:8768；本轮本机入口示例为 `-NexentUrl http://127.0.0.1:3000`，跨平台Python入口对应 `--nexent-url`，其他部署按实际端口填写。新库为operational_empty；已有合成active库不能混作业务库，入口会要求独立数据库而保留旧资料。自定义数据库/账户用Python入口 `scripts/run_operational.py --database <路径> --accounts <路径>`。

初始admin密码随机，只有本机 `.runtime/operational/initial-admin.txt` 含明文；账户文件只存PBKDF2哈希。不要截图、发送或提交这个文件。登录后以以下命令交互更换密码，确认可用再删除初始文件：

```powershell
.\.venv\Scripts\python.exe scripts/manage_access.py --auth-file .runtime/operational/accounts.json set-password admin
```

后续启动省略Bootstrap；CheckOnly检查配置，首次Bootstrap与CheckOnly结合会创建初始账户/会话库，不能把它称完全无写入。

## 账户与权限

```powershell
.\.venv\Scripts\python.exe scripts/manage_access.py --auth-file .runtime/operational/accounts.json add operator01 --name "业务操作者" --role operator
.\.venv\Scripts\python.exe scripts/manage_access.py --auth-file .runtime/operational/accounts.json add reviewer01 --name "复核记录者" --role reviewer
.\.venv\Scripts\python.exe scripts/manage_access.py --auth-file .runtime/operational/accounts.json list
```

add/set-password用getpass交互输入，不使用命令行明文密码。密码12–1024字符，PBKDF2-SHA256 600,000次随机盐；会话绝对8小时，Cookie为Strict/HttpOnly，Secure由实际TLS部署配置。改密码、角色或启停账户改变revision，使旧会话失效；退出撤销当前会话。

| 角色 | 读取 | 核验/解释/模型复核 | 导入/候选 | 追加复核 | 发布/回滚 |
| --- | --- | --- | --- | --- | --- |
| admin | 是 | 是 | 是 | 是 | 是 |
| operator | 是 | 是 | 是 | 否 | 否 |
| reviewer | 是 | 是 | 否 | 是 | 否 |
| viewer | 是 | 否 | 否 | 否 | 否 |

权限由服务器验证，不以按钮隐藏代替。资料/操作审计由ContextVar绑定已登录actor，导入操作者和复核人不能用网页随填值伪造登录身份。登录账号不代表获认证专业资质；角色权限是操作级，共享工作区尚未逐文档ACL/多租户隔离。

## 六类台账格式与授权记录

登录后在“原始资料”打开“导入业务台账”，从模板开始准备people、chemicals、lots、cabinets、issues、rules。前五可JSON/YAML/CSV，rules仅JSON/YAML；每份1–2,000,000字节，UTF-8或带BOM，不能上传空文件。

模板来自 `GET /api/ledger-bundles/template`，要通过当前登录会话读取。JSON/YAML按实体ID映射；CSV有唯一id列，classes/allowed_classes用JSON数组文字，banned用true/false，库存/上限为数值。rules遵循模板字段和本单位制度，不复制演示规则当真实适用规则。

| 组 | 最重要的绑定 |
| --- | --- |
| people | student/teacher、banned、classes、authorization_basis、valid_from/valid_until |
| chemicals | hazard_class、unit、per_issue_limit |
| lots | chemical_id引用、on_hand、available/expired/damaged |
| cabinets | allowed_classes |
| issues | 人员ID与已领/未归还危害类别 |
| rules | version、student_fraction、制度开关和incompatible_pairs |

导入要求label、basis、purpose、authorized_by、recorded_at和local_operation_authorized确认。记录的是操作者的授权声明，软件检查不认证签署人、文件真实或领域适用性；这些必须在具体业务接入时核对。

软件同时保留六原始来源与六规范化来源，绑定原hash/定位/版本。拒绝重复字段、非有限数、非法引用/类别/日期/单位等。台账导入所有external_model_allowed=false，非合成people固定private。

## 候选发布与业务核验

导入仅创建候选；查看检查、预览前后影响和来源绑定。admin确认业务发布使用confirm_publish=true及expected_active；active变化时刷新并重新预览，不能自动覆盖。回滚同样指定目标与显式确认，不删除过去记录。

发布后mode为imported_workspace，表单使用本次有效资料。核验结果是规则计算，不自动执行真实出库；补件跟进保持needs_review，必须补齐资料并形成新的核验才能得到新决定。

历史/导出固定当时run与快照，编辑草稿即时stale；上传或复核不会改过去决定。未知写入先查保存状态，查不到近期记录不能推断未写；不自动重复提交。

## 私有资料与模型调用

普通解释模型在任何来源private/未允许外发或上下文超限时，只发送固定枚举/计数摘要：status、action、reason_code、evidence_count及模式标记，不发送姓名/ID/引文/数量/日期。全部证据非private且明确获准外发时才可用permitted_evidence，界面须显示scope。

产品Nexent辅助报告始终用去标识摘要，专用ontolens_result_explainer须无tools、skills、子Agent及聊天metadata，不访问MCP业务资料。模型请求结果不能覆盖程序决定。

JEV在线必须显式live=true，只有获准且非private的来源参与；私有内容不能因勾按钮外发。配置存在或单次概率不证明语义可靠，普通检索/程序核验独立于在线服务。

### 可替换的决策模型

证据重排和引用复核由 `DecisionModelService` 选择适配器。`ONTOLENS_DECISION_PROVIDER=jev` 使用 TypeSafe 配置；设为 `structured` 时填写 `ONTOLENS_DECISION_BASE_URL`、`ONTOLENS_DECISION_MODEL`、`ONTOLENS_DECISION_API_KEY` 及 `ONTOLENS_DECISION_PROTOCOL`。协议可选 `chat_completions`、`responses`、`messages`；`disabled` 明确停用。密钥只写入本机配置或部署密钥管理，不放入浏览器请求、Agent包或源码。

中性 HTTP 入口为 `/api/evidence/review`，显式在线时最多一次请求、16000输入字符、1600输出tokens、20秒超时；字段缺失、未知答案、重复答案、非有限分数或超预算都会保留原候选并记录失败。Jev专用 `/api/evidence/jev` 固定使用Jev。MCP的 `evidence_review` 默认只核对本地引用，不隐式调用在线服务。

界面显示当前实际提供方和模型。通用模型输出是“未校准模型评分”；Jev输出是提供方支持概率，未默认在项目资料上校准。两类数值不能当作专业审核或自动发布依据。来源权限和显式在线许可对所有适配器一致；本体生成和结果解释的模型配置与此层独立。

## Nexent与端口

`ONTOLENS_NEXENT_BASE_URL` 按实际部署入口填写，`ONTOLENS_NEXENT_API_TOKEN` / `ONTOLENS_NEXENT_AGENT_ID` 只放本机环境。本轮恢复验证入口为 `http://127.0.0.1:3000`；历史 Windows override 使用13000，部署时以当前发布端口和实际健康请求为准。容器联动使用 `nexent-web:3000` 和 `nexent_network`。

当前状态由 `/api/integrations/nexent` 实际请求给出；observed_at、model_bound、tool_free、model_verified_at 与调用结果分别解释。Agent 为 `ontolens_compliance_review`，解释实例为 `ontolens_result_explainer`，MCP 为 `ontolens-local`。模型、工具与容器验证分别查看当前收据；服务错误和空解释不能记作成功。断连时核心核验独立可用，持续运行和新机另验。

目前已实际绑定八工具，七类工具有直调记录，`candidate_review`未执行；ALLOW、DENY、缺件与错版本拒绝四类直接调用通过。11月27日另通过正常HTTPS模型接口完成三类真实Agent编排：读取指定Skill、按实际参数检索与核验、取得成功工具收据，最终回答与程序结果一致。模型为`gpt-6.1-sol`，使用Chat Completions；三类任务共15个成功工具收据，其中缺件任务重复了三个MCP调用。对应本地编排验证记录留存于运行期归档，仅覆盖隔离合成资料。

Nexent 2.6.0接入当前工作台时，将对应Agent的`requested_output_tokens`显式设置为1600，与本项目每次调用的请求值一致；模型上限应不低于1600，本轮设置为4096。Agent预留值高于请求值时，平台会在模型执行前拒绝运行。调整该字段或绑定模型时，省略`enabled_tool_ids`和`enabled_skill_ids`可保留既有绑定；不要传空数组。工作台辅助报告使用独立无工具、无Skill和无协作Agent的解释实例。

本轮工作台另以专用无工具Agent完成一次真实按钮请求，报告返回ready，仅转发7个脱敏枚举或计数字段。报告前后程序决定、证据导出、活动版本及隔离数据库逻辑内容一致。对应验证记录留存于运行期归档；一次按钮请求不等于一次提供方物理生成，后者未完整观测。

## Docker与持久化

定义见[deploy/README.md](../deploy/README.md)。业务容器非root、no-new-privileges、drop ALL能力、仅127.0.0.1:8768映射；workbench/access SQLite在持久volume，整个.runtime/operational账户配置目录只读bind到/config，实际账户路径为/config/accounts.json。

先在主机生成账户，再构建启动；账户管理是主机CLI，只读目录bind允许看到主机原子替换后的新文件，账户revision改变立即使旧会话失效，无需为密码变更重建容器。目录不经Web静态暴露；业务DB与session DB另在/state持久volume，不能把/config内其他历史文件当当前业务库。

外部使用应经TLS反向代理，将 `ONTOLENS_COOKIE_SECURE=true`、`ONTOLENS_ALLOWED_HOSTS` 设为具体域名，不用通配符。未经认证的裸create_app只支持本机，不作为共享业务部署。Uvicorn默认不信任转发头；反代配置要与Host/Origin及实际TLS访问一致。

## 备份、恢复与验证

停止业务服务后备份整个关联工作库、access.sqlite3及accounts.json；原始/规范化来源和审计在工作库内。保留相关SQLite辅助文件，避免热拷贝只复制一个.db。初始明文密码文件不是常规备份必需。

恢复先用独立目录/数据库核对active版本、来源hash、历史/复核和账户状态，再切实际工作入口；不要覆盖唯一现有备份或删除演示库。容器volume删除命令不属于日常停止。

2026-11-26，当前冻结源码已构建唯一新镜像 `ontolens:0.5.0rc1-d027835`，ID为 `sha256:78035347c9889d1a03c70202f262597088a2a9f86b6b1ce19ad866674ae82296`，固定Python基础镜像并包含OCR依赖。镜像内101个所核对文件及实际安装包内56个源码/静态文件摘要匹配冻结输入；冻结运行源清单SHA256为 `93466b6dcc1add6cfab58b88a23b53519f0873f87a1fce0d92fce5cd482d7979`。

本次使用全新专用bridge网络、独立源卷和恢复卷、两个一次性测试账户，HTTP仅绑定127.0.0.1。实际登录、角色拒绝、管理员显式发布、合成六台账、ALLOW/DENY/缺件、Linux独立重算均通过。干净停止源服务后，工作库、会话库及字节一致的accounts.json恢复到新卷；三个历史导出、活动版本和快照一致，备份内两个会话的原到期时间与CSRF保留，新登录和独立登出通过。缺件保留两项unresolved；模型请求为0，本次未重复OCR推理。

两个测试应用容器已停止，卷与完整私有备份保留，原有23个容器身份、镜像和挂载保持一致。原 `sha256:568d3eef1d2304017a11561a838fe4202ff40bd3d09d604a81524507d1d0761f` 镜像及标签保留为历史验收身份。对应容器构建、文件核对与冷备恢复记录留存于本地运行期验收归档。这些结果不覆盖真实用户账户、专业审核或最终提交ZIP的解包复现；此前预检包已通过21项解包检查，新模型联通证据待纳入更新后的附件。

开发验证使用显式 synthetic 隔离库，不对私有业务库跑写入 smoke。完整软件结果见 `artifacts/local-validation-report.json`；容器构建、业务流、重建/重启持久化和模型解释看各自收据。专项结果不能相加为全量测试数；真实资料、Linux 新机、长期运行和行业效果另验。
