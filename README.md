# 海工智能工作台 System_1.1

本目录是海工智能工作台 1.1 的归档源码。首次启动会创建本地组织、管理员和内置能力。不同版本应使用各自独立的配置和数据卷。

## 在 Windows 上首次启动

准备 Python 3.12（含 venv）、Node.js 22 或以上（含 npm），并启动使用 Linux 容器的 Docker Desktop。以下命令在 PowerShell 中执行。请先按文末步骤获取归档源码，在仓库根目录执行启动命令。

```powershell
# 在归档分支的仓库根目录执行
python scripts/init_env.py
docker compose config --quiet
docker compose pull --policy missing
python run.py setup
python run.py start --background --skip-install
python run.py status
```

- `init_env.py` 从 `.env.example` 生成本机 `.env`，并生成数据库密码、管理员用户名和密码、JWT 和模型密钥加密所用的 `MODEL_ENCRYPTION_KEY`。首次配置时直接运行脚本，手工复制模板会留下 `CHANGE_ME`。后续启动沿用同一份 `.env`，请在本机妥善保存。
- `docker compose pull --policy missing` 拉取本机缺少的镜像。`docker compose config --images` 可查看五个镜像引用。若部署地无法访问默认 MinIO 镜像仓库，可在 `.env` 中设置 `MINIO_IMAGE` 为可访问的同版本镜像摘要，再重新拉取。
- `setup` 按 `backend/requirements.txt`、`backend/constraints.txt` 和 `frontend/package-lock.json` 安装依赖。启动命令随后启动基础设施、执行 Alembic 迁移和初始化，再启动 API、前端与四个 Worker。
- 状态显示“已就绪”后，用 `.env` 中的 `BOOTSTRAP_ADMIN_USERNAME` 和 `BOOTSTRAP_ADMIN_PASSWORD` 登录。已有账号使用当前密码。[1.1 工作台](http://127.0.0.1:15174) · [API 文档](http://127.0.0.1:18001/docs) · [就绪检查](http://127.0.0.1:18001/health/ready)

| 1.1 本机服务 | 端口 |
| --- | --- |
| 工作台 / FastAPI | 15174 / 18001 |
| PostgreSQL / Redis | 15433 / 16380 |
| MinIO API / 控制台 | 19002 / 19003 |
| Milvus | 19532 |

使用 `docker compose logs` 查看容器日志。运行 `python run.py start --background` 启动服务，用 `python run.py stop` 停止应用。

## 配置推理服务

管理员可在账号菜单的「模型配置」中填写自己的模型服务地址、模型名称和推理参数。密钥由部署方在本地配置。

## 随包资产

| 资产 | 位置及使用方式 |
| --- | --- |
| 8 个内置写作 Skill、配套指令和 8 套学术模板 | `backend/app/modules/skills/builtin/`、`backend/app/modules/academic/catalog.py`。首次启动初始化内置能力。 |
| 海工、AI/RAG 两套公开审稿题库 | `backend/app/modules/evaluations/data/`。每套 18 题，含来源、分组与校验清单。在“专家评测 → 用例与题库 → 准备论文审稿验证集”选择来源并发布。 |
| 1.0 已导入的论文写作与审稿专家 | `assets/experts/thesis-writing-guide-1.0.0.zip` 和 `assets/experts/paper-review-1.0.0.zip`。用 1.1 管理员打开“专家与技能管理 → 导入实现包”，逐个选择 ZIP、预览并确认导入。 |

前后端源码在 `backend/app/` 和 `frontend/src/`，迁移在 `backend/alembic/`，服务初始化在 `infra/` 和 `scripts/`。运行时生成的配置、依赖、日志和进程记录仅保存在本机。

## 获取归档代码

在存放项目的父目录运行以下命令。

```powershell
git clone --branch codex/archive-system-1.1 https://github.com/plut12/System_1.0.git System_1.1
Set-Location .\System_1.1
```

首次检出后按文首步骤启动。
