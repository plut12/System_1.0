"""由旧 RAG parsers 适配的格式边界；无 Office 自动化和任意路径访问。"""
import csv
import io
import re
import threading
import warnings
import zipfile
from dataclasses import dataclass
from pathlib import PurePosixPath
from collections.abc import Callable

from app.core.config import get_settings
from app.integrations.models import ModelCallError

SUPPORTED = {'.pdf', '.docx', '.xlsx', '.pptx', '.txt', '.md', '.csv', '.png', '.jpg', '.jpeg'}
_ocr_local = threading.local()


@dataclass
class Block:
    text: str
    page: int | None = None
    locator: str = ''


# 清除数据库无法保存的控制字符，规范化为可编码的 UTF-8 文本。
def clean(text: str) -> str:
    return re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', str(text)).encode('utf-8', errors='replace').decode().strip()


# 按支持的编码解码原件，无法识别时返回解析错误，避免把二进制内容误入索引。
def decode(data: bytes) -> str:
    encodings = ('utf-16',) if data.startswith((b'\xff\xfe', b'\xfe\xff')) else ('utf-8-sig', 'gb18030')
    for encoding in encodings:
        try:
            value = data.decode(encoding)
            if '\x00' in value:
                break
            return value
        except UnicodeError:
            continue
    raise ModelCallError('RAG_PARSE_ENCODING', '文本编码无法识别，请转为 UTF-8 后重新上传')


# 在解析压缩文档前检查条目数和解压后总大小，阻止异常归档耗尽资源。
def _zip_guard(data: bytes) -> None:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        infos = archive.infolist()
        if len(infos) > 10000 or sum(item.file_size for item in infos) > 100 * 1024 * 1024:
            raise ModelCallError('RAG_DOCUMENT_LIMIT', 'Office 文档解压后过大，请拆分资料')
        if any(item.flag_bits & 1 for item in infos):
            raise ModelCallError('RAG_PARSE_ENCRYPTED', '请移除文档密码后重新上传')


# 调用 OCR 引擎识别图像，按行收集文本，供扫描件走后续分块流程。
def ocr_image(image) -> str:
    from rapidocr_onnxruntime import RapidOCR
    engine = getattr(_ocr_local, 'engine', None)
    if engine is None:
        engine = _ocr_local.engine = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)
    result, _ = engine(image)
    return '\n'.join(str(row[1]) for row in (result or []) if len(row) > 1 and isinstance(row[1], str))


def parse_document(name: str, data: bytes, progress: Callable[[int, int], None] | None = None) -> list[Block]:
    """解析有界原件；页码/工作表/段落位置用于来源展示。"""
    settings = get_settings()
    suffix = PurePosixPath(name).suffix.lower()
    if suffix not in SUPPORTED:
        raise ModelCallError('RAG_FILE_TYPE', '该格式暂不支持入库，请转换为 PDF、DOCX、XLSX、PPTX 或文本')
    blocks: list[Block] = []
    try:
        if suffix in {'.docx', '.xlsx', '.pptx'}:
            _zip_guard(data)
        if suffix == '.pdf':
            import pymupdf
            import numpy as np
            with pymupdf.open(stream=data, filetype='pdf') as document:
                if document.needs_pass:
                    raise ModelCallError('RAG_PARSE_ENCRYPTED', '请移除 PDF 密码后重新上传')
                if len(document) > settings.rag_max_pages:
                    raise ModelCallError('RAG_DOCUMENT_LIMIT', 'PDF 页数超出处理上限，请拆分资料')
                for index, page in enumerate(document):
                    text = page.get_text('text').strip()
                    # 按页检查，混合扫描/文字 PDF 不会遗漏扫描页；不跨线程共享 PDF 对象。
                    if len(text) < 20 and page.get_images():
                        scale = min(2.0, 2400 / max(page.rect.width, page.rect.height))
                        pixels = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csRGB, alpha=False)
                        image = np.frombuffer(pixels.samples, dtype=np.uint8).reshape(pixels.height, pixels.width, 3)
                        text = ocr_image(image) or text
                    blocks.append(Block(text, index + 1, f'第 {index + 1} 页'))
                    if progress:
                        progress(index + 1, len(document))
                    if sum(len(item.text) for item in blocks) > settings.rag_max_characters:
                        raise ModelCallError('RAG_DOCUMENT_LIMIT', '文档文本过长，请拆分资料')
        elif suffix in {'.png', '.jpg', '.jpeg'}:
            from PIL import Image
            with warnings.catch_warnings():
                warnings.simplefilter('error', Image.DecompressionBombWarning)
                with Image.open(io.BytesIO(data)) as image:
                    if image.width * image.height > 20000000:
                        raise ModelCallError('RAG_DOCUMENT_LIMIT', '图片像素过多，请缩小图片')
                    import numpy as np
                    blocks = [Block(ocr_image(np.array(image.convert('RGB'))), 1, '图片 OCR')]
        elif suffix == '.docx':
            from docx import Document
            from docx.table import Table
            from docx.text.paragraph import Paragraph
            document = Document(io.BytesIO(data))
            for index, child in enumerate(document.element.body.iterchildren()):
                if child.tag.endswith('}p'):
                    blocks.append(Block(Paragraph(child, document).text, locator=f'段落 {index + 1}'))
                elif child.tag.endswith('}tbl'):
                    for row in Table(child, document).rows:
                        blocks.append(Block(' | '.join(cell.text for cell in row.cells), locator=f'表格 {index + 1}'))
        elif suffix == '.pptx':
            from pptx import Presentation
            presentation = Presentation(io.BytesIO(data))
            if len(presentation.slides) > settings.rag_max_pages:
                raise ModelCallError('RAG_DOCUMENT_LIMIT', '幻灯片数量超出处理上限')
            for index, slide in enumerate(presentation.slides, 1):
                lines = []
                for shape in slide.shapes:
                    if shape.has_text_frame:
                        lines.append(shape.text_frame.text)
                    elif shape.has_table:
                        lines.extend(' | '.join(cell.text for cell in row.cells) for row in shape.table.rows)
                if slide.has_notes_slide:
                    lines.append(slide.notes_slide.notes_text_frame.text)
                blocks.append(Block('\n'.join(lines), index, f'幻灯片 {index}'))
        elif suffix == '.xlsx':
            from openpyxl import load_workbook
            workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
            try:
                characters = 0
                for sheet in workbook:
                    initial_blocks = len(blocks)
                    header, batch = '', []
                    for index, row in enumerate(sheet.iter_rows(values_only=True), 1):
                        if index > 100000:
                            raise ModelCallError('RAG_DOCUMENT_LIMIT', '工作表行数过多，请拆分表格')
                        values = ' | '.join('' if value is None else str(value) for value in row)
                        characters += len(values)
                        if characters > settings.rag_max_characters:
                            raise ModelCallError('RAG_DOCUMENT_LIMIT', '工作表文本过长，请拆分表格')
                        if index == 1:
                            header = values
                        else:
                            batch.append(values)
                        if len(batch) == 30:
                            blocks.append(Block(f'[{sheet.title}] 表头: {header}\n' + '\n'.join(batch), locator=f'{sheet.title} 行 {index - 29}–{index}'))
                            batch = []
                    if batch or (header and len(blocks) == initial_blocks):
                        blocks.append(Block(f'[{sheet.title}] 表头: {header}\n' + '\n'.join(batch), locator=sheet.title))
            finally:
                workbook.close()
        elif suffix == '.csv':
            rows = csv.reader(io.StringIO(decode(data)))
            header = ' | '.join(next(rows, []))
            batch = []
            for index, row in enumerate(rows, 2):
                batch.append(' | '.join(row))
                if len(batch) == 30:
                    blocks.append(Block(f'表头: {header}\n' + '\n'.join(batch), locator=f'CSV 行 {index - 29}–{index}'))
                    batch = []
            if batch or (header and not blocks):
                blocks.append(Block(f'表头: {header}\n' + '\n'.join(batch), locator='CSV'))
        else:
            blocks = [Block(part, locator=f'段落 {index + 1}') for index, part in enumerate(re.split(r'\n\s*\n', decode(data))) if part.strip()]
    except ModelCallError:
        raise
    except ImportError:
        raise ModelCallError('RAG_PARSER_UNAVAILABLE', '解析或 OCR 依赖尚未安装，请更新后端依赖后重试') from None
    except Exception:
        raise ModelCallError('RAG_PARSE_FAILED', '文件无法解析，请检查格式、密码或重新导出文件') from None
    result = [Block(clean(item.text), item.page, item.locator) for item in blocks if clean(item.text)]
    if sum(len(item.text) for item in result) > settings.rag_max_characters:
        raise ModelCallError('RAG_DOCUMENT_LIMIT', '文档文本过长，请拆分资料')
    if not result:
        raise ModelCallError('RAG_EMPTY_DOCUMENT', '未提取到可用文本，请检查空白页或扫描图片质量')
    return result
