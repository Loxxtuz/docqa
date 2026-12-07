# 基于 RAG 的校园私有文档智能问答平台设计与实现

本项目面向课程资料、实验手册和校内政策文件。师生可以选择课程或项目后提问，根据答案中的引用回到原文核对。

当前可以运行 FastAPI 服务，检查 PostgreSQL 连接与 pgvector 扩展是否可用。文档上传、解析、入库与索引构建安排在后续阶段，详见[后端实施 TODO](docs/后端实施TODO.md)。

## 启动本地开发环境

准备 Python 3.11 和带 Compose 的 Docker 引擎。本机使用 OrbStack，可先执行 `orbctl start`。以下命令均从仓库根目录执行。

```sh
python3.11 -m venv backend/.venv
backend/.venv/bin/python -m pip install -r backend/requirements.txt
python3.11 scripts/init_env.py
docker compose up -d --wait db
backend/.venv/bin/python -m uvicorn campus_qa.main:app --app-dir backend/src --env-file .env --host 127.0.0.1 --port 8000
```

初始化脚本从 `.env.example` 生成本地 `.env` 和随机数据库密码，重复运行会保留原配置。数据库默认使用本机端口 `55432`，文件保存在 `data/postgres/`。端口冲突时可调整 `.env` 中的 `PGPORT` 并重启数据库和 API。保留已有数据库时也应保留对应的密码。

在另一个终端检查服务，或用浏览器打开[本地接口文档](http://127.0.0.1:8000/docs)。

```sh
curl -fsS http://127.0.0.1:8000/health/live
curl -fsS http://127.0.0.1:8000/health/ready
```

`/health/live` 返回 `{"status":"ok"}` 表示 API 可达。`/health/ready` 返回 `{"status":"ready"}` 表示 API 可以用项目配置连接数据库并查到 pgvector。数据库不可用时，就绪接口返回 HTTP 503。结束开发时，在 API 终端按 Ctrl+C，再执行 `docker compose stop db`。

## 目录

| 路径 | 用途 |
| --- | --- |
| `frontend/src/` | 文档管理、问答、引用预览和运行统计页面 |
| `backend/src/campus_qa/main.py`、`api/` | FastAPI 入口与 HTTP 路由，现有接口为存活和就绪检查 |
| `backend/src/campus_qa/infrastructure/` | 数据库连接检查等外部服务访问 |
| `backend/src/campus_qa/documents/` | 预留文档上传、文档库管理与处理状态，`parsers/` 负责按格式提取内容和位置 |
| `backend/src/campus_qa/workers/` | 预留后台任务执行入口，供后续解析与建索引使用 |
| `backend/src/campus_qa/retrieval/` | 预留索引构建、关键词检索、向量检索和结果合并 |
| `backend/src/campus_qa/chat/`、`statistics/` | 预留会话、引用与运行统计 |
| `backend/requirements.txt` | 运行依赖及本次验证的版本 |
| `compose.yaml`、`scripts/` | 本地数据库配置与环境初始化 |
| `tests/` | 功能测试和可公开的测试样例 |
| `docs/` | 项目文档和开源项目调研 |
| `data/` | 本地私有文档、解析结果和索引，内容由 Git 忽略 |

目录划分参考了 WeKnora 将接口、文档解析和后台任务分别组织的做法。后续由前端发起文件上传，API 接收原件，后台调用解析器并写入索引。首版在同一个 Python 项目中维护这些模块。[WeKnora 架构说明](https://github.com/Tencent/WeKnora/blob/main/website-docs/02-architecture/01-overview.md)

## 课题要求

1. 导入 PDF、Word、PPT、TXT 和 Markdown，扫描件通过 OCR 识别后入库。
2. 按课程或项目分组管理文档，支持删除文档和重建索引。
3. 结合向量检索和关键词检索，兼顾自然语言提问和专业术语匹配。
4. 答案逐条标注引用片段编号，点击引用可定位到原文对应位置。
5. 支持连续追问，保留会话上下文和历史记录。
6. 检索证据不足时返回 `资料中未包含相关内容`。
7. 在统计页面展示提问量、检索命中率和平均响应时间。

项目参考资料见[开源项目调研](docs/开源项目调研.md)，协作约定见 [AGENTS.md](AGENTS.md)。
