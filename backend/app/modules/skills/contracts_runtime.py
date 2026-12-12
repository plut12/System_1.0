"""Published configuration and the bounded schemas supported by skill execution."""
import json
from math import isfinite
from pathlib import PurePosixPath
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


Key = Annotated[str, Field(pattern=r'^[a-z][a-z0-9_]{0,63}$')]
TOOLS = frozenset({'list_files', 'read_file', 'record_material_note', 'web_search', 'save_markdown',
                   'write_document_section', 'assemble_document', 'read_package_resource'})
SCALARS = {'string': str, 'boolean': bool, 'integer': int, 'number': (int, float)}


def valid_path(path: str) -> bool:
    rel = PurePosixPath(path)
    return (0 < len(path) <= 240 and '\\' not in path and ':' not in path and '\x00' not in path
            and str(rel) == path and not rel.is_absolute() and '..' not in rel.parts
            and len(rel.parts) >= 2 and rel.parts[0] in {'references', 'templates'}
            and rel.suffix.lower() in {'.md', '.txt', '.json', '.yaml', '.yml', '.csv'})


class OutputContract(BaseModel):
    model_config = ConfigDict(extra='forbid')
    kind: Literal['markdown', 'structured', 'artifact'] = 'markdown'
    formats: list[Literal['md']] = Field(default_factory=list, max_length=1)
    min_count: Literal[1] | None = None

    @model_validator(mode='after')
    def artifact_format(self):
        if self.kind == 'artifact':
            if self.formats != ['md'] or self.min_count != 1:
                raise ValueError('当前文件交付需要声明一个 Markdown 文件')
        elif self.formats or self.min_count is not None:
            raise ValueError('只有文件交付支持文件格式和数量约束')
        return self


class SkillRuntime(BaseModel):
    model_config = ConfigDict(extra='forbid')
    mode: Literal['tool_guided', 'stage']
    required_tool_keys: list[Key] = Field(default_factory=list, max_length=8)
    optional_tool_keys: list[Key] = Field(default_factory=list, max_length=8)
    tool_flags: dict[Key, Key] = Field(default_factory=dict, max_length=8)
    resources: list[str] = Field(default_factory=list, max_length=16)
    min_attachments: int = Field(default=0, ge=0, le=10, strict=True)
    max_attachments: int = Field(default=10, ge=0, le=10, strict=True)
    allow_workspace_files: bool = False
    output: OutputContract = Field(default_factory=OutputContract)

    @model_validator(mode='after')
    def check_scope(self):
        keys = self.required_tool_keys + self.optional_tool_keys
        if self.mode == 'stage' and (keys or self.resources or self.min_attachments or self.output.kind != 'markdown'):
            raise ValueError('阶段技能沿用所属执行器的输入和交付契约')
        if self.mode == 'tool_guided' and not keys:
            raise ValueError('工具型技能至少需要一个宿主工具')
        if len(set(keys)) != len(keys) or set(keys) - TOOLS or set(self.tool_flags) - set(self.optional_tool_keys):
            raise ValueError('工具需来自已支持的宿主目录，且可选开关只能绑定可选工具')
        if 'web_search' in keys and 'web_search' not in self.tool_flags:
            raise ValueError('外部检索须经本轮用户通过布尔参数明确选择')
        if self.min_attachments > self.max_attachments or (self.min_attachments and 'read_file' not in self.required_tool_keys):
            raise ValueError('必须读取附件的技能需声明 read_file 及有效的附件数量范围')
        if (self.max_attachments and self.mode == 'tool_guided' and 'read_file' not in keys
                or self.allow_workspace_files and self.mode != 'tool_guided'
                or 'list_files' in keys and not self.allow_workspace_files):
            raise ValueError('文件能力须匹配附件和工作空间范围')
        if self.output.kind == 'artifact' and not {'read_file', 'save_markdown'} <= set(self.required_tool_keys):
            raise ValueError('Markdown 文件交付要求读取和保存文件能力')
        if len(set(self.resources)) != len(self.resources) or any(not valid_path(path) for path in self.resources):
            raise ValueError('参考和模板需使用 references/ 或 templates/ 下的唯一文本路径')
        if self.resources and 'read_package_resource' not in keys:
            raise ValueError('按需读取参考和模板须声明 read_package_resource')
        return self


def _scalar(kind, value):
    expected = SCALARS[kind]
    if kind == 'number':
        return type(value) in expected and (type(value) is int or isfinite(value))
    return type(value) is expected


def validate_schema(schema: dict) -> None:
    """Check the supported flat, finite JSON Schema subset at publication."""
    if not schema:
        return
    properties, required = schema.get('properties', {}), schema.get('required', [])
    if (schema.get('type') != 'object' or set(schema) - {'type', 'properties', 'required', 'additionalProperties'}
            or schema.get('additionalProperties', False) is not False or not isinstance(properties, dict)
            or len(properties) > 16 or not isinstance(required, list) or any(not isinstance(key, str) or key not in properties for key in required)):
        raise ValueError('输入输出仅支持最多 16 个字段的封闭对象')
    for key, field in properties.items():
        if (not isinstance(key, str) or not key or len(key) > 64 or not isinstance(field, dict)
                or not isinstance(field.get('type'), str) or field['type'] not in SCALARS
                or set(field) - {'type', 'title', 'description', 'enum', 'default', 'minLength', 'maxLength'}):
            raise ValueError('参数字段仅支持字符串、布尔值、整数、数字及其枚举')
        for label in ('title', 'description'):
            if label in field and (not isinstance(field[label], str) or len(field[label]) > 500):
                raise ValueError('参数标题和说明必须为不超过 500 字的文本')
        for name in ('minLength', 'maxLength'):
            if name in field and (field['type'] != 'string' or type(field[name]) is not int or not 0 <= field[name] <= 4000):
                raise ValueError('字符串长度约束须在 0 至 4000 之间')
        if field.get('minLength', 0) > field.get('maxLength', 4000):
            raise ValueError('参数最小长度不能大于最大长度')
        if 'enum' in field:
            enum = field['enum']
            if not isinstance(enum, list) or not 1 <= len(enum) <= 20:
                raise ValueError('枚举需包含 1 至 20 个值')
            for value in enum:
                _validate_value(key, {k: v for k, v in field.items() if k != 'enum'}, value)
        if 'default' in field:
            _validate_value(key, field, field['default'])


def _validate_value(key, field, value):
    if (not _scalar(field['type'], value) or ('enum' in field and value not in field['enum'])
            or (isinstance(value, str) and not field.get('minLength', 0) <= len(value) <= field.get('maxLength', 4000))
            or (isinstance(value, str) and '\x00' in value)):
        raise ValueError(f'字段 {key} 不符合技能参数契约')


def validate_values(schema: dict, values: dict, *, defaults=False) -> dict:
    properties = schema.get('properties', {})
    if set(values) - properties.keys():
        raise ValueError('提交了技能未声明的字段')
    result = {name: field['default'] for name, field in properties.items() if defaults and 'default' in field}
    result.update(values)
    if set(schema.get('required', ())) - result.keys():
        raise ValueError('请填写技能必填字段')
    for key, value in result.items():
        _validate_value(key, properties[key], value)
    if len(json.dumps(result, ensure_ascii=False, allow_nan=False).encode()) > 16000:
        raise ValueError('技能参数或结构化输出超过 16 KB')
    return result
