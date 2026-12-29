import re

MAX_LINE_BYTES = 16 * 1024
TRUNCATED_LINE = "[Output stream hidden after a line exceeded 16 KiB.]\n"
ANSI_ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
CONTROLS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
SENSITIVE = re.compile(
    r"""(?ix)
    (?<![a-z0-9])(?:password|passwd|pwd|token|secret|api[-_ ]?key|private[-_ ]?key|
        access[-_ ]?key(?:[-_ ]?id)?|authorization)\b["']?\s*[=:]\s*.*
    | \b(?:bearer|basic)\s+\S+
    | (?<=[/:])[^\s/@:]+:[^\s/@]+(?=@)
    """
)
PRIVATE_KEY_START = re.compile(r"-----BEGIN [^-\r\n]*PRIVATE KEY-----")
PRIVATE_KEY_END = re.compile(r"-----END [^-\r\n]*PRIVATE KEY-----")


class StreamRedactor:
    """Hold complete lines so a split credential is never emitted in pieces."""

    def __init__(self, secrets: tuple[str, ...] = ()) -> None:
        self._secrets = tuple(
            sorted({value for value in secrets if value}, key=len, reverse=True)
        )
        self._pending = bytearray()
        self._key_block = False
        self._hidden = False

    def feed(self, chunk: bytes) -> str:
        if self._hidden:
            return ""
        lines = chunk.split(b"\n")
        visible = []
        for index, line in enumerate(lines):
            if len(self._pending) + len(line) > MAX_LINE_BYTES:
                self._pending.clear()
                self._hidden = True
                visible.append(TRUNCATED_LINE)
                break
            self._pending.extend(line)
            if index < len(lines) - 1:
                visible.append(self._flush_line() + "\n")
        return "".join(visible)

    def finish(self) -> str:
        return self._flush_line() if self._pending else ""

    def _flush_line(self) -> str:
        line = self._pending.decode("utf-8", errors="replace")
        self._pending.clear()
        line = CONTROLS.sub("", ANSI_ESCAPE.sub("", line))
        if self._key_block:
            self._key_block = not bool(PRIVATE_KEY_END.search(line))
            return ""
        if match := PRIVATE_KEY_START.search(line):
            self._key_block = not bool(PRIVATE_KEY_END.search(line, match.end()))
            return "[Private key redacted]"
        for value in self._secrets:
            line = line.replace(value, "[redacted]")
        return SENSITIVE.sub("[redacted]", line)
