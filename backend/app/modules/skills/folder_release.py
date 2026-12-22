"""只为组织目录中的独立 WorkBuddy 技能生成可审核的只读资源清单。"""
from dataclasses import dataclass
import hashlib
from pathlib import PurePosixPath
from typing import Callable

from app.modules.skills.contracts_runtime import SkillRuntime, valid_path


@dataclass
class FolderSkillPlan:
    instructions: str
    index: list[dict]
    warnings: list[str]
    blockers: list[str]

    def runtime(self) -> SkillRuntime | None:
        if not self.index or self.blockers:
            return None
        return SkillRuntime(mode='tool_guided', required_tool_keys=['read_package_resource'],
                            resources=[item['path'] for item in self.index], max_attachments=0)

    def member_length(self, original: str, files: dict[str, str]) -> int:
        def read(entry):
            path = entry['archive_path']
            text = original if path == 'SKILL.md' else files[path]
            return text[entry.get('start'):entry.get('end')]

        return len(member_text(self.instructions, self.index, read))


def member_text(instructions: str, index: list[dict], read: Callable[[dict], str]) -> str:
    """旧目录团队的成员没有工具回合。按索引合并正文与资料，避免传入分段提示或遗漏续文。"""
    parts = [instructions]
    previous = None
    for entry in index:
        path = entry['archive_path']
        if path != previous:
            if path == 'SKILL.md':
                parts[0] = instructions[:entry['start']]
            else:
                parts.append(f'\n\n### {path}\n\n')
            previous = path
        parts.append(read(entry))
    return ''.join(parts)


def _parts(text: str, start: int = 0):
    """按 Unicode 边界和换行分段，保存字符偏移以定位不可变快照中的原文。"""
    while start < len(text):
        raw = text[start:start + 16000].encode()
        end = start + len(raw[:16000].decode('utf-8', errors='ignore'))
        if end < len(text):
            newline = text.rfind('\n', start + (end - start) // 2, end)
            if newline != -1:
                end = newline + 1
        yield start, end
        start = end


def plan(instructions: str, fields: dict, files: dict[str, str]) -> FolderSkillPlan:
    """预览和发布均按同一份包生成索引。只授予宿主机已有的版本资源读取能力。"""
    result = FolderSkillPlan(instructions, [], [], [])
    if fields.get('hooks') or fields.get('context') == 'fork':
        result.blockers.append('独立技能需要钩子或 fork 上下文，目录同步暂不支持。')
    if fields.get('user-invocable') is False or fields.get('disable-model-invocation'):
        result.blockers.append('来源限制了用户或模型调用，不能作为公共技能直接发布。')
    if fields.get('tools') or fields.get('allowed-tools'):
        result.warnings.append('仅使用技能规程及已核准的包内资料。源工具声明不会启用命令、联网或外部文件访问。')
    reserved = 'references/__haigong__/'
    if any(path.startswith(reserved) for path in files):
        result.blockers.append('references/__haigong__/ 为长文分段保留路径，请调整资料目录。')

    def add(path, text, *, offset=0):
        pieces = list(_parts(text, offset))
        multi = len(pieces) > 1 or bool(offset)
        if multi:
            result.warnings.append(f'{path} 的长文本将分为 {len(pieces)} 段按需读取。')
        for number, (start, end) in enumerate(pieces, 1):
            part = path
            if multi:
                part = f'{reserved}{len(result.index) + 1:02d}-{PurePosixPath(path).stem[:80]}-{number:02d}.md'
            raw = text[start:end].encode()
            result.index.append({'path': part, 'archive_path': path, 'size': len(raw),
                                 'kind': 'template' if path.startswith('templates/') else 'reference',
                                 'sha256': hashlib.sha256(raw).hexdigest(),
                                 **({'start': start, 'end': end} if multi else {})})

    # 长正文保留在版本的 definition_instructions。任务只拿到首段和索引，后续逐段核验。
    if len(instructions) > 16000:
        end = instructions.rfind('\n', 8000, 15000) + 1 or 15000
        add('SKILL.md', instructions, offset=end)
        result.instructions = instructions[:end] + (
            '\n\n本技能还有后续规程，按资源清单顺序使用 read_package_resource 读取 '
            'references/__haigong__/ 下的 SKILL 分段。未读部分不能声称已经核实。')
    for path, text in sorted(files.items()):
        if not path.startswith(('references/', 'templates/')):
            continue
        if not valid_path(path) or not text.strip():
            result.warnings.append(f'{path} 只保留在归档中，不作为可读文本。')
            continue
        add(path, text)
    if len(result.index) > 16:
        result.blockers.append('可读资料含分段最多 16 项，请拆分技能或精简参考资料。')
    if result.index:
        result.warnings.append('按需读取资料的技能使用规划模式。单次任务最多读取 16 次，共 64 KB。')
        if sum(item['size'] for item in result.index) > 64000:
            result.warnings.append('资料总量超出单次任务读取预算，须选择与任务相关的部分。')
    return result
