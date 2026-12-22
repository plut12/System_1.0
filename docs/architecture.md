# 海工智能工作台：总体设计与首期实施方案

设计日期：2026-10-16；模型库、会话工具栏与 SSE 扩展日期：2026-10-17；长短期记忆实现日期：2026-10-18。目标是可运行、可扩展的系统底座，采用 Vue 3 + FastAPI。会话支持模型选择、消息附件、实际 SSE 问答和个人记忆；Agent 与 RAG 继续保留模块接口。

## 1. 技术决策

| 层次 | 选型 | 职责 |
| --- | --- | --- |
| 前端 | Vue 3、TypeScript、Vite、Pinia、Vue Router | 工作台、会话、文件与管理界面 |
| 组件 | Naive UI + 自定义 CSS + Lucide 图标 | 表格、表单、对话框及统一交互；工作台布局单独设计 |
| 后端 | FastAPI、Pydantic、SQLAlchemy 2、psycopg 3、Alembic | HTTP API、校验、权限、持久化及数据库迁移 |
| Python 环境 | 标准库 venv + pip | 虚拟环境位于 backend/venv，requirements 与 constraints 固定依赖版本 |
| 关系数据 | PostgreSQL 16 | 身份、授权、业务元数据、会话、审计和请求统计事实 |
| 缓存 | Redis 7.4 | 权限/记忆版本缓存、登录限流、运行租约与取消信号、记忆任务通知；持久状态在 PostgreSQL |
| 向量 | Milvus Standalone | 个人记忆语义索引与按组织/成员预过滤；知识库分块适配器待接业务解析 |
| 文件 | MinIO，S3 协议 | 私有对象存储，API 负责鉴权、上传和下载 |
| 部署 | Docker Compose + 本机开发服务；生产 Nginx | 独立项目名、持久卷与内部网络，避免占用其他项目服务 |

选 FastAPI 是基于异步模型调用、SSE 流式输出和类型化接口的需求。常规数据库与 MinIO SDK 使用同步调用，通过 FastAPI 的同步路由线程池执行；不把阻塞 SDK 直接放进 async 路由。流式输出使用异步 HTTPX，持久化通过线程池中的短事务完成，模型等待期间不占用数据库连接。参考 [FastAPI 并发文档](https://fastapi.tiangolo.com/async/) 与 [SSE 文档](https://fastapi.tiangolo.com/tutorial/server-sent-events/)。

采用模块化单体：一个 API 应用、按业务模块组织代码。现在不引入微服务、Kubernetes 或完整 Agent 编排框架。摘要、候选提取和记忆向量同步已使用独立 Python Worker、PostgreSQL 持久任务和 Redis Streams 唤醒；后续解析、OCR 与业务索引继续复用这一思路，不能依赖进程内 BackgroundTasks 保证任务不丢失。

## 2. 系统边界与数据流

```mermaid
flowchart LR
  B[Vue 3 浏览器] --> G[Vite 开发代理 / Nginx]
  G --> A[FastAPI /api/v1]
  A --> I[身份与 RBAC]
  A --> C[会话 / 文件 / 日志 / 统计]
  I --> P[(PostgreSQL)]
  C --> P
  I --> R[(Redis)]
  C --> S[(MinIO 私有桶)]
  A --> V[(Milvus)]
  V --> E[(etcd)]
  V --> S
  A --> M[上下文与个人记忆]
  M --> P
  M --> R
  M --> V
  MW[独立记忆 Worker] --> P
  MW --> R
  MW --> V
  A -. 后续编排 .-> W[Agent / RAG]
```

浏览器只访问 API，不持有数据库、Redis、Milvus 或 MinIO 密钥。PostgreSQL 是权限、资源归属和业务状态的唯一事实来源；Milvus 中的 org_id、kb_id 等标量字段用于预过滤，不能代替最终授权。

开发环境可以共用一个 MinIO 实例，但应用文件桶与 Milvus 内部桶分开。应用使用受限服务账号；Milvus 的桶与凭证配置独立。首期本机 Compose 使用固定版本的单机基础设施，生产要单独规划可用性、备份和容量。

## 3. 首期功能及验收范围

| 模块 | 首期行为 | 后续扩展 |
| --- | --- | --- |
| 身份 | 登录、刷新令牌轮换、退出、当前用户、会话撤销 | OIDC/SSO、MFA |
| 账号设置 | 左下角账号菜单、当前密码验证、自助改密及全部会话撤销 | 更多个人偏好 |
| 模型库 | 三分类卡片页；Ollama/API；生成参数；默认模型；加密 API Key；流式测试与取消；权限与审计 | 更多协议、费用与容量管理 |
| 授权 | 组织、成员、多个角色、权限码、服务端资源校验 | 部门、知识库 ACL、更多组织 |
| 工作台 | 日期分组与更新时间、个人会话、输入框内工具栏、模型选择、SSE 增量回答 | 引用面板、更多工作能力 |
| 会话 | 多轮问答、停止/重生成、Markdown/复制/导出、状态与耗时持久化；附件上传/关联/下载 | 附件解析、工具调用、分支与引用 |
| 记忆 | 模型预算、完整轮次、增量摘要；私有确认条目、候选/来源/编辑/忘记、向量召回、独立持久任务 | 精确 tokenizer、质量评估、项目共享授权与定期对账 |
| Agent / Skill | 数据库定义/版本/显示开关、管理员管理；文稿流程、持久检查点、私有SSE、DOCX/PDF | 更多执行器、历史版本发布、RAG和通用工具编排 |
| 文件 | 私有上传、元数据、权限下载、软删除 | OCR、解析、版本、知识库导入 |
| 日志 | 登录记录、关键操作审计、API 请求记录 | 告警、外部日志检索、归档 |
| 统计 | 实际用户/会话/文件数、存储量、请求趋势、5xx 错误率 | Token、模型费用、检索与任务指标 |
| Agent / RAG | 页面说明、模块边界、向量存储适配器、依赖健康状态 | 真正的执行与检索流程 |

选择启用的模型后，纯文本通过 SSE 问答。未选模型或带附件时，输入区明确提供“保存到会话”；附件尚未解析，服务端禁止将其当作模型输入。知识库不把“文件已上传”显示成“已完成索引”。对话协议与生命周期见 [SSE 对话说明](chat-streaming.md)。

## 4. 界面设计

借鉴豆包的会话型工作台交互：轻量侧栏、清晰的历史会话、留白集中的主工作区、稳定的输入区。2026-10-17 按用户提供的参考图 3 将“＋”、知识库和附件放在输入框内部左下方，模型选择和保存按钮放在右下方，沿用工作台的浅色主题。

视觉方案：雾白背景 #F7F8FA、纯白内容 #FFFFFF、深灰文字 #20252E、灰蓝次级文字 #737E8E、海蓝强调 #2563EB、边框 #E7EAF0。采用系统中文无衬线字体；基础字号 14px，正文 15px，主标题 30px。侧栏 248px，顶部 64px，会话内容最大 880px；管理页面采用内容宽度更大的表格布局。圆角按层级使用 8/12/20px。

```text
┌──────────────┬────────────────────────────────────────┐
│ 海工工作台   │ 工作台 / 当前页面                 账户 │
│ ＋ 新建会话  ├────────────────────────────────────────┤
│ 工作台       │                                        │
│ 我的文件     │         今天，从哪项工作开始？         │
│ 知识库       │    [资料整理] [文档分析] [项目问答]     │
│ 智能体       │                                        │
│ 最近会话     │          会话内容 / 功能页面            │
│ …            │                                        │
│ 管理与统计   │       ┌────────────────────────┐       │
│ …            │       │ 输入内容，保存到会话    │       │
│ 个人账户     │       └────────────────────────┘       │
└──────────────┴────────────────────────────────────────┘
```

手机侧栏收起为抽屉；表格允许横向滚动；全部图标按钮具有可访问名称、键盘焦点和空态指引。系统首页围绕资料与会话组织内容，不用无数据的指标大屏占据工作区。

## 5. PostgreSQL 数据设计

实际首期表结构以 Alembic 迁移和 `docs/database.sql` 为准。UUID 为业务标识；时间使用 timestamptz，API 返回 UTC，前端与日统计按 Asia/Shanghai 显示；结构化状态采用 CHECK，JSONB 只用于扩展属性与审计差异，不承载关系与权限。

| 表 | 核心字段与约束 | 用途 |
| --- | --- | --- |
| organizations | id、slug UNIQUE、name | 组织，首期初始化一个组织 |
| users | id、username 归一化唯一、password_hash、display_name、is_active、auth_version | 全局账号；只保存 Argon2id 密码哈希；凭据版本用于撤销会话 |
| memberships | org_id、user_id UNIQUE、status、authz_version | 组织成员及权限缓存版本 |
| roles | org_id、code UNIQUE、name、is_builtin | 组织内角色 |
| permissions | code 主键、name、module | 全局权限目录 |
| role_permissions | org_id、role_id、permission_code | 角色权限关联 |
| membership_roles | org_id、membership_id、role_id | 成员的多个角色 |
| auth_sessions | user_id、org_id、expires_at、revoked_at、user_auth_version | 服务端可撤销登录会话，须与账号当前凭据版本一致 |
| refresh_tokens | session_id、token_hash UNIQUE、consumed_at、expires_at | 刷新令牌轮换与复用检测 |
| model_configs | org_id、name UNIQUE/组织、model_type、provider、base_url、model_name、temperature、max_tokens、api_key_encrypted、is_enabled、is_default | chat/embedding/rerank；ollama/api；每个组织及用途的默认配置唯一 |
| files | org_id、owner_id、bucket、object_key UNIQUE、size_bytes、sha256、status | 文件元数据与存储生命周期 |
| conversations | org_id、owner_id、title、model_config_id 可空、archived_at、updated_at | 个人会话及模型选择 |
| messages | org_id、conversation_id、role、content、created_at、status、reply_to_id、client_request_id、run_details | 用户输入与助手回答；状态、重生成关联、幂等键与模型/耗时快照 |
| message_attachments | org_id、message_id、file_id 组合主键、position；组织组合外键与 RLS | 保存消息与资料附件的关联及顺序 |
| audit_logs | org_id、actor_id、action、resource_type、resource_id、details、request_id | 关键业务审计 |
| login_logs | org_id 可空、username、success、reason、ip、created_at | 登录安全与排障 |
| request_logs | org_id 可空、actor_id、method、route、status_code、duration_ms、request_id | API 统计事实与接口排障 |
| memory_preferences | org_id、owner_id 联合主键、read_enabled、collect_enabled、memory_epoch、revision | 默认关闭的个人读取/候选开关、缓存版本 |
| conversation_memory_states | org_id、conversation_id 联合主键、owner_id、summary_text、覆盖游标、version、epoch、reset_at | 增量摘要及上下文重置、本会话长期记忆开关 |
| memory_items | org_id、owner_id、category、content、status、content_version、memory_epoch、fingerprint、expires_at | 私有条目，候选确认、去重、忘记与有效期 |
| memory_sources | org_id、owner_id、memory_id、conversation_id、message_id、source_digest | 来源组合外键、同成员/同会话约束 |
| memory_jobs | org_id、owner_id、kind、target_id、target_version、memory_epoch、status、attempts、lease_until | 持久任务、幂等键、租约重领；不复制正文 |

组织内关联采用含 org_id 的组合外键，防止跨组织分配角色或关联会话。外键列与典型列表查询建立必要索引：文件 owner/时间、会话 owner/更新时间、消息 conversation/时间与 reply_to_id、审计和请求日志 org/时间。消息中的非空 client_request_id 按组织与会话部分唯一，防止重复生成。列表默认 20（会话 30、消息 50），最大 100，初期页码分页；消息和大规模日志后续迁移游标分页。

组织业务表启用并 FORCE RLS。每个业务事务中用参数化 `set_config('app.org_id', ..., true)` 设置组织上下文；连接池复用时上下文随事务结束，不使用跨请求 SET。应用使用非所有者、NOSUPERUSER、NOBYPASSRLS 的数据库角色；DDL 由单独迁移角色执行。认证目录与匿名日志具有专门的访问路径，API 仍需显式限制范围。RLS 负责组织隔离，资源所有者策略由业务服务强制校验，不把组织管理员自动等同于可阅读个人会话的管理员。参见 [PostgreSQL RLS](https://www.postgresql.org/docs/current/ddl-rowsecurity.html)。

```mermaid
erDiagram
  organizations ||--o{ memberships : includes
  users ||--o{ memberships : joins
  organizations ||--o{ roles : owns
  memberships ||--o{ membership_roles : assigned
  roles ||--o{ membership_roles : grants
  roles ||--o{ role_permissions : contains
  permissions ||--o{ role_permissions : maps
  users ||--o{ auth_sessions : authenticates
  auth_sessions ||--o{ refresh_tokens : rotates
  memberships ||--o{ files : owns
  memberships ||--o{ conversations : owns
  conversations ||--o{ messages : contains
```

## 6. 权限与认证

当前共30张业务表、11个不可变迁移，版本为 `d08b08000001`。五张记忆表及五张 Agent 运行表强制事务内 app.member_id；agents/skills/agent_skills 按组织共享、仅有效内置管理员写入。Agent 可绑定个人会话，运行冻结定义和 Skill 指令快照。记忆/Agent 独立调度账号只读取任务元数据。全部字段见 [表结构](database-schema.md)，定义与显示开关见 [管理设计](agent-skill-management.md)，文稿生命周期见 [Agent 设计](manuscript-agent-design.md)，发现与召唤见 [会话设计](agent-conversation-design.md)。

内置组织管理员、普通成员、审计员。权限码使用 `资源:动作`，例如 `users:manage`、`roles:manage`、`files:read`、`files:read_all`、`files:write`、`chat:use`、`logs:read`、`stats:read`、`system:read`。普通成员只能操作自己的文件和会话；拥有 files:read_all 才可读取组织其他成员的文件。个人会话始终归所属成员，管理员不提供全员会话窥视接口。前端菜单与按钮跟随权限，后端独立检查每次请求。

Access JWT 有效期 15 分钟，只在浏览器内存保存；Refresh Token 是高熵随机值，有效期 7 天，仅保存在 HttpOnly、SameSite=Lax Cookie 中，生产必须 Secure + TLS。刷新端点验证 Origin，轮换使用行锁，每个旧 Token 只可消费一次；旧 Token 再次出现会撤销整个会话。数据库只保存刷新 Token 的 SHA-256 摘要。客户端通过单飞刷新避免并发轮换。

JWT 只承载 sub、sid、org、iat、exp、iss、aud，不放权限列表。每次请求验证账号、成员、会话状态，退出或禁用立即生效。权限缓存键包含 membership.authz_version；修改角色权限时提升受影响成员版本，避免旧缓存继续授权。内置角色不允许编辑，防止锁死管理入口；自定义角色可调整。

2026-10-24 权限管理补齐：成员和角色写入统一组织事务协调与锁后身份复核；角色 `revision`、成员 `authz_version` 防止旧表单覆盖；组织内显示名使用成员别名，不修改全局账号资料。停用撤销本组织已有会话；`execution_epoch` 保留撤权事件，旧 Ask/Agent/Plan 不因快速恢复授权而继续。Ask 使用独立监测任务，SSE 消费背压不暂停撤权检查；后台过期 running 租约需显式复核恢复。管理 API、跨标签刷新和验收见 [权限实现方案](permission-management-implementation.md) 及 [验证记录](permission-management-verification.md)。

首期只提供受管理员控制的账号创建，不开放公开注册或默认公共账号。管理员密码通过本机初始化脚本生成并写入被忽略的 `.env`；测试账号只在测试时创建。

左下角账号菜单提供模型配置、修改密码和退出。模型配置要求 `models:manage`，迁移会为现有内置管理员补充该权限并提升权限缓存版本。配置行启用 FORCE RLS，服务地址不能包含账号密码、查询参数或片段；编辑空密钥保留原值，显式清除才删除。API 只返回 has_api_key，不返回明文或密文。

模型配置入口指向 `/models` 页面：按分类切换卡片，使用独立添加/编辑弹窗。`POST /model-configs/{id}/default` 在组织锁与部分唯一索引保护下切换同类默认模型；`POST /model-configs/{id}/test` 发起固定样例的真实推理。网络调用前提交只读事务，避免在模型加载期间持有数据库连接或配置锁；调用完成后用短事务记录结果，失败也保留审计。测试只回传短回答、向量维度或排序分数，不回传向量全文、密钥或上游错误正文。Ollama 原生对话/嵌入与 API 协议说明见 [模型库文档](model-library.md)。

模型密钥使用独立 `MODEL_ENCRYPTION_KEY` 与 AES-256-GCM 加密，每次生成随机 12 字节 nonce，以组织 ID 和配置 ID 作为附加认证数据。加密配置缺失时拒绝保存密钥，不回退明文；密钥不进入日志、审计、前端持久化或响应。[PyCryptodome AEAD 文档](https://www.pycryptodome.org/src/cipher/modern)。

自助改密通过行锁重读并验证当前密码，写入 Argon2id 哈希、递增 users.auth_version，并在同一事务内撤销该用户全部会话、记录不含密码的审计。Access/Refresh 路径都校验会话凭据版本，防止改密时并发创建的旧凭据会话继续使用。成功后清理刷新 Cookie，前端清空登录状态并返回登录页。

## 7. 四类存储的责任

**Redis：** `hg:v1:perms:{member}:{version}` 缓存 60 秒；`hg:v1:login:{ip}:{username_hash}` 限流窗口 5 分钟；不可用时权限回源数据库，限流回源登录日志计数。`hg:v1:chat-run:{org}:{conversation}` 为带所有权校验的运行租约，`hg:v1:chat-cancel:{org}:{run}` 为取消信号；Redis 不可用时新生成返回 503，持久消息仍可查询。Redis 不作为权限、会话撤销或日志的唯一事实来源。

**MinIO：** `haigong-files` 私有桶，key 为 `org_id/file_id/随机名`，原始名称只在数据库记录。首期通过 API 流式上传/下载，上传限额 20 MiB；采用分块读取、类型白名单、不信任用户文件名和 Content-Type；文件一律附件下载，不内联执行 HTML/SVG。上传先记 pending，成功后 ready；失败标记 failed；删除先标记 deleting，删除对象成功后 deleted，失败保留状态供重试。生产后续增加持久化清理任务及恶意文件检测。

**Milvus：** 每个 Embedding profile 一个 Collection，避免不同模型或维度混入。字段为 chunk_id 主键、org_id、kb_id、document_id、document_version、embedding。检索由 API 从 PostgreSQL 得到授权的知识库 ID，再生成受控过滤条件；命中 chunk 再从 PostgreSQL 获取当前有效文本并复核权限。禁止直接信任前端传入的 filter 字符串。替换模型采用新 Collection 全量重建、验证后切换别名。[Milvus 过滤检索文档](https://milvus.io/docs/filtered-search.md)。

**一致性：** PostgreSQL、MinIO、Milvus 不能使用同一个数据库事务。首期文件使用显式状态与失败补偿；RAG 阶段必须增加 transactional outbox、幂等任务、指数退避、死信与对账，不能在一段 HTTP 代码中假设跨存储写入原子成功。

## 8. 日志与统计

业务审计与业务改动在同一个 PostgreSQL 事务内写入，失败一起回滚。审计不接受普通用户修改或删除。登录失败独立记录，未知账号与密码错误向客户端返回相同提示。请求日志在中间件中记录 request_id、路由模板、方法、状态、耗时、组织与操作者，不记录认证头、Cookie、请求正文、文件内容或模型密钥。

运行日志输出结构化 JSON 到 stdout；API 请求日志写失败时输出服务日志，不覆盖已完成业务响应。首期统计直接基于已落库事实，时间窗口为上海时区最近七天。5xx 错误率 = 5xx 请求数 / 请求总数，401/403 单独在请求日志可查看。容量显示 ready 文件的逻辑字节数，不冒充磁盘实际占用。没有模型调用时 Token/费用指标标注尚未接入。

建议留存：请求日志 30 天、登录日志 90 天、审计 180 天，后续按实际要求调整；生产交付前需要加入定时清理和备份恢复演练。首期不声称已完成自动归档。

## 9. API 与工程结构

API 前缀 `/api/v1`；身份 `/auth/*`，会话 `/conversations/*`，文件 `/files/*`，管理 `/admin/users`、`/admin/roles`，日志 `/logs/{kind}`，统计 `/stats/overview`，基础设施 `/system/health`。接口目录、请求参数和认证方式由 FastAPI 生成 OpenAPI，开发访问 `/docs`；资源返回字段按各模块的列表与详情约定组织。

成功按资源返回 JSON，列表统一 `{items,total,page,page_size}`；错误统一 `{error:{code,message,request_id}}`。400/422 为输入错误，401 认证失效，403 无权限，404 不存在或不属于当前资源范围，409 冲突，413 超限，501 预留能力未接入，503 依赖不可用。

```text
backend/
  app/{core,models,schemas,services,api,integrations}
  alembic/versions/        # 版本化数据库迁移
  tests/                  # 真实 PostgreSQL + Redis + MinIO 集成检查
frontend/
  src/{api,stores,router,components,views,styles}
infra/                    # Compose / Nginx / 数据库应用角色
scripts/                  # 初始化、启动与验收
docs/                     # 设计、SQL 与验收记录
```

`/health/live` 仅检查进程；`/health/ready` 检查 PostgreSQL。Redis 降级可继续使用常规查询，新的模型运行需恢复 Redis；MinIO 不可用时文件接口 503；Milvus 故障时个人记忆回退到确认偏好和实体匹配，不阻断登录与短期会话，管理页显示依赖降级。

## 10. 迭代路线与扩展契约

1. **本期底座：** 数据库迁移、身份/角色、文件、会话、日志、统计、基础设施适配器及 Vue 页面。
2. **模型网关：** 已有 model_configs、Ollama/API 适配函数和会话 SSE。POST 创建运行，fetch 读取 started/status/delta/heartbeat/completed/failed/cancelled；终态、部分回答和耗时保存在 messages。后续为脱离 HTTP 的长任务增加独立 model_runs、恢复与调度；扩展 citation/tool_started/tool_finished 事件。生产加密主密钥通过外部 Secret 注入，API 不回传服务密钥。
   长短期记忆已实现模型预算、完整轮次与增量摘要、个人记忆管理、Milvus 召回和待确认候选。实际预算采用保守估算；后台模型需要显式选择，长期读取/提取默认关闭。数据结构、Worker、权限、接口与验收见 [长短期记忆实现](conversation-memory.md)；原始设计保留在 [方案](conversation-memory-plan.md)。
3. **RAG：** knowledge_bases、kb_members、documents、document_versions、chunks、index_jobs、retrieval_logs、message_citations；文件解析 → 清洗 → 分块 → Embedding → Milvus → 索引可见。分块文本与版本在 PostgreSQL，原文/中间文件在 MinIO，向量在 Milvus。先用简单检索建立可评测基线，再增加混合检索和 rerank。
4. **Skill / Agent：** 已有 agents/skills/agent_skills 定义管理、管理员显示/启用开关及运行快照，文稿三阶段实际使用关联 Skill 指令。运行事实保存在 agent_runs/jobs/steps/events/artifacts。后续扩展历史版本发布、其他代码执行器、通用工具编排与授权；不执行任意数据库脚本。
5. **生产增强：** 独立任务队列与 outbox、文件配额、Prometheus/OpenTelemetry、数据库备份/PITR、可恢复向量重建、SSO/MFA、并发容量测试。

外部存储访问集中于 `integrations/storage.py`、`integrations/vector.py`。`modules/contracts.py` 保留原始通用协议；RAG与通用工具仍预留，Agent/Skill 定义及文稿执行已落地。路由和开发位置见 [扩展说明](extensions.md) 与 [代码结构](../tree.md)，定义管理见 [管理设计](agent-skill-management.md)。

## 11. 部署与已知限制

本机开发端口：前端 15173，API 18000，PostgreSQL 15432，Redis 16379，MinIO 19000/19001，Milvus 19531；绑定 127.0.0.1，避免占用现有 5432/6379/9000/19530。数据库、缓存与对象存储均独立持久卷，绝不复用或清空本机其他项目的数据。

MinIO 官方仓库截至本设计日期已归档，社区版为源码分发。本机使用已验证可用的 2025-09-07 镜像摘要保证可复现；它是开发基线，不代表最新安全版本。上线前需选定维护来源、源码构建与更新策略，保留 S3 适配器降低替换成本。[MinIO 官方仓库](https://github.com/minio/minio)。Milvus 本机基线与已缓存 2.5.6 版本匹配，升级应整体校验 etcd、存储配置和 PyMilvus 兼容性，不直接替换 latest。

当前仍属开发框架：未实现 RAG、通用工具 Agent、模型计费、自动日志归档、分布式高可用、文件扫描和大文件分片。内置文稿 Agent 已可运行；生产不能直接使用开发环境的 Cookie、代理、端口与数据库初始化配置。
