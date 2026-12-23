"""Assemble reviewed features after conversion, before mirroring and exclusions."""

import hashlib
import re
from fnmatch import fnmatchcase
from pathlib import PurePosixPath

from curation import Part, Route, review_for
from fetch import fetch_bytes
from upstreams import Candidate


def _key(pattern: str) -> str:
    plain = pattern.replace(r"\/", "/").replace(r"\.", ".")
    return re.sub(r"^(?:\(\?i\))?\^?https?\??://", "", plain)


def _evidence(source: Candidate) -> tuple[set[str], dict[str, set[str]]]:
    """Index complete active pattern/action pairs. Never use a substring of a URL."""
    domains = set()
    handlers = {}
    section = ""
    for raw in source.text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", "//", ";")):
            continue
        if line.startswith("["):
            section = line
            continue
        if section == "[Rule]":
            match = re.fullmatch(r"DOMAIN(?:-SUFFIX)?,\s*([^,]+),\s*REJECT(?:-DROP)?", line)
            if match:
                domains.add(match[1])
            continue

        if source.format == "quantumult":
            pattern, _, operation = line.partition(" url ")
            action, _, value = operation.partition(" ")
            if action == "jsonjq-response-body":
                action = value.strip("'")
            elif action == "script-response-body":
                action = value
            else:
                action = {"reject-dict": "json", "reject-200": "empty", "reject": "reject"}.get(action)
        elif section == "[Map Local]" and "status-code=200" in line:
            pattern = line.split()[0]
            action = None
            if 'data="{}"' in line:
                action = "json"
            elif 'data=" "' in line:
                action = "space"
            elif "data-type=tiny-gif" in line:
                action = "gif"
        elif section == "[Body Rewrite]" and line.startswith("http-response-jq "):
            _, pattern, value = line.split(maxsplit=2)
            action = value.strip("'")
        elif section == "[URL Rewrite]" and line.endswith(" - reject"):
            pattern, action = line.split()[0], "reject"
        elif section == "[Script]" and "type=http-response," in line:
            match = re.search(r"pattern=([^,]+),\s*script-path=(https://[^,\s]+)", line)
            if not match:
                continue
            pattern, action = match.groups()
        elif section == "[Rewrite]" and (match := re.fullmatch(
            r"request if \$\{url\} ~= /(.+)/i then reject_dict\(200\)", line
        )):
            pattern, action = match[1], "json"
        else:
            continue
        if action:
            handlers.setdefault(_key(pattern), set()).add(action)
    return domains, handlers


# Only take the reviewed field logic, never execute a second upstream script.
SCRIPT_FIELDS = {
    "weibo_ads.js": ("comments/mix_comments", "adType", "container_detail_mix", "commentAdType"),
    "vgtime.js": ("data.ad", "null"),
    "keep.js": ("people/my", "floatingInfo"),
    "caiyun_json.js": ("config/cypage", "popups"),
}


def _confirm(part: Part, source: Candidate) -> dict[str, str]:
    domains, handlers = _evidence(source)
    if missing := set(part.domains) - domains:
        raise ValueError(f"{source.url} no longer rejects {sorted(missing)}")
    scripts = {}
    for route in part.routes:
        signature = route.match or _key(route.host + route.path)
        actions = handlers.get(signature, set())
        expected = route.evidence or route.action
        if expected in SCRIPT_FIELDS:
            urls = [url for url in actions if url.startswith("https://raw.githubusercontent.com/")
                    and PurePosixPath(url).name == expected]
            if len(urls) != 1:
                raise ValueError(f"{source.url} changed the handler for {signature}")
            url = urls[0]
            if url not in scripts:
                data = fetch_bytes(url)
                if not all(field in data.decode("utf-8-sig") for field in SCRIPT_FIELDS[expected]):
                    raise ValueError(f"review changed fields in {url}")
                scripts[url] = hashlib.sha256(data).hexdigest()
        elif expected not in actions:
            raise ValueError(f"{source.url} changed its handling of {signature}")
    return scripts


def _emit(route: Route) -> tuple[str, str]:
    pattern = ("^https?://" if route.include_http else "^https://") + re.escape(route.host) + route.path
    if r"\?" in route.path and not route.path.endswith(r"\?"):
        pattern += r"(?:&|$)"
    elif not route.path.endswith(("/", r"\?", "$")):
        pattern += r"(?:[/?]|$)"
    if route.action == "reject":
        return "[URL Rewrite]", f"{pattern} _ reject"
    if route.action == "gif":
        return "[Map Local]", f"{pattern} data-type=tiny-gif status-code=200"
    responses = {"json": "{}", "empty": "", "space": " "}
    if route.action in responses:
        data = responses[route.action]
        header = ' header="Content-Type:application/json"' if route.action == "json" else ""
        return "[Map Local]", f'{pattern} data-type=text data="{data}"{header} status-code=200'
    # A malformed or changed response must not turn into an empty document.
    return "[Body Rewrite]", f"http-response-jq {pattern} '. as $original | try ({route.action}) catch $original'"


def _handlers(lines: list[str]) -> dict[int, str]:
    section = ""
    result = {}
    for index, raw in enumerate(lines):
        line = re.sub(r'^#!REQUIREMENT "[^"]*" ', "", raw.strip())
        if not line or line.startswith(("#", ";", "//")):
            continue
        if line.startswith("["):
            section = line
        elif section in ("[Map Local]", "[URL Rewrite]"):
            result[index] = line.split()[0]
        elif section == "[Body Rewrite]":
            result[index] = line.split()[1]
        elif section == "[Script]" and (match := re.search(r'pattern="?(.+?)"?,\s*[\w-]+=', line)):
            result[index] = match[1]
    return result


def trim_mitm(name: str, module: str) -> str:
    """Keep the original scope whenever a URL's host cannot be isolated safely."""
    prefix = "hostname = %APPEND% "
    lines = module.splitlines()
    if len(lines) < 2 or lines[-2] != "[MITM]" or not lines[-1].startswith(prefix):
        return module
    if "[Header Rewrite]" in lines or lines.count("[MITM]") != 1:
        return module
    handlers = _handlers(lines)
    if not handlers:
        return module
    for i, line in enumerate(lines):
        if line.startswith(("# ", "//", ";")):
            continue
        if "URL-REGEX," in line and not (line.startswith('URL-REGEX, "^http:') and "|" not in line):
            return module
        if re.search(r"\btype\s*=\s*http-", line) and i not in handlers:
            return module

    patterns = []
    for pattern in handlers.values():
        pattern = pattern.strip('"').removeprefix("(?i)").replace(r"\/", "/")
        if pattern.count("://") != 1 or "|" in re.sub(r"\([^()]*\)", "", pattern):
            return module
        if pattern.startswith(("^http://", "^http?://")):
            continue
        match = re.match(r"^\^https\??://([^/:]+)(?::\d+)?(?:/|$)", pattern)
        if not match:
            return module
        # Accept only simple labels and alternatives. A prefix match also
        # preserves rules whose URL pattern ends before the first path slash.
        host = match[1]
        labels = re.sub(r"\([\w-]+(?:\|[\w-]+(?:\\w\+)?)+\)", "label", host)
        if not re.fullmatch(r"(?:[\w.-]|\\[.dw]|\.\+\??)+", labels):
            return module
        patterns.append(re.compile(host, re.I))

    hosts = [h.strip() for h in lines[-1].removeprefix(prefix).split(",") if h.strip()]
    kept = [
        h for h in hosts
        if not re.fullmatch(r"[a-zA-Z0-9][\w.-]*\.[a-zA-Z]+", h) or any(p.match(h) for p in patterns)
    ]
    # The scanner upstream lists the browser's two hosts instead of its own.
    if name == "QuarkScanking_remove_ads.sgmodule" and hosts == ["open-cms-api.quark.cn", "stars.shuqireader.com"]:
        scanner = ["scan-order.quark.cn", "open-cms-api.uc.cn"]
        if kept or not all(any(p.fullmatch(h) for p in patterns) for h in scanner):
            raise ValueError("review Quark scanner MITM hosts")
        kept = scanner
    if kept == hosts:
        return module
    if kept:
        lines[-1] = prefix + ", ".join(kept)
    else:
        lines = lines[:-2]
    return "\n".join(lines).rstrip() + "\n"


UNRELATED_HOSTS = {
    "NeteaseNews_remove_ads.sgmodule": {
        "interface.music.163.com", "interface3?.music.163.com", "client.mail.163.com", "support.you.163.com",
    },
    "JDFinance.sgmodule": {"appconf.mail.163.com", "support.you.163.com"},
}


def _isolate(name: str, lines: list[str]) -> None:
    """Limit app bundles to the intended service and leave account data alone."""
    other = UNRELATED_HOSTS.get(name, set())
    for index, pattern in _handlers(lines).items():
        host, _, path = _key(pattern).partition("/")
        if host in other:
            lines[index] = ""
        if name == "ChinaUnicomAds.sgmodule" and path in {
            r"clientMyPage/v\d/api/myWallet", r"clientMyPage/v\d/api/myPoints",
        }:
            lines[index] = ""
            if lines[index - 1].startswith("# "):
                lines[index - 1] = ""
        if name == "QQMusic_remove_ads.sgmodule" and host not in {"us.l.qq.com", "y.gtimg.cn", "music.y.qq.com"}:
            # The generic regex and IP variants also match other apps' requests.
            lines[index] = ""
    if name == "QQMusic_remove_ads.sgmodule":
        for index, line in enumerate(lines):
            if line.startswith(("DOMAIN,", "DOMAIN-SUFFIX,", "IP-CIDR,")):
                host = line.split(",")[1].strip()
                if not host.endswith((".tencentmusic.com", ".music.qq.com", ".y.qq.com")):
                    lines[index] = ""
    if not other:
        return
    for index, line in enumerate(lines):
        if line.startswith("hostname = %APPEND% "):
            hosts = line.removeprefix("hostname = %APPEND% ").split(", ")
            lines[index] = "hostname = %APPEND% " + ", ".join(h for h in hosts if h not in other)


def _merge(lines: list[str], part: Part, source: Candidate) -> dict:
    scripts = _confirm(part, source)
    handlers = _handlers(lines)
    for old in part.replaces:
        indices = [i for i, pattern in handlers.items() if _key(pattern) == old]
        if len(indices) != 1:
            raise ValueError(f"expected one handler to replace for {old}")
        index = indices[0]
        del handlers[index]
        lines[index] = ""
    if part.replaces:
        # A replacement may move the only handler to a different section.
        for section in ("[Map Local]", "[Body Rewrite]", "[URL Rewrite]", "[Script]"):
            if section not in lines:
                continue
            start = lines.index(section)
            end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("[")), len(lines))
            if not any(line.strip() and not line.startswith(("# ", "//", ";")) for line in lines[start + 1:end]):
                del lines[start:end]

    hosts = {
        host.strip()
        for line in lines if line.startswith("hostname = %APPEND% ")
        for host in line.removeprefix("hostname = %APPEND% ").split(",")
    }
    additions = {}
    for domain in part.domains:
        for line in lines:
            match = re.match(r"^(DOMAIN(?:-SUFFIX)?),\s*([^,]+),", line)
            if match and (domain == match[2] or (match[1] == "DOMAIN-SUFFIX" and domain.endswith("." + match[2]))):
                raise ValueError(f"{domain} already has a policy")
        additions.setdefault("[Rule]", []).append(f"DOMAIN, {domain}, REJECT-DROP")

    patterns = list(handlers.values())
    for route in part.routes:
        if not any(fnmatchcase(route.host.partition(":")[0], host) for host in hosts):
            raise ValueError(f"outside existing MITM scope: {route.host}")
        section, rule = _emit(route)
        # Check conflicts with literal, broader, and grouped handlers before adding a rule.
        path = route.path.replace(r"\d", "1").replace(r"\.", ".").replace(r"\?", "?").rstrip("$")
        options = re.search(r"\(([^()]+)\)", path)
        paths = [path]
        if options:
            paths = [path.replace(options[0], word) for word in options[1].split("|")]
        urls = ["https://" + route.host + p + suffix for p in paths for suffix in ("", "?x", "/")]
        for pattern in patterns:
            if any(re.search(pattern, url) for url in urls):
                raise ValueError(f"overlapping handler {pattern} for {route.host}{route.path}")
        patterns.append(rule.split()[1 if section == "[Body Rewrite]" else 0])
        additions.setdefault(section, []).append(rule)

    if additions.keys() & {"[Map Local]", "[Body Rewrite]"} and not any(l.startswith("#!requirement=") for l in lines):
        lines.insert(lines.index(""), "#!requirement=CORE_VERSION>=20")
    for section, rules in additions.items():
        if section not in lines:
            position = next((i for i, line in enumerate(lines) if line.startswith("[")), len(lines))
            lines[position:position] = [section, ""]
        position = lines.index(section) + 1
        lines[position:position] = [f"# {part.feature} · {source.upstream} {source.url}", *rules]
    record = {
        "feature": part.feature, "upstream": source.upstream, "url": source.url,
        "source_sha256": hashlib.sha256(source.text.encode()).hexdigest(),
        "rules": [rule for rules in additions.values() for rule in rules],
    }
    if part.replaces:
        record["replaced"] = list(part.replaces)
    if scripts:
        record["reference_scripts"] = scripts
    return record


def integrate(name: str, module: str, decision: dict, sources: dict[str, Candidate]) -> str:
    lines = module.splitlines()
    review = review_for(name)
    if name not in UNRELATED_HOSTS and not (review and review.parts):
        return module
    _isolate(name, lines)
    if review and review.parts:
        decision["feature"] = review.feature
        parts = []
        for part in review.parts:
            matches = [sources[alt["url"]] for alt in decision["alternatives"]
                       if PurePosixPath(alt["url"]).name == part.file]
            if len(matches) != 1:
                raise ValueError(f"expected one {part.file} in the reviewed group")
            parts.append(_merge(lines, part, matches[0]))
        decision["parts"] = parts
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)) + "\n"
