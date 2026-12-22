# RAG 页面位置

实际知识库管理页为 `src/views/KnowledgeView.vue`，路由 `/knowledge` 要求 `rag:read`。类型与调用位于 `src/api/rag.ts`；统一原件位于 `FilesView.vue`；Ask 选择经 `ConversationComposer.vue`/`ComposerAddMenu.vue` 交给 `WorkspaceView.vue` 持久保存；`RagSources.vue` 展示实际来源。

后端业务见 `backend/app/modules/rag/`，迁移与使用见根目录 `docs/rag-integration.md`。本目录保留导航说明，不重复实现第二套页面。
