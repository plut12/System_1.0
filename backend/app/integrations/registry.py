"""用户可浏览的应用模板。此处的文案不能注册执行器或授予访问权限。"""

import logging
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class Example(BaseModel):
    model_config = ConfigDict(extra='forbid')
    action: str = Field(pattern=r'^[a-z_]{1,64}$')
    draft: str = Field(min_length=1, max_length=500)


class Manifest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: str
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(min_length=1, max_length=500)
    category: str = Field(min_length=1, max_length=40)
    setup: str = Field(min_length=1, max_length=240)
    examples: list[Example] = Field(max_length=8)


@lru_cache(maxsize=1)
def public_templates():
    result = []
    for key in ('github', 'feishu', 'remote-mcp'):
        file = Path(__file__).with_name('catalog') / key / 'manifest.json'
        try:
            template = Manifest.model_validate_json(file.read_bytes())
            if template.id != key:
                raise ValueError('template id mismatch')
        except (ValueError, OSError):
            logging.getLogger(__name__).warning('连接器展示模板不可用 %s', key)
            continue
        result.append(template)
    return tuple(result)


def catalog_templates(items):
    # Only previously authorized directory results may disclose an organization service.
    visible = {item['id']: item for item in items}
    result = []
    for template in public_templates():
        item = visible.get(template.id)
        if item and item['kind'] != template.id:
            continue  # Do not attach a public template to a private adapter with the same name.
        row = template.model_dump()
        row['availability'] = 'available' if item else 'pending'
        if item:
            allowed = {a['key'] for a in item['actions']}
            row['examples'] = [e for e in row['examples'] if e['action'] in allowed]
            row['setup'] = ''
            visible.pop(template.id)
        result.append(row)
    for item in visible.values():
        result.append(
            {
                'id': item['id'],
                'name': item['name'],
                'description': item['description'],
                'category': '业务系统',
                'availability': 'available',
                'examples': [],
                'setup': '',
            }
        )
    return result
