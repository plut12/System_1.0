# 定义文稿请求、大纲、章节和审校结果的结构，并支持将结构化文稿转为 Markdown。
from typing import Annotated, Literal
from uuid import UUID, NAMESPACE_URL, uuid5

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.modules.base import ExtensionInput

VERSION_ID = uuid5(NAMESPACE_URL, 'haigong:agents:manuscript:1')
STEPS = ('planning', 'drafting', 'reviewing', 'exporting')
LABELS = {'queued': '等待执行', 'planning': '规划提纲', 'drafting': '起草正文', 'reviewing': '审校修订', 'exporting': '排版导出', 'completed': '已完成'}
KINDS = {'report': '报告', 'proposal': '方案', 'summary': '总结', 'speech': '发言稿', 'article': '文章', 'memo': '备忘录'}


class ManuscriptRequest(ExtensionInput):
    expected_workspace_revision: int | None = Field(default=None, ge=0, strict=True)
    workspace_file_ids: list[UUID] = Field(default_factory=list, max_length=10)
    expected_permission_revision: int | None = Field(default=None, ge=0, strict=True)
    client_request_id: UUID
    model_config_id: UUID
    conversation_id: UUID | None = None
    agent_key: str = Field(default='manuscript', pattern=r'^[a-z][a-z0-9_-]{1,63}$')
    title: str = Field(min_length=1, max_length=120)
    requirements: str = Field(min_length=1, max_length=6000)
    kind: Literal['report', 'proposal', 'summary', 'speech', 'article', 'memo'] = 'report'
    audience: str = Field(default='相关工作负责人', min_length=1, max_length=200)
    tone: Literal['formal', 'concise', 'accessible'] = 'formal'
    target_length: int = Field(default=1800, ge=300, le=6000)
    reference_text: str = Field(default='', max_length=12000)

    # 拒绝输入文本中的 NUL 空字符，避免不可见控制字符进入文稿排版；不把 JSON null 转换为正文。
    @field_validator('title', 'requirements', 'audience', 'reference_text')
    @classmethod
    def no_null(cls, value):
        if '\x00' in value:
            raise ValueError('文本不能包含空字符')
        return value


class Node(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    # 拒绝文稿节点序列化结果中的 NUL 空字符；结构与长度限制由各字段及整体契约分别校验。
    @model_validator(mode='after')
    def safe_json(self):
        if '\\u0000' in self.model_dump_json():
            raise ValueError('模型输出不能包含空字符')
        return self


class Paragraph(Node):
    type: Literal['paragraph']
    text: str = Field(min_length=1, max_length=6000)


class BulletList(Node):
    type: Literal['list']
    items: list[Annotated[str, Field(min_length=1, max_length=2000)]] = Field(min_length=1, max_length=30)


class Table(Node):
    type: Literal['table']
    columns: list[Annotated[str, Field(min_length=1, max_length=100)]] = Field(min_length=1, max_length=6)
    rows: list[list[Annotated[str, Field(max_length=1000)]]] = Field(min_length=1, max_length=40)

    # 校验表头与各行列数一致，避免 DOCX/PDF 渲染时发生结构错位。
    @model_validator(mode='after')
    def width(self):
        if any(len(row) != len(self.columns) for row in self.rows):
            raise ValueError('表格每行必须与表头列数一致')
        return self


Block = Annotated[Paragraph | BulletList | Table, Field(discriminator='type')]


class Section(Node):
    heading: str = Field(min_length=1, max_length=160)
    blocks: list[Block] = Field(min_length=1, max_length=30)


class Manuscript(Node):
    title: str = Field(min_length=1, max_length=120)
    introduction: str = Field(default='', max_length=3000)
    sections: list[Section] = Field(min_length=1, max_length=16)

    # 约束整篇文稿的结构规模，防止异常模型输出导致过量排版资源消耗。
    @model_validator(mode='after')
    def bounded(self):
        if len(self.model_dump_json()) > 100000:
            raise ValueError('文稿结构过大')
        return self


class Outline(Node):
    sections: list[Annotated[str, Field(min_length=1, max_length=240)]] = Field(min_length=1, max_length=12)


class Review(Node):
    notes: list[Annotated[str, Field(max_length=1000)]] = Field(default_factory=list, max_length=10)
    document: Manuscript


# 将通过契约校验的文稿结构转换为 Markdown，统一会话预览与复制内容。
def markdown(doc: Manuscript) -> str:
    parts = ['# ' + doc.title, doc.introduction]
    for section in doc.sections:
        parts.append('## ' + section.heading)
        for block in section.blocks:
            if block.type == 'paragraph':
                parts.append(block.text)
            elif block.type == 'list':
                parts.append('\n'.join('- ' + item for item in block.items))
            else:
                # 转义表格分隔符并折叠单元格换行，防止正文破坏 Markdown 表格结构。
                escape = lambda s: s.replace('|', '\\|').replace('\n', ' ')
                parts.append('| ' + ' | '.join(map(escape, block.columns)) + ' |\n| ' + ' | '.join(['---'] * len(block.columns)) + ' |\n' + '\n'.join('| ' + ' | '.join(map(escape, row)) + ' |' for row in block.rows))
    return '\n\n'.join(part for part in parts if part)
