"""Discover upstream modules, including alternatives used during review."""

import concurrent.futures
import json
import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from fetch import fetch_text, plugin_url


CATALOG_URL = "https://hub.kelee.one/list.json"
TREES = {
    "fmz200": "https://api.github.com/repos/fmz200/wool_scripts/git/trees/main?recursive=1",
    "ddgksf2013": "https://api.github.com/repos/ddgksf2013/Rewrite/git/trees/master?recursive=1",
}
DOUYIN_ROOT = "https://raw.githubusercontent.com/k6nfmm7dbr-commits/douyin-lite/main/"
DOUYIN_URL = DOUYIN_ROOT + "surge/douyin-lite-plus.sgmodule"
DOUYIN_LITE_URL = DOUYIN_ROOT + "surge/douyin-lite.sgmodule"
UMETRIP_URL = "https://ddgksf2013.top/rewrite/UmetripAds.conf"


@dataclass
class Candidate:
    name: str
    url: str
    upstream: str
    format: str
    title: str = ""
    adblock: bool = True
    text: str = ""


def discover() -> list[Candidate]:
    payload = json.loads(fetch_text(CATALOG_URL))
    candidates = []
    for item in payload.get("lists", []):
        url = plugin_url(item["url"])
        path = PurePosixPath(urlsplit(url).path)
        if path.suffix.lower() != ".lpx":
            raise ValueError(f"catalog entry is not an LPX plugin: {url}")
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
                kind = "surge"
            else:
                if not (path.startswith("AdBlock/") and path.endswith(".conf")) or path in {
                    "AdBlock/YoutubeAds.conf", "AdBlock/UmetripAds.conf",
                }:
                    continue
                url = "https://raw.githubusercontent.com/ddgksf2013/Rewrite/master/" + path
                kind = "quantumult"
            candidates.append(Candidate(PurePosixPath(path).stem + ".sgmodule", url, upstream, kind))
    candidates.append(Candidate("UmetripAds.sgmodule", UMETRIP_URL, "ddgksf2013", "quantumult"))
    candidates.append(Candidate("Douyin_remove_ads.sgmodule", DOUYIN_URL, "Minis", "surge", "抖音去广告"))
    candidates.append(Candidate("DouyinLite_remove_ads.sgmodule", DOUYIN_LITE_URL, "Minis", "surge", "抖音去广告 Lite"))
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
        texts = executor.map(fetch_text, (candidate.url for candidate in candidates))
        for candidate, text in zip(candidates, texts):
            candidate.text = text
            if not candidate.title:
                pattern = r"^#!name=(.+)" if candidate.format == "surge" else r"^//\s*@ScriptName\s+(.+)"
                match = re.search(pattern, text, re.MULTILINE)
                if not match:
                    raise ValueError(f"missing plugin title: {candidate.url}")
                candidate.title = match.group(1).strip()
    return candidates
