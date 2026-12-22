"""记录检索次数、来源和新增证据，限制重复搜索并为后续写作保留执行空间。

计数跨来源、任务项、重新规划及重试持续累计。额度耗尽只表示停止检索，不代表证据充足。模型只接收公开进度，查询与来源标识清单留在服务端。
"""
import hashlib
import json
import re
import unicodedata
from urllib.parse import unquote, urlsplit

from app.integrations.models import ModelCallError
from app.modules.agents.loop_memory import source_key

SEARCH_LIMIT = 8
NO_GAIN_LIMIT = 3
MATERIALIZE_TOOLS = {'write_document_section', 'save_markdown'}


# 依据协议版本或显式兼容标记判断该运行是否使用持久检索预算。
def enabled(state):
    return state.get('protocol_version', 1) >= 2 or state.get('_research_policy') == 1


# 按检索来源的语法规范化参数后计算请求键，保留 arXiv 大小写语义以避免误复用。
def query_key(arguments):
    query = arguments.get('query', '').strip()
    # arXiv 字段表达式和 AND 运算符区分大小写，
    # 因此只对自然语言检索服务统一大小写，避免不同的 arXiv 请求
    # 错误地命中同一缓存项。
    if arguments.get('source', 'arxiv') != 'arxiv':
        query = ' '.join(unicodedata.normalize('NFKC', query).casefold().split())
    value = [arguments.get('source', 'arxiv'), query, arguments.get('limit', 5)]
    if arguments.get('_date_window'):
        value.append(arguments['_date_window'])
    return hashlib.sha256(json.dumps(value, ensure_ascii=False).encode()).hexdigest()


def evidence_key(url):
    """将 DOI 别名和同一 arXiv 论文的多个版本按同一来源计数，保留原始引用。"""
    try:
        normalized = source_key(url)
        if not normalized:
            return ''
        parsed = urlsplit(normalized)
    except ValueError:
        return ''
    host, path = (parsed.hostname or '').casefold(), unquote(parsed.path).rstrip('/')
    if host in {'doi.org', 'dx.doi.org'}:
        return 'doi:' + path.lstrip('/').casefold()
    if host in {'arxiv.org', 'www.arxiv.org', 'export.arxiv.org'} and path.startswith(('/abs/', '/pdf/')):
        return 'arxiv:' + re.sub(r'v\d+$', '', path[5:].removesuffix('.pdf'))
    return source_key(url)


# 从私有检索清单摘取调用次数、有效来源及收尾状态等公开进度。
def progress(state):
    saved = state.get('_research', {})
    return {key: saved[key] for key in ('calls', 'limit', 'no_gain', 'unique_sources', 'source_counts',
            'cache_hits', 'closed', 'reason') if key in saved}


# 把最新的公开检索进度同步到运行时视图，保留内部查询清单。
def sync_runtime(state):
    saved = progress(state)
    if saved:
        state.setdefault('runtime', {})['research'] = saved


# 首次建立检索预算和来源清单后同步公开进度，重试沿用已有计数。
def initialize(state):
    state.setdefault('_research', {'calls': 0, 'limit': SEARCH_LIMIT, 'no_gain': 0,
        'unique_sources': 0, 'source_counts': {}, 'cache_hits': 0, 'closed': False,
        'reason': '', 'keys': [], 'queries': {}})
    sync_runtime(state)


# 按请求和来源身份记录新增证据、重复查询及无进展轮次，达到限制时关闭检索并保留已取得的结果。
def record(state, arguments, result, error=False, action_id=''):
    initialize(state)
    ledger = state['_research']
    ledger['calls'] += 1
    ledger['cache_hits'] += int(result.get('cache_hit') is True)
    previous = set(ledger['keys'])
    # 历史宽泛 OR 查询的结果保留供审计，不再作为当前证据。
    valid = not error and not (arguments.get('source', 'arxiv') == 'arxiv' and result.get('query_version', 1) < 2)
    keys = {evidence_key(str(item.get('url', ''))) for item in result.get('items', [])
            if isinstance(item, dict)} - {''} if valid else set()
    added = keys - previous
    ledger['keys'] = sorted(previous | keys)
    ledger['unique_sources'] = len(ledger['keys'])
    source = arguments.get('source', 'arxiv')
    ledger['source_counts'][source] = ledger['source_counts'].get(source, 0) + len(added)
    ledger['no_gain'] = 0 if added else ledger['no_gain'] + 1
    if not error and action_id:
        ledger['queries'].setdefault(query_key(arguments), str(action_id))
    if not ledger['closed']:
        if ledger['calls'] >= ledger['limit']:
            ledger.update(closed=True, reason='search_budget')
        elif ledger['no_gain'] >= NO_GAIN_LIMIT:
            ledger.update(closed=True, reason='no_new_evidence')
    sync_runtime(state)
    return {'new_sources': len(added), **progress(state)}


# 从已持久化的检索动作重建预算状态，避免后台重启或恢复任务时重新获得额度。
def rebuild(state, actions):
    if not enabled(state) or '_research' in state:
        return
    initialize(state)
    for action in actions:
        if action.name == 'web_search' and action.kind == 'tool' and action.status in {'completed', 'failed'}:
            record(state, action.arguments, action.result, action.status == 'failed', action.id)


# 检查已批准的运行是否结束检索但仍缺待交付内容，决定下一步是否必须转入写作。
def materialization_required(state):
    approved = bool(state.get('approved_version')) and state.get('approved_version') == state.get('plan_version')
    return (enabled(state) and approved and bool(progress(state).get('closed'))
            and not state.get('artifacts') and not state.get('_lark_delivery'))


# 结合预算是否启用、检索是否关闭与交付状态，判断当前可执行的工具类型。
def allowed_tool(state, name):
    if not enabled(state) or not progress(state).get('closed'):
        return True
    if name == 'web_search':
        return False
    if materialization_required(state):
        return bool(progress(state).get('unique_sources') or state.get('_has_material_evidence')) and name in MATERIALIZE_TOOLS
    return True


def enforce(state, action):
    """模型服务可能忽略原生 JSON Schema，服务端仍须执行相同约束。"""
    if not enabled(state) or not progress(state).get('closed'):
        return
    if action.action == 'tool' and action.name == 'web_search':
        raise ModelCallError('TASK_RESEARCH_LIMIT', '本轮检索已结束，现有来源保留；请形成实际文稿，或提出具体资料缺口')
    if action.action == 'plan' and state.get('approved_version') == state.get('plan_version'):
        raise ModelCallError('TASK_SYNTHESIS_REQUIRED', '检索结束后请推进已确认计划，不通过重新规划重置检索预算')
    if materialization_required(state) and action.action != 'ask':
        if action.action != 'tool' or not allowed_tool(state, action.name):
            raise ModelCallError('TASK_SYNTHESIS_REQUIRED', '请用已有来源保存资料整理或正文章节；资料不足时提问，不自动宣告任务完成')


# 为恢复流程显式关闭检索并同步运行状态，让剩余执行集中处理已有证据。
def close_for_recovery(state):
    initialize(state)
    state['_research'].update(closed=True, reason='synthesis_recovery')
    sync_runtime(state)
