"""从数据库查询当前身份可见的业务 Skill，实现技能目录服务。

独立执行任意技能尚未开放。
"""
import asyncio
from uuid import UUID
from app.core.db import SessionFactory, set_memory_scope
from app.core.errors import fail
from app.modules.base import ExecutionScope, unavailable
from app.modules.skills.contracts import SkillDefinition, SkillInvocation, SkillResult
from app.services.chat_skills import catalog_entries, summary


class DatabaseSkillService:
    # 异步适配组织技能目录查询，阻塞数据库读取在线程侧完成。
    async def list_available(self, scope: ExecutionScope) -> list[SkillDefinition]:
        # 在认证组织作用域筛选启用、可见且满足权限的技能并返回安全元数据。
        def read():
            with SessionFactory.begin() as db:
                set_memory_scope(db, scope.org_id, scope.member_id)
                items = []
                for row, release in catalog_entries(db, scope):
                    data = {c.name: getattr(row, c.name) for c in row.__table__.columns}
                    if release:
                        data.update(instructions=release.snapshot['instructions'], tool_names=[], input_schema={},
                                    output_schema={}, required_permissions=release.snapshot['required_permissions'])
                    items.append(SkillDefinition.model_validate({**data, **summary(row, release)}))
                return items
        return await asyncio.to_thread(read)

    # 检查独立技能调用的身份和定义，再明确报告当前不支持的执行方式。
    async def invoke(self, scope: ExecutionScope, skill_id: UUID, body: SkillInvocation) -> SkillResult:
        values = await self.list_available(scope)
        item = next((s for s in values if s.id == skill_id), None)
        if not item:
            fail(404, 'SKILL_NOT_FOUND', 'Skill 不存在或不可用')
        if item.version != body.version:
            fail(409, 'SKILL_VERSION_CHANGED', 'Skill 版本已改变，请刷新后重试')
        unavailable("skill")


service = DatabaseSkillService()
