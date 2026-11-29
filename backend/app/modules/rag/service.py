"""异步边界：耗时检索和短数据库事务在线程中执行。"""
import asyncio
from app.modules.base import ExecutionScope
from app.modules.rag import catalog, retrieval
from app.modules.rag.contracts import IndexJobRef, IndexRequest, RetrievalRequest, RetrievalResult


class KnowledgeRagService:
    # 把同步检索调度到工作线程，在异步 API 中等待结果。
    async def retrieve(self, scope: ExecutionScope, body: RetrievalRequest) -> RetrievalResult:
        return await asyncio.to_thread(retrieval.retrieve, scope, body)

    # 将入库请求放入工作线程的短事务，完成登记后即返回任务信息。
    async def enqueue_index(self, scope: ExecutionScope, body: IndexRequest, *, reindex: bool = False) -> IndexJobRef:
        # 在当前成员的数据范围内写入索引任务，重建请求沿用相同的权限边界。
        def submit():
            with catalog.scoped(scope) as db:
                return catalog.enqueue(db, scope, body, reindex=reindex)
        return await asyncio.to_thread(submit)


service = KnowledgeRagService()
