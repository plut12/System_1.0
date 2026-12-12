"""Read public SkillHub metadata and download a pinned Skill ZIP."""
import re
from typing import Literal
from urllib.parse import quote

import httpx

from app.core.errors import fail
from app.modules.workbuddy.packages import MAX_ARCHIVE_BYTES

ORIGIN = 'https://api.skillhub.cn'
SLUG = r'^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$'
VERSION = r'^[A-Za-z0-9][A-Za-z0-9.+_-]{0,63}$'
DOWNLOAD_HOST = re.compile(
    r'skillhub-1388575217\.cos\.(?:accelerate|[a-z]{2}-[a-z0-9-]+)\.myqcloud\.com')
Sort = Literal['score', 'downloads', 'stars', 'updated_at']


def _check(response: httpx.Response) -> None:
    if response.status_code == 404:
        fail(404, 'SKILLHUB_NOT_FOUND', 'SkillHub 技能或版本不存在')
    if response.status_code == 429 or response.status_code >= 500:
        fail(503, 'SKILLHUB_UNAVAILABLE', 'SkillHub 暂时无法访问，请稍后重试')
    if not response.is_success:
        fail(502, 'SKILLHUB_RESPONSE_INVALID', 'SkillHub 拒绝了此请求')


def _data(path: str, params: dict | None = None) -> dict:
    try:
        with httpx.Client(base_url=ORIGIN, timeout=8) as client:
            response = client.get(path, params=params)
        _check(response)
        body = response.json()
    except httpx.HTTPError:
        fail(503, 'SKILLHUB_UNAVAILABLE', 'SkillHub 暂时无法访问，请稍后重试')
    except ValueError:
        fail(502, 'SKILLHUB_RESPONSE_INVALID', 'SkillHub 返回的数据格式不受支持')
    if not isinstance(body, dict) or body.get('code', 0) != 0:
        fail(502, 'SKILLHUB_RESPONSE_INVALID', 'SkillHub 返回的数据格式不受支持')
    return body


def _text(value: object, limit: int = 2000) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ''


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _number(value: object) -> int:
    return max(0, value) if isinstance(value, int) and not isinstance(value, bool) else 0


def _item(raw: dict) -> dict:
    labels = _dict(raw.get('labels'))
    slug = _text(raw.get('slug'), 128)
    return {'slug': slug, 'name': _text(raw.get('name'), 128) or slug,
        'description': _text(raw.get('description_zh')) or _text(raw.get('description')),
        'category': _text(raw.get('category'), 80), 'version': _text(raw.get('version'), 64),
        'author': _text(raw.get('ownerName'), 128), 'downloads': _number(raw.get('downloads')),
        'stars': _number(raw.get('stars')), 'updated_at': _number(raw.get('updated_at')),
        'paid': labels.get('pricing_type') == 'paid',
        'requires_api_key': labels.get('requires_api_key') in ('true', True)}


def listing(q: str, category: str, sort: Sort, page: int, limit: int) -> dict:
    data = _dict(_data('/api/skills', {'page': page, 'pageSize': limit, 'sortBy': sort, 'order': 'desc',
        **({'keyword': q} if q else {}), **({'category': category} if category else {})}).get('data'))
    records = data.get('skills')
    if not isinstance(records, list):
        fail(502, 'SKILLHUB_RESPONSE_INVALID', 'SkillHub 返回的技能列表无效')
    return {'items': [_item(row) for row in records if isinstance(row, dict)
                      and re.fullmatch(SLUG, _text(row.get('slug'), 128))], 'total': _number(data.get('total'))}


def categories() -> list[dict]:
    rows = _data('/api/v1/categories').get('items')
    if not isinstance(rows, list):
        fail(502, 'SKILLHUB_RESPONSE_INVALID', 'SkillHub 返回的分类数据无效')
    return [{'key': key, 'name': _text(row.get('name'), 80) or key}
            for row in rows if isinstance(row, dict) and row.get('active') is not False
            and (key := _text(row.get('key'), 80))]


def detail(slug: str) -> dict:
    data = _data(f'/api/v1/skills/{quote(slug, safe="")}')
    item = _dict(data.get('skill'))
    if not item:
        fail(502, 'SKILLHUB_RESPONSE_INVALID', 'SkillHub 返回的技能详情无效')
    version = _dict(data.get('latestVersion'))
    return _item({'slug': slug, 'name': item.get('displayName'), 'description': item.get('summary'),
        'description_zh': item.get('summary_zh'), 'ownerName': _dict(data.get('owner')).get('handle'),
        'category': item.get('category'), 'version': version.get('version'), 'labels': item.get('labels'),
        'updated_at': item.get('updatedAt'), **_dict(item.get('stats'))}) | {'changelog': _text(version.get('changelog'))}


def download(slug: str, version: str) -> bytes:
    try:
        with httpx.Client(timeout=15, follow_redirects=False) as client:
            url = httpx.URL(f'{ORIGIN}/api/v1/download', params={'slug': slug, 'version': version})
            for _ in range(3):
                with client.stream('GET', url) as response:
                    if response.is_redirect:
                        target = url.join(response.headers.get('location', ''))
                        if (target.scheme != 'https' or target.port not in (None, 443) or target.userinfo
                                or not DOWNLOAD_HOST.fullmatch(target.host)):
                            fail(502, 'SKILLHUB_DOWNLOAD_HOST', 'SkillHub 下载地址不在受信任的对象存储范围内')
                        url = target
                        continue
                    _check(response)
                    archive = bytearray()
                    for chunk in response.iter_bytes(65536):
                        archive.extend(chunk)
                        if len(archive) > MAX_ARCHIVE_BYTES:
                            fail(413, 'CAPABILITY_PACKAGE_TOO_LARGE', 'SkillHub 归档超过16MiB')
                    if not archive.startswith(b'PK\x03\x04'):
                        fail(502, 'SKILLHUB_RESPONSE_INVALID', 'SkillHub 未返回有效 ZIP 归档')
                    return bytes(archive)
    except (httpx.HTTPError, httpx.InvalidURL):
        fail(503, 'SKILLHUB_UNAVAILABLE', 'SkillHub 下载失败，请稍后重试')
    fail(502, 'SKILLHUB_RESPONSE_INVALID', 'SkillHub 下载重定向次数过多')
