#!/usr/bin/env python3
"""Unit tests for the AI Cleaner rules bot (no network access required)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import rules_bot  # noqa: E402
from rules_bot_common import is_newer, md_cell, parse_version, valid_pack_id  # noqa: E402


class VersionTests(unittest.TestCase):
    def test_parse_version_handles_prefix_and_suffix(self):
        self.assertEqual(parse_version("0.173.0"), (0, 173, 0))
        self.assertEqual(parse_version("v1.2.3"), (1, 2, 3))
        self.assertEqual(parse_version("1.2.3-beta"), (1, 2, 3))
        self.assertEqual(parse_version("18.35363.0"), (18, 35363, 0))

    def test_is_newer_compares_numerically(self):
        self.assertTrue(is_newer("0.173.0", "0.172.0"))
        self.assertFalse(is_newer("0.172.0", "0.173.0"))
        self.assertFalse(is_newer("1.0.0", "1.0.0"))
        self.assertTrue(is_newer("1.0.0", None))
        self.assertFalse(is_newer("", "1.0.0"))
        self.assertTrue(is_newer("2.0", "1.9.9"))
        self.assertTrue(is_newer("0.10.0", "0.9.0"))


class MarkdownTests(unittest.TestCase):
    def test_md_cell_escapes_table_breaks(self):
        self.assertEqual(md_cell("a|b"), "a\\|b")
        self.assertEqual(md_cell("line1\nline2"), "line1 line2")
        self.assertEqual(md_cell(None), "")
        self.assertEqual(md_cell("x" * 500, limit=10), "xxxxxxxxxx")

    def test_valid_pack_id(self):
        self.assertTrue(valid_pack_id("cline"))
        self.assertTrue(valid_pack_id("kimi-code"))
        self.assertFalse(valid_pack_id("Cline"))
        self.assertFalse(valid_pack_id("-cline"))
        self.assertFalse(valid_pack_id("a"))


class NormalizeSlugTests(unittest.TestCase):
    def test_variants(self):
        cases = {
            "git+https://github.com/openai/codex.git": "openai/codex",
            "https://github.com/earendil-works/pi": "earendil-works/pi",
            "github.com/Janhq/jan": "Janhq/jan",
            "git@github.com:Janhq/jan.git": "Janhq/jan",
            "ssh://git@github.com/Janhq/jan.git": "Janhq/jan",
            "https://example.com/not/github": "",
            "": "",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(rules_bot.normalize_github_slug(raw), expected)


class BuildSourcesTests(unittest.TestCase):
    def test_derives_package_sources_from_uninstall_specs(self):
        manifests = [
            {
                "id": "codex",
                "platforms": {
                    "macos": {"uninstall": {"packages": [
                        {"manager": "npm", "name": "@openai/codex"},
                        {"manager": "brew", "name": "codex", "kind": "formula"},
                    ]}},
                },
            },
            {
                "id": "kimi",
                "platforms": {
                    "macos": {"uninstall": {"packages": []}},
                    "windows": {"uninstall": None},
                },
            },
            {
                "id": "aider",
                "platforms": {
                    "linux": {"uninstall": {"packages": [
                        {"manager": "pipx", "name": "aider-chat"},
                        {"manager": "uv", "name": "aider-chat"},
                    ]}},
                },
            },
        ]
        sources = rules_bot.build_sources(manifests)
        self.assertEqual([s["name"] for s in sources["npm"]], ["@openai/codex"])
        self.assertEqual([s["name"] for s in sources["brewFormula"]], ["codex"])
        self.assertEqual(sources["brewCask"], [])
        self.assertEqual([s["name"] for s in sources["pypi"]], ["aider-chat"])


class ExtractJsonTests(unittest.TestCase):
    def test_plain_object(self):
        self.assertEqual(rules_bot.extract_json('{"decisions": []}'), {"decisions": []})

    def test_fenced_object_with_prose(self):
        text = 'Here is the result:\n```json\n{"decisions": [{"subject": "x"}]}\n```\nDone.'
        self.assertEqual(rules_bot.extract_json(text)["decisions"][0]["subject"], "x")

    def test_rejects_non_json(self):
        with self.assertRaises(ValueError):
            rules_bot.extract_json("no json here")


class CollectLogicTests(unittest.TestCase):
    def test_collect_npm_marks_updates_against_baseline(self):
        sources = {"npm": [{"name": "@openai/codex", "clientId": "codex"}]}
        baseline = {"packages": {"npm:@openai/codex": {"version": "0.172.0"}}}
        doc = {"dist-tags": {"latest": "0.173.0"}, "time": {"0.173.0": "2026-12-02T02:00:00Z"}, "repository": {"url": "git+https://github.com/openai/codex.git"}}

        with mock.patch.object(rules_bot, "npm_doc", return_value=doc):
            rows = rules_bot.collect_npm(sources, baseline)

        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["status"], "ok")
        self.assertEqual(row["version"], "0.173.0")
        self.assertEqual(row["previous"], "0.172.0")
        self.assertEqual(row["repositorySlug"], "openai/codex")
        self.assertTrue(rules_bot.is_newer(row["version"], row["previous"]))

    def test_collect_npm_tolerates_unreachable_package(self):
        sources = {"npm": [{"name": "missing-pkg", "clientId": "x"}]}
        with mock.patch.object(rules_bot, "npm_doc", return_value=None):
            rows = rules_bot.collect_npm(sources, {"packages": {}})
        self.assertEqual(rows[0]["status"], "unreachable")

    def test_collect_npm_surfaces_deprecated_package(self):
        sources = {"npm": [{"name": "@old/pi", "clientId": "pi"}]}
        doc = {
            "dist-tags": {"latest": "0.73.1"},
            "versions": {"0.73.1": {"deprecated": "please use @new/pi instead"}},
            "repository": {"url": "git+https://github.com/acme/pi.git"},
        }
        with mock.patch.object(rules_bot, "npm_doc", return_value=doc):
            rows = rules_bot.collect_npm(sources, {"packages": {}})
        self.assertEqual(rows[0]["status"], "deprecated")
        self.assertIn("@new/pi", rows[0]["deprecatedNotice"])

    def test_collect_brew_reports_missing_token(self):
        sources = {"brewFormula": [{"name": "nope", "clientId": "x"}]}
        with mock.patch.object(rules_bot, "brew_index", return_value={}):
            rows = rules_bot.collect_brew("formula", sources, {"packages": {}})
        self.assertEqual(rows[0]["status"], "missing")

    def test_discover_npm_filters_known_and_low_download(self):
        doc = {"objects": [
            {"package": {"name": "known-cli", "date": "2026-12-01", "links": {}}, "downloads": {"weekly": 99999}},
            {"package": {"name": "tiny-lib", "date": "2026-12-01", "links": {}}, "downloads": {"weekly": 5}},
            {"package": {"name": "renamed-scope", "date": "2026-12-01", "links": {"repository": "https://github.com/acme/known"}}, "downloads": {"weekly": 99999}},
            {"package": {"name": "fresh-agent", "date": "2026-12-01", "description": "cli", "links": {"npm": "https://www.npmjs.com/package/fresh-agent"}}, "downloads": {"weekly": 5000}},
        ]}
        with mock.patch.object(rules_bot, "api_json", return_value=doc):
            out = rules_bot.discover_npm({"discovered": {}}, {"known-cli"}, {"acme/known"})
        self.assertEqual([c["name"] for c in out], ["fresh-agent"])

    def test_collect_brew_flags_mislabelled_kind(self):
        sources = {"brewFormula": [{"name": "codex", "clientId": "codex"}]}
        formula_index = {"aider": {"versions": {"stable": "1"}}}
        cask_index = {"codex": {"version": "1"}}
        with mock.patch.object(rules_bot, "brew_index", side_effect=lambda k: formula_index if k == "formula" else cask_index):
            rows = rules_bot.collect_brew("formula", sources, {"packages": {}})
        self.assertEqual(rows[0]["status"], "mislabelled")
        self.assertEqual(rows[0]["actualKind"], "cask")

    def test_release_notes_attached_by_client(self):
        signals = {
            "rows": [
                {"manager": "npm", "name": "@openai/codex", "clientId": "codex", "status": "ok"},
                {"manager": "github-release", "name": "openai/codex", "clientId": "codex", "status": "ok", "version": "rust-v0.173.0", "url": "u", "notes": "moved cache dir"},
            ],
            "updates": [{"manager": "npm", "name": "@openai/codex", "clientId": "codex", "previous": "0.172.0", "version": "0.173.0"}],
        }
        rules_bot.enrich_updates_with_release_notes(signals)
        self.assertEqual(signals["updates"][0]["releaseNotes"]["notes"], "moved cache dir")


class WriteJsonTests(unittest.TestCase):
    def test_write_json_is_sorted_and_stable(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nested" / "out.json"
            rules_bot.write_json(path, {"b": 1, "a": {"d": 2, "c": 3}})
            text = path.read_text(encoding="utf-8")
        self.assertEqual(text, json.dumps({"a": {"c": 3, "d": 2}, "b": 1}, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    unittest.main()
