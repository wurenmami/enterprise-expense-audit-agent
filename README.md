# 车企智能费控与合规审计 Agent

采购、销售、差旅和财务团队经常使用不同的台账。审计人员需要在报销单、OA 审批、供应商发票和差旅制度之间反复核对。跨单据拆分、周末缺审批和发票状态异常难以靠单张报销单发现，过度拦截也会拖慢合规单据的处理。

本项目用 Streamlit 展示制度查询、审计轨迹和人工冻结审批，用标准 MCP stdio 对接 SQLite 中的模拟 SAP、OA 和发票流水。确定性规则处理阈值、时效和明确的红线，模型综合剩余证据生成结构化结论。

## 版本范围

- **当前版本（v1.0 MVP）**提供公开费控制度查询、标准 MCP 协议工具查证，以及高危冻结操作的人工确认拦截（HITL），并附带 V1–V5 自动化量化评测报告。制度查询页按关键词匹配公开条款，审计 Agent 加载固定的公开政策文本作为判断依据。
- **生产环境扩展设计（Production Extensions）**包括基于角色过滤的检索（Role-filtered RAG）和企业级 RBAC。拟对接企业 SSO/IAM，对多部门机密内控红线实施细粒度访问隔离，并按授权角色控制冻结审批。

## 核心架构

```mermaid
flowchart LR
    user["业务人员与审计员"] --> ui["Streamlit 工作台"]
    ui --> lookup["公开制度检索"]
    docs["公开差旅制度"] --> lookup
    docs -->|"固定公开政策上下文"| agent["审计 Agent"]
    ui --> agent
    agent --> model["兼容 OpenAI API 的模型"]
    agent --> reads["MCP stdio 只读查证"]
    reads --> erp["SQLite：模拟 SAP、OA、历史发票"]
    agent --> rules["确定性规则与分级处置"]
    rules --> review["HITL：冻结建议待人工确认"]
    review -->|确认| write["MCP stdio 冻结工具"]
    review -->|驳回| manual["转人工处理"]
    write --> tx["单事务：更新报销状态并写审计日志"]
    tx --> erp
    user -.-> rbac["生产扩展：身份认证与 RBAC"]
    rbac -.-> scopedRag["生产扩展：按角色过滤可检索制度"]
    scopedRag -.-> lookup
    rbac -.-> review
```

实线为已实现链路。当前制度检索是公开文本的关键词匹配与固定政策上下文。虚线为生产扩展设计，涵盖制度访问范围和冻结审批权限。当前演示环境使用模拟 SAP 与 OA，尚未接入身份认证、RBAC 或真实 ERP。

### 分级处置

| 决策 | 处理条件 |
| --- | --- |
| `PASS` | 适用制度均满足，且没有超标或手续缺失 |
| `WARNING` | 住宿、招待或餐补超标，国旅例外材料不全，或外部招待缺 CRM 关联 |
| `FREEZE` | 供应商近 7 天含本单累计严格超过 10,000 元、敏感日期无 OA、发票已红冲或作废、报销逾期超过 30 个自然日 |

部分规则（如发票逾期、红冲状态、招待人数与 CRM 关联）依赖上游系统提供对应字段；当前演示数据库表（`sap_claims`）未包含全部字段，相关场景已通过完整仿真评测集（`eval_dataset.json`）覆盖验证。

红线优先于一般违规。周六、周日属于敏感日期，可用 `ERP_SENSITIVE_DATES` 补充节假日或其他敏感日期。敏感日期未查到同人同日的已批准 OA 记录时触发告警（当前演示工具接受同人同日的任意已批准 OA 记录；若生产业务要求严格匹配加班或外勤类型，需在工具端增加审批类型校验）。仅当适用制度明确要求审批时，工作日缺 OA 才影响审计评级。

Streamlit 前端流程在执行 SAP 冻结写入前要求人工确认；MCP 服务端工具（`freeze_claim_in_sap`）当前仅校验单据状态与冻结理由，工具端审批人身份与审批凭证鉴权属于生产环境扩展设计。

## 五轮评测

| 版本 | 用例 | 双重校验通过率 | D 类红线拦截率 | 正常单误杀 | 平均审计耗时 | 主要变更 |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| [V1](EVAL_REPORT_V1_baseline.md) | 15 | 53.3%（8/15） | 25.0%（1/4） | 0/4 | 1.89 秒 | 仿真评测基线 |
| [V2](EVAL_REPORT_V2.md) | 16 | 68.8%（11/16） | 50.0%（2/4） | 0/6 | 1.88 秒 | 住宿晚数与供应商七天窗口 |
| [V3](EVAL_REPORT_V3.md) | 16 | 62.5%（10/16） | 50.0%（2/4） | 0/6 | 4.25 秒 | 结构化 JSON、解析兜底与工具调用分阶段 |
| [V4](EVAL_REPORT_V4.md) | 16 | 75.0%（12/16） | 100.0%（4/4） | 0/6 | 1.42 秒 | 强制查证、工具计算与单轮结论 |
| [V5](EVAL_REPORT.md) | 16 | 100.0%（16/16） | 100.0%（4/4） | 0/6 | 0.70 秒 | 分级处置矩阵、一般违规与多条红线证据归集 |

数据为各轮实际运行记录。通过率同时要求决策匹配、核心词命中和模型裁判通过。红线拦截统计生成的待审批冻结建议。误杀分母采用当轮给出有效决策的正常单据数。耗时包含审计处理和模型请求，不含裁判。V2 新增一条两晚住宿用例，V3 至 V5 使用相同的 16 条用例。V3 到 V4 的红线拦截率从 50% 提升至 100%，平均耗时从 4.25 秒降至 1.42 秒。

V5 仿真用例 16/16 双重校验通过，D 类反舞弊红线用例 4/4 生成待审批冻结建议（评测模式注入仿真上下文替换实时查库，并以生成有效冻结建议衡量拦截效果，未写入正式 ERP 库）。

## 本地运行

需要 Python 3.12。项目根目录的 `.env` 至少包含以下配置。请将示例值替换为可用的模型与凭据。

```dotenv
OPENAI_API_KEY=your_api_key
OPENAI_MODEL=your_tool_capable_model
OPENAI_BASE_URL=https://api.openai.com/v1
```

`OPENAI_BASE_URL` 可省略，兼容接口填服务商提供的根地址。需要用独立裁判模型时设置 `EVAL_JUDGE_MODEL`，默认使用审计模型。模型服务会收到当前单据、公开制度和查证证据。

```bash
python3.12 -m venv .venv312
source .venv312/bin/activate
python -m pip install -r requirements.txt
python init_db.py
python -m dotenv --file .env run -- python -m streamlit run app.py --server.address 127.0.0.1
```

打开 [http://127.0.0.1:8501](http://127.0.0.1:8501)，进入「报销单 AI 自动审计」。可先选 `EXP-20261203-112` 演示供应商累计超限与待审批冻结，再查看审计轨迹。Windows 可用 `.venv312\Scripts\python.exe` 直接执行相同的 Python 命令。若项目绝对路径含冒号且 Python 拒绝创建虚拟环境，把环境建在项目外的常规目录。

批量评测使用独立上下文，不写入 ERP 数据库。运行前可另存上一轮报告。存在未通过用例时脚本仍生成报告，并返回退出码 1。

```bash
python run_eval.py
```

## Docker 一键部署

安装并启动 Docker Engine 或 Docker Desktop，确保 Compose 可用，并在项目根目录准备上述 `.env`。

```bash
docker-compose up --build
```

若安装的是 Compose 插件，等价命令为 `docker compose up --build`。默认访问 [http://127.0.0.1:8501](http://127.0.0.1:8501)，可在 `.env` 中用 `ERP_PORT` 更改宿主机端口。

Compose 在运行时加载 `.env`，数据库保存在 `erp-data` 命名卷的 `/data/enterprise_erp.db`。容器启动时自动初始化和迁移数据库。重复启动会保留已冻结状态和日志。普通的 `docker compose down` 保留卷，`down -v` 会删除卷及数据。

需要沿用宿主机数据库时，将 `enterprise_erp.db` 放在专用目录（例如 `./erp-data`），在 `.env` 中设置 `ERP_DATA_MOUNT=./erp-data`。请保证容器用户 UID/GID `10001` 对该目录及数据库可写，因为 SQLite 会在同一目录创建事务文件。复制现有数据库前先停止原实例，或使用 SQLite 备份命令生成一致的副本。

镜像使用非 root 用户运行，配置了 HTTP 健康检查，Compose 默认只绑定宿主机回环地址。构建上下文只包含应用代码、公开制度和仿真评测数据。模型凭据、内部制度文件及宿主机数据库由运行环境管理。
