"""幂等写入内置学术模板和定义，供系统初始化时建立写作目录。

目录读取不会触发初始化写入。
"""

import hashlib
import json
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.models.academic import AcademicTemplate, AcademicTemplateVersion
from app.models.catalog import Agent, AgentSkill, Skill
from app.modules.academic.catalog import BUILTIN_TEMPLATES, ROLES
from app.modules.agents.registry import ACADEMIC_AGENTS


# 按固定键顺序和编码计算模板摘要，用于识别相同内容并校验模板版本。
def digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode()
    ).hexdigest()


# 按组织幂等写入内置学术角色、技能与模板版本，使重复初始化复用已有定义。
def seed_academic(db, org_id) -> None:
    for definition in BUILTIN_TEMPLATES:
        db.execute(
            insert(AcademicTemplate)
            .values(
                id=uuid4(),
                org_id=org_id,
                key=definition["key"],
                name=definition["name"],
                task=definition["task"],
            )
            .on_conflict_do_nothing(index_elements=["org_id", "key"])
        )
        template = db.scalar(
            select(AcademicTemplate).where(
                AcademicTemplate.org_id == org_id,
                AcademicTemplate.key == definition["key"],
            )
        )
        db.execute(
            insert(AcademicTemplateVersion)
            .values(
                id=uuid4(),
                org_id=org_id,
                template_id=template.id,
                version=definition["version"],
                definition=definition,
                sha256=digest(definition),
            )
            .on_conflict_do_nothing(index_elements=["org_id", "template_id", "version"])
        )
    skill_ids = []
    for key, (name, instructions) in ROLES.items():
        db.execute(
            insert(Skill)
            .values(
                id=uuid4(),
                org_id=org_id,
                key=key,
                name=name,
                description=instructions,
                instructions=instructions,
                stage="custom",
                is_builtin=True,
                is_enabled=True,
                is_visible=False,
            )
            .on_conflict_do_nothing(index_elements=["org_id", "key"])
        )
        skill_ids.append(
            db.scalar(select(Skill.id).where(Skill.org_id == org_id, Skill.key == key))
        )
    for definition in ACADEMIC_AGENTS:
        ident = db.execute(
            insert(Agent)
            .values(
                id=uuid4(),
                org_id=org_id,
                **definition,
                is_builtin=True,
                is_enabled=True,
                is_visible=True,
            )
            .on_conflict_do_nothing(index_elements=["org_id", "key"])
            .returning(Agent.id)
        ).scalar_one_or_none()
        if ident:
            db.add_all(
                [
                    AgentSkill(
                        org_id=org_id, agent_id=ident, skill_id=skill, position=i
                    )
                    for i, skill in enumerate(skill_ids)
                ]
            )
    db.flush()
