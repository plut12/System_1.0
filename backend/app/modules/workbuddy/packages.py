"""校验并读取 WorkBuddy 归档，将清单、专家、技能和资源解析为可导入的数据。

归档成员留在内存中解析，不解包到宿主目录，也不执行归档内容。
"""
import hashlib
import gzip
import io
import json
import math
import re
import stat
import tarfile
import zipfile
from pathlib import PurePosixPath
from typing import Any

import yaml
from PIL import Image
from starlette.exceptions import HTTPException

from app.core.errors import fail

MAX_ARCHIVE_BYTES = 16 * 1024 * 1024
MAX_EXPANDED_BYTES = 40 * 1024 * 1024
MAX_MEMBERS = 512
MAX_TEXT_BYTES = 256 * 1024
MAX_TOTAL_TEXT_BYTES = 2 * 1024 * 1024
MAX_AVATAR_BYTES = 1024 * 1024
NAMESPACE_PATTERN = re.compile(r'^[a-z][a-z0-9-]{1,23}$')
MANIFEST_PATHS = ('.codebuddy-plugin/plugin.json', '.workbuddy-plugin/plugin.json')
TEXT_SUFFIXES = {'.md', '.markdown', '.txt', '.json', '.yaml', '.yml', '.py', '.js', '.mjs', '.cjs',
                 '.ts', '.tsx', '.jsx', '.sh', '.ps1', '.csv', '.toml', '.ini', '.cfg', '.html',
                 '.css', '.xml', '.rst', '.license', '.sql', '.bib', '.ris'}
SCRIPT_SUFFIXES = {'.py', '.js', '.mjs', '.cjs', '.ts', '.tsx', '.jsx', '.sh', '.ps1'}
WINDOWS_RESERVED = re.compile(r'^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)', re.I)
PRIVATE_FILE = re.compile(
    r'(^|[._-])(?:credentials?|secrets?|passwords?|tokens?|id_rsa|id_ed25519|id_dsa|id_ecdsa)(?:[._-]|$)'
    r'|\.(?:key|pem|p12|pfx|jks|kdbx)$', re.I)


# 将归档解析错误转换为统一业务错误码和面向用户的提示。
def invalid(message: str, code: str = 'PACKAGE_INVALID') -> None:
    fail(422, code, message)


def _validate_metadata(value: Any, code: str) -> None:
    """解码后的转义字符与含指数的数值仍须满足 PostgreSQL JSONB 的要求。"""
    # 检查解码后的文本可重新编码为 UTF-8，拒绝无效代理码位。
    def validate_utf8(text: str) -> None:
        try:
            text.encode('utf-8')
        except UnicodeEncodeError:
            invalid('包元数据必须是有效的UTF-8文本', code)

    pending = [(value, 0)]
    count = 0
    while pending:
        item, depth = pending.pop()
        count += 1
        if depth > 32 or count > 12000:
            invalid('包元数据嵌套或数量超过限制', code)
        if isinstance(item, str):
            if '\x00' in item:
                invalid('包元数据不能包含空字符', code)
            validate_utf8(item)
        elif isinstance(item, float):
            if not math.isfinite(item):
                invalid('包元数据不能包含非有限数字', code)
        elif isinstance(item, dict):
            if any(not isinstance(key, str) or '\x00' in key for key in item):
                invalid('包元数据键必须是不含空字符的字符串', code)
            for key in item:
                validate_utf8(key)
            pending.extend((child, depth + 1) for child in item.values())
        elif isinstance(item, list):
            pending.extend((child, depth + 1) for child in item)
        elif item is not None and not isinstance(item, (bool, int)):
            invalid('包元数据包含不支持的值类型', code)


def normalize_path(value: str, *, allow_root: bool = False) -> str:
    """在查找资源前拒绝 Windows 备用名称和可能指向同一路径的别名。"""
    if not isinstance(value, str) or '\\' in value or ':' in value or any(ord(c) < 32 for c in value):
        invalid('包内路径包含非法字符', 'PACKAGE_PATH_INVALID')
    if value.startswith('/') or len(value) > 1024:
        invalid('包内路径不能是绝对路径或过长', 'PACKAGE_PATH_INVALID')
    while value.startswith('./'):
        value = value[2:]
    value = value.rstrip('/')
    if not value or value == '.':
        if allow_root:
            return ''
        invalid('包内资源路径不能为空', 'PACKAGE_PATH_INVALID')
    parts = value.split('/')
    if any(part in ('', '.', '..') or part.endswith((' ', '.')) or WINDOWS_RESERVED.match(part) for part in parts):
        invalid('包内路径存在穿越、别名或不受支持的文件名', 'PACKAGE_PATH_INVALID')
    return '/'.join(parts)


# 按文件名和扩展名判断资源是否作为文本读取，其他文件仅用于完整性核验。
def _is_text(path: str) -> bool:
    name = PurePosixPath(path).name.lower()
    return PurePosixPath(path).suffix.lower() in TEXT_SUFFIXES or name.startswith(('license', 'readme', 'copying', 'notice'))


# 限量读取 ZIP 或压缩 TAR 的成员，检查目录冲突、实际解压大小及文本编码，只返回内存资源和清单。
def _read_archive(data: bytes, *, asset_path: str | None = None, collect_bytes: bool = False,
                  folder_skill: bool = False) -> tuple[dict[str, str], dict[str, int], int, dict[str, bytes]]:
    from app.modules.workbuddy import folder_skills
    if not data or len(data) > MAX_ARCHIVE_BYTES:
        fail(413, 'PACKAGE_TOO_LARGE', '实现包为空或超过16 MiB上传限制')
    texts: dict[str, str] = {}
    assets: dict[str, bytes] = {}
    files: dict[str, int] = {}
    seen: dict[str, tuple[str, bool]] = {}
    expanded = text_bytes = members = 0

    # 按归档条目检查规范化路径、父目录拼写、类型和大小；在限制内读取真实字节，文本资源另行解码。
    def add(name: str, directory: bool, size: int, reader: Any) -> None:
        nonlocal expanded, text_bytes, members
        members += 1
        if members > MAX_MEMBERS:
            fail(413, 'PACKAGE_TOO_MANY_FILES', '包内成员数量超过512项')
        path = normalize_path(name, allow_root=directory)
        if not path:
            return
        if folder_skill:
            folder_skills.validate_path(path, directory)
        folded = path.casefold()
        if folded in seen:
            invalid('包内存在重复路径或大小写冲突', 'PACKAGE_DUPLICATE_PATH')
        # 在不区分大小写的文件系统上，同一父目录的不同拼写
        # 必须视为冲突，避免同一资源出现第二套命名空间。
        parts = path.split('/')
        for index in range(1, len(parts)):
            parent = '/'.join(parts[:index])
            match = seen.get(parent.casefold())
            if match and (match[0] != parent or not match[1]):
                invalid('包内目录存在大小写或文件类型冲突', 'PACKAGE_DUPLICATE_PATH')
        if not directory and any(key.startswith(folded + '/') for key in seen):
            invalid('包内路径同时作为文件和目录', 'PACKAGE_DUPLICATE_PATH')
        # 隐式父目录也参与拼写检查，随后出现同名显式目录项时
        # 不能误判为重复文件。
        for old_name, _ in seen.values():
            old_parts = old_name.split('/')
            for index in range(1, len(old_parts)):
                old_parent = '/'.join(old_parts[:index])
                if old_parent.casefold() == folded and (old_parent != path or not directory):
                    invalid('包内路径大小写或文件类型冲突', 'PACKAGE_DUPLICATE_PATH')
            for index in range(1, min(len(parts), len(old_parts))):
                new_parent = '/'.join(parts[:index])
                old_parent = '/'.join(old_parts[:index])
                if new_parent.casefold() == old_parent.casefold() and new_parent != old_parent:
                    invalid('包内目录大小写冲突', 'PACKAGE_DUPLICATE_PATH')
        seen[folded] = (path, directory)
        if directory:
            return
        if size < 0 or size > MAX_EXPANDED_BYTES - expanded:
            fail(413, 'PACKAGE_EXPANDED_TOO_LARGE', '包解压总量超过40 MiB')
        expanded += size
        files[path] = size
        # 二进制文件按大小限制读取，以核对归档 CRC 和完整性。
        # 其字节不进入模型上下文，同时检查解压后的实际增长。
        raw = reader(size + 1)
        if len(raw) != size:
            invalid('包内文件大小与归档记录不一致')
        if collect_bytes:
            assets[path] = raw
        if asset_path and size <= MAX_AVATAR_BYTES and (path == asset_path or path.endswith('/' + asset_path)):
            assets[path] = raw
        # 独立目录的脚本及其词典等附属数据只保留在归档，禁止进入模型的文本资源集合。
        if folder_skill and (path.startswith('scripts/') or PurePosixPath(path).suffix.lower() in SCRIPT_SUFFIXES):
            return
        if asset_path or not _is_text(path):
            return
        if folder_skill and path in folder_skills.META_FILES:
            raw = folder_skills.clean_metadata(raw)
        if len(raw) > MAX_TEXT_BYTES:
            fail(413, 'PACKAGE_TEXT_TOO_LARGE', '单个文本资源超过256 KiB')
        text_bytes += len(raw)
        if text_bytes > MAX_TOTAL_TEXT_BYTES:
            fail(413, 'PACKAGE_TEXT_TOO_LARGE', '包内文本总量超过2 MiB')
        try:
            body = raw.decode('utf-8-sig')
        except UnicodeError:
            invalid('文本资源必须使用UTF-8编码')
        if '\x00' in body:
            invalid('文本资源不能包含空字符')
        texts[path] = body

    try:
        stream = io.BytesIO(data)
        if zipfile.is_zipfile(stream):
            with zipfile.ZipFile(stream) as archive:
                if len(archive.infolist()) > MAX_MEMBERS:
                    fail(413, 'PACKAGE_TOO_MANY_FILES', '包内成员数量超过512项')
                for member in archive.infolist():
                    mode = member.external_attr >> 16
                    kind = stat.S_IFMT(mode)
                    if kind not in (0, stat.S_IFREG, stat.S_IFDIR) or member.flag_bits & 1:
                        invalid('不支持包内链接、特殊文件或加密成员', 'PACKAGE_MEMBER_UNSUPPORTED')
                    directory = member.is_dir()
                    if kind == stat.S_IFDIR and not directory:
                        invalid('归档成员类型不一致')
                    if directory:
                        add(member.orig_filename, True, 0, None)
                    else:
                        with archive.open(member) as source:
                            add(member.orig_filename, False, member.file_size, source.read)
        elif data.startswith(b'\x1f\x8b'):
            # 整个 gzip 解压流也需限长，因为 tarfile 在返回普通条目前
            # 就可能开始解析 PAX 或长文件名元数据。
            stream.seek(0)
            tar_limit = MAX_EXPANDED_BYTES + MAX_MEMBERS * 1024 + 1024 * 1024
            with gzip.GzipFile(fileobj=stream) as compressed:
                tar_bytes = compressed.read(tar_limit + 1)
            if len(tar_bytes) > tar_limit:
                fail(413, 'PACKAGE_EXPANDED_TOO_LARGE', '归档解压总量超过限制')
            with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode='r:') as archive:
                for member in archive:
                    if not member.isfile() and not member.isdir():
                        invalid('不支持包内链接或特殊文件', 'PACKAGE_MEMBER_UNSUPPORTED')
                    if member.isdir():
                        add(member.name, True, 0, None)
                    else:
                        source = archive.extractfile(member)
                        if source is None:
                            invalid('包内文件无法读取')
                        with source:
                            add(member.name, False, member.size, source.read)
        else:
            invalid('仅支持ZIP或tar.gz实现包', 'PACKAGE_FORMAT_UNSUPPORTED')
    except (zipfile.BadZipFile, tarfile.TarError, EOFError, OSError, RuntimeError, ValueError):
        invalid('归档损坏或无法安全读取')
    return texts, files, expanded, assets


def _manifest_directory(path: str) -> str:
    return path.rsplit('/', 2)[0] + '/' if path.count('/') > 1 else ''


def avatar_path(manifest: dict) -> str | None:
    candidate = manifest.get('avatar')
    if not isinstance(candidate, str):
        return None
    try:
        path = normalize_path(candidate)
    except HTTPException:
        return None
    return path if PurePosixPath(path).suffix.lower() in {'.png', '.jpg', '.jpeg', '.webp'} else None


def avatar_png(data: bytes, path: str) -> bytes | None:
    """从已声明的包内相对路径读取位图，限制尺寸并重编码为目录缩略图。"""
    from app.modules.workbuddy.folder_skills import ICONS
    try:
        _, paths, _, assets = _read_archive(data, asset_path=path)
        manifest = next((name for name in paths if any(
            name == tail or name.endswith('/' + tail) for tail in MANIFEST_PATHS)), None)
        if manifest:
            raw = assets.get(_manifest_directory(manifest) + path)
        elif path in ICONS and 'SKILL.md' in paths:
            raw = assets.get(path)
        else:
            return None
        if not raw:
            return None
        with Image.open(io.BytesIO(raw), formats=['PNG', 'JPEG', 'WEBP']) as image:
            if max(image.size) > 2048:
                return None
            thumb = image.convert('RGBA')
            thumb.thumbnail((160, 160), Image.Resampling.LANCZOS)
            thumb.info.clear()
            output = io.BytesIO()
            thumb.save(output, format='PNG')
            return output.getvalue()
    except (HTTPException, OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        return None


class _UniqueLoader(yaml.SafeLoader):
    pass


# 构造 YAML 映射时逐项拒绝无效或重复的键，防止同名字段悄悄覆盖。
def _unique_mapping(loader: yaml.SafeLoader, node: yaml.MappingNode) -> dict:
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=True)
        if not isinstance(key, str) or key in result:
            raise yaml.YAMLError('Mapping keys must be unique strings')
        result[key] = loader.construct_object(value_node, deep=True)
    return result


_UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _unique_mapping)


# 分离文档头与正文，按受限 YAML 语法解析并校验元数据，缺少文档头时保留纯正文。
def frontmatter(body: str) -> tuple[dict, str]:
    if not body.startswith('---'):
        return {}, body.strip()
    lines = body.splitlines()
    if not lines or lines[0].strip() != '---':
        return {}, body.strip()
    end = next((index for index, line in enumerate(lines[1:], 1) if line.strip() == '---'), None)
    if end is None:
        invalid('Markdown frontmatter未闭合', 'PACKAGE_YAML_INVALID')
    source = '\n'.join(lines[1:end])
    try:
        depth = count = 0
        for event in yaml.parse(source):
            count += 1
            if isinstance(event, yaml.AliasEvent):
                raise yaml.YAMLError('Aliases are unsupported')
            if isinstance(event, (yaml.MappingStartEvent, yaml.SequenceStartEvent)):
                depth += 1
            elif isinstance(event, (yaml.MappingEndEvent, yaml.SequenceEndEvent)):
                depth -= 1
            if depth > 32 or count > 12000:
                raise yaml.YAMLError('Frontmatter exceeds structure bounds')
        metadata = yaml.load(source, Loader=_UniqueLoader) or {}
        if not isinstance(metadata, dict):
            raise yaml.YAMLError('Expected mapping')
    except (yaml.YAMLError, RecursionError, TypeError, ValueError):
        invalid('Markdown元数据不是受支持的安全YAML', 'PACKAGE_YAML_INVALID')
    _validate_metadata(metadata, 'PACKAGE_YAML_INVALID')
    return metadata, '\n'.join(lines[end + 1:]).strip()


# 从 JSON 键值对重建对象，发现同名键立即拒绝该清单。
def _json_unique(pairs: list[tuple[str, Any]]) -> dict:
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError('Duplicate JSON key')
        value[key] = item
    return value


# 从字符串或多语言字段中选择可用的显示文本，缺失时使用调用方提供的默认值。
def localized(value: Any, default: str = '') -> str:
    if isinstance(value, str):
        return value.strip() or default
    if isinstance(value, dict):
        return localized(value.get('zh')) or localized(value.get('en')) or default
    return default


# 将来源名称规范为可用作定义键的短标识，处理标点、下划线和不合法的开头。
def _slug(value: str) -> str:
    slug = re.sub(r'[^a-z0-9-]+', '-', value.lower().replace('_', '-')).strip('-')
    if not slug or not slug[0].isalpha():
        slug = 'wb-' + slug
    return slug


# 校验显式命名空间；未指定时按包名生成，必要时附加摘要以限制长度并避免冲突。
def package_namespace(name: str, namespace: str | None) -> str:
    if namespace is not None:
        if not NAMESPACE_PATTERN.fullmatch(namespace):
            invalid('命名空间需为2到24位小写字母、数字或连字符，且以字母开头', 'PACKAGE_NAMESPACE_INVALID')
        return namespace
    slug = _slug(name)
    if len(slug) > 24:
        slug = slug[:15].rstrip('-') + '-' + hashlib.sha256(name.encode()).hexdigest()[:8]
    if len(slug) < 2:
        slug += '-wb'
    return slug


# 把命名空间和来源名称组成稳定定义键，转换可能碰撞或过长时用哈希保留区分。
def definition_key(namespace: str, source_name: str) -> str:
    slug = _slug(source_name)
    key = namespace + '-' + slug
    # 规范化可能让不同原始标识重名时，加入哈希以保留区分。
    if len(key) > 64 or slug != source_name:
        suffix = hashlib.sha256(source_name.encode()).hexdigest()[:10]
        key = key[:52].rstrip('-') + '-' + suffix
    return key


# 检查清单给出的资源路径列表，并将每项规范化为包内相对路径。
def _paths(value: Any, default: list[str]) -> list[str]:
    if value is None:
        return default
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        invalid('资源路径声明必须是字符串或字符串数组')
    return [normalize_path(item, allow_root=True) for item in value]


# 按已声明的目录和文件选择角色或技能资源，检查路径是否能在归档中解析。
def _selected(paths: list[str], files: dict[str, str], *, skill: bool) -> list[str]:
    result = []
    for path in paths:
        if path in files and (not skill or PurePosixPath(path).name == 'SKILL.md'):
            chosen = [path]
        else:
            prefix = path + '/' if path else ''
            chosen = sorted(name for name in files if name.startswith(prefix) and
                            (PurePosixPath(name).name == 'SKILL.md' if skill else name.lower().endswith('.md')))
        if not chosen:
            invalid('声明的Agent或Skill资源不存在', 'PACKAGE_RESOURCE_MISSING')
        for name in chosen:
            if name not in result:
                result.append(name)
    return result


# 提取显示名称并校验长度，字段缺失时使用来源名称作为后备值。
def _name(value: Any, fallback: str) -> str:
    name = localized(value, fallback)
    if not name or len(name) > 64:
        invalid('角色或技能显示名需为1到64个字符')
    return name


# 校验来源标识类型和长度，修剪首尾空白后用作定义关联键。
def _identity(value: Any, fallback: str) -> str:
    if value is None:
        value = fallback
    if not isinstance(value, str) or not value.strip() or len(value) > 128:
        invalid('角色或技能原始名称不正确')
    return value.strip()


# 从标签列表提取可显示的本地化文本，并限制返回数量。
def _labels(value: Any, limit: int = 12) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for raw in value if (item := localized(raw))][:limit]


def parse_package(data: bytes, filename: str, namespace: str | None = None, *, folder_skill: bool = False) -> dict:
    """在内存中规范化单个归档供预览和导入复用，不写磁盘或数据库。"""
    from app.modules.workbuddy import folder_skills

    texts, sizes, expanded, _ = _read_archive(data, folder_skill=folder_skill)
    warnings, blockers = [], []
    skill_header = None
    paths = list(sizes)
    manifests = [path for path in paths if any(path == tail or path.endswith('/' + tail) for tail in MANIFEST_PATHS)]
    if len(manifests) > 1:
        invalid('每个实现包只能包含一个插件清单', 'PACKAGE_MANIFEST_AMBIGUOUS')
    standalone = not manifests
    if manifests:
        manifest_path = manifests[0]
        prefix = _manifest_directory(manifest_path)
        if any(not path.startswith(prefix) for path in paths):
            invalid('包装目录外存在其他文件，无法确认包根目录')
        texts = {path.removeprefix(prefix): text for path, text in texts.items()}
        paths = [path.removeprefix(prefix) for path in paths]
        manifest_path = manifest_path.removeprefix(prefix)
        try:
            # 解析时同时检查重复键和非有限数值，解析失败统一转换成清单错误。
            manifest = json.loads(texts[manifest_path], object_pairs_hook=_json_unique,
                                  parse_constant=lambda _: (_ for _ in ()).throw(ValueError('Nonfinite value')))
            if not isinstance(manifest, dict):
                raise ValueError('Expected object')
        except (ValueError, KeyError, TypeError, RecursionError):
            invalid('插件清单必须是有效且无重复键的JSON对象', 'PACKAGE_MANIFEST_INVALID')
        _validate_metadata(manifest, 'PACKAGE_MANIFEST_INVALID')
    else:
        candidates = [path for path in paths if PurePosixPath(path).name == 'SKILL.md']
        if len(candidates) != 1:
            invalid('未找到唯一插件清单或独立SKILL.md', 'PACKAGE_MANIFEST_MISSING')
        selected = candidates[0]
        prefix = str(PurePosixPath(selected).parent)
        prefix = '' if prefix == '.' else prefix + '/'
        if any(not path.startswith(prefix) for path in paths):
            invalid('独立Skill包装目录外存在其他文件')
        texts = {path.removeprefix(prefix): text for path, text in texts.items()}
        paths = [path.removeprefix(prefix) for path in paths]
        skill_header = (folder_skills.read_header(texts, warnings) if folder_skill
                        else frontmatter(texts['SKILL.md']))
        front, _ = skill_header
        manifest = {'name': _identity(front.get('name'), 'imported-skill'),
                    'version': str(front.get('version') or '1.0.0'), 'skills': ['SKILL.md']}
        if folder_skill:
            icon = next((item for item in folder_skills.ICONS if item in sizes), None)
            if icon:
                manifest['avatar'] = icon
    name = _identity(manifest.get('name'), 'imported-package')
    version = manifest.get('version') or '1.0.0'
    if not isinstance(version, (str, int, float)) or len(str(version)) > 64:
        invalid('插件版本格式不正确')
    ns = package_namespace(name, namespace)
    avatar = avatar_path(manifest)
    if avatar and avatar not in paths:
        warnings.append('清单中的头像文件缺失，目录将使用默认图标。')
    elif avatar and sizes[prefix + avatar] > MAX_AVATAR_BYTES:
        warnings.append('头像超过 1 MiB，目录将使用默认图标。')
    script_count = sum(PurePosixPath(path).suffix.lower() in SCRIPT_SUFFIXES for path in paths)
    if script_count or (folder_skill and any(path.startswith('scripts/') for path in paths)):
        warnings.append('包中脚本仅保留为源材料，不会安装或执行，也不会获得Shell权限。')
    if manifest.get('hooks') or any(path.startswith('hooks/') for path in paths):
        warnings.append('包中Hook不会在本系统触发。')
    dependencies = manifest.get('dependencies') or {}
    if not isinstance(dependencies, dict):
        invalid('插件dependencies需为对象')
    for key, label in [('mcpServers', 'MCP服务'), ('connectors', '连接器'), ('plugins', '其他插件')]:
        if dependencies.get(key) or manifest.get(key):
            blockers.append(f'声明了尚未映射的{label}依赖，当前只能保存禁用定义。')
    if '.mcp.json' in texts:
        try:
            mcp = json.loads(texts['.mcp.json'], object_pairs_hook=_json_unique)
        except (ValueError, TypeError):
            invalid('MCP配置不是有效JSON')
        if not isinstance(mcp, dict) or mcp.get('mcpServers'):
            blockers.append('包含尚未接入的MCP配置，当前只能保存禁用定义。')
        _validate_metadata(mcp, 'PACKAGE_MANIFEST_INVALID')
    if manifest.get('expertType', 'agent') not in ('agent', 'team'):
        invalid('不支持该专家类型', 'PACKAGE_KIND_UNSUPPORTED')
    agent_paths = _paths(manifest.get('agents'), ['agents'] if any(p.startswith('agents/') for p in texts) else [])
    skill_paths = _paths(manifest.get('skills'), [])
    # WorkBuddy 先处理显式路径，再补扫约定目录和包根入口，按文件去重。
    if any(p.startswith('skills/') and p.endswith('/SKILL.md') for p in texts) and 'skills' not in skill_paths:
        skill_paths.append('skills')
    if 'SKILL.md' in texts and 'SKILL.md' not in skill_paths:
        skill_paths.append('SKILL.md')
    skills = []
    for path in _selected(skill_paths, texts, skill=True):
        front, body = skill_header if skill_header and path == 'SKILL.md' else frontmatter(texts[path])
        original = _identity(front.get('name'), PurePosixPath(path).parent.name or name)
        if not body:
            invalid('Skill正文不能为空')
        if front.get('allowed-tools') or front.get('tools'):
            warnings.append(f'Skill {original}的源工具声明不会直接授予权限，仅使用本系统实际能力。')
        if front.get('context') == 'fork':
            warnings.append(f'Skill {original}声明fork；导入后按本系统受控执行方式使用，不启动WorkBuddy进程。')
        skills.append({'source_name': original, 'key': definition_key(ns, original),
                       'name': _name(front.get('display_name_zh') or front.get('display_name') or front.get('displayName'), original),
                       'description': localized(front.get('description_zh') or front.get('description'), original)[:2000],
                       'instructions': body, 'base_path': str(PurePosixPath(path).parent).replace('.', '', 1) if path == 'SKILL.md' else str(PurePosixPath(path).parent),
                       'examples': _labels(front.get('examples_zh') or front.get('examples'), 8),
                       'source_runtime': {key: front[key] for key in ('allowed-tools', 'tools', 'context', 'model',
                                          'hooks', 'user-invocable', 'disable-model-invocation') if key in front},
                       'source_path': path, 'resource_count': sum(p.startswith(str(PurePosixPath(path).parent) + '/') for p in texts)})
    if len(skills) > 20:
        invalid('单个包最多支持20个Skill', 'PACKAGE_TOO_MANY_SKILLS')
    agents = []
    team = manifest.get('teamInfo', {})
    if not isinstance(team, dict):
        invalid('teamInfo需为对象')
    entry = manifest.get('agentName') or team.get('leadAgent')
    if entry:
        entry = _identity(entry, '')
    for path in _selected(agent_paths, texts, skill=False):
        front, body = frontmatter(texts[path])
        original = _identity(front.get('name'), PurePosixPath(path).stem)
        if not body:
            invalid('Agent正文不能为空')
        if front.get('tools') or front.get('disallowedTools') or front.get('permissionMode') or front.get('mcpServers'):
            warnings.append(f'Agent {original}的源工具/权限声明不会直接生效，执行受本系统授权约束。')
        preload = front.get('skills') or []
        if isinstance(preload, str):
            preload = [item.strip() for item in preload.split(',') if item.strip()]
        if not isinstance(preload, list) or any(not isinstance(item, str) for item in preload):
            invalid('Agent预载技能必须是名称数组')
        for item in preload:
            if item not in {skill['source_name'] for skill in skills}:
                blockers.append(f'Agent {original}引用了包内不存在的预载技能：{item}')
        agents.append({'source_name': original, 'key': definition_key(ns, original),
                       'name': _name(front.get('profession') or manifest.get('profession') or front.get('displayName') or manifest.get('displayName'), original),
                       'description': localized(front.get('description') or manifest.get('displayDescription') or manifest.get('description'), original)[:2000],
                       'instructions': body, 'source_path': path, 'is_entry': original == entry,
                       'skill_keys': [skill['key'] for skill in skills], 'preload_skills': preload,
                       'subtitle': localized(front.get('displayName') or manifest.get('displayName'))[:200],
                       'category': localized(manifest.get('categoryId'), 'WorkBuddy')[:64],
                       'tags': _labels(manifest.get('tags')), 'examples': _labels(manifest.get('quickPrompts'))})
    for items in (agents, skills):
        if len({item['source_name'].casefold() for item in items}) != len(items) or len({item['key'] for item in items}) != len(items):
            invalid('角色或技能名称重复', 'PACKAGE_DUPLICATE_DEFINITION')
    if entry and entry not in {agent['source_name'] for agent in agents}:
        invalid('专家入口未匹配到包内Agent', 'PACKAGE_ENTRY_MISSING')
    if agents and not entry:
        if len(agents) != 1:
            invalid('多个Agent时必须声明明确入口', 'PACKAGE_ENTRY_MISSING')
        agents[0]['is_entry'] = True
        entry = agents[0]['source_name']
    if manifest.get('expertType') == 'team':
        requested = team.get('memberAgents', [])
        if not isinstance(requested, list) or any(not isinstance(item, str) or not item.strip() for item in requested):
            invalid('团队成员必须是非空角色名称组成的数组')
        if team.get('leadAgent') is not None and team['leadAgent'] != entry:
            blockers.append('teamInfo.leadAgent 与 agentName 指向不同的负责人。')
        if not requested or len(set(requested)) != len(requested) or entry in requested:
            blockers.append('专家团至少需要一位成员，成员不能重复或包含负责人。')
        if set(requested) - {agent['source_name'] for agent in agents}:
            blockers.append('团队清单引用了不存在的成员角色，当前只能保存禁用定义。')
        warnings.append('团队默认使用受控同步委派。海工可配置并行任务，不启动 WorkBuddy 常驻进程。')
    if not agents and not skills:
        invalid('实现包不包含可导入的Agent或Skill')
    if not agents and not standalone and manifest.get('expertType') == 'team':
        invalid('专家团不能缺少Agent角色')
    kind = 'team' if manifest.get('expertType') == 'team' else 'agent' if agents else 'skill'
    return {'package': {'name': name, 'version': str(version), 'namespace': ns,
                        'sha256': hashlib.sha256(data).hexdigest(), 'kind': kind, 'expert_type': kind,
                        'agent_name': entry or '', 'file_count': len(paths), 'text_file_count': len(texts),
                        'archive_bytes': len(data), 'expanded_bytes': expanded},
            'manifest': manifest, 'files': texts, 'agents': agents, 'skills': skills,
            **({'script_count': script_count} if folder_skill else {}),
            'has_avatar': bool(avatar and avatar in paths and sizes[prefix + avatar] <= MAX_AVATAR_BYTES),
            'warnings': list(dict.fromkeys(warnings)), 'blockers': list(dict.fromkeys(blockers)),
            'supported': not blockers}
