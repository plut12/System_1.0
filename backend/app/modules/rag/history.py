"""历史引用仍须实时授权，不能从已保存片段绕过撤销权限。"""
from uuid import UUID
from sqlalchemy.orm import Session
from sqlalchemy import select, func
from app.models.entities import FileAsset
from app.models.knowledge import KnowledgeBase, KnowledgeDocument
from app.modules.rag import catalog
from app.modules.base import ExecutionScope
from app.services.knowledge_access import doc_predicate


# 历史证据只保留仍可访问且原件可用的来源；已删除或撤权正文不能再次返回。
def sanitize(db: Session, scope: ExecutionScope, report: dict) -> dict:
    report = dict(report)
    candidates = report.get('candidates', [])
    ids = [UUID(item['document_id']) for item in candidates]
    allowed = set()
    if 'rag:read' in scope.permissions and ids:
        rows = db.scalars(select(KnowledgeDocument.id).join(KnowledgeBase,
            (KnowledgeDocument.org_id == KnowledgeBase.org_id) & (KnowledgeDocument.knowledge_base_id == KnowledgeBase.id)).join(FileAsset,
            (KnowledgeDocument.org_id == FileAsset.org_id) & (KnowledgeDocument.file_id == FileAsset.id)).where(
            KnowledgeDocument.org_id == scope.org_id, KnowledgeDocument.id.in_(ids), KnowledgeDocument.status != 'deleted',
            KnowledgeDocument.active_version > 0, FileAsset.status == 'ready', catalog.readable(scope), doc_predicate()))
        allowed = {str(ident) for ident in rows}
    downloads = {str(ident) for ident in db.scalars(select(KnowledgeDocument.id).where(
        KnowledgeDocument.id.in_([UUID(ident) for ident in allowed]), func.kg_doc(KnowledgeDocument.id, 'doc.download')))} if allowed else set()
    report['candidates'] = [{**item, 'can_download': item['document_id'] in downloads} for item in candidates if item['document_id'] in allowed]
    report['citations'] = [{**item, 'can_download': item['document_id'] in downloads} for item in report.get('citations', []) if item['document_id'] in allowed]
    if len(report['candidates']) < len(candidates):
        report['state'] = 'unavailable'
        report['evidence_count'] = len(report['candidates'])
    return report
