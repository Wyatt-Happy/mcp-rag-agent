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

**[v0.5.3 · 更快、更准确的问答架构](#whats-new)** · [正式版与更新说明](https://github.com/Wyatt-Happy/mcp-rag-agent/releases/tag/v0.5.3) · [128 GB 单机部署](docs/DEPLOY_128GB.md)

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

<a id="whats-new"></a>

## v0.5.3 · 更快、更准确的问答架构

> **从旧版升级**需先备份，再应用 [`conversation.0016_evidence_receipt`](backend/conversation/migrations/0016_evidence_receipt.py)。新装时 Compose 会自动执行迁移。已有实例请按[升级指南](docs/DEPLOY_128GB.md#upgrade)确认迁移成功。纯前端 Demo 仍使用模拟对话。

### 在长对话里找回原话

> 最早是谁提议在北门集合的？后来改到哪儿了？把我当时说的那句发给我。

工作台可以按发言人、顺序、短语或主题查找当前对话中你仍有权使用的消息。它会区分谁先写下这句话、谁后来转述，以及最后采用了哪项更正。你只想看原话时，服务端可以直接返回匹配的消息。需要重做时，系统会找回原始要求，再核对后续条件。

长对话按需分批筛选，主题查询可能多次调用模型。此功能适用于通过回环 IP 调用 HTTP 模型的分阶段自动问答。默认 Compose 的 `chat` 服务名不满足这一条件。详见[后端配置与权限](backend/README.md#verification)。

### 检索少做了哪些工作？

| 场景 | 本版改动 | 隔离对照结果 |
| --- | --- | --- |
| 已明确需要检索且仅有一个可用库 | 省去重复选库 | 4 对请求，完成耗时中位数从 5.92 秒降至 5.11 秒 |
| 两个库使用相同向量配置 | 同轮只计算一次查询向量，分别核验各库权限 | 4 对请求，每次向量调用从 2 次减至 1 次，完成耗时中位数从 5.20 秒变为 5.51 秒 |
| 上级段落很长 | 重排时先保留命中条款和来源，再补充周围内容 | 12 对请求中，目标条款排首并被引用的次数从 6 增至 12，完成耗时中位数从 7.62 秒降至 6.20 秒 |

这些小样本来自同源实现的隔离测试，使用合成问题、固定候选和实际模型服务。从规划完成后计时到回答结束，含测试转发开销。测试未覆盖真实向量库的查询时延。减少一次向量调用能节省计算，整轮响应仍受模型生成时间影响。

### 条件变了，哪种方案更划算？

> 需要 120 盒种子，现有 20 盒。甲每盒 6 元，另收 40 元。乙每盒 7 元，满 100 盒统一打九折。预算 700 元。请比较总价、差额和预算余量。如果总需求改为 119 盒呢？

这道示例的关键是**折扣看实际采购量**。两种情形只差一盒，结论却会反过来。

| 总需求 | 扣掉库存后 | 甲的总价 | 乙的总价 | 选择与余量 |
| --- | --- | --- | --- | --- |
| 120 盒 | 100 盒 | 100 × 6 + 40 = 640 元 | 100 × 7 × 0.9 = 630 元 | 乙省 10 元，剩 70 元 |
| 119 盒 | 99 盒 | 99 × 6 + 40 = 634 元 | 99 × 7 = 693 元 | 甲省 59 元，剩 66 元 |

表中是按题意手算的对照值。工作台会核对数字的用途、单位和适用条件，用程序复算有依据的算式。总答复发出前，还会检查各项结果、谁比谁便宜，以及是否答全了原问题。单位冲突或规则有歧义时，需要先核实条件。

### 多步骤问题，最后给出一份答复

> 先从春季计划里查出番茄品种，再对照种植手册，算算要在 5 月 1 日移栽，最晚哪天播种。

工作台会先查品种和育苗周期，核对原问题，必要时再补查。完成后，你会看到一份带出处的答复，说明播种日期是怎样倒推出来的。如果手册只写了发芽天数，答复会说明还缺哪项依据。只问「选了哪个品种？」时，单步答完就结束，省去一次总结调用。

**点「查看过程」核对出处。** 每一步都保留自己的阶段汇报、回答和引用。连续的工具调用会合成一行，点开能看到每次调用的结果和用时。总答复中的 `[1]` 和分项中的 `[1]` 各自指向对应的来源。重新打开对话时，展开过程才会加载尚未读取的明细。

**中断后接着问。** 查完品种后按了停止，可以在同一对话里说「继续完成刚才的任务」。工作台会重新核对已完成步骤的签名、权限和来源。核验通过后，从未完成处接着做。说「从头重做」会重新开始，改了移栽日期则会按新条件规划。点「查看完整过程」可以回看已关联的进度，原问题和补充说明也会保留。

等待补充、暂停或失败时，界面会标出停在哪一步。没有可见总答复的旧对话或未完成的回答，仍逐项显示你有权查看的内容。即使在检索取得资料前就点了停止，也能看到本轮已停止。

### 追问手册里的原句

> 手册里说明育苗周期的原句是什么？

工作台会重新检查你现在能读哪些内容，以及文件版本、解析结果和索引是否仍然对应。上次引用能唯一定位到本轮资料时，回答会优先给出完整原句或表格行，并使用本轮编号。旧记录缺少核验信息时，按当前权限查证。失去权限的资料不能用来回答新问题。

**适用范围。** 部分并行复核要求后端通过回环地址访问 vLLM。原句定位也有独立条件，只适用于通过回环 IP 访问模型、来源可核验的单项文档问答。同机的不同容器通过服务名连接时不满足这些条件。详见[后端说明](backend/README.md#verification)。

### 查阅网页原文与 PDF，追问时核对出处

> 查一下植物园官网和开放日的 PDF 通知，周六最晚几点能入园？

**从搜索摘要查到原文。** 开启[网页正文读取](docs/DEPLOY_128GB.md#read-pages)后，工作台可以并行查看相关网页和公开 PDF。假如官网只写了闭园时间，工作台可以继续查找入园须知，核对通知适用的日期。页面打不开、原文没写最后入园时间，回答会分别说明。

> 你上面第二条说的是闭园时间吧？哪一句写了停止入园？

**接着上一轮核对。** 你可以直接指出有疑问的那一条。工作台会对照原问题、上一轮回答和当前仍有权使用的依据，检查两种时间是否被混淆。只确认了闭园时间时，最后入园时间仍会标为待确认。

**流式回答也有改进。** 工作台能识别分散在多个片段里的草稿标记。若模型正常结束却只返回了带标记的草稿，工作台可重新核对授权，沿用已取得的依据再请求一次正文，避免重复调用工具。

v0.5.3 保留了 [v0.5.2 的多步骤问答](#multi-step)。联网搜索和正文读取默认都关闭。要使用上面的例子，需在完整工作台配置自己的 SearXNG，由管理员开启搜索，再由部署者单独允许读取网页。浏览器 Demo 不会访问这些网站。

<a id="multi-step"></a>

## v0.5.2 · 多步骤问答，逐项汇报与核验

> 帮我查一下春季计划里选了哪个番茄品种，再从种植手册里找出它的育苗周期。想在 5 月 1 日移栽，最晚什么时候播种？

**一句话交代目标。** 你可以把几个相关的问题放在一起问。工作台会先查品种，再用计划原文里的品种名或编号去核对手册。找到育苗周期后，才有依据倒推播种日期。拆成几项取决于问题本身，你无需先写好执行步骤。

**每一项都有自己的进度和出处。** 在「品种」一项里点开引用，可以查看种植计划。在「育苗周期」一项里点开引用，可以核对手册对应的段落。即使两处都标着 `[1]`，打开的也是各自的来源。工具调用和查询进度也跟着对应的答案显示。

**有新线索就接着查。** 工作台会对照原问题检查还有哪项没答到。它可以用已核验的原文调整待查内容，或在当前授权范围内补查遗漏。假如手册只写了发芽天数，仍查不到完整育苗周期，工作台会保留已确认的品种，说明还缺什么依据。

只问「春季计划选了哪个品种？」时，正常完成的单项回答会收起过程，点开即可查看。重新打开旧对话仍能查看原有回答，引用能否预览取决于当前权限。

以上示例需要[完整工作台](docs/DEPLOY_128GB.md)、已配置的模型和你自己的资料。浏览器 Demo 使用模拟对话。仅从 v0.5.1 升至 v0.5.2 时无需迁移数据库。升级到 v0.5.3 请按[升级指南](docs/DEPLOY_128GB.md#upgrade)执行迁移。

## v0.5.1 · 更自然的回复，更有依据的查询

**用日常说话的方式交代需求。** 你可以说「帮我写个群通知，周五下午三点在一楼集合，语气轻松点，两句话就好」。工作台会直接给出一条可以发到群里的通知。接着说「改到四点，其他不变」，它会沿用原来的语气和格式，只改集合时间。

**对照两份文件，分别查找依据。** 比如问「春季和秋季的种植计划都提到了哪些作物？」如果第一轮只找到春季计划，工作台会在你有权查看的范围内补查秋季计划。若仍缺少原文，回答会先说明能确认的部分，再指出还缺哪份资料。只选择项目组时，工作台仍按问题检索相关内容。

**需要联网时，能看出哪些信息有出处。** 开启[联网搜索](docs/DEPLOY_128GB.md#web-search)后，如果结果只覆盖了问题中的一个主题，工作台可以从你这次的原话里选出另一个公开主题，单独审核后再查。回答中的网址会与实际搜索结果核对，无法确认的链接会标为「网址未核实」。

**阅读时更容易核对细节。** 流式回答会把模型明确标出的草稿与正文分开。遇到有原文依据的四则运算，工作台会核对输入并计算结果。你可以点开引用，继续确认数字的单位、适用条件和原文语境。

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

<a id="benchmarks"></a>

## v0.5 从上传到第一条有出处的回答

以下记录对应 [v0.5 首次全量优化调优版本](https://github.com/Wyatt-Happy/mcp-rag-agent/releases/tag/v0.5)，供评估文件处理和单机部署时参考。

**2026 年 12 月 22 日，同源实现的隔离对照。** 以下数据来自合成样本。GitHub 发行包未单独复测。对同一份 TXT，同机四组对照都更早达到可问答状态。计入回答生成后，两组更快、两组更慢。

| 部署方式 | 总轮数 | 上传至可问答 | 上传至首条完整、正确且有出处的回答 |
| --- | ---: | ---: | ---: |
| DGX Spark 同机，独立应用、数据库和索引 | 8 | 15.98 → 15.03 秒 | 31.81 → 31.06 秒 |
| Windows 应用跨机调用 DGX 模型 | 4 | 46.13 → 41.80 秒 | 76.30 → 68.88 秒 |

两列均从创建上传会话开始计时。基线与优化版交替运行，表中为各自的中位数。每轮上传同一份 135,232 字节的 TXT，以 128 个 token 切块，相邻块重叠 12 个 token，得到 1,100 个切块。每轮发出 69 次文档向量请求，BGE 为 100 对候选打分。12 轮都答对文中的唯一校准编号，并在历史回放和引用预览中定位到同一原段。DGX 同机 321 次采样中，最低可用统一内存为 44.45 GiB。

Django 测试客户端调用上传和问答接口，使用固定分类结果、同步后台任务和真实的 PostgreSQL、Milvus、EmbeddingGemma、BGE 与 Bonsai。耗时含测试转发开销，不含浏览器渲染、公网传输、生产队列等待和 OCR。可按[单机部署指南](docs/DEPLOY_128GB.md)用自己的文件核对就绪时间与引用。

### 哪些步骤节省了时间

[向量预热](backend/retrieval/embedding_cache.py)每次只发出一批文档向量请求。条件允许时，CPU 同时准备下一窗口、写入上一窗口的缓存。预热会查找[同一版本和同一解析结果的父段](backend/retrieval/services.py)，让送给模型的文本与发布时一致。在线检索仍只使用当前可见的来源。

| DGX Spark 索引场景 | 预热开始至索引发布的中位耗时 | GPU 请求次数 |
| --- | ---: | ---: |
| 父段已可见 | 8.021 → 7.537 秒 | 48 → 48 |
| 660 个子块依赖待发布父段 | 14.165 → 7.554 秒 | 96 → 48 |

每种场景各做四组交替配对，使用同一 GPU 向量服务、独立 PostgreSQL 和 Milvus。每轮 768 个合成切块，对应 680 种最终模型输入。第二种场景避免了 660 次重复计算，耗时缩短约 **46.7%**。16 轮均核对了原文定位、索引读回和撤权后不再召回。BF16 改变分批后，配对向量最小余弦相似度为 0.999937。此表只计索引阶段。

[TXT 短段批量分词](backend/ingestion/txt_batch.py)要求固定分词器、无父块配置、文件至少 128 KiB、进程可用至少两核且前台空闲。两条线程按最多 128 项、128 KiB 处理短段。表格和长段保留原流程，父进程复核原文范围。Windows 上沿用 128/12 的切块设置，每个样本交替测四组。

| 合成 TXT | 解析及复核中位耗时 | 切块数 |
| --- | ---: | ---: |
| 128 KiB | 2.354 → 2.302 秒 | 543 |
| 411,779 字节 | 2.996 → 2.766 秒 | 1,697 |

两份样本的原文范围、顺序和风险标记均一致。各表测量区间有重叠，不能相加估算总收益。

### 图谱何时更新

[图谱抽取和实体合并](backend/knowledge_graph/window.py)在北京时间 **22:00 至次日 06:00** 运行，管理页区分暂停、取消和失败。窗口关闭时保留可复用的批次，下一次核验输入和权限后接续。删除原件或全局封禁会中断该文件各版本的抽取并清除临时批次。个人隐藏文件不会中断其他人的共享任务。[查看调度与恢复设置](docs/DEPLOY_128GB.md#graph-window)。

**试验范围。** 按工作表拆分 Excel、增加 Word 和 PDF 并行度、并行写入和读回 Milvus 尚未显示稳定收益。精简图谱抽取协议曾遗漏跨段关系或弄反方向，未设为默认。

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

- **前台优先。** [压力检测](backend/ingestion/pipeline_pressure.py)每秒最多采样一次。有问答排队、正在生成或 Linux 的 `MemAvailable` 不高于 **15 GiB** 时，暂缓新增的可选并行工作。[本机图片准备](backend/ingestion/services.py)从最多 12 个进程降到 4 个，[OCR 分片](backend/ingestion/ocr_pipeline.py)从最多 2 个在途任务降到 1 个，已提交的任务继续完成。[向量预计算](backend/ingestion/docx_warm.py)同时让出资源。Compose 通过 `MRA_PIPELINE_RESERVE_GIB` 调整阈值，峰值期间的实际余量仍取决于负载。
- **分批处理，最后统一发布。** 365.2 MiB 图文 DOCX 在模型已加载的隔离环境中，服务端从首片到收齐用时 **15.08 秒**。1,651 处图片去重后识别 1,335 张，分 7 批完成，保留每处来源。图片识别约 28 分 28 秒，与正文处理、向量计算重叠。解析结束时已预计算 29,416 条向量。最终 45,333 个切块进入有效索引，从首片到可问答共 **34 分 22 秒**，不含客户端公网传输。
- **检查回答实际用到了什么。** 12 月 14 日一次只读抽查中，Milvus 返回 100 条，BGE 按 64 + 36 重排，16 条进入生成，7 处引用全部通过原文、版本和权限核对。这个样本验证了处理路径，不用于估计总体准确率。

以上是历史环境的观测。仓库提供应用层的调度、检索和模型适配代码，模型权重、推理服务、主机限流和内存守护需在自己的机器上另行配置。

## 📚 开发与许可

已有 Python 应用可以从仓库根目录执行 `python -m pip install ./backend` 安装工作台内嵌的智能体运行时，使用 `from agent_runtime import AIApplication` 接入自己的身份、资料和工具。

[前端开发](frontend/README.md) · [后端与 SDK](backend/README.md) · [单机部署](docs/DEPLOY_128GB.md) · [English](README_EN.md)

项目采用 [Apache License 2.0](LICENSE)。第三方组件保留各自许可，参见 [PAI 切块组件来源](backend/ingestion/pai_chunking/PROVENANCE.md)。模型权重及其许可由使用者自行选择。
https://linux.do/
