"""创新点挖掘专家的文献视图。只整理本任务已成功取得的来源。"""
import json
import re
from itertools import zip_longest

from app.modules.agents.research_budget import evidence_key


def synthesis_guidance(snapshot: dict) -> str:
    """检索与正文可能在清单尚未完成时交替进行。提示下一步，不自动发起搜索。"""
    state = snapshot['state']
    research = state.get('runtime', {}).get('research') or {}
    guidance = ('\n若用户要可行的研究方向且未限定只给题目，逐项给出最接近工作的已知机制、你要改变的决策、'
                '同预算对照和判负结果。压缩时少列一项也要保留每项的失败条件。'
                '把“本文摘要未说明”和“领域尚无”严格分开。辨别代理指标与实际目标，例如模型自信不能直接当作来源可靠性。'
                '具体基准、数字及结论只归给明确支持它们的单篇文献。')
    denied = (state.get('_explicit_denied') or 'web_search' in state.get('_skill_denied_tools', [])
              or any(item.get('action') == 'web_search' and isinstance(item.get('result'), dict)
                     and item['result'].get('error') for item in state.get('observations', [])))
    if (not state.get('closing') and not state.get('reviewed') and not research.get('closed')
            and not denied and not state.get('review_failures') and research.get('calls', 0) < 5
            and any(tool['name'] == 'web_search' for tool in snapshot['tools'])):
        guidance += ('若用户要求广泛调研且允许继续查，先检查是否只搜过综述和一个子方向。'
                     '优先补查另一个环节，并用首选方案的机制和动作检索相近先例，再定优先级。'
                     '若受限或查不到，缩小结论并列出尚待核实的重合点。')
    return guidance


def review_guidance(candidate: str) -> str:
    """提示检查员重点核对哪些断言，不能因措辞或格式不同而自动判负。"""
    guidance = ('\n当用户要求调研文献并挖掘可行创新点时，检查每个候选与最近工作的具体差异、'
                '对照和能否定假设的可观察结果。只列指标、只说待查新均不能说明如何判负。'
                '检查推荐项是否把代理指标当成真实目标。逐篇核对基准和结论归属，不能把多篇文献合在一起归因。'
                '无依据的关键推断或缺少可检验对照时退回并指出对应候选。'
                '用户明确限定简短、只要题目等格式时遵守其范围。未联网时允许明确标为未核验的假设。')
    if re.search(r'(?:现有|已有|目前|两类|领域|文献|所有)[^。！？\n]{0,48}(?:均未|未在|尚无|没有|从未|未曾|基本分离|首次)', candidate):
        guidance += ('特别核对领域空白或首次声明。若仅凭摘要没有提到某做法就断言整个领域尚未覆盖，'
                     '即使文末声明待查新，也应要求改成具体论文的可见边界和待验证的问题。')
    return guidance


def enabled(expert: dict | None) -> bool:
    if not expert or expert.get('executor_key') != 'workbuddy':
        return False
    package = expert.get('package') or {}
    return package.get('name') == package.get('agent_name') == 'lab-idea-mining'


def literature(entries: list[dict], *, cited: str = '') -> list[dict]:
    """合并同一论文的版本，优先展示已有引文，再轮流取各次检索的代表作。"""
    papers = {}
    for entry in entries:
        url = entry.get('url') or ''
        key = evidence_key(url)
        if not key or not entry.get('title'):
            continue
        summary = (entry.get('summary') or '').strip()
        rank = (url in cited or url.replace('http://', 'https://', 1) in cited, bool(summary), len(summary))
        if key not in papers or rank > papers[key][0]:
            # 保留同一条记录的题名、原链接、摘要和动作编号，避免跨版本拼接。
            record = {field: entry.get(field) for field in ('action_id', 'source', 'title', 'url', 'published')}
            record['summary'] = summary
            record['summary_truncated'] = bool(entry.get('summary_truncated'))
            papers[key] = rank, record
    batches = {}
    for _, record in papers.values():
        batches.setdefault(record['action_id'], []).append(record)
    for batch in batches.values():
        batch.sort(key=lambda item: not item['summary'])
    items = [item for row in zip_longest(*batches.values()) for item in row if item]
    if cited:
        cited_keys = {evidence_key(url) for url in paper_links(cited)}
        items.sort(key=lambda item: evidence_key(item['url']) not in cited_keys and item['url'] not in cited)
    return items[:20]


_PAPER_LINK = re.compile(
    r'https?://(?:(?:(?:www|export)\.)?arxiv\.org/(?:abs|pdf)/(?:[a-z.-]+/)?\d[\d.]*(?:v\d+)?(?:\.pdf)?'
    r'|(?:dx\.)?doi\.org/10\.\d{4,9}/[-a-z0-9._;()/:+%]+)', re.IGNORECASE)


def paper_links(text: str):
    """仅检查回答里的 arXiv 和 DOI 链接，普通网址、文内作者年份和检索式不在此处判定。"""
    for url in _PAPER_LINK.findall(text):
        url = url.rstrip('.;')
        extra = url.count(')') - url.count('(')
        if extra > 0 and url.endswith(')' * extra):
            url = url[:-extra]
        yield url


def unmatched_papers(snapshot: dict, candidate: str) -> list[str]:
    """核验论文标识，不依靠模型自行判断链接真伪。混合附件场景交给原有审阅流程。"""
    request = snapshot['request']
    if (not snapshot.get('evidence') or request.get('attachments') or snapshot.get('material_sources')
            or request.get('external_source') or request.get('connector')):
        return []
    known = {evidence_key(entry.get('url', '')) for entry in snapshot['evidence']}
    for source in (request.get('content'), request.get('history'), snapshot['state'].get('clarifications')):
        known.update(evidence_key(url) for url in paper_links(json.dumps(source, ensure_ascii=False)))
    return [link for link in paper_links(candidate) if evidence_key(link) not in known]


def shorten(entries: list[dict]) -> bool:
    """先按层次缩短摘录，再让调用方移除整条来源。仅改动投影视图。"""
    longest = max((len(row['summary']) for row in entries), default=0)
    limit = 650 if longest > 650 else 240
    if longest <= limit:
        return False
    for row in entries:
        if len(row['summary']) > limit:
            row.update(summary=row['summary'][:limit], summary_truncated=True)
    return True
