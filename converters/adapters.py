"""Small, source-specific bridges for scripts that expect the Loon runtime."""

from pathlib import PurePosixPath

from fetch import PUBLISHED_SCRIPT_PREFIX

KELEE_JS = "https://kelee.one/Resource/JavaScript/"
NODE_JS = KELEE_JS + "Node_detection_tool/"
NETWORK_INFO = NODE_JS + "NetworkEntryAndExitQueries.js"
NODE_PANELS = {
    NETWORK_INFO,
    NODE_JS + "LocationDetection.js",
    NODE_JS + "NodeUnlockDetection.js",
}
ADAPTERS = {
    KELEE_JS + "FollowRSS/FollowRSS_checkin.js": "loon-arguments",
    KELEE_JS + "IThome/IThome_remove_ads.js": "loon-arguments",
    **{url: "loon-panel" for url in NODE_PANELS},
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


def adapt_loon_script(url: str, source: str) -> str:
    header = f"// SelfSurge adapted {url} for Surge. CC BY-NC-SA 4.0\n"
    source = "\n".join(line.rstrip() for line in source.splitlines()) + "\n"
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
