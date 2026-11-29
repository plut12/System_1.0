"""写入文本前复用的输入字符校验。"""
from typing import Annotated

from pydantic import AfterValidator


def database_text(value: str) -> str:
    """拒绝 PostgreSQL / UTF-8 不能存储的字符，保留合法正文及空白。"""
    if '\x00' in value or any(0xD800 <= ord(character) <= 0xDFFF for character in value):
        raise ValueError('文本包含无效字符')
    return value


DatabaseText = Annotated[str, AfterValidator(database_text)]
