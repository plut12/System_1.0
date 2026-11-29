# 封装个人记忆向量的写入、检索和删除，按组织与所有者限定检索范围。
import hashlib
from uuid import UUID, uuid4
from app.core.config import get_settings


class MemoryVectors:
    # 按嵌入配置和维度确定个人记忆集合，建立受认证的 Milvus 客户端。
    def __init__(self, profile, dimension, timeout=4):
        from pymilvus import MilvusClient
        s = get_settings()
        self.client = MilvusClient(uri=s.milvus_uri, token=s.milvus_token, timeout=timeout, alias='hg-memory-' + uuid4().hex)
        self.collection = 'hg_memories_' + profile[:16] + '_' + str(dimension)
        self.profile, self.dimension, self.timeout = profile, dimension, timeout

    # 按需创建或检查集合字段与向量维度，拒绝复用不兼容的索引。
    def ensure(self):
        from pymilvus import DataType, MilvusClient
        if self.client.has_collection(self.collection, timeout=self.timeout):
            return
        schema = MilvusClient.create_schema(auto_id=False, enable_dynamic_field=False)
        for field, size in [('vector_key', 64), ('memory_id', 36), ('org_id', 36), ('owner_id', 36)]:
            schema.add_field(field, DataType.VARCHAR, max_length=size, is_primary=field == 'vector_key')
        for field in ['content_version', 'memory_epoch']:
            schema.add_field(field, DataType.INT64)
        schema.add_field('embedding', DataType.FLOAT_VECTOR, dim=self.dimension)
        index = self.client.prepare_index_params(); index.add_index('embedding', index_type='AUTOINDEX', metric_type='COSINE')
        self.client.create_collection(self.collection, schema=schema, index_params=index, timeout=self.timeout)

    # 写入绑定组织、成员、记忆版本和清空代次的向量，正文仍以 SQL 为准。
    def upsert(self, org_id, owner_id, memory_id, version, epoch, vector):
        self.ensure()
        key = hashlib.sha256(f'{memory_id}:{version}:{epoch}:{self.profile}'.encode()).hexdigest()
        return self.client.upsert(self.collection, [{'vector_key': key, 'memory_id': str(memory_id),
            'org_id': str(org_id), 'owner_id': str(owner_id), 'content_version': version,
            'memory_epoch': epoch, 'embedding': vector}], timeout=self.timeout)

    # 在组织及成员范围检索候选；返回结果必须由关系库复核权限和版本。
    def search(self, org_id, owner_id, epoch, vector):
        if not self.client.has_collection(self.collection, timeout=self.timeout):
            return []
        predicate = f'org_id == "{UUID(str(org_id))}" and owner_id == "{UUID(str(owner_id))}" and memory_epoch == {int(epoch)}'
        return self.client.search(self.collection, [vector], filter=predicate, limit=20,
            output_fields=['memory_id', 'content_version', 'memory_epoch'], consistency_level='Strong', timeout=self.timeout)[0]

    # 释放 Milvus 客户端连接，供调用方在 finally 中清理。
    def close(self):
        self.client.close()

    # 删除指定记忆版本的向量，避免清理旧任务误删新版本。
    def delete_version(self, memory_id, version, epoch):
        key = hashlib.sha256(f'{memory_id}:{version}:{epoch}:{self.profile}'.encode()).hexdigest()
        self.client.delete(self.collection, ids=[key], timeout=self.timeout)


# 跨已知个人记忆集合清理目标条目的向量，忘记后仍可执行隐私清理。
def delete_memory_vectors(org_id, owner_id, memory_id):
    # 清理所有相关向量配置（含已停用配置），只触及本记忆关联的集合。
    from pymilvus import MilvusClient
    s = get_settings()
    client = MilvusClient(uri=s.milvus_uri, token=s.milvus_token, timeout=4, alias='hg-memory-delete-' + uuid4().hex)
    try:
        predicate = f'org_id == "{UUID(str(org_id))}" and owner_id == "{UUID(str(owner_id))}" and memory_id == "{UUID(str(memory_id))}"'
        for collection in client.list_collections(timeout=4):
            if collection.startswith('hg_memories_'):
                client.delete(collection, filter=predicate, timeout=4)
    finally:
        client.close()
