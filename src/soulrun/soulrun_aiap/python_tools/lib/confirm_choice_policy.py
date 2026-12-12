"""Native literal selection for the supervised timed-confirmation path."""
from __future__ import annotations

import json
import re
import unicodedata

from .confirm_timeout_policy import _argument_slots, _CALL_SPACE


_OPTIONS_NAME = re.compile(r"(?<![\w.])options")
_OPTIONS_HEAD = re.compile(r"options[ \t\r\n]*=")
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_VALUES = frozenset(("null", "true", "false"))
_STRING = re.compile(
    r"""(?:"(?:[^"\\\x00-\x1f]|\\["\\/bfnrt]|\\u[0-9a-fA-F]{4})*"|'(?:[^'\\\x00-\x1f]|\\['"\\/bfnrt]|\\u[0-9a-fA-F]{4})*')"""
)
_FRAGMENT = re.compile(r"\\(?:u[0-9a-fA-F]{4}|.)|.", re.DOTALL)


class ChoiceError(ValueError):
    """A native choice cannot be rendered and bound without ambiguity."""


def _decode_string(token):
    if token[0] == "'":
        fragments = _FRAGMENT.findall(token[1:-1])
        body = "".join("'" if val == "\\'" else '\\"' if val == '"' else val for val in fragments)
        token = '"' + body + '"'
    return json.loads(token)


def literal_string_arguments(args):
    """Read exact renderable string arguments without evaluating expressions."""
    values = []
    for slot, _ in _argument_slots(args):
        token = slot.strip(_CALL_SPACE)
        if _STRING.fullmatch(token) is None:
            return None
        value = _decode_string(token)
        if any(unicodedata.category(char) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for char in value):
            return None
        values.append(value)
    return values


def _decode_label(token):
    value = _decode_string(token)
    if (not value or value.strip() != value or value.isdecimal()
            or any(unicodedata.category(c) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for c in value)):
        raise ChoiceError("option_label_not_unambiguously_renderable")
    return value


def declares_empty_selection(args):
    """Recognize an authored top-level options=[] without evaluating expressions."""
    for slot, _ in _argument_slots(args):
        raw = slot.lstrip(_CALL_SPACE)
        head = _OPTIONS_HEAD.match(raw)
        if head:
            value = raw[head.end():].strip(_CALL_SPACE)
            if value.startswith("[") and value.endswith("]") and not value[1:-1].strip(_CALL_SPACE):
                return True
    return False


def _literal_choices(raw, control_words, *, allow_empty=False, allow_repeated_labels=False):
    if not (raw.startswith("[") and raw.endswith("]")):
        raise ChoiceError("options_require_literal_string_array")
    if allow_empty and not raw[1:-1].strip(_CALL_SPACE):
        return []
    labels = []
    for part, _ in _argument_slots(raw[1:-1]):
        token = part.strip(_CALL_SPACE)
        if _STRING.fullmatch(token) is None:
            raise ChoiceError("options_require_literal_string_array")
        labels.append(_decode_label(token))
    text_choices = [label.lower() for label in labels if label.lower() not in control_words]
    if not allow_repeated_labels and (len(set(labels)) != len(labels) or len(set(text_choices)) != len(text_choices)):
        raise ChoiceError("duplicate_option_labels")
    return labels


def parse_selection(args, receiver, *, control_words=(), allow_empty=False, allow_repeated_labels=False):
    selected = None
    for slot, visible in _argument_slots(args):
        assignments = 0
        for match in _OPTIONS_NAME.finditer(visible):
            end = match.end()
            while end < len(visible) and (visible[end].isspace() or unicodedata.category(visible[end]) == "Cf"):
                end += 1
            if visible.startswith("=", end):
                assignments += 1
        if not assignments:
            continue
        raw = slot.lstrip(_CALL_SPACE)
        head = _OPTIONS_HEAD.match(raw)
        if selected is not None or assignments != 1 or head is None:
            raise ChoiceError("ambiguous_options_argument")
        selected = _literal_choices(raw[head.end():].strip(_CALL_SPACE), control_words, allow_empty=allow_empty,
                                    allow_repeated_labels=allow_repeated_labels)
    if receiver is not None:
        if type(receiver) is not str or receiver in _VALUES or _NAME.fullmatch(receiver) is None:
            raise ChoiceError("invalid_confirmation_receiver")
        if selected is None:
            raise ChoiceError("confirmation_receiver_requires_options")
    return selected


def same_literal_prompt(args, rendered_question):
    first, _ = _argument_slots(args)[0]
    token = first.strip(_CALL_SPACE)
    return _STRING.fullmatch(token) is not None and _decode_string(token) == rendered_question


def verify_menu(labels, options, *, control_words=(), allow_repeated_labels=False):
    """Keep order, labels, and an independently selectable refusal."""
    approval = [row for row in options if row["kind"] == "execute"]
    refusal = [row for row in options if row["kind"] == "cancel"]
    if (len(refusal) != 1 or len(approval) + 1 != len(options)
            or labels != [row["label"] for row in approval]
            or any(row.get("aliases") or "next_hint" in row for row in options)):
        raise ChoiceError("menu_must_match_native_options")
    seen_spellings = {}
    for row in options:
        intent = row["intent"].lower()
        if row["kind"] == "execute" and intent in control_words:
            raise ChoiceError("confirmation_execute_intent_is_reserved_control")
        label = row["label"].strip().lower()
        for term in {label, intent}.difference(control_words):
            previous = seen_spellings.get(term)
            # Only identical authored execute labels may repeat. Intents and
            # the independent rejection must still identify a unique row.
            repeated = (allow_repeated_labels and previous is not None
                        and previous["kind"] == row["kind"] == "execute"
                        and previous["label"] == row["label"] and term == label
                        and term not in (previous["intent"].lower(), intent))
            if term.isdecimal() or (previous is not None and not repeated):
                raise ChoiceError("ambiguous_native_option_spelling")
            seen_spellings[term] = row
    return {row["intent"]: row["label"] for row in approval}
