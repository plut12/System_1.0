"""将预览确认的归档导入为组织级专家和技能定义，并固定运行所需的包内容。"""
import copy
import hashlib
from pathlib import PurePosixPath
from uuid import UUID, uuid4

from sqlalchemy import delete, select, text

from app.core.errors import fail
from app.models.capability_packages import CapabilityPackage
from app.models.catalog import Agent, AgentSkill, Skill
from app.modules.workbuddy.packages import avatar_path, localized, parse_package
from app.services import definition_catalog as definitions


# 通过目录的管理员检查确认当前用户可以管理导入能力包。
def require_management(db, ctx, *, skill_only=False) -> None:
    if not skill_only:
        definitions.require_admin(db, ctx, 'agents')
    definitions.require_admin(db, ctx, 'skills')


# 返回可对外展示的包标识、版本和来源信息，不包含归档字节。
def public_package(row: CapabilityPackage) -> dict:
    return {'id': str(row.id), 'name': row.name, 'version': row.version, 'namespace': row.namespace,
        'sha256': row.sha256, 'kind': row.kind, 'warnings': row.warnings, 'blockers': row.blockers,
        'filename': row.filename, 'created_at': row.created_at,
        **({'source_id': f'workbuddy-skill:{row.name}'} if row.kind == 'skill' else {})}


def catalog_presentation(package: CapabilityPackage, source_name: str | None, card: dict) -> dict:
    manifest = package.manifest
    source = next((item for item in manifest.get('_haigong_import', {}).get('agents', [])
                   if item.get('source_name') == source_name), {})
    category = {'02-Engineering': '工程开发', '06-ContentCreative': '内容创作',
                '15-Education': '教育学习', '15-BackToSchool': '教育学习'}.get(card['category'])
    description = card['description']
    if description in ('', source.get('description')):
        description = localized(manifest.get('displayDescription'), description)[:2000]
    return {'alias': localized(manifest.get('displayName'))[:96],
            'author': localized((manifest.get('author') or {}).get('name')
                                if isinstance(manifest.get('author'), dict) else manifest.get('author'))[:96],
            'source_version': package.version, 'source_name': source_name,
            'category_label': category or ('导入专家' if card['category'].split('-')[0].isdigit() else card['category']),
            'has_avatar': manifest.get('_haigong_import', {}).get('has_avatar', avatar_path(manifest) is not None),
            'description': description}


# 将解析出的包和定义投影为预览数据，标记与组织现有包的冲突。
def _preview(parsed: dict, existing: CapabilityPackage | None = None) -> dict:
    return {'package': {**parsed['package'], 'existing': public_package(existing) if existing else None,
                        'conflict': bool(existing and existing.sha256 != parsed['package']['sha256'])},
        'agents': [{k: v for k, v in row.items() if k not in {'instructions'}} for row in parsed['agents']],
        'skills': [{k: v for k, v in row.items() if k not in {'instructions'}} for row in parsed['skills']],
        'warnings': parsed['warnings'], 'blockers': parsed['blockers'], 'supported': parsed['supported']}


# 校验管理员身份后在内存解析归档，查询同名包并返回预览，全程不写入定义。
def _update_namespace(ident: UUID, data: bytes) -> str:
    return 'rev-' + hashlib.sha256(ident.bytes + data).hexdigest()[:20]


def _update_target(db, ctx, ident: UUID, parsed: dict, *, lock=False) -> Agent:
    from app.services.expert_releases import require_manual_release
    row = definitions.own(db, Agent, ctx.org_id, ident, lock=lock)
    require_manual_release(db, row)
    entry = next((item for item in parsed['agents'] if item['is_entry']), None)
    source = own(db, ctx.org_id, row.package_id) if row.package_id else None
    if (not entry or not source or row.executor_key != 'workbuddy' or not row.published_release_id
            or entry['source_name'] != row.source_name or parsed['package']['name'] != source.name
            or parsed['package']['kind'] != source.kind):
        fail(409, 'CAPABILITY_UPGRADE_TARGET', '新版归档需匹配已发布专家的来源包名、类型和入口角色')
    return row


def _skill_update_target(db, ctx, ident, parsed, *, lock=False):
    from app.services.skill_releases import target
    row = target(db, ctx, ident, lock=lock)
    source = own(db, ctx.org_id, row.package_id) if row.package_id else None
    if (not source or not row.uses_releases or parsed['package']['kind'] != 'skill'
            or parsed['package']['name'] != source.name or len(parsed['skills']) != 1
            or parsed['skills'][0]['source_name'] != row.source_name):
        fail(409, 'CAPABILITY_UPGRADE_TARGET', '修订须匹配纳入发布管理的独立技能来源和入口')
    return row


def _target_id(agent_id, skill_id):
    if agent_id and skill_id:
        fail(422, 'CAPABILITY_UPGRADE_TARGET', '一次只能更新一个技能或专家')
    return agent_id or skill_id


def source_skill(db, org_id, name: str, market_source: dict | None = None):
    origin = CapabilityPackage.manifest['_haigong_import']['market_source']
    source = (origin['provider'].as_string() == market_source['provider']) & (
        origin['slug'].as_string() == market_source['slug']) if market_source else (
        origin['provider'].as_string().is_(None) & (CapabilityPackage.name == name)
        & CapabilityPackage.manifest['_haigong_import']['folder_entry'].as_boolean().is_not(True))
    return db.execute(select(Skill, CapabilityPackage).join(CapabilityPackage, Skill.package_id == CapabilityPackage.id)
        .where(Skill.org_id == org_id, CapabilityPackage.org_id == org_id, CapabilityPackage.kind == 'skill',
               source, Skill.deleted_at.is_(None)).order_by(Skill.created_at, Skill.id).limit(1)).first()


def preview(db, ctx, data: bytes, filename: str, namespace: str | None = None,
            target_agent_id: UUID | None = None, expected_version: int | None = None,
            target_skill_id: UUID | None = None, *, market_source: dict | None = None) -> dict:
    require_management(db, ctx, skill_only=not target_agent_id)
    if ident := _target_id(target_agent_id, target_skill_id):
        namespace = _update_namespace(ident, data)
    parsed = parse_package(data, filename, namespace)
    require_market_skill(parsed, market_source)
    if parsed['package']['kind'] != 'skill' and not target_agent_id:
        require_management(db, ctx)
    existing = db.scalar(select(CapabilityPackage).where(CapabilityPackage.org_id == ctx.org_id,
        CapabilityPackage.namespace == parsed['package']['namespace']))
    result = _preview(parsed, existing)
    if parsed['package']['kind'] == 'skill':
        meta = parsed['package']
        result['package']['source_id'] = f'workbuddy-skill:{meta["name"]}'
        if not ident and (source := source_skill(db, ctx.org_id, meta['name'], market_source)):
            skill, package = source
            result['source_match'] = {'skill_id': str(skill.id), 'expected_version': skill.version,
                                      'same_archive': package.sha256 == meta['sha256'], 'source_version': package.version,
                                      'upgrade_available': skill.uses_releases}
    if ident:
        target = (_skill_update_target if target_skill_id else _update_target)(db, ctx, ident, parsed)
        if target.version != expected_version:
            fail(409, 'DEFINITION_CHANGED', '目标定义已修改，请刷新后重新预览')
        previous = own(db, ctx.org_id, target.package_id)
        previous_paths, next_paths = set(previous.files), set(parsed['files'])
        active = target.active_release_id if target_skill_id else target.published_release_id
        result['update_target'] = {'id': str(target.id), 'key': target.key, 'expected_version': target.version,
            'kind': 'skill' if target_skill_id else 'agent',
            'previous_source_version': previous.version, 'current_release_id': str(active) if active else None,
            'added_text_files': len(next_paths - previous_paths), 'removed_text_files': len(previous_paths - next_paths),
            'changed_text_files': sum(previous.files[path] != parsed['files'][path] for path in previous_paths & next_paths)}
    return result


def require_market_skill(parsed: dict, market_source: dict | None) -> None:
    if market_source and (parsed['package']['kind'] != 'skill' or len(parsed['skills']) != 1):
        fail(422, 'SKILLHUB_PACKAGE_UNSUPPORTED', 'SkillHub 导入需要包含一个独立 Skill 的归档')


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
                   expected_sha256: str, enable: bool = True, target_agent_id: UUID | None = None,
                   expected_version: int | None = None, target_skill_id: UUID | None = None, skill_draft: bool = False,
                   *, market_source: dict | None = None) -> dict:
    require_management(db, ctx, skill_only=not target_agent_id)
    target = None
    if ident := _target_id(target_agent_id, target_skill_id):
        namespace = _update_namespace(ident, data)
    parsed = parse_package(data, filename, namespace)
    require_market_skill(parsed, market_source)
    meta = parsed['package']
    if meta['kind'] != 'skill' and not target_agent_id:
        require_management(db, ctx)
    if skill_draft and (ident or meta['kind'] != 'skill'):
        fail(422, 'CAPABILITY_UPGRADE_TARGET', '只有首次导入独立技能包可以创建技能草稿')
    if expected_sha256 != meta['sha256']:
        fail(409, 'CAPABILITY_PACKAGE_CHANGED', '上传内容与预览不同，请重新预览')
    if meta['kind'] == 'skill' and not ident:
        source_key = f'{market_source["provider"]}:{market_source["slug"]}' if market_source else meta['name']
        db.execute(text('SELECT pg_advisory_xact_lock(hashtextextended(:scope, 0))'),
                   {'scope': f'workbuddy-skill:{ctx.org_id}:{source_key}'})
        if source := source_skill(db, ctx.org_id, meta['name'], market_source):
            prior_skill, prior_package = source
            if prior_package.sha256 != meta['sha256']:
                fail(409, 'CAPABILITY_SKILL_SOURCE_CONFLICT', '此来源已关联技能，请指定原技能预览升级')
            return {'package': public_package(prior_package), **_definition_refs(db, prior_package),
                    'warnings': prior_package.warnings, 'blockers': prior_package.blockers, 'reused': True,
                    'target_skill_id': str(prior_skill.id), 'target_agent_id': None}
    if target_agent_id:
        from app.services.expert_releases import lock_agent
        lock_agent(db, ctx.org_id, target_agent_id)
        target = _update_target(db, ctx, target_agent_id, parsed, lock=True)
    elif target_skill_id:
        target = _skill_update_target(db, ctx, target_skill_id, parsed, lock=True)
    # 即使尚无对应包记录，也按组织和命名空间串行处理同名导入。
    db.execute(text('SELECT pg_advisory_xact_lock(hashtextextended(:scope, 0))'),
               {'scope': f'capability-package:{ctx.org_id}:{meta["namespace"]}'})
    existing = db.scalar(select(CapabilityPackage).where(CapabilityPackage.org_id == ctx.org_id,
        CapabilityPackage.namespace == meta['namespace']).with_for_update())
    if existing:
        if existing.sha256 != meta['sha256']:
            fail(409, 'CAPABILITY_PACKAGE_CONFLICT', '该命名空间已有不同内容，请使用新命名空间保留旧版本')
        if target and existing.manifest.get('_haigong_import', {}).get('update_target') != {
                'id': str(target.id), 'expected_version': expected_version}:
            fail(409, 'CAPABILITY_UPGRADE_ALREADY_IMPORTED', '此归档已作为修订导入，请查看既有版本')
        return {'package': public_package(existing), **_definition_refs(db, existing),
                'warnings': existing.warnings, 'blockers': existing.blockers, 'reused': True,
                'target_agent_id': str(target_agent_id) if target_agent_id else None,
                'target_skill_id': str(target_skill_id) if target_skill_id else None}
    if target and target.version != expected_version:
        fail(409, 'DEFINITION_CHANGED', '目标定义已修改，请重新预览')
    if not target_skill_id and (enable or target) and parsed['blockers']:
        fail(422, 'CAPABILITY_DEPENDENCIES_UNSUPPORTED', '实现包有未接入的必要依赖，只能先导入为停用状态')
    if target:
        enable = True
    for model, key in [(Agent, 'agents'), (Skill, 'skills')]:
        names = [item['key'] for item in parsed[key]]
        if names and not target_skill_id and db.scalar(select(model.id).where(model.org_id == ctx.org_id, model.key.in_(names)).limit(1)):
            fail(409, 'CAPABILITY_DEFINITION_CONFLICT', '生成的定义标识已存在，请选择其他命名空间')
    row, _ = _store_package(db, ctx, parsed, data, filename, enable=enable, target=target,
                            skill_draft=skill_draft, market_source=market_source)
    return {'package': public_package(row), **_definition_refs(db, row), 'warnings': row.warnings,
            'blockers': row.blockers, 'reused': False, 'target_agent_id': str(target_agent_id) if target_agent_id else None,
            'target_skill_id': str(target_skill_id) if target_skill_id else None}


def store_folder_skill(db, ctx, source, current: Skill | None) -> Skill:
    """稳定目录 key 决定公共技能身份，包名相同的独立目录可以分开升版。"""
    bundle = source.skill_package
    revision = current.version + 1 if current else 1
    seed = f'skill:{source.key}:{revision}:{source.digest}'.encode()
    namespace = 'dir-' + hashlib.sha256(seed).hexdigest()[:20]
    filename = f'{source.key}.zip'
    parsed = parse_package(bundle.archive, filename, namespace, folder_skill=True)
    if (parsed['package']['sha256'] != source.digest or parsed['package']['kind'] != 'skill'
            or len(parsed['skills']) != 1 or parsed['blockers'] or bundle.parsed['blockers']):
        fail(409, 'CATALOG_FOLDER_CHANGED', '独立技能包或依赖已变化，请重新预览')
    item = parsed['skills'][0]
    item['key'] = source.key
    parsed['warnings'] = list(dict.fromkeys(parsed['warnings'] + bundle.parsed['warnings']))
    _, skill = _store_package(db, ctx, parsed, bundle.archive, filename, enable=True, target=current,
                              folder_entry=True, skill_draft=True)
    return skill


def store_folder_plugin(db, ctx, source, current: Agent | None, public_skills: list[Skill], *,
                        private_permissions: dict[str, list[str]] | None = None) -> Agent:
    """目录发布已锁定入口、核对来源和整批摘要。每次修订独立保存包内成员和技能。"""
    plugin = source.plugin
    if not plugin or plugin.parsed['blockers']:
        fail(409, 'CATALOG_FOLDER_CHANGED', '插件未通过预览，请重新检查目录')
    revision = current.version + 1 if current else 1
    # 同一目录从 A 到 B 再回到 A 时，历史会话仍指向各自原始的成员和资源。
    seed = f'{source.key}:{revision}:{source.digest}'.encode()
    namespace = 'dir-' + hashlib.sha256(seed).hexdigest()[:20]
    filename = f'{source.key}.zip'
    parsed = parse_package(plugin.archive, filename, namespace)
    if parsed['package']['sha256'] != source.digest or parsed['blockers']:
        fail(409, 'CATALOG_FOLDER_CHANGED', '插件内容已变化，请重新预览')
    entry = next(item for item in parsed['agents'] if item['is_entry'])
    entry['key'] = source.key
    _, agent = _store_package(db, ctx, parsed, plugin.archive, filename, enable=True, target=current,
                              folder_entry=True, public_skills=public_skills, private_permissions=private_permissions)
    return agent


def _store_package(db, ctx, parsed, data, filename, *, enable, target=None, skill_draft=False,
                   market_source=None, folder_entry=False, public_skills=(), private_permissions=None,
                   entry_links=None, preload_enabled=False):
    """归档导入与目录发布共用相同的包、角色、技能和资源映射。由调用方校验来源及权限。"""
    meta = parsed['package']
    entry = None
    manifest = copy.deepcopy(parsed['manifest'])
    # 将来源元数据与可编辑的目录指令分开存储。
    manifest['_haigong_import'] = {'agents': [{k: v for k, v in item.items() if k != 'instructions'} for item in parsed['agents']],
        'skills': [{k: v for k, v in item.items() if k != 'instructions'} for item in parsed['skills']],
        'file_count': meta['file_count'], 'archive_bytes': meta['archive_bytes'], 'has_avatar': parsed['has_avatar']}
    if folder_entry:
        manifest['_haigong_import']['folder_entry'] = True
    if preload_enabled:
        # 网页修订单独记录预载选择，不获得目录或内置专家包身份。
        manifest['_haigong_import']['preload_enabled'] = True
    if market_source:
        manifest['_haigong_import']['market_source'] = market_source
    if target:
        manifest['_haigong_import']['update_target'] = {'id': str(target.id), 'expected_version': target.version}
    row = CapabilityPackage(id=uuid4(), org_id=ctx.org_id, namespace=meta['namespace'], name=meta['name'],
        version=meta['version'], kind=meta['kind'], sha256=meta['sha256'], filename=PurePosixPath(filename.replace('\\', '/')).name[:160],
        manifest=manifest, files=parsed['files'], warnings=parsed['warnings'], blockers=parsed['blockers'],
        archive_data=data, created_by=ctx.member.id)
    db.add(row)
    db.flush()
    skills = {}
    for item in parsed['skills']:
        if isinstance(target, Skill):
            target.package_id = row.id
            target.source_name = item['source_name']
            target.instructions = item['instructions']
            target.name, target.description = item['name'][:64], item['description'][:2000]
            target.version += 1
            target.updated_by = ctx.member.id
            continue
        skill = Skill(id=uuid4(), org_id=ctx.org_id, key=item['key'], source_name=item['source_name'],
            package_id=row.id, name=item['name'][:64], description=item['description'][:2000], instructions=item['instructions'],
            stage='custom', is_visible=meta['kind'] == 'skill', is_enabled=enable, is_builtin=False,
            uses_releases=skill_draft,
            created_by=ctx.member.id, updated_by=ctx.member.id, tool_names=[],
            required_permissions=(private_permissions or {}).get(item['source_name'], []))
        db.add(skill)
        skills[item['key']] = skill
    db.flush()
    if folder_entry and meta['kind'] == 'skill':
        return row, target if target is not None else skills[parsed['skills'][0]['key']]
    for item in parsed['agents']:
        presentation = agent_presentation(item, meta, manifest)
        if target and item['is_entry']:
            agent = target
            agent.version += 1
            agent.updated_by = ctx.member.id
            # 手工导入修订沿用管理员编辑过的卡片，目录发布则以本次清单为准。
            if folder_entry:
                for field, value in presentation.items():
                    setattr(agent, field, value)
            db.execute(delete(AgentSkill).where(AgentSkill.org_id == ctx.org_id, AgentSkill.agent_id == agent.id))
        else:
            agent = Agent(id=uuid4(), org_id=ctx.org_id, key=item['key'], executor_key='workbuddy',
                executor_version=1, is_visible=bool(item['is_entry']), is_enabled=enable, is_builtin=False,
                created_by=ctx.member.id, updated_by=ctx.member.id, **presentation)
            db.add(agent)
        agent.source_name = item['source_name']
        agent.package_id = row.id
        agent.instructions = item['instructions']
        db.flush()
        linked = [skills[key] for key in item['skill_keys']]
        if item['is_entry']:
            entry = agent
            if entry_links is not None:
                # 网页修订保留管理员选择的顺序，用来源名称将旧包内技能映射至新副本。
                private = {skill.source_name: skill for skill in skills.values()}
                linked = [private[link] if isinstance(link, str) else link for link in entry_links]
            else:
                linked.extend(public_skills)
        db.add_all(AgentSkill(org_id=ctx.org_id, agent_id=agent.id, skill_id=skill.id, position=index)
                   for index, skill in enumerate(linked))
    db.flush()
    return row, entry


def agent_presentation(item, meta, manifest):
    return dict(name=item['name'][:64], description=item['description'][:2000],
                subtitle=(item.get('subtitle', '') + f' · WorkBuddy {meta["version"]}').strip(' ·')[:200],
                category=item.get('category', '导入专家')[:64], icon='file-pen',
                tags=_labels(item.get('tags', manifest.get('tags', []))),
                examples=_labels(item.get('examples', manifest.get('quickPrompts', [])), 2000),
                abilities=['按角色指令处理任务', '按需读取包内技能和资料，使用本系统允许的工具'])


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
    meta = package.manifest.get('_haigong_import', {})
    role_meta = next((item for item in meta.get('agents', [])
                      if item['source_name'] == agent.source_name), {})
    # 仅固定名称。每份规程只保存在技能快照中，避免按成员重复复制正文。
    preloads = {item['source_name']: list(dict.fromkeys(item['preload_skills']))
                for item in meta.get('agents', []) if item.get('preload_skills')} if (
                    meta.get('folder_entry') or meta.get('preload_enabled')) else {}
    members = (package.manifest.get('teamInfo') or {}).get('memberAgents') or []
    return {'id': str(package.id), 'name': package.name, 'version': package.version, 'namespace': package.namespace,
        'sha256': package.sha256, 'agent_name': agent.source_name, 'expert_type': package.kind,
        'resources': copy.deepcopy(package.files), 'preload_skills': role_meta.get('preload_skills', []), 'member_names': members,
        **({'role_preloads': preloads} if preloads else {}),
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
