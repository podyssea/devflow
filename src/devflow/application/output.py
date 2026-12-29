from collections import deque

from devflow.integrations.contracts import OutputStream

OUTPUT_CAPACITY = 64 * 1024


class LiveOutput:
    def __init__(self, capacity: int = OUTPUT_CAPACITY) -> None:
        self._capacity = capacity
        self._chunks: deque[str] = deque()
        self._size = 0
        self.revision = 0
        self.truncated = False

    def append(self, stream: OutputStream, text: str) -> None:
        if not text:
            return

        if stream is OutputStream.STDERR:
            text = "[stderr] " + text
        self._chunks.append(text)
        self._size += len(text)
        self.revision += 1
        while self._size > self._capacity:
            self.truncated = True
            oldest = self._chunks.popleft()
            excess = self._size - self._capacity
            if len(oldest) > excess:
                self._chunks.appendleft(oldest[excess:])
                self._size -= excess
            else:
                self._size -= len(oldest)

    def text(self) -> str:
        return "".join(self._chunks)
