"""按依赖与成员权限列出工作流工具及可以在对话中直接选择的动作。"""
from importlib.util import find_spec

from app.integrations.document_export import export_ready
from app.modules.tools.contracts import ToolDefinition


# 按导出依赖就绪情况和实际权限返回内置工具卡片，不允许数据库动态注册脚本。
def catalog(permissions=None, *, sandbox_enabled=True) -> list[ToolDefinition]:
    docx_ready = find_spec('docx') is not None
    pdf_ready = find_spec('reportlab') is not None and export_ready()
    items = [
        ToolDefinition(key='export-docx', name='Word 文档导出', category='文档处理', icon='file-text',
            description='将文稿的标题、段落、列表和表格排版为可编辑的 Word 文档。',
            output_formats=['DOCX'], available=docx_ready,
            unavailable_reason=None if docx_ready else 'Word 文档导出依赖尚未就绪'),
        ToolDefinition(key='export-pdf', name='PDF 文档导出', category='文档处理', icon='file-down',
            description='生成嵌入中文字体的 PDF 文档，保留标题、表格与分页。',
            output_formats=['PDF'], available=pdf_ready,
            unavailable_reason=None if pdf_ready else 'PDF 导出依赖或中文字体尚未就绪'),
    ]
    if permissions is not None:
        from app.core.config import get_settings
        from app.modules.agents.loop_tools import TOOL_PERMISSIONS
        from app.modules.agents.sandbox_execution import accepting, configured
        from app.sandbox.contract import TOOL, LABEL

        allowed = sandbox_enabled and accepting() and configured() and (TOOL_PERMISSIONS[TOOL] | {'chat:use', 'agents:use'}).issubset(permissions)
        settings = get_settings()
        projects = allowed and settings.sandbox_allow_projects
        items.append(ToolDefinition(key=TOOL, name=LABEL, description='在隔离容器统计 CSV 的行数、缺失值和数值列范围，生成新的统计摘要。',
            category='数据处理', icon='workflow', output_formats=['CSV'], invocation_mode='planner',
            sandbox_allow_projects=projects, sandbox_allow_devices=projects and settings.sandbox_allow_devices,
            available=allowed, unavailable_reason=None if allowed else '需要组织启用 Runner 并授予隔离执行权限'))
        names = {'record_material_note': '材料证据笔记', 'web_search': '公开资料检索', 'list_files': '文件空间目录', 'read_file': '资料文件读取',
                 'save_markdown': 'Markdown 交付', 'execute_skill': '自动调用 Skill', 'export_document': '文稿工作流导出',
                 'load_skill': '加载技能规程', 'read_package_resource': '读取包内参考',
                 'write_document_section': '撰写文档章节', 'assemble_document': '合并完整文稿'}
        descriptions = {
            'record_material_note': '保存原文摘录、来源位置和待核实解读，供后续写作追溯材料依据。',
            'web_search': '从论文、百科与开源项目资料中查找相关信息，保留可核查的来源链接。',
            'list_files': '查找当前账号文件空间中的资料，为分析任务选择原始文件。',
            'read_file': '分段读取自己的 PDF、Office、文本或图片资料，保留原文位置与后续读取进度。',
            'save_markdown': '把任务成果保存为 Markdown 文档，并在会话中提供下载。',
            'execute_skill': '按任务需要选择已启用的 Skill，应用对应的专业工作方法。',
            'export_document': '将文稿工作流终稿或本任务已保存的 Markdown 导出为 Word 或 PDF 文件。',
            'write_document_section': '根据当前要求和已保存来源分节写作，每节保存为独立 Markdown，保留长度与校验值。',
            'assemble_document': '按指定顺序读取本任务已保存章节的全文，合并为完整 Markdown 文稿。',
            'load_skill': '按需加载已获准的 Skill 规程，供当前任务继续执行。',
            'read_package_resource': '读取专家或 Skill 包内有界文本参考，不访问服务器文件路径。'}
        for key, name in names.items():
            allowed = (TOOL_PERMISSIONS[key] | {'chat:use', 'agents:use'}).issubset(permissions)
            items.append(ToolDefinition(key=key, name=name, description=descriptions[key],
                category='规划执行', icon='workflow', output_formats=['规划执行'], invocation_mode='planner',
                available=allowed, unavailable_reason=None if allowed else '当前角色缺少规划执行或相关文件/技能权限'))
    from app.modules.agents.turn_capabilities import DIRECT_TOOLS
    for item in items:
        write_allowed = permissions is None or 'files:write' in permissions
        item.direct_supported = item.key in DIRECT_TOOLS
        item.direct_available = (item.available and item.direct_supported
            and (not item.key.startswith('export-') or write_allowed))
        if item.key.startswith('export-') and not write_allowed:
            item.unavailable_reason = '导出文件需要文件写入权限'
    return items
