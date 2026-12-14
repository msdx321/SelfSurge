import re

from fetch import published_resource_url, resource_urls
from .rewrites import _convert_rewrite
from .scripts import _convert_script
from .syntax import _split_parameters


CC_LICENSE_URL = "https://creativecommons.org/licenses/by-nc-sa/4.0/"


def _arguments(
    source: str,
) -> tuple[dict[str, str], dict[str, str], list[str], list[str]]:
    section = None
    names = {}
    kinds = {}
    defaults = []
    notes = []

    for line in source.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped
            continue
        if section != "[Argument]" or not stripped or stripped.startswith("#"):
            continue

        key, separator, value = stripped.partition("=")
        fields = _split_parameters(value)
        if not separator or len(fields) < 2:
            raise ValueError(f"invalid argument: {stripped}")

        key = key.strip()
        kind = fields[0]
        surge_key = re.sub(r"[^A-Za-z0-9_]", "_", key)
        if not surge_key or surge_key in names.values():
            raise ValueError(f"invalid or duplicate Surge argument: {key}")

        values = []
        tag = ""
        description = ""
        for field in fields[1:]:
            if field.startswith("tag="):
                tag = field.removeprefix("tag=")
            elif field.startswith("desc="):
                description = field.removeprefix("desc=")
            else:
                values.append(field.strip().strip('"'))
        if not values:
            raise ValueError(f"argument has no default: {stripped}")

        names[key] = surge_key
        kinds[key] = kind
        defaults.append(f"{surge_key}:{values[0]}")
        details = [f"默认 {values[0]}"]
        if kind in {"select", "switch"}:
            details.append("可选 " + " | ".join(values))
        if tag:
            details.append(tag)
        if description:
            details.append(description)
        notes.append(f"# Surge 参数 {surge_key}：" + "；".join(details))

    return names, kinds, defaults, notes


def _convert_rule(
    line: str, rewrites: dict[str, list[str]], arguments: dict[str, str]
) -> str:
    if line.startswith("^"):
        for heading, converted in _convert_rewrite(line, arguments):
            rewrites[heading].append(converted)
        return f"# Moved from invalid Loon [Rule]: {line}"

    match = re.fullmatch(
        r"(.*?),\s*([A-Z][A-Z0-9_-]*)(\s*,\s*(?:no-resolve|"
        r"extended-matching|pre-matching)(?:\s*,\s*(?:no-resolve|"
        r"extended-matching|pre-matching))*)?(\s*//.*)?",
        line,
    )
    if not match:
        return f"# Invalid upstream Loon rule: {line}"

    body, policy, options, comment = match.groups()
    options = options or ""
    comment = comment or ""
    if policy == "DIRECT":
        return f"{body}, DIRECT{options}{comment}"
    if policy in {"REJECT", "REJECT-DROP"}:
        return f"{body}, REJECT-DROP{options}{comment}"
    if policy == "PROXY":
        return f"# Requires main-profile policy selection: {line}"
    if policy in {"REJECT-DICT", "REJECT-IMG"}:
        rule_type, separator, pattern = body.partition(",")
        if rule_type.strip() == "URL-REGEX" and separator:
            action = "reject-dict" if policy == "REJECT-DICT" else "reject-img"
            for heading, converted in _convert_rewrite(
                f"{pattern.strip()} {action}", arguments
            ):
                rewrites[heading].append(converted)
            return f"# Converted to rewrite: {line}"
        return f"{body}, REJECT-DROP{options}{comment}"
    return f"# Unsupported Loon policy {policy}: {line}"


def _metadata(line: str) -> str | None:
    if not line.startswith("#!") or "=" not in line:
        return line
    key, value = line[2:].split("=", 1)
    if not value and key not in {"name", "desc"}:
        return None
    if key == "tag":
        return f"#!category={value}"
    if key == "system":
        return "#!system=ios" if "macOS" not in value else None
    if key in {"system_version", "loon_version"}:
        return None
    if key == "open":
        return f"#!openUrl={value}"
    if key in {"input", "select"}:
        return f"# Loon metadata: {line}"
    return line


def convert_lpx(
    source: str,
    source_url: str | None = None,
    unavailable_resources: set[str] | None = None,
    script_sources: dict[str, bytes | None] | None = None,
) -> str:
    if script_sources is None:
        script_sources = {}
    arguments, argument_kinds, argument_defaults, argument_notes = _arguments(
        source
    )
    metadata = []
    metadata_notes = []
    general = []
    rules = []
    scripts = []
    panels = []
    mitm = []
    rewrites = {
        "[URL Rewrite]": [],
        "[Map Local]": [],
        "[Header Rewrite]": [],
        "[Body Rewrite]": [],
    }
    used_script_names = {}
    section = None

    for line_number, line in enumerate(source.splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped
            if section not in {
                "[Argument]",
                "[General]",
                "[Rule]",
                "[Rewrite]",
                "[Script]",
                "[MitM]",
            }:
                raise ValueError(f"unsupported LPX section: {section}")
            continue

        if section is None:
            converted = _metadata(line)
            if converted is not None:
                target = metadata if converted.startswith("#!") else metadata_notes
                target.append(converted)
        elif section == "[Argument]":
            continue
        elif not stripped:
            continue
        elif section == "[General]":
            key, separator, value = stripped.partition("=")
            if not separator or key.strip() not in {"real-ip", "always-real-ip"}:
                raise ValueError(f"unsupported General setting: {stripped}")
            general.append(f"always-real-ip = %APPEND% {value.strip()}")
        elif section == "[Rule]":
            if stripped.startswith("#"):
                rules.append(stripped)
            else:
                rules.append(_convert_rule(stripped, rewrites, arguments))
        elif section == "[Rewrite]":
            if stripped.startswith("#"):
                continue
            try:
                converted_rules = _convert_rewrite(stripped, arguments)
            except ValueError as error:
                raise ValueError(
                    f"{source_url or '<input>'}:{line_number} {section}: "
                    f"{error}\n  {stripped}"
                ) from error
            for heading, converted in converted_rules:
                rewrites[heading].append(converted)
        elif section == "[Script]":
            if stripped.startswith("#"):
                scripts.append(stripped)
            else:
                try:
                    notes, converted, panel = _convert_script(
                        stripped, arguments, argument_kinds, used_script_names,
                        script_sources,
                    )
                except ValueError as error:
                    raise ValueError(
                        f"{source_url or '<input>'}:{line_number} {section}: "
                        f"{error}\n  {stripped}"
                    ) from error
                scripts.extend([*notes, converted])
                if panel:
                    panels.append(panel)
        elif section == "[MitM]":
            if stripped.startswith("#"):
                mitm.append(stripped)
                continue
            key, separator, value = stripped.partition("=")
            if not separator or key.strip().lower() != "hostname":
                raise ValueError(f"unsupported MITM setting: {stripped}")
            mitm.append(f"hostname = %APPEND% {value.strip()}")

    if (
        rewrites["[Map Local]"] or rewrites["[Body Rewrite]"]
    ) and not any(line.startswith("#!requirement=") for line in metadata):
        metadata.append("#!requirement=CORE_VERSION>=20")
    if panels and not any(line.startswith("#!system=") for line in metadata):
        metadata.append("#!system=ios")

    name = next((line for line in metadata if line.startswith("#!name=")), None)
    if not name or not name.removeprefix("#!name="):
        raise ValueError("LPX plugin has no name")
    description = next(
        (
            line
            for line in metadata
            if line.startswith("#!desc=") and line.removeprefix("#!desc=")
        ),
        "#!desc=由 SelfSurge 从 Loon 插件转换。",
    )
    if any(
        rule.startswith("# Requires main-profile policy selection:")
        for rule in rules
    ):
        description += " 注意：PROXY 规则需在 Surge 主配置中手动指定策略。"
    if panels:
        description += " 注意：Surge Panel 不提供 Loon 的长按节点上下文。"
    category = next(
        (line for line in metadata if line.startswith("#!category=")),
        "#!category=其他",
    )
    output = [
        name,
        description,
        category,
        *(
            line
            for line in metadata
            if not line.startswith(("#!name=", "#!desc=", "#!category="))
        ),
    ]
    if argument_defaults:
        output.extend(
            [
                "#!arguments=" + ",".join(argument_defaults),
                "#!arguments-desc=Loon 选项与策略已转为 Surge 自由输入；"
                "脚本参数按同名字段传入，具体格式见模块注释；"
                "enable 字段为 false 时脚本需立即退出。",
            ]
        )

    notes = []
    if source_url:
        notes.extend(
            [
                f"# Source: {source_url}",
                "# Adapted from Loon LPX to Surge module by SelfSurge.",
                f"# Upstream LPX license: CC BY-NC-SA 4.0 {CC_LICENSE_URL}",
            ]
        )
    notes.extend(metadata_notes)
    notes.extend(argument_notes)
    while notes and not notes[0]:
        notes.pop(0)
    while notes and not notes[-1]:
        notes.pop()
    if notes:
        output.extend(["", *notes])

    while output and not output[-1]:
        output.pop()
    sections = [
        ("[General]", general),
        ("[Rule]", rules),
        *rewrites.items(),
        ("[Script]", scripts),
        ("[Panel]", panels),
        ("[MITM]", mitm),
    ]
    for heading, lines in sections:
        if lines:
            output.extend(["", heading, *lines])

    converted = "\n".join(output).rstrip() + "\n"
    unavailable_resources = unavailable_resources or set()
    for url in resource_urls(converted) - unavailable_resources:
        converted = converted.replace(url, published_resource_url(url))
    return converted
