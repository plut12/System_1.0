# 业务 Skill 页面开发入口

Skill 定义和显示开关已在 `../AgentSkillManagementView.vue` 的管理员管理页面实现，路由 `/admin/agents-skills`。普通可见目录由 `src/api/skills.ts` 读取数据库。
后续在此开发普通成员使用页及独立执行记录；当前 Skill 通过 Agent 的规划/起草/审校阶段实际使用指令，独立脚本/通用工具调用仍未实现。
业务技能由产品服务保存与授权；不把用户开发机的 Codex `SKILL.md` 自动导入到服务端运行。
