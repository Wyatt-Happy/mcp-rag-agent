<div align="center">

<a href="https://github.com/Wyatt-Happy/mcp-rag-agent">
  <img src="./docs/assets/brand-banner.svg" alt="MCP RAG Agent Banner" width="100%" />
</a>

<br />

<h3>面向个人与研发团队的智能知识工作台 · Apple 液态玻璃界面 · 3D 动态知识球体 · MCP & Hybrid RAG</h3>

<p>
  <a href="./LICENSE"><img src="https://img.shields.io/badge/License-Apache_2.0-0071e3?style=for-the-badge" alt="License" /></a>
  <img src="https://img.shields.io/badge/Vue-3.5-42b883?style=for-the-badge&logo=vuedotjs&logoColor=white" alt="Vue 3.5" />
  <img src="https://img.shields.io/badge/TypeScript-7.0-3178c6?style=for-the-badge&logo=typescript&logoColor=white" alt="TypeScript" />
  <img src="https://img.shields.io/badge/Vite-8.3-646cff?style=for-the-badge&logo=vite&logoColor=white" alt="Vite" />
  <img src="https://img.shields.io/badge/MCP-Protocol-0f172a?style=for-the-badge" alt="MCP Protocol" />
  <img src="https://img.shields.io/badge/Hybrid_RAG-RRF_+_BGE-38bdf8?style=for-the-badge" alt="Hybrid RAG" />
  <img src="https://img.shields.io/badge/Live_Demo-No_Backend-16a34a?style=for-the-badge" alt="Zero-Backend Demo" />
  <img src="https://img.shields.io/badge/Django-5.2-0c4b33?style=for-the-badge&logo=django" alt="Django" />
</p>

<p>
  <a href="#preview">界面预览</a> · <a href="#start">快速体验</a> · <a href="#install">自己部署</a> · <a href="./docs/DEPLOY_128GB.md">128 GB 单机指南</a> · <a href="#dgx">DGX 实测</a>
</p>

<p>
  <b>简体中文</b> | <a href="./README_EN.md">English</a>
</p>

</div>

**MCP RAG Agent** 把资料检索、流式问答和知识图谱放在同一个工作台。你可以先用浏览器预览，再把前后端部署到一台机器上。管理员、数据、模型和工具都由你自己配置。

<a id="preview"></a>

## 📸 界面实机预览

以下截图来自 1440 × 900 的浏览器演示，内容均为虚构示例。

<table>
  <tr>
    <td width="50%" align="center">
      <img src="./docs/assets/preview-login-aurora.png" alt="极光星海登录页与星轨晶核徽标" width="100%" />
      <br />
      <sub><b>极光星海登录页</b> · 原创「星轨晶核」徽标与冰川蓝玻璃登录卡（登录后播放流星描摹转场）</sub>
    </td>
    <td width="50%" align="center">
      <img src="./docs/assets/preview-workspace-light.png" alt="Apple Glacier 液态玻璃对话工作台与原文预览" width="100%" />
      <br />
      <sub><b>Apple 液态玻璃工作台</b> · 多步骤 Agent 轨迹、Markdown 表格与可点击引用 PDF 预览抽屉</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="./docs/assets/preview-knowledge-sphere.png" alt="深色模式 3D 动态知识球体" width="100%" />
      <br />
      <sub><b>3D 动态知识球体</b> · Fibonacci 球面拓扑、四元数惯性旋转、玻璃星轨环与光纤弧线</sub>
    </td>
    <td width="50%" align="center">
      <img src="./docs/assets/preview-palette-files.png" alt="12 色实时调色盘与文件工作台" width="100%" />
      <br />
      <sub><b>12 色实时调色盘与文件空间</b> · 浅/深双模式 6 组精选氛围，磨砂文档卡片实时联动</sub>
    </td>
  </tr>
</table>

<a id="start"></a>

## 🚀 先体验工作台

准备 Git 和 Node.js 24。用下面的命令启动只监听本机的演示页面。

```bash
git clone --single-branch --branch main https://github.com/Wyatt-Happy/mcp-rag-agent.git
cd mcp-rag-agent/frontend
npm ci --ignore-scripts
npm run demo -- --host 127.0.0.1 --port 5173 --strictPort
```

- 打开 [演示工作台](http://127.0.0.1:5173/)，点开最近对话中的引用，在右侧查看模拟原文。输入新问题可以看到模拟流式回复和步骤记录。
- 访问 [登录演示](http://127.0.0.1:5173/?demo=login)，用任意虚构用户名和密码体验「星轨晶核」流星转场。不要输入真实密码。
- 进入「知识图谱」旋转、搜索和筛选 3D 知识球体。在右上角切换明暗外观和 6 组配色，共 12 种主题。使用 `Ctrl/Cmd + P` 快速跳转。

演示由 [Demo 模块](frontend/src/demo/)在页面内模拟接口，刷新后重置。正式构建和普通开发模式都不会因网址参数切入演示。需要真实登录、上传和问答时，请使用以下部署方式。

<a id="install"></a>

## 🛠️ 把前后端部署到自己的机器

**[128 GB 单机部署指南](docs/DEPLOY_128GB.md)** 包括从空机器准备 Docker、加载自有模型、登录、文件问答、容量调优和故障排查的完整步骤。只需一台 Linux 主机，无需公网域名。

| 你已有的资源 | 使用的文件 | 要准备的内容 |
| --- | --- | --- |
| 自有模型 API | [compose.yaml](compose.yaml) | 对话、向量和重排服务的地址。按需配置分类、图谱和密钥 |
| 只有一台机器 | 再加 [compose.models.yaml](deploy/compose.models.yaml) | 本机三个 GGUF 文件。对话服务可兼任分类和图谱抽取 |
| 有兼容的 NVIDIA GPU | 再加 [compose.gpu.yaml](deploy/compose.gpu.yaml) | 可用的容器 GPU 运行环境和匹配本机架构的推理镜像 |

在仓库根目录执行以下命令。刚完成演示的读者先按 `Ctrl+C` 停止 Vite，再执行 `cd ..`。新安装请先按上面的 `git clone` 命令下载代码，进入 `mcp-rag-agent`。

```bash
docker compose build init scanner
docker compose up -d
docker compose ps -a
docker compose cp web:/instance/localhost-ca.crt ./localhost-ca.crt
curl --cacert ./localhost-ca.crt https://127.0.0.1:8443/api/installation/status/
```

1. 确认 `init` 和 `migrate` 正常退出，`web` 变为 `healthy`。若网页还在启动，稍后重复最后一条命令。证书仅属于当前实例。
2. 按[证书说明](docs/DEPLOY_128GB.md#https)在浏览器中信任本次生成的本地证书颁发机构，再打开 [工作台](https://127.0.0.1:8443/)，创建自己的首位管理员。仓库不提供默认登录信息。
3. 如果还没有模型 API，在下列目录放好 `chat.gguf`、`embedding.gguf` 和 `rerank.gguf` 后启动本机推理服务。模型权重由你提供，保存在仓库外。

```bash
export MRA_MODEL_DIR="$HOME/mcp-rag-models"
docker compose -f compose.yaml -f deploy/compose.models.yaml up -d
docker compose exec -T web python /app/deploy/entry.py status
```

4. 进入 **管理 → 模型管理**，获取模型目录，验证并设为默认或启用。具体操作见[五种用途的配置表](docs/DEPLOY_128GB.md#models)。本机示例的对话、向量和重排地址依次是 `http://chat:8080`、`http://embedding:8080`、`http://rerank:8080`。这些名称只在容器网络中生效。
5. 到 **文件 → 上传文件** 选择一份自己的 UTF-8 文本，确认上传。在处理进度显示可问答后，新建对话，询问其中一个具体事实，点开回答的引用核对文件和原文。选择项目组可把检索限定在当前获准的组文件内。

在向量页的「已保存的模型」中，绿色「当前启用」标出新建索引使用的模型。若部署者单独指定了写入模型，管理员可测试其连通性，切换搭配不会替换它。已有索引保留各自的检索绑定。

> 首次安装为空实例。模型、凭据和资料由你提供，公网模型许可列表默认为空。[MinerU 解析](docs/DEPLOY_128GB.md#pdf)和[联网搜索](docs/DEPLOY_128GB.md#web-search)均未预设服务地址。解析需要你指定服务、密钥文件和允许处理的资料库。搜索需要自有 SearXNG 和管理员授权。纯前端演示不调用这些服务。

## 🧭 工作台如何找到原文

```mermaid
flowchart LR
    UI["Vue · Liquid Glass"] <-->|"HTTPS / SSE"| API["Django ASGI"]
    API --> Auth["Session · CSRF · file permissions"]
    Auth --> Agent["Agent runtime"]
    Agent -->|Allowed tools| MCP["Local MCP servers"]
    Agent -->|Search| Search["Dense + BM25 · RRF"]
    API -->|Upload| Q["Redis · Celery"]
    Q --> Parse["Scan · parse · chunk"]
    Parse --> Embed["Embedding"]
    Embed --> M[("Milvus")]
    Parse --> Graph["Graph extraction"]
    M --> Search
    Graph --> Search
    Graph -->|Visible nodes| UI
    Search --> Rerank["Reranker"]
    Rerank --> Cite["Check source and access"]
    PG[("PostgreSQL")] --> Cite
    Cite --> LLM["Chat model"]
    LLM --> API
```

| 能力 | 实现入口 |
| --- | --- |
| 对话与引用 | [Vue 工作台](frontend/src/App.vue)展示流式回答、执行轨迹和引用。服务端按当前会话和文件权限核对来源 |
| 逐份整理文件 | 问「请给当前项目组做一份阅读指南，逐份写明资料用途并标出依据」。系统按[当前权限定位原文](backend/retrieval/inventory.py)，[每批最多整理 6 份](backend/conversation/file_inventory.py)，同名文件也各有引用 |
| 混合检索 | [检索服务](backend/retrieval/services.py)融合 Milvus 稠密向量与 BM25 候选，再交给重排模型 |
| 3D 知识球体 | [图谱组件](frontend/src/features/knowledgeGraph/)通过球面布局和四元数旋转展示可见实体、关系与出处 |
| 智能体和工具 | [智能体运行时](backend/agent_runtime/)按授权范围调度工具。[MCP 适配器](backend/agent_runtime/mcp.py)由部署者注册可信的本地只读工具 |
| 文件与索引 | [摄取任务](backend/ingestion/tasks.py)处理解析与发布，[文件模块](backend/documents/)管理权限、版本和进度 |
| 图谱恢复与故障定位 | [图谱批次记录](backend/knowledge_graph/batch_receipts.py)用于恢复提取并核对来源。[请求跟踪](backend/agent_runtime/diagnostics.py)通过响应头 `X-Request-ID` 关联服务日志 |

打开历史对话可以查看长回答的末尾引用。追问时，系统会重新检查来源权限。若生成文件清单时断线，满足恢复条件的任务会从尚未发出的批次接续。可按[逐份核对示例](docs/DEPLOY_128GB.md#inventory)在自己的实例中体验。

<a id="dgx"></a>

## DGX Spark 单机部署与调优

这是一组 **2026 年 12 月在一台 DGX Spark 上的分项实测**，供自托管时估算容量。模型、文档和服务地址均由部署者提供。不同日期的测试负载和配置不同，不能把各项峰值相加当成整机吞吐量。

### 哪些任务一起跑

| 组件 | 分工和并发 | 实现与限制 |
| --- | --- | --- |
| Django ASGI、Celery、Redis | 参考部署使用 1 个 Web 进程。业务、图谱、资源采集各 1 个串行 Worker，定时任务另由 Beat 调度 | [队列路由](backend/config/settings.py)将资源采集与耗时任务分开，Web 进程数和正在生成的回答数分别计量 |
| Bonsai-2.5、Inkling-2 | 12 月 3 日双模型测试中各放行 2 路，同时完成 2 + 2 路请求。单模型第 3 路收到 HTTP 429 | 推理入口分模型限流。12 月 14 日的工作区使用 Bonsai 进行对话、规划和分类，图谱用 Bonsai-2.5。双模型测试没有将两者同时绑定为工作区的对话模型 |
| MinerU Standard | 12 月 8 日 GPU 服务配置为 1 个文件任务、文件内最多 100 个区域并发。11 页样本的解析服务耗时 51.84 秒 | 这是解析服务内部的并发。应用侧对独立 OCR 分片另设提交上限 |
| EmbeddingGemma 2 | GPU BF16 生成 768 维向量，写入通道每批最多 16 条 | [批量写入](backend/model_gateway/gpu_document_batch.py)只在配置了匹配的模型契约后启用。按索引代次核对模型和向量 |
| PostgreSQL、Milvus、BGE | PostgreSQL 保存权限、版本和证据定位。Milvus 召回稠密向量和 BM25 候选，`bge-reranker-v2-m3` 分批重排 | [检索实现](backend/retrieval/services.py)用 RRF 融合并复核权限，最多取 140 条候选，每批最多 64 条。普通自动问答最多提供 16 条证据 |

### 128 GB 统一内存怎么分配

CPU 和 GPU 共享一池内存。12 月 12 日的一次 Linux 采样显示系统可见 **119.69 GiB**，当时可用 **17.89 GiB**。下表按进程和容器估算，用于判断主要开销。共享映射可能重叠，不能再把 GPU 读数加到系统总量上。

| 采样时的服务 | Inkling | Bonsai | MinerU | BGE 重排 | Milvus |
| --- | ---: | ---: | ---: | ---: | ---: |
| 估算占用（GiB） | 29.58 | 26.97 | 25.56 | 3.08 | 1.24 |

这次采样没有独立的向量模型占用读数。估算值不代表固定配额，操作系统及其他进程也占用内存。12 月 3 日的双模型均衡负载测试中，最低可用内存约 29.3 GiB，期间换出约 213 MiB。更长上下文或同时运行 OCR 时需要重新测量。

### 怎样让问答和入库并行

- **让前台先用资源。** [压力检测](backend/ingestion/pipeline_pressure.py)每秒最多采样一次。发现问答排队、正在生成或 Linux 可用内存低于 10 GiB 时，[本机图片准备](backend/ingestion/services.py)从最多 12 个进程降到 4 个，[OCR 分片](backend/ingestion/ocr_pipeline.py)从最多 2 个在途任务降到 1 个，已提交的任务继续完成。[向量预计算](backend/ingestion/docx_warm.py)同时让出资源。
- **分批处理，最后统一发布。** 365.2 MiB 图文 DOCX 在模型已加载的隔离环境中，服务端从首片到收齐用时 **15.08 秒**。1,651 处图片去重后识别 1,335 张，分 7 批完成，保留每处来源。图片识别约 28 分 28 秒，与正文处理、向量计算重叠。解析结束时已预计算 29,416 条向量。最终 45,333 个切块进入有效索引，从首片到可问答共 **34 分 22 秒**，不含客户端公网传输。
- **检查回答实际用到了什么。** 12 月 14 日一次只读抽查中，Milvus 返回 100 条，BGE 按 64 + 36 重排，16 条进入生成，7 处引用全部通过原文、版本和权限核对。这个样本验证了处理路径，不用于估计总体准确率。

以上是历史环境的观测。仓库提供应用层的调度、检索和模型适配代码，模型权重、推理服务、主机限流和内存守护需在自己的机器上另行配置。

## 📚 开发与许可

已有 Python 应用可以从仓库根目录执行 `python -m pip install ./backend` 安装工作台内嵌的智能体运行时，使用 `from agent_runtime import AIApplication` 接入自己的身份、资料和工具。

[前端开发](frontend/README.md) · [后端与 SDK](backend/README.md) · [单机部署](docs/DEPLOY_128GB.md) · [English](README_EN.md)

项目采用 [Apache License 2.0](LICENSE)。第三方组件保留各自许可，参见 [PAI 切块组件来源](backend/ingestion/pai_chunking/PROVENANCE.md)。模型权重及其许可由使用者自行选择。
https://linux.do/
