"""Mirror external dependencies and record both original and adapted checksums."""

import concurrent.futures
import hashlib
import re
from pathlib import Path, PurePosixPath
from urllib.error import HTTPError
from urllib.parse import quote, urlsplit

from converters.adapters import ADAPTERS, LOON_GUARDS, RESULT_FIXES, adapt_loon_script, adapted_url
from converters.quantumult import adapt_script
from converters.scripts import REPLACE_BODY, native_body_rule
from fetch import PUBLISHED_PREFIX, fetch_bytes, resource_urls
from upstreams import Candidate, DOUYIN_ROOT


YOUTUBE_MODULE_NAME = "YouTube_remove_ads.sgmodule"
WARP_LICENSE = "https://raw.githubusercontent.com/Auraflare/1.1.1.1/main/LICENSE"
YOUTUBE_MODULE_URL = (
    "https://raw.githubusercontent.com/Maasea/sgmodule/master/"
    "YouTube.Enhance.sgmodule"
)
YOUTUBE_REFERENCE_URL = (
    "https://raw.githubusercontent.com/ddgksf2013/Rewrite/master/"
    "AdBlock/YoutubeAds.conf"
)
YOUTUBE_LICENSE_URL = (
    "https://raw.githubusercontent.com/Maasea/sgmodule/master/LICENSE"
)
YOUTUBE_RESPONSE_URL = (
    "https://raw.githubusercontent.com/Maasea/sgmodule/master/"
    "Script/Youtube/youtube.response.js"
)
YOUTUBE_RESOURCE_PATHS = {
    YOUTUBE_RESPONSE_URL: Path(
        "scripts/YouTube/YouTube_remove_ads/YouTube_remove_ads_response.js"
    ),
    YOUTUBE_LICENSE_URL: Path("resources/licenses/Maasea-sgmodule-LICENSE"),
}


def resource_path(url: str) -> Path:
    parsed = urlsplit(url)
    prefix = "/Resource/"
    if parsed.scheme != "https" or parsed.netloc != "kelee.one":
        raise ValueError(f"resource is not hosted by kelee.one: {url}")
    relative = PurePosixPath(parsed.path.removeprefix(prefix))
    if not parsed.path.startswith(prefix) or ".." in relative.parts:
        raise ValueError(f"invalid resource path: {url}")
    if relative.parts[0] == "JavaScript":
        return Path("scripts", *relative.parts[1:])
    return Path("resources", *relative.parts)


def _download_resource(url: str) -> tuple[str, bytes | None]:
    try:
        return url, fetch_bytes(url)
    except HTTPError as error:
        if error.code == 404:
            return url, None
        raise


def preload(candidates: list[Candidate]) -> dict[str, bytes | None]:
    """Loon script arguments depend on how the upstream script reads them."""
    urls = set()
    for candidate in candidates:
        if candidate.format != "loon" or candidate.name == YOUTUBE_MODULE_NAME:
            continue
        for line in candidate.text.splitlines():
            if REPLACE_BODY in line and native_body_rule(line.strip(), {}):
                continue
            urls.update(resource_urls(line))
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
        return dict(executor.map(_download_resource, sorted(urls)))


def mirror(
    modules: dict[str, str], resources: dict[str, bytes | None]
) -> tuple[dict[Path, bytes], dict, list[str]]:
    files = {}
    unavailable = {url for url, content in resources.items() if content is None}
    # Mirror dependencies across all sources. Existing Kelee/YouTube paths stay
    # stable, while other resources use their URL hash to avoid name collisions.
    paths = {url: resource_path(url) for url in resources if url not in unavailable}
    paths.update(YOUTUBE_RESOURCE_PATHS)
    license_url = "https://raw.githubusercontent.com/fmz200/wool_scripts/main/LICENSE"
    paths[license_url] = Path("resources/licenses/fmz200-wool_scripts-LICENSE")
    paths[DOUYIN_ROOT + "LICENSE"] = Path("resources/licenses/douyin-lite-LICENSE")
    paths[WARP_LICENSE] = Path("resources/licenses/Auraflare-1.1.1.1-LICENSE")
    dependency_pattern = r'(?:script-path\s*=\s*|data=")(https://[^",\s]+)'
    originals = {adapted_url(url): url for url in ADAPTERS}
    for module in modules.values():
        active = "\n".join(
            line for line in module.splitlines()
            if not line.lstrip().startswith("#") or line.startswith("#!REQUIREMENT ")
        )
        for url in re.findall(dependency_pattern, active):
            url = originals.get(url, url)
            if url.startswith(PUBLISHED_PREFIX) or url in paths or url in unavailable:
                continue
            suffix = PurePosixPath(urlsplit(url).path).suffix
            directory = "scripts/upstream" if suffix == ".js" else "resources/upstream"
            paths[url] = Path(directory, hashlib.sha256(url.encode()).hexdigest()[:16] + (suffix or ".txt"))
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
        resources.update(executor.map(_download_resource, sorted(set(paths) - set(resources))))
    unavailable.update(url for url, content in resources.items() if content is None)
    if missing := unavailable.intersection(ADAPTERS.keys() | LOON_GUARDS.keys() | RESULT_FIXES.keys() | {WARP_LICENSE}):
        raise ValueError(f"cannot generate adapted scripts: {sorted(missing)}")
    mirrored_sources = {}
    for url, relative in paths.items():
        content = resources[url]
        if content is None:
            continue
        files[relative] = content
        mirrored_sources[relative.as_posix()] = {"url": url, "sha256": hashlib.sha256(content).hexdigest()}
        if url in LOON_GUARDS:
            guard = LOON_GUARDS[url]
            if content.count(guard) != 1 or content.count(b"$loon") != 1:
                raise ValueError(f"review Loon environment check: {url}")
            replacement = guard.replace(b"!$loon || ", b"") if b"||" in guard else b""
            adapted = b"// SelfSurge: removed the Loon environment check for Surge.\n" + content.replace(guard, replacement)
            path = relative.as_posix()
            transformation = "remove-loon-guard"
        elif url in RESULT_FIXES:
            before, after = RESULT_FIXES[url]
            if content.count(before) != 1:
                raise ValueError(f"review Surge script result: {url}")
            adapted = b"// SelfSurge: adapted $done for Surge.\n" + content.replace(before, after)
            path = relative.as_posix()
            transformation = "surge-done"
        elif url in ADAPTERS:
            path = adapted_url(url).removeprefix(PUBLISHED_PREFIX)
            adapted = adapt_loon_script(url, content.decode("utf-8-sig")).encode()
            transformation = ADAPTERS[url]
        else:
            continue
        files[Path(path)] = adapted
        mirrored_sources[path] = {
            "url": url, "sha256": hashlib.sha256(adapted).hexdigest(),
            "upstream_sha256": hashlib.sha256(content).hexdigest(),
            "transformation": transformation,
        }

    for name, module in modules.items():
        action = ""
        lines = []
        for line in module.splitlines():
            if line.startswith("# QX action: "):
                action = line.removeprefix("# QX action: ")
            elif action and "script-path=" in line:
                url = re.search(dependency_pattern, line).group(1)
                binary = "binary-body-mode=true" in line
                if binary and url in unavailable:
                    raise ValueError(f"cannot adapt binary response script: {url}")
                if url not in unavailable:
                    key = hashlib.sha256((url + action).encode()).hexdigest()[:16]
                    adapted = Path("scripts/adapted", key + ".js")
                    content = adapt_script(resources[url].decode("utf-8-sig"), action, binary=binary).encode()
                    files[adapted] = content
                    mirrored_sources[adapted.as_posix()] = {
                        "url": url, "sha256": hashlib.sha256(content).hexdigest(),
                        "upstream_sha256": hashlib.sha256(resources[url]).hexdigest(),
                        "transformation": "quantumult-body-bytes" if binary else "quantumult-done:" + action,
                    }
                    line = line.replace(url, PUBLISHED_PREFIX + adapted.as_posix())
                action = ""
            lines.append(line)
        module = "\n".join(lines) + "\n"
        for url in set(re.findall(dependency_pattern, module)):
            if url in paths and url not in unavailable:
                module = module.replace(url, PUBLISHED_PREFIX + quote(paths[url].as_posix(), safe="/"))
        modules[name] = module
    return files, mirrored_sources, sorted(unavailable)
