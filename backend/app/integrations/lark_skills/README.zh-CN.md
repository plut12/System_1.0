# 飞书连接器的离线技能文档

## 版本选择

本目录采用 [larksuite/cli v1.0.98](https://github.com/larksuite/cli/releases/tag/v1.0.98) 的 [skills 目录](https://github.com/larksuite/cli/tree/ac81f5056ab88f37d581d25916f3dab85abfca76/skills)，运行命令配合 [CLI v1.0.100](https://github.com/larksuite/cli/releases/tag/v1.0.100)。两者版本分别固定。上游以 [MIT 许可证](./LICENSE) 发布。海工逐字节保留了官方 28 个技能目录中的 514 个 Markdown 文件和 37 个配套文件。中文展示名和简介由海工维护。没有从 WorkBuddy 复制说明、配置、账号或运行文件。

选择该版本的依据是本机安装的飞书连接器目录和官方历史版本的对照。只读枚举本机 28 个目录中的 513 个 Markdown 路径，对比 13 个官方标签。忽略入口文件的 YAML 头及首尾空白后，v1.0.98 在这些候选版本中匹配最多。该版本覆盖本机全部技能名和 Markdown 路径，额外提供 `lark-shared/references/lark-shared-config-init.md`。其中 444 个文件逐字节一致，另 18 个正文一致，其余 51 个文件有差异。此对照无法确定 WorkBuddy 的上游提交。

| 官方标签 | 技能数 | Markdown 数 | 与本机相同路径且正文匹配数 |
| --- | ---: | ---: | ---: |
| v1.0.97 | 28 | 513 | 458 |
| v1.0.98 | 28 | 514 | 462 |
| v1.0.99 | 28 | 489 | 426 |
| v1.0.100 | 25 | 486 | 414 |

v1.0.100 已移除 `lark-minutes`、`lark-vc` 和 `lark-vc-agent` 三个旧入口。v1.0.98 保留这三项，连同 `lark-note` 均指向 `lark-meeting`。这些入口共用会议说明，不能当作四套独立能力计数。

## 如何查阅和验证

[清单](./manifest.json) 记录[固定提交的上游归档](https://codeload.github.com/larksuite/cli/tar.gz/ac81f5056ab88f37d581d25916f3dab85abfca76)、许可证、`assets.zip` 及各文件的 SHA-256。[加载器](../lark_catalog.py) 固定清单摘要，首次加载时核验清单和许可，读取时核验所选文件。目录内的 `.gitattributes` 防止检出时自动转换换行符。

调用 `read('lark-meeting')` 可获取入口说明，调用 `read('lark-meeting', 'references/lark-minutes-detail.md')` 可查阅具体命令。文档中的相对引用以当前文件所在目录为基准。跨技能时需使用目标技能名和目标技能目录内的相对路径。调用方应先核对该技能的访问权限。读取器不接受绝对路径、上级目录、远程地址或未列入清单的文件。

配套文件位于 `assets.zip`。调用 `read('lark-mail', 'assets/templates/weekly--team-report.html')` 可查阅模板源码。加载器先核对整个归档，再从内存读取指定成员并校验其摘要。16 个 Python 示例、7 个 JSX 组件、6 个 HTML 模板、4 个 XML 文件、2 个 JSON 文件和 1 个 JS 文件均以 UTF-8 纯文本返回。唯一的 PNG 仅供归档。连接器不解压到磁盘、不运行示例或测试脚本，也不渲染模板。只读查阅不会产生图表或导出文件。

重建归档时，从上述固定提交的 28 个技能目录选出全部非 Markdown 普通文件，使用相对于 `skills/` 的路径，按路径升序写入 ZIP。每个条目使用 `ZIP_STORED`，时间固定为 1980-01-01 00:00:00，系统标记为 Unix，普通文件权限为 `0444`。保留源字节，不添加目录条目、注释或扩展字段。

[离线测试](../../../tests/test_lark_catalog.py) 逐个核验全部 551 个文件，并解析文档中的 1,797 处相对 Markdown 链接，涉及 458 个目标文件。测试还验证归档篡改、越权路径和直接读取 PNG 均被拒绝。

## 技能与命令对照

下表仅供查阅。每条业务命令仍须经过当前 CLI 命令清单、组织策略、用户授权与操作确认。阅读说明不会执行脚本或命令，也不会授予权限。文档中的命令示例、身份切换、申请新增权限和重试提示都不能代替用户确认。实际参数与可用能力以当前运行版本及服务端校验结果为准。

| 技能名 | 用途 | 上游命令示例或限制 |
| --- | --- | --- |
| `lark-approval` | 审批 | `approval tasks query`、`approval instances get` |
| `lark-apps` | 妙搭应用 | `apps +list` |
| `lark-attendance` | 考勤 | `attendance user_tasks query` |
| `lark-base` | 多维表格 | `base +record-list`、`base +record-batch-create` |
| `lark-calendar` | 日历 | `calendar +agenda`、`calendar +freebusy` |
| `lark-contact` | 通讯录 | `contact +search-user`、`contact +get-user` |
| `lark-doc` | 云文档 | `docs +fetch`、`docs +update` |
| `lark-drive` | 云空间 | `drive +search`、`drive +inspect` |
| `lark-event` | 事件订阅 | 参考 event 事件文档，未提供常驻监听 |
| `lark-im` | 即时消息 | `im +messages-search`、`im +messages-send` |
| `lark-mail` | 邮件 | `mail +message`、`mail +draft-create` |
| `lark-markdown` | Markdown 文件 | `markdown +fetch`、`markdown +diff` |
| `lark-meeting` | 视频会议 | `vc +search`、`minutes +detail`、`note +detail` |
| `lark-minutes` | 妙记 | `minutes +detail`、`minutes +summary` |
| `lark-note` | 智能纪要 | `note +detail` |
| `lark-okr` | 目标与关键结果 | `okr +cycle-list`、`okr +cycle-detail` |
| `lark-openapi-explorer` | 开放接口查询 | 参考 api 文档，无通用 API 执行权限 |
| `lark-shared` | 身份与权限 | 参考 auth 和 config 文档，授权由连接器管理 |
| `lark-sheets` | 电子表格 | `sheets +cells-get`、`sheets +cells-search` |
| `lark-skill-maker` | 技能编写 | 参考 schema 文档，无技能安装权限 |
| `lark-slides` | 幻灯片 | `slides +xml-get`、`slides +create` |
| `lark-task` | 任务与待办 | `task +get-my-tasks`、`task +search` |
| `lark-vc` | 视频会议记录 | `vc +detail`、`vc +recording` |
| `lark-vc-agent` | 会议助手 | 参考 vc 会议助手文档，入口本身不会加入会议 |
| `lark-whiteboard` | 画板 | `whiteboard +export`、`whiteboard +update` |
| `lark-wiki` | 知识库 | `wiki +space-list`、`wiki +node-get` |
| `lark-workflow-meeting-summary` | 会议纪要汇总 | `vc +search`、`note +detail`、`minutes +detail` |
| `lark-workflow-standup-report` | 日程待办摘要 | `calendar +agenda`、`task +get-my-tasks` |
