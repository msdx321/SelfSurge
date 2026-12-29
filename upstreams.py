"""Discover upstream modules, including alternatives used during review."""

import concurrent.futures
import json
import re
from dataclasses import dataclass, replace
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from fetch import UPSTREAM_ERRORS, failure_reason, fetch_text, plugin_url


CATALOG_URL = "https://hub.kelee.one/list.json"
TREES = {
    "fmz200": "https://api.github.com/repos/fmz200/wool_scripts/git/trees/main?recursive=1",
    "ddgksf2013": "https://api.github.com/repos/ddgksf2013/Rewrite/git/trees/master?recursive=1",
}
DOUYIN_URL = "https://raw.githubusercontent.com/qiuyue0/loon-plugins/main/Plugins/douyin.lpx"
DOUYIN_LITE = "DouyinLite_remove_ads.sgmodule"
UMETRIP_URL = "https://ddgksf2013.top/rewrite/UmetripAds.conf"

# Upstream changed the casing, but installed subscriptions use the original URLs.
FMZ200_PUBLISHED_NAMES = {
    "Caixin.sgmodule": "CaiXin.sgmodule",
    "CSDN.sgmodule": "csdn.sgmodule",
    "ShenZhenTong.sgmodule": "ShenzhenTong.sgmodule",
}


@dataclass
class Candidate:
    name: str
    url: str
    upstream: str
    format: str
    title: str = ""
    adblock: bool = True
    text: str = ""


def _load(candidate: Candidate) -> str:
    """Read a candidate and return the reason if it cannot be used."""
    try:
        candidate.text = fetch_text(candidate.url)
        if not candidate.title:
            pattern = r"^#!name=(.+)" if candidate.format == "surge" else r"^//\s*@ScriptName\s+(.+)"
            match = re.search(pattern, candidate.text, re.MULTILINE)
            if not match:
                raise ValueError(f"missing plugin title: {candidate.url}")
            candidate.title = match.group(1).strip()
    except UPSTREAM_ERRORS as error:
        return failure_reason(error)
    return ""


def discover() -> tuple[list[Candidate], dict[str, str]]:
    """Return the usable candidates and the reason for each unusable URL."""
    payload = json.loads(fetch_text(CATALOG_URL))
    candidates = []
    broken = {}
    for item in payload.get("lists", []):
        url = plugin_url(item["url"])
        path = PurePosixPath(urlsplit(url).path)
        if path.suffix.lower() != ".lpx":
            broken[url] = f"catalog entry is not an LPX plugin: {url}"
            continue
        adblock = "去广告" in item.get("tag", []) and "重定向" not in item["name"]
        candidates.append(Candidate(path.stem + ".sgmodule", url, "Kelee", "loon", item["name"], adblock))
    if not candidates:
        raise ValueError("Kelee catalog contains no plugins")
    for upstream, tree_url in TREES.items():
        tree = json.loads(fetch_text(tree_url))
        if tree.get("truncated") or not tree.get("tree"):
            raise ValueError(f"incomplete GitHub tree: {tree_url}")
        for entry in tree["tree"]:
            path = entry["path"]
            if upstream == "fmz200":
                if not (path.startswith("Surge/module/split/") and path.endswith(".sgmodule")):
                    continue
                url = "https://raw.githubusercontent.com/fmz200/wool_scripts/main/" + path
                filename = PurePosixPath(path).name
                name = FMZ200_PUBLISHED_NAMES.get(filename, filename)
                kind = "surge"
            else:
                if not (path.startswith("AdBlock/") and path.endswith(".conf")) or path in {
                    "AdBlock/YoutubeAds.conf", "AdBlock/UmetripAds.conf",
                }:
                    continue
                url = "https://raw.githubusercontent.com/ddgksf2013/Rewrite/master/" + path
                name = PurePosixPath(path).stem + ".sgmodule"
                kind = "quantumult"
            candidates.append(Candidate(name, url, upstream, kind))
    candidates.append(Candidate("UmetripAds.sgmodule", UMETRIP_URL, "ddgksf2013", "quantumult"))
    douyin = Candidate("Douyin_remove_ads.sgmodule", DOUYIN_URL, "qiuyue0", "loon", "抖音去广告")
    candidates.append(douyin)
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
        for candidate, reason in zip(candidates, executor.map(_load, candidates)):
            if reason:
                broken[candidate.url] = reason
    candidates.append(replace(douyin, name=DOUYIN_LITE, title="抖音去广告 Lite"))
    return [candidate for candidate in candidates if candidate.url not in broken], broken
