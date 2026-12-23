import json
import re
from urllib.parse import urlsplit

from fetch import PUBLISHED_PREFIX, PUBLISHED_SCRIPT_PREFIX, fetch_bytes
from .adapters import ADAPTERS, HUB_ARGUMENTS, KELEE_JS, NODE_PANELS, TF_TASKS, WARP_SCRIPTS, adapted_url
from .syntax import (
    _ArgumentSet, _Variable, _conditional_parts, _split_parameters, _v2_actions, _v2_value,
)


# Match published paths after mirroring so all three source formats use the
# same policy. A script can handle both small settings and large feeds.
JSC_HEADERS = {
    "12306/12306_remove_ads.js",
    "VVebo/VVebo_repair.js",
    "upstream/ef523f718bdc0ef5.js",  # AirChina
    "upstream/39b651a656f6ea84.js",  # XiaoRongJia
    "adapted/2994373cf1434f33.js",  # StartUpAds Umetrip
}
JSC_JSON_ENDPOINTS = {
    "AliYunDrive/AliYunDrive_remove_ads.js": "/v1/users/onboard_list",
    "AutoHome/AutoHome_remove_ads.js": "/news/homenavigation",
    "BabyTree/BabyTree_remove_ads.js": r"/bafconfigcenter_intf/config/get\?",
    "DubbingShow/DubbingShow_remove_ads.js": "/Api/Film/GetConfigValue",
    "KuaiKanComic/KuaiKanComic_remove_ads.js": (r"/discovery_v\d/tab_list_v\d", r"/comicVideo/v\d/configs"),
    "PICC_Insurance/PICC_Insurance_remove_ads.js": "/mpageconfig/myPageConfigList/v3",
    "RiskBird/RiskBird_remove_ads.js": "/personRecommend",
    "TV_Assistant/TV_Assistant_remove_ads.js": r"/app_tab_red_dot\?user-tag=1$",
    "MKZ/MKZ_remove_ads.js": "/app/config/",
    "mobileClouds/mobileClouds_remove_ads.js": ("/getPushContent", "/adv-filter/"),
    "ColorfulClouds/ColorfulClouds_remove_ads.js": r"/v1/activity\?",
    "upstream/0430e3242fcfc32b.js": ("/homepage/liabilityline", "/me-tab2/config"),  # 51CreditCardManager
    "upstream/a0a5a0cbf755b495.js": r"/api\?functionId=delivery_show",  # JingXi
    "upstream/03e37ba50a09e20b.js": r"/init/ad\.json",  # vgTime
    "WexinMiniPrograms/kff/kff.js": "/homePage-Config",
    "WexinMiniPrograms/ems/ems.js": "/pageInfoByChannel",
    "WexinMiniPrograms/xiaotucc/xiaotucc.js": "/index/getActivity)",
    "WexinMiniPrograms/FamilyMart/FamilyMart.js": "/banner/list",
    "WexinMiniPrograms/lawson/lawson.js": "/v1/home",
    "WexinMiniPrograms/chayanyuese/chayanyuese_remove_ads.js": r"/queryByCodes\?codes=INDEX_TOP_BANNER",
    "WexinMiniPrograms/coco/coco.js": "/home/info",
    "WexinMiniPrograms/qingju/qingju.js": r"/gateway\?api=hm\.fa\.homeConfig",
    "WexinMiniPrograms/alittle-tea/alittle-tea.js": r"/open\?method=catering\.set\.ad",
    "WexinMiniPrograms/M_Stand/M_Stand.js": "/index/info",
    "WexinMiniPrograms/T3/T3.js": "|leftmenu|getHomeInfoGlobal)",
    "WexinMiniPrograms/ming/ming.js": "(ump|touch|external/front)",
    "NeteaseNews/NeteaseNews_remove_ads.js": (r"nex\.163\.com/q", "/search/hot-word"),
    "HUPU/HUPU_remove_ads.js": ("/mang/preview/banners", "/bplapi/user/v1/more"),
    "PuPuMall/PuPuMall_remove_ads.js": (
        "/banner/v7", "/banner/search_component_banner", "/search/hot_keywords/v3",
    ),
    "Uki/Uki_remove_ads.js": ("/lover/productList", "/party/config$", "/post/fetchSearchRecommend$"),
}


# Match both the endpoint and the mirrored script contents. If either changes,
# keep the upstream script until its behavior has been reviewed again.
EMPTY_JSON_SHA256 = "cf70bf7fd17359e2a7731dfb0b8fc089ff0c086e2f706ab783d04f264c7ed971"
HUIFU_SHA256 = "5a97f31585d436c36413301a16b4862f62481923caf63f44b1e39eb3b7d1b11f"
NATIVE_RESPONSES = {
    r"^https?://api\.369cx\.cn/v\d/Splash/GetSplashAd": (EMPTY_JSON_SHA256, None),
    r"^https?://apiproxy\.zuche\.com/resource/cardes/toufang/marketing": (EMPTY_JSON_SHA256, None),
    r"^https?://.*cupid\.iqiyi\.com/mixer\?": (
        "bb9cbb92a6a03c445b3d8131ebca42cfc87c416db0dcd0efd894d6bd5f09afd6",
        "del(.adSlots)",
    ),
    r"^https://mcsp\.cloudpnr\.com/api/miniapp/popular/T_MINIAPP$": (HUIFU_SHA256, "del(.data)"),
    r"^https://saas-ad\.cloudpnr\.com/huifuad-base-api/api/tactics/ad": (
        HUIFU_SHA256, 'if (.data | type) == "array" then .data |= .[3:] else . end',
    ),
    r"^https?://api\.ulife\.group/market/homeIconDetail/list/v7": (
        "7a85dc4dabb4c048a2c9231c17580df96d94c478479a54e3be33346c64e7d6ec",
        'if (.data.topFunctionalArea | type) == "array" then .data.topFunctionalArea |= .[:5] else . end',
    ),
    r"^https?://social\.blued\.cn/users/.+/more/ios\?v=2": (
        "5b39cca2a3debe6a73083f7781b6b0eb47d91755f597169db34109db3813a172",
        'if (.data[0] | type) == "object" then .data[0] += '
        '{banner:{},service:[],healthy:{},healthy_banner:[],emotions:[]} else . end',
    ),
    r"^https?://yunbusiness\.ccb\.com/basic_service/txCtrl\?txcode=A3341AB04": (
        "83919805ebaa8955c2622f093d80f2866ce0fd28b69dfb1caea5d3292e21bff5",
        'if .data.ICON_SKIN_INFO | IN(null,false,0,"") then . else del(.data.ICON_SKIN_INFO) end',
    ),
}


def native_responses(module: str, resources: dict) -> str:
    if "[Script]" not in module:
        return module
    lines = module.splitlines()
    start = lines.index("[Script]")
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("[")), len(lines))
    scripts = []
    additions = {}
    for line in lines[start + 1:end]:
        match = re.fullmatch(
            r'(#!REQUIREMENT "[^"]*" )?[\w-]+ = type=http-response, pattern=([^,]+), '
            r'script-path=([^,]+), requires-body=true, (?:max-size=-1, )?timeout=60', line,
        )
        if not match or not (target := NATIVE_RESPONSES.get(match[2].replace(r"\/", "/"))):
            scripts.append(line)
            continue
        condition, pattern, url = match.groups()
        digest, expression = target
        if resources.get(url.removeprefix(PUBLISHED_PREFIX), {}).get("sha256") != digest:
            scripts.append(line)
            continue
        if expression is None:
            section = "[Map Local]"
            rule = pattern + ' data-type=text data="{}" header="Content-Type:application/json" status-code=200'
        else:
            section = "[Body Rewrite]"
            rule = f"http-response-jq {pattern} '. as $original | try ({expression}) catch $original'"
        rules = additions.setdefault(section, [])
        if scripts and scripts[-1] == "# QX action: script-response-body":
            scripts.pop()
        if scripts and scripts[-1].startswith("# "):
            rules.append(scripts.pop())
        rules.append((condition or "") + rule)
    if not additions:
        return module
    lines[start:end] = ["[Script]", *scripts] if any(scripts) else []
    for section, rules in additions.items():
        if section in lines:
            index = lines.index(section) + 1
            lines[index:index] = rules
        else:
            lines[start:start] = [section, *rules, ""]
    if not any(line.startswith("#!requirement=") for line in lines):
        lines.insert(lines.index(""), "#!requirement=CORE_VERSION>=20")
    return "\n".join(lines) + "\n"


def select_script_engines(module: str) -> str:
    if "script-path=" not in module:
        return module
    lines = module.splitlines()
    for index, line in enumerate(lines):
        if "script-path=" not in line:
            continue
        rule = re.sub(r'^#!REQUIREMENT "[^"]*" ', "", line.strip())
        if rule.startswith(("#", ";", "//")):
            continue
        url = rule.partition("script-path=")[2].split(",", 1)[0]
        path = url.removeprefix(PUBLISHED_SCRIPT_PREFIX)
        if path not in JSC_HEADERS and path not in JSC_JSON_ENDPOINTS:
            continue
        options = dict(field.split("=", 1) for field in _split_parameters(rule.partition("=")[2]))
        if "engine" in options or "binary-body-mode" in options or "max-size" in options:
            continue
        if path in JSC_HEADERS:
            if options.get("type") not in {"http-request", "http-response"} or "requires-body" in options:
                continue
        else:
            if options.get("type") != "http-response" or options.get("requires-body") != "true":
                continue
            pattern = options["pattern"].strip('"').replace(r"\/", "/")
            if not pattern.endswith(JSC_JSON_ENDPOINTS[path]):
                continue
        separator = ", " if ", script-path=" in rule else ","
        lines[index] = line + separator + "engine=jsc"
    return "\n".join(lines) + "\n"


def _replace_placeholders(value: str, arguments: dict[str, str]) -> str:
    for loon_name, surge_name in arguments.items():
        value = value.replace(
            "{" + loon_name + "}", "{{{" + surge_name + "}}}"
        )
    return value


def _script_argument_style(
    url: str, script_sources: dict[str, bytes | None]
) -> str:
    try:
        if url not in script_sources:
            script_sources[url] = fetch_bytes(url)
        content = script_sources[url]
        if content is None:
            raise ValueError(f"cannot inspect script arguments: unavailable script {url}")
        script = content.decode("utf-8-sig")
    except (OSError, UnicodeError) as error:
        raise ValueError(f"cannot inspect script arguments for {url}: {error}") from error
    if re.search(r"JSON\.parse\(\s*\$argument\s*\)", script):
        return "json"
    if re.search(
        r"\$argument(?:\?\.)?(?:\.split|\[['\"]split['\"]\])"
        r"\(\s*['\"]&['\"]",
        script,
    ):
        return "query"
    return "object"


def _v2_script(
    line: str, arguments: dict[str, str]
) -> tuple[str, str | None, str | None, dict[str, str]] | None:
    """Parse a Loon v2 script entry into the legacy parameter form."""
    pattern = cron = None
    conditional = _conditional_parts(line)
    if conditional:
        direction, pattern, _, action = conditional
        script_type = f"http-{direction}"
    else:
        match = re.fullmatch(
            r"(cron|generic|network-changed)\s+(?:(.+?)\s+)?then\s+(.+)", line
        )
        if not match:
            return None
        script_type, trigger, action = match.groups()
        if (script_type == "cron") != (trigger is not None):
            raise ValueError(f"invalid {script_type} trigger: {line}")
        if trigger:
            value, end = _v2_value(trigger, 0)
            if end != len(trigger):
                raise ValueError(f"invalid cron expression: {trigger}")
            if isinstance(value, _Variable):
                if value.name not in arguments:
                    raise ValueError(f"undefined cron argument: {value.name}")
                cron = "{" + value.name + "}"
            elif isinstance(value, str):
                cron = value
            else:
                raise ValueError(f"invalid cron expression: {trigger}")

    actions, options = _v2_actions(action)
    if len(actions) != 1 or actions[0][0] != "script":
        raise ValueError(f"expected a single script action: {action}")
    values = actions[0][1]
    if not 1 <= len(values) <= 2 or not isinstance(values[0], str) or not values[0]:
        raise ValueError(f"invalid script arguments: {values}")
    parameters = {"script-path": values[0]}
    if len(values) == 2:
        argument = values[1]
        if isinstance(argument, _ArgumentSet):
            if undefined := set(argument.names) - set(arguments):
                raise ValueError(f"undefined script arguments: {sorted(undefined)}")
            parameters["argument"] = (
                "[" + ",".join("{" + name + "}" for name in argument.names) + "]"
            )
        elif isinstance(argument, str):
            parameters["argument"] = '"' + argument.replace('"', r'\"') + '"'
        else:
            raise ValueError(f"invalid script argument: {argument}")

    for key, value in options.items():
        if key == "enable":
            if isinstance(value, _Variable):
                parameters["enable"] = "{" + value.name + "}"
            elif value is not True:
                raise ValueError(f"unsupported script enable value: {value}")
        elif key in {"tag", "img_url"} and isinstance(value, str):
            parameters[key.replace("_", "-")] = value
        elif key == "timeout" and type(value) in {int, float} and value > 0:
            parameters[key] = str(value)
        elif key in {"requires_body", "binary_body_mode", "debug"} and isinstance(
            value, bool
        ):
            parameters[key.replace("_", "-")] = json.dumps(value)
        else:
            raise ValueError(f"unsupported script option: {key}={value!r}")
    return script_type, pattern, cron, parameters


def _legacy_script(
    line: str,
) -> tuple[str, str | None, str | None, dict[str, str]]:
    script_type, separator, remainder = line.partition(" ")
    if not separator or script_type not in {
        "http-request",
        "http-response",
        "cron",
        "generic",
        "network-changed",
    }:
        raise ValueError(f"unsupported script rule: {line}")

    pattern = None
    cron = None
    if script_type in {"http-request", "http-response"}:
        pattern, separator, raw_parameters = remainder.partition(" ")
    elif script_type == "cron":
        cron, separator, raw_parameters = remainder.partition(" script-path=")
        raw_parameters = "script-path=" + raw_parameters
    else:
        separator = " "
        raw_parameters = remainder
    if not separator:
        raise ValueError(f"invalid script rule: {line}")

    parameters = {}
    for parameter in _split_parameters(raw_parameters):
        if not parameter:
            continue
        key, found, value = parameter.partition("=")
        if not found:
            raise ValueError(f"invalid script parameter: {parameter}")
        parameters[key.strip()] = value.strip()

    return script_type, pattern, cron, parameters


REPLACE_BODY = KELEE_JS + "CommonScript/replace-body.js"


def native_body_rule(line: str, arguments: dict[str, str]) -> str | None:
    """Inline the single regex substitution supported by Body Rewrite."""
    if REPLACE_BODY not in line:
        return None
    entry = _v2_script(line, arguments)
    if not entry:
        return None
    direction, pattern, _, options = entry
    value = options.get("argument", "").strip('"')
    if (
        options["script-path"] != REPLACE_BODY
        or direction not in {"http-request", "http-response"}
        or not pattern or "enable" in options or value.count("->") != 1
    ):
        return None
    regex, replacement = value.split("->")
    if not regex or regex.startswith("/") or not replacement or re.search(r"\s", value):
        return None
    return f"{direction} {pattern} {regex} {replacement}"


def _convert_script(
    line: str,
    arguments: dict[str, str],
    argument_kinds: dict[str, str],
    used_names: dict[str, int],
    script_sources: dict[str, bytes | None],
) -> tuple[list[str], str, str | None]:
    v2 = _v2_script(line, arguments)
    if v2:
        script_type, pattern, cron, parameters = v2
    else:
        script_type, pattern, cron, parameters = _legacy_script(line)

    script_path = parameters.get("script-path")
    if not script_path:
        raise ValueError(f"script-path is required: {line}")
    name = parameters.get("tag") or urlsplit(script_path).path.rsplit("/", 1)[-1]
    name = name.removesuffix(".js")
    used_names[name] = used_names.get(name, 0) + 1
    if used_names[name] > 1:
        name = f"{name} {used_names[name]}"

    options = (
        ["type=event", "event-name=network-changed"]
        if script_type == "network-changed" else [f"type={script_type}"]
    )
    if pattern:
        pattern = f'"{pattern}"' if "," in pattern else pattern
        options.append(f"pattern={pattern}")
    if cron:
        cron = _replace_placeholders(cron.strip('"'), arguments)
        options.append(f'cronexp="{cron}"')
    options.append(f"script-path={adapted_url(script_path)}")
    if script_path in WARP_SCRIPTS:
        # The scripts depend on the Web APIs URL and atob.
        options.append("engine=webview")
    for key in ("requires-body", "binary-body-mode", "timeout", "debug"):
        if key in parameters:
            options.append(f"{key}={parameters[key]}")

    notes = []
    argument = parameters.get("argument")
    named_arguments = None
    if argument and argument.startswith("[") and argument.endswith("]"):
        items = _split_parameters(argument[1:-1])
        matches = [re.fullmatch(r"\{([^{}]+)\}", item) for item in items]
        if matches and all(matches):
            names = [match.group(1) for match in matches if match]
            if all(name in arguments for name in names):
                named_arguments = names
    prefix = ""
    if enable := parameters.get("enable"):
        key = enable.strip("{}")
        if key not in arguments or argument_kinds[key] != "switch":
            raise ValueError(f"invalid enable switch: {key}")
        switch = "{{{" + arguments[key] + "}}}"
        prefix = f"""#!REQUIREMENT "'{switch}' == 'true'" """
    if named_arguments is not None:
        if (
            script_path == KELEE_JS + "WPS/WPS_checkin.js" and script_type == "cron"
            and arguments.get("DAY") == "redeemDays" and "DAY" not in named_arguments
        ):
            named_arguments.append("DAY")
        style = _script_argument_style(script_path, script_sources)
        if style == "query":
            argument = "&".join(
                f"{loon_name}=" + "{{{" + arguments[loon_name] + "}}}"
                for loon_name in named_arguments
            )
        else:
            fields = []
            for loon_name in named_arguments:
                surge_name = arguments[loon_name]
                value = "{{{" + surge_name + "}}}"
                if argument_kinds[loon_name] != "switch":
                    value = f'"{value}"'
                fields.append(
                    f'{json.dumps(loon_name, ensure_ascii=False)}:{value}'
                )
            argument = "{" + ",".join(fields) + "}"
            argument = '"' + argument.replace('"', r'\"') + '"'
            if style == "object" and script_path not in ADAPTERS:
                notes.append(
                    "# Surge $argument 为字符串；上游脚本需先执行 "
                    "JSON.parse($argument) 再读取同名字段。"
                )
    elif script_path in TF_TASKS and "App_ID" in arguments:
        argument = "{{{App_ID}}}"
    elif script_path in HUB_ARGUMENTS:
        argument = "&".join(
            key + "={{{" + key + "}}}" for key in HUB_ARGUMENTS[script_path] if key in arguments
        )
    elif script_path in NODE_PANELS:
        argument = "{{{proxyPolicy}}}"
    elif argument:
        argument = _replace_placeholders(argument, arguments)
    if argument:
        if not (argument.startswith('"') and argument.endswith('"')):
            argument = f'"{argument}"'
        options.append(f"argument={argument}")
    panel = None
    if script_type == "generic":
        panel_options = [
            f'title="{name}"',
            'content="点击刷新"',
            f"script-name={name}",
        ]
        if icon := parameters.get("img-url"):
            panel_options.extend([f"icon={icon}", "icon-color=#5d84f8"])
        panel = f"{name} = " + ",".join(panel_options)
    return notes, f"{prefix}{name} = " + ",".join(options), panel
