"""公开检索的按日筛选。请求端缩小范围，结果端再次核验可引用的发布日期。"""

from datetime import UTC, date, datetime, time, timedelta, timezone

_ZONE = timezone(timedelta(hours=8))


def parameters(source, params, window):
    start, end = window
    if source == 'arxiv':
        first = datetime.combine(date.fromisoformat(start), time.min, _ZONE).astimezone(UTC)
        last = datetime.combine(date.fromisoformat(end), time.max, _ZONE).astimezone(UTC)
        return {**params, 'sortBy': 'submittedDate',
                'search_query': f"({params['search_query']}) AND submittedDate:[{first:%Y%m%d%H%M} TO {last:%Y%m%d%H%M}]"}
    if source == 'crossref':
        return {**params, 'filter': f'from-pub-date:{start},until-pub-date:{end}'}
    if source == 'github':
        # 仓库只按创建日统计，不用更新日期推断新发布。
        return {**params, 'q': f"{params['q']} created:{start}..{end}"}
    raise ValueError('来源不支持发布日期')


def filter_items(items, window):
    start, end = window
    selected = []
    for item in items:
        published = item.get('published')
        try:
            if isinstance(published, dict):
                year, month, day = published['date-parts'][0]
                value = date(year, month, day)
            elif isinstance(published, str) and len(published) == 10:
                value = date.fromisoformat(published)
            else:
                stamp = datetime.fromisoformat(published)
                if stamp.tzinfo is None:
                    continue
                value = stamp.astimezone(_ZONE).date()
        except (IndexError, KeyError, TypeError, ValueError, OverflowError):
            continue
        if (start <= value.isoformat() <= end and item.get('title')
                and str(item.get('url', '')).startswith(('https://', 'http://'))):
            selected.append({**item, 'published': value.isoformat()})
    return sorted(selected, key=lambda item: item['published'], reverse=True)
