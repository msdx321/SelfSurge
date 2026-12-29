"""Match editions and keep the public filename independent of upstream choice."""

import hashlib
import re
from dataclasses import replace
from pathlib import PurePosixPath

from curation import review_for
from upstreams import Candidate, DOUYIN_LITE, DOUYIN_URL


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
    "财新网": "财新", "飞客茶馆": "飞客", "飞猪旅行": "飞猪",
    "游戏时光": "vgtime", "vista看天下": "看天下",
    "小米音箱": "小爱音箱", "xiaomispeaker": "xiaoaispeaker",
}


def _identity(value: str) -> str:
    value = re.sub(r"\[墨鱼版\]", "", value)
    value = re.sub(r"去除?广告|净化|_?remove_?ads|Ads$", "", value, flags=re.I)
    value = re.sub(r"[^\w]", "", value).replace("_", "").lower()
    return ALIASES.get(value, value)


def _aliases(candidate: Candidate) -> set[str]:
    if candidate.name == "WeiboAds.sgmodule" and candidate.upstream == "ddgksf2013":
        # Only reviewed main-app endpoints are eligible from this mixed bundle.
        return {"weibo"}
    return {_identity(value) for value in (candidate.title, PurePosixPath(candidate.name).stem) if value}


def _coverage(candidate: Candidate) -> int:
    if candidate.name == DOUYIN_LITE:
        return 0
    section = ""
    score = 0
    for raw in candidate.text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", "//", ";")):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line
            continue
        if section in {"[Script]", "[Body Rewrite]"} or re.search(
            r"\b(?:script-(?:request|response)|(?:request|response)[.-](?:body|json)|jsonjq-response-body)", line
        ):
            return 2
        if section in {"[Rewrite]", "[URL Rewrite]", "[Map Local]", "[Header Rewrite]"} or " url " in line:
            score = 1
    return score


# The old WiFi slug and duplicated Kelee entry follow the canonical content.
# Independently published editions keep their own MITM scope on update.
LEGACY_NAMES = {
    "WIFIwannengyuechi.sgmodule": "WiFiMasterKey.sgmodule",
    "Wacai_remove_ads.sgmodule": "WaCaiJiZhang_remove_ads.sgmodule",
}
LEGACY_VARIANTS = {
    "CaiXin.sgmodule": "CaixinMedia_remove_ads.sgmodule",
    "FeiKeChaGuan.sgmodule": "FlyerTea_remove_ads.sgmodule",
    "Fliggy.sgmodule": "TaobaoTravel_remove_ads.sgmodule",
    "VistaKanTianXia.sgmodule": "KanTianXia.sgmodule",
    "vgTime.sgmodule": "GameTime.sgmodule",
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
    return ""


def _groups(
    candidates: list[Candidate], excluded: list[dict],
) -> tuple[list[list[Candidate]], dict[int, str]]:
    groups: list[list[Candidate]] = []
    ambiguous = {}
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
            reason = f"ambiguous app identity for {item.url}: {sorted(names)}"
            ambiguous.update(dict.fromkeys(hits, reason))
            excluded.append({"url": item.url, "reason": reason})
            continue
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
    return groups, ambiguous


def select(candidates: list[Candidate]) -> tuple[list[Candidate], dict, list[dict], dict[str, str]]:
    """Choose a source for each app. The last result maps undecided modules to the reason."""
    selected = []
    decisions = {}
    excluded = []
    failures = {}
    legacy_names = {c.name for c in candidates if c.format == "loon"}
    groups, ambiguous = _groups(candidates, excluded)
    for index, group in enumerate(groups):
        # Published names are independent of which upstream implements a feature.
        published = [c for c in group if c.name not in LEGACY_NAMES and c.name not in LEGACY_VARIANTS]
        if not published:
            failures[group[0].name] = f"legacy subscription lacks its current edition: {group[0].name}"
            continue
        legacy = next((c for c in published if c.format == "loon"), None)
        ranked = sorted(published, key=lambda c: (-_coverage(c), c.url))
        name = (legacy or ranked[0]).name
        if not legacy and name in legacy_names:
            name = PurePosixPath(name).stem + "_remove_ads.sgmodule"
        if name in decisions or name in LEGACY_NAMES or name in LEGACY_VARIANTS:
            failures[name] = f"unrelated applications share filename: {name}"
            continue
        if index in ambiguous:
            failures[name] = ambiguous[index]
            continue

        review = review_for(name)
        reference = ranked[0]
        reason = "仅此来源提供该功能。"
        if review:
            matches = [c for c in group if PurePosixPath(c.url).name == review.file]
            if len(matches) != 1:
                failures[name] = f"missing or ambiguous reviewed file {review.file}"
                continue
            reference = matches[0]
            reason = review.reason
        elif name == DOUYIN_LITE:
            reason = "国内精简版仅按域名拦截，无需 HTTPS 解密。"
        elif reference.url == DOUYIN_URL:
            reason = "国内版同时处理广告域名与应用内接口，可选过滤推荐流。"
        elif len(group) > 1:
            reason = "新发现同类规则，尚未进行接口比对。"
        aliases = sorted(set().union(*(_aliases(c) for c in group)))
        # A handful of bundles contain rules for a different app. Only the
        # specific reviewed endpoints are used, without merging the identities.
        if review:
            for part in review.parts:
                if not any(PurePosixPath(c.url).name == part.file for c in group):
                    matches = [c for c in candidates if PurePosixPath(c.url).name == part.file]
                    if len(matches) != 1:
                        failures[name] = f"missing or ambiguous rule source {part.file}"
                        break
                    group = [*group, matches[0]]
            if name in failures:
                continue
        decisions[name] = {
            "upstream": reference.upstream,
            "format": reference.format,
            "adblock": reference.adblock,
            "app_aliases": aliases,
            "coverage": ("domains", "rewrites", "body-or-script")[_coverage(reference)],
            "source_sha256": hashlib.sha256(reference.text.encode()).hexdigest(),
            "reason": reason,
            "alternatives": [
                {"upstream": c.upstream, "url": c.url, "name": c.title} for c in sorted(group, key=lambda c: c.url) if c is not reference
            ],
        }
        selected.append(replace(reference, name=name))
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
    return selected, decisions, excluded, failures
