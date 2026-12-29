"""Mirror external dependencies and record both original and adapted checksums."""

import concurrent.futures
import hashlib
import re
from pathlib import Path, PurePosixPath
from urllib.error import HTTPError
from urllib.parse import quote, urlsplit

from converters.adapters import (
    ADAPTERS, LOON_GUARDS, RESULT_FIXES, YOUTUBE_RESPONSE_URL, adapt_loon_script, adapted_url,
)
from converters.quantumult import adapt_script
from converters.scripts import REPLACE_BODY, native_body_rule
from fetch import (
    KELEE_INTERNAL, KELEE_JS, PUBLISHED_PREFIX, UPSTREAM_ERRORS, failure_reason, fetch_bytes, kelee_links,
    published_resource_url, resource_path, resource_urls,
)
from upstreams import Candidate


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
YOUTUBE_RESOURCE_PATHS = {
    YOUTUBE_RESPONSE_URL: Path(
        "scripts/YouTube/YouTube_remove_ads/YouTube_remove_ads_response.js"
    ),
    YOUTUBE_LICENSE_URL: Path("resources/licenses/Maasea-sgmodule-LICENSE"),
}


def _download_resources(urls: set[str], broken: dict[str, str]) -> dict[str, bytes | None]:
    """Missing files map to None. Other failures are added to broken."""
    def download(url: str) -> bytes | None | OSError:
        try:
            return fetch_bytes(url)
        except OSError as error:
            return None if isinstance(error, HTTPError) and error.code == 404 else error

    resources = {}
    ordered = sorted(urls)
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
        for url, content in zip(ordered, executor.map(download, ordered)):
            if isinstance(content, OSError):
                broken[url] = failure_reason(content)
            else:
                resources[url] = content
    return resources


def preload(candidates: list[Candidate], broken: dict[str, str]) -> dict[str, bytes | None]:
    """Loon script arguments depend on how the upstream script reads them."""
    urls = set()
    for candidate in candidates:
        if candidate.format != "loon" or candidate.name == YOUTUBE_MODULE_NAME:
            continue
        try:
            for line in kelee_links(candidate.text).splitlines():
                if REPLACE_BODY in line and native_body_rule(line.strip(), {}):
                    continue
                urls.update(resource_urls(line))
        except ValueError:
            continue  # The conversion fails in the same way and reports it.
    return _download_resources(urls, broken)


def _adapt_resource(url: str, relative: Path, content: bytes) -> tuple[str, bytes, str] | None:
    """Return the published path, content and transformation of an adapted resource."""
    if url.startswith(KELEE_JS) and KELEE_INTERNAL.encode() in content:
        return relative.as_posix(), kelee_links(content.decode("utf-8-sig")).encode(), "kelee-resource-links"
    if url in LOON_GUARDS:
        guard = LOON_GUARDS[url]
        if content.count(guard) != 1 or content.count(b"$loon") != 1:
            raise ValueError(f"review Loon environment check: {url}")
        replacement = guard.replace(b"!$loon || ", b"") if b"||" in guard else b""
        adapted = b"// SelfSurge: removed the Loon environment check for Surge.\n" + content.replace(guard, replacement)
        return relative.as_posix(), adapted, "remove-loon-guard"
    if url in RESULT_FIXES:
        before, after = RESULT_FIXES[url]
        if content.count(before) != 1:
            raise ValueError(f"review Surge script result: {url}")
        adapted = b"// SelfSurge: adapted $done for Surge.\n" + content.replace(before, after)
        return relative.as_posix(), adapted, "surge-done"
    if url in ADAPTERS:
        adapted = adapt_loon_script(url, content.decode("utf-8-sig")).encode()
        return adapted_url(url).removeprefix(PUBLISHED_PREFIX), adapted, ADAPTERS[url]
    return None


def mirror(
    modules: dict[str, str], resources: dict[str, bytes | None], broken: dict[str, str],
) -> tuple[dict[Path, bytes], dict, list[str], dict[str, str]]:
    """Point modules at mirrored files. The last result maps failed modules to the reason."""
    files = {}
    failures = {}
    unavailable = {url for url, content in resources.items() if content is None}
    # Mirror dependencies across all sources. Existing Kelee/YouTube paths stay
    # stable, while other resources use their URL hash to avoid name collisions.
    paths = {url: resource_path(url) for url in resources if url not in unavailable}
    if YOUTUBE_MODULE_NAME in modules:
        paths.update(YOUTUBE_RESOURCE_PATHS)
    license_url = "https://raw.githubusercontent.com/fmz200/wool_scripts/main/LICENSE"
    paths[license_url] = Path("resources/licenses/fmz200-wool_scripts-LICENSE")
    paths[WARP_LICENSE] = Path("resources/licenses/Auraflare-1.1.1.1-LICENSE")
    dependency_pattern = r'(?:script-path\s*=\s*|data=")(https://[^",\s]+)'
    originals = {adapted_url(url): url for url in ADAPTERS}
    # The Loon converter already points Kelee resources at their published copies.
    originals.update((published_resource_url(url), url) for url in sorted(resources.keys() | broken.keys())
                     if resource_urls(url) == {url})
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
    resources.update(_download_resources(set(paths) - resources.keys() - broken.keys(), broken))
    unavailable.update(url for url, content in resources.items() if content is None)
    for url in unavailable.intersection(ADAPTERS.keys() | LOON_GUARDS.keys() | RESULT_FIXES.keys()):
        broken[url] = f"cannot adapt a missing script: {url}"
    mirrored_sources = {}
    for url, relative in paths.items():
        content = resources.get(url)
        if content is None or url in broken:
            continue
        try:
            adaptation = _adapt_resource(url, relative, content)
        except UPSTREAM_ERRORS as error:
            broken[url] = failure_reason(error)
            continue
        files[relative] = content
        mirrored_sources[relative.as_posix()] = {"url": url, "sha256": hashlib.sha256(content).hexdigest()}
        if not adaptation:
            continue
        path, adapted, transformation = adaptation
        files[Path(path)] = adapted
        mirrored_sources[path] = {
            "url": url, "sha256": hashlib.sha256(adapted).hexdigest(),
            "upstream_sha256": hashlib.sha256(content).hexdigest(),
            "transformation": transformation,
        }

    def link(module: str) -> str:
        dependencies = {originals.get(url, url) for url in re.findall(dependency_pattern, module)}
        if failed := sorted(dependencies & broken.keys()):
            raise ValueError(broken[failed[0]])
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
        return module

    for name, module in modules.items():
        try:
            modules[name] = link(module)
        except ValueError as error:
            failures[name] = failure_reason(error)
    return files, mirrored_sources, sorted(unavailable), failures
