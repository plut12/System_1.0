"""Milvus 边界：调用方必须先在 PostgreSQL 完成知识库授权。"""
import hashlib
from uuid import UUID

from app.core.config import get_settings


class MilvusVectorStore:
    # 按嵌入配置摘要和维度确定知识分块集合，避免不同模型共用不兼容向量。
    def __init__(self, profile: str, dimension: int):
        from pymilvus import MilvusClient
        settings = get_settings()
        if dimension < 2 or dimension > 32768:
            raise ValueError("Invalid embedding dimension")
        self.client = MilvusClient(uri=settings.milvus_uri, token=settings.milvus_token, timeout=4)
        self.collection = "hg_chunks_" + hashlib.sha256(profile.encode()).hexdigest()[:16]
        self.dimension = dimension

    # 创建分块字段与 COSINE 向量索引，已有集合必须匹配声明维度。
    def ensure_collection(self):
        from pymilvus import DataType, MilvusClient
        if self.client.has_collection(self.collection):
            info = self.client.describe_collection(self.collection)
            field = next(f for f in info["fields"] if f["name"] == "embedding")
            if int(field["params"]["dim"]) != self.dimension:
                raise ValueError("Embedding profile dimension mismatch")
            return
        schema = MilvusClient.create_schema(auto_id=False, enable_dynamic_field=False)
        for name in ["chunk_id", "org_id", "kb_id", "document_id"]:
            schema.add_field(name, DataType.VARCHAR, max_length=36, is_primary=name == "chunk_id")
        schema.add_field("document_version", DataType.INT64)
        schema.add_field("embedding", DataType.FLOAT_VECTOR, dim=self.dimension)
        indexes = self.client.prepare_index_params()
        indexes.add_index("embedding", index_type="AUTOINDEX", metric_type="COSINE")
        try:
            self.client.create_collection(self.collection, schema=schema, index_params=indexes)
        except Exception:
            # 多 Worker 可同时首次使用同一模型；仅接受已创建且维度一致的集合。
            if not self.client.has_collection(self.collection):
                raise
            info = self.client.describe_collection(self.collection)
            field = next(f for f in info['fields'] if f['name'] == 'embedding')
            if int(field['params']['dim']) != self.dimension:
                raise ValueError('Embedding profile dimension mismatch') from None

    # 校验分块 UUID 和向量维度后写入组织及知识库范围的数据。
    def upsert(self, org_id: UUID, kb_id: UUID, chunks: list[dict]):
        rows = []
        for chunk in chunks:
            if len(chunk["embedding"]) != self.dimension:
                raise ValueError("Embedding dimension mismatch")
            rows.append({"chunk_id": str(UUID(str(chunk["chunk_id"]))), "org_id": str(org_id),
                         "kb_id": str(kb_id), "document_id": str(UUID(str(chunk["document_id"]))),
                         "document_version": int(chunk["document_version"]), "embedding": chunk["embedding"]})
        return self.client.upsert(self.collection, rows)

    # 只在已授权知识库 ID 集合内检索；调用者必须先完成 SQL 授权。
    def search(self, org_id: UUID, authorized_kb_ids: list[UUID], embedding: list[float], limit: int = 10, *, document_versions: dict | None = None):
        if not authorized_kb_ids:
            return []
        if len(embedding) != self.dimension or not 1 <= limit <= 100:
            raise ValueError("Invalid search parameters")
        kb_values = ",".join('"' + str(UUID(str(k))) + '"' for k in authorized_kb_ids)
        predicate = f'org_id == "{UUID(str(org_id))}" and kb_id in [{kb_values}]'
        if document_versions is not None:
            if not document_versions:
                return []
            clauses = [f'(document_id == "{UUID(str(ident))}" and document_version == {int(version)})'
                       for ident, version in document_versions.items()]
            predicate += ' and (' + ' or '.join(clauses) + ')'
        return self.client.search(self.collection, [embedding], filter=predicate, limit=limit,
                                  output_fields=["chunk_id", "kb_id", "document_id", "document_version"],
                                  consistency_level="Strong")[0]

    def verify(self, org_id: UUID, kb_id: UUID, chunk_ids: list[UUID]) -> None:
        """按主键复核已写向量，发布前不能只依据 upsert 返回值。"""
        values = ','.join('"' + str(UUID(str(ident))) + '"' for ident in chunk_ids)
        rows = self.client.query(self.collection,
            filter=f'org_id == "{org_id}" and kb_id == "{kb_id}" and chunk_id in [{values}]',
            output_fields=['chunk_id'], consistency_level='Strong', timeout=10)
        if {row['chunk_id'] for row in rows} != {str(ident) for ident in chunk_ids}:
            raise ValueError('Incomplete vector publication')

    # 仅删除指定组织、知识库与文档在目标版本及之前的向量，保留更新版本的数据。
    def delete_document(self, org_id: UUID, kb_id: UUID, document_id: UUID, through_version: int) -> None:
        if self.client.has_collection(self.collection):
            self.client.delete(self.collection, filter=f'org_id == "{UUID(str(org_id))}" and kb_id == "{UUID(str(kb_id))}" and '
                f'document_id == "{UUID(str(document_id))}" and document_version <= {int(through_version)}', timeout=10)

    # 关闭向量存储客户端，释放请求使用的连接。
    def close(self):
        self.client.close()
