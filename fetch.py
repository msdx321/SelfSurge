import hashlib
import os
import re
import shutil
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, quote, urlsplit
from urllib.request import Request, urlopen


LOON_USER_AGENT = "Loon/1022 CFNetwork/1498.700.2 Darwin/23.6.0"
PUBLISHED_PREFIX = "https://raw.githubusercontent.com/msdx321/SelfSurge/main/"
PUBLISHED_MODULE_PREFIX = PUBLISHED_PREFIX + "modules/"
PUBLISHED_SCRIPT_PREFIX = PUBLISHED_PREFIX + "scripts/"
KELEE_INTERNAL = "http://10.0.0.5:3100/isous/ProxyResource/"
KELEE_JS = "https://hub.kelee.one/js/"
KELEE_JQ = "https://hub.kelee.one/jq/"
_RESOURCE_URL = re.compile(
    r"https://(?:hub\.kelee\.one/(?:js|jq)|kelee\.one/Resource)/[^\s\"'\\),]+"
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


MAX_STALE_AGE = 14 * 24 * 60 * 60
MAX_STALE_URLS = 10
# Errors caused by one upstream file. They hold back the modules that use it.
UPSTREAM_ERRORS = (OSError, ValueError, LookupError)
# URLs that failed and were read from the previous run's responses.
stale_urls: list[str] = []


def _download(url: str, user_agent: str) -> bytes:
    request = Request(url, headers={"User-Agent": user_agent})
    token = os.environ.get("GITHUB_TOKEN")
    parsed = urlsplit(url)
    if token and parsed.scheme == "https" and parsed.netloc == "api.github.com":
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    error = None
    for delay in (0, 2, 8):
        time.sleep(delay)
        try:
            with urlopen(request, timeout=30) as response:
                content = response.read()
                # The hub serves its HTML homepage with status 200 for missing files.
                if parsed.netloc == "hub.kelee.one" and content[:100].lstrip().lower().startswith((b"<!doctype html", b"<html")):
                    raise HTTPError(url, 404, "Not Found (hub homepage)", response.headers, None)
                return content
        except HTTPError as caught:
            caught.add_note(f"Failed to fetch {url}")
            caught.url = url
            if caught.code < 500 and caught.code != 429:
                raise
            error = caught
        except OSError as caught:
            caught.url = url
            error = caught
    raise error or OSError(f"failed to fetch {url}")


def _use_previous(url: str, cached: Path, error: OSError) -> bool:
    previous = os.environ.get("SELFSURGE_FETCH_FALLBACK")
    if not previous:
        return False
    source = Path(previous, cached.name)
    if not source.is_file() or time.time() - source.stat().st_mtime > MAX_STALE_AGE:
        return False
    stale_urls.append(url)
    if len(stale_urls) > MAX_STALE_URLS:
        raise RuntimeError(f"more than {MAX_STALE_URLS} upstream URLs failed") from error
    # Keep the original fetch time so the age limit spans consecutive failures.
    shutil.copy2(source, cached)
    print(f"::warning title=Stale upstream::{url} failed ({error}), using the previous response", flush=True)
    return True


def fetch_bytes(url: str, user_agent: str = LOON_USER_AGENT) -> bytes:
    # CI sets this so the live checks read the same responses as the generator.
    cache = os.environ.get("SELFSURGE_FETCH_CACHE")
    if not cache:
        return _download(url, user_agent)
    cached = Path(cache, hashlib.sha256(f"{user_agent}\n{url}".encode()).hexdigest())
    failed = cached.with_suffix(".failed")
    if cached.is_file():
        return cached.read_bytes()
    if failed.is_file():
        raise HTTPError(url, int(failed.read_text()), "cached failure", None, None)
    cached.parent.mkdir(parents=True, exist_ok=True)
    try:
        content = _download(url, user_agent)
    except OSError as error:
        if _use_previous(url, cached, error):
            return cached.read_bytes()
        # The live checks must see the same failure even if the server recovers.
        failed.write_text(str(error.code if isinstance(error, HTTPError) else 0))
        raise
    cached.write_bytes(content)
    return content


def failure_reason(error: Exception) -> str:
    if isinstance(error, OSError) and (url := getattr(error, "url", None)):
        return f"cannot download {url}"
    return " ".join(f"{'' if isinstance(error, ValueError) else type(error).__name__ + ': '}{error}".split())


def fetch_text(url: str) -> str:
    return fetch_bytes(url).decode("utf-8-sig")


def fetch_lpx(url: str) -> str:
    source = fetch_text(plugin_url(url))
    if not re.search(r"^#!name\s*=", source, re.MULTILINE):
        raise ValueError("response is not an LPX plugin")
    return source


def kelee_links(source: str) -> str:
    # The hub embeds its private Git host in metadata, mock JSON and scripts.
    # Rewrite before encoding mock responses or publishing mirrored scripts.
    raw = KELEE_INTERNAL + "raw/branch/main/Resource/"
    source = source.replace(
        KELEE_INTERNAL + "src/branch/main/", "https://github.com/luestr/ProxyResource/blob/main/"
    ).replace(raw + "Zip/DREAME/", PUBLISHED_PREFIX + "resources/Zip/DREAME/")
    for prefix in (raw + "JavaScript/", raw + "Script/", "https://kelee.one/Resource/JavaScript/"):
        source = source.replace(prefix, KELEE_JS)
    if KELEE_INTERNAL in source:
        raise ValueError("unmapped internal Kelee URL")
    return source


def resource_urls(source: str) -> set[str]:
    return set(_RESOURCE_URL.findall(source))


def resource_path(url: str) -> Path:
    # Keep paths used by installed modules when the hub moves a resource.
    for prefix, root in (
        (KELEE_JS, "scripts"),
        (KELEE_JQ, "resources/JQLang"),
        ("https://kelee.one/Resource/JavaScript/", "scripts"),
        ("https://kelee.one/Resource/", "resources"),
    ):
        if url.startswith(prefix):
            relative = Path(urlsplit(url).path.removeprefix(urlsplit(prefix).path))
            if not relative.parts or relative.is_absolute() or ".." in relative.parts:
                raise ValueError(f"invalid resource path: {url}")
            return Path(root) / relative
    raise ValueError(f"unknown Kelee resource: {url}")


def published_resource_url(url: str) -> str:
    return PUBLISHED_PREFIX + quote(resource_path(url).as_posix(), safe="/")
