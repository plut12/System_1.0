"""WorkBuddy 独立技能的目录约定。市场信息只作展示，不能决定来源身份或授予权限。"""
import json
from pathlib import PurePosixPath
import re

from starlette.exceptions import HTTPException

from app.modules.workbuddy import packages

MARKET_FILES = ('_skillhub_meta.json', '_knot_meta.json', '_user_meta.json', '_marketplace_meta.json')
META_FILES = MARKET_FILES + ('_meta.json', 'metadata.json')
ICONS = ('_icon.png', '_icon.jpg', '_icon.jpeg', '_icon.webp')
LOCAL_CONFIG = {'config.json', 'config.example.json', 'config.local.json'}
RESOURCE_DIRS = {'references', 'templates', 'scripts', 'assets', 'examples', 'avatars'}
HEADER_FIELDS = {
    'version', 'display_name', 'display-name', 'display_name_zh', 'display_name_en', 'displayName',
    'description_zh', 'description_en', 'examples', 'examples_zh', 'examples_en', 'author', 'category',
    'allowed-tools', 'tools', 'user-invocable', 'disable-model-invocation', 'disable', 'model', 'context', 'agent', 'hooks',
}
_RESERVED = re.compile(
    r'(^|[._-])(?:api[_-]?key|access[_-]?key|auth|cookie|cookies|session|env|mcp)(?:[._-]|$)', re.I)
_LOCATION = re.compile(r'://|[\\]|(?:^|\s)(?:/|[A-Za-z]:/)|[\x00-\x1f]')


def validate_path(path: str, directory: bool) -> None:
    """仅接受技能根入口、说明文件、展示元数据和约定的资源目录。"""
    parts = path.split('/')
    if any(part.startswith('.') or packages.PRIVATE_FILE.search(part) or _RESERVED.search(part) for part in parts):
        packages.invalid('独立技能包含隐藏项、敏感文件或不支持的配置')
    if len(parts) == 1 and not directory:
        if path in META_FILES + ICONS or path in {'SKILL.md', 'LICENSE'}:
            return
        if not path.lower().endswith(('.md', '.txt')) or path.casefold() in {'expert.md', 'skill.md'}:
            packages.invalid('独立技能根目录含不支持的文件')
    elif (parts[0] not in RESOURCE_DIRS or parts[-1].casefold() == 'skill.md'
          or parts[-1].casefold() in META_FILES or parts[-1].casefold() in LOCAL_CONFIG):
        packages.invalid('仅允许一个根 SKILL.md 和约定资源目录，不能混入插件、子技能或本机配置')


def _metadata(raw: bytes | str) -> dict:
    """过滤安装状态、下载地址、本机路径、外部标识等，保证每次归档内容可复现。"""
    if isinstance(raw, bytes):
        if len(raw) > packages.MAX_TEXT_BYTES:
            packages.invalid('技能元数据大小超过限制')
        raw = raw.decode('utf-8-sig')
    try:
        data = json.loads(raw, object_pairs_hook=packages._json_unique)
    except (ValueError, RecursionError):
        packages.invalid('技能元数据必须是无重复键的有效 JSON 对象')
    if not isinstance(data, dict):
        packages.invalid('技能元数据需为对象')
    packages._validate_metadata(data, 'PACKAGE_MANIFEST_INVALID')
    clean = {}
    for key in ('name', 'display_name', 'version', 'description', 'description_zh', 'description_en'):
        value = data.get(key)
        if isinstance(value, str) and value.strip() and not _LOCATION.search(value):
            clean[key] = value.strip()
    for key in ('examples', 'examples_zh', 'examples_en'):
        values = data.get(key)
        if isinstance(values, list):
            clean[key] = [v[:1000] for v in values[:8] if isinstance(v, str) and not _LOCATION.search(v)]
    return clean


def clean_metadata(raw: bytes) -> bytes:
    return json.dumps(_metadata(raw), ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()


def _market_header(text: str, warnings: list[str]) -> tuple[dict, str]:
    """仅兼容市场样本的单行版权注释和末字段缺失的闭合引号，仍使用同一安全 YAML 解析器。"""
    try:
        return packages.frontmatter(text)
    except HTTPException as exc:
        if exc.detail.get('code') != 'PACKAGE_YAML_INVALID':
            raise
        lines = text.splitlines()
        end = next((i for i in range(1, len(lines)) if lines[i].strip() == '---'), None)
        if not end:
            raise
        if re.fullmatch(r'<!--[^<>]*-->', lines[1]):
            lines[1] = ''
            warnings.append('已忽略市场技能文档头开头的单行 HTML 注释。')
        elif re.fullmatch(r'description:\s*"[^"\\]+', lines[end - 1]):
            lines[end - 1] += '"'
            warnings.append('市场技能文档头末尾的 description 缺少双引号，已在解析时补齐。')
        else:
            raise
        return packages.frontmatter('\n'.join(lines))


def read_header(texts: dict[str, str], warnings: list[str]) -> tuple[dict, str]:
    # _read_archive 已按白名单规范化侧文件，按 WorkBuddy 的本地市场优先级选第一份。
    meta = next((json.loads(texts[name]) for name in META_FILES if name in texts), {})
    if any(name in texts for name in MARKET_FILES):
        fields, body = _market_header(texts['SKILL.md'], warnings)
    else:
        fields, body = packages.frontmatter(texts['SKILL.md'])
    if not isinstance(fields.get('name'), str) or not fields['name'].strip():
        packages.invalid('独立技能需在 SKILL.md 中声明 name')
    if fields.keys() & {'skills', 'agents', 'teamInfo', 'mcpServers', 'connectors', 'dependencies', 'plugins'}:
        packages.invalid('独立技能不能声明子技能、插件或外部依赖')
    for flag in ('user-invocable', 'disable-model-invocation', 'disable'):
        if flag in fields and not isinstance(fields[flag], bool):
            packages.invalid(f'技能字段 {flag} 必须是布尔值')
    if fields.get('disable'):
        fields.setdefault('disable-model-invocation', True)
    if meta.get('version'):
        fields['version'] = meta['version']
    version = fields.get('version')
    if version is not None and (type(version) not in (str, int, float) or not str(version).strip()):
        packages.invalid('独立技能版本应为文本或数值')
    if not (fields.get('display_name') or fields.get('displayName')):
        fields['display_name'] = fields.get('display-name') or meta.get('display_name') or meta.get('name')
    if not (fields.get('description_zh') or fields.get('description')):
        fields['description'] = meta.get('description_zh') or meta.get('description')
    if not (fields.get('examples_zh') or fields.get('examples')):
        fields['examples'] = meta.get('examples_zh') or meta.get('examples')
    return fields, body
