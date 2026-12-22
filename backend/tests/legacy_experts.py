"""复原旧版定义，供历史兼容性与执行器测试使用。"""
from sqlalchemy import select

from app.models.catalog import Agent, AgentSkill, Skill
from app.modules.academic.catalog import ROLES, TASKS
from app.modules.academic.seeding import seed_academic
from app.modules.agents.registry import SKILL_SEEDS


def add_expert(db, org_id, skill_keys, **fields):
    agent = Agent(org_id=org_id, is_builtin=True, is_visible=True, is_enabled=True, **fields)
    db.add(agent)
    db.flush()
    ids_by_key = dict(db.execute(select(Skill.key, Skill.id).where(
        Skill.org_id == org_id, Skill.key.in_(skill_keys))).all())
    db.add_all(AgentSkill(org_id=org_id, agent_id=agent.id, skill_id=ids_by_key[key], position=index)
               for index, key in enumerate(skill_keys))


def seed_manuscript_expert(db, org_id):
    add_expert(db, org_id, [skill['key'] for skill in SKILL_SEEDS],
        key='manuscript', name='文稿生成', subtitle='从写作要求到完整文稿',
        description='梳理提纲、起草正文并审校修订，生成可编辑 DOCX 和 PDF。支持在会话中继续提出修改要求。',
        instructions='忠实于已提供材料，保持正式、清晰的中文表达。',
        tags=['报告与方案', '总结与发言稿', 'DOCX / PDF'],
        abilities=['围绕目的、读者和参考材料规划提纲', '起草段落、列表与普通表格，检查逻辑和待核实内容', '接续上一轮终稿修订，并导出 DOCX 与 PDF'],
        examples=['帮我写一份海工项目阶段工作总结，重点说明已完成事项、问题和下一阶段安排。',
                  '根据我提供的事实材料，起草一份面向项目负责人的实施方案。',
                  '帮我准备一篇简洁的项目汇报发言稿，缺少数据的地方标记待核实。'])


def seed_academic_experts(db, org_id):
    seed_academic(db, org_id)
    for value in TASKS.values():
        add_expert(db, org_id, tuple(ROLES),
            key=value['executor'].replace('_', '-'), name=value['name'], executor_key=value['executor'],
            subtitle='模板、材料与证据驱动的学术创作', category='学术创作',
            description=value['description'], instructions=value['description'] + '缺少的证据明确标记，不能编造数据或引文。',
            tags=['学术创作', '版本化模板', '证据核查'], abilities=[value['description'], '确认提纲后逐章生成，可锁定、修改并导出版本'],
            examples=['基于我提供的真实资料，帮助我完成学术写作。'])
