"""将预览确认的归档导入为组织级专家和技能定义，并固定运行所需的包内容。"""
import copy
from pathlib import PurePosixPath
from uuid import UUID, uuid4

from sqlalchemy import select, text

from app.core.errors import fail
from app.models.capability_packages import CapabilityPackage
from app.models.catalog import Agent, AgentSkill, Skill
from app.modules.workbuddy.packages import parse_package
from app.services import definition_catalog as definitions


# 通过目录的管理员检查确认当前用户可以管理导入能力包。
def require_management(db, ctx) -> None:
    definitions.require_admin(db, ctx, 'agents')
    definitions.require_admin(db, ctx, 'skills')


# 返回可对外展示的包标识、版本和来源信息，不包含归档字节。
def public_package(row: CapabilityPackage) -> dict:
    return {'id': str(row.id), 'name': row.name, 'version': row.version, 'namespace': row.namespace,
        'sha256': row.sha256, 'kind': row.kind, 'warnings': row.warnings, 'blockers': row.blockers,
        'filename': row.filename, 'created_at': row.created_at}


# 将解析出的包和定义投影为预览数据，标记与组织现有包的冲突。
def _preview(parsed: dict, existing: CapabilityPackage | None = None) -> dict:
    return {'package': {**parsed['package'], 'existing': public_package(existing) if existing else None,
                        'conflict': bool(existing and existing.sha256 != parsed['package']['sha256'])},
        'agents': [{k: v for k, v in row.items() if k not in {'instructions'}} for row in parsed['agents']],
        'skills': [{k: v for k, v in row.items() if k not in {'instructions'}} for row in parsed['skills']],
        'warnings': parsed['warnings'], 'blockers': parsed['blockers'], 'supported': parsed['supported']}


# 校验管理员身份后在内存解析归档，查询同名包并返回预览，全程不写入定义。
def preview(db, ctx, data: bytes, filename: str, namespace: str | None = None) -> dict:
    require_management(db, ctx)
    parsed = parse_package(data, filename, namespace)
    existing = db.scalar(select(CapabilityPackage).where(CapabilityPackage.org_id == ctx.org_id,
        CapabilityPackage.namespace == parsed['package']['namespace']))
    return _preview(parsed, existing)


# 按组织和标识读取能力包，查不到时返回统一错误以保护其他组织的数据。
def own(db, org: UUID, ident: UUID) -> CapabilityPackage:
    row = db.scalar(select(CapabilityPackage).where(CapabilityPackage.org_id == org, CapabilityPackage.id == ident))
    if not row:
        fail(404, 'CAPABILITY_PACKAGE_NOT_FOUND', '实现包不存在或无权访问')
    return row


# 列出由同一包导入的专家和技能，保留数据库标识与原来源名称的对应关系。
def _definition_refs(db, row: CapabilityPackage) -> dict:
    agents = db.scalars(select(Agent).where(Agent.org_id == row.org_id, Agent.package_id == row.id).order_by(Agent.created_at, Agent.key))
    skills = db.scalars(select(Skill).where(Skill.org_id == row.org_id, Skill.package_id == row.id).order_by(Skill.created_at, Skill.key))
    return {'agents': [{'id': str(x.id), 'key': x.key, 'name': x.name, 'source_name': x.source_name,
                        'is_enabled': x.is_enabled, 'is_visible': x.is_visible} for x in agents],
        'skills': [{'id': str(x.id), 'key': x.key, 'name': x.name, 'source_name': x.source_name,
                    'is_enabled': x.is_enabled} for x in skills]}


# 重新解析上传件并核对预览摘要，在组织与命名空间锁下处理重复导入或冲突；原始归档、定义和关联关系在同一事务保存。
def import_archive(db, ctx, data: bytes, filename: str, namespace: str | None,
                   expected_sha256: str, enable: bool = True) -> dict:
    require_management(db, ctx)
    parsed = parse_package(data, filename, namespace)
    meta = parsed['package']
    if expected_sha256 != meta['sha256']:
        fail(409, 'CAPABILITY_PACKAGE_CHANGED', '上传内容与预览不同，请重新预览')
    # 即使尚无对应包记录，也按组织和命名空间串行处理同名导入。
    db.execute(text('SELECT pg_advisory_xact_lock(hashtextextended(:scope, 0))'),
               {'scope': f'capability-package:{ctx.org_id}:{meta["namespace"]}'})
    existing = db.scalar(select(CapabilityPackage).where(CapabilityPackage.org_id == ctx.org_id,
        CapabilityPackage.namespace == meta['namespace']).with_for_update())
    if existing:
        if existing.sha256 != meta['sha256']:
            fail(409, 'CAPABILITY_PACKAGE_CONFLICT', '该命名空间已有不同内容，请使用新命名空间保留旧版本')
        return {'package': public_package(existing), **_definition_refs(db, existing),
                'warnings': existing.warnings, 'blockers': existing.blockers, 'reused': True}
    if enable and parsed['blockers']:
        fail(422, 'CAPABILITY_DEPENDENCIES_UNSUPPORTED', '实现包有未接入的必要依赖，只能先导入为停用状态')
    for model, key in [(Agent, 'agents'), (Skill, 'skills')]:
        names = [item['key'] for item in parsed[key]]
        if names and db.scalar(select(model.id).where(model.org_id == ctx.org_id, model.key.in_(names)).limit(1)):
            fail(409, 'CAPABILITY_DEFINITION_CONFLICT', '生成的定义标识已存在，请选择其他命名空间')
    manifest = copy.deepcopy(parsed['manifest'])
    # 将来源元数据与可编辑的目录指令分开存储。
    manifest['_haigong_import'] = {'agents': [{k: v for k, v in item.items() if k != 'instructions'} for item in parsed['agents']],
        'skills': [{k: v for k, v in item.items() if k != 'instructions'} for item in parsed['skills']],
        'file_count': meta['file_count'], 'archive_bytes': meta['archive_bytes']}
    row = CapabilityPackage(id=uuid4(), org_id=ctx.org_id, namespace=meta['namespace'], name=meta['name'],
        version=meta['version'], kind=meta['kind'], sha256=meta['sha256'], filename=PurePosixPath(filename.replace('\\', '/')).name[:160],
        manifest=manifest, files=parsed['files'], warnings=parsed['warnings'], blockers=parsed['blockers'],
        archive_data=data, created_by=ctx.member.id)
    db.add(row)
    db.flush()
    skills = {}
    for item in parsed['skills']:
        skill = Skill(id=uuid4(), org_id=ctx.org_id, key=item['key'], source_name=item['source_name'],
            package_id=row.id, name=item['name'][:64], description=item['description'][:2000], instructions=item['instructions'],
            stage='custom', is_visible=True, is_enabled=enable, is_builtin=False,
            created_by=ctx.member.id, updated_by=ctx.member.id, tool_names=[], required_permissions=[])
        db.add(skill)
        skills[item['key']] = skill
    db.flush()
    for item in parsed['agents']:
        agent = Agent(id=uuid4(), org_id=ctx.org_id, key=item['key'], source_name=item['source_name'], package_id=row.id,
            executor_key='workbuddy', executor_version=1, name=item['name'][:64], description=item['description'][:2000],
            instructions=item['instructions'], subtitle=(item.get('subtitle', '') + f' · WorkBuddy {meta["version"]}').strip(' ·')[:200],
            category=item.get('category', '导入专家')[:64], icon='file-pen',
            tags=_labels(item.get('tags', manifest.get('tags', []))), examples=_labels(item.get('examples', manifest.get('quickPrompts', [])), 2000),
            abilities=['按角色指令处理任务', '按需读取包内技能和资料，使用本系统允许的工具'],
            is_visible=bool(item['is_entry']), is_enabled=enable, is_builtin=False,
            created_by=ctx.member.id, updated_by=ctx.member.id)
        db.add(agent)
        db.flush()
        linked = item.get('skill_keys', [])
        db.add_all([AgentSkill(org_id=ctx.org_id, agent_id=agent.id, skill_id=skills[key].id, position=index)
                   for index, key in enumerate(linked) if key in skills])
    db.flush()
    return {'package': public_package(row), **_definition_refs(db, row), 'warnings': row.warnings,
            'blockers': row.blockers, 'reused': False}


# 从清单字段取出有效标签并限制长度，供目录元数据使用。
def _labels(values, maximum: int = 120) -> list[str]:
    if not isinstance(values, list):
        return []
    labels = []
    for value in values[:12]:
        if isinstance(value, dict):
            value = value.get('zh') or value.get('en') or ''
        if isinstance(value, str) and value.strip():
            labels.append(value.strip()[:maximum])
    return labels


# 固定本次专家执行所需的包身份、角色资源和关联专家，后续包编辑不会改写快照。
def freeze_agent_package(db, agent: Agent) -> dict | None:
    if not agent.package_id:
        return None
    package = own(db, agent.org_id, agent.package_id)
    if package.blockers:
        fail(409, 'CAPABILITY_DEPENDENCIES_UNSUPPORTED', '该实现包仍有未接入的必要依赖')
    peers = db.scalars(select(Agent).where(Agent.org_id == agent.org_id, Agent.package_id == package.id,
        Agent.is_enabled, Agent.deleted_at.is_(None)).order_by(Agent.key))
    role_meta = next((item for item in package.manifest.get('_haigong_import', {}).get('agents', [])
                      if item['source_name'] == agent.source_name), {})
    return {'id': str(package.id), 'name': package.name, 'version': package.version, 'namespace': package.namespace,
        'sha256': package.sha256, 'agent_name': agent.source_name, 'expert_type': package.kind,
        'resources': copy.deepcopy(package.files), 'preload_skills': role_meta.get('preload_skills', []),
        'warnings': list(package.warnings), 'blockers': list(package.blockers),
        'agents': [{'id': str(peer.id), 'key': peer.key, 'name': peer.name, 'source_name': peer.source_name,
                    'instructions': peer.instructions, 'version': peer.version} for peer in peers]}


# 按本技能在包中的路径固定可用文本资源和来源摘要，供后续激活时复用。
def freeze_skill_package(db, skill: Skill) -> dict:
    if not skill.package_id:
        return {}
    package = own(db, skill.org_id, skill.package_id)
    if package.blockers:
        fail(409, 'CAPABILITY_DEPENDENCIES_UNSUPPORTED', '该实现包仍有未接入的必要依赖')
    meta = package.manifest.get('_haigong_import', {})
    item = next((x for x in meta.get('skills', []) if x['source_name'] == skill.source_name), {})
    base_path = item.get('base_path', '')
    resources = {path: value for path, value in package.files.items()
                 if not base_path or path == base_path or path.startswith(base_path.rstrip('/') + '/')}
    return {'package_id': str(package.id), 'package_sha256': package.sha256, 'source_name': skill.source_name,
        'base_path': base_path, 'resources': copy.deepcopy(resources),
        'resource': {'name': package.name, 'version': package.version, 'sha256': package.sha256}}
