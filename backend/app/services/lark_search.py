"""飞书任务中的公开检索。组织策略、日期和提交给外站的字段均由服务端复核。"""

import re
from datetime import timedelta, timezone

from pydantic import Field, ValidationError

from app.integrations import lark_tools
from app.integrations.models import ModelCallError
from app.modules.agents import research_budget
from app.modules.agents.loop_tools import Search
from app.services import execution_policy

_SHANGHAI = timezone(timedelta(hours=8))
_WEEK = re.compile(r'(?:近|过去|最近|最新)\s*(?:一|1)?\s*(?:周|星期)|(?:近|过去|最近|最新)\s*(?:7|七)\s*天|(?:last|past)\s+(?:week|7 days)', re.IGNORECASE)
_PRIVATE = re.compile(
    r'(?i)(?:\b(?:ou|on|oc|om|cli|app|lark)_[\w-]+|@|https?://|feishu\.cn|larksuite\.com|'
    r'\d{7,}|[a-z0-9_-]{25,}|[\x00-\x1f]|bearer\s|(?:user|open|chat|tenant|message)_?id\s*[:=])'
)


class PublicQuery(Search):
    days: int | None = Field(default=None, ge=1, le=31, strict=True)


def period(run, days):
    end = run.created_at.astimezone(_SHANGHAI).date()
    return [(end - timedelta(days=days - 1)).isoformat(), end.isoformat()]


def requested_days(run):
    return 7 if _WEEK.search(run.request['content']) else None


def check_digest_sources(run):
    """用户要求先检索再发消息时，空结果不能作为资讯交付。"""
    text = run.request['content']
    if (requested_days(run) and re.search('资讯|新闻|行业动态', text) and re.search('整理|搜集|收集|查询|查找|搜索|检索', text)
            and not run.state.get('_research', {}).get('unique_sources')):
        raise ModelCallError('TASK_TOOL_ARGUMENTS', '本周资讯还没有可核对的公开来源。请先用 web_search 查询，'
                             '无法检索时说明缺口并询问用户，不要直接发送。')


def sources(db, run):
    _, policy = execution_policy.org_policy(db, run.org_id)
    if (policy.restricted_external == 'deny' or 'public_search' in policy.deny_effects
            or run.state.get('_lark_search_denied') or run.state.get('closing')
            or not research_budget.allowed_tool(run.state, 'web_search')):
        return []
    return [source for source in policy.allowed_sources
            if not run.state.get('search_health', {}).get(source, {}).get('blocked')
            and not (requested_days(run) and source == 'wikipedia')]


def tool(db, run):
    available = sources(db, run)
    if not available:
        return None
    schema = PublicQuery.model_json_schema()
    schema['properties']['source']['enum'] = available
    schema['properties']['source']['default'] = available[0]
    return {
        'name': 'web_search',
        'description': '仅检索公开关键词。source 选 arxiv 论文、crossref 出版物、github 开源项目或 wikipedia 背景。'
                       'days 限定最近 1–31 个自然日，百科不支持日期。每次单独确认，不传飞书资料。',
        'parameters': schema,
    }


def guidance(run):
    days = requested_days(run)
    return {'period': period(run, days) if days else None, 'timezone': 'Asia/Shanghai',
            'scope': '搜索公开资料。优先用简短英文主题词。说明具体覆盖范围，按日期、标题和实际链接整理。'}


def parse(db, run, values):
    available = sources(db, run)
    if not available:
        raise ModelCallError('TASK_TOOL_ARGUMENTS', '当前任务不可再公开检索，请说明资料缺口。')
    try:
        args = PublicQuery.model_validate({'source': available[0], **values}).model_dump(exclude_none=True)
    except ValidationError:
        raise ModelCallError('TASK_TOOL_ARGUMENTS', '检索参数只支持 query、source、limit (1–8)、days (1–31)。') from None
    if args['source'] not in available:
        raise ModelCallError('TASK_TOOL_ARGUMENTS', '请从本次 web_search 已开放且支持日期范围的来源中选择。')
    if _PRIVATE.search(args['query']) or lark_tools.SENSITIVE.search(args['query']):
        raise ModelCallError('TASK_TOOL_ARGUMENTS', '请只使用公开主题词，不传账号、标识符、链接或飞书资料。')
    days = requested_days(run) or args.get('days')
    if days:
        if args['source'] == 'wikipedia':
            raise ModelCallError('TASK_TOOL_ARGUMENTS', '百科不提供发布日期筛选，请选择有日期的来源。')
        args.update(days=days, _date_window=period(run, days))
    return args
