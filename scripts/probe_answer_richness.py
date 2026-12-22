"""成对发起回答生成请求并收集结构指标，供比较不同设置下的生成效果。

前后两次使用同一会话与用例。真实流式服务产生的私有回答仅保存在 artifacts 中，报告只导出汇总指标。
探测不会插入消息或修改已保存的模型配置。
"""
import argparse
import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from time import monotonic
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.api.deps import permissions_for
from app.core.config import get_settings
from app.core.secrets import decrypt_api_key
from app.integrations.chat_stream import stream_chat
from app.integrations.models import ModelConnection
from app.models.entities import Conversation, Membership, ModelConfig
from app.services.context_builder import estimate, input_budget


# 从指定文件加载用于对照的历史模块，使两组探测可以使用各自的实现。
def saved_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# 基于同一会话与用例向实际流式服务发送请求，保留指标，用于版本间配对比较。
async def run(args):
    from app.modules.rag import context
    from app.services import chat_modes
    if args.variant == 'before':
        chat_modes = saved_module('before_modes', ROOT / 'artifacts/answer-richness/before_chat_modes.py')
        context = saved_module('before_rag', ROOT / 'artifacts/answer-richness/before_rag_context.py')
    engine = create_engine(get_settings().migration_database_url, hide_parameters=True)
    try:
        with Session(engine) as db:
            conv = db.get(Conversation, UUID(args.conversation))
            if conv is None:
                raise ValueError('Conversation not found')
            model = db.get(ModelConfig, conv.model_config_id)
            if model is None or not model.is_enabled:
                raise ValueError('Conversation needs an enabled explicit model')
            member = db.get(Membership, conv.owner_id)
            request = dict(org_id=conv.org_id, owner_id=conv.owner_id, actor_id=member.user_id,
                           permissions=list(permissions_for(db, member)),
                           knowledge_base_ids=list(conv.knowledge_base_ids), request_id='answer-richness-probe')
            connection = ModelConnection(provider=model.provider, model_type='chat', base_url=model.base_url,
                model_name=model.model_name, temperature=model.temperature, max_tokens=model.max_tokens,
                context_window_tokens=model.context_window_tokens,
                api_key=decrypt_api_key(model.api_key_encrypted, model.org_id, model.id) if model.api_key_encrypted else '')
    finally:
        engine.dispose()
    cases = [
        ('rag_design', 'DecisionRAG的设计方案是怎样的', True, []),
        ('rag_followup', '实验是如何设计的', True, [{'messages': [
            {'role': 'user', 'content': 'DecisionRAG的设计方案是怎样的'},
            {'role': 'assistant', 'content': '我们正在讨论 DecisionRAG 的设计。'}]}]),
        ('plain_explanation', 'BM25检索和向量检索如何组合用于知识库问答？', False, []),
        ('explicit_brief', '用一句话解释什么是检索增强生成，不超过60字。', False, []),
    ]
    output = ROOT / 'artifacts/answer-richness'
    output.mkdir(parents=True, exist_ok=True)
    for key, question, rag, turns in cases:
        if args.case and key not in args.case:
            continue
        started = monotonic()
        preamble = chat_modes.preamble(chat_modes.freeze('ask'))
        current = {'role': 'user', 'content': question}
        history = [message for turn in turns for message in turn['messages']]
        _, budget = input_budget(connection.provider, connection.context_window_tokens, connection.max_tokens)
        report = {}
        if rag:
            capacity = 12000 if args.variant == 'before' else get_settings().rag_context_budget
            refs, report = await context.prepare(request, {'question': question, 'turns': turns},
                min(capacity, budget - estimate(preamble + history + [current])), estimate)
            preamble += refs
        messages = preamble + history + [current]
        assert estimate(messages) <= budget
        answer, result = '', {}
        print(json.dumps({'stage': 'start', 'variant': args.variant, 'case': key,
                          'input_estimate': estimate(messages), 'evidence_count': report.get('evidence_count', 0)}), flush=True)
        async for event in stream_chat(connection, messages):
            if event['type'] == 'delta':
                answer += event['text']
            elif event['type'] == 'result':
                result = event
        data = dict(variant=args.variant, case=key, question=question, answer=answer,
                    input_estimate=estimate(messages), input_budget=budget,
                    model=dict(name=connection.model_name, provider=connection.provider,
                               temperature=connection.temperature, max_tokens=connection.max_tokens,
                               context_window_tokens=connection.context_window_tokens),
                    rag=report, result=result, seconds=round(monotonic() - started, 2))
        (output / f'{args.variant}-{key}.json').write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps({'stage': 'complete', 'variant': args.variant, 'case': key,
                          'characters': len(answer), 'finish_reason': result.get('finish_reason'),
                          'seconds': data['seconds']}), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--conversation', required=True)
    parser.add_argument('--variant', choices=['before', 'after'], required=True)
    parser.add_argument('--case', action='append')
    asyncio.run(run(parser.parse_args()))
