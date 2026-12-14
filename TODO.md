# TODO：PostgreSQL + Celery + Redis Outbox 分布式导入改造

> 状态：**待实施**
>
> 目标：把当前 SQLite + 进程内 Worker 的本地模式，扩展为可选的 PostgreSQL + Celery + Redis 分布式模式；现有单机模式保持默认可用，不能被这次改造破坏。

## 背景与已完成前置

以下能力已经在当前代码中落地，本阶段直接复用：

- [x] PDF 流式上传、SHA-256、原子落盘
- [x] 异步导入任务、阶段进度、失败重试、服务重启恢复
- [x] 逐页 JSONL 断点，OCR 页面不重复执行
- [x] 分片断点续传（`/api/uploads/*`）
- [x] 同名文件新版本原子替换，旧版本标记 `superseded`
- [x] 增量索引：按 source 哈希只重算变更文档
- [x] manifest 原子切换后按 `source + version` 清理旧向量

当前默认运行方式：

```text
FastAPI ──> SQLite(ingest.db) ──> 进程内 IngestionWorker
                 │
                 ├── storage/ingest/uploads
                 ├── storage/ingest/processing
                 └── storage/ingest/documents
```

本阶段目标运行方式：

```text
FastAPI ──> PostgreSQL ──> outbox_events ──> Outbox Dispatcher ──> Redis
   │                                                               │
   │                                                               ▼
   │                                                        Celery Workers
   │                                          pdf_parse / pdf_ocr / chunk
   │                                          embedding / index
   │                                                               │
   └────────────── 共享 storage/ingest 与 Chroma 持久化目录 ◀──────┘
```

## 0. 约束与原则

- [ ] 默认配置仍使用 SQLite + 进程内 Worker，`docker compose` 单机部署不变。
- [ ] 分布式模式通过环境变量显式开启，例如 `INGEST_BACKEND=postgres`、`CELERY_BROKER_URL=redis://...`。
- [ ] RAG 业务层不直接依赖 PostgreSQL、Celery 或 Redis 的具体实现。
- [ ] 任务消息只携带 ID，不传 PDF 内容、Embedding 数组或大段文本。
- [ ] Chroma 写入集中到单一 `index` Worker，避免多个进程并发操作同一个 PersistentClient。
- [ ] 任意任务重复执行必须幂等；任务状态以数据库为唯一事实来源。
- [ ] 现有 API 响应尽量保持兼容，前端不需要因后端切换而改动。

## 1. 抽象 IngestStore 接口

- [ ] 新建 `src/ingest_store/`（或 `backend/app/store/`）包。
- [ ] 定义协议 `IngestStore`，至少覆盖当前 `src/ingest.py` 的公开能力：
  - [ ] `create_task` / `get_task` / `list_tasks` / `update_task`
  - [ ] `claim_next_task` / `requeue_task` / `recover_tasks`
  - [ ] `batch_statistics`
  - [ ] `create_upload_session` / `get_upload_session` / `upload_progress`
  - [ ] `save_upload_part` / `complete_upload_session` / `cancel_upload_session`
  - [ ] `cleanup_expired_uploads`
  - [ ] `record_document` / `get_document` / `find_document_by_hash` / `find_document_by_key`
  - [ ] `mark_superseded` / `forget_source`
  - [ ] `read_page_checkpoint` / `append_page_checkpoint` / `cleanup_checkpoint`
- [ ] SQLite 实现：包装现有 `src/ingest.py`，行为、错误码和返回结构保持不变。
- [ ] PostgreSQL 实现：使用 SQLAlchemy 2.x + `psycopg`。
- [ ] 工厂函数：根据 `INGEST_BACKEND` / `INGEST_DATABASE_URL` 返回实现。
- [ ] 所有调用方改为依赖 `IngestStore` 接口，而不是模块级 SQLite 函数。
- [ ] 为接口补契约测试：同一组用例分别跑 SQLite 与 PostgreSQL。
- [ ] 保留 `src/ingest.py` 的兼容导出，避免脚本和测试立即失效。

## 2. PostgreSQL 表结构与迁移

- [ ] 引入 Alembic，新增 `migrations/` 和初始 revision。
- [ ] 建表 `documents`：
  - [ ] `id`、`filename`、`original_filename`、`relative_path`
  - [ ] `file_hash`、`file_size`、`page_count`、`status`
  - [ ] `storage_path`、`source`、`pages_dir`
  - [ ] `current_version_id`、`created_at`、`updated_at`
  - [ ] `file_hash` 唯一索引；`(filename, relative_path)` 查询索引
- [ ] 建表 `document_versions`：
  - [ ] `id`、`document_id`、`version`
  - [ ] `file_hash`、`storage_path`
  - [ ] `parser_config_hash`、`embedding_model`
  - [ ] `status`、`total_chunks`、`indexed_chunks`
  - [ ] `created_at`、`finished_at`
  - [ ] `(document_id, version)` 唯一约束
- [ ] 建表 `ingestion_tasks`：
  - [ ] 现有 `tasks` 字段全部映射
  - [ ] `batch_id`、`document_id`、`version_id`
  - [ ] `status`、`stage`、`progress`
  - [ ] `total_pages`、`parsed_pages`、`total_chars`
  - [ ] `retry_count`、`max_retries`、`error_message`
  - [ ] `options`、`result`（JSONB）
  - [ ] `claimed_by`、`lease_expires_at`（多 Worker 抢占与超时恢复）
  - [ ] 索引：`(status, created_at)`、`batch_id`
- [ ] 建表 `upload_sessions`：
  - [ ] 现有字段全部映射
  - [ ] `expires_at` 索引
- [ ] 建表 `upload_parts`：
  - [ ] `(upload_id, part_number)` 主键
  - [ ] `size`、`sha256`、`updated_at`
- [ ] 建表 `outbox_events`：
  - [ ] `id`、`event_type`、`aggregate_id`
  - [ ] `payload` JSONB
  - [ ] `status`（pending / dispatching / dispatched / failed）
  - [ ] `attempts`、`available_at`、`last_error`
  - [ ] `created_at`、`dispatched_at`
  - [ ] 索引：`(status, available_at)`
- [ ] 提供 `scripts/init_database.py` 或 `alembic upgrade head` 文档。
- [ ] 验证 PostgreSQL 与 SQLite 的字段语义、时间格式、JSON 行为一致。

## 3. Outbox 事务与 Dispatcher

- [ ] 创建导入任务时，在同一个 PostgreSQL 事务中：
  - [ ] 写入 `ingestion_tasks`
  - [ ] 写入 `outbox_events`（`ingest.task.queued`）
  - [ ] 提交成功后才认为任务登记完成
- [ ] 实现 Outbox Dispatcher：
  - [ ] 后台线程或独立进程轮询 `pending` 事件
  - [ ] 原子认领：`pending -> dispatching`，带 lease 超时
  - [ ] 投递 Celery 任务到 Redis
  - [ ] 成功：`dispatched`
  - [ ] 失败：记录 `last_error`、`attempts + 1`、指数退避 `available_at`
- [ ] Dispatcher 重启后能重新处理超时的 `dispatching` 事件。
- [ ] 提供死信/人工重放接口或脚本。
- [ ] 增加 outbox 积压、失败数、最老事件年龄指标日志。

## 4. Celery + Redis

- [ ] 新增可选依赖：
  - [ ] `sqlalchemy>=2.0`
  - [ ] `psycopg[binary]>=3.1`
  - [ ] `alembic>=1.13`
  - [ ] `celery[redis]>=5.3`
  - [ ] `redis>=5`
- [ ] 新建 `backend/app/celery_app.py`：
  - [ ] `task_serializer=json`
  - [ ] `task_acks_late=True`
  - [ ] `task_reject_on_worker_lost=True`
  - [ ] `worker_prefetch_multiplier=1`
  - [ ] `task_routes`
- [ ] Celery 任务入口只接收 `task_id`：
  - [ ] `ingest.dispatch(task_id)`
  - [ ] 查询数据库获取任务、文件路径和选项
  - [ ] 复用现有 `IngestionWorker._process` 业务逻辑
- [ ] 任务开始时用 lease/`claimed_by` 防止重复执行。
- [ ] 任务完成、失败、重试都回写 PostgreSQL。
- [ ] Worker 崩溃后由 lease 超时和 `recover_tasks` 接管。
- [ ] 提供 Celery worker 启动命令文档。

## 5. 队列拆分

- [ ] `pdf_parse`：PDF 文字层提取
- [ ] `pdf_ocr`：扫描页 OCR
- [ ] `chunk`：清洗、切块、页码映射
- [ ] `embedding`：本地 Embedding
- [ ] `index`：Chroma 写入、校验、旧版本清理
- [ ] 每个队列独立 Worker 进程与并发配置。
- [ ] `embedding` 与 `index` 默认单进程，避免显存和 Chroma 并发问题。
- [ ] OCR 与普通解析队列隔离，避免 OCR 长时间阻塞其他文档。
- [ ] 队列积压日志：长度、最老任务年龄、失败率。
- [ ] 确认所有 Worker 挂载同一个 `storage/ingest` 和 `storage/chroma` 目录，路径一致。

## 6. API、SSE 与兼容性

- [ ] `/api/import`、`/api/uploads/*`、`/api/ingestion/*` 在两种后端下返回同一结构。
- [ ] SSE 进度仍通过 PostgreSQL 查询，不直接依赖 Celery Worker 内部状态。
- [ ] 任务重试接口在分布式模式下重新写 outbox event。
- [ ] 上传分片仍写本地文件系统；数据库只保存元数据。
- [ ] 分布式模式下 API 重启不影响已入队任务。
- [ ] 保留 `INGEST_BACKEND=sqlite` 回退开关。
- [ ] 更新 `/api/health` 或 `/api/config`，显示当前 ingest 后端、队列和数据库状态。

## 7. 测试

- [ ] 单元测试：`IngestStore` SQLite / PostgreSQL 契约测试。
- [ ] 事务测试：任务与 outbox 同事务提交、回滚。
- [ ] Dispatcher 测试：重复投递、失败退避、lease 超时恢复。
- [ ] Celery 测试：任务幂等、重复消息、Worker 崩溃。
- [ ] 端到端测试：上传 -> outbox -> Celery -> 解析/OCR -> 索引 -> 查询。
- [ ] 故障注入：
  - [ ] Redis 不可用
  - [ ] PostgreSQL 重启
  - [ ] Worker 中途被杀
  - [ ] Chroma 写入失败
  - [ ] 旧版本清理失败后再次运行
- [ ] 数据一致性校验：数据库 Chunk 数、温层行数、Chroma 活跃向量数。
- [ ] 旧索引迁移测试：旧 manifest / 旧温层表结构可平滑升级。
- [ ] 压测：300 页文本 PDF、300 页扫描 PDF、100 个 PDF 批量导入。

## 8. 部署

- [ ] 新增 `docker-compose.distributed.yml`：
  - [ ] `postgres:16`
  - [ ] `redis:7`
  - [ ] `api`
  - [ ] `outbox-dispatcher`
  - [ ] `pdf_parse` worker
  - [ ] `pdf_ocr` worker
  - [ ] `chunk` worker
  - [ ] `embedding` worker
  - [ ] `index` worker
- [ ] 所有容器挂载同一 `./storage` 和 `./rag_data`。
- [ ] PostgreSQL 使用持久化 volume、健康检查、备份脚本。
- [ ] Redis 开启持久化或明确接受任务消息可重放（outbox 兜底）。
- [ ] 环境变量与 secrets 文档化，不把密码写进镜像。
- [ ] Nginx 保持流式上传/SSE 配置，增加分布式部署说明。
- [ ] 提供单机模式与分布式模式切换说明。

## 9. 迁移、灰度与回滚

- [ ] 迁移前停止写入，备份 SQLite `ingest.db` 与 PostgreSQL 空库。
- [ ] 编写 `scripts/migrate_sqlite_to_postgres.py`：
  - [ ] 迁移 tasks / documents / upload_sessions
  - [ ] 已完成的 upload_sessions 可迁移，未完成的可丢弃并提示重传
  - [ ] 迁移后校验行数和哈希
- [ ] 灰度步骤：
  - [ ] 先只把 Celery/Outbox 接入新任务
  - [ ] 旧任务完成后切换读写
  - [ ] 观察 outbox 积压和任务失败率
  - [ ] 稳定后再关闭进程内 Worker
- [ ] 回滚步骤：
  - [ ] 切回 `INGEST_BACKEND=sqlite`
  - [ ] 停止 Celery/Dispatcher
  - [ ] 保留 PostgreSQL 数据用于排查
- [ ] 回滚时确保 API 仍能读取旧 SQLite 任务。

## 10. 验收标准

- [ ] 默认单机模式全部测试通过，部署方式不变。
- [ ] 分布式模式下 API 不再执行 PDF 解析、OCR、Embedding 和 Chroma 写入。
- [ ] PostgreSQL 任务与 outbox 在同一事务中提交，Redis 宕机不丢任务。
- [ ] Worker 被杀后任务可恢复，不重复产生同一版本向量。
- [ ] 300 页 PDF 可完成解析、OCR、切块、向量化和索引。
- [ ] 同名文件更新后旧版本向量被清理，检索不返回旧内容。
- [ ] 批量导入只触发一次索引更新。
- [ ] SSE 进度与数据库状态一致。
- [ ] 单机 / 分布式模式 API 响应兼容，前端无需改代码。

## 11. 环境变量草案

```text
INGEST_BACKEND=sqlite|postgres
INGEST_DATABASE_URL=postgresql+psycopg://rag:password@postgres:5432/rag
CELERY_BROKER_URL=redis://redis:6379/0
CELERY_RESULT_BACKEND=redis://redis:6379/1
CELERY_TASK_ALWAYS_EAGER=false
OUTBOX_POLL_INTERVAL_SECONDS=1.0
OUTBOX_LEASE_SECONDS=60
TASK_LEASE_SECONDS=900
PDF_PARSE_CONCURRENCY=2
OCR_CONCURRENCY=1
EMBEDDING_CONCURRENCY=1
INDEX_CONCURRENCY=1
```

## 12. 待确认问题

- [ ] 是否把 PostgreSQL 作为唯一事实来源，SQLite 只用于本地回退？
- [ ] 是否要求严格兼容 tus 协议，还是继续使用当前自定义分片接口？
- [ ] Redis 是否允许纯内存运行，还是必须开启 AOF/RDB 持久化？
- [ ] 旧版本文件（上传原件、逐页产物）保留几代？默认保留 1 代是否够用？
- [ ] 是否需要多租户 / 多知识库隔离，还是继续单知识库实例？
- [ ] Embedding 使用本地模型常驻 Worker，还是抽象成独立 Embedding Service？
