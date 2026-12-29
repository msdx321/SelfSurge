"""Build a complete release in memory before changing any published file."""

import hashlib
import json
import os
import textwrap
from pathlib import Path

from catalog import catalog_entry, metadata, prepare_module
from converters.adapters import YOUTUBE_CONFIG_SCRIPT, YOUTUBE_RESPONSE_URL, adapted_url
from converters.loon import convert_lpx, douyin_module
from converters.quantumult import convert_qx
from converters.scripts import native_responses, select_script_engines
from converters.surge import surge_module
from converters.syntax import _split_parameters
from integration import integrate, trim_mitm
from fetch import PUBLISHED_MODULE_PREFIX, PUBLISHED_PREFIX, fetch_bytes, fetch_text, stale_urls
from mirrors import (
    YOUTUBE_LICENSE_URL, YOUTUBE_MODULE_NAME, YOUTUBE_MODULE_URL, YOUTUBE_REFERENCE_URL,
    YOUTUBE_RESOURCE_PATHS, mirror, preload,
)
from selection import LEGACY_NAMES, select
from startupads import STARTUP_MODULE_NAME, STARTUP_MODULE_URL, configure_fallback, startup_module
from upstreams import CATALOG_URL, DOUYIN_LITE, DOUYIN_URL, TREES, discover


ROOT = Path(__file__).parent
WEIBO_MODULE_NAME = "Weibo_remove_ads.sgmodule"
BILIBILI_PLAYBACK = "Bilibili_Playback.sgmodule"
BILIVERSE_HOME = "https://biliverse.github.io/settings/home.json"
BILIVERSE_PLAYER = "https://raw.githubusercontent.com/Biliverse/ADBlock/v0.7.5/src/process/Response.mjs"
BILIVERSE_PLAYER_SHA256 = "858c8027bc520721999bfe6baeb2119841ba70cda632293f39c06016d85206af"


def bilibili_playback() -> tuple[str, dict]:
    """Keep the original Surge module separate from upstream ad-filter selection."""
    module = (ROOT / "modules" / BILIBILI_PLAYBACK).read_text(encoding="utf-8")
    return module, {
        "upstream": "SelfSurge", "format": "surge", "coverage": "playback",
        "source_sha256": hashlib.sha256(module.encode()).hexdigest(),
        "reason": "过滤已知 PCDN，验证点播 UPOS 镜像，按出口地区和实测结果选择点播与直播线路。",
        "alternatives": [],
    }


def biliverse_player(script: str, source: bytes) -> str:
    """Include just ADBlock's three player handlers, with local wire I/O and no logging."""
    if hashlib.sha256(source).hexdigest() != BILIVERSE_PLAYER_SHA256:
        raise ValueError("unexpected Biliverse ADBlock player source")
    response = source.decode()
    cases = []
    for reply in ("PlayViewReply", "PlayViewUniteReply", "PGCPlayViewReply"):
        before, rest = response.split(f"body = {reply}.fromBinary(rawBody);")
        code, _ = rest.split(f"rawBody = {reply}.toBinary(body);")
        lines = [line for line in textwrap.dedent(code).strip().splitlines()
                 if "Console." not in line and "const oldLength =" not in line]
        block = "\n".join(lines).replace("} else {\n}", "}")
        if reply == "PlayViewUniteReply":
            guard = before.rstrip().splitlines()[-1].strip()
            block = guard + "\n" + textwrap.indent(block, "\t") + "\n}"
        body = textwrap.indent(block.expandtabs(2), "      ")
        cases.append(f'    case "{reply}": {{\n{body}\n      break;\n    }}')
    prefix, start, rest = script.partition("    // Begin generated ADBlock handlers\n")
    _, end, suffix = rest.partition("    // End generated ADBlock handlers\n")
    if not start or not end:
        raise ValueError("missing ADBlock player insertion point")
    return prefix + start + "\n".join(cases) + "\n" + end + suffix


def add_bilibili_resources(files: dict[Path, bytes], resources: dict) -> None:
    script = Path("scripts/Bilibili/playback.js")
    page = Path("resources/Bilibili/playback.html")
    files[script] = biliverse_player((ROOT / script).read_text(encoding="utf-8"), fetch_bytes(BILIVERSE_PLAYER)).encode()
    files[page] = (ROOT / page).read_bytes()
    for path in (script, page):
        resources[path.as_posix()] = {
            "url": PUBLISHED_PREFIX + path.as_posix(),
            "sha256": hashlib.sha256(files[path]).hexdigest(),
        }
    resources[script.as_posix()].update(player_source=BILIVERSE_PLAYER, player_sha256=BILIVERSE_PLAYER_SHA256)

    # Enhanced serves its menu with Map Local. Extend that JSON at build time
    # so opening the page needs neither a second script nor a live upstream fetch.
    source = fetch_bytes(BILIVERSE_HOME)
    home = json.loads(source)
    home["sections"].insert(1, {
        "title": "SelfSurge", "layout": "list",
        "items": [{
            "name": "播放优化", "icon": {"text": "▶︎"},
            "description": "检测线路、临时选线和查看 PCDN 过滤结果",
            "href": "./selfsurge-playback?from=biliverse", "target": "_self",
        }],
    })
    path = Path("resources/Bilibili/home.json")
    files[path] = (json.dumps(home, ensure_ascii=False, indent=2) + "\n").encode()
    resources[path.as_posix()] = {
        "url": BILIVERSE_HOME, "transformation": "add-playback-link",
        "upstream_sha256": hashlib.sha256(source).hexdigest(),
        "sha256": hashlib.sha256(files[path]).hexdigest(),
    }


def weibo_home_tabs(module: str) -> str:
    pattern = r"(?i)^https:\/\/api\.weibo\.cn\/2\/groups\/allgroups\/v2\?"
    lines = module.splitlines()
    scripts = [line for line in lines if f" = type=http-response,pattern={pattern}," in line]
    if len(scripts) != 1:
        raise ValueError("expected one dedicated Weibo home tabs script")
    lines.remove(scripts[0])

    # Check the types in sorted order, but keep the original tab order and groups.
    expression = (
        'if type == "object" and (.pageDatas | type) == "array" '
        'and all(.pageDatas[]; type == "object" and (.pageDataType | type) == "string") '
        'then .pageDatas |= ('
        'map(select(.pageDataType == "homeFeed" or .pageDataType == "homeHot")) as $tabs | '
        'if ($tabs | map(.pageDataType) | sort) == ["homeFeed","homeHot"] '
        'then $tabs else . end) else . end'
    )
    rule = f"http-response-jq {pattern} '{expression}'"
    if "[Body Rewrite]" in lines:
        lines.insert(lines.index("[Body Rewrite]") + 1, rule)
    else:
        index = lines.index("[Script]")
        lines[index:index] = ["[Body Rewrite]", rule, ""]
    return "\n".join(lines) + "\n"


def youtube_module(source: str) -> str:
    lines = source.splitlines()
    header_end = next(
        (index for index, line in enumerate(lines) if not line.startswith("#!")),
        len(lines),
    )
    fields = metadata("\n".join(lines[:header_end]))
    for key in ("name", "desc", "arguments", "arguments-desc"):
        if not fields.get(key):
            raise ValueError(f"YouTube module is missing {key}")
    fields.setdefault("category", "去广告")
    fields["requirement"] = "CORE_VERSION>=22"
    fields["arguments"] += ",extraPlaybackFilter:false"
    fields["arguments-desc"] += (
        r"\n3. 默认已停用 initplayback，让播放请求改走可过滤的接口，无需解密视频。首次启用或更新后请强制退出 YouTube 再打开。若仍有片头广告，可将 extraPlaybackFilter 设为 true 直接拦截该请求，但需解密全部视频流量，会增加耗电并停用 QUIC。"
    )
    header = [f"#!{key}={value}" for key, value in fields.items()]

    response, = (line for line in lines if line.startswith("youtube.response = "))
    options = dict(field.split("=", 1) for field in _split_parameters(response.partition("=")[2]))
    if options.get("type") != "http-response" or options.get("script-path") != YOUTUBE_RESPONSE_URL:
        raise ValueError("unexpected Maasea YouTube response script")
    options["script-path"] = adapted_url(YOUTUBE_RESPONSE_URL)
    options["pattern"] = (
        r"^https:\/\/youtubei\.googleapis\.com\/youtubei\/v1\/"
        r"(browse|next|player|search|reel\/reel_watch_sequence|guide|account\/get_setting|get_watch)(\?.*)?$"
    )
    config_script = PUBLISHED_PREFIX + YOUTUBE_CONFIG_SCRIPT.as_posix()
    license_path = YOUTUBE_RESOURCE_PATHS[YOUTUBE_LICENSE_URL]
    enabled = """#!REQUIREMENT "'{{{extraPlaybackFilter}}}' == 'true'" """
    disabled = """#!REQUIREMENT "'{{{extraPlaybackFilter}}}' != 'true'" """
    # A fallback for apps that still send initplayback after its config is disabled.
    # The same hosts serve the video itself, so this rule decrypts all playback traffic.
    init = r"^https?://rr?\d+---sn-[\w-]+\.googlevideo\.com/initplayback\?(?:[^&#]*&)*(?:ack|oad)="
    ad_break = r"^https://youtubei\.googleapis\.com/youtubei/v1/player/ad_break(?:\?|$)"
    body = [
        "",
        f"# Source: {YOUTUBE_MODULE_URL}",
        f"# Selected via ddgksf2013: {YOUTUBE_REFERENCE_URL}",
        "# Modified by SelfSurge: disable initplayback through the API config and mirror the response script.",
        f"# License: Apache-2.0 {PUBLISHED_PREFIX}{license_path.as_posix()}",
        "",
        "[Map Local]",
        f'{enabled}{init} data-type=text data="" status-code=200',
        f'{ad_break} data-type=text data="" header="Content-Type:application/x-protobuf" status-code=200',
        "",
        "[Script]",
        "youtube.response = " + ",".join(f"{key}={value}" for key, value in options.items()),
        r"youtube.config.response = type=http-response,pattern=^https://youtubei\.googleapis\.com/youtubei/v1/"
        r"(?:log_event|config)(?:\?|$),requires-body=1,binary-body-mode=1,engine=jsc,script-path=" + config_script,
        # Every endpoint must send the server's own hash, or it returns a new config.
        r"youtube.config.request = type=http-request,pattern=^https://youtubei\.googleapis\.com/youtubei/v1/,"
        "engine=jsc,script-path=" + config_script,
        "",
        "[MITM]",
        enabled + "hostname = %APPEND% youtubei.googleapis.com, r*---sn-*.googlevideo.com",
        disabled + "hostname = %APPEND% youtubei.googleapis.com",
    ]
    return "\n".join(header + body) + "\n"


def _preserve_urls(files: dict[Path, bytes], modules: dict, resources: dict) -> None:
    """A disappearing upstream must not silently delete a subscription."""
    previous = json.loads((ROOT / "sources.json").read_text(encoding="utf-8"))
    if lost := previous["modules"].keys() - modules.keys():
        raise ValueError(f"missing subscription(s), add an explicit alias: {sorted(lost)}")
    # Older installed modules may request a retired resource while updating.
    for relative in previous["resources"].keys() - resources.keys():
        entry = previous["resources"][relative]
        path = Path(relative)
        if path.is_absolute() or ".." in path.parts or path.parts[0] not in {"scripts", "resources"}:
            raise ValueError(f"invalid published resource: {relative}")
        content = (ROOT / path).read_bytes()
        if hashlib.sha256(content).hexdigest() != entry["sha256"]:
            raise ValueError(f"published resource changed: {relative}")
        files[path] = content
        resources[relative] = {**entry, "retained": True}


def build() -> tuple[dict[Path, bytes], dict, list[dict]]:
    icons = json.loads((ROOT / "module-icons.json").read_text(encoding="utf-8"))
    candidates = discover()
    sources = {candidate.url: candidate for candidate in candidates}
    selected, decisions, excluded = select(candidates)
    resources = preload(selected)
    unavailable = {url for url, content in resources.items() if content is None}
    script_sources = resources.copy()
    modules = {}
    module_sources = {}
    errors = []
    for candidate in selected:
        name, source_url = candidate.name, candidate.url
        try:
            if name == YOUTUBE_MODULE_NAME:
                source_url = YOUTUBE_MODULE_URL
                source = fetch_text(source_url)
                module = youtube_module(source)
                decisions[name].update(upstream="Maasea / ddgksf2013", format="surge",
                                       source_sha256=hashlib.sha256(source.encode()).hexdigest())
                decisions[name]["alternatives"].append({"upstream": "Kelee", "url": candidate.url})
            elif source_url == DOUYIN_URL:
                module = douyin_module(candidate.text, source_url, lite=name == DOUYIN_LITE)
            elif candidate.format == "loon":
                module = convert_lpx(candidate.text, source_url=source_url,
                                     unavailable_resources=unavailable, script_sources=script_sources)
                if name == WEIBO_MODULE_NAME:
                    module = weibo_home_tabs(module)
            elif candidate.format == "surge":
                module = surge_module(candidate)
            else:
                module = convert_qx(candidate.text, source_url)
            modules[name] = integrate(name, module, decisions[name], sources)
        except ValueError as error:
            errors.append(f"{name}: {error}")
            continue
        module_sources[f"modules/{name}"] = source_url
    if errors:
        raise ValueError(f"{len(errors)} conversion error(s):\n" + "\n".join(errors))

    general_source = fetch_bytes(STARTUP_MODULE_URL, user_agent="surge").decode("utf-8-sig")
    modules[STARTUP_MODULE_NAME] = startup_module(general_source)
    module_sources[f"modules/{STARTUP_MODULE_NAME}"] = STARTUP_MODULE_URL
    decisions[STARTUP_MODULE_NAME] = {
        "upstream": "ddgksf2013", "format": "quantumult", "coverage": "general",
        "source_sha256": hashlib.sha256(general_source.encode()).hexdigest(),
        "reason": "默认启用全部通用规则，可用 exclude_apps 排除已启用的应用。",
        "alternatives": [],
    }
    files, mirrored_sources, missing = mirror(modules, resources)
    for alias, target in LEGACY_NAMES.items():
        decisions[alias] = {**decisions[target], "alias_of": target}
        module_sources[f"modules/{alias}"] = module_sources[f"modules/{target}"]
    general = modules.pop(STARTUP_MODULE_NAME)
    modules[STARTUP_MODULE_NAME], exclusions = configure_fallback(general, modules, decisions)
    decisions[STARTUP_MODULE_NAME]["app_exclusions"] = exclusions

    modules[BILIBILI_PLAYBACK], decisions[BILIBILI_PLAYBACK] = bilibili_playback()
    module_sources[f"modules/{BILIBILI_PLAYBACK}"] = PUBLISHED_MODULE_PREFIX + BILIBILI_PLAYBACK
    add_bilibili_resources(files, mirrored_sources)
    content = (ROOT / YOUTUBE_CONFIG_SCRIPT).read_bytes()
    files[YOUTUBE_CONFIG_SCRIPT] = content
    mirrored_sources[YOUTUBE_CONFIG_SCRIPT.as_posix()] = {
        "url": PUBLISHED_PREFIX + YOUTUBE_CONFIG_SCRIPT.as_posix(),
        "sha256": hashlib.sha256(content).hexdigest(),
    }

    web_catalog = []
    for name, module in modules.items():
        if decisions[name].get("adblock"):
            module = trim_mitm(name, module)
        module = native_responses(module, mirrored_sources)
        module = select_script_engines(module)
        module = prepare_module(name, module, decisions[name], icons)
        files[Path("modules", name)] = module.encode()
        if "alias_of" in decisions[name]:
            continue
        web_catalog.append(catalog_entry(
            name, module, module_sources[f"modules/{name}"], decisions[name], exclusions.get(name),
        ))
    for alias, target in LEGACY_NAMES.items():
        content = files[Path("modules", target)].decode()
        files[Path("modules", alias)] = prepare_module(alias, content, decisions[alias], {}).encode()

    entries = {entry["file"]: entry for entry in web_catalog}
    for name, plan in decisions.items():
        if target := plan.get("alias_of"):
            entry = entries[target]
            entry.setdefault("aliases", []).append(name)
            title = metadata(files[Path("modules", name)].decode())["name"]
            if title != entry["name"]:
                entry.setdefault("alias_names", []).append(title)
    web_catalog.sort(key=lambda item: (item["kind"] != "general", item["file"].lower()))
    _preserve_urls(files, module_sources, mirrored_sources)
    manifest = {
        "catalog": CATALOG_URL,
        "upstreams": {"Kelee": CATALOG_URL, **TREES, "qiuyue0": DOUYIN_URL},
        "modules": module_sources,
        "selection": decisions,
        "excluded": excluded,
        "resources": mirrored_sources,
        "unavailable_resources": missing,
    }
    return files, manifest, web_catalog


def main() -> None:
    files, manifest, web_catalog = build()
    for relative, content in files.items():
        path = ROOT / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.is_file() or path.read_bytes() != content:
            path.write_bytes(content)
    (ROOT / "sources.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8",
    )
    (ROOT / "web" / "catalog.json").write_text(
        json.dumps(web_catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    print(f"generated {len(manifest['modules'])} modules and "
          f"{len(manifest['resources'])} resources; {len(manifest['unavailable_resources'])} unavailable")
    if stale_urls and (output := os.environ.get("GITHUB_OUTPUT")):
        with open(output, "a", encoding="utf-8") as file:
            file.write(f"stale={' '.join(sorted(stale_urls))}\n")


if __name__ == "__main__":
    main()
