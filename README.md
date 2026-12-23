# 海工智能工作台 System_1.0

## 2026-12-22 源码更新

本分支同步海工智能工作台最新源码。数据库迁移头为 `u41c10000016`。本次包含能力目录分组和布局版本、组织目录同步与 ZIP 来源专家编辑、科研项目申报专家源码、创新点挖掘及文献精读任务运行更新。

Linux 生产部署模板位于 [deploy/sandbox](deploy/sandbox/README.md)。首次构建可运行 `python scripts/install_lark_cli.py` 校验并准备 Linux CLI。Windows 本机开发入口为 `python run.py`。

以下记录保留历史版本的功能说明。获取代码的命令指向当前分支。

本仓库的 `main` 为 1.0 核心版，包含前后端源码、数据库迁移、桌面目录连接器、专家原包、内置技能和公开评测集。

## 2026-12-12 更新 · v1.0.1

本版基于 2026 年 12 月 12 日的 System_1.0 源码。上一版 `v1.0.0` 和更早的 1.1 均保留独立归档分支。

| 相对 v1.0.0 的变化 | 使用方式 |
| --- | --- |
| 专家和团队 | 预览、发布专家版本，切换默认版本或撤回版本。任务记录所用版本。专家团队可按顺序或受控并行执行，失败成员可以重试。 |
| 技能管理 | 支持技能版本、套件和按成员偏好发现技能。可从 SkillHub 预览并导入技能，或添加随包的“技术报告证据核对”示例。 |
| 工作空间与文件引用 | 本机可以新建、关联和打开工作空间文件夹。在输入框键入 `@` 引用会话中的附件、产物或工作空间目录文件，按需读取选中的文件版本。处理数字型 PDF 表格时利用坐标还原列关系。 |
| 会话操作 | 首页可在发送首条消息前选择执行权限。侧栏支持拖动调宽、折叠和悬停预览历史会话。 |
| 数据库 | 新增 9 项迁移，涉及专家与技能版本、团队成员任务、技能发现和市场、沙箱执行记录等。共 45 项，最新修订为 `u41c10000009`。 |

**升级前请留意专家变更。** 本次迁移会归档 6 个旧内置写作专家，已有会话和任务保留历史引用。新部署需要管理员按文末步骤导入所需专家。8 套学术模板继续随库初始化，具体任务可用性取决于已启用的专家。

**CSV 统计处于开发试点阶段。** 默认启动只运行工作台和常规后台服务，`.env.example` 中的 `SANDBOX_RUNNER_*` 可留空。试点依赖独立 Runner、固定镜像和单独授权，仅用于合成数据联调。设备写回、故障恢复、均值计算、来源撤销和取消后的文件清理仍有已知问题。

## 获取代码与更新

在存放项目的父目录执行以下命令。

```powershell
git clone --branch main https://github.com/plut12/System_1.0.git System_1.0
Set-Location .\System_1.0
```

使用本仓库的新克隆更新代码时，请先运行 `python run.py stop`，备份本地配置和数据，随后执行 `git pull --ff-only` 和 `python run.py start --background --install`。用 `python run.py status` 检查服务状态。回退版本时，请配套恢复升级前的备份。

公开仓库的提交历史已重新整理。持有旧工作副本的维护者请重新克隆，只迁移经过检查的本地修改，避免合并旧历史。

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

## Windows 本机工作空间

在交互式 Windows 桌面上通过 `python run.py start --background` 启动后，用本机浏览器访问工作台。侧栏“空间”旁的加号可新建工作空间，创建窗口会显示存放路径。默认目录为项目根目录下的 `workspace-assets/成员-<标识>/<空间名>/`。也可以关联已有文件夹，从空间菜单打开目录，或在输入框键入 `@` 选择文件。

本机目录功能限定在非生产环境的本机回环访问。工作空间文件由本机保存，目录登记保存在当前 Windows 用户的 `%LOCALAPPDATA%\Haigong\workspace-folders.sqlite3`。换目录部署时请保留原工作空间和登记信息，已关联的空间继续使用已登记路径。文件夹被移动后，请在工作台重新关联。

## 使用本地目录连接器

1. 在输入栏选择项目，打开“查看空间文件与产物 → 本地目录”，生成配对码并下载桌面连接器。
2. 在存放资料的 Windows 电脑上，用带 Tk 的 Python 3.10 或以上版本运行 `python haigong-directory-connector.pyz`。填入页面显示的工作台地址和一次性配对码，选择要授权的目录，然后连接。
3. 从工作空间引用清单中的文件，或查看交付物的实际写回路径。设备离线时交付物保存在工作台，恢复同步后写回。如需撤销设备访问，在工作台解除绑定。

连接器源码位于 `desktop/`，下载包位于 `frontend/public/downloads/haigong-directory-connector.pyz`。修改设备端源码后，在仓库根目录运行 `python desktop/build_connector.py` 重建下载包。

## 随包资产与恢复

| 资产 | 位置及使用方式 |
| --- | --- |
| 8 个内置写作 Skill、配套指令和 8 套学术模板 | `backend/app/modules/skills/builtin/` 与 `backend/app/modules/academic/catalog.py`，由启动流程初始化。 |
| “技术报告证据核对”示例 | 含技能说明、核对清单和报告模板。管理员在“专家与技能管理 → Skill”点击“添加证据核对示例”，打开该技能的“版本”，依次选择“预览发布”和“确认发布”。 |
| 海工、AI/RAG 两套公开审稿题库 | `backend/app/modules/evaluations/data/`，每套 18 题，含来源、分组和 SHA-256 校验清单。在“专家评测 → 用例与题库”选择来源并发布。 |
| 论文写作、论文审稿两个专家原包 | 在“专家与技能管理 → 导入实现包”中分别选择 `assets/experts/` 下的 ZIP，预览后确认导入并启用。需要固定版本时，打开专家的“版本 → 预览当前定义 → 发布为默认版本”。 |

### 按需恢复 SkillHub 受控搜索

此功能需要工作台后端能访问 SkillHub。管理员在“能力中心 → 技能 → SkillHub”搜索 `multi-search-engine`，点击“预览归档”，核对版本 `3.0.4` 和 SHA-256 值 `67eeb86777c9b19ddc647eb3ac308b0804bebd0e2962c559facd6fcf57d45636`。

版本和摘要都匹配时，将其导入为草稿。在“专家与技能管理 → Skill”选择“接入受控搜索”，再通过“版本 → 预览发布 → 确认发布”发布并启用。适配器还会校验市场来源记录。若上游暂时不可用或只提供其他版本，可跳过此步骤，继续使用随包能力。
