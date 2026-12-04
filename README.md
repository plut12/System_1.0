# 海工智能工作台 System_1.0

`main` 发布可独立部署的 1.0 核心版。仓库包含前后端源码、数据库迁移、桌面目录连接器、内置能力和公开评测资产。

## 2026-12-04 更新

本版基于 2026 年 12 月 4 日的 System_1.0 源码。此前的 1.1 可在 [归档分支](https://github.com/plut12/System_1.0/tree/codex/archive-system-1.1) 查看。

| 变化 | 本版可以做什么 |
| --- | --- |
| 项目工作空间 | 在输入栏创建或选择个人项目，按项目管理会话、资料和正式产物。导入文件夹时保留相对路径，可查看每项导入结果并重试失败项。Ask 可引用项目资料，规划、文稿和专家任务按项目归属读取材料和交付结果。 |
| Windows 本地目录连接器 | 在网页生成一次性配对码，由桌面端选择授权目录。先同步文件清单，选用某一版本时再传原件。正式交付物可写回本机，离线期间排队，若本地已编辑则另存冲突副本。 |
| 历史记录与界面 | 侧栏分别显示独立会话与项目内会话，初始显示 5 条，每次可再加载 20 条。输入栏提供独立的项目和 Ask/Plan 选择入口。登录页等界面的入场动效遵循系统的减少动态效果偏好。 |
| 数据库与部署 | 新增 3 项 Alembic 迁移，覆盖项目空间、目录绑定及传输任务、未完成上传的清理。迁移链共 36 项，最新修订为 `t41c03000002`。本版使用 1.0 的 Compose 项目名 `haigong-system1`，工作台端口为 `15173`，API 端口为 `18000`。 |

## 获取代码与更新

在存放项目的父目录执行以下命令。

```powershell
git clone --branch v1.0.0 https://github.com/plut12/System_1.0.git System_1.0-v1.0.0
Set-Location .\System_1.0-v1.0.0
```

此命令检出固定版本 `v1.0.0`。要升级到新版，请先备份数据与配置，在独立目录检出目标版本，再按该版本的文档迁移。

## 首次配置与启动

在 Windows 上准备 Python 3.12（含 venv）、Node.js 22 或以上（含 npm），并启动使用 Linux 容器的 Docker Desktop。以下命令面向**全新部署**，均在仓库根目录执行。

```powershell
python scripts/init_env.py
docker compose config --quiet
docker compose pull --policy missing
python run.py setup
python run.py start --background --skip-install
python run.py status
```

1. 初始化脚本读取 `.env.example`，生成一份包含随机管理员用户名、密码和服务密钥的本机 `.env`。请妥善保管整份配置，特别是用于解密已保存模型密钥的 `MODEL_ENCRYPTION_KEY`。
2. Compose 拉取本机缺少的服务镜像。安装命令按 `backend/requirements.txt`、`backend/constraints.txt` 与 `frontend/package-lock.json` 准备运行依赖。若 MinIO 镜像源不可达，可以在 `.env` 中将 `MINIO_IMAGE` 指向可访问的同版本镜像摘要后再拉取。
3. 启动命令执行数据库迁移与初始化，然后启动 API、前端，以及记忆、Agent、RAG、评测四个 Worker。状态显示“已就绪”后，用 `.env` 中的 `BOOTSTRAP_ADMIN_USERNAME` 和 `BOOTSTRAP_ADMIN_PASSWORD` 首次登录。[工作台](http://127.0.0.1:15173) · [API 文档](http://127.0.0.1:18000/docs) · [就绪检查](http://127.0.0.1:18000/health/ready)

**并行部署与升级** 运行多个实例时，为每个实例分配独立端口、配置和数据卷。升级前请备份数据库、对象存储、工作空间及本地 `.env`，并保留已有数据所用的密钥。

| 本机服务 | 端口 |
| --- | --- |
| 前端 / FastAPI | 15173 / 18000 |
| PostgreSQL / Redis | 15432 / 16379 |
| MinIO API / 控制台 | 19000 / 19001 |
| Milvus | 19531 |

日常启动用 `python run.py --background`。查看日志用 `python run.py logs api --lines 80` 或 `python run.py logs rag-worker -f`。停止应用用 `python run.py stop`，同时停止基础设施并保留数据卷用 `python run.py stop --infra`。

## 配置模型服务

管理员可在账号菜单的「模型配置」中填写自己的服务地址、模型名称与推理参数。请在本地配置所需密钥。

## 使用本地目录连接器

1. 在输入栏选择项目，打开“查看空间文件与产物 → 本地目录”，生成配对码并下载桌面连接器。
2. 在存放资料的 Windows 电脑上，用带 Tk 的 Python 3.10 或以上版本运行 `python haigong-directory-connector.pyz`。填入页面显示的工作台地址和一次性配对码，选择要授权的目录，然后连接。
3. 从工作空间引用清单中的文件，或查看交付物的实际写回路径。设备离线时交付物保存在工作台，恢复同步后写回。如需撤销设备访问，在工作台解除绑定。

连接器源码位于 `desktop/`，下载包位于 `frontend/public/downloads/haigong-directory-connector.pyz`。修改设备端源码后，在仓库根目录运行 `python desktop/build_connector.py` 重建下载包。

## 随包资产

| 资产 | 位置及使用方式 |
| --- | --- |
| 8 个内置写作 Skill、配套指令和 8 套学术模板 | `backend/app/modules/skills/builtin/` 与 `backend/app/modules/academic/catalog.py`，由启动流程初始化。 |
| 海工、AI/RAG 两套公开审稿题库 | `backend/app/modules/evaluations/data/`，每套 18 题，含来源、分组和 SHA-256 校验清单。在“专家评测 → 用例与题库”选择来源并发布。 |
| 论文写作、论文审稿两个专家原包 | `assets/experts/`，管理员在“专家与技能管理 → 导入实现包”选择 ZIP，预览后确认导入。 |
