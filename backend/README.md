# MCP RAG Agent · Backend

[中文首页](../README.md) · [English](../README_EN.md) · [单机全栈指南](../docs/DEPLOY_128GB.md) · [Single-host guide](../docs/DEPLOY_128GB_EN.md)

## 自托管与框架集成

使用 [Docker Compose](../compose.yaml) 安装完整工作台。首位管理员由部署者创建，模型服务在「管理 → 模型管理」配置。密钥、会话、对象和索引属于该安装实例。

| 入口 | 用途 |
| --- | --- |
| [config](config/) | Django 设置、路由、ASGI 和 Celery |
| [identity](identity/) · [knowledge_bases](knowledge_bases/) | 用户会话、权限和资料范围 |
| [documents](documents/) · [ingestion](ingestion/) | 上传、解析、版本和索引发布 |
| [retrieval](retrieval/) · [knowledge_graph](knowledge_graph/) | 授权范围内的混合召回、重排与图谱 |
| [conversation](conversation/) · [agents](agents/) | 对话、流式事件、任务调度和证据引用 |
| [model_gateway](model_gateway/) | 模型目录、用途绑定与推理请求 |
| [workspace_sdk](workspace_sdk/) | 在受信任的工作台进程内获取当前会话的授权上下文 |
| [agent_runtime](agent_runtime/) | 智能体执行、知识适配、模型接入和工具调度 |
| [operations](operations/) | 首装、授权校验、资源采集和维护 |

## 本地开发

以下命令在仓库根目录执行，适合开发 Django 接口、登录和前端联调。该模式使用独立 SQLite、内存消息代理和本机目录。实际文件入库、后台作业、Milvus 以及模型接入请按[全栈指南](../docs/DEPLOY_128GB.md)配置。

```bash
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-agent-local.txt -r requirements-tokenizer.txt
export MCP_RAG_MODE=local
cd backend
python manage.py migrate
python manage.py runserver 127.0.0.1:8000
```

在另一个终端启动[前端开发服务器](../frontend/README.md)。本地实例默认使用 `backend/.runtime/`，可在第一次启动前指定 `MCP_RAG_LOCAL_DIR`。保留同一套数据库和 `instance.key`，不要把该目录提交到 Git。

## 自己接入模型和工具

若只需要 Python 智能体运行时，可从仓库根目录运行 `python -m pip install ./backend`。导入名为 `agent_runtime`，使用 FastAPI 适配器时改用 `python -m pip install './backend[service]'`。该包只包含工作台使用的 39 个[运行时模块](agent-runtime.lock.json)，不打包网页、Django 业务应用或部署配置。完整工作台仍按上面的 Compose 方式部署。

独立接入[公开网页读取](agent_runtime/web_pages.py)时，运行 `python -m pip install './backend[web]'` 安装 DNS、HTML 和 PDF 解析依赖。宿主负责提供搜索服务和授权检查，在每次读取前确认任务仍在运行、用户仍有权限。完整工作台已包含这些依赖，按[部署指南](../docs/DEPLOY_128GB.md#read-pages)单独启用正文读取。安装依赖不会开启搜索或指定外部服务。

在仓库根目录用 Python 3.11 或更高版本执行 `python tools/verify_runtime.py`，可以[离线核对](../tools/verify_runtime.py)模块清单、SHA-256、相对导入、对话与搜索服务调用的函数签名，以及批量读取使用的回调参数。校验只读取源码，无需启动模型、数据库或工作台。

- 完整工作台通过管理员页面配置服务。公网模型只允许部署者在 `MCP_RAG_MODEL_ALLOWED_PUBLIC_ORIGINS` 中明确列出的 HTTPS 来源。Compose 将 `MRA_ALLOWED_HTTPS_ORIGINS` 映射到该设置。
- 独立使用[智能体模型网关](agent_runtime/gateway.py)的环境加载器时，由宿主进程提供 `MCP_RAG_AI_BASE_URL`、`MCP_RAG_AI_MODEL` 和可选的 `MCP_RAG_AI_API_KEY`。这些变量仅用于该加载器。
- 集成[知识 SDK](workspace_sdk/knowledge.py)时，从服务端已验证的运行上下文派生身份和范围。避免直接采用客户端提供的用户或资料库标识。
- [MCP stdio 适配器](agent_runtime/mcp.py)接受由宿主预先注册的可信本地程序和只读工具。宿主固定命令、允许的工具名及结果范围，用户输入只作为经校验的工具参数。
- 若将智能体嵌入独立 ASGI 服务，可按需安装 [requirements-service.txt](../requirements-service.txt)。对外提供服务前应由宿主处理认证、授权和凭据管理。

<a id="verification"></a>

## 会话回查、多步骤续答与原句定位

**会话回查。** [规划器](agent_runtime/workspace_plan.py)通过 `searchable_history` 获知宿主是否支持查询。工作台开启分阶段自动问答和工作区分组，且 HTTP 模型使用回环 IP 时，才会向有历史的会话提供此能力。[查询规则](agent_runtime/conversation_recall.py)支持按发言人、序号、短语和主题查找。独立 SDK 的宿主需要自行提供经授权的消息和校验逻辑。

[历史读取](conversation/history_lookup.py)限本人当前对话的既有消息。恢复和交付时会重新核对消息、权限及依赖来源。已失效的消息保留原序号位置，后续消息不会替补。服务端直接返回可核对的原话，未发送的草稿不会用作会话内容。历史中的工具指令不授予本轮新的执行权限。

**检索。** [自动选库](conversation/automatic_scope.py)只在规划已确定且没有其他可选库时跳过模型选库。[多库检索](retrieval/services.py)仅在单次请求内按查询文本、配置指纹和维度复用向量。各库独立核对授权与索引代次。重排时若上级段落挤占条款的输入空间，优先保留命中正文和来源。引用仍回到原始条款。

**续答。** [进度校验](conversation/continuation.py)将已完成的任务与原问题、执行代次、授权范围和来源绑定。明确停止后再次请求继续，会创建新的一轮。只有在同一会话中核验通过的进度才能沿用。单纯的流式重连继续使用原运行记录。

**复算。** [数量规则](agent_runtime/quantity_rules.py)从题面提取基数、增减量、单价、固定项、门槛与上限。[交付核验](agent_runtime/workspace_verification.py)核对运算数的出处、比较方向和漏答项。复核发现矛盾时，可以用同一批依据修订并再查一次。修订仍未通过时，不用草稿覆盖已交付的分项结果。

**并行复核。** 当工作台使用 `vllm` 接口，且模型主机为 `127.0.0.1`、`::1` 或 `localhost` 时，部分检查可以并行核对算式和条件。两个请求都要经过授权。第二个请求只能提出补查，不能免除第一项检查。其余端点沿用常规复核路径。

**原句定位。** [证据重验](conversation/evidence_reuse.py)只在满足条件的单项文档问答中使用，要求 HTTP 模型端点采用回环 IP。该路径会重新核对授权、文件版本、解析与索引代次，按当前资料编号定位能唯一对应的原句。没有可靠记录时仍按当前权限处理。Compose 中的 `chat` 服务名指向另一个容器，不能把它改成回环地址来开启此功能。

**部署。** 完整工作台需应用 [0016 迁移](conversation/migrations/0016_evidence_receipt.py)。新表仅存所属用户和本轮运行的标识、校验摘要及时间。PostgreSQL 的读写策略要求事务绑定匹配，且对应的已完成对话仍有有效回放记录。SQLite 本地开发不会执行 PostgreSQL 策略。部署和核对方法见[升级指南](../docs/DEPLOY_128GB.md#upgrade)。

## 长回答与兼容性

v0.5.2 的[多步骤问答](../README.md#multi-step)沿用现有接口和数据库。新建自动问答按目标与前置条件安排任务。每项单独记录进度、工具调用和引用，任务编号在本轮内从 1 开始。接入流式接口时，按 `task_id` 归属事件，按各项自己的引用列表解析编号。未标明任务的进度属于整轮对话，旧记录可以没有任务列表。

[交付核验](agent_runtime/workspace_delivery.py)会对照原始问题检查多项结果。补查必须对应用户原话，新增线索须能在重新核准的原文中找到。这个环节不能自行追加联网或 MCP 工具调用。旧会话保留保存时的范围限制，重新读取原文仍需通过当前权限检查。

v0.5.3 的[任务调度](agent_runtime/workspace_turn.py)把总答复安排在补查和核验之后。单项完成后直接交付。多项任务仅在整轮完成、最后一项由服务端标记 `final_summary: true` 且答复可见、有正文时收起过程。整轮的 `answer` 和 `citations` 对应总答复，各项仍保留自己的引用编号。旧记录没有标记或总答复不可见时，保留当前授权范围内的分项内容。

续答事件和历史记录可带 `anchor_run_id`，指向同一会话中经服务端确认的早先一轮。客户端据此关联中断记录，保留每条用户提问。读取资料前就主动停止时，服务端核对会话归属、权限和取消事件，返回停止状态，不回放原始事件内容。上述字段均无需客户端提交。

v0.5.1 沿用现有问答接口，无需增加必填参数或做数据库迁移。默认 Compose 已开启对话调度。新建的自动问答可在原有授权内补查明确指定的资料，选定项目组不会触发全组逐份扫描。恢复旧对话时仍按原任务的范围和权限核对来源。

工作台将明确标记的草稿与可见正文分开，保留模型单独返回的推理事件。联网回答中的网址按已取得的搜索结果核对。四则运算可以校验数值来源和执行算式，公式是否适用仍需结合原文判断。

- [模型网关](agent_runtime/gateway.py)默认省略 `max_tokens`，生成不设总时限。独立 Python 调用可显式传入 `max_tokens` 和 `timeout`。建连、检索和其他非生成操作各有自己的限制。
- [配额结算](conversation/turn_tasks.py)读取 `model_budget.accounting_tokens` 作为本次请求的预估额度。旧事件的 `max_tokens` 仍可读取。实际用量以推理服务的计量为准。
- [文件清单](conversation/file_inventory.py)在规划器内部使用 `inventory`，前端继续收到 `retrieve`。只对当前可问答的版本提取依据。恢复时校验任务、输入摘要和已发送的事件，沿用原引用序号。
- [图谱批次](knowledge_graph/batch_receipts.py)可以识别旧版生成参数留下的记录。恢复时仍需通过签名、有效期和输入核对。升级时请保留本实例的密钥和数据卷。
