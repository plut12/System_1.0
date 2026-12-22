"""Publication and lifecycle of independent text skills."""
import hashlib
import json
from datetime import UTC, datetime
from pathlib import PurePosixPath
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import func, select

from app.core.errors import fail
from app.integrations.models import ModelCallError
from app.models.capability_packages import CapabilityPackage
from app.models.catalog import Skill, SkillRelease
from app.modules.skills import controlled_search, folder_release
from app.modules.skills.contracts_runtime import SkillRuntime, valid_path, validate_schema
from app.services import chat_skills, definition_catalog


def target(db, ctx, ident, *, lock=False):
    definition_catalog.require_admin(db, ctx, 'skills')
    skill = definition_catalog.own(db, Skill, ctx.org_id, ident, lock=lock)
    if not chat_skills.is_public(db, skill):
        fail(404, 'SKILL_NOT_FOUND', '专家包内技能随所属专家发布')
    return skill


def find(db, skill, ident):
    release = db.get(SkillRelease, ident) if ident else None
    return release if release and release.org_id == skill.org_id and release.skill_id == skill.id else None


def own(db, skill, ident):
    release = find(db, skill, ident)
    if not release:
        fail(404, 'SKILL_RELEASE_NOT_FOUND', '技能发布版本不存在')
    return release


def reference(row: SkillRelease) -> dict:
    return {'id': str(row.id), 'no': row.release_no, 'definition_revision': row.definition_revision,
            'digest': row.content_sha256}


def history_item(row: SkillRelease, skill: Skill) -> dict:
    return {**reference(row), 'skill_id': str(row.skill_id), 'active': row.id == skill.active_release_id,
            'created_at': row.created_at, 'revoked_at': row.revoked_at, 'revoke_reason': row.revoke_reason,
            'name': row.snapshot['name'], 'source_version': row.snapshot.get('source_version')}


def snapshot(row: SkillRelease) -> dict:
    hidden = {'_resource_bodies', 'previous_release_id', '_catalog_folder'}
    if row.snapshot.get('_catalog_folder', {}).get('skill_package'):
        # 长规程原文只保留在发布版本中，任务按分段清单读取。
        hidden.add('definition_instructions')
    return {**{key: value for key, value in row.snapshot.items()
               if key not in hidden},
            'release_id': str(row.id), 'release_no': row.release_no, 'sha256': row.content_sha256}


def _runtime(skill):
    try:
        config = SkillRuntime.model_validate(skill.runtime_config) if skill.runtime_config else None
        if not config:
            return None
        if skill.tool_names:
            raise ValueError('使用版本运行配置时，请清除旧工具声明')
        if config.mode == 'stage':
            if skill.stage == 'custom':
                raise ValueError('阶段技能须指定规划、起草或审校阶段')
            return config
        validate_schema(skill.input_schema)
        validate_schema(skill.output_schema)
        if bool(skill.output_schema) != (config.output.kind == 'structured'):
            raise ValueError('只有结构化交付才能配置输出结构，且须提供输出结构')
        fields = skill.input_schema.get('properties', {})
        for key in config.tool_flags.values():
            field = fields.get(key, {})
            if field.get('type') != 'boolean' or field.get('default') is True:
                raise ValueError('可选工具开关须对应布尔字段，默认值不能开启')
        return config
    except (ValueError, ValidationError) as error:
        fail(422, 'SKILL_RUNTIME_INVALID', str(error) if not isinstance(error, ValidationError) else '技能运行配置无效')


def _resources(skill, package, source, paths):
    from app.modules.skills.presets import TECHNICAL_EVIDENCE_KEY
    from app.modules.skills.runtime import ROOT

    files, index = {}, []
    base = source.get('base_path', '')
    if not package and paths and (not skill.is_builtin or skill.key != TECHNICAL_EVIDENCE_KEY):
        fail(422, 'SKILL_RESOURCE_UNAVAILABLE', '技能资源需来自已导入的归档或系统内置包')
    for path in paths:
        archive_path = str(PurePosixPath(base, path)) if base else path
        if package:
            content = package.files.get(archive_path)
        else:
            resource = ROOT / skill.key / path
            content = resource.read_text(encoding='utf-8') if resource.is_file() else None
        if not isinstance(content, str) or not content.strip():
            fail(422, 'SKILL_RESOURCE_UNAVAILABLE', f'资源 {path} 不存在或为空')
        raw = content.encode()
        if len(raw) > 16000:
            fail(422, 'SKILL_RELEASE_BUDGET', f'资源 {path} 超过 16 KB')
        index.append({'path': path, 'archive_path': archive_path, 'size': len(raw),
                      'kind': 'reference' if path.startswith('references/') else 'template',
                      'sha256': hashlib.sha256(raw).hexdigest()})
        if not package:
            files[path] = content
    if sum(record['size'] for record in index) > 48000:
        fail(422, 'SKILL_RELEASE_BUDGET', '本版本的全部可读资源超过 48 KB')
    return index, files


def supports_source(fields, config=None):
    if fields.get('hooks') or fields.get('context') == 'fork' or fields.get('user-invocable') is False:
        return False
    declared = fields.get('allowed-tools') or fields.get('tools') or []
    if isinstance(declared, str):
        declared = [item.strip() for item in declared.split(',') if item.strip()]
    if not declared:
        return True
    if not config or config.mode != 'tool_guided' or not isinstance(declared, list):
        return False
    names = set(config.required_tool_keys + config.optional_tool_keys)
    aliases = {'Read': 'read_file', 'Write': 'save_markdown', 'Glob': 'list_files', 'WebSearch': 'web_search'}
    return all(isinstance(key, str) and aliases.get(key, key) in names for key in declared)


def check_runtime_policy(db, org_id, runtime):
    if runtime.get('mode') != 'tool_guided':
        return
    from app.modules.skills.guided import policy_scope

    required = runtime['required_tool_keys']
    try:
        policy_scope(db, org_id, required, required)
    except ModelCallError as error:
        fail(409, error.code, error.message)


def draft(db, skill, expected_version, *, folder_source: dict | None = None):
    if skill.version != expected_version:
        fail(409, 'DEFINITION_CHANGED', '技能草稿已修改，请重新预览')
    config = _runtime(skill)
    support = chat_skills.support(skill)
    if (not config and not support['chat_available']) or (
            config and (not definition_catalog.package_ready(skill) or not skill.instructions.strip())):
        fail(422, 'SKILL_RELEASE_UNSUPPORTED', support['chat_unavailable_reason'] or '实现包依赖或技能规程不可用')
    package = db.get(CapabilityPackage, skill.package_id) if skill.package_id else None
    folder_bundle = (folder_source or {}).get('skill_package')
    prepared = None
    if folder_bundle and (not package or package.org_id != skill.org_id or package.kind != 'skill'
            or not package.manifest.get('_haigong_import', {}).get('folder_entry')
            or folder_bundle != {'id': str(package.id), 'name': skill.source_name}
            or package.sha256 != folder_source['digest'] or config or skill.tool_names):
        fail(409, 'CATALOG_FOLDER_CHANGED', '技能来源或执行配置已改变，请重新预览')
    data = (chat_skills.freeze(skill) if not config and not folder_bundle else {**chat_skills.metadata(skill),
        'instructions': skill.instructions.strip(), 'required_permissions': list(skill.required_permissions)})
    data.pop('sha256', None)
    data['definition_instructions'] = skill.instructions.strip()
    source = {}
    adapted_search = False
    if package:
        from app.modules.workbuddy.packages import frontmatter
        source = chat_skills.package_skill(package, skill.source_name)
        fields = source.get('source_runtime')
        if fields is None:
            fields, _ = frontmatter(package.files.get(source.get('source_path', 'SKILL.md'), ''))
        if folder_bundle:
            # 目录声明只描述来源。服务器按冻结文本生成只读工具清单，忽略源工具授权。
            prepared = folder_release.plan(data['definition_instructions'], fields, package.files)
            if prepared.blockers:
                fail(422, 'SKILL_RELEASE_UNSUPPORTED', prepared.blockers[0])
            config = prepared.runtime()
            data.update(instructions=prepared.instructions, package_sha256=package.sha256,
                        has_icon=package.manifest['_haigong_import'].get('has_avatar', False))
        else:
            adapted_search = controlled_search.release_adapter(package, skill, fields, config)
            if not supports_source(fields, config) and not adapted_search:
                fail(422, 'SKILL_RELEASE_UNSUPPORTED', '源包需要尚未接入的运行能力')
        data['source_version'] = package.version
        data['examples'] = chat_skills.examples(package, skill.source_name)
    if config:
        from app.modules.agents.loop_tools import TOOL_PERMISSIONS
        index, resource_bodies = ((prepared.index, {}) if prepared
                                  else _resources(skill, package, source, config.resources))
        runtime = config.model_dump(mode='json', exclude_none=True)
        runtime.update(input_schema=skill.input_schema, output_schema=skill.output_schema)
        if adapted_search:
            runtime['adapter'] = controlled_search.ADAPTER
        check_runtime_policy(db, skill.org_id, runtime)
        required = set(data['required_permissions'])
        if config.mode == 'tool_guided':
            required.update({'agents:use', 'skills:use'})
        for key in config.required_tool_keys:
            required.update(TOOL_PERMISSIONS[key])
        if len(data['instructions']) > 16000:
            fail(422, 'SKILL_RELEASE_BUDGET', '工具型或阶段技能规程超过运行预算')
        data.update(runtime=runtime, resource_index=index, _resource_bodies=resource_bodies,
                    required_permissions=sorted(required), chat_available=config.mode == 'tool_guided',
                    chat_unavailable_reason=None if config.mode == 'tool_guided' else '此技能随专家或文稿阶段使用')
    elif not prepared:
        references = chat_skills.markdown_references(data)
        if len(data['instructions']) + len(references) > 32000:
            fail(422, 'SKILL_RELEASE_BUDGET', '技能规程及必读资料超过问答技能的发布上限')
        data.pop('resources', None)
        if references:
            data['instructions'] += '\n\n' + references
    if skill.discovery_config:
        from app.modules.skills.discovery import release_config

        data['discovery'] = release_config(db, skill, config)
    if folder_source is not None:
        data['_catalog_folder'] = folder_source
    checksum = hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    return data, checksum


def resource(db, org_id, saved, path: str) -> dict:
    if not valid_path(path) or not saved.get('release_id'):
        raise ModelCallError('TASK_PACKAGE_RESOURCE_UNAVAILABLE', '请选择当前发布版的清单资源')
    release = db.get(SkillRelease, UUID(saved['release_id']))
    if (not release or release.org_id != org_id or str(release.skill_id) != saved['id']
            or release.revoked_at or release.content_sha256 != saved['sha256']):
        raise ModelCallError('SKILL_RELEASE_REVOKED', '技能资源绑定的发布版本已不可用')
    entry = next((row for row in release.snapshot.get('resource_index', []) if row['path'] == path), None)
    if not entry:
        raise ModelCallError('TASK_PACKAGE_RESOURCE_UNAVAILABLE', '资源不在当前版本清单内')
    if release.package_id:
        package = db.get(CapabilityPackage, release.package_id)
        content = package.files.get(entry['archive_path']) if package and package.org_id == org_id else None
        if isinstance(content, str) and 'start' in entry:
            # 正文分段以去除文档头后的原文为准，其余分段均按原文件的字符偏移读取。
            if entry['archive_path'] == 'SKILL.md':
                content = release.snapshot['definition_instructions']
            content = content[entry['start']:entry['end']]
    else:
        content = release.snapshot.get('_resource_bodies', {}).get(path)
    if not isinstance(content, str):
        raise ModelCallError('TASK_PACKAGE_RESOURCE_UNAVAILABLE', '发布资源已不可用')
    raw = content.encode()
    if len(raw) != entry['size'] or hashlib.sha256(raw).hexdigest() != entry['sha256']:
        raise ModelCallError('TASK_PACKAGE_RESOURCE_UNAVAILABLE', '资源与发布摘要不一致')
    return {key: entry[key] for key in ('path', 'kind', 'size', 'sha256')} | {
        'content': content, 'release_id': str(release.id)}


def publish(db, skill, member, body, *, folder_source: dict | None = None):
    rows = select(SkillRelease).where(SkillRelease.org_id == skill.org_id, SkillRelease.skill_id == skill.id)
    prior = db.scalar(rows.where(SkillRelease.request_id == body.client_request_id))
    if prior:
        if (prior.created_by != member or prior.definition_revision != body.expected_version
                or prior.content_sha256 != body.expected_digest
                or prior.snapshot.get('previous_release_id') != (str(body.expected_active_release_id) if body.expected_active_release_id else None)):
            fail(409, 'SKILL_RELEASE_REQUEST_CONFLICT', '发布请求号已用于其他请求')
        return prior, False
    check_current(skill, body.expected_active_release_id)
    data, checksum = draft(db, skill, body.expected_version, folder_source=folder_source)
    if checksum != body.expected_digest:
        fail(409, 'SKILL_RELEASE_PREVIEW_CHANGED', '技能内容已变化，请重新预览')
    sequence = db.scalar(rows.with_only_columns(func.max(SkillRelease.release_no)))
    data['previous_release_id'] = str(skill.active_release_id) if skill.active_release_id else None
    row = SkillRelease(org_id=skill.org_id, skill_id=skill.id, release_no=(sequence or 0) + 1,
        definition_revision=skill.version, package_id=skill.package_id, snapshot=data, content_sha256=checksum,
        request_id=body.client_request_id, created_by=member)
    db.add(row)
    db.flush()
    skill.uses_releases = True
    skill.active_release_id = row.id
    db.flush()
    return row, True


def check_current(skill, expected):
    if skill.active_release_id != expected:
        fail(409, 'SKILL_ACTIVE_RELEASE_CHANGED', '当前发布版本已变化，请刷新后操作')


def activate(db, skill, release, expected):
    if release.revoked_at:
        fail(409, 'SKILL_RELEASE_REVOKED', '该技能版本已撤回')
    if skill.active_release_id != release.id:
        check_current(skill, expected)
        check_runtime_policy(db, skill.org_id, release.snapshot.get('runtime', {}))
        skill.active_release_id = release.id


def revoke(db, skill, release, expected, member_id, reason, replacement_id):
    if release.revoked_at:
        return False
    check_current(skill, expected)
    if replacement_id:
        if skill.active_release_id != release.id or replacement_id == release.id:
            fail(422, 'SKILL_RELEASE_REPLACEMENT', '仅撤回当前版本时可指定其他替代版本')
        replacement = own(db, skill, replacement_id)
        if replacement.revoked_at:
            fail(409, 'SKILL_RELEASE_REVOKED', '替代版本已撤回')
        check_runtime_policy(db, skill.org_id, replacement.snapshot.get('runtime', {}))
    if skill.active_release_id == release.id:
        skill.active_release_id = replacement_id
    release.revoked_at, release.revoked_by, release.revoke_reason = datetime.now(UTC), member_id, reason
    return True
