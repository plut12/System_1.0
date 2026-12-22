"""验证流式文本及时交付，并在密钥跨数据包分割时仍能正确遮蔽敏感内容。"""
import asyncio
import json

import httpx
import pytest

from app.integrations import chat_stream, model_stream
from app.integrations.models import ModelConnection


# 验证普通短输出不会因密钥长度而全部滞留在脱敏缓冲。
def test_normal_text_is_not_buffered_by_api_key_length():
    redactor = model_stream.StreamRedactor('sk-' + 'private-key-' * 80)
    assert redactor.feed('你好') == '你好'
    assert redactor.feed('，这是逐步输出的正文。') == '，这是逐步输出的正文。'
    assert redactor.pending == ''


# 验证流式脱敏仅保留可能是秘密前缀的尾部，不拖延无关文本。
def test_only_a_possible_secret_prefix_is_held():
    redactor = model_stream.StreamRedactor('sk-private-key')
    assert redactor.feed('正文 sk-pr') == '正文 '
    assert redactor.pending == 'sk-pr'
    assert redactor.feed('ivate-key 继续') == '[已隐藏] 继续'
    assert redactor.feed(' sk-') == ' '
    assert redactor.feed('普通内容') == 'sk-普通内容'
    assert redactor.feed(' sk-pr') == ' '
    assert redactor.feed('', final=True) == 'sk-pr'


# 验证任意分片边界下的流式脱敏与整段脱敏结果一致。
@pytest.mark.parametrize('secret', ['', 'x', 'abab', 'aaaa', 'sk-test-secret', '密钥甲乙'])
@pytest.mark.parametrize('width', [1, 3, 17, 200])
def test_redaction_matches_whole_text_for_arbitrary_packet_boundaries(secret, width):
    text = '安全正文。' + secret * 2 + ' abababaaaa ' + secret + ' 尾部 ' + secret[:3]
    redactor = model_stream.StreamRedactor(secret)
    chunks = [redactor.feed(text[index:index + width]) for index in range(0, len(text), width)]
    chunks.append(redactor.feed('', final=True))
    assert ''.join(chunks) == (text.replace(secret, '[已隐藏]') if secret else text)
    assert not redactor.pending


# 验证上游尚未结束时首个短增量已到达，保证界面是真流式交付。
@pytest.mark.parametrize('provider', ['api', 'ollama'])
@pytest.mark.parametrize('entrypoint', ['conversation', 'model_test'])
def test_first_short_delta_arrives_before_upstream_can_finish(monkeypatch, provider, entrypoint):
    secret = 'sk-' + 'synthetic-long-key-' * 20

    # 把受控内容包装成有效协议帧，保留分片边界以测试首段实时到达。 覆盖约束：上游尚未结束时首个短增量已到达，保证界面是真流式交付。
    def frame(text='', done=False):
        if provider == 'ollama':
            return (json.dumps({'message': {'content': text}, 'done': done}, ensure_ascii=False) + '\n').encode()
        if done:
            return b'data: [DONE]\n\n'
        return ('data: ' + json.dumps({'choices': [{'delta': {'content': text}}]}, ensure_ascii=False) + '\r\n\r\n').encode()

    # 在独立异步循环中执行并收尾本场景，避免测试驱动与事件循环状态相互干扰。 覆盖约束：上游尚未结束时首个短增量已到达，保证界面是真流式交付。
    async def run():
        release = asyncio.Event()

        class GatedStream(httpx.AsyncByteStream):
            closed = False
            finished = False

            # 按受控顺序产生分片；可通过门控等待确保上游尚未结束时已交付首段。 覆盖约束：上游尚未结束时首个短增量已到达，保证界面是真流式交付。
            async def __aiter__(self):
                raw = frame('你好')
                # 在模拟读取边界处同时切分 UTF-8 字符和 SSE、NDJSON 帧。
                for index in range(0, len(raw), 2):
                    yield raw[index:index + 2]
                await release.wait()
                yield frame(' ' + secret[:7])
                yield frame(secret[7:] + ' 结束')
                self.finished = True
                yield frame(done=True)

            # 记录上游流被关闭，供取消、失败与超时资源回收断言使用。 覆盖约束：上游尚未结束时首个短增量已到达，保证界面是真流式交付。
            async def aclose(self):
                self.closed = True

        upstream = GatedStream()

        # 返回本场景的受控 HTTP 响应并捕获真实请求，避免用远程模型质量影响回归。 覆盖约束：上游尚未结束时首个短增量已到达，保证界面是真流式交付。
        def handler(request):
            if request.method == 'GET':
                return httpx.Response(200, json={'models': []})
            assert json.loads(request.content)['stream'] is True
            return httpx.Response(200, stream=upstream)

        # 为门控流创建本地传输客户端，允许测试控制上游何时完成。 覆盖约束：上游尚未结束时首个短增量已到达，保证界面是真流式交付。
        def client():
            return httpx.AsyncClient(transport=httpx.MockTransport(handler), trust_env=False)

        monkeypatch.setattr(chat_stream, 'make_async_client', client)
        monkeypatch.setattr(model_stream, 'make_async_client', client)
        connection = ModelConnection(provider, 'chat', 'http://provider.test', 'test-model', api_key=secret)
        stream = (chat_stream.stream_chat(connection, [{'role': 'user', 'content': 'hello'}])
                  if entrypoint == 'conversation' else model_stream.stream_chat_test(connection))
        try:
            while True:
                event = await asyncio.wait_for(anext(stream), timeout=1)
                if event['type'] == 'delta':
                    break
            assert event['text'] == '你好'
            assert not release.is_set() and not upstream.finished
            release.set()
            remaining = [item async for item in stream]
            assert event['text'] + ''.join(item['text'] for item in remaining if item['type'] == 'delta') == '你好 [已隐藏] 结束'
            assert remaining[-1]['type'] == 'result'
            assert upstream.closed
        finally:
            release.set()
            await stream.aclose()

    asyncio.run(run())
