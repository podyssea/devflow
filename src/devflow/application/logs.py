import re
from collections import OrderedDict, deque
from dataclasses import dataclass, field, replace
from time import monotonic

from devflow.domain.remote import LogRecord

FRAME = re.compile(r'^\s*File "([^"]+)", line (\d+)(?:, in (.+))?')
EXCEPTION = re.compile(r"^([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)(?::\s*(.*))?$")
TRACEBACK = "Traceback (most recent call last):"
CHAIN_MARKERS = (
    "During handling of the above exception, another exception occurred:",
    "The above exception was the direct cause of the following exception:",
)


@dataclass(frozen=True)
class Frame:
    file: str
    line: int
    function: str


@dataclass(frozen=True)
class Trace:
    source: str
    frames: tuple[Frame, ...]
    exceptions: tuple[str, ...]
    context: tuple[str, ...]


@dataclass
class SourceTrace:
    nearby: deque[str] = field(default_factory=lambda: deque(maxlen=4))
    context: deque[str] = field(default_factory=lambda: deque(maxlen=40))
    frames: list[Frame] = field(default_factory=list)
    exceptions: list[str] = field(default_factory=list)
    active: bool = False
    completed: bool = False
    last_seen: float = 0


class TracebackParser:
    def __init__(self) -> None:
        self._sources: OrderedDict[str, SourceTrace] = OrderedDict()
        self.detected: deque[Trace] = deque(maxlen=32)

    def push(self, record: LogRecord) -> None:
        if not record.identified:
            return
        if record.source not in self._sources and len(self._sources) >= 32:
            self._sources.popitem(last=False)
        state = self._sources.setdefault(record.source, SourceTrace())
        self._sources.move_to_end(record.source)
        state.last_seen = monotonic()
        text = record.text

        if text == TRACEBACK:
            if state.completed:
                self._emit(record.source, state)
            if not state.active:
                state.context.extend(state.nearby)
            state.active = True
        elif state.completed:
            if text in CHAIN_MARKERS:
                state.completed = False
            elif text.strip():
                state.context.append(text)
                self._emit(record.source, state)
        elif state.active:
            if frame := FRAME.match(text):
                if len(state.frames) < 80:
                    state.frames.append(
                        Frame(frame[1], int(frame[2][:12]), frame[3] or "")
                    )
            elif state.frames and (error := EXCEPTION.fullmatch(text)):
                if len(state.exceptions) < 12:
                    state.exceptions.append(
                        f"{error[1]}: {error[2]}" if error[2] else error[1]
                    )
                state.completed = True
        if state.active:
            state.context.append(text)
        state.nearby.append(text)

    def flush(self, *, end: bool = False) -> None:
        for source, state in self._sources.items():
            if state.exceptions and (
                end or state.completed and monotonic() - state.last_seen > 1
            ):
                self._emit(source, state)

    def _emit(self, source: str, state: SourceTrace) -> None:
        self.detected.append(
            Trace(
                source,
                tuple(state.frames),
                tuple(state.exceptions),
                tuple(state.context),
            )
        )
        state.active = state.completed = False
        state.frames.clear()
        state.exceptions.clear()
        state.context.clear()


class LogBuffer:
    def __init__(self, *, capacity: int = 600, record_limit: int = 1024) -> None:
        self.capacity = capacity
        self.record_limit = record_limit
        self.records: deque[LogRecord] = deque(maxlen=capacity)
        self.parser = TracebackParser()
        self.discarded = 0
        self.revision = 0

    def append(self, record: LogRecord) -> None:
        if len(record.text) > self.record_limit:
            record = replace(record, text=record.text[: self.record_limit - 1] + "…")
        if len(self.records) == self.capacity:
            self.discarded += 1
        self.records.append(record)
        self.parser.push(record)
        self.revision += 1

    def clear(self) -> None:
        self.records.clear()
        self.parser = TracebackParser()
        self.discarded = 0
        self.revision += 1
