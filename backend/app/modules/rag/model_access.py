"""复用当前模型库与加密密钥；向量 profile 不包含秘密。"""
import hashlib
import json
from uuid import UUID

from app.core.config import get_settings
from app.core.secrets import decrypt_api_key
from app.integrations.models import ModelCallError, ModelConnection
from app.models.entities import ModelConfig


# 为影响向量兼容性的模型字段生成稳定摘要，供索引与查询核对所用配置。
def stamp(model: ModelConfig) -> dict:
    value = {'id': str(model.id), 'provider': model.provider, 'base_url': model.base_url,
             'model_name': model.model_name, 'input_protocol': 'rawtext_v1'}
    return {**value, 'profile': hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()}


# 按组织和用途重新读取模型配置并核对快照，校验通过后解密凭据，构造有限时长的模型连接。
def connection(db, org_id, snapshot: dict, model_type='embedding') -> ModelConnection:
    model = db.get(ModelConfig, UUID(snapshot['id']))
    if not model or model.org_id != org_id or not model.is_enabled or model.model_type != model_type:
        raise ModelCallError('RAG_MODEL_UNAVAILABLE', '知识库使用的模型已停用或删除，请重新配置并重建索引')
    if stamp(model)['profile'] != snapshot['profile']:
        raise ModelCallError('RAG_MODEL_CHANGED', '嵌入模型配置已变化，请重建索引；当前可使用关键词检索')
    try:
        key = decrypt_api_key(model.api_key_encrypted, model.org_id, model.id) if model.api_key_encrypted else ''
    except ValueError:
        raise ModelCallError('MODEL_SECRET_UNAVAILABLE', '模型密钥无法读取，请联系模型管理员') from None
    return ModelConnection(model.provider, model_type, model.base_url, model.model_name,
        temperature=model.temperature, max_tokens=min(model.max_tokens, 4096), api_key=key,
        request_timeout_seconds=get_settings().rag_model_timeout_seconds, context_window_tokens=model.context_window_tokens)
