# 模型库

从左下角账号菜单选择“模型配置”，进入 `/models`。需要 `models:manage` 权限；默认授予内置组织管理员，其他角色可由管理员按需授权。配置和默认模型均属于当前组织。

页面按对话、嵌入、重排序分类显示卡片。右上角“添加模型”打开表单，卡片提供测试、编辑、设为默认、删除操作。每类最多一个默认模型，两种提供方式共用同一分类的默认配置；停用模型不能测试或设为默认。删除默认模型后该分类暂时没有默认模型，不自动猜选其他配置。

## 两种调用方式

| 提供方式 | Base URL 示例 | 对话 | 嵌入 | 重排序 |
| --- | --- | --- | --- | --- |
| Ollama | `http://localhost:11434` | `POST /api/chat` | `POST /api/embed` | 用 `/api/chat` 与 JSON 结构输出进行相关性评分 |
| API | `https://your-service.example/v1` | `POST /chat/completions` | `POST /embeddings` | `POST /rerank` |

Ollama 的 localhost 指运行后端的机器。跨主机部署需填写后端可访问的实际地址，模型应预先加载或下载。远程服务可填写可选的 API Key；本地免鉴权 Ollama 可留空。Ollama 原生接口依据 [对话文档](https://docs.ollama.com/api/chat) 和 [嵌入文档](https://docs.ollama.com/api/embed) 实现。

API 对话与嵌入采用兼容协议，并非所有厂商接口均可直接使用。重排序要求服务支持 `/rerank`，请求包含 model、query、documents、top_n，响应包含 results、index、relevance_score，参考 [服务商重排序协议](https://docs.siliconflow.cn/docs/api/rerank-post)。

Ollama 重排序是对话模型评分，需要支持对话和 JSON 输出的模型；它不假设存在 `/api/rerank`，也不等同于专用交叉编码器重排。表单和测试结果均明确显示该方式。专用重排服务通过 API 配置接入。

新配置和调用时都会规范化地址：支持服务根地址，亦兼容误填的完整 `/chat/completions`、`/embeddings`、`/rerank`、Ollama `/api` 或 `/api/chat` 等地址，避免重复拼接接口路径。历史配置默认保持原有 API 方式，不根据地址猜测提供方；需要时可编辑改为 Ollama。

## 参数和密钥

- Temperature 为 0–2，默认 0.3，仅对话模型使用；Ollama 相关性评分固定使用 0。
- 最大输出为 1–131072，默认 4096。API 对话传 `max_tokens`，Ollama 传 `options.num_predict`；实际可用上限受模型服务约束。
- Ollama 对话与相关性评分的 `options.num_ctx` 使用所选模型保存的 `context_window_tokens`，默认 32768。模型编辑表单保存后，下一次新调用使用新窗口，无需重启后端；`.env` 的 `OLLAMA_NUM_CTX` 不再覆盖或限制该值。上下文是输入与输出共享的窗口，与最大输出不同，填写容量应由模型与部署资源支持。独立嵌入接口保持原有协议。
- API Key 使用独立主密钥与 AES-256-GCM 加密；接口只返回 `has_api_key`。编辑时留空保留，填写新值替换，明确勾选才清除。
- 只允许 HTTP(S) 地址，拒绝内嵌账号密码、查询参数和片段；不跟随重定向、不使用环境代理。密钥在后端调用时解密并作为 Bearer Header 发送。

## 测试行为

点击卡片“测试”会发起一次实际模型调用，可能产生服务商费用。Ollama 对话测试发送“只回复 OK。”、设置 `think: false`，最大输出不超过配置值和 32 的较小者，避免将连通性检查变成长篇推理。普通 `chat` 适配函数仍保留模型默认思考行为。API 对话测试最大输出为配置值与 512 的较小者；嵌入测试发送一段短文本并展示向量维度；重排序测试使用两段固定文档并展示分数。模型测试不会写入知识库、Milvus 或会话。

页面的对话测试使用 `POST /api/v1/model-configs/{id}/test-stream`。后端通过异步 HTTPX 请求 Ollama NDJSON 或 API SSE 流，再转成浏览器 SSE；分阶段发送检查状态、正文增量、心跳、结果或错误，页面立即显示收到的正文与首段输出耗时。Ollama 会先尝试只读 `/api/tags`：检查可达成功不代表生成成功；不提供该检查接口的网关仍可直接尝试推理。测试关闭思考，使用当前模型保存的上下文窗口。该实现参考 [Ollama 流式协议](https://docs.ollama.com/api/streaming) 与 [HTTPX 异步流文档](https://www.python-httpx.org/async/#streaming-responses)。

只有有效正文与完成标记均到达才报告成功。部分正文后断流、无效分片、上游错误和超时都报告失败；API Key 可能跨分片出现时也会缓冲脱敏。SSE 建立后，上游错误通过 `error` 事件传递，HTTP 200 仅表示流已建立，不表示模型调用成功；完成审计保存真实结果和错误码。鉴权、权限、配置与重复测试冲突在建立流前仍返回普通 HTTP 错误。

对话测试可点击取消、关闭窗口或离开页面；浏览器中止请求后，后端取消异步任务、关闭上游连接并释放测试租约，不自动重试。Redis 租约限制同组织同配置的并行测试，新流式接口与兼容 JSON 测试接口共享该限制；失败、成功、取消都释放租约，并校验释放者身份。取消是关闭当前调用的连接，服务端何时实际停止计算由模型服务实现决定。嵌入/重排序仍使用兼容 JSON 接口；取消时浏览器停止等待，后端已有同步调用会在完成或超时后释放租约。

网络连接超时默认 5 秒（`MODEL_CONNECT_TIMEOUT_SECONDS`），响应读取等待默认 180 秒（`MODEL_REQUEST_TIMEOUT_SECONDS`，可配置 1–600 秒）。流式测试使用覆盖检查、连接、读取全过程的总预算，即使持续有空分片也不能无限延长；兼容 JSON 适配器在读取时检查总预算。响应均限制为 2 MiB。配置改变后需重启后端。开发代理等待为 660 秒，以覆盖允许的最大模型等待配置。界面从 API 获取等待上限并显示经过秒数；错误提示区分无法建立连接、未收到首段输出、已收到部分输出但未完成。上游鉴权失败、模型不存在、限流和无效响应均提供专门提示，不将服务商 401 当作当前用户登录失效。上游错误正文、API Key、响应正文不写入审计；日志记录配置 ID、用途、方式、耗时与成功/失败。

容器运行、模型列在 `ollama ps`、GPU 驻留与单次请求及时返回是不同的检查项。单个推理槽位会使并发请求排队；服务端日志中的 HTTP 总耗时可能明显大于实际 prompt/eval 耗时。判断超时时应结合请求日志、队列和加载耗时，测试时等待当前请求结束再重试。

Ollama 对话测试结果额外返回数值白名单 `diagnostics`，页面显示模型准备（含调度/加载）、输入处理、生成、服务内等待及其他，以及本次请求的上下文长度与输出 token 数。准备阶段取自 `load_duration`，其他阶段取自 `total_duration - load_duration - prompt_eval_duration - eval_duration` 并限制为非负值；后者包含服务内开销，不能视为精确队列时长或网络耗时。缺失指标不伪造为零，API 方式不猜测 Ollama 指标。审计记录保留这些数值，不记录模型回复或任意上游扩展字段。

比较延迟时，请固定模型、上下文长度、输出上限与思考设置。请求间的上下文变化可能触发重新加载。将首次调用与复用请求分开测量，结合服务端记录判断耗时来自调度、模型加载还是生成。
Ollama 默认上下文会随显存条件变化，详见 [上下文配置文档](https://docs.ollama.com/context-length)。以公开的 [v0.34.0 调度源码](https://github.com/ollama/ollama/blob/v0.34.0/server/sched.go)比较 runner 参数以决定重载；[对话源码](https://github.com/ollama/ollama/blob/v0.34.0/server/routes.go)在取得 runner 后记录准备阶段的结束时刻，因此此阶段可能包含调度等待。[Runner 的 Chat 实现](https://github.com/ollama/ollama/blob/v0.34.0/llm/llama_server.go)还会在实际推理前等待并发信号量，此等待不会出现在 prompt/eval 的计算耗时中。

若复用模型后等待时间仍然较长，请核查同一时段的并发请求、长输出任务和排队情况。仅凭耗时差值无法推算准确的排队时间。

非流式适配函数 `chat`、`embed`、`rerank` 位于 `backend/app/integrations/models.py`，供后续 Agent/RAG 复用。工作台会话现已接入 `chat_stream.py` 与 `services/chat_runs.py`，支持实际 SSE、多轮上下文、取消和持久化；会话使用完整配置的最大输出参数，Ollama 显式关闭思考。

模型测试专用流位于 `backend/app/integrations/model_stream.py`，生命周期、租约和完成审计位于 `backend/app/services/model_tests.py`。测试与业务会话使用独立的超时和租约范围，不向个人会话写测试记录。

排查共享服务超时时，请结合服务日志和并发槽位数判断模型状态，避免把其他请求的生成耗时当作测试请求的排队时长。

## 验证与迁移

记忆扩展迁移新增 `context_window_tokens`，模型编辑表单可设置上下文容量，默认 32768，范围 1024–1048576。实际会话根据该容量、最大输出和 1024 余量计算输入预算，与 Ollama 请求的 `num_ctx` 保持一致。普通对话、提示词增强、同步/流式模型测试、Agent、自动任务和记忆生成均使用各自选定模型的窗口；已在执行的请求保留原值，已排队任务继续遵守模型快照变更校验。API 方式使用该窗口做本地预算，不发送 Ollama 专用参数。测试结果的 `requested_context` 表示实际请求值，不代表已测得服务端驻留容量。预算使用标注为估算的 UTF-8 字节开销，详情见 [长短期记忆](conversation-memory.md)。后台摘要/候选与嵌入路由在记忆管理页的“处理模型”单独选择，不自动继承默认对话模型。pytest 前应停止开发 Worker，避免领取隔离测试任务；浏览器验收时重新启动全部开发服务。

数据库版本 `d42b02000001` 在已有配置表中增加 provider、temperature、max_tokens 及检查约束，保留原有组织 RLS 和默认模型部分唯一索引。按正常启动脚本或 `python -m alembic upgrade head` 执行，不单独重复执行完整 SQL。

在项目根目录使用 venv 运行：

```powershell
.\backend\venv\Scripts\python.exe -m pytest backend/tests -q
```

在 backend 目录运行真实 API 浏览器验收：

```powershell
.\venv\Scripts\python.exe -m tests.browser_model_library
```

该脚本创建隔离组织，通过临时本地 HTTP 模型服务完成六种组合的调用，结束后清理测试数据。不会调用用户的服务商，也不会修改真实组织的默认模型。

基础设施不可用时，可加 `--ui-only` 仅验收前端；此模式的结果明确标注 API 替身，不能代替真实 API、PostgreSQL RLS 和迁移检查。报告和截图位于忽略的 `artifacts/`。

已有真实模型可另用 `python -m tests.browser_live_model --config-id <配置UUID>` 验收：读取配置并在隔离组织创建副本，通过浏览器发起实际模型测试，验证等待提示、后端转发及真实服务响应，结束后删除测试组织。此命令会调用指定模型服务，真实模型结果与受控 HTTP 替身结果使用不同报告。

如需在升级后执行迁移，请先停止正在运行的应用，再在项目根目录执行以下命令。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/stop-dev.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/start-dev.ps1 -SkipInstall
.\backend\venv\Scripts\python.exe -m alembic -c backend/alembic.ini check
.\backend\venv\Scripts\python.exe -m pytest backend/tests -q
```
