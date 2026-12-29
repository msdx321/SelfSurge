import concurrent.futures
import hashlib
import json
import os
import re
import shutil
import subprocess
import unittest
from urllib.parse import unquote
from unittest.mock import patch

from generate import (
    ROOT,
    WEIBO_MODULE_NAME,
    YOUTUBE_MODULE_NAME,
    YOUTUBE_MODULE_URL,
    YOUTUBE_REFERENCE_URL,
    YOUTUBE_RESOURCE_PATHS,
    build,
    youtube_module,
)
from catalog import module_warnings
from converters.jq import _surge_safe_jq
from converters.rewrites import _convert_rewrite
from fetch import fetch_bytes, fetch_lpx, fetch_text


LIVE_UPSTREAM = os.environ.get("SELFSURGE_LIVE_TESTS") == "1"

SECTIONS = {
    "[General]",
    "[Rule]",
    "[URL Rewrite]",
    "[Map Local]",
    "[Header Rewrite]",
    "[Body Rewrite]",
    "[Script]",
    "[Panel]",
    "[MITM]",
}


class CatalogConversionTest(unittest.TestCase):
    def test_every_selected_plugin_converts(self) -> None:
        if not LIVE_UPSTREAM:
            self.enterContext(patch(
                "fetch.urlopen",
                side_effect=AssertionError("offline validation attempted network access"),
            ))
        manifest = json.loads((ROOT / "sources.json").read_text(encoding="utf-8"))
        if LIVE_UPSTREAM:
            live_files, live_manifest, live_catalog = build()
            self.assertEqual(manifest, live_manifest)
            for relative, content in live_files.items():
                self.assertEqual((ROOT / relative).read_bytes(), content, relative)
            self.assertEqual(json.loads((ROOT / "web/catalog.json").read_text()), live_catalog)
        entries = [
            (relative.removeprefix("modules/"), url)
            for relative, url in manifest["modules"].items()
        ]
        self.assertEqual(len(entries), len({name for name, _ in entries}))
        module_entries = [
            entry for entry in entries
            if entry[0] != YOUTUBE_MODULE_NAME
        ]
        # These modules keep their published version and no longer match upstream.
        held = {name for name, _ in entries
                if manifest["selection"][name].get("alias_of", name) in manifest["failures"]
                or name in manifest["failures"]}
        source_jq_count = 0
        converted_jq_count = 0
        sources = {}
        if LIVE_UPSTREAM:
            lpx_entries = [entry for entry in module_entries
                           if manifest["selection"][entry[0]]["format"] == "loon" and entry[0] not in held]
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
                sources = dict(zip(
                    (url for _, url in lpx_entries),
                    executor.map(fetch_lpx, (url for _, url in lpx_entries)),
                ))
        for name, source_url in module_entries:
            source = None if name in held else sources.get(source_url)
            module = (ROOT / "modules" / name).read_text(encoding="utf-8")
            self.assertIn(f"# Source: {source_url}", module)
            self.assertNotIn("[Rewrite]", module)
            self.assertNotIn("[Argument]", module)
            self.assertNotIn("{{{{{", module)
            self.assertNotIn("# Unsupported Loon policy", module)
            self.assertNotIn("omitted", module)
            self.assertNotRegex(module, r'argument="\[\{\{\{')
            self.assertNotIn("img-url=", module)
            if source is not None:
                # The hub includes disabled legacy rewrites alongside active rules.
                source = "\n".join(
                    line for line in source.splitlines() if not line.lstrip().startswith("#")
                )
                source_generic_count = len(
                    re.findall(r"^generic\s+", source, re.MULTILINE)
                )
                self.assertEqual(
                    module.count("script-name="), source_generic_count, name
                )

                source_jq_count += len(
                    re.findall(
                        r"\b(?:(?:request|response)-body-json-"
                        r"(?:jq|add|del|replace)|"
                        r"(?:request|response)\.json\."
                        r"(?:delete|jq|jq_file|replace|add)\()",
                        source,
                    )
                )
                if manifest["selection"][name].get("alias_of", name) == WEIBO_MODULE_NAME:
                    # SelfSurge replaces the home tabs script with one jq rewrite.
                    source_jq_count += 1
                parts = manifest["selection"][name].get("parts", [])
                source_jq_count += sum(
                    rule.startswith("http-response-jq ") for part in parts for rule in part["rules"]
                )
                converted_jq_count += len(
                    re.findall(
                        r"^http-(?:request|response)-jq ",
                        module,
                        re.MULTILINE,
                    )
                )
                source_proxy = set(re.findall(
                    r"^([^#\n]+?),\s*PROXY\s*$", source, re.MULTILINE
                ))
                self.assertCountEqual(
                    re.findall(
                        r'''^#!REQUIREMENT "'\{\{\{proxyPolicy\}\}\}' != ''" (.+?), \{\{\{proxyPolicy\}\}\}''',
                        module, re.MULTILINE,
                    ),
                    source_proxy,
                    name,
                )
                source_reject_count = sum(
                    rule.endswith(", REJECT-DROP") for part in parts for rule in part["rules"]
                ) + len({
                    line.strip() for line in source.splitlines()
                    if re.search(r"^[^#]+,\s*REJECT(?:-DROP)?(?:\s*(?:,|//|$))", line)
                })
                self.assertEqual(
                    len(
                        re.findall(
                            r"^[^#\n]+,\s*REJECT-DROP(?:\s*(?:,|//|$))",
                            module,
                            re.MULTILINE,
                        )
                    ),
                    source_reject_count + source.splitlines().count("ad-sdk-config.youdao.com"),
                    name,
                )

            lines = module.splitlines()
            self.assertTrue(lines[0].startswith("#!name="), name)
            header = []
            for line in lines:
                if not line.startswith("#!"):
                    break
                header.append(line)
            metadata = {
                key: value
                for line in header
                for key, separator, value in [line[2:].partition("=")]
                if separator
            }
            for key in ("name", "desc", "category"):
                self.assertTrue(metadata.get(key), f"{name}: {key}")
                self.assertEqual(
                    sum(line.startswith(f"#!{key}=") for line in header),
                    1,
                    f"{name}: duplicate {key}",
                )
            if "[Map Local]" in lines or "[Body Rewrite]" in lines or "#!REQUIREMENT " in module:
                self.assertEqual(
                    metadata.get("requirement"),
                    "CORE_VERSION>=22" if "#!REQUIREMENT " in module else "CORE_VERSION>=20",
                    name,
                )
            self.assertFalse(
                any(re.match(r"^#![\w-]+=", line) for line in lines[len(header) :]),
                name,
            )

            headings = {
                line
                for line in module.splitlines()
                if line.startswith("[") and line.endswith("]")
            }
            self.assertLessEqual(headings, SECTIONS, name)

            declared = set()
            arguments = re.search(
                r"^#!arguments=(.*)$", module, re.MULTILINE
            )
            if arguments:
                declared = {
                    item.split(":", 1)[0]
                    for item in arguments.group(1).split(",")
                }
            placeholders = set(
                re.findall(r"\{\{\{([A-Za-z0-9_]+)\}\}\}", module)
            )
            self.assertLessEqual(placeholders, declared, name)

        self.assertEqual(converted_jq_count, source_jq_count)

        generated = {path.name for path in (ROOT / "modules").glob("*.sgmodule")}
        self.assertEqual(generated, {name for name, _ in entries})

        jq = shutil.which("jq")
        self.assertIsNotNone(jq, "jq is required to validate generated rewrites")
        jq_failures = []
        for path in (ROOT / "modules").glob("*.sgmodule"):
            for line in path.read_text(encoding="utf-8").splitlines():
                line = re.sub(r'^#!REQUIREMENT "[^"]*" ', "", line)
                match = re.fullmatch(
                    r"http-(?:request|response)-jq .* '(.*)'", line
                )
                if not match:
                    continue
                expression = match.group(1)
                self.assertEqual(expression, _surge_safe_jq(expression), path.name)
                result = subprocess.run(
                    [jq, "-n", f"if false then ({expression}) else . end"],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if result.returncode:
                    jq_failures.append(f"{path.name}: {result.stderr.strip()}")
        self.assertFalse(jq_failures, "\n".join(jq_failures))

        converted = _convert_rewrite(
            "^example response-body-json-del data[0] data[1] data[2]", {}
        )[0][1]
        expression = converted.rsplit(" '", 1)[1][:-1]
        result = subprocess.run(
            [jq, "-c", expression],
            input='{"data":[0,1,2,3,4,5]}',
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.stdout.strip(), '{"data":[1,3,5]}')

        expected_modules = {
            f"modules/{name}": source_url for name, source_url in entries
        }
        expected_modules[f"modules/{YOUTUBE_MODULE_NAME}"] = YOUTUBE_MODULE_URL
        self.assertEqual(
            manifest["modules"],
            expected_modules,
        )
        web_catalog = json.loads(
            (ROOT / "web" / "catalog.json").read_text(encoding="utf-8")
        )
        self.assertEqual(
            {item["file"] for item in web_catalog},
            {name for name, _ in entries if "alias_of" not in manifest["selection"][name]},
        )
        self.assertTrue(
            all(
                item["name"] and item["description"] and item["category"]
                for item in web_catalog
            )
        )
        self.assertTrue(
            all(
                item["url"]
                == (
                    "https://raw.githubusercontent.com/msdx321/"
                    f"SelfSurge/main/modules/{item['file']}"
                )
                for item in web_catalog
            )
        )
        for item in web_catalog:
            module = (ROOT / "modules" / item["file"]).read_text(encoding="utf-8")
            self.assertEqual(item["warnings"], module_warnings(module), item["file"])
        for relative, source in manifest["resources"].items():
            content = (ROOT / relative).read_bytes()
            self.assertEqual(
                hashlib.sha256(content).hexdigest(), source["sha256"]
            )

        raw_prefix = (
            "https://raw.githubusercontent.com/msdx321/SelfSurge/main/"
        )
        for module in (ROOT / "modules").glob("*.sgmodule"):
            for url in re.findall(raw_prefix + r"[^,\s\"]+", module.read_text()):
                relative = unquote(url.removeprefix(raw_prefix))
                self.assertTrue((ROOT / relative).is_file(), url)

    def test_youtube_uses_maasea_surge_module(self) -> None:
        if not LIVE_UPSTREAM:
            self.enterContext(patch(
                "fetch.urlopen",
                side_effect=AssertionError("offline validation attempted network access"),
            ))
        module = (ROOT / "modules" / YOUTUBE_MODULE_NAME).read_text(
            encoding="utf-8"
        )
        manifest = json.loads((ROOT / "sources.json").read_text(encoding="utf-8"))
        live = LIVE_UPSTREAM and YOUTUBE_MODULE_NAME not in manifest["failures"]
        if live:
            # build() adds catalog icons after converting the upstream module.
            # The full generated output is checked in test_every_selected_plugin_converts.
            expected = youtube_module(fetch_text(YOUTUBE_MODULE_URL))
            self.assertEqual(
                re.sub(r"(?m)^#!icon=.*\n", "", module),
                re.sub(r"(?m)^#!icon=.*\n", "", expected),
            )
        self.assertIn(f"# Selected via ddgksf2013: {YOUTUBE_REFERENCE_URL}", module)
        self.assertIn("#!category=去广告", module)
        self.assertIn("max-size=-1", module)
        self.assertNotIn("kelee.one/Tool/Loon/Lpx/YouTube_remove_ads.lpx", module)

        self.assertEqual(
            manifest["modules"][f"modules/{YOUTUBE_MODULE_NAME}"],
            YOUTUBE_MODULE_URL,
        )
        for url, relative in YOUTUBE_RESOURCE_PATHS.items():
            content = (ROOT / relative).read_bytes()
            if live:
                self.assertEqual(content, fetch_bytes(url))
            self.assertEqual(manifest["resources"][relative.as_posix()]["url"], url)
            self.assertEqual(
                manifest["resources"][relative.as_posix()]["sha256"],
                hashlib.sha256(content).hexdigest(),
            )


if __name__ == "__main__":
    unittest.main()
