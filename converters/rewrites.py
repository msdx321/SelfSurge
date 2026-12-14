import base64
import json
import re
from urllib.parse import urlsplit

from .jq import _jq, _surge_safe_jq
from .syntax import _Regex, _conditional_parts, _dynamic, _surge_regex, _v2_actions


_PATH_PART = re.compile(
    r"\.?([^\.\[\]]+)|\[(['\"])(.*?)\2\]|\[(\d+)\]"
)


def _json_path(value: str) -> list[str | int]:
    path = []
    for match in _PATH_PART.finditer(value.strip()):
        if match[1] is not None:
            path.append(match[1])
        elif match[3] is not None:
            path.append(match[3])
        else:
            path.append(int(match[4]))
    if not path:
        raise ValueError(f"invalid JSON path: {value}")
    return path


def _loon_value(value: str):
    value = value.replace(r"\x20", " ")
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value.strip('"\'')


def _batch(values: list, count: int, operation: str) -> list[tuple]:
    """Expand Loon's scalar or equal-length array argument forms."""
    if len(values) != count:
        raise ValueError(f"{operation} expects {count} argument(s)")
    if not isinstance(values[0], list):
        return [tuple(values)]
    if not values[0] or not all(
        isinstance(value, list) and len(value) == len(values[0])
        for value in values
    ):
        raise ValueError(f"{operation} batch arrays must be non-empty and equal length")
    return list(zip(*values))


def quote_body_field(value: str) -> str:
    quote = "'" if "'" not in value else '"'
    if quote in value:
        raise ValueError(f"body field contains both quote delimiters: {value}")
    return quote + value + quote


def _field(value) -> str:
    """Return a whitespace-free Surge rewrite field."""
    if isinstance(value, _Regex):
        return _surge_regex(*value)
    if isinstance(value, bool) or value is None:
        value = json.dumps(value)
    elif isinstance(value, (int, float)):
        value = str(value)
    if not isinstance(value, str) or not value or re.search(r"\s", value):
        raise ValueError(f"value cannot be a Surge rewrite field: {value!r}")
    return value


def _mock_response(pattern: str, value: str) -> str:
    data_type = re.search(r"\bdata-type=([^\s]+)", value)
    status = re.search(r"\bstatus-code=(\d+)", value)
    data_path = re.search(r'\bdata-path="([^"]+)"', value)
    base64_data = re.search(r"\bmock-data-is-base64=true\b", value)
    data_match = re.search(
        r'\bdata="(.*)"(?:\s+status-code=\d+|\s+mock-data-is-base64=true)?$',
        value,
    )
    kind = data_type.group(1) if data_type else "text"
    status_code = status.group(1) if status else "200"

    if data_path:
        return (
            f'{pattern} data-type=file data="{data_path.group(1)}" '
            f"status-code={status_code}"
        )

    data = data_match.group(1) if data_match else ""
    if base64_data:
        return (
            f'{pattern} data-type=base64 data="{data}" '
            f"status-code={status_code}"
        )
    if not data:
        return f'{pattern} data-type=text data="" status-code={status_code}'

    encoded = base64.b64encode(data.encode()).decode()
    content_type = "application/json" if kind == "json" else "text/plain"
    return (
        f'{pattern} data-type=base64 data="{encoded}" '
        f'header="Content-Type:{content_type}" status-code={status_code}'
    )


def _json_rewrite(
    direction: str, pattern: str, operation: str, entries: list
) -> tuple[str, str]:
    """Build a jq rewrite that skips paths missing from the actual body."""
    if operation == "del":
        paths_json = json.dumps(entries, ensure_ascii=False, separators=(",", ":"))
        expression = (
            f"reduce {paths_json}[] as $path (. ;"
            ". as $before | try delpaths([$path]) catch $before)"
        )
    elif operation == "add":
        items_json = json.dumps(
            [[path, value] for path, value in entries],
            ensure_ascii=False, separators=(",", ":"),
        )
        expression = (
            f"reduce {items_json}[] as $item (. ;"
            ". as $before | try setpath($item[0];$item[1]) "
            "catch $before)"
        )
    else:
        items_json = json.dumps(
            [[path, path[:-1], path[-1], value] for path, value in entries],
            ensure_ascii=False, separators=(",", ":"),
        )
        expression = (
            f"reduce {items_json}[] as $item (. ;"
            ". as $before | try (if (getpath($item[1]) | "
            "has($item[2])) then setpath($item[0];$item[3]) "
            "else . end) catch $before)"
        )
    expression = _surge_safe_jq(expression)
    return "[Body Rewrite]", f"http-{direction}-jq {pattern} '{expression}'"


def _conditional_status(value) -> int:
    # Loon accepts 100–599, but Surge Map Local cannot represent 1xx responses.
    if type(value) is not int or not 200 <= value <= 599:
        raise ValueError(f"status cannot be represented by Surge Map Local: {value}")
    return value


_CONTENT_TYPES = {
    "json": "application/json",
    "text": "text/plain",
    "plain": "text/plain",
    "css": "text/css",
    "html": "text/html",
    "javascript": "application/javascript",
    "png": "image/png",
    "gif": "image/gif",
    "jpeg": "image/jpeg",
    "tiff": "image/tiff",
    "svg": "image/svg+xml",
    "mp4": "video/mp4",
}


def _content_type(kind) -> str:
    if kind not in _CONTENT_TYPES:
        raise ValueError(f"unsupported mock content type: {kind}")
    return _CONTENT_TYPES[kind]


def _conditional_response(
    pattern: str, kind: str, data: str, status: int, encoded: bool = False
) -> tuple[str, str]:
    content_type = _content_type(kind)
    if encoded:
        base64.b64decode(data, validate=True)
    else:
        data = base64.b64encode(data.encode()).decode()
    return (
        "[Map Local]",
        f'{pattern} data-type=base64 data="{data}" '
        f'header="Content-Type:{content_type}" status-code={status}',
    )


def _json_value(value):
    # Hub migrated legacy `replace data {}` rules to string values such as
    # "{}"; keep the container semantics the legacy syntax had.
    if isinstance(value, str) and value.strip()[:1] in {"{", "["}:
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            pass
    return value


def _conditional_rewrite(
    line: str, arguments: dict[str, str]
) -> list[tuple[str, str]] | None:
    conditional = _conditional_parts(line)
    if conditional is None:
        return None
    direction, pattern, capture, action = conditional
    actions, options = _v2_actions(action)
    if options:
        raise ValueError("rewrite actions do not accept with options")
    return [
        converted
        for operation, values in actions
        for converted in _rewrite_action(
            direction, pattern, capture, operation, values, arguments
        )
    ]


def _rewrite_action(
    direction: str,
    pattern: str,
    capture: str | None,
    operation: str,
    values: list,
    arguments: dict[str, str],
) -> list[tuple[str, str]]:
    if direction == "request" and operation in {"redirect", "url.replace"}:
        status = "header"
        if operation == "redirect":
            if (
                len(values) != 2
                or type(values[0]) is not int
                or values[0] not in {302, 307}
            ):
                raise ValueError(f"invalid redirect arguments: {values}")
            status, values = values[0], values[1:]
        if len(values) != 1 or not isinstance(values[0], str):
            raise ValueError(f"invalid URL replacement: {values}")

        def replace_variable(match: re.Match) -> str:
            name = match[1]
            if name in arguments:
                return "{{{" + arguments[name] + "}}}"
            if capture and re.fullmatch(re.escape(capture) + r"\.\d+", name):
                return "$" + name.rsplit(".", 1)[1]
            raise ValueError(f"unsupported URL replacement variable: {name}")

        target = re.sub(r"\$\{([^{}]+)\}", replace_variable, values[0])
        if not target or re.search(r"\s", target):
            raise ValueError(
                f"URL replacement must not be empty or contain whitespace: {target}"
            )
        return [("[URL Rewrite]", f"{pattern} {target} {status}")]

    if _dynamic(values):
        raise ValueError(f"dynamic arguments are unsupported for {operation}")

    if direction == "request" and operation in {
        "reject", "reject_dict", "reject_array", "reject_img"
    }:
        if len(values) not in ({1, 2} if operation == "reject" else {1}):
            raise ValueError(f"invalid {operation} arguments: {values}")
        status = _conditional_status(values[0])
        if operation == "reject_img":
            return [("[Map Local]", f"{pattern} data-type=tiny-gif status-code={status}")]
        if operation == "reject":
            data = values[1] if len(values) == 2 else ""
            if not isinstance(data, str):
                raise ValueError(f"reject body must be a string: {values}")
            if data:
                return [_conditional_response(pattern, "text", data, status)]
        else:
            data = "{}" if operation == "reject_dict" else "[]"
        header = (
            ' header="Content-Type:application/json"'
            if operation != "reject" else ""
        )
        return [(
            "[Map Local]",
            f'{pattern} data-type=text data="{data}"{header} status-code={status}',
        )]

    target, _, method = operation.partition(".")
    if target != direction:
        raise ValueError(f"unsupported {direction} action: {operation}")

    if method in {"body.mock", "body.mock_file"} and direction == "response":
        if not 2 <= len(values) <= 4 or not all(
            isinstance(value, str) for value in values[:2]
        ):
            raise ValueError(f"invalid {operation} arguments: {values}")
        kind, data = values[:2]
        status = _conditional_status(values[2] if len(values) >= 3 else 200)
        encoded = values[3] if len(values) == 4 else False
        if not isinstance(encoded, bool):
            raise ValueError(f"mock base64 flag must be a boolean: {values}")
        if method == "body.mock":
            return [_conditional_response(pattern, kind, data, status, encoded)]
        if encoded or urlsplit(data).scheme not in {"http", "https"}:
            raise ValueError(f"mock file must be a plain HTTP(S) resource: {data}")
        return [(
            "[Map Local]",
            f'{pattern} data-type=file data="{data}" '
            f'header="Content-Type:{_content_type(kind)}" status-code={status}',
        )]

    if method == "json.jq" and len(values) == 1 and isinstance(values[0], str):
        return [("[Body Rewrite]", f"http-{direction}-jq {pattern} {_jq(values[0])}")]
    if method == "json.jq_file" and len(values) == 1 and isinstance(values[0], str):
        jq = _jq(f'jq-path="{values[0]}"')
        return [("[Body Rewrite]", f"http-{direction}-jq {pattern} {jq}")]
    if method == "json.delete":
        paths = [path for path, in _batch(values, 1, operation)]
        if not all(isinstance(path, str) and path for path in paths):
            raise ValueError(f"invalid {operation} key paths: {values}")
        return [_json_rewrite(
            direction, pattern, "del", [_json_path(path) for path in paths]
        )]
    if method in {"json.add", "json.replace"}:
        pairs = _batch(values, 2, operation)
        if not all(isinstance(path, str) and path for path, _ in pairs):
            raise ValueError(f"invalid {operation} key paths: {values}")
        return [_json_rewrite(
            direction, pattern, method.removeprefix("json."),
            [(_json_path(path), _json_value(value)) for path, value in pairs],
        )]

    if method == "body.replace":
        rewrites = []
        for regex, replacement in _batch(values, 2, operation):
            if isinstance(regex, str):
                regex = _Regex(re.escape(regex), "")
            if isinstance(replacement, str):
                # Spaces are written as \x20, as in legacy Loon replacements.
                replacement = replacement.replace(" ", r"\x20")
            rewrites.append((
                "[Body Rewrite]",
                f"http-{direction} {pattern} {quote_body_field(_field(regex))} "
                f"{quote_body_field(_field(replacement))}",
            ))
        return rewrites

    header_counts = {"add": 2, "set": 2, "del": 1, "replace": 3}
    header_method = method.removeprefix("header.")
    if method.startswith("header.") and header_method in header_counts:
        rewrites = []
        for fields in _batch(values, header_counts[header_method], operation):
            name, *rest = map(_field, fields)
            prefix = f"http-{direction} {pattern}"
            if header_method in {"del", "set"}:
                rewrites.append(f"{prefix} header-del {name}")
            if header_method in {"add", "set"}:
                rewrites.append(f"{prefix} header-add {name} {rest[0]}")
            if header_method == "replace":
                rewrites.append(f"{prefix} header-replace-regex {name} {' '.join(rest)}")
        return [("[Header Rewrite]", rewrite) for rewrite in rewrites]

    raise ValueError(f"unsupported conditional action or arguments: {operation}{values}")


def _convert_rewrite(
    line: str, arguments: dict[str, str]
) -> list[tuple[str, str]]:
    conditional = _conditional_rewrite(line, arguments)
    if conditional is not None:
        return conditional

    parts = line.split(maxsplit=2)
    if len(parts) < 2:
        raise ValueError(f"invalid rewrite rule: {line}")

    if parts[0] in {"http-request", "http-response"}:
        if len(parts) != 3:
            raise ValueError(f"invalid rewrite rule: {line}")
        pattern = parts[1]
        action, _, value = parts[2].partition(" ")
    else:
        pattern, action = parts[:2]
        value = parts[2] if len(parts) == 3 else ""

    reject_actions = {
        "reject",
        "reject-dict",
        "reject-array",
        "reject-200",
        "reject-img",
    }
    if action in reject_actions and value == action:
        value = ""

    if action == "reject" and not value:
        return [("[URL Rewrite]", f"{pattern} _ reject")]
    if action in {"reject-dict", "reject-array"} and not value:
        data = "{}" if action == "reject-dict" else "[]"
        return [
            (
                "[Map Local]",
                f'{pattern} data-type=text data="{data}" '
                'header="Content-Type:application/json" status-code=200',
            )
        ]
    if action == "reject-200" and not value:
        return [
            ("[Map Local]", f'{pattern} data-type=text data="" status-code=200')
        ]
    if action == "reject-img" and not value:
        return [("[Map Local]", f"{pattern} data-type=tiny-gif status-code=200")]
    if action in {"302", "307", "header"} and value:
        return [("[URL Rewrite]", f"{pattern} {value} {action}")]
    if action == "mock-response-body":
        return [("[Map Local]", _mock_response(pattern, value))]

    json_action = re.fullmatch(
        r"(request|response)-body-json-(jq|add|del|replace)", action
    )
    if json_action:
        http_type, operation = json_action.groups()
        surge_type = f"http-{http_type}-jq"
        if operation == "jq":
            expression = _jq(value)
            return [("[Body Rewrite]", f"{surge_type} {pattern} {expression}")]
        if operation == "del" and re.fullmatch(
            r"'del(?:paths)?\s*\(.*\)'", value
        ):
            return [
                ("[Body Rewrite]", f"{surge_type} {pattern} {_jq(value)}")
            ]

        words = value.split()
        if operation == "del":
            entries = [_json_path(word.replace(r"\x20", " ")) for word in words]
        else:
            if len(words) % 2:
                raise ValueError(f"invalid JSON rewrite pairs: {line}")
            entries = [
                (_json_path(key.replace(r"\x20", " ")), _loon_value(raw_value))
                for key, raw_value in zip(words[::2], words[1::2])
            ]
        return [_json_rewrite(http_type, pattern, operation, entries)]

    body_action = re.fullmatch(r"(request|response)-body-replace-regex", action)
    if body_action and value:
        return [
            (
                "[Body Rewrite]",
                f"http-{body_action.group(1)} {pattern} {value}",
            )
        ]

    header_action = re.fullmatch(
        r"(?:(request|response)-)?(header-(?:add|del|replace|replace-regex))",
        action,
    )
    if header_action and value:
        http_type = header_action.group(1) or "request"
        return [
            (
                "[Header Rewrite]",
                f"http-{http_type} {pattern} {header_action.group(2)} {value}",
            )
        ]
    raise ValueError(f"unsupported rewrite rule: {line}")
