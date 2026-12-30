# 在一台 128 GB 主机上运行 MCP RAG Agent

[中文首页](../README.md) · [English](DEPLOY_128GB_EN.md) · [DGX 分项实测](../README.md#dgx)

这条路线从空实例开始，在同一台 Linux 机器上运行前端、后端、数据库、检索、任务队列和模型。**你自己创建管理员，自己选择模型，自己上传文档。** 首次使用一份短文本即可走完问答流程。需要处理 PDF 或扫描件时再配置 [MinerU](#pdf)。

| 目标 | 从哪里开始 |
| --- | --- |
| 先看界面 | [纯前端演示](../README.md#start)，无需容器 |
| 已经有模型 API | 完成 1–3，跳过 4，在第 5 步填写自己的地址和密钥 |
| 主机上还没有模型 | 按顺序完成 1–6。第 4 步选择 CPU 或 GPU |
| 需要估算并发和内存 | 看[资源分配](#capacity)和[历史实测](../README.md#dgx) |

## 1. 准备主机

命令按 Linux Bash 编写，默认在同一个终端运行。128 GB 指主机内存。DGX Spark 使用统一内存，普通服务器的独立显存需另外核算。为镜像、构建缓存、模型、原文件、解析产物、索引和备份单独留出磁盘空间。实际需求取决于模型与文档规模。

1. 准备 Git、curl、OpenSSL 和 Docker Engine，使用带 BuildKit 和 `docker compose` 插件的当前稳定版。空白 Ubuntu 主机可按 [Docker 官方安装步骤](https://docs.docker.com/engine/install/ubuntu/)设置软件源，安装 Engine、Buildx 和 Compose。已安装 Docker 的机器直接使用现有环境。
2. 确保当前账号可以运行 Docker，机器能获取镜像、系统软件包、Python 和 npm 依赖。扫描服务会更新病毒库。模型权重也可以提前准备好。
3. 只有选择 GPU 时才需要兼容的驱动和 [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html)。在 ARM64 机器上请确认所选推理镜像提供 `linux/arm64`，并且 CUDA 版本匹配驱动。

```bash
git --version
docker version
docker compose version
uname -m
free -h
df -h .
git clone --single-branch --branch main https://github.com/Wyatt-Happy/mcp-rag-agent.git
cd mcp-rag-agent
```

以下命令都从 `mcp-rag-agent` 根目录执行。若本机已有同名 Compose 项目，第一次启动前设置独立的 `COMPOSE_PROJECT_NAME` 并始终沿用。端口冲突可提前设置 `export MRA_HTTPS_PORT=9443`，同步调整下文 URL。默认只发布 `127.0.0.1:8443`。

## 2. 构建并启动基础服务

默认安装包含知识图谱，图谱路径重排保持关闭。**只有在空数据库首次安装且确定不需要图谱时**，才在构建前执行 `export COMPOSE_FILE=compose.yaml:deploy/compose.no-graph.yaml`。如果第 4 步另加模型或 GPU 配置，请在相应的 `COMPOSE_FILE` 值末尾追加 `:deploy/compose.no-graph.yaml`。使用[这个覆盖文件](../deploy/compose.no-graph.yaml)时，跳过后文的图谱模型和 `mra-graph` 队列，其他服务照常运行。已有图谱表的数据库会拒绝无图谱模式。

```bash
docker compose config -q
docker compose build init scanner
docker compose up -d
docker compose ps -a
```

首次构建会花一些时间。[基础编排](../compose.yaml)用同一个应用镜像运行多个角色。根据[启动依赖](https://docs.docker.com/compose/how-tos/startup-order/)，先准备卷，再启动数据库和迁移，最后加载应用。

| 服务 | 运行内容 | 正常状态 |
| --- | --- | --- |
| `init`、`migrate` | 为本实例生成凭据与证书，执行数据库迁移 | 完成后 `Exited (0)` |
| `database`、`queue` | PostgreSQL 17 保存业务状态，Redis 传递任务 | `healthy` |
| `milvus` | [Milvus 单机服务](https://milvus.io/docs/install_standalone-docker.md)，内置 etcd 并使用本地存储 | `healthy` |
| `scanner` | [ClamAV](https://docs.clamav.net/manual/Installing/Docker.html) 通过 Unix socket 扫描上传内容 | 等待病毒库加载后 `healthy` |
| `web` | 通过一个 HTTPS 入口提供 Vue 静态资源和 Django ASGI | `healthy` |
| `bootstrap` | 首装后创建服务身份、发布授权校验信息并刷新 | 持续运行，首装前等待管理员 |
| `worker`、`graph`、`collector`、`scheduler` | 普通任务、图谱任务、资源采集及单个 Beat 调度器 | 首装成功后开始消费和调度 |

数据库、Redis、Milvus 和模型不向宿主机发布端口。Milvus 依靠内部网络隔离，示例未启用独立的 Milvus 账号验证。不要向这些网络接入不受信任的容器。

<a id="https"></a>

## 3. 信任当前实例并创建管理员

等 `web` 就绪，在部署主机执行以下命令。它们只导出本地 CA 的公开证书。

```bash
docker compose cp web:/instance/localhost-ca.crt ./localhost-ca.crt
openssl x509 -in ./localhost-ca.crt -noout -fingerprint -sha256
curl --cacert ./localhost-ca.crt https://127.0.0.1:8443/api/installation/status/
```

1. 在浏览器的证书管理页面，将刚刚导出的 `localhost-ca.crt` 加入自用浏览器配置的受信任证书颁发机构。确认指纹和上一步一致。保留证书校验，勿把私钥、实例卷或凭据复制到客户端。
2. 在同一台机器上打开 [https://127.0.0.1:8443/](https://127.0.0.1:8443/)。地址中的回环指向浏览器所在机器。无桌面的主机请从自己受信任的管理环境访问主机回环端口。本示例未配置公网入口。
3. 填写新的管理员账号和强密码，确认后点击「初始化管理员」。首装后服务会重新载入，若连接短暂中断，等待页面恢复后登录即可。已经初始化的实例直接显示登录界面。
4. 登录后等后台服务完成初始化，再查看配置状态。

```bash
docker compose exec -T web python /app/deploy/entry.py status
```

检查 PostgreSQL TLS、Redis、Milvus、ClamAV 和 `Bootstrap ready`。队列名应包含 `celery`、`mra-graph`、`mra-resource`。模型尚未配置时显示 `none` 属于正常情况。状态命令只读取服务和配置，不上传文件，也不生成回答。

## 4. 没有模型 API 时，在本机运行模型

[模型配置](../deploy/compose.models.yaml)通过 [llama.cpp 服务](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md)加载三个本地 GGUF 文件。选择与你的语言、上下文长度和任务相符的模型。宿主机目录只读挂载到容器，避免在里面放无关文件。

| 文件名 | 所需能力 | 配置中的别名 |
| --- | --- | --- |
| `chat.gguf` | 支持聊天模板的指令模型，可用于分类与图谱 | `workspace-chat` |
| `embedding.gguf` | 支持 `mean` 池化的文本向量模型 | `workspace-embedding` |
| `rerank.gguf` | 支持 `rank` 池化的交叉编码重排模型 | `workspace-rerank` |

**已有权重**时，把单文件模型按上表命名并放到 `$HOME/mcp-rag-models`，确认容器可以读取文件。分片权重应按发布者说明合并。不同用途不能简单复用同一个文件。

```bash
export MRA_MODEL_DIR="$HOME/mcp-rag-models"
mkdir -p "$MRA_MODEL_DIR"
ls -lh "$MRA_MODEL_DIR"/{chat,embedding,rerank}.gguf
```

<details>
<summary>缺少权重时，可选用这组公开文件了解接入流程</summary>

先阅读 [Qwen2.5-3B-Instruct](https://huggingface.co/Qwen/Qwen2.5-3B-Instruct-GGUF/blob/main/qwen2.5-3b-instruct-q4_k_m.gguf)、[Nomic Embed Text](https://huggingface.co/nomic-ai/nomic-embed-text-v1.5-GGUF/blob/main/nomic-embed-text-v1.5.Q4_K_M.gguf) 和 [BGE Reranker](https://huggingface.co/gpustack/bge-reranker-v2-m3-GGUF/blob/main/bge-reranker-v2-m3-Q4_K_M.gguf) 的模型说明、许可、文件大小和校验值。这组文件用来说明接口配置，未用它测量首页的 DGX 数据。长文、多语种和复杂任务需要按实际需求选择模型。

以下命令会从 Hugging Face 下载文件。只在准备好存储空间并接受相应许可后执行。已准备好自己的文件则跳过。

```bash
export MRA_MODEL_DIR="$HOME/mcp-rag-models"
(
  set -eu
  umask 077
  mkdir -p "$MRA_MODEL_DIR"
  cd "$MRA_MODEL_DIR"
  for file in chat.gguf embedding.gguf rerank.gguf; do
    if [ -e "$file" ]; then printf 'Already exists: %s\n' "$file"; exit 1; fi
  done
  curl -fL --retry 3 -C - -o chat.part \
    https://huggingface.co/Qwen/Qwen2.5-3B-Instruct-GGUF/resolve/main/qwen2.5-3b-instruct-q4_k_m.gguf
  curl -fL --retry 3 -C - -o embedding.part \
    https://huggingface.co/nomic-ai/nomic-embed-text-v1.5-GGUF/resolve/main/nomic-embed-text-v1.5.Q4_K_M.gguf
  curl -fL --retry 3 -C - -o rerank.part \
    https://huggingface.co/gpustack/bge-reranker-v2-m3-GGUF/resolve/main/bge-reranker-v2-m3-Q4_K_M.gguf
  sha256sum chat.part embedding.part rerank.part
)
```

依次核对三个 SHA-256 值，确认与发布页面一致后再执行下列命令。长期使用建议在自己的部署记录中固定所选文件版本及镜像摘要。

```bash
(
  set -eu
  cd "$MRA_MODEL_DIR"
  for role in chat embedding rerank; do
    test -s "$role.part" && test ! -e "$role.gguf" || exit 1
  done
  for role in chat embedding rerank; do mv -n "$role.part" "$role.gguf"; done
)
```

</details>

**选择一种运行方式。** 以下命令用 `COMPOSE_FILE` 固定多个配置文件。重新打开终端时先重复同一组 `export`。保留现有项目名和端口设置。

### CPU 方式

```bash
export MRA_MODEL_DIR="$HOME/mcp-rag-models"
export COMPOSE_FILE=compose.yaml:deploy/compose.models.yaml
docker compose config -q
docker compose up -d
docker compose ps -a
docker compose exec -T web python /app/deploy/entry.py status
```

### NVIDIA GPU 方式

[GPU 配置](../deploy/compose.gpu.yaml)让对话和向量服务使用 GPU，重排留在 CPU。可通过 `MRA_CUDA_IMAGE` 指定匹配本机平台与驱动的 [llama.cpp 容器镜像](https://github.com/ggml-org/llama.cpp/blob/master/docs/docker.md)。

```bash
export MRA_MODEL_DIR="$HOME/mcp-rag-models"
export COMPOSE_FILE=compose.yaml:deploy/compose.models.yaml:deploy/compose.gpu.yaml
docker compose config -q
docker compose up -d
docker compose ps -a
docker compose exec -T web python /app/deploy/entry.py status
```

首次加载模型可能需要等待。三个服务在 `docker compose ps` 中显示就绪后再继续。若无法加载，使用 `docker compose logs --tail 50 chat embedding rerank` 逐个检查架构、权重类型、文件权限和内存。

<a id="models"></a>

## 5. 用管理员账号接入模型

打开 **管理 → 模型管理**，逐项选择用途，填写 API 地址和密钥，点击「获取并选择模型」。使用第 4 步的内部服务时密钥留空，地址无需添加 `/v1`。在同一地址下配置多个用途时，每项都要单独保存。

| 用途 | 本机地址 | 选择的模型 | 操作 |
| --- | --- | --- | --- |
| 对话模型 | `http://chat:8080` | `workspace-chat` | 勾选、设为默认、验证并开放。确认新聊天的菜单可以选到它 |
| Embedding 模型 | `http://embedding:8080` | `workspace-embedding` | 验证并启用。以后切换向量模型需按页面提示重建索引 |
| 重排模型 | `http://rerank:8080` | `workspace-rerank` | 验证并启用 |
| 分类模型 | `http://chat:8080` | `workspace-chat` | 可复用对话模型，也可指定独立服务 |
| 图谱抽取模型 | `http://chat:8080` | `workspace-chat` | 确认允许该服务处理文档内容后再启用 |

**确认向量写入模型。** 按表中步骤启用后，在「已保存的模型」中找绿色「当前启用」。仅登记模型不会启用它。已有索引仍按各自的绑定检索。

若部署者单独指定了向量写入模型，页面会隐藏旧的读取配置，地址和密钥只读。点击「测试连通性」时，服务器向当前写入模型分别发送一次查询和一次文档向量请求，两次都使用固定示例文本。检查不会使用你的文件、保存配置或切换模型。若期间配置发生变化，页面会刷新状态，请确认当前模型后再操作。纯前端演示只模拟这个过程。

**接已有服务时**，将表中示例换成容器能访问的自有 API。容器中的 `127.0.0.1` 仅指向容器自身。对话服务要提供兼容的模型目录和流式对话接口。向量和重排端点应支持对应的推理任务。密钥只在管理员页面输入，勿提交到 Git。

**内容流向由你决定。** 对话可能包含问题与证据，向量、重排、分类和图谱模型需要相应的文本内容。只有你允许这些内容离开主机时才配置外部模型。公网来源默认不放行。确需使用时，将 `MRA_ALLOWED_HTTPS_ORIGINS` 设置为你自己的 HTTPS 来源，多个来源用逗号分隔。每一项都要明确写出端口，例如 `https://api.example.com:443`。不要填写 API 路径或 Key。保存后执行 `docker compose up -d`。

## 6. 完成第一次有出处的问答

1. 自己创建一份 UTF-8 文本，用一两句话写下容易核对的事实，例如一次活动的地点与日期。
2. 进入「文件」，点击「上传文件」，选择文件并确认。接收进度达到 100% 后，仍需等待分类、解析、向量生成、索引写入和校验。
3. 打开「处理进度」。只有出现可问答状态（接口 `qa_ready=true`）才表示索引可用。分类超时后可能按工作区规则归入默认资料库。归档成功和模型分类成功是两个状态。
4. 打开「新聊天」，选定已开放的模型。首次使用个人文件时不要限定到空项目组。提问时写明文件名并要求给出出处。
5. 核对答案中的具体事实，再点击引用，确认文档、版本与原文一致。只有引用编号并不能说明答案正确。图谱抽取异步运行，可能晚于问答就绪。

<a id="inventory"></a>

### 逐份核对文件和引用

准备两份简短的 UTF-8 文本，一份记录播种步骤，另一份说明如何整理观察照片。等两份文件都可问答后，选择包含它们的项目组。若文件只属于自己，请保持「不限定项目组」。

1. 提问「请为当前资料做一份阅读指南，逐份说明用途并引用原文」。逐份整理时，系统按当前可问答的文件版本各选一段原文，每批最多 6 份。它会提示无法核实的缺项，摘要校验失败时会改用原文摘录。
2. 点开两条引用，确认它们分别指向对应文件。关闭对话再打开，核对最后一条引用。追问「整理照片时应该先看哪份？」并检查回答依据。
3. 如果新上传的文件没有出现，先看处理进度、项目组共享范围和本人问答设置。只要文件权限或版本改变，就需要重新核对来源。

文件清单会把文件名和对应原文片段交给你配置的对话模型。请在使用前确认所选模型可以处理这些资料。文件清单本身无需联网搜索。

<a id="graph-window"></a>

### 图谱什么时候更新

文件达到可问答状态后即可检索原文。启用图谱的实例可在 **管理 → 图谱同步** 核对模型、机器身份、每晚自动运行状态和任务记录。使用无图谱安装时跳过此节。

1. 在第 5 步绑定自有图谱模型。确认允许该模型处理文件内容。在第 3 步的状态输出中核对 `mra-graph` 队列，使用 `docker compose ps graph scheduler` 确认图谱 Worker 与单个 Beat 调度器都在运行。
2. [定时任务](../backend/config/settings.py)每天 UTC 14:00 派发，即北京时间 22:00。抽取和实体合并可运行到次日 06:00。白天「立即运行」不可用，夜间手动派发每次最多处理 5 个文件版本。若管理页一直开着，跨时段后点击「刷新」。
3. 问答优先使用模型。窗口结束时只中断当前图谱任务的模型连接。下次运行会重新校验权限、来源、解析结果、模型和提示词，再从未完成的批次接续。超过 3 天未重新核验的临时记录会过期，相应批次需要重算。
4. 删除原件或全局封禁会停止该文件各版本的抽取并清除临时批次。删除会显示「已取消」，封禁时原任务会提示文件发生变化。个人隐藏文件或停用个人问答不会取消共享原件的抽取。

升级时按第 9 步让 `web`、`worker`、`graph` 和 `scheduler` 使用同一版应用镜像。若只想停掉定时扫描，可在仓库外的 Compose 覆盖文件中为这四个服务设置 `MCP_RAG_GRAPH_NIGHTLY_ENABLED: "0"` 并重新创建服务。要停止抽取，还需在模型管理中停用图谱模型。

<a id="capacity"></a>

## 7. 按一台机器的实际余量调并发

[DGX 历史记录](../README.md#dgx)使用了另一组模型与推理服务。此处给出公开 Compose 的起始配置。

| 项目 | 默认配置 | 如何调整 |
| --- | --- | --- |
| 工作台 | 1 个 Web 进程，最多 2 路问答，图谱抽取并发为 1 | `MRA_QA_SLOTS`、`MRA_GRAPH_SLOTS`。变更环境变量后再次运行 `docker compose up -d` |
| 后台并行准入 | Linux 可用内存不高于 15 GiB 或前台有问答时暂缓新增的可选并行工作 | 在 Compose 的本地环境中设置正整数 `MRA_PIPELINE_RESERVE_GIB`，映射到应用的 `MCP_RAG_PIPELINE_RESERVE_GIB`。上调会让后台更早让出资源 |
| 推理 | 对话 2 个槽位，总上下文 32,768，即每槽 16,384。向量与重排各 1 个槽位 | [模型编排](../deploy/compose.models.yaml)的 `--parallel` 和 `--ctx-size`。同一个对话服务也会处理分类和图谱请求 |
| 后台 | 普通、图谱和资源采集各 1 个单并发 Worker，另有 1 个 Beat | 保持采集独立、调度器单实例，先观察积压和内存再增减并发 |
| 文件 | 单文件 512 MiB、个人 5 GiB、工作区和资料库各 100 GiB | [基础配置](../compose.yaml)中的字节上限。限额不会预分配磁盘，解析器也有独立限制 |

用 `free -h` 查看主机可用内存，用 `docker compose stats --no-stream` 观察各服务。统一内存机器以系统可用量为准。先加载一个对话模型，再依次加入向量、重排与 OCR。若长上下文触发内存不足，先减少并行请求和上下文长度，或换较小的量化模型。普通 CPU 主机可以使用同一流程，延迟取决于本机性能。

**区分内存阈值和实际用量。** 15 GiB 用于决定何时启动额外工作。已经提交的任务、基本 OCR 和串行处理仍可继续，峰值时可用量可能跌破阈值。DGX 上 CPU 和 GPU 共用这池内存，请勿重复加总。

**向量写入。** [预热](../backend/retrieval/embedding_cache.py)按 64 个切块准备一个窗口，每次只执行一批文档向量推理。超过一个窗口、独立写入模型支持批处理、PostgreSQL 自动提交且前台空闲时，CPU 可以同时读下一窗口、写上一窗口的缓存。事务内、文档行级安全策略生效、指定执行连接或带执行检查回调时保持串行。第 4 步的通用模型配置不会自动复现[隔离对照](../README.md#benchmarks)中的 GPU 批量配置。

**长回答与超时。** 工作台默认由推理服务决定生成长度，不给生成过程额外设置总时限。模型上下文、服务端生成参数和代理超时仍会影响长回答。遇到中断时，先核查推理服务的结束原因和代理的流式响应设置。提高配额不会扩大模型上下文。文件解析和检索仍有各自的时间限制。

<a id="pdf"></a>

## 8. 可选的 PDF 与 OCR

本仓库提供 [MinerU Tasks 客户端](../backend/ingestion/mineru_local_client.py)。基础 Compose 未带解析服务器或权重，普通的 `/file_parse` 接口不能直接代替 Tasks API。

- 准备兼容 MinerU 4.3 Tasks 的自有服务和密钥，支持带 Bearer 认证的 `/v1/tasks`、分片上传、进度和 `/v1/files/{id}/content`。客户端限定带明确端口的 HTTP 回环地址。
- 容器部署时，让解析服务与调用它的 Worker 共享网络命名空间，或在同一命名空间提供仅回环可达的受控入口。宿主机回环与容器回环互不相通。若启用 Web 端预处理，还需给执行预处理的进程提供同等入口。
- 首次安装后运行第 3 步的状态命令，读取 `Workspace library ID`。在仓库外的 Compose 覆盖文件中，给 `bootstrap`、`worker` 和 `web` 设置 `MCP_RAG_MINERU_LOCAL_API_URL`、`MCP_RAG_MINERU_LOCAL_API_KEY_FILE` 与 `MCP_RAG_MINERU_ALLOWED_KB_IDS`。最后一项只填你授权的资料库编号，多个编号用逗号隔开，留空时不允许处理任何库。把自己的密钥文件从仓库外只读挂载至所填的容器内路径，确保应用用户可以读取。
- 将覆盖文件的绝对路径追加到当前 `COMPOSE_FILE`，多个文件之间用冒号分隔。若未设置该变量，先写入 `compose.yaml`。执行 `docker compose config -q` 和 `docker compose up -d`，再检查资料库范围。范围获准只代表通过授权检查的一项，服务和密钥仍需可用。
- **可选的公网 SDK 会上传文档内容。** 仅在确认可外发的独立安装中选择此方式。保留资料库范围，留空本机地址，显式设置 `MCP_RAG_MINERU_ALLOW_PUBLIC=1`、`MCP_RAG_MINERU_PUBLIC_API_URL`（由你核实的 HTTPS 地址，路径为 `/api/v4`）及 `MCP_RAG_MINERU_API_KEY_FILE`。不能沿用本机解析的授权切换至公网。不要把密钥放进 URL、页面或 Git。

<a id="web-search"></a>

### 可选的联网搜索

1. 自行部署可返回 JSON 的 SearXNG。工作台仅接受由你提供的 HTTP 回环或私网 IP 地址，可带端口。容器中的回环地址只指向所在网络命名空间。不要在地址里填写用户名、口令或查询串。
2. 在仓库外的 Compose 覆盖文件里为 `web` 和 `worker` 设置 `MCP_RAG_WEB_SEARCH_URL`，需要限制引擎时再设置 `MCP_RAG_WEB_SEARCH_ENGINES`。沿用第 8 步的方式加载覆盖文件，执行第 3 步的状态命令。此时 `Web search` 应显示 `disabled`。若显示 `not configured`，请检查地址和容器环境变量。
3. 在 **管理 → 模型管理 → 联网搜索** 填写原因并开启。允许联网后，检索词会交给你的 SearXNG，可能再发送至所选搜索引擎。问题中含有敏感信息时请保持关闭。要停用时先在管理页关闭，再移除配置并重新加载服务。

**只开启搜索时**，工作台使用结果的标题、摘要和网址，不会自动打开网页。若还有公开主题没查到，工作台可以从本轮原话中选出候选词。你配置的模型会收到完整问题、原检索词和候选词。只有审核通过且搜索仍开启，候选词才会发给 SearXNG。

<a id="read-pages"></a>

#### 可选的网页正文读取（v0.5.3）

**默认关闭。** 这一步会让应用服务器直接访问公开网站。只想看搜索摘要的话，到上一步即可。需要核对原文时，先确认允许对外查询 DNS 和访问公网 HTTPS，再将以下配置合入仓库外的 Compose 覆盖文件，保留前面设置的搜索地址和其他环境变量。

```yaml
services:
  web:
    environment:
      MCP_RAG_WEB_READ_PAGES: "1"
  worker:
    environment:
      MCP_RAG_WEB_READ_PAGES: "1"
```

1. 确认 `COMPOSE_FILE` 包含该文件，执行 `docker compose config -q` 和 `docker compose up -d web worker`。管理员仍需开启联网搜索。两个服务默认沿用系统 DNS。需指定解析器时才设置 `MCP_RAG_WEB_DNS_SERVER`，此时查询 A 记录。若需绑定本地源地址，再设置 `MCP_RAG_WEB_DNS_SOURCE`。两项都不预填。
2. 用无敏感内容的问题试查一则公开通知，点开引用核对日期和原句。工作台每批最多并行读取两个页面，必要时重新审核检索词并补查。若只有摘要，查看目标网站是否允许访问、正文是否包含所需信息。每个响应限制为 4 MiB。公开 PDF 由独立进程用 pypdf 提取文字，限 200 页、50 万字符，不做 OCR。上传文件的 [MinerU 配置](#pdf)保持独立。
3. 仅停用正文读取时，把两处值改回 `"0"` 并重新加载上述服务。要停止全部联网搜索，先关闭管理页开关。

**外发范围。** SearXNG 收到检索词，DNS 解析器收到目标域名，目标网站可见服务器出口地址和请求路径（含查询串）。工作台只通过 HTTPS 访问经校验的公网地址，重定向和页内跟读限同一主机，不携带登录 Cookie。你配置的模型可能收到问题、候选词和网页片段。请按数据使用要求选择模型和搜索引擎。纯文本问答无需接入 MinerU 或联网搜索。

## 9. 排错、停机与升级

定位故障时，可以在浏览器网络面板复制失败 API 响应头中的 `X-Request-ID`，在对应服务的日志里按 `request_id` 查找。图谱抽取保留可复用的批次记录。恢复时会检查来源与有效证据，丢弃无效候选不等同于整批缺失依据。

| 现象 | 优先检查 |
| --- | --- |
| `init` 或 `migrate` 非零退出 | 检查第一个错误、磁盘空间和卷是否同属本实例。不要通过删除持久卷处理启动错误 |
| 网页无法连接 | 检查 `web` 状态、端口、证书指纹和浏览器所在主机 |
| 模型列表为空 | 检查容器是否可访问模型端点、模型是否加载、用途与密钥是否匹配。对话还需开放 |
| 上传受阻或进度停滞 | 检查扫描服务、服务身份、三条活动队列、调度器和资源采样。再看具体失败阶段 |
| 检索不到 | 核对问答就绪、个人文件权限、项目组范围、索引代次与向量模型。检查是否需要重建索引 |
| 回复质量低 | 对照引用原文。若资料正确且回答失真，检查模型语言能力、指令遵循和上下文，必要时换用更合适的对话模型 |

保留启动时的 `COMPOSE_FILE`、项目名和环境变量。日志可能包含文件名或内部服务信息，分享前请先脱敏。

```bash
docker compose ps -a
docker compose logs --tail 60 init migrate bootstrap web
docker compose logs --tail 60 worker graph collector scheduler
docker compose logs --tail 60 scanner milvus
```

**暂停与恢复**时使用相同项目和配置，保留数据卷。

```bash
docker compose stop
docker compose up -d
docker compose exec -T web python /app/deploy/entry.py status
```

<a id="upgrade"></a>

### 升级到 v0.5.3 或当前 main

**升级前**，先记录当前 Git 版本、镜像和配置，在停止写入后完整备份卷及实例密钥。尤其要一起保护 `postgres`、`vectors`、`runtime`、`instance`、`anchors`、`signer`、`db-auth`、`redis-auth` 和 `https`。另行备份自己的模型、解析配置与密钥。不要使用 `down -v`。确认具有可恢复备份后再更新。

沿用现有 Compose 项目名、`COMPOSE_FILE` 和仓库外的配置。以下命令面向跟踪 `main` 的安装。若要固定在正式版，先确认工作区干净，再将第一行替换为 `git fetch origin tag v0.5.3` 和 `git switch --detach v0.5.3`，然后继续执行 Compose 命令。Compose 的 `migrate` 服务会先执行 Django 迁移，包括 [0016 独立证据表](../backend/conversation/migrations/0016_evidence_receipt.py)。旧对话不会补写证据摘要，缺少可靠记录时仍需按当前权限查证。

全会话查询要求工作台通过回环 IP 调用 HTTP 模型。默认的 `chat` 是另一个容器，直接改成 `127.0.0.1` 会指向工作台自己。请保留可用的服务地址，并按[后端说明](../backend/README.md#verification)核对功能范围。

```bash
git pull --ff-only
docker compose config -q
docker compose build init scanner
docker compose up -d
docker compose ps -a
docker compose logs --tail 30 migrate
docker compose exec -T web python /app/deploy/entry.py status
```

确认 `migrate` 退出码为 0 且 `web` 健康。若迁移失败，先检查第一条错误，保留数据卷。以下只读命令适用于随仓库提供的 PostgreSQL 服务，检查迁移记录、表策略和应用角色，无需读取会话内容。

```bash
docker compose exec -T database psql -X -v ON_ERROR_STOP=1 -U workspace -d workspace <<'SQL'
SELECT name FROM django_migrations
 WHERE app = 'conversation' AND name = '0016_evidence_receipt';
SELECT relrowsecurity, relforcerowsecurity FROM pg_class
 WHERE oid = 'public.conversation_evidencereceipt'::regclass;
SELECT policyname, cmd FROM pg_policies
 WHERE schemaname = 'public' AND tablename = 'conversation_evidencereceipt'
 ORDER BY policyname;
SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user;
SQL
```

预期依次看到 `0016_evidence_receipt`、两个 `t`、`evidence_read / SELECT` 与 `evidence_write / INSERT`，最后是两个 `f`。自管数据库请用实际应用角色检查。超级用户和带 `BYPASSRLS` 的角色会绕过 [PostgreSQL 行级安全策略](https://www.postgresql.org/docs/17/ddl-rowsecurity.html)，不应用来运行工作台。这些检查只核对数据库配置，文件问答仍需按第 5、6 步配置模型并核对引用。

若版本涉及数据库迁移，恢复时需要配套的旧代码、镜像和同一时间点的完整备份，避免混用不同实例或不同代次的卷。
