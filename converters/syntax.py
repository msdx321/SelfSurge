"""Loon literals, action lists and URL conditions shared by scripts and rewrites."""

import json
import re
from typing import NamedTuple


def _split_parameters(value: str) -> list[str]:
    parts = []
    start = 0
    depth = 0
    quote_char = None
    escaped = False

    for index, char in enumerate(value):
        if escaped:
            escaped = False
        elif char == "\\":
            escaped = True
        elif quote_char:
            if char == quote_char:
                quote_char = None
        elif char in {'"', "'"}:
            quote_char = char
        elif char in "[({":
            depth += 1
        elif char in "])}":
            depth -= 1
        elif char == "," and depth == 0:
            parts.append(value[start:index].strip())
            start = index + 1

    if quote_char or depth:
        raise ValueError(f"unbalanced parameters: {value}")
    parts.append(value[start:].strip())
    return parts


class _Regex(NamedTuple):
    pattern: str
    flags: str


class _Variable(NamedTuple):
    name: str


class _ArgumentSet(NamedTuple):
    names: tuple[str, ...]


_V2_REGEX = re.compile(r"/((?:\\.|\[(?:\\.|[^\]\\])*\]|[^/\\\[])*)/([A-Za-z]*)")
_V2_LITERAL = re.compile(r"-?\d+(?:\.\d+)?(?![\w.])|(?:true|false|null)\b")
_V2_CALL = re.compile(r"\s*([A-Za-z_][\w.]*)\s*\(")
_V2_OPTION = re.compile(r"\s*([A-Za-z_]\w*)\s*=")


def _v2_skip(text: str, index: int) -> int:
    while index < len(text) and text[index].isspace():
        index += 1
    return index


def _v2_value(text: str, index: int) -> tuple[object, int]:
    """Parse one Loon v2 literal, regex, variable, array or argument set."""
    index = _v2_skip(text, index)
    char = text[index:index + 1]
    if char == '"':
        end = index + 1
        while end < len(text) and text[end] != '"':
            end += 2 if text[end] == "\\" else 1
        if end >= len(text):
            raise ValueError("unterminated string")
        return json.loads(text[index:end + 1]), end + 1
    if char == "`":
        end = text.find("`", index + 1)
        if end == -1:
            raise ValueError("unterminated raw string")
        return text[index + 1:end], end + 1
    if char == "/":
        match = _V2_REGEX.match(text, index)
        if not match:
            raise ValueError("unterminated regex literal")
        return _Regex(match[1], match[2]), match.end()
    if text.startswith("${", index):
        end = text.find("}", index)
        if end == -1:
            raise ValueError("unterminated variable")
        return _Variable(text[index + 2:end]), end + 1
    if char in {"[", "{"}:
        items, index = _v2_list(text, index + 1, "]" if char == "[" else "}")
        if char == "[":
            return items, index
        if not items or not all(isinstance(item, _Variable) for item in items):
            raise ValueError("argument object must list plugin arguments")
        return _ArgumentSet(tuple(item.name for item in items)), index
    match = _V2_LITERAL.match(text, index)
    if not match:
        raise ValueError(f"unsupported value: {text[index:index + 40]}")
    return json.loads(match[0]), match.end()


def _v2_list(text: str, index: int, closing: str) -> tuple[list, int]:
    items = []
    index = _v2_skip(text, index)
    if text.startswith(closing, index):
        return items, index + 1
    while True:
        value, index = _v2_value(text, index)
        items.append(value)
        index = _v2_skip(text, index)
        if text.startswith(closing, index):
            return items, index + 1
        if not text.startswith(",", index):
            raise ValueError(f"expected ',' or '{closing}': {text[index:index + 40]}")
        index += 1


def _v2_actions(text: str) -> tuple[list[tuple[str, list]], dict[str, object]]:
    """Parse `action(args) | action(args) [with key=value, ...]`."""
    actions = []
    index = 0
    while True:
        match = _V2_CALL.match(text, index)
        if not match:
            raise ValueError(f"expected an action: {text[index:index + 40]}")
        values, index = _v2_list(text, match.end(), ")")
        actions.append((match[1], values))
        index = _v2_skip(text, index)
        if not text.startswith("|", index):
            break
        index += 1

    options = {}
    if match := re.compile(r"with\s").match(text, index):
        index = match.end()
        while True:
            option = _V2_OPTION.match(text, index)
            if not option:
                raise ValueError(f"invalid with option: {text[index:index + 40]}")
            options[option[1]], index = _v2_value(text, option.end())
            index = _v2_skip(text, index)
            if not text.startswith(",", index):
                break
            index += 1
    if index != len(text):
        raise ValueError(f"unexpected text: {text[index:index + 40]}")
    return actions, options


def _dynamic(value) -> bool:
    if isinstance(value, (_Variable, _ArgumentSet)):
        return True
    if isinstance(value, list):
        return any(map(_dynamic, value))
    return isinstance(value, str) and "${" in value


def _surge_regex(pattern: str, flags: str) -> str:
    if set(flags) - set("ims") or len(set(flags)) != len(flags):
        raise ValueError(f"unsupported regex flags: {flags}")
    # Surge uses whitespace to separate rewrite fields.
    pattern = re.sub(r"\s", lambda match: rf"\x{ord(match[0]):02x}", pattern)
    return f"(?{flags}){pattern}" if flags else pattern


def _conditional_parts(line: str) -> tuple[str, str, str | None, str] | None:
    """Parse one URL condition without absorbing extra conditions into its regex."""
    if not re.match(r"(?:request|response)\s+if\b", line):
        return None
    match = re.fullmatch(
        r"(request|response)\s+if\s+\$\{url\}\s*~=\s*"
        r"/((?:\\.|\[(?:\\.|[^\]\\])*\]|[^/\\\[])*)/([A-Za-z]*)"
        r"(?:\s+as\s+([A-Za-z_]\w*))?\s+then\s+(.+)",
        line,
    )
    if not match:
        raise ValueError("only a single URL regex condition can be converted")
    direction, pattern, flags, capture, action = match.groups()
    return direction, _surge_regex(pattern, flags), capture, action
