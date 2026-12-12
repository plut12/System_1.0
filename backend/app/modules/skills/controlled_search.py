"""Reviewed adapter for the pinned SkillHub multi-search-engine archive."""
import re
from urllib.parse import urlsplit

from app.modules.agents.loop_memory import source_key
from app.modules.skills.contracts_runtime import SkillRuntime


ADAPTER = 'skillhub-multi-search-v1'
SHA256 = '67eeb86777c9b19ddc647eb3ac308b0804bebd0e2962c559facd6fcf57d45636'
SOURCE = {'provider': 'skillhub', 'slug': 'multi-search-engine', 'version': '3.0.4'}
REFERENCES = ('references/engines.md', 'references/operators.md')
SOURCES = {'crossref': 'Crossref', 'arxiv': 'arXiv', 'wikipedia': 'Wikipedia', 'github': 'GitHub'}

INSTRUCTIONS = ('按用户提供的公开检索词和所选资料源执行受控搜索。只读取发布清单中固定的引擎和查询参考，'
                '外部检索走系统 web_search，遵守当前授权。按链接去重并保留来源，'
                '结果来自检索回执。报告失败、跳过或未授权的来源。')
DESCRIPTION = '从组织允许的 arXiv、Crossref、Wikipedia、GitHub 中选择最多两个公开资料源，返回去重后的标题、摘要和来源链接。'


def matches(package, skill) -> bool:
    if not package or skill.org_id != package.org_id or package.sha256 != SHA256 or package.kind != 'skill':
        return False
    metadata = package.manifest.get('_haigong_import', {})
    source = metadata.get('market_source', {})
    return (all(source.get(key) == value for key, value in SOURCE.items())
            and skill.source_name == SOURCE['slug'] and not package.blockers
            and all(isinstance(package.files.get(path), str) and package.files[path].strip() for path in REFERENCES))


def definition() -> dict:
    return {
        'description': DESCRIPTION, 'instructions': INSTRUCTIONS, 'tool_names': [], 'output_schema': {},
        'input_schema': {'type': 'object', 'additionalProperties': False, 'required': ['query'], 'properties': {
            'query': {'type': 'string', 'title': '公开检索词', 'minLength': 1, 'maxLength': 300},
            'primary_source': {'type': 'string', 'title': '主要资料源', 'enum': list(SOURCES), 'default': 'crossref'},
            'secondary_source': {'type': 'string', 'title': '补充资料源', 'enum': [*SOURCES, 'none'], 'default': 'arxiv'},
            'external_search': {'type': 'boolean', 'title': '允许申请公开资料检索', 'default': False},
        }},
        'runtime_config': {'mode': 'tool_guided', 'required_tool_keys': ['read_package_resource'],
            'optional_tool_keys': ['web_search'], 'tool_flags': {'web_search': 'external_search'},
            'resources': list(REFERENCES), 'min_attachments': 0, 'max_attachments': 0,
            'allow_workspace_files': False, 'output': {'kind': 'markdown'}},
    }


def release_adapter(package, skill, fields, config) -> bool:
    preset = definition()
    return (matches(package, skill) and set(fields) == {'tools'} and fields['tools'] == ['read', 'exec']
            and config == SkillRuntime.model_validate(preset['runtime_config'])
            and skill.input_schema == preset['input_schema'] and skill.instructions == INSTRUCTIONS)


def selected_sources(arguments) -> list[str]:
    return list(dict.fromkeys(source for source in (arguments['primary_source'], arguments['secondary_source'])
                              if source != 'none'))


def next_action(skill, arguments, rows, allowed_tools, allowed_sources):
    from app.modules.agents.loop_contracts import LoopAction

    paths = {row.arguments.get('path') for row in rows if row.name == 'read_package_resource' and row.status == 'completed'}
    for path in REFERENCES:
        if path not in paths:
            return LoopAction(action='tool', name='read_package_resource', summary='读取发布版搜索参考',
                              arguments={'skill_key': skill['key'], 'path': path})
    if 'web_search' in allowed_tools:
        attempted = {row.arguments.get('source') for row in rows if row.name == 'web_search'}
        for source in selected_sources(arguments):
            if source in allowed_sources and source not in attempted:
                return LoopAction(action='tool', name='web_search', summary=f'检索公开资料（{SOURCES[source]}）',
                                  arguments={'query': arguments['query'].strip(), 'source': source, 'limit': 4})
    return None


def label(value, limit):
    return re.sub(r'[\\`*_\[\]<>]', r'\\\g<0>', ' '.join(str(value or '').split())[:limit])


def report(arguments, rows) -> str:
    attempts = {row.arguments['source']: row for row in rows if row.name == 'web_search'}
    items, status = {}, []
    for source in selected_sources(arguments):
        row, name = attempts.get(source), SOURCES[source]
        if not row or row.status != 'completed':
            state = ('未选择联网' if not arguments['external_search'] else '未经授权或未执行') if not row else (
                     '用户拒绝' if row.status == 'denied' else '检索失败')
            status.append(f'- {name} · {state}')
            continue
        count = 0
        for item in row.result.get('items', []):
            url = str(item.get('url') or '').strip()
            key = source_key(url)
            if not key or urlsplit(url).username is not None or re.search(r'[\s<>]', url) or not item.get('title'):
                continue
            title, summary, link, providers = items.setdefault(key, (label(item['title'], 350),
                label(item.get('summary'), 280), url, []))
            if name not in providers:
                providers.append(name)
            count += 1
        status.append(f'- {name} · 返回 {count} 条可引用记录')
    lines = [f'**公开检索词** · {label(arguments["query"], 300)}', '', '### 来源与状态', *status, '', '### 搜索结果']
    for index, (title, summary, url, providers) in enumerate(items.values(), 1):
        lines.append(f'{index}. [{title}](<{url}>) · {"、".join(providers)}' + (f'\n   {summary}' if summary else ''))
    if not items:
        lines.append('本轮没有可引用的搜索结果。')
    else:
        lines.extend(['', '以上内容来自公开检索回执中的摘要和元数据。'])
    return '\n'.join(lines)
