"""Source-specific compatibility fixes for scripts running in Surge."""

import re
from pathlib import Path, PurePosixPath

from fetch import KELEE_JS, PUBLISHED_SCRIPT_PREFIX

YOUTUBE_RESPONSE_URL = (
    "https://raw.githubusercontent.com/Maasea/sgmodule/master/"
    "Script/Youtube/youtube.response.js"
)
YOUTUBE_CONFIG_SCRIPT = Path("scripts/YouTube/playback_config.js")

# Keep these fixes at the published URLs used by already installed modules.
LOON_GUARDS = {
    KELEE_JS + "Qbb/my.js": b"if (!$loon || !$request || !$response || !$response.body)",
    KELEE_JS + "Qbb/homepage.js": b"if (!$loon || !$request || !$response || !$response.body)",
    KELEE_JS + "DjDuoDuo/DjDuoDuo_remove_ads.js": b'if (!$loon || !$response || typeof $response.body !== "string")',
    KELEE_JS + "ShoujiDesk/base_init.js": b"  if (!$loon) { return; }\n\n",
}
RESULT_FIXES = {
    KELEE_JS + "12306/12306_remove_ads.js": (
        b"if (list12306?.includes(headopt)) {\n    $done();",
        b"if (list12306?.includes(headopt)) {\n    $done({ abort: true });",
    ),
    "https://raw.githubusercontent.com/zirawell/R-Store/main/Res/Scripts/AntiAd/usmile.js": (
        b'$done({body: "", headers: "", status: "HTTP/1.1 204 No Content"});',
        b"$done({ status: 204 });",
    ),
}
NODE_JS = KELEE_JS + "Node_detection_tool/"
NETWORK_INFO = NODE_JS + "NetworkEntryAndExitQueries.js"
NODE_PANELS = {
    NETWORK_INFO,
    NODE_JS + "LocationDetection.js",
    NODE_JS + "NodeUnlockDetection.js",
}
TF_TASKS = {
    KELEE_JS + "TestFlight/AutoMonitorTF.js",
    KELEE_JS + "TestFlight/AutoJoinTF.js",
}
HUB = "https://raw.githubusercontent.com/Script-Hub-Org/Script-Hub/main/"
HUB_ARGUMENTS = {
    HUB + "rule-parser.js": ("Notify", "Parser_http_timeout"),
    HUB + "Rewrite-Parser.js": ("Notify", "Parser_http_timeout"),
    HUB + "script-converter.js": ("Parser_body_max", "Parser_http_timeout"),
}
WARP_JS = "https://raw.githubusercontent.com/VirgilClyne/Cloudflare/main/js/1.1.1.1."
WARP_SCRIPTS = {WARP_JS + "request.js", WARP_JS + "response.js"}
ADAPTERS = {
    KELEE_JS + "FollowRSS/FollowRSS_checkin.js": "loon-arguments",
    KELEE_JS + "IThome/IThome_remove_ads.js": "loon-arguments",
    **{url: "loon-panel" for url in NODE_PANELS},
    **{url: "testflight-targets" for url in TF_TASKS},
    **{url: "script-hub-arguments" for url in HUB_ARGUMENTS},
    **{url: "warp-private-export" for url in WARP_SCRIPTS},
    YOUTUBE_RESPONSE_URL: "youtube-playback-config",
}


def adapted_url(url: str) -> str:
    if url not in ADAPTERS:
        return url
    return PUBLISHED_SCRIPT_PREFIX + "adapted/" + PurePosixPath(url).name


# Keep Loon globals local to the upstream script, including its async callbacks.
_ARGUMENTS = """(function () {
  let options
  try {
    options = JSON.parse($argument)
  } catch {
    return $done({})
  }
  if (!options || typeof options !== "object") return $done({})
  ;(function ($argument) {
"""

_PANEL = r"""(function (client, done) {
  const policy = typeof $argument === "string" ? $argument.trim() : ""
  const $environment = { params: { node: policy || "主配置分流" } }
  function send(method, { node, timeout, ...request }, callback) {
    if (policy) request.policy = policy
    if (timeout) request.timeout = timeout / 1000
    client[method](request, callback)
  }
  const $httpClient = {
    get: (request, callback) => send("get", request, callback),
    post: (request, callback) => send("post", request, callback)
  }
  function $done({ title, htmlMessage }) {
    const content = htmlMessage.replace(/<\/?br\s*\/?>/gi, "\n")
      .replace(/<[^>]*>|-{5,}/g, "").replace(/\n+/g, "\n").trim()
    done({ title: title.trim(), content })
  }
"""


_HUB_OPTIONS = """function selfSurgeNumber(key) {
  const params = typeof $argument === "string" ? $argument.split("&") : []
  const entry = params.find(item => item.startsWith(key + "="))
  const value = entry && Number(entry.slice(key.length + 1))
  return Number.isFinite(value) && value > 0 ? value : $.getval(key)
}
"""

# Both scripts log account details. Keep the configuration available through
# the existing user-initiated draft, without showing its contents on screen.
_WARP = """(function (console, notifications) {
  const $notification = {
    post(title, subtitle, message, options) {
      if (options?.url?.startsWith("mailto:")) {
        message = "点此在邮件草稿中查看配置。内容含私钥和设备信息，请勿发送或分享。"
      }
      notifications.post(title, subtitle, message, options)
    }
  }
"""

# Disable initplayback in the filtered response, or in the original if nothing was filtered.
_YOUTUBE_CONFIG = """})((result) => {
  const body = disableInitPlayback((result && result.body) || $response.body, $request.url);
  $done(body ? { ...result, body } : result);
});
"""

# AutoJoin removes successful or expired invites. Keep this queue separate
# from a user's existing App_ID list, and share it with the monitor.
_TF_TARGETS = """const selfSurgeTargets = typeof $argument === "string"
  ? $argument.split("|").map(id => id.trim()).filter(Boolean).join(",")
  : ""
const selfSurgeQueue = "SelfSurge.TestFlight.queue"
function readAppIDs() {
  if (!selfSurgeTargets) return $.getdata("App_ID")
  const saved = $.getjson(selfSurgeQueue, {})
  return saved.targets === selfSurgeTargets ? saved.remaining : selfSurgeTargets
}
"""


def adapt_loon_script(url: str, source: str) -> str:
    license_name = ""
    if url in WARP_SCRIPTS:
        license_name = "MIT, Copyright (c) 2022 Virgil Clyne"
    elif url in HUB_ARGUMENTS:
        license_name = "GPL-3.0"
    elif url == YOUTUBE_RESPONSE_URL:
        license_name = "Apache-2.0"
    header = f"// SelfSurge adapted {url} for Surge. {license_name}".rstrip() + "\n"
    source = "\n".join(line.rstrip() for line in source.splitlines()) + "\n"
    if url in WARP_SCRIPTS:
        if url.endswith(".response.js"):
            source, count = re.subn(r"mailto:[^?`]*\?subject=", "mailto:?subject=", source)
            if count != 1 or source.count("mailto:") != 1:
                raise ValueError("review the WARP configuration export")
        return header + _WARP + source + "})({ log() {} }, $notification)\n"
    if url == YOUTUBE_RESPONSE_URL:
        root = Path(__file__).parent.parent
        library, entry, _ = (root / YOUTUBE_CONFIG_SCRIPT).read_text(encoding="utf-8").partition("// Entry point.")
        if not entry:
            raise ValueError("missing YouTube playback config entry point")
        return header + library + "(function ($done) {\n" + source + _YOUTUBE_CONFIG
    if url in HUB_ARGUMENTS:
        for key in HUB_ARGUMENTS[url]:
            if key == "Notify":
                # The rewrite and rule parsers already accept Notify in $argument.
                if "lodash_get(arg, 'Notify')" not in source:
                    raise ValueError(f"review Script Hub notifications: {url}")
                continue
            read = f"$.getval('{key}')"
            if source.count(read) != 1:
                raise ValueError(f"review Script Hub option {key}: {url}")
            source = source.replace(read, f"selfSurgeNumber('{key}')")
        return header + _HUB_OPTIONS + source
    if url in TF_TASKS:
        read = '$.getdata("App_ID")'
        write = '$.setdata(ids.toString(), "App_ID");'
        join = url.endswith("/AutoJoinTF.js")
        if source.count(read) != 1 + int(join) or source.count(write) != int(join):
            raise ValueError(f"review TestFlight app list handling: {url}")
        source = source.replace(read, "readAppIDs()")
        source = source.replace("ids.trim() !== appId", 'ids.split("#")[0].trim() !== appId')
        source = source.replace(
            write,
            'if (selfSurgeTargets) $.setjson({targets: selfSurgeTargets, remaining: ids.join(",")}, selfSurgeQueue);'
            '\n    else ' + write,
        )
        # The monitor runs every minute. An empty or completed queue is idle.
        start = '  if (TF_APP_ID == null || TF_APP_ID === "") {'
        if source.count(start) != 1:
            raise ValueError(f"review TestFlight empty list handling: {url}")
        before, block = source.split(start)
        empty, end, after = block.partition("\n  }")
        if not end or "$.done();" not in empty:
            raise ValueError(f"review TestFlight empty list handling: {url}")
        source = before + "  if (!TF_APP_ID) return $.done();" + after
        return header + _TF_TARGETS + source.replace("\n    $.done();", "\n    return $.done();")
    if ADAPTERS[url] == "loon-arguments":
        return header + _ARGUMENTS + source + "  })(options)\n})()\n"
    if url == NETWORK_INFO:
        # The upstream already renders a Surge panel. Only route exit probes,
        # keeping the domestic comparison request on the profile's own rules.
        start = "function getNodeOpt() {"
        if source.count(start) != 1:
            raise ValueError("network panel changed, review exit policy handling")
        guard = '  if (typeof $argument === "string" && $argument.trim()) return { policy: $argument.trim() }'
        return header + source.replace(start, start + "\n" + guard)
    return header + _PANEL + source + "})($httpClient, $done)\n"
