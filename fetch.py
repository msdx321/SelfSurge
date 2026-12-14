import os
import re
from urllib.error import HTTPError
from urllib.parse import parse_qs, quote, urlsplit
from urllib.request import Request, urlopen


LOON_USER_AGENT = "Loon/1022 CFNetwork/1498.700.2 Darwin/23.6.0"
PUBLISHED_PREFIX = "https://raw.githubusercontent.com/msdx321/SelfSurge/main/"
PUBLISHED_MODULE_PREFIX = PUBLISHED_PREFIX + "modules/"
PUBLISHED_RESOURCE_PREFIX = PUBLISHED_PREFIX + "resources/"
PUBLISHED_SCRIPT_PREFIX = PUBLISHED_PREFIX + "scripts/"
_RESOURCE_URL = re.compile(
    r"https://kelee\.one/Resource/[^\s\"'\\),]+"
)


def plugin_url(value: str) -> str:
    parsed = urlsplit(value)
    if parsed.scheme == "loon":
        plugins = parse_qs(parsed.query).get("plugin")
        if parsed.netloc != "import" or not plugins:
            raise ValueError("invalid Loon import URL")
        value = plugins[0]
        parsed = urlsplit(value)

    if parsed.scheme not in {"http", "https"}:
        raise ValueError("plugin URL must use HTTP or HTTPS")
    return value


def fetch_bytes(url: str, user_agent: str = LOON_USER_AGENT) -> bytes:
    request = Request(url, headers={"User-Agent": user_agent})
    token = os.environ.get("GITHUB_TOKEN")
    parsed = urlsplit(url)
    if token and parsed.scheme == "https" and parsed.netloc == "api.github.com":
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    error = None
    for _ in range(3):
        try:
            with urlopen(request, timeout=30) as response:
                return response.read()
        except HTTPError as caught:
            if caught.code < 500:
                raise
            error = caught
        except OSError as caught:
            error = caught
    raise error or OSError(f"failed to fetch {url}")


def fetch_text(url: str) -> str:
    return fetch_bytes(url).decode("utf-8-sig")


def fetch_lpx(url: str) -> str:
    source = fetch_text(plugin_url(url))
    if not any(line.startswith("#!name=") for line in source.splitlines()):
        raise ValueError("response is not an LPX plugin")
    return source


def resource_urls(source: str) -> set[str]:
    return set(_RESOURCE_URL.findall(source))


def published_resource_url(url: str) -> str:
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.netloc != "kelee.one"
        or not parsed.path.startswith("/Resource/")
    ):
        return url

    relative = parsed.path.removeprefix("/Resource/")
    if relative.startswith("JavaScript/"):
        return PUBLISHED_SCRIPT_PREFIX + quote(
            relative.removeprefix("JavaScript/"), safe="/"
        )
    return PUBLISHED_RESOURCE_PREFIX + quote(relative, safe="/")
