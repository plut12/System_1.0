"""Organization-scoped pilot definition installed as an unpublished draft."""
from app.modules.skills.runtime import ROOT

TECHNICAL_EVIDENCE_KEY = 'technical-report-evidence-review'


def technical_evidence_review() -> dict:
    return {
        'key': TECHNICAL_EVIDENCE_KEY,
        'name': '技术报告证据核对',
        'description': '逐条核对技术报告的结论与附件证据，交付可追溯的 Markdown 核对报告。',
        'instructions': (ROOT / TECHNICAL_EVIDENCE_KEY / 'SKILL.md').read_text(encoding='utf-8').strip(),
        'is_builtin': True, 'uses_releases': True, 'is_enabled': True, 'stage': 'custom',
        'input_schema': {
            'type': 'object', 'additionalProperties': False,
            'properties': {
                'focus': {'type': 'string', 'title': '核对重点', 'maxLength': 500},
                'external_search': {'type': 'boolean', 'title': '允许申请公开资料检索', 'default': False},
            },
        },
        'runtime_config': {
            'mode': 'tool_guided',
            'required_tool_keys': ['read_file', 'read_package_resource', 'save_markdown'],
            'optional_tool_keys': ['web_search', 'record_material_note'],
            'tool_flags': {'web_search': 'external_search'},
            'resources': ['references/evidence-checklist.md', 'templates/review.md'],
            'min_attachments': 1, 'max_attachments': 1,
            'output': {'kind': 'artifact', 'formats': ['md'], 'min_count': 1},
        },
    }
