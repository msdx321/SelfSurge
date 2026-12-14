import re
import shlex
from pathlib import PurePosixPath

from upstreams import Candidate, DOUYIN_LITE_URL, DOUYIN_URL
from .jq import _surge_safe_jq
from .rewrites import quote_body_field


def _description(title: str, lines: list[str]) -> str:
    active = "\n".join(line for line in lines if not line.lstrip().startswith("#"))
    locations = [
        label for label, pattern in [
            ("开屏", r"splash|launchad|adlaunch|/app/start|startpage|startup"),
            ("横幅", "banner"),
            ("弹窗", "popup|pop_up|popwindow"),
            ("信息流", "/feed|/timeline"),
        ] if re.search(pattern, active.replace(r"\/", "/"), re.I)
    ]
    if locations:
        return f"过滤{title}的{'、'.join(locations)}广告。"
    if "[Script]" in lines or "[Body Rewrite]" in lines:
        return f"清理{title}页面中的广告与推广。"
    return f"拦截{title}的广告请求。"


def surge_module(candidate: Candidate) -> str:
    metadata = {}
    body = []
    section = ""
    seen_rules = set()
    for number, line in enumerate(candidate.text.splitlines(), 1):
        if line.startswith("#!") and "=" in line:
            key, value = line[2:].split("=", 1)
            metadata[key] = value
        else:
            if candidate.url in (DOUYIN_URL, DOUYIN_LITE_URL):
                if line.lstrip().startswith("#"):
                    continue
                if line == r"DOMAIN-REGEX,^.*ads.*-normal\.zijieapi\.com$,REJECT":
                    line = "DOMAIN-WILDCARD,*ads*-normal.zijieapi.com,REJECT"
            if line.startswith("[") and line.endswith("]"):
                section = line
            if section == "[Rule]" and line.startswith("DOMAIN"):
                if line in seen_rules:
                    continue
                seen_rules.add(line)
            if section == "[Script]" and line.strip() and not line.lstrip().startswith(("#", ";", "[")):
                _, separator, value = line.partition("=")
                if not separator:
                    raise ValueError(f"invalid Surge script: {line}")
                line = f"{PurePosixPath(candidate.name).stem}-{number} ={value}"
            if section == "[Body Rewrite]" and re.match(r"http-(?:request|response)\s", line):
                direction, pattern, replacements = line.split(maxsplit=2)
                fields = shlex.split(replacements, posix=False)
                if len(fields) % 2:
                    raise ValueError(f"invalid Surge body replacements: {line}")
                fields = [field if field.startswith(("'", '"')) and field[-1] == field[0]
                          else quote_body_field(field) for field in fields]
                line = f"{direction} {pattern} {' '.join(fields)}"
            match = re.fullmatch(r"(http-(?:request|response)-jq .* )'(.*)'", line)
            if match:
                line = match.group(1) + "'" + _surge_safe_jq(match.group(2)) + "'"
            body.append(line)
    header = {
        "name": metadata.pop("name"),
        "desc": metadata.pop("desc", "") or f"{candidate.title}广告拦截。",
        "category": "去广告",
    }
    metadata.pop("category", None)
    # Split modules inherited the bundle's enable switches but no longer
    # reference them. The module's own enabled state controls installation.
    if "arguments" in metadata and "{{{" not in candidate.text:
        metadata.pop("arguments")
        metadata.pop("arguments-desc", None)
    if header["desc"].startswith("某些APP要清除缓存"):
        header["desc"] = _description(candidate.title, body)
    if "[Map Local]" in body or "[Body Rewrite]" in body:
        metadata["requirement"] = "CORE_VERSION>=20"
    if candidate.url in (DOUYIN_URL, DOUYIN_LITE_URL):
        if candidate.url == DOUYIN_LITE_URL:
            header["name"] = "抖音去广告 Lite（国内版）"
            header["desc"] = "按域名拦截穿山甲、巨量引擎和部分埋点，无需 HTTPS 解密。与国内版二选一。"
        else:
            header["name"] = "抖音去广告（国内版）"
            header["desc"] = "拦截穿山甲、巨量引擎和部分埋点。抖音广告接口返回空 JSON，需启用 HTTPS 解密。"
        notes = [
            "# Modified by SelfSurge: adapted the ad hostname pattern to DOMAIN-WILDCARD.",
            "# License: MIT; see resources/licenses/douyin-lite-LICENSE.",
        ]
    else:
        notes = [
            "# Modified by SelfSurge: normalized metadata, jq syntax, and resource URLs.",
            "# License: GPL-3.0; see resources/licenses/fmz200-wool_scripts-LICENSE.",
        ]
    return "\n".join([
        *[f"#!{key}={value}" for key, value in (header | metadata).items()],
        "", f"# Source: {candidate.url}",
        *notes,
        *body,
    ]).rstrip() + "\n"
