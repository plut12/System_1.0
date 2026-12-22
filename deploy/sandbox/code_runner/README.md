# 自主编程执行节点 v3

## 部署前提

将本工程运行在专用的 Linux amd64 Docker Engine 上。生产模式要求注册且可以正常运行的 `runsc`、内核资源控制、内置 seccomp、带配额的 tmpfs 以及独立的持久磁盘。只让受信任的 code-runner 使用该 Engine 的 socket。保留现有 v2 的节点、凭据、数据库及镜像。v3 不兼容 v2 的服务地址和账本。

实例允许并发两次执行。每个计算容器最多 1 vCPU、1 GiB 内存、64 进程、60 秒，禁网、只读根、无特权。预留控制器、辅助实例、卷及回收资源，节点总容量和实际业务吞吐应单独实测。临时输入卷 64 MiB、工作卷 256 MiB、输出卷 64 MiB，均限制 inode 数量。实例内相同路径在不同任务中映射到不同卷。每轮重新创建所有卷。

## 镜像

从仓库根目录构建。控制器只引入受信任的 Runner 代码及 v2 已锁定的依赖列表，不加入模型客户端、数据库、业务文件或环境配置。计算镜像只包含预装的 Python 运行库。

```sh
docker build -f deploy/sandbox/code_runner/Dockerfile -t haigong-code-runner:v3 .
docker build -f deploy/sandbox/code_runner/compute.Dockerfile -t haigong-code-compute:v3 deploy/sandbox/code_runner
docker image inspect --format '{{.Id}}' haigong-code-runner:v3 haigong-code-compute:v3
```

构建时使用受控依赖源。正式发布前，建议将与解释器版本匹配的 Linux wheels 和覆盖直接与传递依赖的带哈希 `compute.lock` 置于 `wheels/`，启用构建时的离线安装。没有该锁时仅按 `compute-requirements.txt` 锁定直接依赖，存在传递版本差异，部署必须锁定最终镜像 ID。缺少中文字体的镜像不保证中文图表正常渲染，可在镜像构建阶段预装经许可的字体并执行图形测试。禁止任务安装依赖。

## 节点配置

1. 预置独立的磁盘目录 `/var/lib/haigong-code`，服务身份 UID/GID 65532 拥有，权限 0700。建议启用磁盘加密。账本 `code-attempts.sqlite` 包含临时输入和结果，限制备份范围与权限。禁止同时运行两个访问同一账本的控制器。
2. 向 `/etc/haigong-code` 安全分发本节点专用的 `runner.token`、`client-ca.pem`、`server.pem`、`server.key`、`health-client.pem`、`health-client.key`、`server-ca.pem`。文件仅供服务账号读取，私钥及令牌使用 0400。健康探针使用独立客户端证书。业务侧使用同一服务的独立业务客户端身份。不要把文件内容写入环境变量、构建上下文、终端输出或日志。
3. 为 Compose 提供非敏感环境变量 `CODE_RUNNER_SERVICE_IMAGE`、`CODE_COMPUTE_IMAGE`（上述两个本机镜像 ID）、`CODE_RUNNER_SOCKET_GID`（独立非零 socket 组）、`CODE_RUNNER_HEALTH_SERVER_NAME`（服务证书 SAN）及 `CODE_RUNNER_BIND_IP`（执行节点私网地址）。通过网络策略仅允许获准的 API 和 Worker 访问 18186。
4. 启动后读取非敏感的账本标识。

```sh
docker compose -f deploy/sandbox/code_runner/compose.yaml config --quiet
docker compose -f deploy/sandbox/code_runner/compose.yaml up -d --wait --pull never
docker compose -f deploy/sandbox/code_runner/compose.yaml exec -T code-runner python -I -B node_status.py --ledger-id
```

## 接入验收

业务侧配置 `SANDBOX_CODE_URL`、`SANDBOX_CODE_IMAGE`、`SANDBOX_CODE_LEDGER_ID`、`SANDBOX_CODE_CA`、`SANDBOX_CODE_CLIENT_CERT`、`SANDBOX_CODE_CLIENT_KEY` 与 `SANDBOX_CODE_TOKEN_FILE`。生产使用 HTTPS、双向 TLS、绝对凭据文件路径及专用身份。默认保持 `SANDBOX_CODE_ACCEPT_NEW` 关闭。检查时钟、镜像版本、账本及资源条件后，在获准的维护环境内从 `backend` 目录运行合成探针。

```sh
python -m app.sandbox.code_probe --synthetic
```

该探针使用固定合成 CSV 和单个测试脚本，检查结果 CSV 的确切字节、XLSX 和 PNG 类型、结构计数、批次哈希和 ACK。会创建合成执行记录与临时容器及卷，不写入业务任务、调用模型或操作用户文件。探针依据维护进程时钟，正式任务另核对业务数据库时钟和实时权限。节点健康仅表示服务状态，实际放行还需验证专用运行时、隔离权限、容量、断线恢复与全链路任务审批。

## 运行与故障

- Runner 以隔离的只读挂载保持 tmpfs 生命周期。受控准备进程写入原件与代码，独立探查实例先做结构检查。计算进程退出后，独立采集器复读仅本次声明的文件。输出清单及内容不使用模型提供的路径、哈希值或成功断言。
- Runner 统一执行租约和硬截止检查。容器还由固定的 `/usr/bin/timeout` 启动解释器，控制器意外离线时各文件处理进程仍有 60 秒上限。禁止在节点的 Docker 客户端中设置自动注入容器的代理等变量，执行前核对容器环境与获批镜像一致。
- 服务端只持久保留固定错误码、有限行号、流程状态与数值指标。脚本及原始文件按临时结果生命周期处理，不把自由格式控制台输出传给模型。未确认的执行需要先核对原账本，不能通过切换新账本重试。
- 关闭新入口后继续处理 ACK、取消和收尾，确认没有运行中、未关闭和清理积压后再停服务。不要重置节点身份或删除账本。
- 本机开发仅在明确的合成测试环境下启用 `SANDBOX_CODE_SYNTHETIC_ONLY=1`，默认使用回环地址与 `runc`。开发节点不能接受生产业务客户端。开发镜像的验证结果不替代独立生产 Linux 节点的实际验收。
