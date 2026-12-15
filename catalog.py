"""Presentation metadata shared by the Surge modules and static web catalog."""

import re
from collections import Counter
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from fetch import PUBLISHED_MODULE_PREFIX, PUBLISHED_PREFIX
from startupads import STARTUP_MODULE_NAME


def metadata(module: str) -> dict[str, str]:
    metadata = {}
    for line in module.splitlines():
        if not re.match(r"^#![\w-]+=", line):
            continue
        key, separator, value = line[2:].partition("=")
        if separator:
            metadata[key] = value
    return metadata


def module_warnings(module: str) -> list[str]:
    messages = {
        "# Invalid upstream Loon rule:":
            "部分上游规则无效，已跳过，具体规则见模块注释。",
        "# Unsupported Loon policy":
            "部分上游策略不受支持，相关规则已跳过，详情见模块注释。",
        "# Surge $argument 为字符串":
            "上游脚本可能需要修改后才能读取参数，请先查看模块注释。",
    }
    lines = [re.sub(r'^#!REQUIREMENT "[^"]*" ', "", line) for line in module.splitlines()]
    warnings = [
        message for prefix, message in messages.items()
        if any(line.startswith(prefix) for line in lines)
    ]
    if any("kelee.one/Resource/JavaScript/EasyBike/mobileconfig-gateway.js" in line for line in lines):
        return ["哈啰上游脚本当前无法下载。暂缓安装，已安装的用户可保留订阅等待恢复。"]
    if any(
        re.search(r'(?:script-path\s*=\s*|data=")https://', line)
        and not re.search(r'(?:script-path\s*=\s*|data=")' + re.escape(PUBLISHED_PREFIX), line)
        for line in lines
        if line.strip() and not line.lstrip().startswith("#")
    ):
        warnings.append("部分资源无法镜像，仍使用上游链接，可能无法加载。")
    return warnings


DESCRIPTIONS = {
    "Umetrip_remove_ads.sgmodule": "过滤开屏广告、运营弹窗、首页推广和会员营销。",
    "Weibo_remove_ads.sgmodule": "过滤开屏和信息流广告，首页只保留「关注」和「推荐」。",
    "Weixin_Official_Accounts_remove_ads.sgmodule": "过滤文章广告、商品推广和相关阅读中的搜索词。",
    "EasyBike_remove_ads.sgmodule": "过滤哈啰应用内的广告。上游脚本不可用时请暂缓安装。",
    "OraySunlogin_remove_ads.sgmodule": "过滤向日葵开屏广告和设备页推广。",
    "GameTime.sgmodule": "清除开屏广告字段，关闭文章页广告。",
    "NetEaseYanxuan.sgmodule": "过滤网易严选的开屏素材和活动弹窗。",
    "ChinaUnicomAds.sgmodule": "过滤欢迎页和首页广告，精简搜索推荐和个人页，保留钱包与积分。",
    "BingSimplify.sgmodule": "精简 Bing 首页，移除资讯流和天气组件。",
    "FakeiOSAds.sgmodule": "过滤部分影视应用的启动广告、公告和推荐。",
    "QQMusic_remove_ads.sgmodule": "拦截 QQ 音乐广告服务，过滤开屏和播放页广告。",
    "Taobao_remove_ads.sgmodule": "过滤开屏和本地生活广告，保留购物与搜索功能。",
}


def prepare_module(name: str, module: str, decision: dict, icons: dict) -> str:
    if name == "Umetrip_remove_ads.sgmodule":
        module = re.sub(r"^#!name=.*", "#!name=航旅纵横去广告", module)
    if name == "OraySunlogin_remove_ads.sgmodule":
        module = re.sub(r"^#!name=.*", "#!name=向日葵去广告", module)
    if name in DESCRIPTIONS:
        module = re.sub(r"(?m)^#!desc=.*$", "#!desc=" + DESCRIPTIONS[name], module)
    # Keep each legacy subscription pinned to its own address on refresh.
    module = re.sub(r"(?m)^#!raw-url=.*$", "#!raw-url=" + PUBLISHED_MODULE_PREFIX + name, module)
    if "alias_of" in decision and "#!raw-url=" not in module:
        module = module.replace("\n\n", "\n#!raw-url=" + PUBLISHED_MODULE_PREFIX + name + "\n\n", 1)
    if name in icons and metadata(module).get("icon", "") in {
        "", "https://raw.githubusercontent.com/fmz200/wool_scripts/main/icons/gif/naisi-01.gif",
    }:
        entry = icons[name]
        module = re.sub(r"(?m)^#!icon=.*\n", "", module)
        header, separator, body = module.partition("\n\n")
        module = header + "\n#!icon=" + entry["icon"] + separator + body
        decision["icon_source"] = entry["source"]
    return module


def catalog_entry(
    name: str, module: str, source: str, decision: dict, exclusions: int | None,
) -> dict:
    fields = metadata(module)
    counts = Counter()
    section = ""
    for line in module.splitlines():
        line = re.sub(r'^#!REQUIREMENT "[^"]*" ', "", line.strip())
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1]
        elif section and line and not line.startswith(("#", "//", ";")):
            counts[section] += 1
    icon = fields.get("icon", "")
    item = {
        "category": fields.get("category", ""),
        "date": fields.get("date", ""),
        "description": fields.get("desc", ""),
        "file": name,
        "icon": icon if urlsplit(icon).scheme == "https" else "",
        "name": fields.get("name", PurePosixPath(name).stem),
        "url": PUBLISHED_MODULE_PREFIX + name,
        "upstream": decision["upstream"],
        "kind": "general" if name == STARTUP_MODULE_NAME else "individual",
        "warnings": module_warnings(module),
        "source": source,
        "sections": dict(counts),
    }
    if decision["alternatives"]:
        item["alternatives"] = decision["alternatives"]
        item["reason"] = decision["reason"]
    if fields.get("system") == "ios":
        item["system"] = "iOS"
    if "App Store用户请勿使用" in item["description"]:
        item["notice"] = "不适用于 App Store 版"
    elif "上游已停止维护" in item["description"]:
        item["notice"] = "上游已停止维护"
    elif name == "VVebo_repair.sgmodule":
        item["notice"] = "与微博去广告冲突"
    elif name == "Prevent_DNS_Leaks.sgmodule":
        item["notice"] = "需填写策略名"
    for url in (fields.get("homepage", ""), fields.get("openUrl", "")):
        if url.startswith(("https://github.com/luestr/ProxyResource/blob/main/Resource/Markdown/",
                           "https://getupnote.com/share/notes/")):
            item["guide"] = url
            break
    if parts := decision.get("parts"):
        item["feature"] = decision["feature"]
        item["parts"] = parts
    if "arguments" in fields:
        item["arguments"] = fields["arguments"]
        item["help"] = fields.get("arguments-desc", "")
    if "requirement" in fields:
        item["requirement"] = fields["requirement"]
    if exclusions:
        item["general_exclusion_key"] = PurePosixPath(name).stem
        item["general_exclusion_rules"] = exclusions
    return item
