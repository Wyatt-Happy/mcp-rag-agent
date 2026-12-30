<div align="center">

<a href="https://github.com/Wyatt-Happy/mcp-rag-agent">
  <img src="./docs/assets/brand-banner.svg" alt="MCP RAG Agent Banner" width="100%" />
</a>

<br />

<h3>Personal Agentic Knowledge Workspace · Apple Liquid Glass UI · 3D Knowledge Sphere · MCP & Hybrid RAG</h3>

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
  <a href="#preview">Screenshots</a> · <a href="#start">Try the demo</a> · <a href="#install">Self-host</a> · <a href="./docs/DEPLOY_128GB_EN.md">128 GB guide</a> · <a href="#dgx">DGX measurements</a>
</p>

<p>
  <a href="./README.md">简体中文</a> | <b>English</b>
</p>

</div>

**MCP RAG Agent** brings document search, streamed answers and an interactive knowledge graph into one workspace. Start with a browser demo or run the full stack on one machine. You create the administrator, choose the models and control which files each user can search.

**[v0.5.3 · Faster, more accurate retrieval and answers](#whats-new)** · [Release notes](https://github.com/Wyatt-Happy/mcp-rag-agent/releases/tag/v0.5.3) · [128 GB deployment](docs/DEPLOY_128GB_EN.md)

<a id="preview"></a>

## 📸 Live Screenshots

These 1440 × 900 screenshots show the browser demo with synthetic content.

<table>
  <tr>
    <td width="50%" align="center">
      <img src="./docs/assets/preview-login-aurora.png" alt="Aurora Login Screen with Star-Orbit Emblem" width="100%" />
      <br />
      <sub><b>Aurora Sign-In</b> · Original Star-Orbit Crystal Core emblem with glacier-blue glass card & meteor trace transition</sub>
    </td>
    <td width="50%" align="center">
      <img src="./docs/assets/preview-workspace-light.png" alt="Apple Glacier Liquid Glass Workspace with Citation Preview" width="100%" />
      <br />
      <sub><b>Liquid Glass Chat Workspace</b> · Multi-step agent timeline, Markdown tables & click-to-preview PDF citations</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="./docs/assets/preview-knowledge-sphere.png" alt="Dark Mode 3D Knowledge Sphere" width="100%" />
      <br />
      <sub><b>3D Knowledge Sphere</b> · Fibonacci sphere topology, quaternion inertial orbit, glass rings & fiber arcs</sub>
    </td>
    <td width="50%" align="center">
      <img src="./docs/assets/preview-palette-files.png" alt="12 Live Theme Palettes and File Workspace" width="100%" />
      <br />
      <sub><b>12 Live Palettes & Files</b> · 6 dual-mode themes (Light & Dark) synchronized across frosted cards & 3D graph</sub>
    </td>
  </tr>
</table>

<a id="start"></a>

## 🚀 Try the interface

Install Git and Node.js 24. The demo serves a local workspace on the loopback interface.

```bash
git clone --single-branch --branch main https://github.com/Wyatt-Happy/mcp-rag-agent.git
cd mcp-rag-agent/frontend
npm ci --ignore-scripts
npm run demo -- --host 127.0.0.1 --port 5173 --strictPort
```

- Open the [workspace demo](http://127.0.0.1:5173/). Open a recent conversation and click a citation to inspect a simulated source page. Ask a new question to see the streamed reply and activity timeline.
- Open the [sign-in demo](http://127.0.0.1:5173/?demo=login) and use invented credentials for the Star-Orbit Crystal Core transition. Keep real passwords out of the demo.
- Open the knowledge graph to rotate, search and filter the 3D sphere. Pick one of six palettes and switch between light and dark for 12 themes. Press `Ctrl/Cmd + P` for quick navigation.

The [demo module](frontend/src/demo/) handles simulated requests in the page. Reloading resets the session. Production and regular development builds ignore demo URL parameters.

<a id="install"></a>

## 🛠️ Host your own workspace

The **[128 GB single-machine guide](docs/DEPLOY_128GB_EN.md)** covers Docker installation, local inference, first sign-in, document Q&A, sizing and troubleshooting. The example uses one Linux host without a public domain.

| What you have | Files to use | What you supply |
| --- | --- | --- |
| Your own model APIs | [compose.yaml](compose.yaml) | Chat, embedding and reranking endpoints. Add classification, graph extraction and API keys as appropriate |
| A single machine | Add [compose.models.yaml](deploy/compose.models.yaml) | Three local GGUF files. Chat can also serve classification and graph extraction |
| A compatible NVIDIA GPU | Add [compose.gpu.yaml](deploy/compose.gpu.yaml) | A GPU container runtime and an inference image compatible with the host |

Run these commands from the repository root. If you ran the demo, stop Vite with `Ctrl+C` and run `cd ..`. For a new checkout, use the clone command above and enter `mcp-rag-agent`.

```bash
docker compose build init scanner
docker compose up -d
docker compose ps -a
docker compose cp web:/instance/localhost-ca.crt ./localhost-ca.crt
curl --cacert ./localhost-ca.crt https://127.0.0.1:8443/api/installation/status/
```

1. Wait until `init` and `migrate` exit successfully and `web` is healthy. Repeat the last command if the web server is still starting.
2. Follow the [certificate instructions](docs/DEPLOY_128GB_EN.md#https) to trust the local CA created for your instance. Open the [workspace](https://127.0.0.1:8443/) and create the first administrator. There are no default credentials.
3. If you need local inference, place your own `chat.gguf`, `embedding.gguf` and `rerank.gguf` in the directory below, outside the repository. Start the model services.

```bash
export MRA_MODEL_DIR="$HOME/mcp-rag-models"
docker compose -f compose.yaml -f deploy/compose.models.yaml up -d
docker compose exec -T web python /app/deploy/entry.py status
```

4. In **管理 → 模型管理** (Administration → Models), fetch the model list, verify the selection and enable each purpose. See the [model binding table](docs/DEPLOY_128GB_EN.md#models). The local services use `http://chat:8080`, `http://embedding:8080` and `http://rerank:8080` within the container network.
5. Open **文件 → 上传文件** (Files → Upload), choose a UTF-8 text file and confirm. Wait for Q&A readiness. Ask about a specific fact in a new chat, open the citation and compare the answer with the source. Selecting a project group limits retrieval to authorized files in that group.

The green **当前启用** (active) badge in the saved embedding models list identifies the model used to write new indexes. Administrators can check a server-managed writer's connectivity. Presets leave it unchanged, and existing indexes retain their own retrieval bindings.

> Each installation starts empty. Supply your own models, credentials and documents. The public model allowlist starts empty. [MinerU](docs/DEPLOY_128GB_EN.md#pdf) and [web search](docs/DEPLOY_128GB_EN.md#web-search) have no preset endpoints. Parsing requires your service, token file and an explicit library scope. Search requires your SearXNG instance and administrator approval. The frontend demo calls neither service.

<a id="whats-new"></a>

## v0.5.3 · Faster, more accurate retrieval and answers

> **Upgrading an existing installation?** Back up first, then apply [`conversation.0016_evidence_receipt`](backend/conversation/migrations/0016_evidence_receipt.py). Compose runs migrations on a fresh install. See the [upgrade guide](docs/DEPLOY_128GB_EN.md#upgrade) to verify an existing deployment. The browser demo still uses simulated conversations.

### Find the original message in a long conversation

> Who first suggested meeting at the north gate? Where did we move it? Quote my original message.

The workspace can search messages you still have access to in the current conversation by speaker, position, phrase or topic. It distinguishes the first written mention from later retellings and checks subsequent corrections. For an exact quote, the server can return the matching message directly. When you ask to redo a task, it can retrieve the original request and check what changed.

Topic searches can make several model calls as they work through long conversations in batches. This feature requires staged automatic Q&A with an HTTP model reachable at a loopback IP. The default Compose service name `chat` does not qualify. See [backend configuration and permissions](backend/README.md#verification).

### Where retrieval saves work

| Scenario | Change | Isolated comparison |
| --- | --- | --- |
| One eligible library and a plan that already calls for retrieval | Skip a redundant library selection | 4 pairs. Median completion time fell from 5.92 s to 5.11 s |
| Two libraries with the same embedding configuration | Compute one query vector per request and check each library's permissions separately | 4 pairs. Embedding calls fell from 2 to 1 per request. Median completion time went from 5.20 s to 5.51 s |
| A long parent passage | Give the matched clause and its source priority over surrounding text during reranking | 12 pairs. The target clause ranked first and was cited in 12 cases, up from 6. Median completion time fell from 7.62 s to 6.20 s |

These small comparisons used the same underlying implementation with synthetic questions, fixed candidates and live model services in isolation. Timings run from the end of planning to answer completion and include test forwarding overhead. They exclude live vector database latency. Fewer embedding calls save computation, but generation time still affects the whole request.

### When does one fewer box change the cheaper option?

> We need 120 boxes of seeds and have 20 in stock. A charges ¥6 per box plus a flat ¥40. B charges ¥7 per box and discounts the entire order by 10% at 100 boxes or more. With a ¥700 budget, compare totals, savings and money left. What if we need only 119 boxes?

The discount depends on **how many boxes we buy**. One fewer box reverses the result.

| Needed | To buy | Total for A | Total for B | Cheaper option and budget left |
| --- | --- | --- | --- | --- |
| 120 | 100 | 100 × 6 + 40 = ¥640 | 100 × 7 × 0.9 = ¥630 | B saves ¥10, leaving ¥70 |
| 119 | 99 | 99 × 6 + 40 = ¥634 | 99 × 7 = ¥693 | A saves ¥59, leaving ¥66 |

These are hand-calculated reference values. The workspace checks the role of each number, its unit and the conditions that apply, then evaluates supported expressions in code. Before sending a combined answer, it checks the individual results, the direction of the comparison and whether it addressed the whole question. Ambiguous rules or conflicting units need further verification. The dedicated quantity and rate parser recognizes Chinese phrasing. See the [original example](README.md#whats-new) for the Chinese prompt.

### One answer for a multi-step question

> Find the tomato variety in the spring plan. If we want to transplant on May 1, what's the latest date we can sow according to the growing guide?

The workspace looks up the variety and seedling period, checks the results against your question and follows up on gaps. You get one answer explaining how the sources support the sowing date. If the guide only mentions germination time, the answer explains what's still missing. Ask just “Which variety did we choose?” and the single step finishes without an extra model call to summarize it.

**Check the sources with “查看过程” (View steps).** Each step keeps its own progress updates, answer and citations. Expand a group of consecutive tool calls to see the outcome and duration of each call. A `[1]` in the final answer and a `[1]` in an earlier step can point to different sources. When you reopen a conversation, deferred details load as you expand the steps.

**Pick up an interrupted question.** If you stop after the variety lookup, ask “Continue the previous task” in the same conversation. The workspace checks the signed progress record, current permissions and sources before resuming unfinished steps. Ask to start over to repeat the task. Change the transplant date and the workspace plans around the new condition. “查看完整过程” (View all steps) shows the linked work together and keeps your questions and clarifications visible.

The workspace shows where a task paused, failed or needs your input. If an older or incomplete turn has no visible final answer, you can still read the individual results you have permission to see. Stopping before retrieval finds any sources also leaves a visible cancellation status.

### Ask for the exact sentence in the guide

> Which sentence in the guide gives the seedling period?

The workspace checks current access, the file version, the parse result and the index generation. When an earlier citation uniquely matches the current evidence, the answer can quote the complete sentence or table row using this turn's citation numbers. Older turns without a reliable record use the usual authorized lookup. Sources you can no longer access are excluded from new answers.

**Deployment scope.** Some parallel checks require a vLLM endpoint on the backend's loopback interface. Quote matching has a separate requirement for a loopback IP and a verifiable single-task document answer. A model reached by a Compose service name does not meet these conditions, even on the same physical host. See the [backend notes](backend/README.md#verification).

### Read public pages and PDFs and check a previous answer

> Check the botanical garden’s website and its open day PDF. What’s the latest I can get in on Saturday?

**Go from the search result to the original notice.** With [page reading enabled](docs/DEPLOY_128GB_EN.md#read-pages), the workspace can read relevant pages and public PDFs in parallel. If the website lists only closing time, it can look for admission rules and check which dates the notice covers. The answer distinguishes an unreachable page from a notice that says nothing about last admission.

> Isn’t the second time you listed when the garden closes? Which sentence gives the last entry time?

**Question a specific part of an answer.** The workspace can match “the second time” to the previous reply, revisit the original question and check the evidence you can still access. If the sources establish only when the garden closes, the last entry time remains unconfirmed.

**Streaming handles incomplete answers more gracefully.** The workspace recognizes draft markers split across chunks. If a model finishes normally with only a marked draft, the workspace can recheck permissions and ask once more for a visible answer using the evidence it already has. This avoids running the tools again.

v0.5.3 retains [multi-step answers from v0.5.2](#multi-step). Search and page reading both start off. To try the example, configure your own SearXNG instance in the full workspace, enable search as an administrator and opt into page reading separately on the server. The browser demo never visits these sites.

<a id="multi-step"></a>

## v0.5.2 · Multi-step answers with progress and source checks

> Which tomato variety did we choose in the spring plan? Check the growing guide for how long its seedlings need before transplanting. If we want to transplant on May 1, what’s the latest date we can sow?

**Ask the whole question at once.** The workspace first looks up the variety, then uses the name or code from the plan to find the right passage in the guide. Once it has the seedling period, it can work back from May 1. The question determines how many steps are useful, so you can let the workspace plan the work.

**Follow each answer back to its source.** Open the citation under the variety to see the spring plan. Open the one under the seedling period to check the growing guide. Even if both citations say `[1]`, each points to its own source. Tool activity and progress appear alongside the part of the answer they belong to.

**See what still needs checking.** The workspace checks the results against your original request. It can use a verified passage to refine a pending search or follow up on a missing detail within your existing permissions. If the guide only gives the time to germination, the workspace can still report the variety and explain why it lacks enough evidence to calculate a sowing date.

Ask just “Which variety did we choose?” and a successfully completed single answer folds its progress into an expandable summary. Older conversations remain readable. Previewing a citation still requires current access to the source.

To try this example, use the [full workspace](docs/DEPLOY_128GB_EN.md) with your own models and documents. The browser demo uses simulated conversations. The v0.5.1 to v0.5.2 upgrade required no schema changes. Upgrading to v0.5.3 requires the migration in the [upgrade guide](docs/DEPLOY_128GB_EN.md#upgrade).

## v0.5.1 · More natural replies and better source checks

**Ask for the wording you need.** Try “Write a friendly two-sentence reminder for our group to meet in the lobby at 3 pm on Friday.” The workspace drafts a message you can send to the group. Follow up with “Make it 4 pm and keep the rest” to change the time while keeping the tone and format.

**Look for evidence in both files.** Ask “Which crops appear in both the spring and autumn planting plans?” If the first search finds only the spring plan, the workspace can check the autumn plan separately within your existing permissions. If a passage is still missing, the answer explains what the available material supports and identifies the gap. Selecting a group alone keeps the search focused on the question.

**See what the web results support.** With [web search enabled](docs/DEPLOY_128GB_EN.md#web-search), a first pass may cover only one part of a question. The workspace can select a second public topic from your exact words and review it separately before searching again. It checks links in the answer against the results and flags unverified addresses.

**Check the details as you read.** The streamed answer keeps explicitly marked drafts out of the main text. For source-based arithmetic, the workspace checks the inputs and computes the result. Open the citation to confirm the units, conditions and surrounding passage.

## 🧭 From files to citations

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

| Feature | Where to look |
| --- | --- |
| Conversation and citations | The [Vue workspace](frontend/src/App.vue) renders streamed answers, activity and citations. The service checks access to the source in the current session |
| File-by-file reading guide | Try “Make a reading guide for this group. Explain what each file is for and cite it.” The service [checks current access and selects a passage](backend/retrieval/inventory.py) for each file, then [summarizes up to six at a time](backend/conversation/file_inventory.py). Files with identical names keep distinct citations. |
| Hybrid retrieval | [Retrieval services](backend/retrieval/services.py) fuse Milvus dense and BM25 results and pass candidates to the reranker |
| 3D knowledge sphere | The [graph UI](frontend/src/features/knowledgeGraph/) uses spherical placement and quaternion rotation to navigate visible entities, relationships and sources |
| Agents and tools | The [agent runtime](backend/agent_runtime/) scopes tools to the caller. The [MCP adapter](backend/agent_runtime/mcp.py) accepts trusted local read-only tools registered by the host |
| Documents and indexing | [Ingestion jobs](backend/ingestion/tasks.py) handle parsing and publication. The [document module](backend/documents/) tracks access, versions and progress |
| Graph recovery and diagnostics | [Batch records](backend/knowledge_graph/batch_receipts.py) support extraction recovery and source checks. [Request tracing](backend/agent_runtime/diagnostics.py) links the `X-Request-ID` response header to service logs |

Reopen a long answer to inspect its final citation. Follow-up questions recheck access to the sources. If a connection drops during a file inventory, an eligible run resumes at the first undelivered batch. Try the [file-by-file example](docs/DEPLOY_128GB_EN.md#inventory) on your instance.

<a id="benchmarks"></a>

## v0.5 from upload to the first verified answer

These measurements come from the [v0.5 performance release](https://github.com/Wyatt-Happy/mcp-rag-agent/releases/tag/v0.5) and provide context for document processing and single-host deployment.

**December 22, 2026 · Isolated comparisons using the same underlying implementation.** The runs used synthetic inputs. The GitHub release package was not benchmarked separately. On one DGX Spark, the optimized version reached Q&A readiness sooner in all four pairs. Once answer generation was included, it was faster in two pairs and slower in two.

| Deployment | Total runs | Upload to Q&A readiness | Upload to first complete, correct answer with a verified citation |
| --- | ---: | ---: | ---: |
| DGX Spark with a separate app, database and index on the same host | 8 | 15.98 → 15.03 s | 31.81 → 31.06 s |
| Windows application calling models on a separate DGX | 4 | 46.13 → 41.80 s | 76.30 → 68.88 s |

Both timers started at upload session creation. Each column shows baseline and optimized medians with the order alternating across pairs. Each run used the same 135,232-byte TXT, producing 1,100 chunks of up to 128 tokens with a 12-token overlap. It took 69 document embedding requests per run, and BGE scored 100 candidate pairs. All 12 answers returned the unique calibration code. History and citation previews pointed to the same passage. The lowest available unified memory across 321 samples on the single DGX was 44.45 GiB.

The Django test client exercised upload and Q&A with a fixed classification response, synchronous background tasks and real PostgreSQL, Milvus, EmbeddingGemma, BGE and Bonsai services. Timings include test forwarding overhead and exclude browser rendering, public internet transit, production queue waits and OCR. Use the [single-host guide](docs/DEPLOY_128GB_EN.md) to check readiness and citations with your files.

### Where the time went

[Embedding precomputation](backend/retrieval/embedding_cache.py) keeps one document batch in flight. When conditions allow, the CPU prepares the next window and writes the previous one to the cache during inference. Resolving [parents from the same version and parse artifact](backend/retrieval/services.py) makes the input match the text used at publication. Live retrieval still uses only visible, current sources.

| DGX Spark indexing scenario | Median from the start of precomputation to index publication | GPU requests |
| --- | ---: | ---: |
| Parent chunks already visible | 8.021 → 7.537 s | 48 → 48 |
| 660 child chunks relying on staged parents | 14.165 → 7.554 s | 96 → 48 |

Each scenario used four alternating pairs, the same GPU embedding service and isolated PostgreSQL and Milvus instances. Each run had 768 synthetic chunks and 680 distinct final model inputs. In the second scenario, avoiding 660 repeated computations cut indexing time by **46.7%**. All 16 runs checked source locations, index readback and exclusion after access revocation. The minimum paired cosine similarity across BF16 batching changes was 0.999937. This table covers indexing alone.

[Short TXT paragraphs](backend/ingestion/txt_batch.py) qualify for batching with a pinned tokenizer, no parent chunk size, at least 128 KiB of input, two available CPU cores and an idle foreground. Two threads handle batches of up to 128 short units or 128 KiB. Tables and long paragraphs retain the original algorithm. The parent process checks source spans. Windows measurements used the same 128-token chunks and 12-token overlap, with four alternating pairs per sample.

| Synthetic TXT | Median parsing and verification time | Chunks |
| --- | ---: | ---: |
| 128 KiB | 2.354 → 2.302 s | 543 |
| 411,779 bytes | 2.996 → 2.766 s | 1,697 |

Source ranges, order and risk flags matched for both files. The tables cover overlapping intervals, so their savings cannot be added.

### When the graph updates

[Graph extraction and entity linking](backend/knowledge_graph/window.py) run from **22:00 to 06:00 Beijing time**. Administration distinguishes pauses, cancellations and failures. A paused job can reuse verified batches after checking inputs and access again. Deleting or globally blocking a source interrupts extraction across its versions and clears temporary batches. Hiding a file for one user leaves shared processing intact. [See scheduling and recovery](docs/DEPLOY_128GB_EN.md#graph-window).

**Experimental scope.** Splitting Excel by sheet, increasing Word and PDF parallelism and overlapping Milvus writes with readback showed no consistent gains. The simplified graph protocol missed relationships across passages or reversed their direction and remains outside the default path.

<a id="dgx"></a>

## DGX Spark deployment and tuning

These independent runs took place on **one DGX Spark in December 2026**. They used operator-supplied services and documents. The workloads changed between runs, so adding their peak rates would overstate capacity.

### Work placement and concurrency

| Component | Placement and capacity | What the limit controls |
| --- | --- | --- |
| Django ASGI, Celery and Redis | One web process and three single-slot workers for ingestion and general jobs, graph extraction, and resource sampling. Beat scheduled recurring jobs. | [Queue routing](backend/config/settings.py) keeps resource sampling separate from long jobs. Web process count is independent of active generations. |
| Bonsai-2.5 and Inkling-2 | On December 3 the inference router admitted two requests per model. Both pairs completed concurrently. A third request to either busy model received HTTP 429. | On December 14 the workspace used Bonsai for chat, planning and classification, and Bonsai-2.5 for graph extraction. The two-model test measured the inference tier separately. |
| MinerU Standard | On December 8 the GPU service took one file task at a time with up to 100 concurrent regions per file. An 11-page sample took 51.84 seconds in the parser. | The application separately limits independent OCR part submissions. |
| EmbeddingGemma 2 | GPU BF16, 768 dimensions, up to 16 inputs per document write batch | [Batch writes](backend/model_gateway/gpu_document_batch.py) require a matching operator-supplied contract. The active index generation identifies the correct query model. |
| PostgreSQL, Milvus and BGE | PostgreSQL holds scope, versions and evidence locations. Milvus supplies dense and BM25 candidates. BGE reranks query and passage pairs. | [Retrieval](backend/retrieval/services.py) fuses ranks and checks access, takes up to 140 candidates and sends batches of up to 64 to `bge-reranker-v2-m3`. Regular automatic Q&A uses at most 16 passages. |

### A single 128 GB memory pool

On December 12 Linux reported **119.69 GiB** of total memory and **17.89 GiB** available. The CPU and GPU share that pool. Process and container figures below are estimates. Mappings may overlap, so GPU figures must not be added to the system total a second time.

| Service at sample time | Inkling | Bonsai | MinerU | BGE reranker | Milvus |
| --- | ---: | ---: | ---: | ---: | ---: |
| Estimated use (GiB) | 29.58 | 26.97 | 25.56 | 3.08 | 1.24 |

The sample did not isolate embedding memory. These figures are observations, and the OS and other processes also use the pool. The December 3 balanced two-model test reached roughly 29.3 GiB available and swapped out about 213 MiB. Measure again with your own context length and simultaneous OCR traffic.

### Keeping interactive work responsive

- **Give chat priority.** The [load check](backend/ingestion/pipeline_pressure.py) samples at most once a second. Queued or running chat or Linux `MemAvailable` at or below **15 GiB** holds back optional parallel work. [Local image preparation](backend/ingestion/services.py) drops from up to 12 processes to 4. [OCR scheduling](backend/ingestion/ocr_pipeline.py) admits one outstanding part instead of two, lets existing work finish and [pauses vector precomputation](backend/ingestion/docx_warm.py). Set `MRA_PIPELINE_RESERVE_GIB` in Compose to adjust the threshold. Actual headroom during peaks depends on the workload.
- **Overlap work, publish once.** On a warm, isolated instance a 365.2 MiB illustrated DOCX took **15.08 seconds** from the first server-side part to receipt confirmation. Deduplication reduced 1,651 image occurrences to 1,335 images in seven batches, preserving each source position. OCR took about 28 min 28 s while text and vectors progressed in parallel. By the end of parsing, 29,416 vectors had been precomputed. The index contained 45,333 chunks at readiness, **34 min 22 s** from the first part, excluding client internet transit.
- **Follow the evidence.** In one read-only December 14 check, Milvus returned 100 candidates. BGE scored batches of 64 and 36, 16 passages reached the generator, and all seven citations passed source, version and permission checks. One trace illustrates the path and cannot estimate overall accuracy.

The repository contains the application scheduler, retrieval code and model adapters. Supply your own weights, inference services, request limits and host memory guard.

## 📚 Development and license

To embed the workspace runtime in an existing Python application, run `python -m pip install ./backend` from the repository root. Use `from agent_runtime import AIApplication` and supply your own identity, knowledge and tool adapters.

[Frontend](frontend/README.md) · [Backend and SDK](backend/README.md) · [Single-host deployment](docs/DEPLOY_128GB_EN.md) · [简体中文](README.md)

Released under the [Apache License 2.0](LICENSE). Third-party components retain their licenses. See the [PAI chunker attribution](backend/ingestion/pai_chunking/PROVENANCE.md). Check the license of each model you choose.
