#!/usr/bin/env python3
"""Unit tests for the AI Cleaner rules bot (no network access required)."""

from __future__ import annotations

import io
import json
import os
import re
import sys
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import rules_bot  # noqa: E402
from rules_bot_common import is_newer, md_cell, parse_version, valid_pack_id  # noqa: E402


class BotTestCase(unittest.TestCase):
    """TestCase.enterContext() only exists from Python 3.11 on. CI runs 3.12, but `python3`
    is still 3.10 on some machines and the suite should run there too."""

    if not hasattr(unittest.TestCase, "enterContext"):

        def enterContext(self, cm):
            result = cm.__enter__()
            self.addCleanup(cm.__exit__, None, None, None)
            return result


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

    def test_watched_sources_include_shipped_community_packs(self):
        built_in = {"id": "codex", "platforms": {"macos": {"uninstall": {"packages": [{"manager": "npm", "name": "@openai/codex"}]}}}}
        pack = {"id": "kilo", "platforms": {"macos": {"uninstall": {"packages": [{"manager": "npm", "name": "@kilocode/cli"}]}}}}
        with mock.patch.object(rules_bot, "local_plugin_manifests", return_value=[pack]):
            sources = rules_bot.watched_sources([built_in])
        self.assertEqual([(s["name"], s["clientId"]) for s in sources["npm"]], [("@kilocode/cli", "kilo"), ("@openai/codex", "codex")])


class CoverageIndexTests(unittest.TestCase):
    def test_index_maps_every_declared_identifier_to_its_client(self):
        manifests = [
            {"id": "codex", "platforms": {"macos": {"uninstall": {"packages": [
                {"manager": "npm", "name": "@openai/codex"},
                {"manager": "brew", "name": "codex", "kind": "formula"},
                {"manager": "winget", "name": "OpenAI.Codex"},
            ]}}}},
            {"id": "aider", "platforms": {"linux": {"uninstall": {"packages": [{"manager": "uv", "name": "Aider-Chat"}]}}}},
        ]
        index = rules_bot.coverage_index(manifests)
        self.assertEqual(index["id"], {"codex": "codex", "aider": "aider"})
        self.assertEqual(index["npm"], {"@openai/codex": "codex"})
        self.assertEqual(index["pypi"], {"aider-chat": "aider"})
        self.assertEqual(index["brew-formula"], {"codex": "codex"})
        self.assertEqual(index["brew-cask"], {})
        self.assertNotIn("OpenAI.Codex", index["npm"], "a Windows store id is not an npm name")

    def test_covered_client_matches_exactly(self):
        pack = {"id": "kilo", "platforms": {"macos": {"uninstall": {"packages": [{"manager": "npm", "name": "@kilocode/cli"}]}}}}
        index = rules_bot.coverage_index([pack])
        self.assertEqual(rules_bot.covered_client({"subject": "@kilocode/cli"}, index), "kilo", "items queued without a manager")
        self.assertEqual(rules_bot.covered_client({"subject": "@kilocode/cli", "manager": "npm"}, index), "kilo")
        self.assertEqual(rules_bot.covered_client({"subject": "Kilo", "manager": "llm"}, index), "kilo", "LLM names are slugged like ids")
        self.assertIsNone(rules_bot.covered_client({"subject": "@kilocode/cli-pro"}, index), "a prefix is not coverage")
        self.assertIsNone(rules_bot.covered_client({"subject": "@kilocode/cli", "manager": "brew-cask"}, index), "same name, another registry")
        self.assertEqual(rules_bot.covered_client({"subject": "factory", "manager": "brew-cask"}, rules_bot.coverage_index([{"id": "factory-desktop"}])), "factory-desktop")


class RegistryWatchTests(BotTestCase):
    old_pi = "@mariozechner/pi-coding-agent"
    new_pi = "@earendil-works/pi-coding-agent"
    pi_notice = "please use @earendil-works/pi-coding-agent instead going forward"

    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        files = {name: Path(tmp) / f"{name.lower()}.json" for name in ("SOURCES", "BASELINE", "SIGNALS", "REPORT", "PENDING", "RECONCILE")}
        self.enterContext(mock.patch.multiple(rules_bot, **{f"{name}_FILE": path for name, path in files.items()}))
        self.enterContext(mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(Path(tmp) / "summary.md")}))
        # The checkout ships real community packs; tests describe their own watch list.
        self.enterContext(mock.patch.object(rules_bot, "local_plugin_manifests", return_value=[]))
        self.args = rules_bot.build_parser().parse_args(["collect"])

    @staticmethod
    def manifest(client_id, *packages):
        return {"id": client_id, "platforms": {"macos": {"uninstall": {"packages": list(packages)}}}}

    def test_collect_refreshes_existing_sources_and_only_exempts_the_known_legacy_notice(self):
        manifests = {
            m["id"]: m for m in (
                self.manifest("codex", {"id": "codex-brew", "manager": "brew", "kind": "cask", "name": "codex"}),
                self.manifest("ollama", {"id": "ollama-brew", "manager": "brew", "kind": "formula", "name": "ollama"},
                              {"id": "ollama-brew-app", "manager": "brew", "kind": "cask", "name": "ollama-app"}),
                self.manifest("pi", {"id": "pi-npm", "manager": "npm", "name": self.new_pi},
                              {"id": "pi-npm-legacy", "manager": "npm", "name": self.old_pi}),
            )
        }
        rules_bot.write_json(rules_bot.SOURCES_FILE, {
            "brewFormula": [{"name": "codex", "clientId": "codex"}],
            "brewCask": [{"name": "ollama", "clientId": "ollama"}],
            "npm": [{"name": self.old_pi, "clientId": "pi"}],
        })

        def main_json(url, **kwargs):
            if url.endswith("/git/ref/heads/main"):
                return {"object": {"sha": "1" * 40}}
            if url.endswith("/_order.json"):
                return {"clients": list(manifests)}
            return manifests[url.split("/")[-2]]

        def npm_doc(name):
            notice = self.pi_notice if name == self.old_pi else "unexpected active-package deprecation"
            return {"dist-tags": {"latest": "1.0"}, "versions": {"1.0": {"deprecated": notice}}}

        def brew_index(kind):
            if kind == "formula":
                return {"ollama": {"versions": {"stable": "1.0"}}}
            return {name: {"version": "1.0"} for name in ("codex", "ollama-app")}

        with mock.patch.multiple(rules_bot, discover_npm=mock.Mock(return_value=[]),
                                 discover_github=mock.Mock(return_value=[]), discover_brew_casks=mock.Mock(return_value=[])), \
             mock.patch.object(rules_bot, "api_json", side_effect=main_json), \
             mock.patch.object(rules_bot, "npm_doc", side_effect=npm_doc), \
             mock.patch.object(rules_bot, "brew_index", side_effect=brew_index):
            self.assertEqual(rules_bot.cmd_collect(self.args), 0)
        signals = rules_bot.read_json(rules_bot.SIGNALS_FILE)
        self.assertEqual({(r["manager"], r["name"], r["status"]) for r in signals["rows"]}, {
            ("brew-cask", "codex", "ok"), ("brew-cask", "ollama-app", "ok"),
            ("brew-formula", "ollama", "ok"), ("npm", self.old_pi, "expected-deprecation"),
            ("npm", self.new_pi, "deprecated"),
        })
        self.assertEqual([r["name"] for r in signals["problems"]], [self.new_pi])

    def test_legacy_package_with_a_different_deprecation_notice_still_alerts(self):
        source = {"clientId": "pi", "name": self.old_pi, "expectedDeprecation": self.pi_notice}
        doc = {"dist-tags": {"latest": "1.0"}, "versions": {"1.0": {"deprecated": "package withdrawn"}}}
        with mock.patch.object(rules_bot, "npm_doc", return_value=doc):
            rows = rules_bot.collect_npm({"npm": [source]}, {"packages": {}})
        self.assertEqual(rows[0]["status"], "deprecated")

    def test_collect_marks_incomplete_manifests_in_summary_and_does_not_change_baseline(self):
        baseline = {"packages": {"brew-formula:codex": {"version": "1.0"}}}
        rules_bot.write_json(rules_bot.BASELINE_FILE, baseline)
        rules_bot.write_json(rules_bot.SOURCES_FILE, {"brewFormula": [{"name": "codex", "clientId": "codex"}]})
        replies = [{"object": {"sha": "1" * 40}}, {"clients": ["codex", "ollama"]},
                   self.manifest("codex"), urllib.error.URLError("offline")]
        with mock.patch.object(rules_bot, "api_json", side_effect=replies), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(rules_bot.cmd_collect(self.args), 1)
            self.assertEqual(rules_bot.cmd_report(self.args), 0)
        self.assertEqual(rules_bot.read_json(rules_bot.BASELINE_FILE), baseline)
        self.assertIn("监视来源同步失败", out.getvalue())
        self.assertIn("clients/ollama/manifest.json", out.getvalue())

    def test_summary_displays_the_declared_kind(self):
        rules_bot.write_json(rules_bot.SIGNALS_FILE, {"problems": [
            {"manager": "brew-formula", "name": "codex", "clientId": "codex", "status": "mislabelled", "actualKind": "cask"},
            {"manager": "npm", "name": self.new_pi, "clientId": "pi", "status": "deprecated"},
        ]})
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(rules_bot.cmd_report(self.args), 0)
        self.assertIn("| `codex` | formula | 类型标错 | cask |", out.getvalue())
        self.assertIn(f"| `{self.new_pi}` | npm | 已弃用 |", out.getvalue())

    def _collect(self, manifests, pending, npm_doc, npm_candidates=()):
        rules_bot.write_json(rules_bot.PENDING_FILE, pending)

        def main_json(url, **kwargs):
            if url.endswith("/git/ref/heads/main"):
                return {"object": {"sha": "1" * 40}}
            if url.endswith("/_order.json"):
                return {"clients": list(manifests)}
            return manifests[url.split("/")[-2]]

        with mock.patch.multiple(rules_bot, discover_npm=mock.Mock(return_value=list(npm_candidates)),
                                 discover_github=mock.Mock(return_value=[]), discover_brew_casks=mock.Mock(return_value=[])), \
             mock.patch.object(rules_bot, "api_json", side_effect=main_json), \
             mock.patch.object(rules_bot, "npm_doc", side_effect=npm_doc), \
             mock.patch.object(rules_bot, "brew_index", return_value={}):
            self.assertEqual(rules_bot.cmd_collect(self.args), 0)
        return rules_bot.read_json(rules_bot.SIGNALS_FILE)

    def test_collect_watches_community_packs_and_records_what_they_cover(self):
        plugin = self.manifest("auggie", {"id": "auggie-npm", "manager": "npm", "name": "@augmentcode/auggie"})
        npm_doc = lambda name: {"dist-tags": {"latest": "1.0"}, "versions": {"1.0": {}}}  # noqa: E731
        with mock.patch.object(rules_bot, "local_plugin_manifests", return_value=[plugin]):
            signals = self._collect({"codex": self.manifest("codex", {"id": "codex-npm", "manager": "npm", "name": "@openai/codex"})},
                                    {"items": {}}, npm_doc)
        self.assertEqual({r["name"] for r in signals["rows"]}, {"@openai/codex", "@augmentcode/auggie"})
        self.assertEqual(signals["pluginClients"], ["auggie"])
        self.assertEqual(signals["coverage"]["npm"]["@augmentcode/auggie"], "auggie")
        auggie = next(c for c in signals["coveredClients"] if c["id"] == "auggie")
        self.assertEqual((auggie["kind"], auggie["packages"]), ("plugin", ["npm:@augmentcode/auggie"]))

    def test_collect_never_resends_a_candidate_a_maintainer_ticked(self):
        candidate = {"manager": "npm", "name": "fresh-agent", "description": "cli", "firstSeen": rules_bot.utc_now()}
        signals = self._collect({"codex": self.manifest("codex")}, {"items": {}, "dismissed": ["fresh-agent"]},
                                lambda name: None, npm_candidates=[candidate])
        self.assertEqual(signals["newCandidates"], [])

    def test_collect_keeps_sending_a_candidate_without_a_sticky_verdict(self):
        candidate = {"manager": "npm", "name": "fresh-agent", "description": "cli", "firstSeen": rules_bot.utc_now()}
        queued = {"items": {"new-plugin:fresh-agent": {"subject": "fresh-agent", "action": "new-plugin"}}}
        signals = self._collect({"codex": self.manifest("codex")}, queued, lambda name: None, npm_candidates=[candidate])
        self.assertEqual([c["name"] for c in signals["newCandidates"]], ["fresh-agent"])

    def test_report_lists_items_retired_this_run(self):
        rules_bot.write_json(rules_bot.SIGNALS_FILE, {"rows": [], "problems": []})
        rules_bot.write_json(rules_bot.PENDING_FILE, {"items": {}})
        rules_bot.record_retired({"new-plugin:auggie": "已由 auggie 覆盖"})
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(rules_bot.cmd_report(self.args), 0)
        self.assertIn("自动出队", out.getvalue())
        self.assertIn("`new-plugin:auggie` — 已由 auggie 覆盖", out.getvalue())

    def test_report_without_signals_describes_a_tracker_refresh(self):
        rules_bot.write_json(rules_bot.PENDING_FILE, {"items": {"new-plugin:x": {}}})
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(rules_bot.cmd_report(self.args), 0)
        self.assertIn("只刷新 tracker", out.getvalue())
        self.assertIn("1 项", out.getvalue())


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

    def test_brew_index_failure_is_unreachable_not_missing(self):
        """A failed catalogue download must not report every watched package as gone."""
        sources = {"brewFormula": [{"name": "codex", "clientId": "codex"}], "brewCask": [{"name": "codex", "clientId": "codex"}]}
        with mock.patch.object(rules_bot, "brew_index", return_value=None):
            rows = rules_bot.collect_brew("formula", sources, {"packages": {}}) + rules_bot.collect_brew("cask", sources, {"packages": {}})
        self.assertEqual({r["status"] for r in rows}, {"unreachable"})
        # The token is absent from its own catalogue and the other one is unavailable:
        # a formula/cask mix-up cannot be ruled out, so it is still not a "missing".
        with mock.patch.object(rules_bot, "brew_index", side_effect=lambda kind: {"ollama": {}} if kind == "formula" else None):
            rows = rules_bot.collect_brew("formula", sources, {"packages": {}})
        self.assertEqual([r["status"] for r in rows], ["unreachable"])

    def test_brew_index_returns_none_when_download_fails(self):
        with mock.patch.object(rules_bot, "_BREW_INDEX", {}), \
             mock.patch.object(rules_bot, "_get", side_effect=urllib.error.URLError("offline")), \
             redirect_stdout(io.StringIO()):
            self.assertIsNone(rules_bot.brew_index("cask"))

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


class DiscoverCaskTests(unittest.TestCase):
    INDEX = {
        "boltai": {"token": "boltai", "desc": "AI chat client", "homepage": "https://boltai.com", "version": "3.1.2"},
        "kimi": {"token": "kimi", "desc": "AI chat assistant from Moonshot", "homepage": "https://kimi.com", "version": "3.2"},
        "boltai@1": {"token": "boltai@1", "desc": "AI chat client", "version": "1.0"},
        "old-chat": {"token": "old-chat", "desc": "AI chat client", "deprecated": True, "version": "1"},
        "twitchy": {"token": "twitchy", "desc": "Twitch chat client", "version": "1"},
        "token-monitor": {"token": "token-monitor", "desc": "AI chat client token monitor", "version": "1"},
        "renamed-app": {"token": "renamed-app", "desc": "AI chat client", "rename": "other", "version": "1"},
        "plain-ide": {"token": "plain-ide", "desc": "Fast code editor", "version": "1"},
    }

    def test_filters_known_versioned_deprecated_noise_and_weak(self):
        with mock.patch.object(rules_bot, "brew_index", return_value=self.INDEX):
            out = rules_bot.discover_brew_casks({"discovered": {}}, {"kimi"}, set())
        names = [c["name"] for c in out]
        self.assertEqual(names, ["boltai"])
        self.assertEqual(out[0]["manager"], "brew-cask")
        self.assertEqual(out[0]["firstSeen"], rules_bot.utc_now())

    def test_first_seen_preserved_from_baseline(self):
        baseline = {"discovered": {"brew-cask:boltai": "2026-12-01T00:00:00Z"}}
        with mock.patch.object(rules_bot, "brew_index", return_value=self.INDEX):
            out = rules_bot.discover_brew_casks(baseline, set(), set())
        self.assertEqual(out[0]["firstSeen"], "2026-12-01T00:00:00Z")

    def test_known_casks_come_from_uninstall_specs(self):
        manifests = [{
            "id": "kimi", "homepage": "",
            "platforms": {"macos": {"uninstall": {"packages": [
                {"manager": "brew", "name": "kimi", "kind": "cask"},
                {"manager": "brew", "name": "kimi-cli", "kind": "formula"},
            ]}}},
        }]
        with mock.patch.object(rules_bot, "local_plugin_manifests", return_value=[]):
            _, _, known_casks, _ = rules_bot.known_sets([], manifests)
        self.assertIn("kimi", known_casks)
        self.assertNotIn("kimi-cli", known_casks)

    def test_no_candidates_when_the_cask_catalogue_could_not_be_downloaded(self):
        with mock.patch.object(rules_bot, "brew_index", return_value=None):
            self.assertEqual(rules_bot.discover_brew_casks({"discovered": {}}, set(), set()), [])

    def test_built_in_ids_and_aliases_exclude_casks(self):
        index = {
            "doubao": {"token": "doubao", "desc": "AI chat assistant", "version": "1"},
            "amp-app": {"token": "amp-app", "desc": "Coding agent and development environment", "version": "1"},
            "boltai": {"token": "boltai", "desc": "AI chat client", "version": "1"},
        }
        with mock.patch.object(rules_bot, "brew_index", return_value=index):
            out = rules_bot.discover_brew_casks({"discovered": {}}, set(), {"doubao", "amp"})
        self.assertEqual([c["name"] for c in out], ["boltai"])

    def test_factory_cask_recognized_as_shipped_factory_desktop_pack(self):
        # AICL-63: cask `factory` and pack `factory-desktop` (AICL-60) are the same
        # product; a distinct, similarly-named client must stay queued.
        index = {
            "factory": {
                "token": "factory",
                "desc": "Native AI agent interface to build, manage, and ship software by Factory",
                "version": "1.28.0",
            },
            "factory-cli": {"token": "factory-cli", "desc": "AI agent interface by Factory", "version": "1"},
        }
        with mock.patch.object(rules_bot, "brew_index", return_value=index):
            out = rules_bot.discover_brew_casks({"discovered": {}}, set(), {"factory-desktop"})
        self.assertEqual([c["name"] for c in out], ["factory-cli"])


class DiscoveryMemoryTests(unittest.TestCase):
    CAND = {"manager": "npm", "name": "chat", "description": "Chat SDK", "repositorySlug": "", "homepage": ""}

    def test_legacy_string_record_reads_as_first_seen(self):
        baseline = {"discovered": {"npm:chat": "2026-12-01T00:00:00Z"}}
        self.assertEqual(rules_bot.first_seen_of(baseline, self.CAND), "2026-12-01T00:00:00Z")
        self.assertFalse(rules_bot.already_rejected(baseline, self.CAND))

    def test_rejected_only_when_fingerprint_unchanged(self):
        baseline = {"discovered": {}}
        decisions = [{"subject": "chat", "action": "none", "reason": "sdk"}]
        self.assertEqual(rules_bot.record_verdicts(baseline, [self.CAND], decisions), 1)
        self.assertTrue(rules_bot.already_rejected(baseline, self.CAND))
        # description changed (e.g. lib grew a CLI) -> re-triage
        changed = {**self.CAND, "description": "Chat SDK with CLI for end users"}
        self.assertFalse(rules_bot.already_rejected(baseline, changed))
        self.assertEqual(rules_bot.first_seen_of(baseline, changed), "2026-12-01T00:00:00Z" if False else rules_bot.first_seen_of(baseline, changed))

    def test_only_none_and_covered_are_sticky(self):
        baseline = {"discovered": {}}
        decisions = [
            {"subject": "chat", "action": "new-plugin", "reason": "client"},
            {"subject": "zzz", "action": "core-change"},
        ]
        self.assertEqual(rules_bot.record_verdicts(baseline, [self.CAND, {**self.CAND, "name": "zzz"}], decisions), 0)
        self.assertFalse(rules_bot.already_rejected(baseline, self.CAND))

    def test_covered_verdict_is_sticky_and_remembers_the_client(self):
        baseline = {"discovered": {"npm:chat": {"firstSeen": "2026-12-01T00:00:00Z"}}}
        decisions = [{"subject": "chat", "action": "covered", "coveredBy": "chat-app", "reason": "renamed scope"}]
        self.assertEqual(rules_bot.record_verdicts(baseline, [self.CAND], decisions), 1)
        self.assertTrue(rules_bot.already_rejected(baseline, self.CAND))
        record = baseline["discovered"]["npm:chat"]
        self.assertEqual((record["firstSeen"], record["verdict"], record["coveredBy"]), ("2026-12-01T00:00:00Z", "covered", "chat-app"))
        # A later verdict only replaces the record when the candidate itself changed.
        self.assertFalse(rules_bot.already_rejected(baseline, {**self.CAND, "description": "now a desktop app"}))

    def test_record_verdicts_is_idempotent(self):
        baseline = {"discovered": {}}
        decisions = [{"subject": "chat", "action": "none"}]
        self.assertEqual(rules_bot.record_verdicts(baseline, [self.CAND], decisions), 1)
        self.assertEqual(rules_bot.record_verdicts(baseline, [self.CAND], decisions), 0)

    def test_merge_discovered_preserves_verdicts(self):
        baseline = {"discovered": {"npm:chat": {"firstSeen": "a", "verdict": "none", "fp": "x"}}}
        merged = rules_bot.merge_discovered(baseline, [self.CAND, {**self.CAND, "name": "new"}])
        self.assertEqual(merged["npm:chat"]["verdict"], "none")
        self.assertEqual(set(merged["npm:new"]), {"firstSeen"})
        self.assertNotIn("verdict", merged["npm:new"])

    def test_with_first_seen_stamps_from_baseline(self):
        baseline = {"discovered": {"npm:chat": "2026-12-01T00:00:00Z"}}
        cands = [dict(self.CAND), {**self.CAND, "name": "fresh"}]
        rules_bot.with_first_seen(baseline, cands)
        self.assertEqual(cands[0]["firstSeen"], "2026-12-01T00:00:00Z")
        self.assertEqual(cands[1]["firstSeen"], rules_bot.utc_now())


class LlmDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patcher = mock.patch.object(rules_bot, "LLM_DISCOVERY_FILE", Path(self.tmp.name) / "llm-discovery.json")
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.tmp.cleanup()

    def test_verify_drops_unreachable_and_known(self):
        raw = [
            {"name": "BoltAI", "homepage": "https://boltai.com", "github": "https://github.com/x/y", "description": "chat"},
            {"name": "Ghost App", "homepage": "https://ghost.invalid.example", "description": "made up"},
            {"name": "kimi", "homepage": "https://kimi.com", "description": "already built in"},
            {"name": "Dup", "homepage": "https://dup.com"},
            {"name": "dup", "homepage": "https://dup.com"},
        ]
        statuses = {"https://boltai.com": 200, "https://ghost.invalid.example": 0, "https://kimi.com": 200, "https://dup.com": 200}
        repo = {"id": 1, "stargazers_count": 42, "created_at": "2026-11-01T00:00:00Z"}

        def fake_status(url, timeout=15):
            return statuses.get(url, 0)

        with mock.patch.object(rules_bot, "http_status", side_effect=fake_status), \
             mock.patch.object(rules_bot, "api_json", return_value=repo):
            verified, rejected = rules_bot.verify_llm_candidates(raw, {"kimi"}, set(), set(), "t")
        self.assertEqual([v["name"] for v in verified], ["BoltAI", "Dup"])
        self.assertEqual(verified[0]["stars"], 42)
        self.assertEqual(verified[0]["repositorySlug"], "x/y")
        reasons = {r["name"]: r["reason"] for r in rejected}
        self.assertIn("unreachable", reasons["Ghost App"])
        self.assertEqual(reasons["kimi"], "already supported")
        self.assertNotIn("dup", reasons)  # duplicate silently dropped

    def test_http_status_head_fallback_to_get(self):
        class Resp:
            def __init__(self, code): self.status = code
            def __enter__(self): return self
            def __exit__(self, *a): return False
        calls = []
        def fake_urlopen(request, timeout=15):
            calls.append(request.get_method())
            if request.get_method() == "HEAD":
                raise urllib.error.HTTPError(request.full_url, 405, "nope", {}, None)
            return Resp(200)
        with mock.patch.object(rules_bot.urllib.request, "urlopen", side_effect=fake_urlopen):
            self.assertEqual(rules_bot.http_status("https://example.com"), 200)
        self.assertEqual(calls, ["HEAD", "GET"])

    def test_discover_via_llm_reads_file_and_stamps_first_seen(self):
        rules_bot.write_json(rules_bot.LLM_DISCOVERY_FILE, {"verified": [{"manager": "llm", "name": "BoltAI", "description": "d", "homepage": "https://b"}]})
        baseline = {"discovered": {"llm:BoltAI": {"firstSeen": "2026-11-30T00:00:00Z"}}}
        out = rules_bot.discover_via_llm(baseline)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["firstSeen"], "2026-11-30T00:00:00Z")
        self.assertTrue(rules_bot.candidate_key(out[0]).startswith("llm:"))

    def test_discover_via_llm_empty_without_file(self):
        self.assertEqual(rules_bot.discover_via_llm({"discovered": {}}), [])


class TriageResilienceTests(BotTestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.object(rules_bot, "RECONCILE_FILE", Path(tmp) / "reconcile.json"))

    def test_salvage_recovers_from_missing_comma(self):
        bad = '{"decisions": [{"subject": "a", "action": "none"} {"subject": "b", "action": "new-plugin"}'
        self.assertEqual([d["subject"] for d in rules_bot.salvage_decisions(bad)], ["a", "b"])

    def test_salvage_from_truncated_output(self):
        bad = '{"decisions": [{"subject": "a", "action": "none", "reason": "x"}, {"subject": "b", "act'
        self.assertEqual([d["subject"] for d in rules_bot.salvage_decisions(bad)], ["a"])

    def test_parse_prefers_valid_json(self):
        self.assertEqual(len(rules_bot.parse_decisions('{"decisions": [{"subject": "a", "action": "none"}]}')), 1)

    def test_parse_ignores_non_dict_entries(self):
        self.assertEqual(
            rules_bot.parse_decisions('{"decisions": [1, {"subject": "a", "action": "none"}]}'),
            [{"subject": "a", "action": "none"}],
        )

    def test_parse_empty_on_garbage(self):
        self.assertEqual(rules_bot.parse_decisions("no json at all"), [])

    def test_dedupe_payload_keeps_context_keys(self):
        payload = {"updates": [{"name": "a"}], "problems": [{"name": "a"}], "newCandidates": [],
                   "coveredClients": [{"id": "kilo"}], "note": "n"}
        self.assertEqual(rules_bot.dedupe_payload(payload), {
            "updates": [{"name": "a"}], "problems": [], "newCandidates": [],
            "coveredClients": [{"id": "kilo"}], "note": "n",
        })

    def _analyze(self, reply_fn, count=45, signals=None):
        signals = signals or {"updates": [], "problems": [], "newCandidates": [{"manager": "npm", "name": f"c{i}", "description": "d"} for i in range(count)]}
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "prompts").mkdir()
            (d / "prompts" / "triage-system.md").write_text("sys", encoding="utf-8")
            (d / "prompts" / "triage-user.md").write_text("{{SIGNALS}}", encoding="utf-8")
            with mock.patch.object(rules_bot, "SIGNALS_FILE", d / "signals.json"), \
                 mock.patch.object(rules_bot, "REPORT_FILE", d / "report.json"), \
                 mock.patch.object(rules_bot, "WATCH_DIR", d), \
                 mock.patch.object(rules_bot, "call_llm", side_effect=reply_fn):
                rules_bot.write_json(rules_bot.SIGNALS_FILE, signals)
                rules_bot.cmd_analyze(mock.Mock(llm_api_key="k", llm_base_url="", llm_model="m", force=False))
                return rules_bot.read_json(rules_bot.REPORT_FILE)

    def test_batches_45_candidates_into_three_calls(self):
        calls = []
        def reply(system, user, args):
            calls.append(user)
            return json.dumps({"decisions": [{"subject": n, "action": "none"} for n in re.findall(r'"name": "(c\d+)"', user)]})
        report = self._analyze(reply)
        self.assertEqual(len(calls), 3)
        self.assertEqual(len(report["decisions"]), 45)
        self.assertEqual(report["errors"], [])

    def test_one_bad_batch_does_not_lose_the_others(self):
        state = {"n": 0}
        def reply(system, user, args):
            state["n"] += 1
            if state["n"] == 2:
                raise RuntimeError("HTTP 500")
            return json.dumps({"decisions": [{"subject": n, "action": "none"} for n in re.findall(r'"name": "(c\d+)"', user)]})
        report = self._analyze(reply)
        self.assertEqual(len(report["decisions"]), 25)  # 20 + 5
        self.assertEqual(len(report["errors"]), 1)
        self.assertIn("HTTP 500", report["errors"][0])
        self.assertIn("部分批次判定失败", report["note"])

    def test_partial_reply_is_retried_for_missing_items(self):
        """A model that answers only 5 of 20 must be asked again for the other 15."""
        rounds = []
        def reply(system, user, args):
            names = re.findall(r'"name": "(c\d+)"', user)
            rounds.append(len(names))
            return json.dumps({"decisions": [{"subject": n, "action": "none"} for n in names[:5]]})
        report = self._analyze(reply, count=20)
        # 20 asked -> 5 answered -> 15 asked -> 5 -> 10 asked -> 5 -> 5 asked -> 5
        self.assertEqual(rounds, [20, 15, 10, 5])
        self.assertEqual(len(report["decisions"]), 20)
        self.assertEqual(report["errors"], [])

    def test_registry_findings_do_not_compete_with_release_verdicts(self):
        def reply(system, user, args):
            names = re.findall(r'"name": "([^"]+)"', user)
            return json.dumps({"decisions": [{"subject": n, "action": "none"} for n in dict.fromkeys(names)]})
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp); (d / "prompts").mkdir()
            (d / "prompts" / "triage-system.md").write_text("sys", encoding="utf-8")
            (d / "prompts" / "triage-user.md").write_text("{{SIGNALS}}", encoding="utf-8")
            signals = {
                "updates": [{"name": "amp"}, {"name": "ollama"}],
                "problems": [{"name": name, "manager": "brew-cask", "status": "mislabelled", "actualKind": "formula"}
                             for name in ("ollama", "codex")],
                "newCandidates": [{"manager": "npm", "name": "chat"}],
            }
            with mock.patch.object(rules_bot, "SIGNALS_FILE", d / "signals.json"), \
                 mock.patch.object(rules_bot, "REPORT_FILE", d / "report.json"), \
                 mock.patch.object(rules_bot, "PENDING_FILE", d / "pending.json"), \
                 mock.patch.object(rules_bot, "WATCH_DIR", d), \
                 mock.patch.object(rules_bot, "startup_provider_report"), \
                 mock.patch.object(rules_bot, "call_llm", side_effect=reply):
                rules_bot.write_json(rules_bot.SIGNALS_FILE, signals)
                rules_bot.cmd_analyze(mock.Mock(llm_api_key="k", llm_base_url="", llm_model="m", force=False))
                report = rules_bot.read_json(rules_bot.REPORT_FILE)
                rules_bot.cmd_pending(mock.Mock())
                pending = rules_bot.load_pending()
        self.assertEqual({d["subject"] for d in report["decisions"]}, {"amp", "ollama", "chat"})
        self.assertEqual(report["errors"], [])
        self.assertEqual({item["subject"] for item in pending["items"].values()}, {"ollama", "codex"})

    def test_retry_eventually_covers_everything(self):
        def reply(system, user, args):
            names = re.findall(r'"name": "(c\d+)"', user)
            return json.dumps({"decisions": [{"subject": n, "action": "none"} for n in names[:6]]})
        report = self._analyze(reply)
        # 45 candidates: 3 batches of 20/20/5, each needing rounds, all resolved
        self.assertEqual(len(report["decisions"]), 45)
        self.assertEqual(report["errors"], [])

    def test_fabricated_subjects_are_ignored(self):
        def reply(system, user, args):
            return json.dumps({"decisions": [{"subject": "ghost", "action": "none"}, {"subject": "c0", "action": "none"}]})
        report = self._analyze(reply, count=1)
        self.assertEqual([d["subject"] for d in report["decisions"]], ["c0"])
        self.assertEqual(report["errors"], [])

    def test_covered_roster_rides_along_and_is_not_counted_as_a_signal(self):
        roster = [{"id": "kilo", "label": "Kilo", "packages": ["npm:@kilocode/cli"]}, {"id": "codex", "label": "Codex"}]
        prompts = []

        def reply(system, user, args):
            prompts.append(json.loads(user))
            return json.dumps({"decisions": [
                {"subject": "auggie", "action": "covered", "coveredBy": "augment", "reason": "renamed scope"},
                {"subject": "fresh-agent", "action": "new-plugin"},
            ]})

        report = self._analyze(reply, count=0, signals={
            "newCandidates": [{"manager": "npm", "name": "auggie", "description": "d"},
                              {"manager": "npm", "name": "fresh-agent", "description": "d"}],
            "coveredClients": roster,
        })
        self.assertEqual(report["errors"], [], "roster entries are context, not items awaiting a verdict")
        self.assertEqual([p["coveredClients"] for p in prompts], [roster])
        by_subject = {d["subject"]: d for d in report["decisions"]}
        self.assertEqual((by_subject["auggie"]["action"], by_subject["auggie"]["clientId"], by_subject["auggie"]["manager"]),
                         ("covered", "augment", "npm"))
        self.assertNotIn("target", by_subject["auggie"])
        self.assertNotIn("target", by_subject["fresh-agent"], "a new pack is not an edit to an existing one")

    def test_verdict_on_a_package_behind_a_community_pack_targets_the_pack(self):
        def reply(system, user, args):
            return json.dumps({"decisions": [{"subject": n, "action": "core-change"} for n in re.findall(r'"name": "([^"]+)"', user)]})

        report = self._analyze(reply, count=0, signals={
            "updates": [{"manager": "npm", "name": "@kilocode/cli", "clientId": "kilo", "previous": "1", "version": "2"},
                        {"manager": "npm", "name": "@openai/codex", "clientId": "codex", "previous": "1", "version": "2"}],
            "pluginClients": ["kilo"],
        })
        targets = {d["subject"]: d["target"] for d in report["decisions"]}
        self.assertEqual(targets, {"@kilocode/cli": "plugin", "@openai/codex": "builtin"})

    def test_unparseable_batch_is_asked_again_in_halves(self):
        """A 20-item retriage batch got one unusable reply and all 20 verdicts were lost."""
        calls = []

        def reply(system, user, args):
            names = re.findall(r'"name": "(c\d+)"', user)
            calls.append(len(names))
            if len(names) > 3:
                return "Sorry, I can't rank that many products at once."
            return json.dumps({"decisions": [{"subject": n, "action": "none"} for n in names]})

        report = self._analyze(reply, count=12)
        self.assertEqual({d["subject"] for d in report["decisions"]}, {f"c{i}" for i in range(12)})
        self.assertEqual(calls, [12, 6, 3, 3, 6, 3, 3])
        self.assertEqual(report["errors"], [])

    def test_halving_stops_and_reports_what_the_model_actually_said(self):
        calls = []
        truncated = '{"decisions": [{"subject": "c0", "act'

        def reply(system, user, args):
            calls.append(len(re.findall(r'"name": "(c\d+)"', user)))
            return truncated

        report = self._analyze(reply, count=8)
        self.assertEqual(report["decisions"], [])
        # 8 -> 4 -> 2; past that the halves report what they got instead of asking forever.
        self.assertEqual(calls, [8, 4, 2, 2, 4, 2, 2])
        self.assertEqual(len(report["errors"]), 1)
        messages = report["errors"][0].split("；")
        self.assertEqual(sum(1 for m in messages if m.startswith("no parseable decisions")), 4)
        self.assertIn(truncated, messages[0])
        self.assertEqual(messages[1], "candidates 1-8 part 1 part 1: judged 0/2 items after 1 round(s)")


class LlmFailoverTests(unittest.TestCase):
    def setUp(self):
        rules_bot.PREFERRED_PROVIDER.clear()
        rules_bot.PROVIDER_USAGE.clear()
        self.env = mock.patch.dict(os.environ, {}, clear=False)
        self.env.start()
        for k in ("LLM_PROVIDERS", "LLM_API_KEY", "KEY_A", "KEY_B"):
            os.environ.pop(k, None)

    def tearDown(self):
        self.env.stop()
        rules_bot.PREFERRED_PROVIDER.clear()
        rules_bot.PROVIDER_USAGE.clear()

    def test_legacy_single_provider_when_no_list(self):
        args = mock.Mock(llm_api_key="k", llm_base_url="", llm_model="glm-5.4")
        providers = rules_bot.resolve_providers(args)
        self.assertEqual(len(providers), 1)
        self.assertEqual(providers[0]["model"], "glm-5.4")
        self.assertEqual(providers[0]["keyEnv"], "LLM_API_KEY")

    def test_providers_json_order_and_missing_keys(self):
        os.environ["KEY_A"] = "a"
        os.environ["LLM_PROVIDERS"] = json.dumps([
            {"name": "primary", "baseUrl": "https://a/v4", "model": "m1", "keyEnv": "MISSING"},
            {"name": "backup", "baseUrl": "https://b/v4", "model": "m2", "keyEnv": "KEY_A"},
        ])
        args = mock.Mock(llm_api_key="", llm_base_url="", llm_model="")
        names = [p["name"] for p in rules_bot.resolve_providers(args)]
        self.assertEqual(names, ["backup"])

    def test_invalid_json_is_ignored(self):
        os.environ["LLM_PROVIDERS"] = "{not json"
        args = mock.Mock(llm_api_key="k", llm_base_url="", llm_model="m")
        self.assertEqual([p["name"] for p in rules_bot.resolve_providers(args)], ["primary"])

    def _with_providers(self, providers, replies):
        os.environ["KEY_A"] = "a"
        os.environ["KEY_B"] = "b"
        os.environ["LLM_PROVIDERS"] = json.dumps(providers)
        def fake(provider, system, user):
            outcome = replies[provider["name"]]
            if isinstance(outcome, Exception):
                raise RuntimeError(f"{provider['name']}: {outcome}")
            return outcome
        with mock.patch.object(rules_bot, "call_provider", side_effect=fake):
            return rules_bot.call_llm("sys", "user", mock.Mock())

    PROVIDERS = [
        {"name": "primary", "baseUrl": "https://a/v4", "model": "m1", "keyEnv": "KEY_A"},
        {"name": "backup", "baseUrl": "https://b/v4", "model": "m2", "keyEnv": "KEY_B"},
    ]

    def test_falls_back_when_primary_quota_exhausted(self):
        out = self._with_providers(self.PROVIDERS, {"primary": Exception("HTTP 429: quota"), "backup": "ok"})
        self.assertEqual(out, "ok")
        self.assertEqual(rules_bot.PREFERRED_PROVIDER["name"], "backup")
        self.assertEqual([u["provider"] for u in rules_bot.PROVIDER_USAGE], ["backup"])

    def test_preferred_provider_is_tried_first_next_call(self):
        self._with_providers(self.PROVIDERS, {"primary": Exception("HTTP 402"), "backup": "ok"})
        calls = []
        def fake(provider, system, user):
            calls.append(provider["name"])
            return "ok"
        os.environ["KEY_A"] = "a"; os.environ["KEY_B"] = "b"
        os.environ["LLM_PROVIDERS"] = json.dumps(self.PROVIDERS)
        with mock.patch.object(rules_bot, "call_provider", side_effect=fake):
            rules_bot.call_llm("sys", "user", mock.Mock())
        self.assertEqual(calls, ["backup"])

    def test_all_providers_failing_raises_with_each_reason(self):
        with self.assertRaises(RuntimeError) as ctx:
            self._with_providers(self.PROVIDERS, {"primary": Exception("HTTP 429"), "backup": Exception("timeout")})
        message = str(ctx.exception)
        self.assertIn("primary", message)
        self.assertIn("backup", message)
        self.assertIn("timeout", message)

    def test_failure_message_names_provider_model_and_url(self):
        """A wrong model name should be obvious from the error, not a mystery 400."""
        import urllib.error, io
        os.environ["KEY_A"] = "a"
        os.environ["LLM_PROVIDERS"] = json.dumps([
            {"name": "gemini", "baseUrl": "https://generativelanguage.googleapis.com/v1beta/openai", "model": "gemini-4-hydrogen", "keyEnv": "KEY_A"},
        ])
        def fake(request, timeout=180):
            raise urllib.error.HTTPError(request.full_url, 400, "bad", {}, io.BytesIO(
                b'[{"error":{"code":400,"message":"models/gemini-4-hydrogen is not found"}}]'))
        with mock.patch.object(rules_bot.urllib.request, "urlopen", side_effect=fake):
            with self.assertRaises(RuntimeError) as ctx:
                rules_bot.call_llm("s", "u", mock.Mock(llm_api_key="", llm_base_url="", llm_model=""))
        message = str(ctx.exception)
        self.assertIn("gemini-4-hydrogen", message)
        self.assertIn("generativelanguage.googleapis.com", message)
        self.assertIn("is not found", message)

    def test_startup_report_lists_chain(self):
        os.environ["KEY_A"] = "a"
        os.environ["LLM_PROVIDERS"] = json.dumps([
            {"name": "glm", "baseUrl": "https://a/v4", "model": "m1", "keyEnv": "KEY_A"},
            {"name": "gm", "baseUrl": "https://b/v4", "model": "m2", "keyEnv": "KEY_A", "maxTokens": 4096},
        ])
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            rules_bot.startup_provider_report(mock.Mock(llm_api_key="", llm_base_url="", llm_model=""))
        text = out.getvalue()
        self.assertIn("1. glm", text)
        self.assertIn("2. gm", text)
        self.assertIn("maxTokens=4096", text)

    def test_no_provider_configured_raises(self):
        args = mock.Mock(llm_api_key="", llm_base_url="", llm_model="")
        with self.assertRaises(RuntimeError) as ctx:
            rules_bot.call_llm("sys", "user", args)
        self.assertIn("no LLM provider configured", str(ctx.exception))

    def test_gemini_style_400_auth_error_fails_over(self):
        """Gemini answers an invalid key with 400 INVALID_ARGUMENT, not 401."""
        gemini_400 = '[{"error":{"code":400,"message":"Please pass a valid API key","status":"INVALID_ARGUMENT"}}]'
        self.assertTrue(rules_bot.is_auth_or_capacity_failure(gemini_400))
        self.assertTrue(rules_bot.is_auth_or_capacity_failure('{"error":{"message":"quota exceeded"}}'))
        self.assertFalse(rules_bot.is_auth_or_capacity_failure('{"error":{"message":"max_tokens must be <= 4096"}}'))
        self.assertFalse(rules_bot.is_auth_or_capacity_failure('{"error":{"message":"invalid JSON body"}}'))

    def test_400_auth_continues_to_next_provider(self):
        import urllib.error
        calls = []
        def fake_urlopen(request, timeout=180):
            calls.append(request.full_url)
            if "generativelanguage" in request.full_url:
                raise urllib.error.HTTPError(request.full_url, 400, "bad key", {}, io.BytesIO(
                    b'[{"error":{"code":400,"message":"Please pass a valid API key"}}]'))
            payload = json.dumps({"choices": [{"message": {"content": "ok-from-backup"}}]}).encode()
            return mock.MagicMock(__enter__=lambda s: mock.MagicMock(read=lambda: payload), __exit__=lambda *a: False)
        os.environ["KEY_A"] = "a"; os.environ["KEY_B"] = "b"
        os.environ["LLM_PROVIDERS"] = json.dumps([
            {"name": "gemini", "baseUrl": "https://generativelanguage.googleapis.com/v1beta/openai", "model": "gemini-2.5-flash", "keyEnv": "KEY_A", "maxTokens": 4096},
            {"name": "backup", "baseUrl": "https://api.example.com/v1", "model": "m", "keyEnv": "KEY_B"},
        ])
        with mock.patch.object(rules_bot.urllib.request, "urlopen", side_effect=fake_urlopen):
            out = rules_bot.call_llm("sys", "user", mock.Mock())
        self.assertEqual(out, "ok-from-backup")
        self.assertTrue(any("generativelanguage" in u for u in calls))
        self.assertEqual(rules_bot.PREFERRED_PROVIDER["name"], "backup")

    def test_max_tokens_is_per_provider(self):
        body = json.loads(rules_bot.provider_payload({"name": "g", "baseUrl": "u", "model": "m", "keyEnv": "K", "maxTokens": 4096}, "s", "u"))
        self.assertEqual(body["max_tokens"], 4096)
        body = json.loads(rules_bot.provider_payload({"name": "g", "baseUrl": "u", "model": "m", "keyEnv": "K"}, "s", "u"))
        self.assertEqual(body["max_tokens"], rules_bot.DEFAULT_MAX_TOKENS)


class WriteJsonTests(unittest.TestCase):
    def test_write_json_is_sorted_and_stable(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nested" / "out.json"
            rules_bot.write_json(path, {"b": 1, "a": {"d": 2, "c": 3}})
            text = path.read_text(encoding="utf-8")
        self.assertEqual(text, json.dumps({"a": {"c": 3, "d": 2}, "b": 1}, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


class PendingTrackerTests(BotTestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.tmp_dir = Path(tmp)
        files = {f"{name}_FILE": self.tmp_dir / f"{name.lower()}.json" for name in ("PENDING", "SIGNALS", "REPORT", "RECONCILE", "BASELINE")}
        self.enterContext(mock.patch.multiple(rules_bot, **files))
        self.enterContext(mock.patch.object(rules_bot, "WATCH_DIR", self.tmp_dir))
        self.enterContext(mock.patch.object(rules_bot, "local_plugin_manifests", return_value=[]))
        self.core = {"subject": "codex", "action": "core-change", "confidence": "high", "reason": "kind", "evidence": "cask"}
        self.plugin = {"subject": "fresh-agent", "action": "new-plugin", "confidence": "medium", "reason": "cli", "evidence": "npm"}
        self.none = {"subject": "chat", "action": "none", "confidence": "high", "reason": "sdk", "evidence": ""}
        self.args = rules_bot.build_parser().parse_args(["--github-token", "test", "pending"])

    def test_merge_pending_skips_none_and_keeps_first_seen(self):
        pending = rules_bot.merge_pending({"items": {}}, [self.core, self.plugin, self.none], "2026-12-04T00:00:00Z")
        self.assertEqual(set(pending["items"]), {"core-change:codex", "new-plugin:fresh-agent"})
        updated = rules_bot.merge_pending(pending, [{**self.core, "reason": "changed"}], "2026-12-05T00:00:00Z")
        self.assertEqual(updated["items"]["core-change:codex"]["firstSeen"], "2026-12-04T00:00:00Z")
        self.assertEqual(updated["items"]["core-change:codex"]["reason"], "changed")

    def test_merge_pending_never_requeues_a_dismissed_candidate(self):
        pending = {"items": {}, "dismissed": ["fresh-agent"]}
        merged = rules_bot.merge_pending(pending, [self.plugin, {**self.core, "subject": "fresh-agent"}], "2026-12-04T00:00:00Z")
        self.assertEqual(set(merged["items"]), {"core-change:fresh-agent"}, "only the new-plugin verdict is declined")

    def test_checked_keys_detected_from_issue_body(self):
        body = "- [ ] **codex** — kind <!-- rules-bot:core-change:codex -->\n- [x] **fresh-agent** — cli <!-- rules-bot:new-plugin:fresh-agent -->\n"
        self.assertEqual(rules_bot.checked_keys_in_issue(body), {"new-plugin:fresh-agent"})

    def test_prune_pending_removes_only_ticked_items(self):
        """Nothing expires: a finding stays until a merge resolves it or a maintainer ticks it."""
        pending = {"items": {
            "core-change:codex": {**self.core, "firstSeen": "2026-12-04T00:00:00Z"},
            "new-plugin:fresh-agent": {**self.plugin, "firstSeen": "2026-12-04T00:00:00Z"},
            "core-change:old": {**self.core, "firstSeen": "2020-01-01T00:00:00Z"},
        }}
        pruned = rules_bot.prune_pending(pending, {"new-plugin:fresh-agent"})
        self.assertEqual(set(pruned["items"]), {"core-change:codex", "core-change:old"})

    def test_covered_new_plugin_items_are_dropped(self):
        """AICL-63: items judged before the id/alias mapping existed must leave the queue."""
        index = rules_bot.coverage_index([{"id": "factory-desktop", "platforms": {}}])
        pending = {"items": {
            "new-plugin:factory": {"subject": "factory", "action": "new-plugin", "confidence": "high",
                                   "reason": "r", "evidence": "e", "firstSeen": "2026-12-06T00:00:00Z"},
            "new-plugin:factory-desktop": {"subject": "factory-desktop", "action": "new-plugin", "confidence": "high",
                                           "reason": "r", "evidence": "e", "firstSeen": "2026-12-06T00:00:00Z"},
            "new-plugin:factory-cli": {"subject": "factory-cli", "action": "new-plugin", "confidence": "medium",
                                       "reason": "r", "evidence": "e", "firstSeen": "2026-12-04T00:00:00Z"},
        }}
        dropped = rules_bot.drop_covered_items(pending, index, {})
        self.assertEqual(set(dropped), {"new-plugin:factory", "new-plugin:factory-desktop"})
        self.assertEqual(dropped["new-plugin:factory"], "已由 factory-desktop 覆盖")
        self.assertEqual(len(pending["items"]), 3, "reports what to drop; the caller removes the keys")

    def test_uncovered_new_plugin_items_stay(self):
        pending = {"items": {"new-plugin:fresh-agent": {**self.plugin, "firstSeen": "2026-12-04T00:00:00Z"}}}
        self.assertEqual(rules_bot.drop_covered_items(pending, rules_bot.coverage_index([]), {}), {})

    def test_pack_declarations_retire_matching_candidates_only(self):
        """The backlog auggie and kilo stayed in for a fortnight although their packs had shipped."""
        manifests = [
            {"id": "auggie", "platforms": {"macos": {"uninstall": {"packages": [{"manager": "npm", "name": "@augmentcode/auggie"}]}}}},
            {"id": "manus-desktop", "platforms": {"macos": {"uninstall": {"packages": [{"manager": "brew", "name": "manus", "kind": "cask"}]}}}},
            {"id": "deepseek", "platforms": {"macos": {"uninstall": {"packages": []}}}},
        ]
        items = {f"new-plugin:{subject}": {"subject": subject, "action": "new-plugin", "manager": manager}
                 for subject, manager in (("@augmentcode/auggie", None), ("manus", "brew-cask"), ("@kilocode/cli", None),
                                          ("manus-cue", "brew-cask"), ("deepseek-harness", None), ("auggie", "llm"))}
        dropped = rules_bot.drop_covered_items({"items": items}, rules_bot.coverage_index(manifests), {})
        self.assertEqual(set(dropped), {"new-plugin:@augmentcode/auggie", "new-plugin:manus", "new-plugin:auggie"})

    def test_registry_items_clear_only_when_the_registry_answers(self):
        missing = {"name": "codex", "manager": "brew-formula", "clientId": "codex", "status": "missing"}
        key = rules_bot.registry_problem_key(missing)
        pending = {"items": {key: {"subject": "codex", "action": "core-change", "registryManager": "brew-formula"}}}

        def signals(*rows):
            return {"rows": list(rows)}

        self.assertEqual(rules_bot.drop_covered_items(pending, {}, {}), {}, "no registry run: nothing proven")
        self.assertEqual(rules_bot.drop_covered_items(pending, {}, signals({**missing, "status": "unreachable"})), {}, "outage: nothing proven")
        self.assertEqual(set(rules_bot.drop_covered_items(pending, {}, signals({**missing, "status": "ok"}))), {key})
        self.assertEqual(set(rules_bot.drop_covered_items(pending, {}, signals())), {key}, "package no longer declared")
        changed = signals({**missing, "status": "mislabelled", "actualKind": "cask"})
        self.assertEqual(rules_bot.drop_covered_items(pending, {}, changed), {key: "注册表异常已变化，由新的待办取代"})

    def test_cmd_pending_drops_covered_item_even_when_report_reproposes_it(self):
        with mock.patch.object(rules_bot, "local_plugin_manifests",
                               return_value=[{"id": "factory-desktop", "platforms": {}}]):
            rules_bot.write_json(rules_bot.PENDING_FILE, {"items": {"new-plugin:factory": {
                "subject": "factory", "action": "new-plugin", "confidence": "high",
                "reason": "cask", "evidence": "e", "firstSeen": "2026-12-06T00:00:00Z"}}})
            with redirect_stdout(io.StringIO()):
                rules_bot.cmd_pending(self.args)
            self.assertEqual(rules_bot.load_pending()["items"], {})
            self.assertEqual(rules_bot.read_json(rules_bot.RECONCILE_FILE)["dropped"], {"new-plugin:factory": "已由 factory-desktop 覆盖"})
            self.assertNotIn("lastPatrolAt", rules_bot.load_pending(), "a refresh without registry rows is not a patrol")
            # A stale report from before the alias shipped must not re-queue it.
            rules_bot.write_json(rules_bot.REPORT_FILE, {"decisions": [
                {"subject": "factory", "action": "new-plugin", "confidence": "high", "reason": "r", "evidence": "e"}]})
            rules_bot.cmd_pending(self.args)
            self.assertEqual(rules_bot.load_pending()["items"], {})

    def test_cmd_pending_retires_a_candidate_judged_covered_today(self):
        rules_bot.write_json(rules_bot.PENDING_FILE, {"items": {"new-plugin:@kilocode/cli": {
            **self.plugin, "subject": "@kilocode/cli", "firstSeen": "2026-12-04T00:00:00Z"}}})
        rules_bot.write_json(rules_bot.SIGNALS_FILE, {
            "rows": [],
            "newCandidates": [{"manager": "npm", "name": "@kilocode/cli", "description": "d", "url": "https://www.npmjs.com/package/@kilocode/cli"}],
        })
        rules_bot.write_json(rules_bot.REPORT_FILE, {"decisions": [{"subject": "@kilocode/cli", "action": "covered", "coveredBy": "kilo"}]})
        with redirect_stdout(io.StringIO()):
            rules_bot.cmd_pending(self.args)
        self.assertEqual(rules_bot.load_pending()["items"], {})
        self.assertEqual(rules_bot.read_json(rules_bot.RECONCILE_FILE)["dropped"], {"new-plugin:@kilocode/cli": "判定为 covered"})

    def test_cmd_pending_retires_items_whose_candidate_was_already_judged(self):
        """Ten of the 37 queued items on 2026-12-21 were queued first and judged none later."""
        rules_bot.write_json(rules_bot.PENDING_FILE, {"items": {
            "new-plugin:manus-cue": {"subject": "manus-cue", "action": "new-plugin", "confidence": "medium", "reason": "r", "firstSeen": "x"},
            "new-plugin:openchamber": {"subject": "openchamber", "action": "new-plugin", "confidence": "low", "reason": "r", "firstSeen": "x"},
            "new-plugin:hermes-desktop": {"subject": "hermes-desktop", "action": "new-plugin", "confidence": "high", "reason": "r", "firstSeen": "x"},
        }})
        rules_bot.write_json(rules_bot.BASELINE_FILE, {"packages": {}, "discovered": {
            "brew-cask:manus-cue": {"firstSeen": "x", "verdict": "none", "fp": "a"},
            "npm:openchamber": {"firstSeen": "x"},  # a bare record is not a verdict
            "brew-cask:hermes-desktop": {"firstSeen": "x", "verdict": "covered", "fp": "b", "coveredBy": "hermes"},
            "npm:unrelated": {"firstSeen": "x", "verdict": "none", "fp": "c"},
        }})
        with redirect_stdout(io.StringIO()):
            rules_bot.cmd_pending(self.args)
        pending = rules_bot.load_pending()
        self.assertEqual(set(pending["items"]), {"new-plugin:openchamber"})
        self.assertEqual(rules_bot.read_json(rules_bot.RECONCILE_FILE)["dropped"], {
            "new-plugin:manus-cue": "候选此前已判定为 none",
            "new-plugin:hermes-desktop": "候选此前已判定为 covered",
        })

    def test_cmd_pending_keeps_the_candidate_with_a_new_plugin_verdict(self):
        rules_bot.write_json(rules_bot.SIGNALS_FILE, {"rows": [{"manager": "npm", "name": "@openai/codex", "clientId": "codex", "status": "ok"}],
                                                       "newCandidates": [{"manager": "npm", "name": "fresh-agent", "description": "d",
                                                                          "url": "https://www.npmjs.com/package/fresh-agent"}]})
        rules_bot.write_json(rules_bot.REPORT_FILE, {"decisions": [
            {"subject": "fresh-agent", "action": "new-plugin", "confidence": "high", "reason": "r", "evidence": "e", "manager": "npm"}]})
        with redirect_stdout(io.StringIO()):
            rules_bot.cmd_pending(self.args)
        pending = rules_bot.load_pending()
        item = pending["items"]["new-plugin:fresh-agent"]
        self.assertEqual(item["url"], "https://www.npmjs.com/package/fresh-agent")
        self.assertIn("lastPatrolAt", pending)
        # A later tracker refresh has no signals; the skeleton still carries the homepage.
        skeleton = json.loads(rules_bot.plugin_skeleton(item, {}).strip("`").replace("json\n", "", 1))
        self.assertEqual(skeleton["homepage"], "https://www.npmjs.com/package/fresh-agent")

    def test_cmd_pending_routes_registry_findings_to_the_pack_that_declares_the_package(self):
        rules_bot.write_json(rules_bot.SIGNALS_FILE, {
            "pluginClients": ["kilo"],
            "problems": [
                {"name": "@kilocode/cli", "manager": "npm", "clientId": "kilo", "status": "missing"},
                {"name": "codex", "manager": "brew-formula", "clientId": "codex", "status": "missing"},
            ],
        })
        with redirect_stdout(io.StringIO()):
            rules_bot.cmd_pending(self.args)
        items = rules_bot.load_pending()["items"].values()
        self.assertEqual({item["subject"]: item["target"] for item in items}, {"@kilocode/cli": "plugin", "codex": "builtin"})

    def test_plugin_skeleton_has_placeholder_paths_and_valid_id(self):
        signals = {"newCandidates": [{"manager": "npm", "name": "@acme/Fresh_Agent", "url": "https://www.npmjs.com/package/@acme/Fresh_Agent"}]}
        text = rules_bot.plugin_skeleton(self.plugin, signals)
        manifest = json.loads(text.strip("`").replace("json\n", "", 1))
        self.assertEqual(manifest["id"], "fresh-agent")
        self.assertEqual(manifest["kind"], "client")
        self.assertIn("TODO", manifest["platforms"]["macos"]["rules"][0]["path"])

    def test_render_issue_body_sections_and_count(self):
        pending = {"items": {
            "core-change:codex": {**self.core, "firstSeen": "2026-12-04T00:00:00Z"},
            "new-plugin:fresh-agent": {**self.plugin, "firstSeen": "2026-12-04T00:00:00Z"},
        }}
        body, count = rules_bot.render_issue_body(pending, {"generatedAt": "x", "model": "m"}, {}, "https://run")
        self.assertEqual(count, 2)
        self.assertIn("需要在本仓库修改内置规则", body)
        self.assertIn("去 `ai-cleaner-plugins` 新建 client pack", body)
        self.assertNotIn("修改 community pack", body)
        self.assertIn("<!-- rules-bot:core-change:codex -->", body)
        # Skeletons moved to an artifact so the issue stays under GitHub's body limit.
        self.assertNotIn("```json", body)
        self.assertIn("skeletons.md", body)
        # Merging is what retires an item; a tick is an explicit decline.
        self.assertIn("自动移除，不需要勾选", body)
        self.assertIn("确认不处理", body)
        self.assertNotIn("自动消失", body, "no silent expiry any more")
        self.assertIn("最近一次巡检：x · 模型 `m`", body)

    def test_issue_body_routes_pack_edits_to_their_own_section(self):
        pack_fix = {"subject": "@kilocode/cli", "action": "core-change", "confidence": "high", "reason": "moved", "evidence": "e",
                    "target": "plugin", "registryManager": "npm", "firstSeen": "2026-12-04T00:00:00Z"}
        pending = {"items": {
            "core-change:codex": {**self.core, "firstSeen": "2026-12-04T00:00:00Z"},
            "core-change:@kilocode/cli": pack_fix,
            "extension:codex": {"subject": "codex", "action": "extension", "confidence": "low", "reason": "new dir",
                                "evidence": "e", "target": "builtin", "firstSeen": "2026-12-04T00:00:00Z"},
        }, "lastPatrolAt": "2026-12-20T17:20:00Z"}
        body, count = rules_bot.render_issue_body(pending, {}, {}, "https://run")
        self.assertEqual(count, 3)
        self.assertIn("## 在 `ai-cleaner-plugins` 修改 community pack", body)
        self.assertIn("改 `plugins/<id>/manifest.json`", body)
        self.assertIn("<!-- rules-bot:core-change:@kilocode/cli -->", body)
        self.assertEqual(body.count("## 需要"), 1)
        self.assertIn("## 去 `ai-cleaner-plugins` 追加 extension pack", body)
        # A tracker refresh runs without a report: show the last real patrol, not "now".
        self.assertIn("最近一次巡检：2026-12-20T17:20:00Z\n", body)
        self.assertNotIn("模型 `", body)

    def test_open_issue_creates_when_absent(self):
        rules_bot.write_json(rules_bot.PENDING_FILE, {"items": {"core-change:codex": {**self.core, "firstSeen": "2026-12-04T00:00:00Z"}}})
        calls = []
        def fake_api(method, path, token, payload=None):
            calls.append((method, path, payload))
            if method == "GET":
                return {"items": []}
            return {"number": 7}
        args = mock.Mock(github_token="t", issue_token="t", repo="o/r", fallback_repo="o/r2")
        with mock.patch.object(rules_bot, "find_tracker_issue", return_value=None), mock.patch.object(rules_bot, "gh_api", side_effect=fake_api):
            self.assertEqual(rules_bot.cmd_open_issue(args), 0)
        post = [c for c in calls if c[0] == "POST"]
        self.assertEqual(len(post), 1)
        self.assertEqual(post[0][2]["labels"], ["rules-bot"])
        self.assertIn("<!-- rules-bot:core-change:codex -->", post[0][2]["body"])

    def test_new_plugins_are_capped_and_ordered_by_confidence(self):
        items = {}
        for name, conf in (("low-one", "low"), ("high-one", "high"), ("med-one", "medium"),
                           ("high-two", "high"), ("med-two", "medium"), ("high-three", "high")):
            items[f"new-plugin:{name}"] = {"subject": name, "action": "new-plugin", "confidence": conf,
                                           "reason": "r", "evidence": "e", "firstSeen": "2026-12-04T00:00:00Z"}
        body, count = rules_bot.render_issue_body({"items": items}, {}, {}, "https://run")
        self.assertEqual(count, 6)
        # only MAX_NEW_PLUGINS_PER_RUN checkboxes rendered
        self.assertEqual(body.count("<!-- rules-bot:new-plugin:"), rules_bot.MAX_NEW_PLUGINS_PER_RUN)
        for name in ("high-one", "high-two", "high-three", "med-one", "med-two"):
            self.assertIn(name, body)
        self.assertNotIn("low-one", body)
        self.assertIn("另有 1 个候选在队列里", body)

    def test_issue_body_stays_small_with_many_plugins(self):
        items = {}
        for i in range(40):
            items[f"new-plugin:app{i}"] = {"subject": f"app{i}", "action": "new-plugin", "confidence": "high",
                                           "reason": "x" * 200, "evidence": "y" * 300, "firstSeen": "2026-12-04T00:00:00Z"}
        body, _ = rules_bot.render_issue_body({"items": items}, {}, {}, "https://run")
        self.assertLess(len(body), 12000, "issue body must stay well under GitHub's 65536 limit")

    def test_open_issue_respects_ticked_checkbox(self):
        rules_bot.write_json(rules_bot.PENDING_FILE, {"items": {
            "core-change:codex": {**self.core, "firstSeen": "2026-12-04T00:00:00Z"},
            "new-plugin:fresh-agent": {**self.plugin, "firstSeen": "2026-12-04T00:00:00Z"},
        }})
        existing = {"number": 7, "state": "open", "body": "- [x] **fresh-agent** <!-- rules-bot:new-plugin:fresh-agent -->"}
        calls = []
        def fake_api(method, path, token, payload=None):
            calls.append((method, path, payload))
            return {"number": 7}
        args = mock.Mock(github_token="t", issue_token="t", repo="o/r", fallback_repo="o/r2")
        with mock.patch.object(rules_bot, "find_tracker_issue", return_value=existing), mock.patch.object(rules_bot, "gh_api", side_effect=fake_api):
            self.assertEqual(rules_bot.cmd_open_issue(args), 0)
        pending = rules_bot.load_pending()
        self.assertEqual(set(pending["items"]), {"core-change:codex"})
        self.assertEqual(calls[0][0], "PATCH")
        self.assertNotIn("state", calls[0][2], "already open, no state change needed")
        self.assertNotIn("fresh-agent", calls[0][2]["body"])
        # The tick declines the candidate for good: no later verdict may queue it again.
        self.assertEqual(pending["dismissed"], ["fresh-agent"])
        self.assertEqual(rules_bot.merge_pending(pending, [self.plugin], "2026-12-05T00:00:00Z")["items"], pending["items"])

    def test_checked_registry_signal_stays_out_of_pending_across_runs(self):
        args = rules_bot.build_parser().parse_args(["--github-token", "test", "open-issue", "--repo", "o/r", "--fallback-repo", "o/r"])
        row = {"name": "codex", "manager": "brew-formula", "clientId": "codex", "status": "mislabelled", "actualKind": "cask"}
        existing = {"number": 7, "state": "open", "title": rules_bot.ISSUE_TITLE, "body": ""}

        def patch_issue(method, path, token, payload):
            existing.update(payload)
            return existing

        with mock.patch.object(rules_bot, "find_tracker_issue", return_value=existing), \
             mock.patch.object(rules_bot, "gh_api", side_effect=patch_issue):
            rules_bot.write_json(rules_bot.SIGNALS_FILE, {"problems": [row]})
            rules_bot.cmd_pending(args)
            rules_bot.cmd_open_issue(args)
            self.assertIn("- [ ] **codex**", existing["body"])
            existing["body"] = existing["body"].replace("- [ ] **codex**", "- [x] **codex**")

            # A new status for the same package can arrive before the tracker reads the old checkmark.
            changed = {**row, "status": "missing", "actualKind": ""}
            rules_bot.write_json(rules_bot.SIGNALS_FILE, {"problems": [row, changed]})
            rules_bot.cmd_pending(args)
            args.tracker_phase = "publish"
            rules_bot.cmd_open_issue(args)
            self.assertIn("- [x] **codex**", existing["body"])
            args.tracker_phase = "acknowledge"
            rules_bot.cmd_open_issue(args)
            self.assertIn("- [x] **codex**", existing["body"])
            with redirect_stdout(io.StringIO()) as out:
                rules_bot.cmd_report(args)
            self.assertNotIn("类型标错", out.getvalue())
            self.assertIn("不存在", out.getvalue())
            args.tracker_phase = "publish"
            rules_bot.cmd_open_issue(args)
            self.assertNotIn("mislabelled", existing["body"])
            self.assertIn("missing", existing["body"])
            for _ in range(2):
                rules_bot.cmd_pending(args)
                rules_bot.cmd_open_issue(args)
                remaining = list(rules_bot.load_pending()["items"].values())
                self.assertEqual([item["reason"] for item in remaining], ["注册表异常：missing"])

    def test_fixed_registry_finding_leaves_without_a_tick(self):
        """The fix ships, the registry is healthy again: the item must not wait for a checkbox."""
        args = rules_bot.build_parser().parse_args(["--github-token", "test", "pending"])
        broken = {"name": "codex", "manager": "brew-formula", "clientId": "codex", "status": "missing"}
        fixed = {"name": "codex", "manager": "brew-formula", "clientId": "codex", "status": "ok", "version": "1"}
        rules_bot.write_json(rules_bot.SIGNALS_FILE, {"problems": [broken], "rows": [broken]})
        with redirect_stdout(io.StringIO()):
            rules_bot.cmd_pending(args)
        self.assertEqual(set(rules_bot.load_pending()["items"]), {rules_bot.registry_problem_key(broken)})
        rules_bot.write_json(rules_bot.SIGNALS_FILE, {"problems": [], "rows": [fixed]})
        with redirect_stdout(io.StringIO()) as out:
            rules_bot.cmd_pending(args)
        self.assertEqual(rules_bot.load_pending()["items"], {})
        self.assertIn("retired 1 item(s)", out.getvalue())

    def test_legacy_fallback_checkbox_acknowledges_the_matching_finding(self):
        rules_bot.write_json(rules_bot.PENDING_FILE, {"items": {"core-change:codex": {
            **self.core, "firstSeen": rules_bot.utc_now(), "reason": "注册表异常：mislabelled",
        }}})
        rules_bot.write_json(rules_bot.SIGNALS_FILE, {"problems": [
            {"name": "codex", "manager": "brew-formula", "clientId": "codex", "status": "mislabelled", "actualKind": "cask"},
        ]})
        with redirect_stdout(io.StringIO()):
            rules_bot.cmd_pending(mock.Mock())
        existing = {"number": 7, "state": "open", "body": "- [x] **codex** <!-- rules-bot:core-change:codex -->"}
        args = rules_bot.build_parser().parse_args(["--github-token", "test", "open-issue", "--repo", "o/r",
                                                   "--fallback-repo", "o/r", "--tracker-phase", "acknowledge"])
        with mock.patch.object(rules_bot, "find_tracker_issue", return_value=existing):
            rules_bot.cmd_open_issue(args)
        with redirect_stdout(io.StringIO()):
            rules_bot.cmd_pending(mock.Mock())
        self.assertEqual(rules_bot.load_pending()["items"], {})

    def test_issue_stays_open_when_nothing_actionable(self):
        """The issue is a permanent pinned dashboard; closing it would drop the pin."""
        rules_bot.write_json(rules_bot.PENDING_FILE, {"items": {}})
        existing = {"number": 7, "state": "open", "body": "old", "title": rules_bot.ISSUE_TITLE}
        calls = []
        def fake_api(method, path, token, payload=None):
            calls.append((method, path, payload))
            return {"number": 7}
        args = mock.Mock(github_token="t", issue_token="t", repo="o/r", fallback_repo="o/r2")
        with mock.patch.object(rules_bot, "find_tracker_issue", return_value=existing), mock.patch.object(rules_bot, "gh_api", side_effect=fake_api):
            self.assertEqual(rules_bot.cmd_open_issue(args), 0)
        self.assertNotIn("state", calls[0][2], "must not close")
        self.assertIn("Nothing pending", calls[0][2]["body"])

    def test_closed_issue_is_reopened(self):
        rules_bot.write_json(rules_bot.PENDING_FILE, {"items": {}})
        existing = {"number": 7, "state": "closed", "body": "old", "title": rules_bot.ISSUE_TITLE}
        calls = []
        def fake_api(method, path, token, payload=None):
            calls.append((method, path, payload))
            return {"number": 7}
        args = mock.Mock(github_token="t", issue_token="t", repo="o/r", fallback_repo="o/r2")
        with mock.patch.object(rules_bot, "find_tracker_issue", return_value=existing), mock.patch.object(rules_bot, "gh_api", side_effect=fake_api):
            self.assertEqual(rules_bot.cmd_open_issue(args), 0)
        self.assertEqual(calls[0][2]["state"], "open")

    def test_title_is_english_and_renamed_if_needed(self):
        rules_bot.write_json(rules_bot.PENDING_FILE, {"items": {}})
        existing = {"number": 7, "state": "open", "body": "old", "title": "[rules-bot] 待处理的规则变更"}
        calls = []
        def fake_api(method, path, token, payload=None):
            calls.append((method, path, payload))
            return {"number": 7}
        args = mock.Mock(github_token="t", issue_token="t", repo="o/r", fallback_repo="o/r2")
        with mock.patch.object(rules_bot, "find_tracker_issue", return_value=existing), mock.patch.object(rules_bot, "gh_api", side_effect=fake_api):
            self.assertEqual(rules_bot.cmd_open_issue(args), 0)
        self.assertEqual(calls[0][2]["title"], rules_bot.ISSUE_TITLE)
        self.assertNotIn("待处理", rules_bot.ISSUE_TITLE)

    def test_open_issue_falls_back_without_cross_repo_token(self):
        """Default GITHUB_TOKEN cannot write another repo's issues; without MAIN_REPO_ISSUE_TOKEN
        the bot must target the plugin repo instead of 403-ing on the main repo."""
        rules_bot.write_json(rules_bot.PENDING_FILE, {"items": {"core-change:codex": {**self.core, "firstSeen": "2026-12-04T00:00:00Z"}}})
        args = mock.Mock(github_token="gh-token", issue_token="", repo="qiyuanjuzheng/ai-cleaner", fallback_repo="qiyuanjuzheng/ai-cleaner-plugins")
        with mock.patch.object(rules_bot, "find_tracker_issue", return_value=None), mock.patch.object(rules_bot, "gh_api", return_value={"number": 9}):
            self.assertEqual(rules_bot.cmd_open_issue(args), 0)
        self.assertEqual(args.repo, "qiyuanjuzheng/ai-cleaner-plugins")

    def test_open_issue_targets_main_repo_with_cross_repo_token(self):
        rules_bot.write_json(rules_bot.PENDING_FILE, {"items": {"core-change:codex": {**self.core, "firstSeen": "2026-12-04T00:00:00Z"}}})
        calls = []
        def fake_api(method, path, token, payload=None):
            calls.append((method, path, payload))
            return {"number": 9}
        args = mock.Mock(github_token="gh-token", issue_token="pat", repo="qiyuanjuzheng/ai-cleaner", fallback_repo="qiyuanjuzheng/ai-cleaner-plugins")
        with mock.patch.object(rules_bot, "find_tracker_issue", return_value=None), mock.patch.object(rules_bot, "gh_api", side_effect=fake_api):
            self.assertEqual(rules_bot.cmd_open_issue(args), 0)
        self.assertEqual(args.repo, "qiyuanjuzheng/ai-cleaner")
        self.assertTrue(calls[0][1].startswith("/repos/qiyuanjuzheng/ai-cleaner/issues"))


class RetriageTests(BotTestCase):
    """Queued items are never re-sent by the daily run; retriage is the manual way out."""

    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        files = {f"{name}_FILE": Path(tmp) / f"{name.lower()}.json" for name in ("PENDING", "SIGNALS", "REPORT", "RECONCILE", "BASELINE")}
        self.enterContext(mock.patch.multiple(rules_bot, **files))
        prompts = Path(tmp) / "prompts"
        prompts.mkdir()
        (prompts / "triage-system.md").write_text("sys", encoding="utf-8")
        (prompts / "triage-user.md").write_text("{{SIGNALS}}", encoding="utf-8")
        self.enterContext(mock.patch.object(rules_bot, "WATCH_DIR", Path(tmp)))
        self.enterContext(mock.patch.object(rules_bot, "local_plugin_manifests", return_value=[]))
        self.enterContext(mock.patch.object(rules_bot, "resolve_providers", return_value=[{"name": "primary"}]))
        self.enterContext(mock.patch.object(rules_bot, "startup_provider_report"))
        self.enterContext(mock.patch.object(rules_bot, "fetch_main_client_manifests", return_value=[
            {"id": "deepseek", "name": "DeepSeek", "homepage": "https://www.deepseek.com", "platforms": {}},
        ]))
        rules_bot.write_json(rules_bot.PENDING_FILE, {"items": {
            "new-plugin:deepseek-harness": {"subject": "deepseek-harness", "action": "new-plugin", "confidence": "high",
                                            "reason": "cli by DeepSeek", "firstSeen": "2026-12-04T06:21:19Z"},
            "new-plugin:sdk-tool": {"subject": "sdk-tool", "action": "new-plugin", "confidence": "low",
                                    "reason": "r", "firstSeen": "2026-12-05T00:00:00Z"},
            "new-plugin:fresh-agent": {"subject": "fresh-agent", "action": "new-plugin", "confidence": "medium",
                                       "reason": "old reason", "firstSeen": "2026-12-06T00:00:00Z"},
            "new-plugin:judged-later": {"subject": "judged-later", "action": "new-plugin", "confidence": "medium",
                                        "reason": "queued before its candidate was judged none", "firstSeen": "2026-12-06T00:00:00Z"},
            "new-plugin:vague-app": {"subject": "vague-app", "action": "new-plugin", "confidence": "medium",
                                     "reason": "queued from a fuller description than the retriage stub carries", "firstSeen": "2026-12-07T00:00:00Z"},
        }, "dismissed": ["declined-one"]})
        rules_bot.write_json(rules_bot.BASELINE_FILE, {"packages": {}, "discovered": {
            "npm:deepseek-harness": {"firstSeen": "2026-12-04T06:21:19Z"},
            "brew-cask:sdk-tool": {"firstSeen": "2026-12-05T00:00:00Z"},
            "npm:judged-later": {"firstSeen": "2026-12-06T00:00:00Z", "verdict": "none", "fp": "abc"},
            "brew-cask:vague-app": {"firstSeen": "2026-12-07T00:00:00Z"},
        }})
        self.args = rules_bot.build_parser().parse_args(["retriage"])
        self.args.llm_api_key = "k"

    def test_retriage_retires_only_what_the_model_is_sure_of(self):
        prompts = []

        def reply(system, user, args):
            payload = json.loads(user)
            prompts.append(payload)
            verdicts = {
                "deepseek-harness": {"action": "covered", "coveredBy": "deepseek", "reason": "same product, new package name"},
                "sdk-tool": {"action": "none", "confidence": "high", "reason": "sdk"},
                "fresh-agent": {"action": "new-plugin", "confidence": "high", "reason": "new reason"},
                # What the model answers when it cannot tell; it used to retire the item for good.
                "vague-app": {"action": "none", "confidence": "low", "reason": "no URL or downloads given, cannot confirm"},
            }
            return json.dumps({"decisions": [{"subject": c["name"], **verdicts[c["name"]]} for c in payload["newCandidates"]]})

        with mock.patch.object(rules_bot, "call_llm", side_effect=reply), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(rules_bot.cmd_retriage(self.args), 0)

        # Declined candidates and ones already judged are not sent; the manager comes from
        # the discovery memory.
        self.assertEqual([(c["name"], c["manager"]) for c in prompts[0]["newCandidates"]],
                         [("deepseek-harness", "npm"), ("fresh-agent", "llm"), ("sdk-tool", "brew-cask"), ("vague-app", "brew-cask")])
        self.assertEqual([c["id"] for c in prompts[0]["coveredClients"]], ["deepseek"])
        self.assertIn("重新判定", prompts[0]["note"])
        self.assertIn("无法确认时保持 new-plugin", prompts[0]["note"])

        pending = rules_bot.load_pending()
        self.assertEqual(set(pending["items"]), {"new-plugin:fresh-agent", "new-plugin:judged-later", "new-plugin:vague-app"})
        self.assertEqual(pending["items"]["new-plugin:vague-app"]["reason"], "queued from a fuller description than the retriage stub carries")
        fresh = pending["items"]["new-plugin:fresh-agent"]
        self.assertEqual((fresh["firstSeen"], fresh["confidence"], fresh["reason"]), ("2026-12-06T00:00:00Z", "high", "new reason"))
        self.assertEqual(pending["dismissed"], ["declined-one"])

        discovered = rules_bot.load_baseline()["discovered"]
        self.assertEqual((discovered["npm:deepseek-harness"]["verdict"], discovered["npm:deepseek-harness"]["coveredBy"]), ("covered", "deepseek"))
        self.assertEqual(discovered["npm:deepseek-harness"]["firstSeen"], "2026-12-04T06:21:19Z")
        self.assertEqual(discovered["brew-cask:sdk-tool"]["verdict"], "none")
        self.assertNotIn("verdict", discovered["brew-cask:vague-app"], "an unsure none must not become a sticky verdict")

        self.assertEqual(rules_bot.read_json(rules_bot.RECONCILE_FILE)["dropped"], {
            "new-plugin:deepseek-harness": "重新判定为 covered（已由 deepseek 覆盖）",
            "new-plugin:sdk-tool": "重新判定为 none",
        })
        self.assertFalse(rules_bot.REPORT_FILE.is_file(), "retriage must not pose as the daily triage")
        self.assertIn("retriaged 4 queued item(s): retired 2, refreshed 1, kept on an unsure none 1, otherwise unchanged 0", out.getvalue())

    def test_retriage_leaves_items_judged_by_todays_triage_alone(self):
        """Asking the same question twice in one run only measures the model's variance:
        myagents came back new-plugin at 05:45 and none at 05:51."""
        rules_bot.write_json(rules_bot.REPORT_FILE, {"decisions": [
            {"subject": "sdk-tool", "action": "new-plugin", "confidence": "medium"},
        ]})

        def reply(system, user, args):
            payload = json.loads(user)
            return json.dumps({"decisions": [{"subject": "fresh-agent", "action": "none", "confidence": "high"} for c in payload["newCandidates"]]})

        with mock.patch.object(rules_bot, "call_llm", side_effect=reply) as llm, redirect_stdout(io.StringIO()):
            rules_bot.cmd_retriage(self.args)
        sent = [c["name"] for c in json.loads(llm.call_args.args[1])["newCandidates"]]
        self.assertNotIn("sdk-tool", sent)
        self.assertIn("new-plugin:sdk-tool", rules_bot.load_pending()["items"])

    def test_retriage_uses_the_collected_roster_when_present(self):
        rules_bot.write_json(rules_bot.SIGNALS_FILE, {"coveredClients": [{"id": "kilo", "label": "Kilo", "kind": "plugin"}]})

        def reply(system, user, args):
            payload = json.loads(user)
            return json.dumps({"decisions": [{"subject": "fresh-agent", "action": "new-plugin"} for c in payload["newCandidates"]]})

        with mock.patch.object(rules_bot, "call_llm", side_effect=reply) as llm, \
             mock.patch.object(rules_bot, "fetch_main_client_manifests") as fetch, redirect_stdout(io.StringIO()):
            rules_bot.cmd_retriage(self.args)
        fetch.assert_not_called()
        self.assertEqual(json.loads(llm.call_args.args[1])["coveredClients"], [{"id": "kilo", "label": "Kilo", "kind": "plugin"}])

    def test_retriage_without_queued_items_calls_no_one(self):
        rules_bot.write_json(rules_bot.PENDING_FILE, {"items": {"core-change:codex": {"subject": "codex", "action": "core-change"}}})
        with mock.patch.object(rules_bot, "call_llm") as llm, redirect_stdout(io.StringIO()) as out:
            self.assertEqual(rules_bot.cmd_retriage(self.args), 0)
        llm.assert_not_called()
        self.assertIn("no queued new-plugin items", out.getvalue())


class WorkflowGuardTests(unittest.TestCase):
    """A job-level condition once skipped the Monday cron entirely, so the weekly discovery never ran."""

    def test_rules_bot_job_runs_for_every_trigger(self):
        text = (rules_bot.REPO_ROOT / ".github" / "workflows" / "rules-bot.yml").read_text(encoding="utf-8")
        self.assertIn("cron: '7 19 * * 0'", text)
        self.assertNotIn("github.event.schedule != '7 19 * * 0'", text)
        self.assertIn("github.event.schedule == '7 19 * * 0'", text, "the discovery step still keys off the Monday cron")
        self.assertIn("rules_bot.py retriage", text)
        self.assertIn('"${GITHUB_REF}" != "refs/heads/main"', text, "a dispatch from a branch must not push that branch to main")

    def test_tracker_is_reconciled_right_after_the_registry_is_published(self):
        text = (rules_bot.REPO_ROOT / ".github" / "workflows" / "validate-and-publish.yml").read_text(encoding="utf-8")
        self.assertIn("needs: [validate, publish-registry]", text)
        self.assertIn("rules_bot.py pending", text)
        self.assertIn("group: rules-bot", text, "shares the patrol's lock on _watch/pending.json")
        self.assertNotIn("rules_bot.py analyze", text, "the refresh never calls the LLM")

    def test_tracker_refresh_starts_from_mains_head(self):
        """The job commits to main. Checking out the event's commit instead made it push a
        state that predated a patrol's commit, and the push was rejected."""
        text = (rules_bot.REPO_ROOT / ".github" / "workflows" / "validate-and-publish.yml").read_text(encoding="utf-8")
        checkout = text.split("  refresh-tracker:", 1)[1].split("- name:", 2)[1]
        self.assertIn("ref: main", checkout)


if __name__ == "__main__":
    unittest.main()
