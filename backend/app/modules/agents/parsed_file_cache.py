"""在进程内缓存已解析的文件文本，减少分页读取同一原件时的重复解析。

缓存仅复用不可变解析结果，每次读取仍须检查当前权限。
"""
from collections import OrderedDict
from concurrent.futures import Future
from dataclasses import dataclass
import sys
from threading import Lock
from time import monotonic
from typing import Callable, NamedTuple


class ParsedText(NamedTuple):
    text: str
    page_count: int


@dataclass(frozen=True)
class _Entry:
    value: ParsedText
    expires_at: float
    size: int


class ParsedTextCache:
    """仅在调用方核验访问权限和当前文件字节后复用解析结果。同键请求可共用一个 Future，但每次调用都须自行复核。键与内容大小、条目数共同限制内存使用；缓存不持有存储句柄或 OCR 对象，也不保存超限结果和失败结果。"""

    # 配置总字节数、单项大小、条目数和过期时间，并初始化共享解析任务及缓存锁。
    def __init__(self, *, max_bytes=32 * 1024 * 1024, max_item_bytes=8 * 1024 * 1024,
                 max_entries=32, ttl_seconds=300, clock=monotonic):
        self.max_bytes = max_bytes
        self.max_item_bytes = max_item_bytes
        self.max_entries = max_entries
        self.ttl_seconds = ttl_seconds
        self.clock = clock
        self._entries: OrderedDict[tuple, _Entry] = OrderedDict()
        self._pending: dict[tuple, Future] = {}
        self._bytes = 0
        self._lock = Lock()

    # 估算键、已解析文本和关联对象占用的内存，供缓存容量控制使用。
    @staticmethod
    def _size(key: tuple, value: ParsedText) -> int:
        # 主要内存开销按保留的数据计量，容器额外开销由条目数上限约束。
        return (sys.getsizeof(value.text) + sys.getsizeof(value) + sys.getsizeof(value.page_count)
                + sys.getsizeof(key) + sum(sys.getsizeof(part) for part in key) + 256)

    # 按当前时钟移除过期条目，并从累计容量中扣除其大小。
    def _expire(self, now: float) -> None:
        for key, entry in list(self._entries.items()):
            if entry.expires_at <= now:
                self._bytes -= self._entries.pop(key).size

    # 同键并发读取共用解析结果；失败会通知等待者且不缓存，成功仅在大小限制内进入有过期时间的缓存。
    def get_or_parse(self, key: tuple, parse: Callable[[], ParsedText]) -> ParsedText:
        with self._lock:
            self._expire(self.clock())
            cached = self._entries.get(key)
            if cached is not None:
                self._entries.move_to_end(key)
                return cached.value
            pending = self._pending.get(key)
            if pending is not None:
                owner = False
            elif len(self._pending) < self.max_entries:
                pending = self._pending[key] = Future()
                owner = True
            else:
                pending, owner = None, True

        if not owner:
            return pending.result()
        try:
            value = parse()
            size = self._size(key, value)
            with self._lock:
                now = self.clock()
                self._expire(now)
                if (self.max_entries > 0 and self.ttl_seconds > 0
                        and size <= min(self.max_item_bytes, self.max_bytes)):
                    previous = self._entries.pop(key, None)
                    if previous is not None:
                        self._bytes -= previous.size
                    while self._entries and (len(self._entries) >= self.max_entries
                                             or self._bytes + size > self.max_bytes):
                        _, expired = self._entries.popitem(last=False)
                        self._bytes -= expired.size
                    self._entries[key] = _Entry(value, now + self.ttl_seconds, size)
                    self._bytes += size
            if pending is not None:
                pending.set_result(value)
            return value
        except BaseException as error:
            if pending is not None:
                pending.set_exception(error)
            raise
        finally:
            if pending is not None:
                with self._lock:
                    if self._pending.get(key) is pending:
                        del self._pending[key]
