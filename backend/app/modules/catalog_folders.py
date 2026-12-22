"""按组织读取管理员维护的文本定义。读取本身不修改目录、数据库或运行中的会话。"""
from dataclasses import dataclass, field
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
from typing import Literal, NoReturn
from uuid import UUID
import zipfile

from starlette.exceptions import HTTPException

from app.core.errors import fail
from app.modules.workbuddy import folder_skills, packages
from app.modules.workbuddy.packages import PRIVATE_FILE, WINDOWS_RESERVED, _json_unique, frontmatter

MAX_SOURCES = 100
MAX_RESOURCES = 20
MAX_FILE_BYTES = 64 * 1024
MAX_TOTAL_BYTES = 4 * 1024 * 1024
KEY = re.compile(r'[a-z][a-z0-9_-]{1,63}')
KINDS = {'skills': 'skill', 'experts': 'expert', 'teams': 'team', 'plugins': 'plugin'}
ENTRY = {'skill': 'SKILL.md', 'expert': 'EXPERT.md', 'team': 'team.json'}
EXTRA = {'skill': {'references', 'templates'}, 'expert': set(), 'team': {'EXPERT.md'}}
PLUGIN_DIRS = {path.split('/')[0] for path in packages.MANIFEST_PATHS}
MAX_PLUGIN_TOTAL_BYTES = 64 * 1024 * 1024
MAX_PLUGIN_TOTAL_ITEMS = 4096
RUNTIME_FILES = {'.downloaded_at', '.created-by-session', '.pending-preview-session'}


@dataclass(frozen=True)
class PluginSource:
    """预览内部复用的归档和规范化数据，不作为对外响应字段。"""
    archive: bytes = field(repr=False)
    parsed: dict = field(repr=False)


@dataclass(frozen=True)
class Source:
    kind: Literal['skill', 'expert', 'team']
    key: str
    path: str
    name: str
    description: str
    instructions: str
    skills: list[str]
    members: list[str]
    execution: str
    digest: str
    plugin: PluginSource | None = None
    skill_package: PluginSource | None = None


def _invalid(path: str, reason: str) -> NoReturn:
    fail(422, 'CATALOG_FOLDER_INVALID', f'{path or "组织目录"} · {reason}')


def _valid_key(key) -> bool:
    return isinstance(key, str) and bool(KEY.fullmatch(key)) and not WINDOWS_RESERVED.match(key)


def _refs(path, values, field, maximum, minimum=0):
    refs = values.get(field, [])
    if (not isinstance(refs, list) or not minimum <= len(refs) <= maximum
            or not all(_valid_key(key) for key in refs) or len(set(refs)) != len(refs)):
        _invalid(path, f'{field} 需提供 {minimum} 至 {maximum} 个不重复的目录标识')
    return refs


def _string(path, values, field, maximum, *, required=True):
    value = values.get(field, '')
    if (not isinstance(value, str) or (required and not value.strip()) or len(value.strip()) > maximum
            or '\x00' in value or re.search(r'[\ud800-\udfff]', value)):
        _invalid(path, f'{field} 应为{"非空" if required else ""}文本，最多 {maximum} 字')
    return value.strip()


class _Reader:
    def __init__(self, disk, base, identity):
        self.disk = disk
        self.base = base
        self.identity = identity
        self.total = 0
        self.plugin_bytes = 0
        self.plugin_items = 0

    def children(self, relative: str, limit: int) -> list[str]:
        # 仅借用末段定位父目录，扫描期间固定整个父路径，不创建占位文件。
        marker = f'{relative}/entry' if relative else 'entry'
        names = {}
        try:
            with self.disk.protected_parent(self.base, self.identity, marker) as anchor:
                with os.scandir(anchor.parent) as entries:
                    for item in entries:
                        self.disk.parts(item.name)
                        folded = item.name.casefold()
                        if folded in names or len(names) >= limit:
                            _invalid(relative, f'目录项大小写重复或超过 {limit} 项')
                        names[folded] = item.name
        except (OSError, self.disk.UnsafePath):
            _invalid(relative, '目录不可访问、名称不合法或路径发生重定向')
        return sorted(names.values())

    def _charge_text(self, relative, size):
        self.total += size
        if size > MAX_FILE_BYTES or self.total > MAX_TOTAL_BYTES:
            _invalid(relative, '单个文件上限 64 KiB，组织总量上限 4 MiB')

    def _read_text(self, relative: str, *, skill_entry=False) -> tuple[str, int]:
        try:
            with self.disk.protected_parent(self.base, self.identity, relative) as target:
                with self.disk.regular_reader(target) as (stream, before):
                    if skill_entry:
                        if before.st_size > packages.MAX_TEXT_BYTES:
                            _invalid(relative, '技能入口超过 256 KiB')
                    else:
                        self._charge_text(relative, before.st_size)
                    data = stream.read(before.st_size + 1)
                    if (len(data) != before.st_size
                            or self.disk._version(before) != self.disk._version(os.fstat(stream.fileno()))):
                        _invalid(relative, '读取期间文件已修改，请重新扫描')
            text = data.decode('utf-8-sig').replace('\r\n', '\n').replace('\r', '\n')
        except (OSError, UnicodeError, self.disk.UnsafePath):
            _invalid(relative, '仅支持无链接、可独立读取的 UTF-8 文本文件')
        if not text.strip() or '\x00' in text:
            _invalid(relative, '文本为空或含空字符')
        return text, len(data)

    def text(self, relative: str) -> str:
        return self._read_text(relative)[0]

    def markdown(self, path, kind, text=None):
        if text is None:
            text = self.text(path)
        try:
            values, body = frontmatter(text)
        # PyYAML 部分显式类型构造器对非法内容会直接抛出内置异常。
        except (HTTPException, OverflowError, LookupError, AttributeError):
            _invalid(path, 'YAML 文档头无效，请检查字段和重复键')
        fields = {'name', 'description'} if kind == 'skill' else {'name', 'description', 'skills'}
        if values.keys() - fields and not (kind == 'skill' and values.keys() & folder_skills.HEADER_FIELDS):
            _invalid(path, '文档头仅允许 ' + '、'.join(sorted(fields)))
        if not body:
            _invalid(path, '指令正文不能为空')
        return {**values, 'instructions': body}

    def team(self, path, folder, files):
        text = self.text(path)
        try:
            values = json.loads(text, object_pairs_hook=_json_unique)
        except (ValueError, RecursionError):
            _invalid(path, 'JSON 无效，请检查格式和重复键')
        fields = {'name', 'description', 'instructions', 'skills', 'members', 'execution'}
        if not isinstance(values, dict) or values.keys() - fields:
            _invalid(path, '团队定义仅允许 ' + '、'.join(sorted(fields)))
        if 'EXPERT.md' in files:
            leader = self.markdown(f'{folder}/EXPERT.md', 'expert')
            if values.keys() & leader.keys():
                _invalid(path, '团队字段或首脑指令与 EXPERT.md 重复')
            values.update(leader)
        return values

    def resources(self, folder, files):
        parts = []
        for name in sorted(EXTRA['skill'] & files):
            directory = f'{folder}/{name}'
            for filename in self.children(directory, MAX_RESOURCES - len(parts)):
                if filename.startswith('.') or not filename.endswith(('.md', '.txt')):
                    _invalid(directory, '仅支持直属的 .md 和 .txt 资源文件')
                text = self.text(f'{directory}/{filename}')
                parts.append(f'\n\n### {name}/{filename}\n\n{text.strip()}')
        return ''.join(parts)

    def plugin_archive(self, folder, files, *, folder_skill=False):
        """逐个固定父目录后读取。归档只取相对路径和内容，不带时间戳、权限或宿主路径。"""
        buffer = io.BytesIO()
        count = expanded = 0
        has_mcp = False

        def visit(prefix, names):
            nonlocal count, expanded, has_mcp
            for name in sorted(names):
                count += 1
                self.plugin_items += 1
                if count > packages.MAX_MEMBERS or self.plugin_items > MAX_PLUGIN_TOTAL_ITEMS:
                    _invalid(folder, '插件目录项超过上限，单包最多 512 项，组织最多 4096 项')
                path = prefix + name
                relative = f'{folder}/{path}'
                with self.disk.protected_parent(self.base, self.identity, relative) as target:
                    info = target.lstat()
                    directory = stat.S_ISDIR(info.st_mode)
                    if self.disk._redirected(info) or (not directory and not self.disk._regular(info)):
                        _invalid(folder, '插件包内不允许链接或特殊文件')
                    if (path == '.in_use' and directory) or (not directory and
                            (path in RUNTIME_FILES or name == '.gitkeep')):
                        continue
                    if folder_skill:
                        # 配置文件可能保存本机账户信息，不读取内容，不写入归档。
                        if not directory and path in folder_skills.LOCAL_CONFIG:
                            continue
                        try:
                            folder_skills.validate_path(path, directory)
                        except HTTPException as exc:
                            _invalid(folder, exc.detail['message'])
                    # 本地 MCP 配置可能含凭据，只记录阻断状态，禁止读取或保存原件。
                    if path == '.mcp.json' and not directory:
                        has_mcp = True
                        continue
                    if (name.startswith('.') and path not in PLUGIN_DIRS) or PRIVATE_FILE.search(name):
                        _invalid(folder, '插件包含不支持的隐藏项或敏感文件，请移出后再预览')
                    if not directory:
                        with self.disk.regular_reader(target) as (stream, before):
                            expanded += before.st_size
                            self.plugin_bytes += before.st_size
                            if expanded > packages.MAX_EXPANDED_BYTES or self.plugin_bytes > MAX_PLUGIN_TOTAL_BYTES:
                                _invalid(folder, '插件文件总量超过上限，单包最多 40 MiB，组织最多 64 MiB')
                            data = stream.read(before.st_size + 1)
                            if (len(data) != before.st_size
                                    or self.disk._version(before) != self.disk._version(os.fstat(stream.fileno()))):
                                _invalid(folder, '读取期间插件文件发生变化，请重新预览')
                        if folder_skill and path in folder_skills.META_FILES:
                            try:
                                data = folder_skills.clean_metadata(data)
                            except HTTPException as exc:
                                _invalid(folder, exc.detail['message'])
                            except UnicodeError:
                                _invalid(folder, '技能元数据必须使用 UTF-8 编码')
                        member = zipfile.ZipInfo(path)
                        member.create_system = 3
                        member.external_attr = 0o100644 << 16
                        archive.writestr(member, data, compress_type=zipfile.ZIP_DEFLATED)
                        if buffer.tell() > packages.MAX_ARCHIVE_BYTES:
                            _invalid(folder, '插件压缩后超过 16 MiB')
                if directory:
                    visit(path + '/', self.children(relative, packages.MAX_MEMBERS - count))

        try:
            with zipfile.ZipFile(buffer, 'w') as archive:
                visit('', files)
                manifests = set(archive.namelist()).intersection(packages.MANIFEST_PATHS)
                if not folder_skill and len(manifests) != 1:
                    _invalid(folder, '插件根目录须有唯一的 .codebuddy-plugin/plugin.json 或 .workbuddy-plugin/plugin.json')
        except (OSError, self.disk.UnsafePath):
            _invalid(folder, '插件目录不可访问或存在不安全的文件')
        return buffer.getvalue(), next(iter(manifests), None), has_mcp

    def skill_source(self, folder, key, files):
        data, _, _ = self.plugin_archive(folder, files, folder_skill=True)
        namespace = 'wb' + hashlib.sha256(key.encode()).hexdigest()[:16]
        try:
            parsed = packages.parse_package(data, f'{key}.zip', namespace, folder_skill=True)
        except HTTPException as exc:
            _invalid(folder, exc.detail['message'])
        except (OverflowError, LookupError, AttributeError, ValueError, TypeError, RecursionError):
            _invalid(folder, '技能包或 Markdown 文档头格式无效')
        if files & folder_skills.LOCAL_CONFIG:
            parsed['warnings'].append('本地配置文件已跳过，未读取或保存。')
        skill, = parsed['skills']
        return Source(kind='skill', key=key, path=f'{folder}/SKILL.md', name=skill['name'],
                      description=skill['description'], instructions=skill['instructions'],
                      skills=[], members=[], execution='sequential', digest=parsed['package']['sha256'],
                      skill_package=PluginSource(data, parsed))

    def _extended_skill(self, folder, files, values):
        # 只含 name/description 及直属文本的旧目录沿用原有摘要，避免无变动升版。
        if values.keys() & folder_skills.HEADER_FIELDS:
            return True
        if not _valid_key(values.get('name')):
            return False
        if files - {'SKILL.md'} - EXTRA['skill']:
            return True
        return any(not child.endswith(('.md', '.txt')) for name in EXTRA['skill'] & files
                   for child in self.children(f'{folder}/{name}', packages.MAX_MEMBERS))

    def plugin_source(self, folder, kind, key, files):
        if files & {'EXPERT.md', 'team.json'}:
            _invalid(folder, '插件清单不能与旧版目录入口混用')
        data, manifest, has_mcp = self.plugin_archive(folder, files)
        namespace = 'wb' + hashlib.sha256(key.encode()).hexdigest()[:16]
        try:
            parsed = packages.parse_package(data, f'{key}.zip', namespace)
        except HTTPException as exc:
            _invalid(folder, exc.detail['message'])
        except (OverflowError, LookupError, AttributeError, ValueError, TypeError, RecursionError):
            _invalid(folder, '插件清单或 Markdown 文档头格式无效')
        if has_mcp:
            parsed['blockers'].append('插件包含尚未接入的 MCP 配置，请移出本地配置后重新预览')
            parsed['supported'] = False
        meta = parsed['package']
        if meta['kind'] == 'skill':
            _invalid(folder, '专家插件需要提供入口角色，独立技能请放入 skills 目录')
        if kind == 'team' and meta['kind'] != 'team':
            _invalid(folder, 'teams 目录仅支持 expertType 为 team 的专家团')
        # 包内的 skills 指向私有文件。只有显式扩展才引用组织公共目录。
        config = parsed['manifest'].get('haigong', {})
        if not isinstance(config, dict) or config.keys() - {'publicSkills', 'teamExecution'}:
            _invalid(folder, 'haigong 仅支持 publicSkills 和 teamExecution')
        skills = _refs(folder, config, 'publicSkills', 20 - len(parsed['skills']))
        execution = config.get('teamExecution', 'sequential')
        if 'teamExecution' in config and meta['kind'] != 'team':
            _invalid(folder, '只有专家团可以配置 teamExecution')
        if execution not in ('sequential', 'parallel'):
            _invalid(folder, 'teamExecution 仅支持 sequential 或 parallel')
        if execution == 'parallel':
            team = parsed['manifest'].get('teamInfo') or {}
            if len(set(team.get('memberAgents') or []) - {meta['agent_name']}) < 2:
                _invalid(folder, '并行模式需要至少两位不同的成员专家')
        entry = next(agent for agent in parsed['agents'] if agent['is_entry'])
        return Source(kind='team' if meta['kind'] == 'team' else 'expert', key=key,
                      path=f'{folder}/{manifest}', name=entry['name'], description=entry['description'],
                      instructions=entry['instructions'], skills=skills, members=[], execution=execution,
                      digest=meta['sha256'], plugin=PluginSource(data, parsed))

    def source(self, folder, kind, key):
        files = set(self.children(folder, packages.MAX_MEMBERS))
        if kind != 'skill' and (kind == 'plugin' or files & PLUGIN_DIRS):
            return self.plugin_source(folder, kind, key, files)
        path = f'{folder}/{ENTRY[kind]}'
        if ENTRY[kind] not in files:
            _invalid(path, '缺少入口文件或目录含不支持的文件')
        if kind == 'skill':
            if files.intersection(folder_skills.META_FILES + folder_skills.ICONS + ('README.md',)):
                return self.skill_source(folder, key, files)
            text, size = self._read_text(path, skill_entry=True)
            values = self.markdown(path, kind, text)
            if self._extended_skill(folder, files, values):
                return self.skill_source(folder, key, files)
            self._charge_text(path, size)
        if files - {ENTRY[kind]} - EXTRA[kind]:
            _invalid(path, '目录含不支持的文件')
        if kind == 'skill':
            values['instructions'] += self.resources(folder, files)
        elif kind == 'team':
            values = self.team(path, folder, files)
        else:
            values = self.markdown(path, kind)
        execution = values.get('execution', 'sequential')
        if execution not in ('sequential', 'parallel'):
            _invalid(path, 'execution 仅支持 sequential 或 parallel')
        fields = dict(kind=kind, key=key, path=path, name=_string(path, values, 'name', 64),
                      description=_string(path, values, 'description', 2000, required=False),
                      instructions=_string(path, values, 'instructions', 12000),
                      skills=_refs(path, values, 'skills', 20), execution=execution,
                      members=_refs(path, values, 'members', 6, 2 if execution == 'parallel' else 1)
                      if kind == 'team' else [])
        # 仅对有效内容计算摘要。依赖的版本由服务层按组织解析。
        payload = json.dumps(fields, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()
        return Source(**fields, digest=hashlib.sha256(payload).hexdigest())


def scan(root: Path, org_id: UUID) -> list[Source]:
    """从可信根目录按技能、专家、团队顺序读取，路径不来自客户端。"""
    if not root.is_absolute() or '..' in root.parts or root.anchor.startswith('\\\\') or not isinstance(org_id, UUID):
        _invalid('', '组织目录位置无效')
    return scan_distribution(root / str(org_id))


def scan_distribution(base: Path, *, plugin_keys: set[str] | None = None) -> list[Source]:
    """复用相同的边界检查和规范化归档，调用方固定组织路径或随版本分发的目录。"""
    from app.services.local_desktop import directory_files

    disk = directory_files()
    try:
        identity = disk.directory_identity(base)
    except FileNotFoundError:
        return []
    except (OSError, disk.UnsafePath):
        _invalid('', '目录不可访问或路径发生重定向')
    reader = _Reader(disk, base, identity)
    categories = set(reader.children('', len(KINDS)))
    if categories - KINDS.keys():
        _invalid('', '仅允许 skills、plugins、experts 和 teams 目录')
    result = []
    agent_keys = set()
    for category, kind in KINDS.items():
        if category not in categories or (plugin_keys is not None and category != 'plugins'):
            continue
        for key in reader.children(category, MAX_SOURCES - len(result)):
            if plugin_keys is not None and key not in plugin_keys:
                continue
            if not _valid_key(key):
                _invalid(category, '目录标识应以小写字母开头，含 2 到 64 位小写字母、数字、下划线或连字符')
            folder = f'{category}/{key}'
            if kind != 'skill':
                if key in agent_keys:
                    _invalid(folder, '专家和专家团不能使用相同的目录标识')
                agent_keys.add(key)
            result.append(reader.source(folder, kind, key))
    order = {kind: index for index, kind in enumerate(ENTRY)}
    return sorted(result, key=lambda source: (order[source.kind], source.key))
