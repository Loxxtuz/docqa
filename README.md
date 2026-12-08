# 基于 RAG 的校园私有文档智能问答平台设计与实现

本项目面向课程资料、实验手册和校内政策文件。师生可以选择课程或项目后提问，根据答案中的引用回到原文核对。

当前可以通过 FastAPI 创建私有知识库、上传和管理文档。TXT、Markdown 和 PDF 上传后会自动分片，可按关键词查找。TXT 和 Markdown 片段能定位到原文行，PDF 片段能定位到原页的文字或表格。[PDF 解析优化记录](docs/PDF解析优化记录.md) · [后端实施 TODO](docs/后端实施TODO.md)

## 启动本地开发环境

准备 Python 3.11 和带 Compose 的 Docker 引擎。本机使用 OrbStack，可先执行 `orbctl start`。以下命令均从仓库根目录执行。

```sh
python3.11 -m venv backend/.venv
backend/.venv/bin/python -m pip install -r backend/requirements.txt
python3.11 scripts/init_env.py
docker compose up -d --wait db
docker compose exec -T db sh -c 'exec psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < backend/migrations/001_documents.sql
docker compose exec -T db sh -c 'exec psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < backend/migrations/002_pdf_pages.sql
docker compose exec -T db sh -c 'exec psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < backend/migrations/003_pdf_layout.sql
docker compose exec -T db sh -c 'exec psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < backend/migrations/004_pdf_chunks.sql
docker compose exec -T db sh -c 'exec psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < backend/migrations/005_pdf_chunk_context.sql
docker compose exec -T db sh -c 'exec psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < backend/migrations/006_document_texts.sql
docker compose exec -T db sh -c 'exec psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < backend/migrations/007_pdf_keyword_search.sql
backend/.venv/bin/python scripts/setup_embedding_model.py
docker compose exec -T db sh -c 'exec psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < backend/migrations/008_chunk_embeddings.sql
docker compose exec -T db sh -c 'exec psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < backend/migrations/009_vector_hnsw.sql
docker compose exec -T db sh -c 'exec psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < backend/migrations/010_processing_jobs.sql
docker compose exec -T db sh -c 'exec psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < backend/migrations/011_embedding_input_digest.sql
docker compose exec -T db sh -c 'exec psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < backend/migrations/012_numbered_reference_search.sql
docker compose exec -T db sh -c 'exec psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < backend/migrations/013_maas_embeddings.sql
backend/.venv/bin/python -m uvicorn docqa.main:app --app-dir backend/src --env-file .env --host 127.0.0.1 --port 8000
```

另开一个终端，从仓库根目录启动文档工作进程。它每秒检查一次 PostgreSQL 任务队列，读取与 API 相同的 `.env`。停止后任务保存在数据库里，重新启动即可继续处理。开发结束时可在该终端按 Ctrl+C。

```sh
PYTHONPATH=backend/src backend/.venv/bin/python -m docqa.workers.documents
```

初始化脚本生成本地 `.env` 和 `data/auth-tokens.json`，重复运行会保留现有密码和令牌。升级时安装新的依赖，按编号执行尚未应用的迁移，再重启 API。数据库默认使用本机端口 `55432`，文件保存在 `data/postgres/`。端口冲突时可调整 `.env` 中的 `PGPORT` 并重启数据库和 API。

在另一个终端检查服务，或用浏览器打开[本地接口文档](http://127.0.0.1:8000/docs)。

```sh
curl -fsS http://127.0.0.1:8000/health/live
curl -fsS http://127.0.0.1:8000/health/ready
```

`/health/live` 返回 `{"status":"ok"}` 表示 API 可达。`/health/ready` 检查数据库连接、pgvector 和业务表，环境就绪时返回 `{"status":"ready"}`，未就绪时返回 HTTP 503。结束开发时，在 API 终端按 Ctrl+C，再执行 `docker compose stop db`。

向量与混合检索的使用方式、模型文件和评测命令见[向量与混合检索](docs/向量与混合检索.md)。同一知识库内的重复内容可以复用向量，升级步骤与实测见[索引构建优化](docs/索引构建优化调研.md#本地实现与对照)。

### 全局配置

API 和工作进程读取 [backend/config/config.yaml](backend/config/config.yaml)。可在这里修改向量服务地址、模型、批次大小、超时及召回策略，也可配置问答模型和后台轮询间隔。修改后重启 API 与工作进程。部署需要独立配置时，用 `DOCQA_CONFIG_FILE` 指向另一份完整 YAML。相对模型目录和令牌文件路径以仓库根目录为准。

旧部署的 `DOCQA_EMBEDDING_PROVIDER`、`DOCQA_EMBEDDING_DIR`、`DOCQA_VECTOR_STRATEGY`、`DOCQA_VECTOR_MIN_SIMILARITY`、`DOCQA_CHAT_MODEL` 和 `DOCQA_TOKEN_FILE` 仍可覆盖对应 YAML 字段。若希望修改 YAML 后生效，检查本机 `.env` 或进程环境中是否有同名覆盖。MaaS API Key、PostgreSQL 连接凭据放在本地环境中，用户令牌保存在对应的本地令牌文件。

### 选用华为云 BGE-M3

本地 BGE 是默认配置。使用 MaaS 时，先在华为云开通 BGE-M3 服务，应用 `013_maas_embeddings.sql`，在 `backend/config/config.yaml` 中将 `embedding.provider` 设为 `maas`，并在本机 `.env` 中设置 `DOCQA_MAAS_API_KEY`，再重启 API 与工作进程。`embedding.maas.endpoint` 默认指向 MaaS 的 `POST /v1/embeddings`，模型默认是 `bge-m3`。请求使用 Bearer API Key。云端向量化会把文档片段、标题上下文和提问发送给华为云，只在允许外发这些内容的部署中启用。[华为云文本向量接口](https://support.huaweicloud.com/model-call-maas/model-call-027.html)

已有库可调用 `POST /knowledge-bases/{id}/vector-index` 预建 MaaS 向量，也可在首次向量检索时补建。BGE-M3 的 1024 维向量与本地 512 维向量分表保存。MaaS 模型名称或地址变化时会补建向量，现有本地向量可继续使用。升级前使用旧标识的 MaaS 向量会按新标识重新生成。切换后可从 `GET /documents/{id}/index` 查看模型和覆盖情况。MaaS 拒绝请求时，向量操作会显示服务返回的 HTTP 状态码；HTTP 403 可检查密钥所属区域、模型服务开通状态和访问权限。[BGE-M3 模型规格](https://huggingface.co/BAAI/bge-m3#specs)

## 文档上传与访问

打开本地接口文档，点 **Authorize**，从本机 `data/auth-tokens.json` 选择 `demo-a` 或 `demo-b`，填入该用户的令牌值。先用 `POST /knowledge-bases` 创建课程库，再用返回的 ID 上传文件。前端调用时发送 `Authorization: Bearer <token>`，使用 `multipart/form-data` 的 `file` 字段上传一份原件。

| 文件类型 | 允许的扩展名 |
| --- | --- |
| PDF | `.pdf` |
| Word | `.doc`、`.docx` |
| PowerPoint | `.ppt`、`.pptx` |
| 纯文本、Markdown | `.txt`、`.md` |

单文件上限 **20 MiB**。扩展名忽略大小写。上传时检查 PDF 文件头、Office 容器结构或文本编码。文本默认接受 UTF-8、GB18030，以及带 BOM 的 UTF-16 和 UTF-32。原件字节和元数据保存在同一 PostgreSQL 事务中，同名文件取得独立编号。

| 方法与路径 | 用途 |
| --- | --- |
| `POST /knowledge-bases`、`GET /knowledge-bases` | 创建、列出自己的知识库 |
| `GET /documents/formats` | 供前端查询扩展名和大小上限 |
| `POST /knowledge-bases/{id}/documents` | 上传并返回文件编号、文件名、所属库、大小、SHA-256、上传时间和状态 |
| `GET /knowledge-bases/{id}/documents` | 分页列出文件，支持 `limit` 和 `offset` |
| `GET /documents/{id}`、`GET /documents/{id}/download` | 查看元数据，或按当前文件名下载原始字节 |
| `GET /documents/{id}/pages` | 按物理页码升序返回正文和带坐标的 `blocks`，支持 `limit`、`offset` |
| `GET /documents/{id}/text` | 读取 TXT 或 Markdown 的原件编码、总行数和指定范围内的正文，支持 `limit`、`offset` |
| `POST /knowledge-bases/{id}/search` | 对整个库或选定文档做关键词、向量或混合检索，返回片段、排名和原文引用地址。[参数与示例](docs/向量与混合检索.md#从提问到引用) |
| `POST /knowledge-bases/{id}/ask` | 在当前库或指定文档中回答一次提问，返回原文答复、编号和可回查版本的引用。[本地启动与验证](#单轮问答与原文引用) |
| `POST /knowledge-bases/{id}/vector-index` | 提前为已有片段补建当前模型版本的向量 |
| `GET /documents/{id}/index` | 查看单份文档的分片版本、模型版本、带关键词的片段数和已有向量的片段数 |
| `POST /documents/{id}/reindex` | 提交后台重建任务，返回 HTTP 202 和任务编号。`?force=false` 仅补建缺失或过期的索引。[设计与调用示例](docs/文档索引设计.md) |
| `GET /documents/{id}/chunks` | 按原文顺序返回 PDF、TXT 或 Markdown 片段与来源，支持 `limit`、`offset` |
| `POST /documents/{id}/parse` | 提交 PDF、TXT 或 Markdown 补解析任务，返回 HTTP 202 和任务编号 |
| `GET /jobs/{job_id}`、`GET /documents/{id}/jobs` | 查任务进度、失败原因，或分页查看一份文档的任务记录 |
| `POST /jobs/{job_id}/retry` | 重新排队最近的失败任务，返回 HTTP 202，保留任务编号 |
| `GET /documents/{id}/citations/{chunk_id}` | 用检索结果中的片段编号取回当时的正文、来源位置和版本 |
| `PATCH /documents/{id}` | 通过 `{"filename":"新名称.pdf"}` 重命名，保留扩展名 |
| `DELETE /documents/{id}` | 删除原件与元数据，成功返回 204 |

首次上传返回 201。PDF、TXT 和 Markdown 的响应包含 `job_id`，前端可轮询 `GET /jobs/{job_id}`，待 `status=succeeded` 后读取正文和片段。Office 当前仅保存原件，`job_id` 为空。前端可在一次上传尝试中生成 `Idempotency-Key`，重试时复用。在同一库内，文件名和内容一致时返回 200 和已有编号，相同键对应不同文件则返回 409。格式不符返回 415，过大返回 413，空文件返回 422。

**导入 TXT。** 上传已有编码声明的文本时，可在 multipart 的文件部分发送 `Content-Type: text/plain; charset=big5`，或在上传地址添加 `?encoding=big5`。查询参数优先。支持 UTF-8、UTF-16/32、GB18030、GBK、GB2312、Big5 和 CP950。无 BOM 的 UTF-16/32 需要明确字节序，例如 `utf-16-le`。未声明编码时，先识别 BOM，再依次尝试 UTF-8 和 GB18030。原件下载保留上传时的字节。

**纠正编码。** 如果旧通知中的 `課程` 显示为 `揭祘`，可用 `POST /documents/{id}/parse?encoding=big5` 从原件重新解码。补解析时，指定编码与 BOM 冲突或正文无法解码会使任务进入 `failed`，详情见任务的 `error` 字段，已有正文仍可读取。不带参数调用解析接口，可以升级旧结果，升级时沿用先前成功解析的编码。上传重试沿用原有规则，同一知识库内，相同请求编号、原文件名和内容返回已有文档；修改解码方式使用解析接口。

**读取 TXT。** 第 2 版解析器移除文件开头的 BOM，将 CRLF、CR、NEL（U+0085）、行分隔符（U+2028）和段分隔符（U+2029）统一为 LF，保留空行、缩进、换页符和行尾空格。含有正文的 TXT 状态为 `parsed`，纯空白或只有 BOM 的 TXT 为 `no_text`。历史 TXT 可用 `POST /documents/{id}/parse` 生成正文或更新行号。

例如，`GET /documents/{id}/text?offset=1&limit=1` 读取第 2 行。返回的 `encoding` 是解析采用的编码，`line_count` 是总行数。每项 `lines` 包含从 1 开始的 `line_number`、原行文字 `text` 和规范化正文中的字符范围 `[start_offset, end_offset)`。偏移从 0 开始，按 Unicode 字符计数，不含行尾换行符。文件末尾的单个换行符结束当前行。

**导入 Markdown。** 上传 `.md` 后，用 `job_id` 查询解析进度。支持与 TXT 相同的编码，也可通过 `?encoding=big5` 或文件部分的 `Content-Type: text/markdown; charset=big5` 指定编码。以前已上传的 Markdown 可直接调用 `POST /documents/{id}/parse` 补解析。升级本地环境时安装更新后的 `backend/requirements.txt`，再重启 API 和工作进程。

**Markdown 分片。** 第 2 版保留源码和章节路径。可定位到原文的 YAML 文档标题会随子片段参与检索，普通正文优先按段落、列表项和句末拆分。管道表格逐行引用并保留表头。围栏内的井号按代码处理，超长代码块的后续片段携带语言声明。图片和链接保留原始 Markdown 语法。[解析优化与同题对照](docs/Markdown解析优化记录.md)

`text/x-markdown` 上传也支持字符集声明，Windows-1252 或 ASCII 文件可显式指定编码。已有第 1 版文档可调用 `POST /documents/{id}/parse` 升级。检索结果的 `citation_url` 可取回原片段，例如 `GET /documents/{id}/text?revision=1&offset=2&limit=1` 会读取第 1 版第 3 行。[基础版边界与测试](docs/TXT与Markdown导入解析调研.md#markdown-基础版)

**TXT 分片。** 第 4 版保留章节、条款、实验、步骤和成对问答，并识别行首的紧排规范条文（如 `第一条学生须按时报到。`）及简短分级标题（如 `一、申请条件`、`（一）在校生`）。普通段落最多 512 个 Unicode 字符，长段优先按段落、换行和标点切分。连续制表符表格按行处理，后续行继承列名及表头的原文位置。表头需有 2 至 32 个含文字的列名，随后至少一行列数相同。历史 TXT 可调用 `POST /documents/{id}/parse` 后等待任务完成，已有引用仍可回查原版本。[分片基础与样例对照](docs/TXT分片优化记录.md)

每个 TXT 片段的 `sources[0]` 保存起止行号 `start_line`、`end_line`，以及规范化正文中的字符范围 `[start_offset, end_offset)`。例如，来源为第 3 至 4 行时，用 `GET /documents/{id}/text?offset=2&limit=2` 即可查看对应两行。历史 TXT 可通过补解析任务升级分片规则，按已保存的正文生成新版片段。查阅旧引用时，在正文接口带上片段的 `revision` 参数。重新指定编码使正文变化后，片段和索引随正文一起更新。

上传 [两页中文实验手册](tests/fixtures/lab-manual.pdf) 后，从上传响应取 `id` 和 `job_id`。任务完成后读取文档详情中的 `parse_status` 和 `page_count`。对这份样例请求 `GET /documents/{id}/pages?offset=1&limit=1` 会返回物理第 2 页，正文包含延期说明。只有文档所有者可读取页面或发起解析，删除文档时一并删除页文本。下表为 PDF 的解析状态。

| `parse_status` | 含义 |
| --- | --- |
| `parsed` | 至少一页有文字。每页都有 `page_number` 和 `text`，未提取到文字的页保留空字符串。 |
| `no_text` | 所有页均未提取到文字，例如空白文档或识别不到文字的图片。 |
| `failed` | 加密或无法解析等错误见 `parse_error`，原件可以下载，页面列表为空。 |
| `not_parsed` | 旧文档尚未解析，或文件格式属于其他类型。 |

文件状态 `status=uploaded` 表示原件已保存。通过上传格式检查的 PDF 即使解析失败，首次上传仍返回 201。解析器第 2 版用 PyMuPDF 提取版面，RapidOCR 使用安装包自带模型在本机执行识别。工作进程负责 OCR 和分片。升级成功后，新版页面和片段在同一个事务中发布。升级失败时可继续读取上次成功的版本。

上传[五页版面样例](tests/fixtures/pdf-layouts.pdf)可以分别检查双栏、课程表、图文混排、中文扫描和空白页。每个块的 `kind` 为 `text`、`table` 或 `ocr`，`bbox` 是按显示页左上角计算的相对坐标 `[左, 上, 右, 下]`，取值 0 到 1。表格块提供 `rows`，OCR 块提供模型识别分数 `confidence`。识别为重复页眉或页脚的块带 `role`，仍可用于定位。历史页可先按原有的 `text` 展示。

**PDF 分片。** `chunk_version=2` 按阅读顺序切分正文，每段最多 512 个 Unicode 字符，优先保留完整句子。编号章节、条款、实验和步骤另起一段。规则表格每个数据行独立成段，保留首行表头和完整数据行。已识别的表题随每行返回。明确的续文和版面连续的未完句可以跨相邻页，空白页断开上下文。[开源实现、分片规则与样例对照](docs/PDF分片优化记录.md)

`GET /documents/{id}/chunks` 按文档内的 `chunk_number` 返回片段。以样例中的数据结构一行为例，`text` 含课程名、3.5 学分和 56 学时，`context` 给出表题及其来源，`sources` 指向数据行。每处来源包含从 1 开始的物理页码，有版面数据时还有块号和相对矩形。文本来源的 `char_start`、`char_end` 是块内从 0 开始、左闭右开的 Unicode 字符区间。只有页正文的历史记录使用整页内的区间。表格的 `row_number` 从 1 开始，表头占第 1 行。重建会生成新的片段 ID。旧片段仍可按引用编号读取，页面接口支持 `?revision=版本号` 查看当时的解析页。

知识库和文件接口经应用内的路由网关处理。`@authenticated` 在读取表单前校验令牌，将用户 ID 存入请求级 `ContextVar`，请求结束后复位。每个用户只能访问自己的知识库和文件。令牌缺失或无效返回 401，文档不存在或属于其他用户均返回 404。令牌由本机文件管理，编辑后重启 API 生效。

在开发数据库运行期间，可执行以下命令验证上传、下载、重命名、删除与用户隔离。测试会创建和清理自己的临时数据库 schema。

```sh
backend/.venv/bin/python -m pip install -r backend/requirements-dev.txt
PYTHONPATH=backend/src backend/.venv/bin/python -m unittest discover -s tests -v
```

## 单轮问答与原文引用

先按上文启动数据库、API 和文档工作进程，并准备本地 BGE 向量模型。问答另外使用本机的 Ollama。可复用已有的 Ollama，或从仓库根目录使用 Docker 启动一个仅监听回环地址的实例。模型卷保存在本机。

```sh
docker run -d --name docqa-ollama -p 127.0.0.1:11434:11434 -v docqa-ollama-models:/root/.ollama ollama/ollama
docker exec docqa-ollama ollama list
# 首次使用且列表中尚无该模型时执行
docker exec docqa-ollama ollama pull qwen3:4b
```

文档处理完成后，向 `POST /knowledge-bases/{id}/ask` 发送 `{"query":"缓考申请在哪里提交？"}`。与搜索接口使用相同的 Bearer 令牌，也可用 `document_ids` 限定范围。每次独立检索，选取原句，并通过本地模型第二次核对适用对象、条件和例外。答复中的 `[1]` 对应 `citations` 中的 `number=1`，可用其 `citation_url` 取回原片段、版本及来源。资料不足时返回 `insufficient_evidence`、固定答复和空引用。需要模型且服务不可用时返回 HTTP 503。问答服务地址和模型名可在 `backend/config/config.yaml` 的 `chat` 下配置。[Ollama 结构化输出说明](https://docs.ollama.com/capabilities/structured-outputs)

每条引用的 `sources` 为整个片段的位置，`quote_sources` 为选中原句的位置。TXT 和 Markdown 可按行号及字符范围高亮，PDF 优先使用页码和块内字符范围，旧资料沿用已有的页或表格行定位。例如，资料只写了缓考申请在教务处提交。问提交地点时返回该原句及编号，问缓考截止日期时返回 `资料中未包含相关内容`。以下命令在临时 schema 中完成上传和实际模型验收。

```sh
DOCQA_TEST_OLLAMA=1 PYTHONPATH=backend/src:tests backend/.venv/bin/python -m unittest -v test_single_turn_answers
```

本机验收使用 Qwen3-4B 的 Q4_K_M 权重和 4096 token 上下文。约 4 GiB 内存的 CPU 容器中，Ollama 一次冷启动报告的模型加载时间为 14.8 秒。该值只计模型加载。[本次验证的官方权重](https://huggingface.co/Qwen/Qwen3-4B-GGUF/tree/bc640142c66e1fdd12af0bd68f40445458f3869b)

单独调用 `/search` 时，可传 `include_neighbors: true` 读取同一 TXT 标题或条款中紧邻的前后片段，各有独立的原文位置和引用地址。默认返回原有的排名结果。按条号查询时，标题中定义该条的原文优先于正文中提及该条的片段。

## 目录

| 路径 | 用途 |
| --- | --- |
| `frontend/src/` | 文档管理、问答、引用预览和运行统计页面 |
| `backend/src/docqa/main.py`、`api/` | FastAPI 入口、请求鉴权、健康检查与文档接口 |
| `backend/src/docqa/services/` | 知识库和文档业务规则，包括文件校验、重复上传处理和重命名限制 |
| `backend/src/docqa/dao/` | `models.py` 映射数据库表，`documents.py` 封装按用户归属查询、分页、行锁和写入 |
| `backend/src/docqa/infrastructure/` | SQLAlchemy 引擎、连接池、会话工厂和数据库就绪检查 |
| `backend/src/docqa/documents/` | 文件格式校验、PDF 解析进程、版面提取和 OCR |
| `backend/migrations/` | 按编号执行的数据库迁移 |
| `backend/src/docqa/workers/` | 领取解析和重建任务，记录处理阶段并发布文档版本 |
| `backend/src/docqa/retrieval/` | 关键词问句处理、本地向量编码、候选策略和排名融合 |
| `backend/src/docqa/chat/`、`statistics/` | 预留会话、引用与运行统计 |
| `backend/requirements.txt` | 运行依赖及本次验证的版本 |
| `compose.yaml`、`scripts/` | 本地数据库配置与环境初始化 |
| `tests/` | 功能测试和可公开的测试样例 |
| `docs/` | 项目文档和开源项目调研 |
| `data/` | 本地私有文档、解析结果和索引，内容由 Git 忽略 |

目录划分参考了 WeKnora 将接口、文档解析和后台任务分别组织的做法。首版在同一个 Python 项目中维护这些模块。[WeKnora 架构说明](https://github.com/Tencent/WeKnora/blob/main/website-docs/02-architecture/01-overview.md)

以上传为例，API 读取表单并传给 `DocumentService`。Service 校验文件、计算摘要，并判断重试是否对应同一份原件。`DocumentDAO` 使用 SQLAlchemy 查询当前用户的知识库，利用库内唯一约束处理并发上传。每次业务请求使用一个数据库会话，成功时先提交再发送响应，发生异常则回滚。列表和详情只读取元数据，下载时才读取原件。

## 课题要求

1. 导入 PDF、Word、PPT、TXT 和 Markdown，扫描件通过 OCR 识别后入库。
2. 按课程或项目分组管理文档，支持删除文档和重建索引。
3. 结合向量检索和关键词检索，兼顾自然语言提问和专业术语匹配。
4. 答案逐条标注引用片段编号，点击引用可定位到原文对应位置。
5. 支持连续追问，保留会话上下文和历史记录。
6. 检索证据不足时返回 `资料中未包含相关内容`。
7. 在统计页面展示提问量、检索命中率和平均响应时间。

项目参考资料见[开源项目调研](docs/开源项目调研.md)，协作约定见 [AGENTS.md](AGENTS.md)。
