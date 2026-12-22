"""Organization-scoped workspaces for directly imported ZIP experts. Never scan unbound folders."""
import asyncio
from dataclasses import replace
import hashlib
import io
import json
import logging
from pathlib import Path, PureWindowsPath
import socket
import struct
from uuid import UUID, uuid4
import zipfile

from fastapi.encoders import jsonable_encoder
from sqlalchemy import func, or_, select, text
from starlette.exceptions import HTTPException

from app.core.config import get_settings
from app.core.db import SessionFactory, set_org
from app.core.errors import fail
from app.models.capability_packages import CapabilityPackage as Package, ImportedExpertFolder as Folder
from app.models.catalog import Agent, Skill, ExpertRelease
from app.modules import zip_folders as disk
from app.services import capability_packages as packages, definition_catalog as definitions, expert_releases as releases
from app.services.audit import audit

ERRORS = {'conflict': '目标目录已有文件或原定义已变化，请核对后生成独立副本',
          'failed': '本机写入未完成，请检查磁盘、挂载和写入进程后重试',
          'unsupported': '此包含本机目录不支持的路径或配置，数据库原包已保留'}
FIELDS = ('name', 'description', 'subtitle', 'category', 'tags', 'examples', 'abilities', 'icon', 'instructions')


def configured(org):
    settings = get_settings()
    return str(org) == settings.zip_folders_org and bool(settings.zip_folders_plugins)


def root(org):
    if not configured(org):
        fail(409, 'ZIP_FOLDER_OFF', '本组织尚未配置 ZIP 专家本机目录')
    path = Path(get_settings().zip_folders_plugins)
    if not path.is_absolute() or '..' in path.parts or path.name != 'plugins' or path.parent.name != str(org):
        fail(503, 'ZIP_FOLDER_MOUNT', '组织目录挂载无效')
    return path


def display(org, key):
    if not configured(org):
        return ''
    host = get_settings().zip_folders_host_plugins
    base = PureWindowsPath(host) if host else root(org)
    if not base.is_absolute() or base.name != 'plugins' or base.parent.name != str(org) or '..' in base.parts:
        fail(503, 'ZIP_FOLDER_MOUNT', '组织主机路径无效')
    return str(base / key)


def changed(message='本地文件或后台定义已变化，请重新预览'):
    fail(409, 'ZIP_FOLDER_CHANGED', message)


def _entries(org):
    return (select(Agent, Package, Folder)
            .join(Package, (Package.org_id == Agent.org_id) & (Package.id == Agent.package_id))
            .outerjoin(Folder, (Folder.org_id == Agent.org_id) & (Folder.agent_id == Agent.id))
            .where(Agent.org_id == org, Agent.deleted_at.is_(None), ~Agent.is_builtin,
                   Agent.executor_key == 'workbuddy', Package.kind.in_(('agent', 'team')),
                   or_(Folder.id.is_not(None),
                       (Package.manifest['_haigong_import']['folder_entry'].as_boolean().is_not(True)
                        & (func.substr(Package.archive_data, 1, 2) == b'PK')))))


def _entry(agent, package):
    return any(a.get('is_entry') and a['source_name'] == agent.source_name
               for a in package.manifest.get('_haigong_import', {}).get('agents', []))


def get(db, org, ident, *, lock=False):
    if lock:
        releases.lock_agent(db, org, ident)
    q = _entries(org).where(Agent.id == ident).execution_options(populate_existing=True)
    row = db.execute(q.with_for_update(of=Agent) if lock else q).first()
    if not row or not _entry(*row[:2]):
        fail(404, 'ZIP_FOLDER_UNKNOWN', '未找到本组织的 ZIP 导入专家入口')
    return row


def describe(org, agent, package, folder):
    key = folder.folder_key if folder else package.namespace
    return dict(agent_id=str(agent.id), name=agent.name, key=key, package=package.name, version=package.version,
                package_id=str(package.id), original_id=str(folder.original_package_id if folder else package.id),
                enabled=agent.is_enabled, published=bool(agent.published_release_id), directory=display(org, key),
                state=folder.state if folder else ('unbound' if configured(org) else 'off'),
                error=ERRORS.get(folder.error, '') if folder else '', kind=package.kind,
                revision=agent.version, needs_copy=bool(folder and folder.base_package_id != package.id))


def editor_ids(db, org, ids):
    return {a.id for a, p, _ in db.execute(_entries(org).where(Agent.id.in_(ids))) if _entry(a, p)}


def listing(db, org, ident, page, limit):
    q = _entries(org)
    if ident:
        q = q.where(Agent.id == ident)
    rows = [row for row in db.execute(q.order_by(Agent.created_at.desc(), Agent.id)) if _entry(*row[:2])]
    return dict(total=len(rows), items=[describe(org, *r) for r in rows[(page-1)*limit:page*limit]])


def snapshot(db, agent):
    linked = definitions.linked(db, agent)
    current = db.get(ExpertRelease, agent.published_release_id) if agent.published_release_id else None
    return jsonable_encoder(dict(version=agent.version, package=agent.package_id, role=agent.source_name,
        enabled=agent.is_enabled, visible=agent.is_visible, release=agent.published_release_id,
        revoked=bool(current and current.revoked_at), fields={k: getattr(agent, k) for k in FIELDS},
        skills=[dict(id=s.id, version=s.version, enabled=s.is_enabled, package=s.package_id,
                     permissions=s.required_permissions, release=s.active_release_id) for s in linked]))


def _key(db, org, agent, package, alternate=False):
    candidate = package.namespace
    if alternate or db.scalar(select(Folder.id).where(Folder.org_id == org, Folder.folder_key == candidate)):
        candidate += '-' + agent.id.hex[:10]
    disk.disk().parts(candidate)
    return candidate


def _bytes(package):
    data = bytes(package.archive_data)
    if hashlib.sha256(data).hexdigest() != package.sha256:
        changed('数据库归档校验失败，请检查原包')
    return disk.contents(data)


def enqueue(db, agent, package, *, previous=None, key=None):
    """The insert commits with the import. The writer cannot see rolled back jobs."""
    org = agent.org_id
    if not configured(org) or not _entry(agent, package):
        return None
    definition = snapshot(db, agent)
    state, error, tree = 'queued', '', ''
    try:
        key = key or _key(db, org, agent, package)
        tree = disk.digest(_bytes(package))
    except (HTTPException, disk.disk().UnsafePath):
        key = key or ('zip-' + agent.id.hex)
        state, error = 'failed', 'unsupported'
    if previous is None:
        previous = Folder(org_id=org, agent_id=agent.id, original_package_id=package.id,
                          initial_definition=definition)
        db.add(previous)
    previous.folder_key, previous.base_package_id = key, package.id
    previous.job_id, previous.baseline, previous.tree_digest = uuid4(), definition, tree
    previous.state, previous.error = state, error
    db.flush()
    return previous


def imported(db, org, result, data):
    if result['package']['kind'] == 'skill' or not zipfile.is_zipfile(io.BytesIO(data)):
        return
    package = packages.own(db, org, UUID(result['package']['id']))
    if package.manifest.get('_haigong_import', {}).get('folder_entry'):
        return
    for entry in result['agents']:
        agent = db.get(Agent, UUID(entry['id']))
        if not agent or agent.deleted_at or not _entry(agent, package):
            continue
        folder = db.scalar(select(Folder).where(Folder.org_id == org, Folder.agent_id == agent.id))
        if not folder and not result['reused']:
            folder = enqueue(db, agent, package)
        result['local_folder'] = describe(org, agent, package, folder)
        return


def prepare(db, org, ids, expected=None, *, copy=False):
    """Preview by default. A confirmed recovery always uses a fresh path and leaves all old files intact."""
    root(org)
    if expected:
        db.execute(text('select pg_advisory_xact_lock(hashtextextended(:key,0))'), {'key': 'zip-folders:'+str(org)})
    rows, items = [], []
    for ident in sorted(set(ids)):
        agent, package, folder = get(db, org, ident)
        item = describe(org, agent, package, folder)
        if folder and not copy:
            item['action'] = 'skip'
        else:
            candidate = _key(db, org, agent, package, alternate=bool(folder))
            if folder:
                candidate += '-' + releases.digest([str(folder.job_id), package.sha256])[:8]
            files = _bytes(package)
            item.update(action='copy' if folder else 'create', key=candidate, directory=display(org, candidate),
                        file_count=len(files), sha256=package.sha256, definition=releases.digest(snapshot(db, agent)))
            if (root(org)/candidate).exists():
                changed('目标目录已存在，请保留本地文件并核对目录绑定')
            rows.append((agent, package, folder, candidate))
        items.append(item)
    digest = releases.digest(items)
    if expected:
        if digest != expected:
            changed()
        for agent, package, previous, candidate in rows:
            enqueue(db, agent, package, previous=previous, key=candidate)
    return {'items': items, 'digest': digest, 'queued': len(rows) if expected else 0}


def _send(folder, package):
    payload = bytes(package.archive_data)
    meta = json.dumps(dict(key=folder.folder_key, job=str(folder.job_id), tree=folder.tree_digest,
                           length=len(payload), sha256=package.sha256, org=str(folder.org_id))).encode()
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(45)
        client.connect(get_settings().zip_folders_socket)
        client.sendall(struct.pack('!I', len(meta)) + meta + payload)
        with client.makefile('rb') as stream:
            return stream.read(16).decode()


def dispatch(send=None):
    """One transaction-scoped row lease. A crash retries the same job and receipt."""
    org = UUID(get_settings().zip_folders_org)
    with SessionFactory.begin() as db:
        set_org(db, org)
        folder = db.scalar(select(Folder).where(Folder.org_id == org, Folder.state == 'queued')
                           .order_by(Folder.created_at).limit(1).with_for_update(skip_locked=True))
        if not folder:
            return False
        agent = db.get(Agent, folder.agent_id)
        status = 'conflict'
        if (agent and not agent.deleted_at and agent.package_id == folder.base_package_id
                and agent.version == folder.baseline['version']):
            package = packages.own(db, org, agent.package_id)
            try:
                status = (send or _send)(folder, package)
                if status == 'ready':
                    source = disk.read(root(org), folder.folder_key)
                    if disk.digest(disk.contents(source.plugin.archive)) != folder.tree_digest:
                        status = 'conflict'
            except (OSError, ValueError, HTTPException):
                status = 'failed'
        folder.state = status if status in ('ready', 'conflict') else 'failed'
        folder.error = '' if folder.state == 'ready' else folder.state
        return True


async def pump():
    while True:
        try:
            if await asyncio.to_thread(dispatch):
                continue
        except Exception as exc:
            logging.getLogger('haigong').warning('ZIP directory queue unavailable (%s)', type(exc).__name__)
        await asyncio.sleep(3)


def _fields(parsed):
    agent = next(role for role in parsed['agents'] if role['is_entry'])
    return dict(packages.agent_presentation(agent, parsed['package'], parsed['manifest']),
                instructions=agent['instructions'])


def _diff(old, new, before, after):
    import difflib
    result, available = [], 160_000
    for path in sorted(set(old) | set(new)):
        a, b = old.get(path), new.get(path)
        if a == b:
            continue
        change = 'added' if a is None else 'removed' if b is None else 'modified'
        delta = ''
        if path in before or path in after:
            left, right = before.get(path, ''), after.get(path, '')
            if available and len(left) + len(right) < 80000:
                delta = '\n'.join(difflib.unified_diff(left.splitlines(), right.splitlines(), n=2, lineterm=''))
                delta = delta[:min(20000, available)]
                available -= len(delta)
        result.append(dict(path=path, action=change, before=a, after=b, diff=delta))
    return result


def _linked(db, agent, package, parsed, source, blockers, lock):
    """Preserve explicitly linked public skills. Edits cannot acquire new public dependencies."""
    from app.services.chat_skills import is_public
    linked = definitions.linked(db, agent)
    if lock:
        for model in (Agent, Skill):
            cond = model.package_id == package.id
            if model is Skill:
                cond = or_(cond, model.id.in_([s.id for s in linked]))
            db.scalars(select(model).where(model.org_id == agent.org_id, cond).order_by(model.id)
                       .with_for_update(read=True).execution_options(populate_existing=True)).all()
    private = {s.source_name: s for s in linked if s.package_id == package.id}
    public = [s for s in linked if s.package_id != package.id]
    # Early ZIP imports marked linked skills visible. Public scope is determined by
    # package kind, not that presentation flag. Verify the original definition itself.
    expected = {s['source_name']: s for s in parsed['skills']}
    if set(private) != set(expected) or any(
            s.version != 1 or not s.is_enabled or s.deleted_at or is_public(db, s)
            or s.instructions != expected[name]['instructions']
            or s.name != expected[name]['name'][:64] or s.description != expected[name]['description'][:2000]
            for name, s in private.items()):
        blockers.append('原包私有技能已被单独修改、移除或停用，请先核对关联')
    peers = db.scalars(select(Agent).where(Agent.org_id == agent.org_id, Agent.package_id == package.id,
                                          Agent.id != agent.id)).all()
    if ({a.source_name for a in peers} != {a['source_name'] for a in parsed['agents'] if not a['is_entry']}
            or any(a.version != 1 or a.deleted_at or a.is_visible or not a.is_enabled for a in peers)):
        blockers.append('包内角色已单独修改，请先核对成员')
    if any(s.deleted_at or not s.is_enabled or not is_public(db, s) for s in public):
        blockers.append('关联的公共技能不可用')
    if source.skills and set(source.skills) != {s.key for s in public}:
        blockers.append('请先在后台核准公共技能关联，文件不能自行改变公共技能范围')
    new_skills = source.plugin.parsed['skills']
    if len(public) + len(new_skills) > 20:
        blockers.append('关联技能超过 20 个')
    sizes = {s['source_name']: len(s['instructions']) for s in new_skills}
    if any(sum(sizes.get(k, 0) for k in set(a['preload_skills'])) > releases.MEMBER_METHOD_LIMIT
           for a in source.plugin.parsed['agents']):
        blockers.append('角色预载技能正文超过限制')
    return public, {k: v.required_permissions for k, v in private.items()}


def _plan(db, org, entry, *, lock=False, restore=False):
    agent, package, folder = entry
    if not folder or folder.state != 'ready' or folder.base_package_id != package.id:
        changed('尚无可编辑目录，或已上传其他修订，请生成新副本')
    source = disk.read(root(org), folder.folder_key)
    local = disk.contents(source.plugin.archive)
    tree = disk.digest(local)
    original = _bytes(package)
    if disk.digest(original) != folder.tree_digest:
        changed('原始归档与绑定基准不符')
    before = packages.parse_package(bytes(package.archive_data), package.filename)
    if restore:
        origin = packages.own(db, org, folder.original_package_id)
        local = _bytes(origin)
        data = bytes(origin.archive_data)
        parsed = packages.parse_package(data, origin.filename)
        source = replace(source, skills=[], execution='sequential',
                         digest=parsed['package']['sha256'], plugin=disk.catalog.PluginSource(data, parsed))
    after = source.plugin.parsed
    info = after['package']
    changes = _diff(disk.index(original), disk.index(local), before['files'], after['files'])
    blockers, warnings = list(after['blockers']), list(after['warnings'])
    if not agent.is_enabled or not agent.is_visible:
        blockers.append('专家已停用或隐藏，目录发布不能代为启用')
    if (info['kind'], info['name'], info['agent_name']) != (package.kind, package.name, agent.source_name):
        blockers.append('专家类型、插件名称或入口角色与原包不一致')
    if any((p in local) != (p in original) for p in disk.packages.MANIFEST_PATHS):
        blockers.append('请保留原清单目录')
    if releases.publish_block_reason(db, agent):
        blockers.append('内置版本不能通过 ZIP 目录接管')
    linked, permissions = _linked(db, agent, package, before, source, blockers, lock)
    current = snapshot(db, agent)
    latest = db.scalar(select(ExpertRelease).where(ExpertRelease.agent_id == agent.id, ExpertRelease.org_id == org)
                       .order_by(ExpertRelease.release_no.desc()).limit(1))
    if latest and (latest.revoked_at or latest.id != agent.published_release_id):
        blockers.append('最近发布已撤回或切换至历史版本，请核对发布历史')
    if latest and latest.snapshot.get('member_release_ids'):
        blockers.append('该版本包含外部成员，请在版本页核对')
    if latest and latest.snapshot.get('_catalog_folder'):
        blockers.append('已有其他目录来源，无法接管')
    if latest and latest.definition_revision != agent.version:
        warnings.append('当前后台定义与生效版不同，发布时会一并采用已核对的后台字段')
    previous_fields, next_fields = _fields(before), _fields(after)
    if restore:
        next_fields = folder.initial_definition['fields']
        warnings.append('恢复首次绑定的定义，并保留本机草稿。恢复后原草稿仍会显示为待核对。')
    fields, conflicts = {}, []
    for key in FIELDS:
        original_value, edited, live = previous_fields[key], next_fields[key], current['fields'][key]
        if restore or original_value != edited:
            if not restore and live != original_value and live != edited:
                conflicts.append(key)
            value = edited
        else:
            value = live
        if value != live or original_value != live or restore:
            fields[key] = dict(base=original_value, current=live, local=edited, effective=value)
    if current != folder.baseline:
        warnings.append('后台定义、依赖或生效版本已变动，请核对本次将保留的设置')
    if any(p in after['files'] and before['files'].get(p) != after['files'][p] for p in disk.packages.MANIFEST_PATHS):
        warnings.append('角色 YAML 中的 profession、displayName 和 description 优先于清单，请核对最终显示值')
    has_skills = bool(after['skills'] or linked)
    tools = set(latest.snapshot['profile']['tool_keys']) if latest else set(releases.DEFAULT_TOOLS)
    if not has_skills:
        tools.discard('load_skill')
    if has_skills and 'load_skill' not in tools:
        warnings.append('当前版本未授权 load_skill，新增技能不自动扩大工具范围')
    execution = latest.snapshot['profile'].get('team_execution', 'sequential') if latest else 'sequential'
    if 'teamExecution' in after['manifest'].get('haigong', {}):
        execution = source.execution
    info_out = dict(**describe(org, agent, package, folder), files=list(disk.index(local)), changes=changes,
                    blockers=blockers, warnings=warnings, conflicts=conflicts, fields=fields, proposed=next_fields,
                    roles=[dict(name=a['source_name'], preloads=a['preload_skills']) for a in after['agents']],
                    private_skills=[s['source_name'] for s in after['skills']], public_skills=[s.key for s in linked],
                    tools=sorted(tools), execution=execution, release_no=latest.release_no if latest else None,
                    target_version=info['version'], restore=restore,
                    can_publish=not blockers and bool(changes or (restore and next_fields != current['fields'])))
    info_out['digest'] = releases.digest([str(org), str(folder.job_id), folder.tree_digest, tree,
        source.digest, current, info_out, latest.content_sha256 if latest else None])
    return info_out, replace(source, key=agent.key), linked, permissions, tree


def preview(db, org, ident, restore=False):
    return _plan(db, org, get(db, org, ident), restore=restore)[0]


def publish(db, ctx, request, ident, body):
    org = ctx.org_id
    entry = get(db, org, ident, lock=True)
    agent, package, folder = entry
    if not folder:
        changed()
    db.refresh(folder, with_for_update=True)
    previous = folder.last_publish or {}
    fingerprint = releases.digest(body.model_dump(mode='json'))
    if previous.get('request_id') == str(body.request_id):
        if previous['fingerprint'] != fingerprint:
            changed()
        return previous['result']
    plan, source, linked, permissions, tree = _plan(db, org, entry, lock=True, restore=body.restore)
    if not plan['can_publish'] or plan['digest'] != body.expected_digest:
        changed()
    if set(body.resolve) != set(plan['conflicts']):
        changed('请逐项选择同时修改的字段应采用哪一份内容')
    old_fields = snapshot(db, agent)['fields']
    agent = packages.store_folder_plugin(db, ctx, source, agent, linked, private_permissions=permissions)
    for key in FIELDS:
        value = plan['fields'].get(key, {}).get('effective', old_fields[key])
        if body.resolve.get(key) == 'current':
            value = old_fields[key]
        setattr(agent, key, value)
    db.flush()
    origin = dict(zip_binding=str(folder.id), folder_key=folder.folder_key, digest=source.digest,
                  original=str(folder.original_package_id), restored=body.restore)
    options = dict(folder_source=origin, team_execution=plan['execution'])
    frozen = releases.draft(db, agent, agent.version, plan['tools'], **options)
    release, _ = releases.publish(db, agent, ctx.member.id, agent.version, plan['tools'], body.request_id,
                                  releases.digest(frozen), **options)
    check = disk.read(root(org), folder.folder_key)
    if disk.digest(disk.contents(check.plugin.archive)) != tree:
        changed('发布期间本机文件发生变化，请重新预览')
    folder.base_package_id = agent.package_id
    folder.tree_digest = disk.digest(disk.contents(source.plugin.archive))
    folder.baseline = snapshot(db, agent)
    result = dict(release_id=str(release.id), release_no=release.release_no, agent_id=str(agent.id))
    folder.last_publish = dict(request_id=str(body.request_id), fingerprint=fingerprint, result=result)
    audit(db, ctx, request, 'zip.folder.publish', 'agent', agent.id, {**result, **origin})
    return result

