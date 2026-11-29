"""适配旧 services/splitter.py：章/节/条聚合、句界滑窗与定位。"""
import re
from app.modules.rag.parsing import Block

NUMBER = '0-9０-９一二三四五六七八九十百千零'
CHAPTER = re.compile(rf'^\s*第[{NUMBER}]{{1,6}}章')
SECTION = re.compile(rf'^\s*第[{NUMBER}]{{1,6}}节')
ARTICLE = re.compile(rf'^\s*第[{NUMBER}]{{1,6}}条')


# 按长度和重叠量生成滑动窗口，优先在句界截断并确保游标持续前进。
def windows(text: str, size: int, overlap: int):
    start = 0
    while start < len(text):
        end = min(len(text), start + size)
        if end < len(text):
            sample = text[start + size // 2:end]
            for pattern in (r'\n\s*\n', r'[。！？.!?]\s*', r'[；;]\s*', r'\n'):
                matches = list(re.finditer(pattern, sample))
                if matches:
                    end = start + size // 2 + matches[-1].end()
                    break
        content = text[start:end].strip()
        if content:
            yield content, start
        if end >= len(text):
            return
        start = max(start + 1, end - overlap)


# 按章、节、条和原始位置聚合解析块，再切为有重叠的检索片段，保留标题层次供来源定位。
def split_blocks(blocks: list[Block], size: int = 900, overlap: int = 120) -> list[dict]:
    if not 256 <= size <= 3000 or not 0 <= overlap < size / 2:
        raise ValueError('Invalid chunk settings')
    groups = []
    structured = any(CHAPTER.match(line) or ARTICLE.match(line) for block in blocks for line in block.text.splitlines())
    if structured:
        chapter, section, title = '', '', ''
        lines, page, locator = [], None, ''
        # 将当前已累计的正文与位置组成一组，再清空缓冲以接收下一段。
        def flush():
            nonlocal lines
            if lines:
                groups.append((Block('\n'.join(lines), page, locator), title))
                lines = []
        for block in blocks:
            if lines and block.page != page:
                flush()
            for line in block.text.splitlines():
                line = line.strip()
                if CHAPTER.match(line):
                    flush(); chapter, section, title = line[:160], '', line[:160]
                    page, locator, lines = block.page, block.locator, [line]
                elif SECTION.match(line):
                    flush(); section = line[:160]; title = ' / '.join(filter(None, (chapter, section)))
                    page, locator, lines = block.page, block.locator, [line]
                elif ARTICLE.match(line):
                    flush(); title = ' / '.join(filter(None, (chapter, section, line[:160])))
                    page, locator = block.page, block.locator
                    lines = [line]
                elif line:
                    if not lines:
                        page, locator = block.page, block.locator
                    lines.append(line)
        flush()
    else:
        # 保留表格/段落定位。跨块合并到接近块长，减少短段切成碎片。
        batch, length = [], 0
        for block in blocks:
            if batch and (length + len(block.text) > size or block.page != batch[-1].page or block.locator.startswith(('CSV', '幻灯片'))):
                groups.append((Block('\n\n'.join(item.text for item in batch), batch[0].page, batch[0].locator), ''))
                batch, length = [], 0
            batch.append(block); length += len(block.text) + 2
        if batch:
            groups.append((Block('\n\n'.join(item.text for item in batch), batch[0].page, batch[0].locator), ''))
    result = []
    for block, title in groups:
        prefix = f'【{title[:min(120, size // 3)]}】\n' if title else ''
        for part, _ in windows(block.text, size - len(prefix), min(overlap, (size - len(prefix)) // 2 - 1)):
            result.append({'content': prefix + part, 'chapter_path': title, 'page': block.page, 'locator': block.locator})
    return result
