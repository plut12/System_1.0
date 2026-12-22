# Agent 页面开发入口

`AgentCatalogView.vue` 接入 `/agents`，从 PostgreSQL 的可见定义展示卡片和详情弹窗，召唤或示例创建绑定 Agent 的个人会话。管理入口为 `/admin/agents-skills`，代码注册表仅保留内置种子和执行器白名单。
`AgentConversationView.vue` 由 `/chat/:id` 的 WorkspaceView 在 agent_key 非空时展示，按服务端 executor_key 渲染文稿、学术或导入专家会话。通用文稿在 `ManuscriptConversationView.vue`；学术写作在 `../academic/AcademicConversationView.vue`，模板选择、材料、提纲、修订、版本和导出均在当前会话。`workbuddy` 进入 `ImportedExpertConversationView.vue`，使用持久 TaskRun 的工作清单、补充、工具许可与角色委派，不要求固定写作阶段。所有召唤入口创建 `/chat/:id`，不再按 workspace_path 跳转。
`ManuscriptAgentView.vue` 保留于 `/agents/manuscript`，提供详细文稿表单与独立任务历史；旧 `/agents?run=…` 自动转到此入口。
调用 `src/api/agents.ts`。离页停止订阅但不取消后台任务，停止按钮才请求取消；刷新从任务与序号恢复。
后续可在此扩展其他 Agent 页面、可编辑定义/版本及通用工具步骤，服务端仍须增加相应能力和授权。
