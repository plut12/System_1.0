# 海工 CSV 沙箱双节点 Docker Compose 上线手册

2026-12-12 · 适用发布版本 `20261212-sandbox-v2` · Linux x86_64 · 既有海工业务系统升级

当前交付的是可离线装载的镜像、构建材料及验收命令。只有显式选择的单文件 CSV 统计会进入沙箱。首批仅允许个人附件、服务器下载，逐任务批准。项目、设备、任意脚本和用户代码均未开放。两节点不共享工作目录、Docker Engine 或数据库连接。

| 主机 | 常驻服务 | 对外入口 | 必须预置 |
|---|---|---|---|
| 业务节点 | web、api、agent-worker、memory-worker、rag-worker、evaluation-worker | Web 绑定回环 18080，接既有 HTTPS 网关 | 既有 PostgreSQL 角色与备份、Redis、MinIO、Milvus、模型配置、业务端证书、业务服务环境文件 |
| 独立执行节点 | 单个 runner，按尝试启动准备与计算容器 | 私网 IPv4 的 TCP 18185，仅允许业务节点访问 | 专用 Docker Engine，本机 Unix socket，持久加密存储，固定计算镜像，服务端及健康探针证书 |

Agent Worker 使用 `--queue all`，包含 Task Worker 和后台收尾循环。业务节点提交授权清单与原件，Runner 用专属卷交接输入，计算时只读挂载。结果经 mTLS 回传，Worker 核对清单、摘要、授权与租约后发布到 MinIO 和业务表，再向原账本确认。Runner 不持有业务库、MinIO 或模型凭据。只读挂载 socket 仍能控制宿主 Docker，参见 [Docker 守护进程安全说明](https://docs.docker.com/engine/security/)。执行节点专用，禁止混跑业务服务或第三方负载。

## 1. 变更窗口与发布物

- 生产变更前确认两台主机、维护窗口、旧版本、试点组织和角色，以及迁移、Docker 控制权限、网络放行、服务切换、合成测试与定向清理的批准范围。以下命令供获批的运维人员在**对应节点**执行。使用 Docker Compose v2.30 以上或兼容新版本、Python 3.10 以上和 Bash。使用本机 Docker 上下文，核实 Engine 身份。启动命令均显式指定配置文件。
- 停止旧版新建和重试，等待在途任务、设备投递、未决 ACK 与对象写入结清。记录旧镜像、配置、迁移版本、账本 UUID 和 Docker daemon 身份。备份业务数据库、对象存储版本与 Runner 私有状态，先在还原副本演练。已有账本沿用原节点、原目录和 Docker Engine。未绑定节点的活动账本必须先由旧服务核实并收尾。遇到账本缺失或历史结果不确定就停止切换。
- 项目延续现有业务基础设施。PostgreSQL 须已有平台应用和调度器角色。初次安装完整平台还需要独立的账号与组织初始化。升级时不要重跑 `bootstrap` 或开发启动器。每个节点仅接收自己的两个压缩包和对应校验文件。在空的版本目录核对来自可信交付渠道的 SHA-256，校验文件本身应单独验证来源。
- 若镜像标签已有不同内容，先保留旧版本并核查冲突，禁止直接覆盖。离线包的标签为 `haigong-{runner,compute,business,web}:20261212-sandbox-v2`。业务依赖和 Runner 依赖另随构建材料交付，未包含任何生产配置值。

## 2. 执行节点先上线

```bash
sha256sum --check runner.SHA256SUMS
tar -xzf haigong-runner.tar.gz
docker image load --input runner-images.tar.gz
cd runner
sha256sum --check --quiet SHA256SUMS
docker image inspect --format '{{.Id}}' haigong-runner:20261212-sandbox-v2
docker image inspect --format '{{.Id}}' haigong-compute:20261212-sandbox-v2
stat -Lc '%g' /var/run/docker.sock
```

按 `compose.env.example` 在主机外置目录准备 `/etc/haigong-sandbox/compose.env`。上面两条镜像查询输出依次填写 `RUNNER_SERVICE_IMAGE`、`SANDBOX_RUNNER_IMAGE`。两者必须不同，计算镜像取该节点实际查询的本地 ID。指定可达的私网地址、受控的非零 Docker socket 组号和证书 SAN 中的健康探针主机名。核对 Docker 的 Linux 容器、默认 seccomp、CPU/内存与交换/PID 限制，并校准业务库、业务服务、Runner 时钟。

| 执行节点路径 | 内容和权限 |
|---|---|
| `/var/lib/haigong-sandbox` | 预建独占持久目录，UID/GID 65532，0700，加密落盘并保留 SQLite、锁与恢复文件。不可使用临时或 overlay 文件系统 |
| `/etc/haigong-sandbox` | 由机密管理系统提供 `runner.token`、`server.key`、`health-client.key`，私密文件归 UID 65532，0400 或 0600。另提供 `server.pem`、`client-ca.pem`、`health-client.pem`、`server-ca.pem` |
| Docker 数据目录 | 同样承载临时输入卷，使用加密存储并监测剩余空间。状态目录的水位检查不能覆盖独立的 Docker 数据盘 |

服务端证书含服务地址 SAN 和 serverAuth，健康及业务客户端分别签发 clientAuth，服务端只信任受控客户 CA。两端 token 文件内容一致，由机密管理系统随机生成，建议至少 32 随机字节编码为单行可见 ASCII，禁止内联令牌。UID 映射环境按容器内实际 UID 验证。Compose 的 [bind 挂载](https://docs.docker.com/engine/storage/bind-mounts/) 要求所有源路径已在 Docker 宿主存在。

```bash
R=/etc/haigong-sandbox/compose.env
python3 check_compose.py --node runner --env-file "$R"
docker compose --env-file "$R" -f compose.yaml up -d --no-build --pull never --wait --wait-timeout 150
docker compose --env-file "$R" -f compose.yaml exec -T runner python -I -B ledger_id.py
```

任一命令非零就停止。首次记录本机账本 UUID，升级时必须与既有记录一致。不要因连接失败将新账本自动登记为旧账本。健康检查用独立客户端通过容器回环 mTLS 访问 `/health`。任务容量不足在 `/ready` 返回 503，避免因满载反复重启。

## 3. 业务节点升级

```bash
sha256sum --check business.SHA256SUMS
tar -xzf haigong-business.tar.gz
docker image load --input business-images.tar.gz
cd business
sha256sum --check --quiet SHA256SUMS
```

将下列模板交给部署配置系统，真实文件放到 `/etc/haigong/business`，限制宿主读取权限。Compose 文件按 raw 格式加载业务变量，每行直接写一个键值，值无需额外 shell 引号。不得在命令行传入凭据，不要将 [Compose 渲染输出](https://docs.docker.com/reference/cli/docker/compose/config/) 写到终端、工单或日志。检查器只输出固定错误码。

| 文件 | 需要核对 |
|---|---|
| `compose.env` | 按同名 example 配置本地镜像标签、前端端口和两个外置目录。不要把业务密钥放入此文件 |
| `runtime.env` | 按模板接入已有服务，使用容器可达的地址，保留原 JWT、模型加密和存储配置。ALLOWED_ORIGINS 为真实 HTTPS 站点的 JSON 数组。使用非管理员应用账号 |
| `dispatcher.env`、`memory.env`、可选 `rag.env` | 延续平台调度账号。RAG 单独配置时使用 RAG_WORKER_DATABASE_URL。应用、调度器和维护连接必须指向同一主库 |
| `maintenance.env` | 迁移连接仅提供给 migrate 与 preflight。维护账号需要查看全局计数和角色权限，检查使用只读事务，无法确认则失败 |
| `sandbox.env` | 来源为 `business.env.example`。设置私网 HTTPS 地址及 18185 端口，固定执行端计算镜像 ID 和账本 UUID。首次要求 SANDBOX_ACCEPT_NEW、SANDBOX_ALLOW_PROJECTS、SANDBOX_ALLOW_DEVICES 均为 false |
| `/etc/haigong/runner-client/` | 仅放 `server-ca.pem`、`client.pem`、`client.key`、`runner.token`。容器内 UID 10001 可遍历目录和读取文件，私钥与令牌属该 UID，0400 或 0600。API、Agent Worker 和预检只读挂载，其他业务角色不挂载 |
| `/var/lib/haigong-lark` | 在业务宿主机预置专用持久化目录，容器内属主及组为 `10001:10001`，权限 `0700`。使用加密存储和受限备份。仅 API 和 Agent Worker 可读写。Compose 不会创建缺失的宿主目录 |
| 可选 `feishu.env` | 仅在 `compose.env` 指定 `HAIGONG_FEISHU_MODE=oauth` 时使用。由机密管理系统提供 `HAIGONG_FEISHU_CLIENT_ID`、`HAIGONG_FEISHU_CLIENT_SECRET` 和 `HAIGONG_FEISHU_REDIRECT_URI`。HTTPS 回调路径为 `/integrations/callback` |

飞书连接器默认使用 `HAIGONG_FEISHU_MODE=cli`。保留原个人应用流程时可设为 `personal`。这两种模式均应省略 `feishu.env`。不要把飞书配置写入所有服务共用的 `runtime.env`。模式选择仅影响连接方式，管理员开放范围和成员授权仍需单独操作。预检检查两项服务的模式、凭据范围、挂载路径和容器身份。另在宿主机核对目录属主、权限及 UID 映射，避免将授权目录放在 Runner 客户端目录或构建上下文中。

在业务节点使用下列命令。先在还原副本执行。确认备份可恢复、已停旧任务消费且处于授权窗口后，才执行生产库迁移。每条命令必须成功才能继续。维护服务通过 [Compose profiles](https://docs.docker.com/compose/how-tos/profiles/) 显式启动，日常启动不执行升级和合成任务。

```bash
B=/etc/haigong/business/compose.env
python3 check_compose.py --node business --env-file "$B" --initial
business_compose() { docker compose --env-file "$B" -f compose.yaml "$@"; }
business_compose --profile maintenance run --rm -T --no-deps migrate current
business_compose --profile maintenance run --rm -T --no-deps migrate upgrade head
business_compose --profile maintenance run --rm -T --no-deps preflight check
```

当前迁移头为 `u41c10000012`。从 `u41c10000009` 升级依次增加持久收尾表与撤权触发器、设备投递能力、缺失的权限目录项。迁移不向角色赋权。检查器核对实际主库、版本、权限条目、列权限、强制 RLS、撤权触发器及函数、回填、旧版待办和未决结果，再用 Worker 的连接验证协议、生产标志、账本、隔离配置、镜像和数据库时钟。可单独运行 `preflight database` 或 `preflight runner`。后者仍需业务库时间。

## 4. 验收与放量

只有明确批准合成测试及其临时资源回收后才运行探针。一次 probe 使用独立 UUID、合成 CSV、真实任务容器、结果验证、ACK 和清理，不读取租户材料，不触发正式文件发布。以下命令分别验证普通输入、并发隔离、10 MiB 且 10 万行输入。

```bash
business_compose --profile maintenance run --rm -T --no-deps preflight probe
business_compose --profile maintenance run --rm -T --no-deps preflight probe --jobs 4 --concurrency 2
business_compose --profile maintenance run --rm -T --no-deps preflight probe --boundary
business_compose up -d --no-build --pull never --wait --wait-timeout 180
business_compose ps
curl --fail --silent --show-error http://127.0.0.1:18080/health/ready
```

- 要求三次探针均返回 `ok=true`，通过数等于提交数，全部 `cleanup.confirmed`，无未确认项。每次明确验证结果值、SHA-256、身份、隔离配置及 ACK 后不可再次取回。探针不证明业务文件权限和 MinIO 发布成功。
- 外层 HTTPS 网关转发到业务主机回环端口。保留外部 Host，覆盖 X-Real-IP，禁用 SSE 缓冲，上游超时至少 660 秒，上传限额需容纳 multipart 封装。确认生产登录、任务事件、下载及旧文件可用。访问 /health/ready 成功只说明 API 可以查询数据库，另查 Worker 心跳和预检。
- 通过以上检查后，在获准的测试组织单独完成端到端验收。显式选择个人附件，仅服务器下载。检验无角色权限、拒绝、取消、撤权、跨成员访问、统计内容和文件下载。当前组织必须已批准启用 `allow_sandbox_compute`，测试角色需 `execution:sandbox_run`、问答、智能体和文件读写权限。先盘点历史组织授权，全局开关会同时影响所有已获权组织。
- 获准后仅将 `sandbox.env` 的 `SANDBOX_ACCEPT_NEW` 调为 true，项目、设备仍关闭。执行下方检查和服务更新后再做试点操作。先验证试点，再扩大组织范围。项目与设备分别按设计第 7 节的并发撤销和设备验收门槛审批，不能用本次结果代替。不要用 `restart` 代替重建来加载新环境配置。

```bash
python3 check_compose.py --node business --env-file "$B"
business_compose up -d --no-build --pull never --force-recreate --wait agent-worker api
business_compose --profile maintenance run --rm -T --no-deps preflight check
```

## 5. 监控与回退

| 观察 | 操作 |
|---|---|
| `clock_unverified`、`production_required`、`image_mismatch`、`ledger_mismatch` | 停止放量，检查节点、地址、证书、配置和时钟。握手仅在首次往返过慢时重测一次，双侧数据库时间偏差上限仍为 250 ms |
| `capacity` 或连续拒绝 | 查看 active、running、state_free_bytes、宿主可用空间与队列。默认并行计算 2、活动尝试 12、每组织 8、并行上传 2。任务硬限 30 秒，短许可 10 秒，清理另计 |
| unknown、uncertain_uploads、uncertain_device_jobs 非零，或 `recovery` | 暂停新任务。核查原账本、尝试清单与对象版本。未知状态不直接重试，404 不能证明已清理 |
| due_stop、due_ack、due_sweep、oldest_due_seconds 持续增加 | 保留原 Runner 和 Agent Worker，核实数据库、MinIO、权限及回执。服务端正式文件以数据库发布事务为准 |

1. 关停新建时把 `SANDBOX_ACCEPT_NEW` 设为 false，先重建 API 阻止新请求和批准，安排消费通道排空后重建 Agent Worker。入口关闭仍允许已有尝试收尾。需要立即停止在途计算时，使用获批的组织撤权或任务取消流程，不能仅靠开关。
2. 保留原证书与账本、业务数据库和已发布对象，保持清理服务可用。定期执行 `preflight check`，核实 open_work 和 Runner active、unknown、stopping、sealed 都归零，确认待补 ACK 和待清理输入卷消失。禁止直接删表、删卷或复用未知身份的账本。
3. 需要应用回退时，在兼容性已验证的前提下恢复上一版业务镜像与配置。先保留新数据库结构和能完成 v2 收尾的服务。生产不自动执行 downgrade。回退至 09 会移除新增表列，12 的回退保留可能已有授权引用的目录记录。数据库还原、替换运行节点或再次放权需另行确认。
4. 轮换证书与 token 时暂停新建，备份并排空，再以新凭据重建 Runner、Agent Worker 和 API。更新客户端信任后复跑检查。日志、告警只传固定错误码与计数，禁传原始环境、请求和业务文件。

## 6. 可选的本地重建

预编译镜像装载路径无需从公网安装业务包。若审查后选择重建，分别在解压出的节点目录操作，先校验 SHA256SUMS。固定版本 Dockerfile 需要已核验的 Python、Docker CLI、Nginx 基础镜像，构建环境须能解析对应摘要。Runner 的 wheel 使用哈希锁，业务节点的 deb 和 wheel 由 offline/SHA256SUMS 校验。包安装步骤禁网，业务依赖通过 [BuildKit 构建挂载](https://docs.docker.com/build/cache/optimize/) 读取。不同构建使用新标签并重新验收。

```bash
# 执行端示例，另需预装已审核的计算镜像
docker build --platform linux/amd64 -t haigong-runner:reviewed-build .
# 业务端示例，先让 B 指向使用新标签的元数据文件
docker compose --env-file "$B" -f compose.yaml build api web
```

重新组装源码发布包前，在仓库根目录使用 Python 3.12 运行 `python scripts/install_lark_cli.py`，或加 `--archive <官方压缩包路径>` 离线安装。安装器固定[官方 v1.0.100](https://github.com/larksuite/cli/releases/tag/v1.0.100) 的 Linux amd64 归档和可执行文件两份 SHA-256。已存在的文件只核验，`--check` 可离线复查。组装器仅纳入校验通过的二进制、命令清单和配套 v1.0.98 的 28 个技能及许可，不采集用户配置。已部署的旧业务镜像需另行构建、验收和切换。

仓库根目录的组装命令为 `python deploy/sandbox/build_release.py --wheels <已验收的runner/wheels> --offline <已验收的business/offline> --frontend <新Vite构建目录> --output <新的输出目录>`。该命令只装配源码和依赖，镜像须独立构建、验收及导出。升级基础镜像或依赖时要重新核对依赖清单、构建材料和镜像摘要。
