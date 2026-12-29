"""Build a complete release in memory before changing any published file."""

import hashlib
import json
import os
import re
import textwrap
from pathlib import Path
from urllib.parse import unquote

from catalog import catalog_entry, metadata, prepare_module
from converters.adapters import YOUTUBE_CONFIG_SCRIPT, YOUTUBE_RESPONSE_URL, adapted_url
from converters.loon import convert_lpx, douyin_module
from converters.quantumult import convert_qx
from converters.scripts import native_responses, select_script_engines
from converters.surge import surge_module
from converters.syntax import _split_parameters
from integration import integrate, trim_mitm
from fetch import (
    PUBLISHED_MODULE_PREFIX, PUBLISHED_PREFIX, UPSTREAM_ERRORS, failure_reason, fetch_bytes, fetch_text, stale_urls,
)
from mirrors import (
    YOUTUBE_LICENSE_URL, YOUTUBE_MODULE_NAME, YOUTUBE_MODULE_URL, YOUTUBE_REFERENCE_URL,
    YOUTUBE_RESOURCE_PATHS, mirror, preload,
)
from selection import LEGACY_NAMES, select
from startupads import STARTUP_MODULE_NAME, STARTUP_MODULE_URL, configure_fallback, startup_module
from upstreams import CATALOG_URL, DOUYIN_LITE, DOUYIN_URL, TREES, Candidate, discover


ROOT = Path(__file__).parent
WEIBO_MODULE_NAME = "Weibo_remove_ads.sgmodule"
BILIBILI_PLAYBACK = "Bilibili_Playback.sgmodule"
# More failures suggest a broad upstream change or a generator bug.
MAX_HELD = 10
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


class Release:
    """Modules being built. One that fails keeps its published version."""

    def __init__(self) -> None:
        self.previous = json.loads((ROOT / "sources.json").read_text(encoding="utf-8"))
        self.modules: dict[str, str] = {}
        self.sources: dict[str, str] = {}
        self.decisions: dict[str, dict] = {}
        self.excluded: list[dict] = []
        self.failures: dict[str, str] = {}

    def published(self) -> set[str]:
        return {path.removeprefix("modules/") for path in self.previous["modules"]}

    def fail(self, name: str, reason: str) -> None:
        if name in self.failures:
            return
        self.failures[name] = reason
        path = f"modules/{name}"
        if path in self.previous["modules"]:
            self.modules[name] = (ROOT / path).read_text(encoding="utf-8")
            self.sources[path] = self.previous["modules"][path]
            self.decisions[name] = self.previous["selection"][name]
            return
        # A new module has no published version. Its old editions keep theirs.
        self.modules.pop(name, None)
        self.sources.pop(path, None)
        self.decisions.pop(name, None)
        for alias in [alias for alias, plan in self.decisions.items() if plan.get("alias_of") == name]:
            self.fail(alias, reason)

    def fresh(self) -> dict[str, str]:
        return {name: module for name, module in self.modules.items() if name not in self.failures}

    def choose(self, candidates: list[Candidate], broken: dict[str, str]) -> list[Candidate]:
        """Select sources, holding back modules whose files are broken, missing or renamed."""
        selected, self.decisions, self.excluded, undecided = select(candidates)
        self.excluded.extend({"url": url, "reason": reason} for url, reason in broken.items())
        for name, reason in undecided.items():
            self.fail(name, reason)
        for name in sorted(self.published() - LEGACY_NAMES.keys()):
            # Do not silently replace a broken source with another upstream.
            urls = [self.previous["modules"][f"modules/{name}"]]
            urls += [part["url"] for part in self.previous["selection"][name].get("parts", [])]
            for url in urls:
                if url in broken:
                    self.fail(name, broken[url])
        generated = LEGACY_NAMES.keys() | {STARTUP_MODULE_NAME, BILIBILI_PLAYBACK}
        for name in sorted(self.published() - self.decisions.keys() - generated):
            self.fail(name, "missing upstream, add an alias if it was renamed")
        # Publishing a renamed file would create a second subscription for the same app.
        held = {
            alias: name for name in sorted(self.failures) if name in self.decisions
            for alias in self.decisions[name].get("app_aliases", [])
        }
        for name in sorted(self.decisions.keys() - self.published()):
            if name in self.failures:
                continue
            if owners := {held[alias] for alias in self.decisions[name]["app_aliases"] if alias in held}:
                self.fail(name, f"new filename for {', '.join(sorted(owners))}")
        return [candidate for candidate in selected if candidate.name not in self.failures]

    def retain_resources(self, files: dict[Path, bytes], resources: dict) -> None:
        """Keep retired resources, and the scripts that only held modules use."""
        def used(modules: list[str]) -> set[str]:
            pattern = re.escape(PUBLISHED_PREFIX) + r"([^,\s\"]+)"
            return {unquote(path) for module in modules for path in re.findall(pattern, module)}

        fresh = self.fresh()
        held = used([module for name, module in self.modules.items() if name not in fresh]) - used(list(fresh.values()))
        # Older installed modules may request a retired resource while updating.
        for relative, entry in self.previous["resources"].items():
            if relative in resources and relative not in held:
                continue
            path = Path(relative)
            if path.is_absolute() or ".." in path.parts or path.parts[0] not in {"scripts", "resources"}:
                raise ValueError(f"invalid published resource: {relative}")
            content = (ROOT / path).read_bytes()
            if hashlib.sha256(content).hexdigest() != entry["sha256"]:
                raise ValueError(f"published resource changed: {relative}")
            files[path] = content
            resources[relative] = {**entry, "retained": True}


def _convert(candidate: Candidate, decision: dict, unavailable: set[str], scripts: dict) -> tuple[str, str]:
    """Return the Surge module and its source URL."""
    name, source_url = candidate.name, candidate.url
    if name == YOUTUBE_MODULE_NAME:
        source = fetch_text(YOUTUBE_MODULE_URL)
        module = youtube_module(source)
        decision.update(upstream="Maasea / ddgksf2013", format="surge",
                        source_sha256=hashlib.sha256(source.encode()).hexdigest())
        decision["alternatives"].append({"upstream": "Kelee", "url": candidate.url})
        return module, YOUTUBE_MODULE_URL
    if source_url == DOUYIN_URL:
        return douyin_module(candidate.text, source_url, lite=name == DOUYIN_LITE), source_url
    if candidate.format == "loon":
        module = convert_lpx(candidate.text, source_url=source_url,
                             unavailable_resources=unavailable, script_sources=scripts)
        return weibo_home_tabs(module) if name == WEIBO_MODULE_NAME else module, source_url
    if candidate.format == "surge":
        return surge_module(candidate), source_url
    return convert_qx(candidate.text, source_url), source_url


def _finish(name: str, module: str, decision: dict, resources: dict) -> str:
    if decision.get("adblock"):
        module = trim_mitm(name, module)
    return select_script_engines(native_responses(module, resources))


def build() -> tuple[dict[Path, bytes], dict, list[dict]]:
    icons = json.loads((ROOT / "module-icons.json").read_text(encoding="utf-8"))
    release = Release()
    candidates, broken = discover()
    sources = {candidate.url: candidate for candidate in candidates}
    selected = release.choose(candidates, broken)
    modules, module_sources, decisions = release.modules, release.sources, release.decisions
    resources = preload(selected, broken)
    unavailable = {url for url, content in resources.items() if content is None}
    script_sources = resources.copy()
    for candidate in selected:
        name = candidate.name
        try:
            module, source_url = _convert(candidate, decisions[name], unavailable, script_sources)
            modules[name] = integrate(name, module, decisions[name], sources)
            module_sources[f"modules/{name}"] = source_url
        except UPSTREAM_ERRORS as error:
            release.fail(name, failure_reason(error))

    try:
        general_source = fetch_bytes(STARTUP_MODULE_URL, user_agent="surge").decode("utf-8-sig")
        modules[STARTUP_MODULE_NAME] = startup_module(general_source)
        module_sources[f"modules/{STARTUP_MODULE_NAME}"] = STARTUP_MODULE_URL
        decisions[STARTUP_MODULE_NAME] = {
            "upstream": "ddgksf2013", "format": "quantumult", "coverage": "general",
            "source_sha256": hashlib.sha256(general_source.encode()).hexdigest(),
            "reason": "默认启用全部通用规则，可用 exclude_apps 排除已启用的应用。",
            "alternatives": [],
        }
    except UPSTREAM_ERRORS as error:
        release.fail(STARTUP_MODULE_NAME, failure_reason(error))

    linked = release.fresh()
    files, mirrored_sources, missing, failures = mirror(linked, resources, broken)
    modules.update(linked)
    for name, reason in failures.items():
        release.fail(name, reason)

    modules[BILIBILI_PLAYBACK], decisions[BILIBILI_PLAYBACK] = bilibili_playback()
    module_sources[f"modules/{BILIBILI_PLAYBACK}"] = PUBLISHED_MODULE_PREFIX + BILIBILI_PLAYBACK
    try:
        add_bilibili_resources(files, mirrored_sources)
    except UPSTREAM_ERRORS as error:
        release.fail(BILIBILI_PLAYBACK, failure_reason(error))
    content = (ROOT / YOUTUBE_CONFIG_SCRIPT).read_bytes()
    files[YOUTUBE_CONFIG_SCRIPT] = content
    mirrored_sources[YOUTUBE_CONFIG_SCRIPT.as_posix()] = {
        "url": PUBLISHED_PREFIX + YOUTUBE_CONFIG_SCRIPT.as_posix(),
        "sha256": hashlib.sha256(content).hexdigest(),
    }

    finished = {}
    for name, module in release.fresh().items():
        if name == STARTUP_MODULE_NAME:
            continue
        try:
            finished[name] = _finish(name, module, decisions[name], mirrored_sources)
        except UPSTREAM_ERRORS as error:
            release.fail(name, failure_reason(error))
    for alias, target in LEGACY_NAMES.items():
        decisions[alias] = {**decisions[target], "alias_of": target}
        module_sources[f"modules/{alias}"] = module_sources[f"modules/{target}"]
    if STARTUP_MODULE_NAME not in release.failures:
        try:
            # The exclusions depend on the rules of every other app module.
            apps = {name: module for name, module in modules.items() if name != STARTUP_MODULE_NAME}
            general, exclusions = configure_fallback(modules[STARTUP_MODULE_NAME], apps, decisions)
            finished[STARTUP_MODULE_NAME] = _finish(
                STARTUP_MODULE_NAME, general, decisions[STARTUP_MODULE_NAME], mirrored_sources)
            decisions[STARTUP_MODULE_NAME]["app_exclusions"] = exclusions
        except UPSTREAM_ERRORS as error:
            release.fail(STARTUP_MODULE_NAME, failure_reason(error))
    exclusions = decisions[STARTUP_MODULE_NAME]["app_exclusions"]
    if len(held := release.failures.keys() & modules.keys()) > MAX_HELD:
        raise ValueError(f"{len(held)} published modules failed:\n" + "\n".join(
            f"{name}: {reason}" for name, reason in release.failures.items()))

    web_catalog = []
    for name, module in modules.items():
        if name not in release.failures:
            module = prepare_module(name, finished[name], decisions[name], icons)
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
    release.retain_resources(files, mirrored_sources)
    manifest = {
        "catalog": CATALOG_URL,
        "upstreams": {"Kelee": CATALOG_URL, **TREES, "qiuyue0": DOUYIN_URL},
        "modules": module_sources,
        "selection": decisions,
        "excluded": release.excluded,
        "failures": release.failures,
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
    failures = [f"{name}: {reason}" for name, reason in manifest["failures"].items()]
    for failure in failures:
        print("not updated: " + failure)
    if output := os.environ.get("GITHUB_OUTPUT"):
        with open(output, "a", encoding="utf-8") as file:
            if stale_urls:
                file.write(f"stale={' '.join(sorted(stale_urls))}\n")
            if failures:
                file.write("\n".join(["failures<<END_OF_FAILURES", *failures, "END_OF_FAILURES"]) + "\n")


if __name__ == "__main__":
    main()
