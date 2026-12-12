"""Pure argument and duration policy for the native confirmation candidate."""

from dataclasses import dataclass
import math
import re
import unicodedata


_MAX_SECONDS = 9_007_199_254_740_991
_NANOSECONDS_PER_SECOND = 1_000_000_000
_CALL_SPACE = " \t\r\n"
_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")
_BARE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_TIMEOUT_NAME = re.compile(r"(?<![\w.])timeout")
_TIMEOUT_HEAD = re.compile(r"timeout[ \t\r\n]*=")
_LITERAL_KEYWORDS = frozenset(("true", "false", "null"))
_DELIMITERS = {"(": ")", "[": "]", "{": "}"}
_CLOSING = frozenset(_DELIMITERS.values())
_MASKED = "\0"
_MISSING = object()


class ConfirmTimeoutError(ValueError):
    """A failure established before the native confirmation becomes available."""

    error_type = "confirm_argument_error"

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


class MissingTimeoutValue(ConfirmTimeoutError):
    """Exactly one explicit timeout assignment has no assigned value."""

    def __init__(self):
        super().__init__("timeout_syntax")


@dataclass(frozen=True)
class TimeoutArgument:
    kind: str
    raw: str


def _argument_slots(args: str) -> list[tuple[str, str]]:
    """Split at outer commas and mask quoted or nested content for name detection."""
    slots = []
    start = 0
    visible = []
    closings = []
    quote = None
    escaped = False
    for position, char in enumerate(args):
        if quote is not None:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
        elif char in "'\"":
            if not closings:
                visible.append(_MASKED)
            quote = char
        elif char in _DELIMITERS:
            if not closings:
                visible.append(_MASKED)
            closings.append(_DELIMITERS[char])
        elif char in _CLOSING:
            if not closings or char != closings.pop():
                raise ConfirmTimeoutError("timeout_syntax")
        elif not closings:
            if char == ",":
                slots.append((args[start:position], "".join(visible)))
                start = position + 1
                visible.clear()
            else:
                visible.append(char)
    if closings or quote is not None:
        raise ConfirmTimeoutError("timeout_syntax")
    slots.append((args[start:], "".join(visible)))
    return slots


def _timeout_argument(raw: str) -> TimeoutArgument:
    if _NUMBER.fullmatch(raw) is not None or raw in _LITERAL_KEYWORDS:
        return TimeoutArgument("literal", raw)
    if _BARE_NAME.fullmatch(raw) is not None:
        return TimeoutArgument("binding", raw)
    if raw.startswith(("'", '"', "[", "{")) and _argument_slots(raw) == [(raw, _MASKED)]:
        return TimeoutArgument("literal", raw)
    raise ConfirmTimeoutError("timeout_syntax")


def parse_timeout_argument(args: str) -> TimeoutArgument | None:
    """Read the exact top-level named timeout from canonical raw call arguments."""
    if not isinstance(args, str):
        raise ConfirmTimeoutError("timeout_syntax")
    slots = _argument_slots(args)
    value = None
    for slot, visible in slots:
        assignments = 0
        for match in _TIMEOUT_NAME.finditer(visible):
            end = match.end()
            # Recognize misspelled separators only for rejection, without normalizing the argument.
            while end < len(visible) and (visible[end].isspace() or unicodedata.category(visible[end]) == "Cf"):
                end += 1
            if visible.startswith("=", end):
                assignments += 1
        if not assignments:
            continue
        head = _TIMEOUT_HEAD.match(slot.lstrip(_CALL_SPACE))
        if value is not None or head is None or assignments != 1:
            raise ConfirmTimeoutError("timeout_syntax")
        value = slot.lstrip(_CALL_SPACE)[head.end():].strip(_CALL_SPACE)
    if value is None:
        return None
    if any(not slot.strip(_CALL_SPACE) for slot, _ in slots):
        raise ConfirmTimeoutError("timeout_syntax")
    if not value:
        raise MissingTimeoutValue()
    return _timeout_argument(value)


def resolve_timeout_ns(argument: TimeoutArgument | None, *, own_values: dict | None = None) -> int | None:
    """Snapshot a provided own binding and convert finite binary64 seconds exactly."""
    if argument is None:
        return None
    if argument.kind == "binding":
        if type(own_values) is not dict:
            raise ConfirmTimeoutError("timeout_binding_missing")
        value = dict.get(own_values, argument.raw, _MISSING)
        if value is _MISSING:
            raise ConfirmTimeoutError("timeout_binding_missing")
        if type(value) not in (int, float):
            raise ConfirmTimeoutError("timeout_type")
    elif argument.kind == "literal":
        if _NUMBER.fullmatch(argument.raw) is None:
            raise ConfirmTimeoutError("timeout_type")
        value = argument.raw
    else:
        raise ConfirmTimeoutError("timeout_syntax")

    try:
        seconds = float(value)
    except OverflowError:
        raise ConfirmTimeoutError("timeout_range") from None
    if not math.isfinite(seconds) or not 0 < seconds <= _MAX_SECONDS:
        raise ConfirmTimeoutError("timeout_range")
    numerator, denominator = seconds.as_integer_ratio()
    scaled = numerator * _NANOSECONDS_PER_SECOND
    return (scaled + denominator - 1) // denominator
