"""Match editions and keep the public filename independent of upstream choice."""

import hashlib
import re
from dataclasses import replace
from pathlib import PurePosixPath

from curation import review_for
from upstreams import Candidate, DOUYIN_LITE_URL, DOUYIN_URL


SOURCE_ORDER = {"Kelee": 0, "fmz200": 1, "ddgksf2013": 2, "Minis": 3}

# Different product names that cannot be inferred from filenames and titles.
# Editions and mini programs remain distinct unless their scope is the same.
ALIASES = {
    "neteasemail": "网易邮箱大师", "网易邮箱": "网易邮箱大师",
    "滴滴出行": "滴滴", "斗鱼直播": "斗鱼", "云麦": "好轻",
    "快看": "快看漫画", "超星学习通": "学习通", "球迷报": "直播吧",
    "小黄鱼": "闲鱼", "goofish": "闲鱼", "xianyu": "闲鱼",
    "小宇宙fm": "小宇宙", "网易大神": "neteasegodlike",
    "微信小程序": "wexinminiprograms", "applet": "wexinminiprograms",
    "微信公众号": "weixinofficialaccounts",
    "bingsimplify": "bing", "bing首页简化": "bing",
    "keep应用": "keep", "redditenhance": "reddit", "reddit增强": "reddit",
    "菜鸟裹裹": "菜鸟", "cainiaoguoguo": "菜鸟", "cainiao": "菜鸟",
    "优酷视频": "优酷", "youkuvideo": "youku",
    "萤石云视频": "萤石", "videogo": "ezviz",
    "小米音箱": "小爱音箱", "xiaomispeaker": "xiaoaispeaker",
}


def _identity(value: str) -> str:
    value = re.sub(r"\[墨鱼版\]", "", value)
    value = re.sub(r"去除?广告|净化|_?remove_?ads|Ads$", "", value, flags=re.I)
    value = re.sub(r"[^\w]", "", value).replace("_", "").lower()
    return ALIASES.get(value, value)


def _aliases(candidate: Candidate) -> set[str]:
    return {_identity(value) for value in (candidate.title, PurePosixPath(candidate.name).stem) if value}


def _coverage(candidate: Candidate) -> int:
    text = "\n".join(line for line in candidate.text.splitlines() if not line.lstrip().startswith(("#", "//")))
    if re.search(r"\[Script\]|\[Body Rewrite\]|\b(?:script-(?:request|response)|(?:request|response)[.-](?:body|json))", text):
        return 2
    if re.search(r"\[(?:Rewrite|URL Rewrite|Map Local|Header Rewrite)\]| url ", text):
        return 1
    return 0


# The old WiFi slug and duplicated Kelee entry follow the canonical content.
# Independently published fmz200 variants keep their own MITM scope on update.
LEGACY_NAMES = {
    "WIFIwannengyuechi.sgmodule": "WiFiMasterKey.sgmodule",
    "Wacai_remove_ads.sgmodule": "WaCaiJiZhang_remove_ads.sgmodule",
}
LEGACY_VARIANTS = {
    "DiDiChuxing.sgmodule": "DiDi_remove_ads.sgmodule",
    "DouyuLive.sgmodule": "Douyu_remove_ads.sgmodule",
    "YunMai.sgmodule": "YunmaiScale_remove_ads.sgmodule",
    "KuaiKan.sgmodule": "KuaiKanComic_remove_ads.sgmodule",
    "ChaoXingXueXiTong.sgmodule": "ChaoXingStudy_remove_ads.sgmodule",
    "QiuMiBao.sgmodule": "Zhibo8_remove_ads.sgmodule",
}


def _excluded(candidate: Candidate) -> str:
    if "已失效" in candidate.title:
        return "upstream explicitly marks this plugin as retired"
    if candidate.upstream == "fmz200" and candidate.name in {
        "AdAlliance.sgmodule", "WeChatUnlockLinkRestrict.sgmodule", "Alibaba.sgmodule",
    }:
        return "shared network or utility, outside individual ad modules"
    if candidate.upstream == "ddgksf2013" and candidate.name == "WeiboAds.sgmodule":
        return "combines Weibo editions, handled separately"
    return ""


def _groups(candidates: list[Candidate], excluded: list[dict]) -> list[list[Candidate]]:
    groups: list[list[Candidate]] = []
    index = {}
    fragments = []
    for item in candidates:
        if reason := _excluded(item):
            excluded.append({"url": item.url, "reason": reason})
            continue
        if item.upstream == "fmz200" and not _coverage(item):
            fragments.append(item)
            continue
        names = _aliases(item) if item.adblock else {"utility:" + item.name}
        hits = {index[name] for name in names if name in index}
        if len(hits) > 1:
            raise ValueError(f"ambiguous app identity for {item.url}: {sorted(names)}")
        group = hits.pop() if hits else len(groups)
        if group == len(groups):
            groups.append([])
        groups[group].append(item)
        index.update(dict.fromkeys(names, group))

    # A domains-only file can supply evidence for an app but must never join
    # two otherwise distinct apps or replace a working implementation.
    for item in fragments:
        hits = {index[name] for name in _aliases(item) if name in index}
        if len(hits) == 1 and re.search(r"(?m)^DOMAIN(?:-SUFFIX)?,", item.text):
            groups[hits.pop()].append(item)
        else:
            excluded.append({"url": item.url, "reason": "no standalone application rewrite"})
    return groups


def select(candidates: list[Candidate]) -> tuple[list[Candidate], dict, list[dict]]:
    selected = []
    decisions = {}
    excluded = []
    legacy_names = {item.name for item in candidates if item.upstream == "Kelee"}
    for group in _groups(candidates, excluded):
        legacy = next((c for c in group if c.upstream == "Kelee" and c.name not in LEGACY_NAMES), None)
        ranked = sorted(group, key=lambda c: (-_coverage(c), SOURCE_ORDER[c.upstream], c.url))
        name = legacy.name if legacy else ranked[0].name
        if not legacy and name in legacy_names:
            name = PurePosixPath(name).stem + "_remove_ads.sgmodule"
        if name in decisions or name in LEGACY_NAMES or name in LEGACY_VARIANTS:
            raise ValueError(f"unrelated applications share filename: {name}")

        review = review_for(name)
        winner = ranked[0]
        if name == "YouTube_remove_ads.sgmodule":
            winner = legacy  # The published version uses Maasea's native Surge module.
        elif review:
            winner = next((c for c in ranked if c.upstream == review.primary), None)
            if not winner:
                raise ValueError(f"{name}: reviewed primary {review.primary} is missing")
        reason = "仅此来源提供该功能。"
        if review:
            reason = review.reason
        elif winner.url == DOUYIN_URL:
            reason = "国内版同时处理广告域名与应用内接口。"
        elif winner.url == DOUYIN_LITE_URL:
            reason = "国内精简版仅按域名拦截，无需 HTTPS 解密。"
        elif len(group) > 1:
            reason = "保留当前主模块的完整处理，备选来源仅作对照。"
        decisions[name] = {
            "upstream": winner.upstream,
            "format": winner.format,
            "adblock": winner.adblock,
            "app_aliases": sorted(set().union(*(_aliases(c) for c in group))),
            "coverage": ("domains", "rewrites", "body-or-script")[_coverage(winner)],
            "source_sha256": hashlib.sha256(winner.text.encode()).hexdigest(),
            "reason": reason,
            "alternatives": [
                {"upstream": c.upstream, "url": c.url, "name": c.title} for c in ranked if c is not winner
            ],
        }
        selected.append(replace(winner, name=name))
        for variant in group:
            if LEGACY_VARIANTS.get(variant.name) != name:
                continue
            selected.append(variant)
            decisions[variant.name] = {
                "alias_of": name, "upstream": variant.upstream, "format": variant.format,
                "adblock": True, "app_aliases": sorted(_aliases(variant)),
                "coverage": ("domains", "rewrites", "body-or-script")[_coverage(variant)],
                "source_sha256": hashlib.sha256(variant.text.encode()).hexdigest(),
                "reason": "旧订阅保留该来源的规则和解密范围，目录中与主模块合并展示。",
                "alternatives": [],
            }
    return selected, decisions, excluded
