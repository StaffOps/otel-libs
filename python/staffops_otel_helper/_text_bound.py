"""The length rule of every helper failure text (contract design D15, amendment of 2026-12-09, task A71).

One rule in Go, Python, Node.js and .NET: mask first, with the masking that
already applies to the text (none for the application's own text, ADR-014);
a rule that scans reads at most :data:`MAX_SCAN` characters; then cut to
:data:`MAX_TEXT` characters with :data:`CUT_MARKER`, never inside a percent
escape. A stack is cut in the middle to :data:`MAX_STACK_BYTES` bytes of UTF-8
(the A36 rule). Both cuts give their own output back.
"""

from __future__ import annotations

#: Characters (code points) of a failure text that are kept: a record's body and
#: ``exception.message``, a status description, an exception event's message.
MAX_TEXT = 4096
#: Characters a masking rule reads: the cut to :data:`MAX_TEXT` comes after the masking.
MAX_SCAN = 4 * MAX_TEXT
#: Ends a cut text (the A52 marker).
CUT_MARKER = "... (cut by otel-helper)"
#: Bytes (UTF-8) of a stack, cut in the middle as Go does (Loki structured metadata, containerd lines).
MAX_STACK_BYTES = 12 << 10


def cut_text(text: str, limit: int = MAX_TEXT, cut: bool = False) -> str:
    """``text`` with at most ``limit`` characters, then :data:`CUT_MARKER` when it was longer or ``cut``.

    ``cut``: ``text`` is already the start of a longer one (a scan limit). The cut
    is never inside a percent escape: a ``%`` or ``%X`` left at the end is
    dropped. A text that already is the output of this rule (the marker after at
    most ``limit`` characters) is kept, so a second pass changes nothing. Reads
    at most ``limit`` + a few characters.
    """
    if not isinstance(text, str):
        return text
    if len(text) <= limit:
        if not cut or text.endswith(CUT_MARKER):
            return text
        return text + CUT_MARKER
    if len(text) <= limit + len(CUT_MARKER) and text.endswith(CUT_MARKER):
        return text
    return text[:cut_end(text, limit)] + CUT_MARKER


def cut_end(text: str, limit: int) -> int:
    """Where a cut of ``text`` to ``limit`` characters ends: never inside a percent escape.

    The back-off repeats until no ``%`` is among the last two characters kept
    (``%%`` leaves no ``%``; review L5).
    """
    end = min(limit, len(text))
    if end < len(text):
        while end >= 1 and (text[end - 1] == "%" or (end >= 2 and text[end - 2] == "%")):
            end -= 1 if text[end - 1] == "%" else 2
    return end


def cut_middle(text: str, limit: int = MAX_STACK_BYTES) -> str:
    """``text`` cut in the middle above ``limit`` bytes (UTF-8), whole lines, one marker line."""
    if not isinstance(text, str):
        return text
    if len(text) <= limit // 4 or len(text.encode("utf-8", "surrogatepass")) <= limit:
        return text
    lines = text.split("\n")
    budget = limit - 64
    head: list[str] = []
    tail: list[str] = []
    used = 0
    lo, hi = 0, len(lines) - 1
    while lo <= hi:
        size = len(lines[hi].encode("utf-8", "surrogatepass")) + 1
        if used + size > budget // 2:
            break
        tail.insert(0, lines[hi])
        used += size
        hi -= 1
    while lo <= hi:
        size = len(lines[lo].encode("utf-8", "surrogatepass")) + 1
        if used + size > budget:
            break
        head.append(lines[lo])
        used += size
        lo += 1
    elided = hi - lo + 1
    return "\n".join([*head, f"  ...{elided} lines elided by otel-helper...", *tail])


#: Stands for what :func:`scan_window` leaves out.
WINDOW_ELIDED = "  ...lines elided by otel-helper..."


def scan_window(text: str) -> str:
    """The part of a stack a masking rule reads: its whole lines within the first and the last :data:`MAX_SCAN` characters.

    A line that a window boundary cuts is left out (task A71 review H1): its
    piece can start inside a parameter name (``nature=`` of ``X-Amz-Signature=``)
    or a value, which a masking rule cannot recognise. The two parts are joined
    by :data:`WINDOW_ELIDED`. A text of at most twice :data:`MAX_SCAN`
    characters is returned whole.
    """
    if not isinstance(text, str) or len(text) <= 2 * MAX_SCAN:
        return text
    head = text[:MAX_SCAN]
    if text[MAX_SCAN] != "\n":  # the last line of the head goes on
        cut = head.rfind("\n")
        head = head[:cut] if cut >= 0 else ""
    start = len(text) - MAX_SCAN
    tail = text[start:]
    if text[start - 1] != "\n":  # the first line of the tail began before it
        cut = tail.find("\n")
        tail = tail[cut + 1:] if cut >= 0 else ""
    return "\n".join(part for part in (head, WINDOW_ELIDED, tail) if part)
