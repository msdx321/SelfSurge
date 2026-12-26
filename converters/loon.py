import re
from dataclasses import dataclass, replace

from fetch import kelee_links, published_resource_url, resource_urls
from .rewrites import _convert_rewrite
from .scripts import _convert_script, native_body_rule
from .syntax import _split_parameters


DESCRIPTIONS = {
    "1.1.1.1.lpx": "生成适用于 Surge 的 WARP 配置。点击通知可在无收件人的邮件草稿中查看，内容含私钥和设备信息，请勿发送或分享。",
    "Auto_Join_TF.lpx": "监控 TestFlight 邀请。自动加入和令牌捕获默认关闭，模块不会自动添加 HTTPS 解密域名。",
    "Bilibili_remove_ads.lpx": (
        "过滤信息流和评论广告，精简动态页与分享链接。上游建议使用 iOS 15 或更高版本，并要求开启 HTTP/2 解密。"
        "空降助手默认关闭，开启后依赖第三方标记，可能不准确。"
    ),
    "Block_HTTPDNS.lpx": "拦截常见 HTTPDNS 服务，让应用回到系统或 Surge 配置的 DNS 解析。",
    "BlockAdvertisers.lpx": "按域名和接口拦截常见广告平台。可配合单独的应用模块使用，注意与已有分流规则的顺序。",
    "Fileball_mount.lpx": "为 Fileball 提供阿里云盘、夸克网盘和 PikPak 挂载支持。设置方法见上游说明。",
    "FollowRSS_checkin.lpx": "Follow 每日签到。在模块参数中填写登录信息，可调整签到时间。",
    "IThome_remove_ads.lpx": "过滤 IT 之家信息流和文末广告。可在模块参数中选择是否移除置顶文章和轮播图。",
    "QuickSearch.lpx": "将 Safari 默认搜索引擎设为 DuckDuckGo 后，用快捷词和空格切换搜索引擎。",
    "SeasunJX3_remove_ads.lpx": "过滤热门活动推送，让更新和登录相关域名返回真实 IP。",
    "Spotify_remove_ads.lpx": "过滤播放广告，恢复歌手和专辑列表。修改模块参数后需重新登录。",
    "Sub-Store.lpx": "管理订阅，默认每天 23:55 同步，可在模块参数中修改时间。",
    "Tencent_Video_remove_ads.lpx": "过滤腾讯视频广告。上游已停止维护，客户端版本高于 8.9.40 时可能失效。",
    "Prevent_DNS_Leaks.lpx": "为 DNS 检测网站指定策略。请在模块参数中填写策略或策略组名称，留空不改变分流。",
    "WPS_checkin.lpx": "WPS 每日签到。按上游说明配置，捕获 Cookie 后可关闭捕获开关。默认不兑换会员。",
    "Script-Hub.lpx": "在 script.hub 转换重写规则、分流规则和脚本。可选择 Surge 模块格式。",
    "Node_detection_tool.lpx": "在 Surge 面板查询入口、出口、地理位置和流媒体可用性。可用 proxyPolicy 指定检测策略。",
    "NodeLinkCheck.lpx": "在 Surge 面板查看当前代理链路，入口信息需要 Sub-Store 提供节点数据。",
    "WARP_Node_Query.lpx": "在 Surge 面板查看 WARP 连接、账户和流量信息。",
}


@dataclass(frozen=True)
class Argument:
    name: str
    kind: str
    values: list[str]
    label: str
    description: str

    def help_text(self) -> str:
        hint = (self.label or self.description).rstrip("。")
        if self.kind == "select":
            hint += "（" + " / ".join(self.values) + "）"
        return f"{self.name} {hint}".strip()

    def note(self) -> str:
        details = ["默认 " + (self.values[0] or "留空")]
        if self.kind in {"select", "switch"}:
            details.append("可选 " + " | ".join(self.values))
        details.extend(text for text in (self.label, self.description) if text)
        return f"# Surge 参数 {self.name}：" + "，".join(dict.fromkeys(details))


# These legacy headers configure persistent values in Loon. In Surge the
# corresponding scripts receive per-module overrides, with blank as fallback.
LEGACY_SETTINGS = {
    "#!input=App_ID": Argument(
        "App_ID", "input", [""], "TestFlight 邀请码，多个用 | 分隔，留空沿用已保存的列表，没有邀请码时暂停查询", "",
    ),
    "#!select=ScriptHub通知,开启通知,关闭通知,跟随链接": Argument(
        "Notify", "input", [""], "转换通知可填开启通知、关闭通知或跟随链接，留空沿用原设置", "",
    ),
    "#!input=Parser_body_max": Argument(
        "Parser_body_max", "input", [""], "模拟响应大小上限（KiB），留空沿用原设置，缺省为 600", "",
    ),
    "#!input=Parser_http_timeout": Argument(
        "Parser_http_timeout", "input", [""], "下载超时秒数，留空沿用原设置，缺省为 20", "",
    ),
}


def _arguments(source: str) -> dict[str, Argument]:
    section = None
    arguments = {}

    for line in source.splitlines():
        stripped = line.strip()
        if section is None and stripped in LEGACY_SETTINGS:
            option = LEGACY_SETTINGS[stripped]
            arguments[option.name] = option
            continue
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
        if not surge_key or any(arg.name == surge_key for arg in arguments.values()):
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

        arguments[key] = Argument(surge_key, kind, values, tag, description)
    return arguments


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
        if line == "ad-sdk-config.youdao.com":
            return f"DOMAIN, {line}, REJECT-DROP"
        return f"# Invalid upstream Loon rule: {line}"

    body, policy, options, comment = match.groups()
    options = options or ""
    comment = comment or ""
    if policy == "DIRECT":
        return f"{body}, DIRECT{options}{comment}"
    if policy in {"REJECT", "REJECT-DROP"}:
        return f"{body}, REJECT-DROP{options}{comment}"
    if policy == "PROXY":
        # An empty selection must fall through to the profile, never force DIRECT.
        return (
            """#!REQUIREMENT "'{{{proxyPolicy}}}' != ''" """
            + body + ", {{{proxyPolicy}}}" + options + comment
        )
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
    source = kelee_links(source)
    if script_sources is None:
        script_sources = {}
    options = _arguments(source)
    if source_url and source_url.endswith("/Auto_Join_TF.lpx"):
        # Loon uses Quartz's unspecified weekday. The equivalent minute
        # schedules need neither a seconds field nor '?' in Surge.
        schedules = {"0 0/2 * * * ?": "*/2 * * * *", "0 * * * * ?": "* * * * *"}
        for key in ("TaskCron", "TaskMonitor"):
            if key in options and (schedule := schedules.get(options[key].values[0])):
                options[key] = replace(options[key], values=[schedule])
    # The LPX declares DAY=1 but never forwards it. Reusing that saved value
    # would start spending points on update. Redemption needs a fresh opt-in.
    if source_url and source_url.endswith("/WPS_checkin.lpx") and "DAY" in options:
        options["DAY"] = Argument(
            "redeemDays", "input", [""], "可选兑换天数，留空只签到", "",
        )
    arguments = {key: arg.name for key, arg in options.items()}
    argument_kinds = {key: arg.kind for key, arg in options.items()}
    metadata = []
    metadata_notes = []
    general = []
    rules = []
    seen_rules = set()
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
            if stripped in LEGACY_SETTINGS:
                continue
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
                rule = _convert_rule(stripped, rewrites, arguments)
                if rule not in seen_rules:
                    rules.append(rule)
                    seen_rules.add(rule)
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
                    if body := native_body_rule(stripped, arguments):
                        rewrites["[Body Rewrite]"].append(body)
                        continue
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

    # Surge uses the first matching rule. Put explicit ad hosts before the
    # broader DIRECT suffix in Soul, preserving other rules' original order.
    if source_url and source_url.endswith("/Soul_remove_ads.lpx"):
        direct = "DOMAIN-SUFFIX, soulapp.cn, DIRECT"
        if direct in rules:
            rules.remove(direct)
            rules.append(direct)
    if any("#!REQUIREMENT " in line for line in rules + scripts):
        metadata.append("#!requirement=CORE_VERSION>=22")
    elif (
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
    if any("{{{proxyPolicy}}}" in line for line in rules + scripts):
        if "proxyPolicy" in arguments.values():
            raise ValueError("proxyPolicy is reserved for Loon PROXY rules")
        options["proxyPolicy"] = Argument(
            "proxyPolicy", "policy", [""], "留空沿用主配置分流，也可填写已有策略或策略组名称", "",
        )
        description = re.sub(r"[，。]使用前请在本插件的详情页面为\[PROXY\]项分配代理策略。", "。", description)
    if source_url:
        description = "#!desc=" + DESCRIPTIONS.get(
            source_url.rsplit("/", 1)[-1], description.removeprefix("#!desc=")
        )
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
    if options:
        output.extend(
            [
                "#!arguments=" + ",".join(f"{arg.name}:{arg.values[0]}" for arg in options.values()),
                "#!arguments-desc=" + "。".join(arg.help_text() for arg in options.values()) + "。",
            ]
        )

    notes = []
    if source_url:
        notes.extend(
            [
                f"# Source: {source_url}",
                "# Adapted from Loon LPX to Surge module by SelfSurge.",
            ]
        )
    notes.extend(metadata_notes)
    notes.extend(arg.note() for arg in options.values())
    while notes and not notes[0]:
        notes.pop(0)
    while notes and not notes[-1]:
        notes.pop()
    if notes:
        output.extend(["", *notes])

    while output and not output[-1]:
        output.pop()
    # Repeated matches are redundant in these first-match sections.
    for heading in ("[Map Local]", "[URL Rewrite]"):
        rewrites[heading] = list(dict.fromkeys(rewrites[heading]))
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


def douyin_module(source: str, source_url: str, *, lite: bool) -> str:
    """Derive both subscriptions from the same qiuyue0 plugin."""
    _, rules = source.split("[Rule]", 1)
    rules, actions = rules.split("[Rewrite]", 1)
    if not any(line.startswith("DOMAIN") for line in rules.splitlines()):
        raise ValueError("missing Douyin domain rules")
    if lite:
        title = "抖音去广告 Lite（国内版）"
        description = "按域名拦截穿山甲、巨量引擎和部分埋点，无需 HTTPS 解密。与国内版二选一。"
    else:
        title = "抖音去广告（国内版）"
        description = "拦截广告域名与广告接口，需启用 HTTPS 解密。可选过滤推荐流中的直播、拍同款、部分广告和小游戏。"
    plugin = [
        f"#!name={title}", f"#!desc={description}", "#!tag=去广告",
        "#!author=qiuyue0, Minis", "#!homepage=https://github.com/qiuyue0/loon-plugins",
        "#!openUrl=https://apps.apple.com/cn/app/id1142110895",
        "", f"# Source: {source_url}",
        "# Douyin Lite Plus rules by Minis (MIT). See resources/licenses/douyin-lite-LICENSE.",
        "[Rule]", rules,
    ]
    if not lite:
        # Keep the existing amemv.com ad endpoint covered. Only opt in to
        # changing feed headers and filtering non-ad cards together.
        actions, _ = actions.split("[MITM]", 1)
        actions = actions.replace("https://ghproxy.net/https://raw.githubusercontent.com/",
                                  "https://raw.githubusercontent.com/")
        plugin.extend([
            "[Argument]", "filterFeed = switch, false, true, tag=过滤推荐流中的直播、拍同款、部分广告和小游戏",
            "[Rewrite]", actions, "[MitM]",
            "hostname = aweme.snssdk.com, api*-normal-*.amemv.com, zlink.ugsdk.cn",
        ])
    module = convert_lpx("\n".join(plugin))
    if lite:
        return module
    if "[Header Rewrite]" not in module or "[Script]" not in module or "[Map Local]" not in module:
        raise ValueError("unexpected Douyin feed or ad rules")
    module = module.replace("#!requirement=CORE_VERSION>=20", "#!requirement=CORE_VERSION>=22")
    condition = """#!REQUIREMENT "'{{{filterFeed}}}' == 'true'" """
    return re.sub(r"(?m)^(?=http-request |.+ = type=http-response,)", condition, module)
