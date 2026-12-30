# Run MCP RAG Agent on one 128 GB host

[English home](../README_EN.md) · [中文](DEPLOY_128GB.md) · [DGX measurements](../README_EN.md#dgx)

This walkthrough starts with an empty installation on a single Linux host. The frontend, backend, database, retrieval engine, workers and inference services can run together. You create the administrator, choose the models and supply the files. Start with a short UTF-8 text file. [PDF and OCR](#pdf) need an additional parser.

| Goal | Path |
| --- | --- |
| Preview the interface | [Browser demo](../README_EN.md#start). No containers needed |
| Connect your own model APIs | Follow steps 1–3, skip 4 and supply your endpoints in step 5 |
| Start without any model service | Follow steps 1–6. Choose CPU or GPU in step 4 |
| Plan capacity | See the [starting configuration](#capacity) and [historical measurements](../README_EN.md#dgx) |

## 1. Prepare the host

Use Bash and keep the same shell for these commands. The 128 GB figure describes RAM. On DGX Spark, the CPU and GPU share memory. Budget discrete GPU memory separately on other hardware. Plan disk space for images, build caches, model files, uploads, parsed outputs, indexes and backups.

1. Install Git, curl, OpenSSL and a current Docker Engine with BuildKit and the `docker compose` plugin. See the [official Ubuntu instructions](https://docs.docker.com/engine/install/ubuntu/) for a new host.
2. Use an account authorized to run Docker. The first build needs registry, system package, Python and npm access. The scanner updates virus definitions. You can supply weights offline.
3. GPU users need a compatible driver and [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html). For ARM64 verify that the chosen inference image supports `linux/arm64` and the installed driver.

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

Run subsequent commands in the repository root. If the host already has a Compose project of this name, choose a distinct `COMPOSE_PROJECT_NAME` before the first launch and keep using it. The example publishes only `127.0.0.1:8443`. To use another port, set `export MRA_HTTPS_PORT=9443` before launch and adjust the URLs below.

## 2. Start the base services

Graph support is on by default. Graph path reranking starts disabled. **Only for an empty database that will omit the graph**, run `export COMPOSE_FILE=compose.yaml:deploy/compose.no-graph.yaml` before building. Append `:deploy/compose.no-graph.yaml` to any new `COMPOSE_FILE` value in step 4 as well. With this [overlay](../deploy/compose.no-graph.yaml), skip the graph model and the `mra-graph` queue. The application refuses to detach an existing graph schema.

```bash
docker compose config -q
docker compose build init scanner
docker compose up -d
docker compose ps -a
```

The [base Compose file](../compose.yaml) reuses one application image for several roles. [Startup dependencies](https://docs.docker.com/compose/how-tos/startup-order/) order initialization, database readiness, migrations and application startup.

| Services | Work | Expected state |
| --- | --- | --- |
| `init` and `migrate` | Generate instance credentials and certificates, migrate the database | Both exit with code 0 |
| `database` and `queue` | PostgreSQL 17 stores durable state. Redis delivers jobs | Healthy |
| `milvus` | [Standalone Milvus](https://milvus.io/docs/install_standalone-docker.md) with embedded etcd and local storage | Healthy |
| `scanner` | [ClamAV](https://docs.clamav.net/manual/Installing/Docker.html) scans uploads over a Unix socket | Healthy once definitions load |
| `web` | Vue assets and Django ASGI on a single HTTPS origin | Healthy |
| `bootstrap` | Provisions service identities and refreshes authorization anchors | Runs continuously and waits for first setup |
| `worker`, `graph`, `collector` and `scheduler` | General work, graph extraction, resource sampling and one Beat scheduler | Begin consuming or scheduling after setup |

The database, Redis, Milvus and inference ports stay inside Docker. Milvus relies on an internal network without separate Milvus authentication in this example. Keep untrusted containers off these networks.

<a id="https"></a>

## 3. Set up local HTTPS and the first administrator

Once `web` is healthy, export the instance's public CA certificate.

```bash
docker compose cp web:/instance/localhost-ca.crt ./localhost-ca.crt
openssl x509 -in ./localhost-ca.crt -noout -fingerprint -sha256
curl --cacert ./localhost-ca.crt https://127.0.0.1:8443/api/installation/status/
```

1. Compare the fingerprint with the certificate you import into your own browser profile as a trusted certificate authority. Keep verification on. Only the public CA certificate belongs on the client.
2. Open [https://127.0.0.1:8443/](https://127.0.0.1:8443/) on the host. Loopback refers to the browser's machine. On a headless server use a trusted management environment that can reach the host's loopback port. No public gateway is configured.
3. Choose an administrator name and strong password. Click **初始化管理员**. The service reloads after initialization. Wait for it to return before signing in. An initialized instance opens the login page directly.
4. Check the installation after signing in.

```bash
docker compose exec -T web python /app/deploy/entry.py status
```

Look for PostgreSQL TLS, Redis, Milvus, ClamAV and `Bootstrap ready`. The queues should include `celery`, `mra-graph` and `mra-resource`. Bound models can be empty at this stage. This read-only status report sends no documents or inference requests.

## 4. Serve models locally if you need them

The [inference overlay](../deploy/compose.models.yaml) uses [llama.cpp](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md) with three GGUF files. Pick models suitable for your languages, task and context length. The directory is mounted read-only. Keep unrelated files out of it.

| Filename | Requirements | Alias |
| --- | --- | --- |
| `chat.gguf` | Chat template and instruction following, optionally classification and graph extraction | `workspace-chat` |
| `embedding.gguf` | Embedding model supporting `mean` pooling | `workspace-embedding` |
| `rerank.gguf` | Cross-encoder reranker supporting `rank` pooling | `workspace-rerank` |

Place a single file per role in `$HOME/mcp-rag-models`. For sharded distributions follow the publisher's merge instructions. Make sure the inference containers can read these files.

```bash
export MRA_MODEL_DIR="$HOME/mcp-rag-models"
mkdir -p "$MRA_MODEL_DIR"
ls -lh "$MRA_MODEL_DIR"/{chat,embedding,rerank}.gguf
```

<details>
<summary>Optional example weights for a new installation</summary>

Check the license, sizes and digests on the [Qwen2.5-3B-Instruct](https://huggingface.co/Qwen/Qwen2.5-3B-Instruct-GGUF/blob/main/qwen2.5-3b-instruct-q4_k_m.gguf), [Nomic Embed Text](https://huggingface.co/nomic-ai/nomic-embed-text-v1.5-GGUF/blob/main/nomic-embed-text-v1.5.Q4_K_M.gguf) and [BGE Reranker](https://huggingface.co/gpustack/bge-reranker-v2-m3-GGUF/blob/main/bge-reranker-v2-m3-Q4_K_M.gguf) pages. This combination illustrates the configuration. The DGX measurements used different models. Choose appropriate models for long documents, multilingual search or advanced reasoning.

These commands download weights from Hugging Face. Skip them if you have files already. Check available storage and accept the relevant licenses first.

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

Compare all three SHA-256 digests with the published values. Once they match, rename the files. Pin the versions and image digests in your own deployment records for repeatable upgrades.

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

Choose **one** configuration below. Run the same `export` lines again whenever you start a new shell. Preserve the project name and port.

### CPU

```bash
export MRA_MODEL_DIR="$HOME/mcp-rag-models"
export COMPOSE_FILE=compose.yaml:deploy/compose.models.yaml
docker compose config -q
docker compose up -d
docker compose ps -a
docker compose exec -T web python /app/deploy/entry.py status
```

### NVIDIA GPU

The [GPU overlay](../deploy/compose.gpu.yaml) assigns chat and embeddings to the GPU. Reranking runs on the CPU. Use `MRA_CUDA_IMAGE` to select a [llama.cpp image](https://github.com/ggml-org/llama.cpp/blob/master/docs/docker.md) compatible with your platform and driver.

```bash
export MRA_MODEL_DIR="$HOME/mcp-rag-models"
export COMPOSE_FILE=compose.yaml:deploy/compose.models.yaml:deploy/compose.gpu.yaml
docker compose config -q
docker compose up -d
docker compose ps -a
docker compose exec -T web python /app/deploy/entry.py status
```

Wait for all three models to load. If a service stays unavailable, check `docker compose logs --tail 50 chat embedding rerank` for architecture, model, permission or memory issues.

<a id="models"></a>

## 5. Connect your own endpoints

Open **管理 → 模型管理** (Administration → Models). Choose a purpose, enter the API address and credentials, and click **获取并选择模型** to fetch the catalog. For the internal services above leave the key blank and use the base URL without `/v1`. Save each purpose separately.

| Purpose | Local address | Model | Action |
| --- | --- | --- | --- |
| Chat 对话 | `http://chat:8080` | `workspace-chat` | Select, set as default, verify and open it. Confirm it appears in the new chat menu |
| Embedding 向量 | `http://embedding:8080` | `workspace-embedding` | Verify and activate. Rebuild affected indexes after changing embedding models |
| Reranking 重排 | `http://rerank:8080` | `workspace-rerank` | Verify and activate |
| Classification 分类 | `http://chat:8080` | `workspace-chat` | Reuse chat or choose a dedicated service |
| Graph extraction 图谱 | `http://chat:8080` | `workspace-chat` | Activate only after approving this service to process document contents |

**Check the embedding writer.** After activation, look for the green **当前启用** (active) badge in the saved models list. Registration alone does not activate a model. Existing indexes retain their respective retrieval bindings.

With a separate server-managed writer, the page hides old reader configurations and makes the address and key fields read-only. Click **测试连通性** (test connection) to send a query embedding request and a document embedding request to the current writer. Both use fixed sample text. This check leaves your files and configuration untouched. If the configuration changes during the check, review the refreshed model before trying again. The frontend demo only simulates the check.

For an existing provider use a URL reachable from the containers. Within each container, `127.0.0.1` refers to that container. Chat requires a compatible catalog and streaming API. Embedding and reranking endpoints must support their respective inference tasks. Enter API keys only in the administrative UI and keep them out of Git.

**Decide what can leave the host.** Chat can receive questions and evidence. Embedding, reranking, classification and graph models receive relevant text. Use an external service only when you authorize that transfer. Public model origins start disabled. Set `MRA_ALLOWED_HTTPS_ORIGINS` to comma-separated HTTPS origins with explicit ports, such as `https://api.example.com:443`. Run `docker compose up -d` again. Keep paths and credentials out of the allowlist.

## 6. Ask your first question with a source

1. Write a short UTF-8 text file with a fact you can verify, such as an event date and venue.
2. Open **文件 → 上传文件**, select the file and confirm. Receipt at 100% is followed by classification, parsing, vector generation, index writes and verification.
3. Open **处理进度**. Wait for Q&A readiness (`qa_ready=true` in the API). A classification timeout may route the file to the default library. Filing alone cannot establish that the model classified it successfully.
4. Start **新聊天**. Select the available model and leave the project group unrestricted when using personal files. Ask for the fact, naming the file and requesting a citation.
5. Compare the answer to the original. Click the source to verify the file, version and passage. A citation number alone cannot establish correctness. Graph extraction can finish after Q&A becomes available.

<a id="inventory"></a>

### Check each file and its citation

Prepare two short UTF-8 files, one with seed planting instructions and one describing how to organize observation photos. Wait for both to be ready for Q&A. Choose a group that contains both files or leave the group unrestricted for personal uploads.

1. Ask “Make a reading guide for this collection. Give the purpose of each file and cite the passage.” The inventory uses one passage per currently authorized, searchable version and processes up to six files per batch. It flags gaps and falls back to a passage when a summary fails validation.
2. Open both citations and check their filenames and passages. Reopen the conversation and check the last reference again. Follow up with “Which file should I consult before sorting photos?” and verify the source.
3. If an upload is missing, check its processing status, group sharing and personal Q&A settings. A change in access or version requires a fresh source check.

An inventory sends filenames and selected passages to your configured chat model. Choose a model approved to process those materials. The inventory itself requires no web search.

<a id="graph-window"></a>

### When the graph updates

Search becomes available as soon as the file is ready for Q&A. On graph-enabled installations open **管理 → 图谱同步** to check the model, service identity, nightly schedule and recent jobs. Skip this section if you installed without the graph module.

1. Bind your graph model in step 5 and approve it for document content. Check the step 3 status output for the `mra-graph` queue. Run `docker compose ps graph scheduler` to confirm that the graph worker and a single Beat scheduler are running.
2. The [scheduled job](../backend/config/settings.py) starts at 14:00 UTC, or 22:00 Beijing time. Extraction and entity linking can run until 06:00 the next morning in Beijing. **立即运行** is disabled during the day and dispatches up to five file versions per manual run at night. Select **刷新** if the page stayed open across the boundary.
3. Chat gets priority. At closing time the worker interrupts only the model connection owned by that graph job. The next run rechecks access, source, parse artifact, model and prompt before resuming unfinished batches. Temporary records expire after three days without revalidation. Expired batches require recomputation.
4. Deleting or globally blocking a source interrupts extraction across its versions and clears temporary batches. Deletion appears as **已取消** and a global block reports a source change. Hiding a file or excluding it from personal Q&A leaves shared extraction intact.

Upgrade `web`, `worker`, `graph` and `scheduler` together using the same application image in step 9. To stop the scheduled scan alone, set `MCP_RAG_GRAPH_NIGHTLY_ENABLED: "0"` for those four services in a Compose override outside the repository and recreate the services. To stop extraction as well, deactivate the graph model in model management.

<a id="capacity"></a>

## 7. Tune for the available memory

The [historical DGX runs](../README_EN.md#dgx) used their own inference configuration. The public Compose files start with these limits.

| Component | Starting point | How to adjust |
| --- | --- | --- |
| Application | One web process, two concurrent Q&A slots and one graph extraction slot | Set `MRA_QA_SLOTS` and `MRA_GRAPH_SLOTS`, then run `docker compose up -d` |
| Background parallel work | Hold back extra work when Linux reports 15 GiB available or less, or when chat is queued or running | Set `MRA_PIPELINE_RESERVE_GIB` to a positive integer in the local Compose environment. It maps to `MCP_RAG_PIPELINE_RESERVE_GIB` in the app. Raising it makes background work yield earlier |
| Inference | Two chat slots sharing a 32,768-token allocation, 16,384 each. One slot per embedding and reranking service | Change `--parallel` and `--ctx-size` in the [model overlay](../deploy/compose.models.yaml). When reused, chat also handles classification and graph requests |
| Background tasks | One single-slot worker per queue and one Beat process | Keep resource sampling independent. Observe memory and queue depth before raising concurrency |
| Uploads | 512 MiB per file, 5 GiB per user, 100 GiB each for the workspace and library | Change the byte limits in [compose.yaml](../compose.yaml). Quotas reserve no disk. Parsers may impose separate limits |

Use `free -h` for host memory and `docker compose stats --no-stream` for process groups. Use total available memory on a unified-memory system. Load chat first, then add embedding, reranking and OCR. Reduce concurrency or context length when memory runs low, or choose a smaller quantized model. Latency depends on hardware and workload.

**Memory threshold.** The 15 GiB threshold controls when extra work can start. In-flight jobs, basic OCR and serial processing can still proceed. Available memory can dip below the threshold at peak load. Count shared CPU and GPU memory only once on a DGX.

**Document embeddings.** [Precomputation](../backend/retrieval/embedding_cache.py) prepares windows of 64 chunks and submits one inference batch at a time. For larger jobs the CPU can prepare the next window and write the previous cache entries while the model runs. This requires a separate batch-capable writer, PostgreSQL autocommit and an idle foreground. Transactions, document row-level security, an explicit execution connection or an execution guard keep the process serial. The general model setup in step 4 does not automatically reproduce the GPU batching used in the [isolated comparisons](../README_EN.md#benchmarks).

**Long answers and timeouts.** By default the workspace leaves output length to the inference service and imposes no overall generation deadline. Context size, provider settings and proxy timeouts still apply. For a cut-off answer, check the provider's finish reason and the proxy's streaming settings. Increasing a quota does not expand the model context. Parsing and retrieval retain separate timeouts.

<a id="pdf"></a>

## 8. Optional PDF and OCR

The [MinerU Tasks client](../backend/ingestion/mineru_local_client.py) expects a compatible service. The base stack excludes parser servers and weights. A standalone `/file_parse` endpoint does not implement the required task protocol.

- Supply a service compatible with MinerU 4.3 Tasks and a Bearer token. It needs `/v1/tasks`, uploads, progress and `/v1/files/{id}/content`. The client requires a numeric HTTP loopback address with an explicit port.
- Run the parser in the calling worker's network namespace or provide a controlled loopback-only endpoint there. The host and containers have separate loopback addresses. Provide the same access to web preprocessing if enabled.
- After installation, read `Workspace library ID` in the status command from step 3. Set `MCP_RAG_MINERU_LOCAL_API_URL`, `MCP_RAG_MINERU_LOCAL_API_KEY_FILE` and `MCP_RAG_MINERU_ALLOWED_KB_IDS` for `bootstrap`, `worker` and `web` in a private Compose override outside Git. Use a comma-separated list of approved library IDs. An empty list denies every library. Mount your token file read-only at the specified container path and grant the application user read access.
- Append the absolute path to your override to `COMPOSE_FILE`, separating files with a colon. Start with `compose.yaml` if the variable is unset. Run `docker compose config -q` and `docker compose up -d`. Check the library scope again. An allowed scope does not verify the parser connection or the token.
- **The optional public SDK uploads document contents.** Only choose it on a separate installation where you approve this transfer. Set the library scope, leave the local URL empty and provide `MCP_RAG_MINERU_ALLOW_PUBLIC=1`, `MCP_RAG_MINERU_PUBLIC_API_URL` (a verified HTTPS endpoint with path `/api/v4`) and `MCP_RAG_MINERU_API_KEY_FILE`. Local processing approval cannot authorize a switch to public processing. Keep tokens out of URLs, the UI and Git.

<a id="web-search"></a>

### Optional web search

1. Provide your own SearXNG service with JSON output enabled. The workspace accepts HTTP on a numeric loopback or private IP, optionally with a port. Loopback refers to the calling container's network namespace. Omit credentials and query strings.
2. Set `MCP_RAG_WEB_SEARCH_URL` on `web` and `worker` in an override outside Git. Set `MCP_RAG_WEB_SEARCH_ENGINES` only to restrict engines. Load the override as described above and run the status command from step 3. Expect `Web search disabled`. If it reports `not configured`, check the URL and the container environment.
3. Open **Administration → Models → Web search**, enter a reason and enable it. Search terms go to your SearXNG instance and may reach the engines it uses. Leave this off for sensitive queries. To disable, turn off the administrator switch before removing the settings and reloading the services.

**With search alone**, the workspace uses titles, snippets and URLs without opening the pages. If a public topic is missing, it can select a candidate phrase from the user's own words. Your configured model receives the full question, the original search terms and the candidate for review. Only an approved follow-up goes to SearXNG while search is still enabled.

<a id="read-pages"></a>

#### Optional page reading (v0.5.3)

**Off by default.** This lets the application server contact public sites directly. Stop at the previous step if you only want snippets. To check original sources, first approve outbound DNS and public HTTPS access. Merge these keys into your private Compose override outside Git, keeping the search URL and your other environment settings.

```yaml
services:
  web:
    environment:
      MCP_RAG_WEB_READ_PAGES: "1"
  worker:
    environment:
      MCP_RAG_WEB_READ_PAGES: "1"
```

1. Check that `COMPOSE_FILE` includes the override, then run `docker compose config -q` and `docker compose up -d web worker`. The administrator must still enable search. Both services use system DNS by default. Set `MCP_RAG_WEB_DNS_SERVER` only to use a specific resolver for A records. With that resolver you can also bind a local source address using `MCP_RAG_WEB_DNS_SOURCE`. Both settings start empty.
2. Ask about a public notice using a non-sensitive question. Open a citation and compare the date and wording. The workspace reads up to two pages in parallel per batch and can review additional search terms if evidence is missing. If you only see snippets, check access to the site and whether the page covers your question. Responses are limited to 4 MiB each. A separate pypdf process extracts text from public PDFs up to 200 pages and 500,000 characters, without OCR. [MinerU for uploads](#pdf) has its own configuration.
3. To return to snippets, change both values to `"0"` and reload the same services. To stop all search activity, turn off the administrator switch first.

**What leaves the server.** SearXNG receives search terms. The resolver sees hostnames. Sites see the server's outbound IP and the requested path, including the query string. The reader connects over HTTPS to validated public addresses, restricts redirects and linked pages to the same host and sends no sign-in cookies. Your configured model can receive the question, candidate terms and page extracts. Choose models and search engines that can handle that data. Plain text Q&A requires neither MinerU nor web search.

## 9. Troubleshooting and upgrades

For an API failure, copy the `X-Request-ID` response header from the browser network panel and look for the corresponding `request_id` in service logs. Graph extraction retains reusable batch records. Recovery checks the source and evidence, distinguishing discarded candidates from a batch with no supporting passage.

| Symptom | Where to look |
| --- | --- |
| Initialization or migration exits nonzero | First error, disk space and matching instance volumes. Preserve the volumes |
| Browser cannot connect | Web health, port, certificate fingerprint and browser location |
| Empty model menu | Endpoint reachability from containers, model readiness, credentials, purpose and chat availability |
| Upload stalls | Scanner, service identities, three active queues, scheduler and fresh capacity observations. Inspect the failing stage |
| No search results | Readiness, access, project scope, embedding model and active index generation |
| Incorrect answer | Inspect the cited passage. If retrieval is correct, review model language support, instruction following and context size |

Keep the same project name and Compose environment. Redact filenames and private service details before sharing logs.

```bash
docker compose ps -a
docker compose logs --tail 60 init migrate bootstrap web
docker compose logs --tail 60 worker graph collector scheduler
docker compose logs --tail 60 scanner milvus
```

**Stop and resume** with the same volumes.

```bash
docker compose stop
docker compose up -d
docker compose exec -T web python /app/deploy/entry.py status
```

<a id="upgrade"></a>

### Upgrade to v0.5.3 or the current main branch

**Before upgrading**, record your Git revision, images and configuration. Quiesce writes and back up a consistent set of volumes including `postgres`, `vectors`, `runtime`, `instance`, `anchors`, `signer`, `db-auth`, `redis-auth` and `https`. Separately protect your weights, parser configuration and secrets. Avoid `down -v`. Proceed once you have a recoverable backup.

Keep the same Compose project name, `COMPOSE_FILE` and private overrides. The commands below track `main`. To pin this release, start with a clean working tree, replace the first line with `git fetch origin tag v0.5.3` followed by `git switch --detach v0.5.3`, then run the Compose commands. The `migrate` service applies Django migrations, including [0016 for evidence receipts](../backend/conversation/migrations/0016_evidence_receipt.py), before the application starts. Older turns receive no retrospective receipts. The workspace checks current access when it needs to look up the evidence again.

Full conversation lookup requires an HTTP model at a loopback IP. In the default setup, `chat` runs in a separate container. Changing its address to `127.0.0.1` would point the workspace back at itself. Keep the working address and check the [backend notes](../backend/README.md#verification) for feature availability.

```bash
git pull --ff-only
docker compose config -q
docker compose build init scanner
docker compose up -d
docker compose ps -a
docker compose logs --tail 30 migrate
docker compose exec -T web python /app/deploy/entry.py status
```

Check that `migrate` exited with code 0 and `web` is healthy. If migration fails, preserve the volumes and inspect the first error. These read-only queries check migration history, table policies and the application role in the bundled PostgreSQL service without reading any conversation content.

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

Expect `0016_evidence_receipt`, two `t` flags, `evidence_read / SELECT` and `evidence_write / INSERT`, then two `f` flags. For an external database, check the actual application role. Superusers and roles with `BYPASSRLS` bypass [PostgreSQL row security](https://www.postgresql.org/docs/17/ddl-rowsecurity.html), so keep those privileges off the application role. These checks cover database configuration only. Configure your models and check citations in the workspace as described above.

For a rollback involving schema changes, restore the corresponding code, images and a consistent set of volumes from the same point in time.
