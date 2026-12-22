# 终端运行入口

在项目根目录执行 `python run.py`，无需激活虚拟环境。当前启停实现适用于 Windows，需 Python 3.12+、Node.js 22/npm 和已启动的 Docker Desktop（Linux 容器）。入口仅使用 Python 标准库；业务依赖统一安装到 `backend/venv`。

```powershell
python run.py
```

首次启动会创建 venv、安装前后端依赖、补齐本地 `.env`，启动本项目 Compose 基础设施，执行 Alembic 迁移和幂等初始化，再启动 API、前端、记忆 Worker、Agent Worker、RAG Worker、评测 Worker。已有依赖时复用环境；依赖文件更新后用 `python run.py restart --install` 安装新版本。

启动成功进入终端监控，`Ctrl+C` 停止应用进程。希望关闭终端后继续运行时使用：

```powershell
python run.py --background
```

工作台为 <http://127.0.0.1:15173>，API 文档为 <http://127.0.0.1:18000/docs>。首次登录所需的用户名和密码分别由本机 `.env` 中的 `BOOTSTRAP_ADMIN_USERNAME` 和 `BOOTSTRAP_ADMIN_PASSWORD` 指定。重复启动保留现有账号。

## 命令

| 命令 | 行为 |
| --- | --- |
| `python run.py` | 启动并监控；已有健康应用时直接显示状态，不重复创建进程 |
| `python run.py start --background --skip-install` | 后台启动，明确跳过依赖安装；缺少依赖则报错 |
| `python run.py restart --background` | 停止本项目应用后重新启动，保留数据服务 |
| `python run.py stop` | 停止应用，保留 Docker 服务和持久卷 |
| `python run.py stop --infra` | 同时停止本项目 Compose 容器，保留持久卷 |
| `python run.py status` | 检查六个进程归属、API/前端 HTTP 与四个 Worker 心跳 |
| `python run.py status --json` | 输出 JSON 状态；未全部就绪返回退出码 1 |
| `python run.py logs api --lines 100` | 查看 API 最后 100 行标准输出与错误日志 |
| `python run.py logs agent-worker -f` | 持续查看 Agent Worker 日志；Ctrl+C 只结束查看 |
| `python run.py logs --follow` | 持续查看全部应用日志 |
| `python run.py doctor` | 只读检查解释器、Node、Docker、依赖和配置是否存在 |
| `python run.py storage-check` | 核对本机已固定的 Docker WSL 数据目录，不修改 Desktop 配置 |
| `python run.py setup` | 创建/更新 venv 与前端依赖，补齐配置；先停止应用 |
| `python run.py migrate` | 执行迁移及幂等初始化；需基础设施运行且应用已停止 |
| `python run.py test` | 执行完整后端测试；需基础设施已迁移，且应用已停止 |
| `python run.py test -- backend/tests/test_agent_harness.py -q` | 向 pytest 透传参数，使用项目 venv |
| `python run.py build` | 前端类型检查及生产构建 |
| `python run.py infra up` | 启动本项目基础设施并等待健康检查 |
| `python run.py infra status` | 查看本项目 Compose 容器 |
| `python run.py infra stop` | 应用停止后关闭基础设施，保留数据卷 |
| `python run.py --help` | 查看帮助 |

日志服务名可选 `api`、`web`、`memory-worker`、`agent-worker`、`rag-worker`、`evaluation-worker`、`all`。默认最后 60 行，范围 1–2000；日志位于 `artifacts/*.stdout.log` 和 `*.stderr.log`。命令通过脚本位置定位项目，也可从其他目录传入 `run.py` 的绝对路径执行。

启动/重启/停止/安装/迁移/测试使用文件锁避免并发操作。进程记录保存在 `artifacts/dev-processes.json`，停止时核对工作目录对应的解释器/脚本及服务命令；不会因端口占用直接终止未知进程。启动失败会尝试回收本次已创建的应用进程。默认保留 Docker 与数据卷，入口没有删除数据命令。

`scripts/start-dev.ps1`、`scripts/stop-dev.ps1` 仍可直接使用；前者新增 `-PythonExe` 参数，并在启动每个服务后记录 PID，支持失败回滚。常规开发推荐统一使用 `run.py`。

## 镜像来源不可用

如果 MinIO 原镜像仓库返回 401/404，可在本机 `.env` 设置 `MINIO_IMAGE=仓库/镜像@sha256:摘要` 指向已核验的同版本副本或自行构建的镜像，再执行启动。不要打印完整 `.env` 或重建数据卷来排查镜像下载错误。

## 数据位置保护

Windows 可在项目本机 `.env` 固定 `DOCKER_EXPECTED_WSL_DATA_ROOT`，值为包含 `disk/docker_data.vhdx` 的现有目录。`run.py` 启动、迁移、测试及 `infra up` 均核对 Desktop 的 `CustomWslDistroDir` 与原盘是否存在；不匹配时立即报错，不执行初始化。原 PowerShell 启动脚本也先调用该检查。该校验不会更改、移动或安装 Docker，`doctor` 显示核对结果。

首次配置可留空。如需固定数据位置，请仅使用当前设备上已验证的目录。

## 入口自身测试

以下测试使用标准库、临时目录与替身，不需要 Docker，也不触碰实际服务：

```powershell
python -m unittest discover -s scripts/tests -v
```

RAG Worker 使用 `RAG_WORKER_DATABASE_URL`，未设置时复用现有受限 Agent dispatcher 账号；迁移只增加知识任务元数据的领取权限。查看入库日志：`python run.py logs rag-worker -f`。OCR 依赖在 Python 3.12 环境安装；更高 Python 版本可处理有文字文档，扫描件需另行准备兼容 OCR 运行环境。
