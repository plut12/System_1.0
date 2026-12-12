"""幂等写入内置学术模板和技能，供系统初始化使用。

目录读取不会触发初始化写入。
"""

import hashlib
import json
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.models.academic import AcademicTemplate, AcademicTemplateVersion
from app.models.catalog import Skill
from app.modules.academic.catalog import BUILTIN_TEMPLATES, ROLES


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
