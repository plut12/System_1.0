"""Strict wire format for capability directory layouts."""
import unicodedata
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.core.errors import fail


Module = Literal['agents', 'skills', 'tools']
Surface = Literal['experts', 'recommended', 'hub', 'suites', 'apps', 'tools']
SURFACES = {'agents': {'experts'}, 'skills': {'recommended', 'hub', 'suites'}, 'tools': {'apps', 'tools'}}
Key = Annotated[str, StringConstraints(min_length=1, max_length=256, pattern=r'^[^\s\x00-\x1f]+$')]
Term = Annotated[str, StringConstraints(max_length=128, pattern=r'^[^\x00-\x1f]*$')]


class Payload(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True, allow_inf_nan=False)


class Rule(Payload):
    category: Term = ''
    tag: Term = ''
    stage: Term = ''


class Item(Payload):
    id: Key
    pinned: bool = False
    note: str = Field(default='', max_length=60, pattern=r'^[^\x00]*$')


class Section(Payload):
    id: UUID
    surface: Surface
    kind: Literal['category', 'scene', 'feature', 'source']
    scope: Literal['both', 'agent', 'team'] = 'both'
    title: str = Field(min_length=1, max_length=24, pattern=r'^[^\x00-\x1f]+$')
    description: str = Field(default='', max_length=80, pattern=r'^[^\x00]*$')
    cover: Literal['navy', 'teal', 'indigo'] = 'navy'
    limit: int = Field(default=3, ge=1, le=24)
    source_key: str = Field(default='', max_length=80, pattern=r'^[^\x00-\x1f]*$')
    items: list[Item] = Field(default_factory=list, max_length=500)
    visible: bool = True
    archived: bool = False
    starts_at: AwareDatetime | None = None
    ends_at: AwareDatetime | None = None
    group_ids: list[UUID] = Field(default_factory=list, max_length=200)
    rule: Rule = Field(default_factory=Rule)
    excluded_ids: list[Key] = Field(default_factory=list, max_length=500)

    @model_validator(mode='after')
    def check_values(self):
        if self.starts_at and self.ends_at and self.ends_at <= self.starts_at:
            raise ValueError('invalid interval')
        if self.surface != 'experts' and (self.scope != 'both' or self.kind == 'scene'):
            raise ValueError('expert-only options')
        if self.surface == 'hub':
            if self.kind not in ('source', 'category') or len(self.items) > 24 or any(self.rule.model_dump().values()):
                raise ValueError('invalid hub options')
        if self.kind == 'source':
            if self.surface != 'hub' or self.items or self.excluded_ids:
                raise ValueError('invalid source')
        elif self.source_key:
            raise ValueError('unexpected source key')
        if set(self.excluded_ids).intersection(item.id for item in self.items):
            raise ValueError('conflicting reference')
        for ids in (self.group_ids, self.excluded_ids, [item.id for item in self.items]):
            if len(ids) != len(set(ids)):
                raise ValueError('duplicate reference')
        return self


class Layout(Payload):
    mode: Literal['default', 'custom']
    blocks: list[Section] = Field(max_length=150)

    def checked(self, module: Module):
        if self.mode == 'default' and self.blocks:
            fail(422, 'LAYOUT_DEFAULT', '系统默认布局不能带有自定义板块')
        ids, names = set(), set()
        for block in self.blocks:
            if block.surface not in SURFACES[module] or block.id in ids:
                fail(422, 'LAYOUT_SECTION', '板块标识重复或所属页面不匹配')
            ids.add(block.id)
            if block.archived:
                continue
            name = unicodedata.normalize('NFKC', block.title).strip().casefold()
            if name == '全部':
                fail(422, 'LAYOUT_RESERVED', '“全部”是系统保留入口')
            for scope in (('agent', 'team') if block.scope == 'both' else (block.scope,)):
                key = (block.surface, 'category' if block.kind == 'source' else block.kind, scope, name)
                if key in names:
                    fail(422, 'LAYOUT_TITLE', '同一页面和展示范围内存在重名板块')
                names.add(key)
        return self.model_dump(mode='json')


class Preview(Payload):
    layout: Layout


class Expected(Payload):
    base_revision_id: UUID | None
    expected_version: int = Field(ge=0)


class Draft(Expected):
    layout: Layout


class Publish(Expected):
    request_id: UUID
    expected_digest: str = Field(pattern=r'^[0-9a-f]{64}$')
    reason: str = Field(min_length=1, max_length=200, pattern=r'^[^\x00]+$')
