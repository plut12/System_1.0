"""管理员在浏览器修订一个专家包。全程在内存处理，保留原件、历史版本和本机文件。"""
import base64
import binascii
import hashlib
import io
from pathlib import PurePosixPath
from uuid import UUID, uuid4
import zipfile

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select

from app.core.errors import fail
from app.models.catalog import Agent, ExpertRelease, Skill
from app.modules.workbuddy import packages as codec
from app.schemas_catalog import AgentIn, AgentPatch
from app.services import capability_packages as packages, definition_catalog as definitions, expert_releases
from app.services.audit import audit


class ContentEdit(BaseModel):
    model_config = ConfigDict(extra='forbid')
    package_id: UUID
    definition: AgentPatch
    texts: dict[str, str] = Field(default_factory=dict, max_length=codec.MAX_MEMBERS)
    assets: dict[str, str] = Field(default_factory=dict, max_length=codec.MAX_MEMBERS)
    preload_enabled: bool | None = None
    copy_key: str | None = Field(default=None, pattern=r'^[a-z][a-z0-9_-]{1,63}$')


class ContentSave(ContentEdit):
    expected_digest: str = Field(pattern=r'^[0-9a-f]{64}$')


def _source(db, ctx, ident, *, lock=False):
    packages.require_management(db, ctx)
    if lock:
        expert_releases.lock_agent(db, ctx.org_id, ident)
    agent = definitions.own(db, Agent, ctx.org_id, ident, lock=lock)
    if not agent.package_id or agent.executor_key != 'workbuddy':
        fail(404, 'AGENT_CONTENT_MISSING', '该智能体没有关联实现包')
    package = packages.own(db, ctx.org_id, agent.package_id)
    meta = package.manifest['_haigong_import']
    entry = next((item for item in meta['agents'] if item['is_entry']), None)
    if not entry:
        fail(409, 'AGENT_CONTENT_MEMBER', '实现包缺少入口角色，请核对原归档')
    if entry['source_name'] != agent.source_name:
        return agent, package, entry, None
    origin = db.scalar(select(ExpertRelease.snapshot['_catalog_folder']).where(
        ExpertRelease.agent_id == ident, ExpertRelease.org_id == ctx.org_id)
        .order_by(ExpertRelease.release_no.desc()).limit(1))
    reason = expert_releases.publish_block_reason(db, agent)
    if not reason and (origin or agent.is_builtin):
        reason = '该定义由目录维护。请通过目录同步更新原件，或另存为独立智能体。'
    return agent, package, entry, reason


def _files(package):
    data = bytes(package.archive_data)
    if hashlib.sha256(data).hexdigest() != package.sha256:
        fail(409, 'AGENT_CONTENT_CHANGED', '实现包校验失败，请重新核对归档')
    _, _, _, files = codec._read_archive(data, collect_bytes=True)
    manifest = next(path for path in files if any(
        path == name or path.endswith('/' + name) for name in codec.MANIFEST_PATHS))
    prefix = codec._manifest_directory(manifest)
    return {path.removeprefix(prefix): raw for path, raw in files.items()}


def _header(text):
    # 正文只在角色指令里编辑。YAML 保留注释、字段顺序和未识别字段。
    lines = text.splitlines()
    if text.startswith('---') and lines[0].strip() == '---':
        end = next(i for i, line in enumerate(lines[1:], 1) if line.strip() == '---')
        return '\n'.join(lines[:end + 1])
    return ''


def _editable(path):
    return not any(codec.PRIVATE_FILE.search(part) or part.lower() == '.env' or part.lower().startswith('.env.')
                   for part in path.split('/'))


def _preload_enabled(package):
    meta = package.manifest['_haigong_import']
    return bool(meta.get('folder_entry') or meta.get('preload_enabled'))


def read(db, ctx, ident):
    agent, package, entry, reason = _source(db, ctx, ident)
    meta = package.manifest['_haigong_import']
    if agent.source_name != entry['source_name']:
        # 包内角色随入口一起修订。只指向同一组织、同一份归档的当前入口，不跨历史包猜测。
        owner = db.scalar(select(Agent).where(Agent.org_id == ctx.org_id, Agent.package_id == package.id,
                          Agent.source_name == entry['source_name'], Agent.deleted_at.is_(None)))
        member_path = next(a['source_path'] for a in meta['agents'] if a['source_name'] == agent.source_name)
        return dict(package_id=package.id, revision=agent.version, member_path=member_path,
                    entry_agent=definitions.public(db, owner) if owner else None)
    files = _files(package)
    roles = {item['source_path']: item['source_name'] for item in meta['agents']}
    skills = {item['source_path']: item['source_name'] for item in meta['skills']}
    avatar = codec.avatar_path(package.manifest)
    picture = codec.avatar_png(bytes(package.archive_data), avatar) if avatar else None
    path = entry['source_path']
    texts = {**package.files, path: _header(package.files[path])}
    return dict(package_id=package.id, revision=agent.version, name=package.name, version=package.version,
                kind=package.kind, entry_path=path, copy_reason=reason, avatar_path=avatar,
                preload_enabled=_preload_enabled(package),
                avatar=base64.b64encode(picture).decode() if picture else None,
                files=[dict(path=p, size=len(raw), text=texts.get(p), role=roles.get(p), skill=skills.get(p))
                       for p, raw in sorted(files.items()) if _editable(p)],
                private_skills=[dict(id=s.id, name=s.name, is_enabled=s.is_enabled, source_name=s.source_name)
                                for s in db.scalars(select(Skill).where(Skill.org_id == ctx.org_id,
                                    Skill.package_id == package.id, Skill.deleted_at.is_(None)).order_by(Skill.key))])


def _rewrite(package, entry, agent, edit):
    files = _files(package)
    if (any(not _editable(p) for p in edit.texts.keys() | edit.assets.keys())
            or edit.texts.keys() - package.files.keys() or edit.assets.keys() - files.keys()
            or edit.assets.keys() & package.files.keys()):
        fail(422, 'AGENT_CONTENT_PATH', '只允许修改当前包内已有文件，请检查文件名和类型')
    if sum(len(s.encode()) for s in edit.texts.values()) > codec.MAX_TOTAL_TEXT_BYTES:
        fail(413, 'PACKAGE_TEXT_TOO_LARGE', '包内文本总量超过 2 MiB')
    for name, value in edit.texts.items():
        files[name] = value.encode()
    path = entry['source_path']
    if path in edit.texts or edit.definition.instructions is not None:
        header = edit.texts.get(path, _header(package.files[path])).strip()
        if header and (codec.frontmatter(header)[1] or not header.startswith('---')):
            fail(422, 'AGENT_CONTENT_HEADER', '入口文件只填写两行 --- 之间的 YAML，正文请在角色指令中修改')
        instructions = agent.instructions if edit.definition.instructions is None else edit.definition.instructions
        files[path] = ((header + '\n\n' if header else '') + instructions + '\n').encode()
    if sum(map(len, edit.assets.values())) > (codec.MAX_ARCHIVE_BYTES * 4 // 3 + 4 * codec.MAX_MEMBERS):
        fail(413, 'PACKAGE_TOO_LARGE', '替换的附件总量超过 16 MiB')
    for name, value in edit.assets.items():
        try:
            files[name] = base64.b64decode(value, validate=True)
        except (binascii.Error, ValueError):
            fail(422, 'AGENT_CONTENT_ASSET', '附件编码无效，请重新选择文件')
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, 'w') as output:
        for name, data in sorted(files.items()):
            # 固定时间戳，预览和提交使用相同的归档摘要。
            output.writestr(zipfile.ZipInfo(name), data, compress_type=zipfile.ZIP_DEFLATED)
    data = archive.getvalue()
    parsed = codec.parse_package(data, 'revision.zip', 'web-' + uuid4().hex[:20])
    info = parsed['package']
    if (info['name'], info['kind'], info['agent_name']) != (package.name, package.kind, agent.source_name):
        fail(422, 'AGENT_CONTENT_IDENTITY', '请保留包名、专家类型和入口标识，显示名称可单独修改')
    meta = package.manifest['_haigong_import']
    for group in ('agents', 'skills'):
        if {a['source_name'] for a in meta[group]} != {a['source_name'] for a in parsed[group]}:
            fail(422, 'AGENT_CONTENT_IDENTITY', '请保留包内角色和技能的标识及声明，避免丢失原有关联和权限约束')
    if parsed['blockers']:
        fail(422, 'AGENT_CONTENT_BLOCKED', ' '.join(parsed['blockers']))
    avatar = codec.avatar_path(parsed['manifest'])
    if avatar and (avatar in edit.assets or avatar != codec.avatar_path(package.manifest)) and not codec.avatar_png(data, avatar):
        fail(422, 'AGENT_CONTENT_AVATAR', '头像需为有效的 PNG、JPEG 或 WebP，最大 1 MiB，边长不超过 2048 像素')
    return data, parsed


def _links(db, ctx, agent, package, values, *, lock):
    # 同一包的成员和私有技能须保持独立权限。单独修订过的依赖不能被归档旧内容覆盖。
    permissions, enabled, links = {}, set(), []
    meta = package.manifest['_haigong_import']
    for model, group in ((Agent, 'agents'), (Skill, 'skills')):
        query = select(model).where(model.org_id == agent.org_id, model.package_id == package.id).order_by(model.id)
        items = db.scalars(query.with_for_update(read=True) if lock else query).all()
        if ({item.source_name for item in items} != {item['source_name'] for item in meta[group]}
                or any(item.id != agent.id and (item.version != 1 or item.deleted_at) for item in items)):
            fail(409, 'AGENT_DEPENDENCY_CHANGED', '包内角色或技能已单独修订，请先核对依赖，避免覆盖')
        enabled.update(item.is_enabled for item in items if item.id != agent.id)
        if model is Skill:
            permissions = {s.source_name: s.required_permissions for s in items}
    if len(enabled) > 1:
        fail(409, 'AGENT_DEPENDENCY_CHANGED', '私有依赖启用状态不一致，不能统一重建')
    for skill in definitions.validate_links(db, ctx, agent, values):
        links.append(skill.source_name if skill.package_id == package.id else skill)
    return links, permissions, False not in enabled


def revise(db, ctx, ident, edit: ContentEdit, request=None):
    saving = request is not None
    agent, package, entry, reason = _source(db, ctx, ident, lock=saving)
    if entry['source_name'] != agent.source_name:
        fail(409, 'AGENT_CONTENT_MEMBER', '请通过入口智能体修订包内角色')
    if edit.package_id != package.id or edit.definition.expected_version != agent.version:
        fail(409, 'DEFINITION_CHANGED', '定义或源包已变更，请重新打开核对')
    if reason and not edit.copy_key:
        fail(409, 'AGENT_CONTENT_MANAGED', reason)
    if edit.copy_key and db.scalar(select(Agent.id).where(Agent.org_id == ctx.org_id, Agent.key == edit.copy_key)):
        fail(409, 'AGENT_CONTENT_DUPLICATE', '副本标识已存在，请更换')
    updates = edit.definition.model_dump(exclude_unset=True, exclude={'expected_version'})
    if (updates.get('key', agent.key) != agent.key or updates.get('executor_key', 'workbuddy') != 'workbuddy'
            or updates.get('executor_version', agent.executor_version) != agent.executor_version):
        fail(422, 'AGENT_CONTENT_IDENTITY', '请保留原标识和通用执行流程')
    data, parsed = _rewrite(package, entry, agent, edit)
    new_entry = next(item for item in parsed['agents'] if item['is_entry'])
    previous = packages.agent_presentation(entry, {'version': package.version}, package.manifest)
    proposed = packages.agent_presentation(new_entry, parsed['package'], parsed['manifest'])
    # 独立维护的展示字段优先。只有仍与原包一致的字段才跟随源文件变化。
    values = {key: getattr(agent, key) for key in AgentIn.model_fields if key != 'skill_ids'}
    values['skill_ids'] = [s.id for s in definitions.linked(db, agent)]
    warnings = list(parsed['warnings'])
    for key, value in proposed.items():
        if value != previous[key]:
            if values[key] == previous[key] and key not in updates:
                values[key] = value
            elif updates.get(key, values[key]) != value:
                warnings.append('源文件和表单均有调整，卡片优先保留表单内容。')
    values.update(updates)
    if edit.copy_key:
        values.update(key=edit.copy_key, is_enabled=False, is_visible=False)
    try:
        definition = AgentIn.model_validate(values)
        values = definition.model_dump()
    except ValidationError:
        fail(422, 'INVALID_DEFINITION', '请检查名称、分类、标签、示例和指令的长度')
    if entry['source_path'] in edit.texts or 'instructions' in updates:
        if new_entry['instructions'] != values['instructions']:
            fail(422, 'AGENT_CONTENT_HEADER', '入口正文不能被解析为 YAML，请保留有效的文件头')
    links, permissions, enable = _links(db, ctx, agent, package, values, lock=saving)
    linked_names = {item for item in links if isinstance(item, str)}
    preload_enabled = _preload_enabled(package) if edit.preload_enabled is None else edit.preload_enabled
    preloads = definitions.check_role_preloads(parsed['agents'], linked_names, preload_enabled)
    sizes = {s['source_name']: len(s['instructions']) for s in parsed['skills']}
    if any(sum(sizes[name] for name in names) > expert_releases.MEMBER_METHOD_LIMIT for names in preloads.values()):
        fail(422, 'AGENT_PRELOAD_LIMIT', '单个角色的预载技能合计不能超过 24000 字，请拆分为参考资料或调整文件头')
    if preload_enabled and not preloads:
        warnings.append('角色文件头未声明 skills，本次不会预载技能。')
    digest = expert_releases.digest({
        'agent': str(agent.id), 'version': agent.version, 'package': str(package.id),
        'release': str(agent.published_release_id), 'archive': parsed['package']['sha256'],
        'definition': definition.model_dump(mode='json'),
        'dependencies': [s if isinstance(s, str) else [str(s.id), s.version, str(s.active_release_id)] for s in links],
        'permissions': permissions, 'enable': enable, 'preload_enabled': preload_enabled,
    })
    if not saving:
        return dict(digest=digest, name=values['name'], version=parsed['package']['version'],
                    card={field: values[field] for field in proposed}, warnings=list(dict.fromkeys(warnings)),
                    skills=[s['name'] for s in parsed['skills']], preloads=preloads,
                    members=parsed['manifest'].get('teamInfo', {}).get('memberAgents', [])
                    if package.kind == 'team' else [])
    if digest != edit.expected_digest:
        fail(409, 'AGENT_CONTENT_CHANGED', '预览后定义、文件或依赖发生变化，请重新核对')
    new_entry['key'] = values['key']
    _, result = packages._store_package(db, ctx, parsed, data, PurePosixPath(package.name).name + '.zip',
        enable=enable, target=None if edit.copy_key else agent, entry_links=links, private_permissions=permissions,
        preload_enabled=preload_enabled)
    for key, value in values.items():
        if key != 'skill_ids':
            setattr(result, key, value)
    db.flush()
    audit(db, ctx, request, 'agents.content.copied' if edit.copy_key else 'agents.content.updated',
          'agent', result.id, {'version': result.version, 'source': str(package.id), 'package': str(result.package_id),
                              'fields': sorted(updates), 'file_count': len(edit.texts) + len(edit.assets)})
    return definitions.public(db, result)
