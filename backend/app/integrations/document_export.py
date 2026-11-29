"""同一结构化正文生成可编辑 DOCX 与嵌入中文字体的 PDF，无 Office 运行依赖。"""
import hashlib
import io
import re
import threading
from pathlib import Path
from xml.sax.saxutils import escape

from app.core.config import get_settings
from app.integrations.models import ModelCallError
from app.modules.agents.manuscript.contracts import Manuscript

_font_lock = threading.Lock()
MIMES = {'docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', 'pdf': 'application/pdf'}


# 定位可用的中文字体文件，优先采用显式配置而非假定操作系统字体路径。
def font_path():
    configured = get_settings().document_cjk_font_path
    candidates = [configured] if configured else [
        'C:/Windows/Fonts/simsun.ttc', 'C:/Windows/Fonts/msyh.ttc',
        '/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc', '/usr/share/fonts/truetype/arphic/uming.ttc']
    return next((Path(p) for p in candidates if p and Path(p).is_file()), None)


# 为 PDF 注册并复用字体名称，确保中文文本能被实际渲染。
def font_name():
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    path = font_path()
    if not path:
        raise ModelCallError('DOCUMENT_FONT_MISSING', 'PDF 中文字体不可用，请配置 DOCUMENT_CJK_FONT_PATH 为中文 TrueType 字体')
    name = 'HG-' + hashlib.sha256(str(path).encode()).hexdigest()[:12]
    with _font_lock:
        if name not in pdfmetrics.getRegisteredFontNames():
            try:
                pdfmetrics.registerFont(TTFont(name, str(path), subfontIndex=0))
                pdfmetrics.registerFontFamily(name, normal=name, bold=name, italic=name, boldItalic=name)
            except Exception:
                raise ModelCallError('DOCUMENT_FONT_INVALID', '配置的字体不支持 PDF 嵌入，请使用可用的中文 TrueType 字体') from None
    return name


# 检查文稿导出依赖和字体是否就绪，为能力目录提供真实可用状态。
def export_ready():
    try:
        font_name()
        return True
    except ModelCallError:
        return False


# 清理不适合文档渲染的控制字符，保留用户可读文本。
def clean(value):
    return re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]', '', value)


# 把结构化文稿节点转换为可排版的文本片段，统一两种导出的内容来源。
def text_parts(doc):
    yield doc.title
    yield doc.introduction
    for section in doc.sections:
        yield section.heading
        for block in section.blocks:
            if block.type == 'paragraph':
                yield block.text
            elif block.type == 'list':
                yield from block.items
            else:
                yield from block.columns
                for row in block.rows:
                    yield from row


# 将已校验终稿排版为 DOCX 字节，设置中文字体、段落、表格及页面信息。
def docx_bytes(doc: Manuscript):
    from lxml import etree
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt, RGBColor
    output = Document()
    # 默认模板的 Title 含主题色下划线；同时清理 stylesWithEffects，防止 Word 恢复装饰。
    for part in output.part.package.parts:
        if str(part.partname) not in ('/word/styles.xml', '/word/stylesWithEffects.xml'):
            continue
        root = part._element if hasattr(part, '_element') else etree.fromstring(part.blob)
        for border in root.iter(qn('w:pBdr')):
            border.getparent().remove(border)
        for style in root.iter(qn('w:style')):
            if style.get(qn('w:styleId')) not in ('Normal', 'Title', 'TitleChar', 'Heading1', 'Heading1Char', 'Heading2', 'Heading2Char', 'ListBullet'):
                continue
            for fonts in style.iter(qn('w:rFonts')):
                for attribute in list(fonts.attrib):
                    if 'theme' in attribute.lower():
                        del fonts.attrib[attribute]
                for attribute in ('ascii', 'hAnsi', 'eastAsia'):
                    fonts.set(qn('w:' + attribute), '宋体')
        if not hasattr(part, '_element'):
            part._blob = etree.tostring(root, xml_declaration=True, encoding='UTF-8', standalone=True)
    page = output.sections[0]
    page.page_width, page.page_height = Cm(21), Cm(29.7)
    page.top_margin = page.bottom_margin = page.left_margin = page.right_margin = Cm(2.5)
    page.header_distance = page.footer_distance = Cm(1.2)
    for name in ['Normal', 'Title', 'Heading 1', 'Heading 2', 'List Bullet']:
        style = output.styles[name]
        style.font.name = '宋体'
        style.element.get_or_add_rPr().rFonts.set(qn('w:eastAsia'), '宋体')
        style.font.color.rgb = RGBColor(0, 0, 0)
        style.font.underline = False
        style.font.size = Pt(11)
        style.paragraph_format.space_after = Pt(8)
        style.paragraph_format.line_spacing = 1.5
    for name, size in [('Title', 22), ('Heading 1', 15), ('Heading 2', 12)]:
        output.styles[name].font.size = Pt(size)
        output.styles[name].font.bold = True
        output.styles[name].paragraph_format.keep_with_next = True
    title = output.add_paragraph(clean(doc.title), style='Title')
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    if doc.introduction:
        output.add_paragraph(clean(doc.introduction))
    for section in doc.sections:
        output.add_heading(clean(section.heading), level=1)
        for block in section.blocks:
            if block.type == 'paragraph':
                para = output.add_paragraph(clean(block.text))
                para.paragraph_format.first_line_indent = Cm(.74)
            elif block.type == 'list':
                for item in block.items:
                    output.add_paragraph(clean(item), style='List Bullet')
            else:
                table = output.add_table(rows=1, cols=len(block.columns))
                table.alignment = WD_TABLE_ALIGNMENT.CENTER
                table.autofit = False
                for col in table.columns:
                    col.width = Cm(16 / len(block.columns))
                repeat = OxmlElement('w:tblHeader')
                table.rows[0]._tr.get_or_add_trPr().append(repeat)
                for index, label in enumerate(block.columns):
                    table.rows[0].cells[index].text = clean(label)
                for values in block.rows:
                    row = table.add_row()
                    for index, value in enumerate(values):
                        row.cells[index].text = clean(value)
                for row_index, row in enumerate(table.rows):
                    for cell in row.cells:
                        cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
                        props = cell._tc.get_or_add_tcPr()
                        borders = OxmlElement('w:tcBorders')
                        for edge in ('top', 'left', 'bottom', 'right'):
                            el = OxmlElement('w:' + edge)
                            for key, value in [('val', 'single'), ('sz', '4'), ('color', 'D9D9D9')]:
                                el.set(qn('w:' + key), value)
                            borders.append(el)
                        props.append(borders)
                        margins = OxmlElement('w:tcMar')
                        for edge in ('top', 'left', 'bottom', 'right'):
                            margin = OxmlElement('w:' + edge)
                            margin.set(qn('w:w'), '100'); margin.set(qn('w:type'), 'dxa'); margins.append(margin)
                        props.append(margins)
                        if row_index == 0:
                            fill = OxmlElement('w:shd'); fill.set(qn('w:fill'), 'EEF1F5'); props.append(fill)
                        for para in cell.paragraphs:
                            para.paragraph_format.space_after = Pt(3)
                            para.paragraph_format.line_spacing = 1.25
                            for run in para.runs:
                                run.font.size = Pt(10)
                                run.bold = row_index == 0
                output.add_paragraph()
    footer = page.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    footer.add_run('第 ')
    field = OxmlElement('w:fldSimple'); field.set(qn('w:instr'), 'PAGE'); footer._p.append(field)
    footer.add_run(' 页')
    output.core_properties.title = clean(doc.title)
    output.core_properties.author = '海工工作台'
    output.core_properties.last_modified_by = '海工工作台'
    result = io.BytesIO(); output.save(result)
    return result.getvalue()


# 将同一终稿结构排版为 PDF 字节，处理字体、表格和分页。
def pdf_bytes(doc: Manuscript):
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, LongTable, TableStyle
    font = font_name()
    glyphs = pdfmetrics.getFont(font).face.charToGlyph
    if any(ord(c) not in glyphs for value in text_parts(doc) for c in clean(value) if not c.isspace()):
        raise ModelCallError('DOCUMENT_GLYPH_MISSING', '文稿含当前 PDF 字体不支持的字符，请更换覆盖这些字符的字体或调整文稿')
    normal = ParagraphStyle('Body', fontName=font, fontSize=11, leading=19, spaceAfter=8, wordWrap='CJK')
    heading = ParagraphStyle('Heading', parent=normal, fontSize=15, leading=23, spaceBefore=14, spaceAfter=9, keepWithNext=True)
    title = ParagraphStyle('Title', parent=normal, fontSize=22, leading=31, spaceAfter=20, alignment=TA_CENTER, keepWithNext=True)
    table_style = ParagraphStyle('Cell', parent=normal, fontSize=10, leading=16, spaceAfter=0)
    # 为 PDF 段落转义正文并转换显式换行；调用方可覆盖默认正文样式。
    p = lambda value, style=normal: Paragraph(escape(clean(value)).replace('\n', '<br/>'), style)
    story = [p(doc.title, title)]
    if doc.introduction:
        story.append(p(doc.introduction))
    for section in doc.sections:
        story.append(p(section.heading, heading))
        for block in section.blocks:
            if block.type == 'paragraph':
                story.append(p(block.text))
            elif block.type == 'list':
                for item in block.items:
                    story.append(p('· ' + item))
            else:
                data = [[p(cell, table_style) for cell in block.columns]]
                data += [[p(cell, table_style) for cell in row] for row in block.rows]
                table = LongTable(data, colWidths=[160 * mm / len(block.columns)] * len(block.columns), repeatRows=1, splitInRow=1)
                table.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#EEF1F5')),
                    ('GRID', (0, 0), (-1, -1), .5, colors.HexColor('#D9D9D9')), ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                    ('LEFTPADDING', (0, 0), (-1, -1), 7), ('RIGHTPADDING', (0, 0), (-1, -1), 7),
                    ('TOPPADDING', (0, 0), (-1, -1), 7), ('BOTTOMPADDING', (0, 0), (-1, -1), 7)]))
                story += [table, Spacer(1, 10)]
    buffer = io.BytesIO()
    # 在每页绘制页脚信息；使用保存/恢复画布状态避免污染正文样式。
    def footer(canvas, page):
        canvas.saveState(); canvas.setFont(font, 9)
        canvas.drawCentredString(A4[0] / 2, 14 * mm, f'第 {page.page} 页'); canvas.restoreState()
    output = SimpleDocTemplate(buffer, pagesize=A4, leftMargin=25 * mm, rightMargin=25 * mm,
        topMargin=25 * mm, bottomMargin=25 * mm, title=clean(doc.title), author='海工工作台')
    output.build(story, onFirstPage=footer, onLaterPages=footer)
    return buffer.getvalue()


# 从统一文稿结构同时生成 DOCX/PDF，供持久发布流程上传私有文件。
def render(doc):
    return {'docx': docx_bytes(doc), 'pdf': pdf_bytes(doc)}
