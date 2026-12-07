#!/usr/bin/env python3
"""AI Cleaner rules bot.

Collects release / new-client signals from public registries, keeps a version
baseline in ``_watch/baseline.json``, and asks an LLM to triage which changes
need Client Pack rule updates.

Subcommands
    sources    Rebuild ``_watch/sources.json`` from the main repo's client manifests
    collect    Query registries for latest versions + new-client candidates
    analyze    Send collected signals to the LLM and write ``_watch/report.json``
    report     Print a Markdown summary (Step Summary) from the signals + report

Every network call is a read-only GET against public registry APIs. Nothing in
this script can merge, publish, or delete: all changes land as draft PRs for
human review.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from rules_bot_common import (  # noqa: E402
    AI_CLEANER_REPO,
    BREW_API_HOST,
    HTTP_TIMEOUT,
    md_cell,
    md_code,
    parse_version,
    read_json,
    summary_path,
    utc_now,
    warn,
    write_json,
    write_step_summary,
)

WATCH_DIR = REPO_ROOT / "_watch"
BASELINE_FILE = WATCH_DIR / "baseline.json"
SOURCES_FILE = WATCH_DIR / "sources.json"
SIGNALS_FILE = WATCH_DIR / "signals.json"
REPORT_FILE = WATCH_DIR / "report.json"
PENDING_FILE = WATCH_DIR / "pending.json"
PENDING_TTL_DAYS = 30
PLUGINS_DIR = REPO_ROOT / "plugins"
MAIN_REPO_RAW = f"https://raw.githubusercontent.com/{AI_CLEANER_REPO}"
GITHUB_API = "https://api.github.com"
NPM_REGISTRY = "https://registry.npmjs.org"
PYPI_API = "https://pypi.org/pypi"
WATCH_SCHEMA_VERSION = 1
EXPECTED_NPM_DEPRECATIONS = {
    ("pi", "@mariozechner/pi-coding-agent"): (
        "@earendil-works/pi-coding-agent",
        "please use @earendil-works/pi-coding-agent instead going forward",
    ),
}

DISCOVERY_WINDOW_DAYS = 14
NPM_SEARCH_SIZE = 250
NPM_DISCOVERY_QUERIES = ("keywords:coding-agent", "keywords:ai-agent")
MIN_WEEKLY_DOWNLOADS = 1000
MIN_GITHUB_STARS = 50
MAX_CANDIDATES = 12


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

def _get(url: str, *, github_token: str | None = None, timeout: int = HTTP_TIMEOUT) -> bytes:
    headers = {"User-Agent": "ai-cleaner-rules-bot", "Accept": "application/json"}
    if github_token:
        headers["Authorization"] = f"Bearer {github_token}"
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def api_json(url: str, *, github_token: str | None = None, timeout: int = HTTP_TIMEOUT) -> Any:
    return json.loads(_get(url, github_token=github_token, timeout=timeout).decode("utf-8"))


def tolerate(label: str, fn, default=None):
    """Run fn(); on network/API failure log a warning and return default."""
    try:
        return fn()
    except urllib.error.HTTPError as error:
        body = error.read().decode("utf-8", "replace")[:200]
        warn(f"{label}: HTTP {error.code} {body}")
        return default
    except Exception as error:  # noqa: BLE001 - one failing source must not abort the run
        warn(f"{label}: {error}")
        return default


# ---------------------------------------------------------------------------
# Versions
# ---------------------------------------------------------------------------

def is_newer(candidate: str, baseline: str | None) -> bool:
    """True when candidate is strictly newer than baseline (first sighting counts as new)."""
    if not candidate:
        return False
    if not baseline:
        return True
    if candidate == baseline:
        return False
    try:
        return parse_version(candidate) > parse_version(baseline)
    except (TypeError, ValueError):  # non-numeric tags fall back to "changed"
        return True


# ---------------------------------------------------------------------------
# Sources
# ---------------------------------------------------------------------------

def fetch_main_client_manifests(github_token: str) -> list[dict[str, Any]]:
    ref = api_json(f"{GITHUB_API}/repos/{AI_CLEANER_REPO}/git/ref/heads/main", github_token=github_token)
    sha = ref["object"]["sha"]
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("invalid GitHub main commit SHA")

    def read_main_json(path: str) -> Any:
        try:
            return api_json(f"{MAIN_REPO_RAW}/{sha}/{path}")
        except (OSError, ValueError) as error:
            raise ValueError(f"{path}: {error}") from error

    client_ids = read_main_json("clients/_order.json").get("clients")
    if not isinstance(client_ids, list) or not client_ids:
        raise ValueError("clients/_order.json: expected a non-empty list of client IDs")
    manifests: list[dict[str, Any]] = []
    for client_id in client_ids:
        if not isinstance(client_id, str) or not re.fullmatch(r"[a-z0-9-]+", client_id):
            raise ValueError("clients/_order.json: invalid client ID")
        path = f"clients/{client_id}/manifest.json"
        manifest = read_main_json(path)
        if not isinstance(manifest, dict) or manifest.get("id") != client_id or not isinstance(manifest.get("platforms"), dict):
            raise ValueError(f"{path}: invalid client manifest")
        manifests.append(manifest)
    return manifests


def build_sources(manifests: list[dict[str, Any]]) -> dict[str, Any]:
    npm: dict[str, str] = {}
    active_npm: set[tuple[str, str]] = set()
    brew_formula: dict[str, str] = {}
    brew_cask: dict[str, str] = {}
    pypi: dict[str, str] = {}
    for manifest in manifests:
        client_id = manifest["id"]
        for platform_entry in manifest.get("platforms", {}).values():
            uninstall = platform_entry.get("uninstall") or {}
            for package in uninstall.get("packages", []) or []:
                manager = package["manager"]
                name = package["name"]
                if manager == "npm":
                    npm.setdefault(name, client_id)
                    if not package.get("id", "").endswith("-legacy"):
                        active_npm.add((client_id, name))
                elif manager == "brew":
                    (brew_cask if package.get("kind") == "cask" else brew_formula).setdefault(name, client_id)
                elif manager in ("pipx", "uv"):
                    pypi.setdefault(name, client_id)
    npm_sources = []
    for name, client_id in sorted(npm.items()):
        source = {"name": name, "clientId": client_id}
        expected = EXPECTED_NPM_DEPRECATIONS.get((client_id, name))
        if expected and (client_id, name) not in active_npm and (client_id, expected[0]) in active_npm:
            source["expectedDeprecation"] = expected[1]
        npm_sources.append(source)
    return {
        "schemaVersion": WATCH_SCHEMA_VERSION,
        "npm": npm_sources,
        "brewFormula": [{"name": n, "clientId": c} for n, c in sorted(brew_formula.items())],
        "brewCask": [{"name": n, "clientId": c} for n, c in sorted(brew_cask.items())],
        "pypi": [{"name": n, "clientId": c} for n, c in sorted(pypi.items())],
    }


def cmd_sources(args: argparse.Namespace) -> int:
    try:
        sources = build_sources(fetch_main_client_manifests(args.github_token))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        warn(f"could not refresh built-in client manifests: {error}")
        return 1
    write_json(SOURCES_FILE, sources)
    counts = {k: len(v) for k, v in sources.items() if isinstance(v, list)}
    print(f"wrote {SOURCES_FILE.relative_to(REPO_ROOT)}: {counts}")
    return 0


# ---------------------------------------------------------------------------
# Collect
# ---------------------------------------------------------------------------

def load_baseline() -> dict[str, Any]:
    if BASELINE_FILE.is_file():
        return read_json(BASELINE_FILE)
    return {"schemaVersion": WATCH_SCHEMA_VERSION, "packages": {}, "discovered": {}}


# ---------------------------------------------------------------------------
# Discovery memory: remember what the LLM already judged so we never pay for it twice
# ---------------------------------------------------------------------------

def candidate_key(candidate: dict[str, Any]) -> str:
    return f"{candidate['manager']}:{candidate['name']}"


def candidate_fingerprint(candidate: dict[str, Any]) -> str:
    """Cheap hash of the fields a verdict depends on. If these change, re-triage."""
    payload = "\x1f".join(
        str(candidate.get(k, "")) for k in ("manager", "name", "description", "homepage", "repositorySlug")
    )
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]


def discovered_record(baseline: dict[str, Any], key: str) -> dict[str, Any]:
    """Read a discovered entry. Legacy format was a bare firstSeen string."""
    raw = baseline.get("discovered", {}).get(key)
    if raw is None:
        return {}
    if isinstance(raw, str):
        return {"firstSeen": raw}
    return dict(raw)


def first_seen_of(baseline: dict[str, Any], candidate: dict[str, Any]) -> str:
    return discovered_record(baseline, candidate_key(candidate)).get("firstSeen", utc_now())


def already_rejected(baseline: dict[str, Any], candidate: dict[str, Any]) -> bool:
    """True when the LLM judged this exact candidate 'none' and nothing about it changed."""
    record = discovered_record(baseline, candidate_key(candidate))
    return record.get("verdict") == "none" and record.get("fp") == candidate_fingerprint(candidate)


def with_first_seen(baseline: dict[str, Any], candidates: list[dict[str, Any]]) -> None:
    """Stamp firstSeen (from baseline when known, else now) onto every candidate in place."""
    for candidate in candidates:
        candidate["firstSeen"] = first_seen_of(baseline, candidate)


def merge_discovered(baseline: dict[str, Any], candidates: list[dict[str, Any]]) -> dict[str, Any]:
    """Carry forward existing records (including verdicts) and add new sightings."""
    discovered = dict(baseline.get("discovered", {}))
    for candidate in candidates:
        key = candidate_key(candidate)
        if key not in discovered:
            discovered[key] = {"firstSeen": candidate.get("firstSeen", utc_now())}
    return discovered


def record_verdicts(baseline: dict[str, Any], candidates: list[dict[str, Any]], decisions: list[dict[str, Any]]) -> int:
    """Persist 'none' verdicts into baseline.discovered so the candidate is never re-sent.

    Only 'none' is sticky: actionable decisions live in pending.json until a human
    ticks them, and re-sending those would just re-create the same item.
    Returns the number of newly recorded verdicts.
    """
    by_name = {d.get("subject"): d for d in decisions}
    discovered = baseline.setdefault("discovered", {})
    recorded = 0
    for candidate in candidates:
        decision = by_name.get(candidate["name"])
        if not decision or decision.get("action") != "none":
            continue
        key = candidate_key(candidate)
        record = discovered_record(baseline, key)
        record.update(
            firstSeen=record.get("firstSeen", candidate.get("firstSeen", utc_now())),
            verdict="none",
            fp=candidate_fingerprint(candidate),
            judgedAt=utc_now(),
            reason=(decision.get("reason") or "")[:200],
        )
        if discovered.get(key) != record:
            recorded += 1
        discovered[key] = record
    return recorded


def npm_doc(name: str) -> dict[str, Any] | None:
    """Full packument (needed for time + repository); large for popular packages, so cached per run."""
    return tolerate(
        f"npm {name}",
        lambda: json.loads(_get(f"{NPM_REGISTRY}/{urllib.parse.quote(name, safe='@')}", timeout=90).decode("utf-8")),
    )


def collect_npm(sources: dict[str, Any], baseline: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for source in sources.get("npm", []):
        name = source["name"]
        doc = npm_doc(name)
        if not doc:
            rows.append({"manager": "npm", "name": name, "clientId": source["clientId"], "status": "unreachable"})
            continue
        version = (doc.get("dist-tags") or {}).get("latest", "")
        repository = doc.get("repository") or {}
        repo_url = repository.get("url", "") if isinstance(repository, dict) else str(repository)
        deprecated = (doc.get("versions") or {}).get(version, {}).get("deprecated")
        status = "ok"
        if deprecated:
            status = "expected-deprecation" if deprecated == source.get("expectedDeprecation") else "deprecated"
        rows.append(
            {
                "manager": "npm",
                "name": name,
                "clientId": source["clientId"],
                "status": status,
                "version": version,
                "previous": baseline["packages"].get(f"npm:{name}", {}).get("version"),
                "publishedAt": (doc.get("time") or {}).get(version, ""),
                "url": f"https://www.npmjs.com/package/{name}",
                "repository": repo_url,
                "repositorySlug": normalize_github_slug(repo_url),
                "deprecatedNotice": deprecated or "",
            }
        )
    return rows


_BREW_INDEX: dict[str, dict[str, Any]] = {}


def brew_index(kind: str) -> dict[str, Any]:
    if kind not in _BREW_INDEX:
        url = f"{BREW_API_HOST}/{'formula' if kind == 'formula' else 'cask'}.json"
        entries = tolerate(f"brew {kind} index", lambda u=url: json.loads(_get(u, timeout=180).decode("utf-8")), [])
        key = "name" if kind == "formula" else "token"
        _BREW_INDEX[kind] = {entry.get(key): entry for entry in entries}
    return _BREW_INDEX[kind]


def collect_brew(kind: str, sources: dict[str, Any], baseline: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    index = brew_index(kind)
    other_kind = "cask" if kind == "formula" else "formula"
    other_index = brew_index(other_kind)
    manager = f"brew-{kind}"
    source_list = sources.get("brewFormula" if kind == "formula" else "brewCask", [])
    for source in source_list:
        name = source["name"]
        entry = index.get(name)
        if entry is None:
            # Manifests sometimes mislabel formula vs cask. If the token exists under the
            # other kind, report that as a "mislabelled" signal instead of a plain miss.
            if name in other_index:
                rows.append({"manager": manager, "name": name, "clientId": source["clientId"], "status": "mislabelled", "actualKind": other_kind})
            else:
                rows.append({"manager": manager, "name": name, "clientId": source["clientId"], "status": "missing"})
            continue
        version = entry.get("version", "") if kind == "cask" else (entry.get("versions") or {}).get("stable", "")
        rows.append(
            {
                "manager": manager,
                "name": name,
                "clientId": source["clientId"],
                "status": "ok",
                "version": version,
                "previous": baseline["packages"].get(f"{manager}:{name}", {}).get("version"),
                "homepage": entry.get("homepage", ""),
                "url": f"https://formulae.brew.sh/{'cask' if kind == 'cask' else 'formula'}/{name}",
            }
        )
    return rows


def collect_pypi(sources: dict[str, Any], baseline: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for source in sources.get("pypi", []):
        name = source["name"]
        doc = tolerate(f"pypi {name}", lambda: api_json(f"{PYPI_API}/{urllib.parse.quote(name, safe='-')}/json"))
        if not doc:
            rows.append({"manager": "pypi", "name": name, "clientId": source["clientId"], "status": "unreachable"})
            continue
        info = doc["info"]
        urls = info.get("project_urls") or {}
        repo_url = urls.get("Repository") or urls.get("Source") or urls.get("Homepage") or ""
        rows.append(
            {
                "manager": "pypi",
                "name": name,
                "clientId": source["clientId"],
                "status": "ok",
                "version": info["version"],
                "previous": baseline["packages"].get(f"pypi:{name}", {}).get("version"),
                "url": f"https://pypi.org/project/{name}/",
                "repository": repo_url,
                "repositorySlug": normalize_github_slug(repo_url),
            }
        )
    return rows


def collect_github_releases(rows: list[dict[str, Any]], baseline: dict[str, Any], token: str) -> list[dict[str, Any]]:
    """Latest GitHub release for each distinct upstream repo behind watched packages."""
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        slug = row.get("repositorySlug")
        if not slug or slug in seen:
            continue
        seen.add(slug)
        release = tolerate(f"github release {slug}", lambda s=slug: api_json(f"{GITHUB_API}/repos/{s}/releases/latest", github_token=token))
        if not release or "tag_name" not in release:
            continue
        results.append(
            {
                "manager": "github-release",
                "name": slug,
                "clientId": row["clientId"],
                "status": "ok",
                # Tag-style versions (rust-v0.173.0) are not comparable with package versions
                # and monorepos (pi-mono) version independently. Releases are context for
                # the LLM, never an independent "update" trigger, so previous stays unset.
                "version": release.get("tag_name", ""),
                "previous": baseline["packages"].get(f"github:{slug}", {}).get("version"),
                "publishedAt": release.get("published_at", ""),
                "url": release.get("html_url", f"https://github.com/{slug}/releases"),
                "notes": (release.get("body") or "")[:4000],
            }
        )
    return results


def normalize_github_slug(value: str) -> str:
    text = (value or "").strip()
    text = re.sub(r"^git\+", "", text)
    text = re.sub(r"^ssh://git@", "https://", text)
    text = text.replace("git@github.com:", "https://github.com/")
    text = re.sub(r"\.git$", "", text)
    text = re.sub(r"^(?:https?://)?(?:www\.)?github\.com/", "", text, flags=re.IGNORECASE)
    text = text.split("#")[0].split("?")[0].strip("/")
    match = re.fullmatch(r"([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)", text)
    return f"{match[1]}/{match[2]}" if match else ""


# --- discovery -------------------------------------------------------------

def discover_npm(baseline: dict[str, Any], known_names: set[str], known_repos: set[str]) -> list[dict[str, Any]]:
    candidates: dict[str, dict[str, Any]] = {}
    for query in NPM_DISCOVERY_QUERIES:
        url = f"{NPM_REGISTRY}/-/v1/search?text={urllib.parse.quote(query)}&size={NPM_SEARCH_SIZE}&from=0"
        doc = tolerate(f"npm search {query}", lambda u=url: api_json(url))
        if not doc:
            continue
        for obj in doc.get("objects", []):
            package = obj["package"]
            name = package["name"]
            downloads = (obj.get("downloads") or {}).get("weekly", 0)
            if name in known_names or downloads < MIN_WEEKLY_DOWNLOADS:
                continue
            links = package.get("links") or {}
            if normalize_github_slug(links.get("repository", "")).lower() in known_repos:
                continue  # same upstream project as a watched package, just a different npm name/scope
            if name in candidates:
                candidates[name]["queries"].append(query)
                continue
            candidates[name] = {
                "manager": "npm",
                "name": name,
                "version": package.get("version", ""),
                "weeklyDownloads": downloads,
                "description": package.get("description", "") or "",
                "repositorySlug": normalize_github_slug(links.get("repository", "")),
                "url": links.get("npm", f"https://www.npmjs.com/package/{name}"),
                "keywords": (package.get("keywords") or [])[:12],
                "lastPublish": package.get("date", ""),
                "queries": [query],
            }
    results = sorted(candidates.values(), key=lambda c: -c["weeklyDownloads"])
    with_first_seen(baseline, results)
    for item in results:
        item["queries"] = sorted(set(item["queries"]))
    return results


def discover_github(baseline: dict[str, Any], known_repos: set[str], token: str) -> list[dict[str, Any]]:
    since = (datetime.now(timezone.utc) - timedelta(days=DISCOVERY_WINDOW_DAYS)).strftime("%Y-%m-%d")
    queries = [
        "coding agent cli in:name,description,topics",
        "ai coding assistant in:name,description,topics",
        "ai agent desktop app in:name,description,topics",
    ]
    candidates: dict[str, dict[str, Any]] = {}
    for query in queries:
        url = (
            f"{GITHUB_API}/search/repositories?q={urllib.parse.quote(query)}"
            f"+created:>{since}+stars:>={MIN_GITHUB_STARS}&sort=stars&order=desc&per_page=50"
        )
        doc = tolerate(f"github search {query}", lambda u=url: api_json(u, github_token=token))
        for item in (doc or {}).get("items", []):
            full_name = item["full_name"]
            if full_name.lower() in known_repos:
                continue
            if full_name in candidates:
                candidates[full_name]["queries"].append(query)
                continue
            candidates[full_name] = {
                "manager": "github",
                "name": full_name,
                "stars": item.get("stargazers_count", 0),
                "description": item.get("description") or "",
                "language": item.get("language") or "",
                "createdAt": item.get("created_at", ""),
                "url": item.get("html_url", f"https://github.com/{full_name}"),
                "queries": [query],
            }
    results = sorted(candidates.values(), key=lambda c: -c["stars"])
    with_first_seen(baseline, results)
    for item in results:
        item["queries"] = sorted(set(item["queries"]))
    return results


# Desktop AI clients rarely ship an npm package, so the npm/GitHub searches miss them.
# Homebrew's cask catalogue covers macOS GUI apps; a keyword pre-filter keeps the LLM batch small.
CASK_STRONG = re.compile(
    r"(chat\s*(client|app|bot|application)|ai\s*(chat|assistant|coding|ide|agent|native)|coding\s*agent|coding assistant"
    r"|llm\s*(client|desktop)|desktop client for ai|run ai models|ai models locally|mcp client"
    r"|command-line ai|terminal ai|for (many|multiple) llms|byok)",
    re.I,
)
CASK_NOISE = re.compile(
    r"(keep your computer awake|screen recorder|video|audio|singing|painting|voice|dictation|meeting|email|browser"
    r"|kubernetes|trading|design tool|launcher|runtime|sandbox|twitch|xmpp|matrix|slack|discord|pdf|token usage"
    r"|menu bar|monitor|usage quotas|configuration manager|skills|pet|worktree|source control|proxy|gateway)",
    re.I,
)
MAX_CASK_CANDIDATES = 40
# Cask tokens that belong to a built-in client but share neither the id nor a declared
# `uninstall.packages` cask entry. Keeps "already supported" apps out of the candidate list.
CASK_TOKEN_ALIASES = {
    "amp-app": "amp",
    "antigravity-ide": "gemini-antigravity",
    "antigravity": "gemini-antigravity",
    "google-gemini": "gemini-antigravity",
    "lm-studio-bionic": "lm-studio",
    "trae": "trae",
    "trae-cn": "trae",
    "block-goose": "goose",
    "workbuddy-ai": "workbuddy",
    "workbuddy-cn": "workbuddy",
    "qianwen": "qwen-code",
    # AICL-63: cask `factory` is Factory Desktop, shipped as pack `factory-desktop`
    # (AICL-60) — verified against the cask's 1.28.0 DMG cited in the pack's evidence.
    "factory": "factory-desktop",
}


def discover_brew_casks(baseline: dict[str, Any], known_casks: set[str], known_ids: set[str]) -> list[dict[str, Any]]:
    candidates: dict[str, dict[str, Any]] = {}
    for entry in brew_index("cask").values():
        token = entry.get("token", "")
        if not token or "@" in token or entry.get("deprecated") or entry.get("disabled") or entry.get("rename"):
            continue
        if token in known_casks or token in known_ids or CASK_TOKEN_ALIASES.get(token) in known_ids:
            continue
        haystack = " ".join([token, " ".join(entry.get("name") or []), entry.get("desc") or ""])
        if CASK_NOISE.search(haystack) or not CASK_STRONG.search(haystack):
            continue
        candidates[token] = {
            "manager": "brew-cask",
            "name": token,
            "version": entry.get("version", ""),
            "description": entry.get("desc") or "",
            "homepage": entry.get("homepage", ""),
            "url": f"https://formulae.brew.sh/cask/{token}",
            "autoUpdates": bool(entry.get("auto_updates")),
        }
    results = sorted(candidates.values(), key=lambda c: c["name"])
    with_first_seen(baseline, results)
    return results


def known_sets(rows: list[dict[str, Any]], manifests: list[dict[str, Any]], sources: dict[str, Any]) -> tuple[set[str], set[str], set[str], set[str]]:
    """Package names, GitHub repos, Homebrew cask tokens, and client ids already covered by a built-in client or plugin."""
    known_names = {s["name"] for s in sources.get("npm", [])}
    known_casks = {s["name"] for s in sources.get("brewCask", [])}
    all_manifests = manifests + local_plugin_manifests()
    known_ids = {m["id"] for m in all_manifests}
    known_repos: set[str] = set()
    for manifest in all_manifests:
        slug = normalize_github_slug(manifest.get("homepage", ""))
        if slug:
            known_repos.add(slug.lower())
        for platform_entry in manifest.get("platforms", {}).values():
            for package in (platform_entry.get("uninstall") or {}).get("packages", []) or []:
                if package.get("manager") == "brew" and package.get("kind") == "cask":
                    known_casks.add(package["name"])
    # Repos behind already-watched packages: catches renamed/moved npm scopes that
    # point at the same upstream project (e.g. @mariozechner/pi-coding-agent -> @earendil-works/...).
    for row in rows:
        slug = row.get("repositorySlug")
        if slug:
            known_repos.add(slug.lower())
    return known_names, known_repos, known_casks, known_ids


def local_plugin_manifests() -> list[dict[str, Any]]:
    manifests = []
    for path in PLUGINS_DIR.glob("*/manifest.json"):
        try:
            manifests.append(read_json(path))
        except Exception as error:  # noqa: BLE001
            warn(f"{path}: {error}")
    return manifests


def cmd_collect(args: argparse.Namespace) -> int:
    token = args.github_token
    try:
        manifests = fetch_main_client_manifests(token)
        sources = build_sources(manifests)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        warn(f"could not refresh built-in client manifests: {error}")
        write_json(SIGNALS_FILE, {"schemaVersion": WATCH_SCHEMA_VERSION, "generatedAt": utc_now(), "sourceError": str(error)})
        return 1
    baseline = load_baseline()
    rows = (
        collect_npm(sources, baseline)
        + collect_brew("formula", sources, baseline)
        + collect_brew("cask", sources, baseline)
        + collect_pypi(sources, baseline)
    )
    rows += collect_github_releases(rows, baseline, token)

    updates = [r for r in rows if r["status"] == "ok" and r["manager"] != "github-release" and is_newer(r["version"], r["previous"])]
    if not baseline.get("packages"):
        # First run: every package is "new". Record the baseline silently instead of
        # producing 24 bogus updates for the LLM to triage.
        updates = []
        print("first run: recorded baseline without reporting updates")
    problems = outstanding_registry_problems(
        [r for r in rows if r["status"] in ("missing", "mislabelled", "unreachable", "deprecated")],
        load_pending(),
    )

    known_names, known_repos, known_casks, known_ids = known_sets(rows, manifests, sources)
    code_candidates = discover_npm(baseline, known_names, known_repos) + discover_github(baseline, known_repos, token)
    cask_candidates = discover_brew_casks(baseline, known_casks, known_ids)
    # Candidates stay "new" for DISCOVERY_WINDOW_DAYS after first sighting so the LLM
    # sees them across runs until a decision is recorded, then drop out of the report.
    cutoff = (datetime.now(timezone.utc) - timedelta(days=DISCOVERY_WINDOW_DAYS)).strftime("%Y-%m-%d")
    fresh = [c for c in code_candidates if c["firstSeen"][:10] >= cutoff and not already_rejected(baseline, c)][:MAX_CANDIDATES]
    # Cask candidates arrive alphabetically and the catalogue has no "recently added" field,
    # so a plain cap would permanently hide everything after the cut. On the very first run
    # (no casks recorded yet) send the whole batch so the LLM triages each one once; after
    # that only newly sighted casks flow in and the cap just bounds the trickle.
    fresh_casks = [c for c in cask_candidates if c["firstSeen"][:10] >= cutoff and not already_rejected(baseline, c)]
    first_cask_run = not any(k.startswith("brew-cask:") for k in baseline.get("discovered", {}))
    if not first_cask_run and len(fresh_casks) > MAX_CASK_CANDIDATES:
        fresh_casks = sorted(fresh_casks, key=lambda c: c["firstSeen"], reverse=True)[:MAX_CASK_CANDIDATES]
    fresh += fresh_casks
    merged = code_candidates + cask_candidates + discover_via_llm(baseline)
    fresh += [c for c in merged if c["manager"] == "llm" and c["firstSeen"][:10] >= cutoff and not already_rejected(baseline, c)]

    next_baseline = {
        "schemaVersion": WATCH_SCHEMA_VERSION,
        "updatedAt": utc_now(),
        "packages": {
            f"{r['manager']}:{r['name']}": {"version": r["version"], "clientId": r["clientId"]}
            for r in rows
            if r.get("version")
        },
        "discovered": merge_discovered(baseline, merged),
    }
    write_json(BASELINE_FILE, next_baseline)
    write_json(
        SIGNALS_FILE,
        {
            "schemaVersion": WATCH_SCHEMA_VERSION,
            "generatedAt": utc_now(),
            "sources": {k: len(v) for k, v in sources.items() if isinstance(v, list)},
            "rows": rows,
            "updates": updates,
            "problems": problems,
            "newCandidates": fresh,
        },
    )
    print(f"collected {len(rows)} rows, {len(updates)} updates, {len(problems)} registry problems, {len(fresh)} new candidates")
    return 0


# ---------------------------------------------------------------------------
# Analyze (LLM triage)
# ---------------------------------------------------------------------------

# Failover: a quota-exhausted or down provider should not cost the whole run.
# Configure LLM_PROVIDERS as a JSON array; each entry names the env var holding
# its key. Missing config falls back to the original single-provider behaviour.
LEGACY_PROVIDER = {
    "name": "primary",
    "baseUrl": "https://open.bigmodel.cn/api/paas/v4",
    "model": "glm-4.5",
    "keyEnv": "LLM_API_KEY",
}
# Provider that worked last, so later batches in the same run skip dead ones.
PREFERRED_PROVIDER: dict[str, str] = {}
PROVIDER_USAGE: list[dict[str, str]] = []


def configured_providers() -> list[dict[str, str]]:
    raw = os.environ.get("LLM_PROVIDERS", "").strip()
    if not raw:
        return []
    try:
        entries = json.loads(raw)
    except json.JSONDecodeError as error:
        warn(f"LLM_PROVIDERS is not valid JSON ({error}); ignoring it")
        return []
    if not isinstance(entries, list):
        warn("LLM_PROVIDERS must be a JSON array; ignoring it")
        return []
    providers = []
    for index, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict):
            continue
        key_env = str(entry.get("keyEnv") or "")
        if not key_env or not os.environ.get(key_env):
            continue  # declared but no secret set: skip silently, it is a valid config
        provider = {
            "name": str(entry.get("name") or f"provider{index}"),
            "baseUrl": str(entry.get("baseUrl") or "").rstrip("/"),
            "model": str(entry.get("model") or ""),
            "keyEnv": key_env,
        }
        if isinstance(entry.get("maxTokens"), int) and entry["maxTokens"] > 0:
            provider["maxTokens"] = entry["maxTokens"]
        if provider["baseUrl"] and provider["model"]:
            providers.append(provider)
    return providers


def resolve_providers(args: argparse.Namespace) -> list[dict[str, str]]:
    """Build the ordered provider list: configured failover targets, else the legacy single one."""
    providers = configured_providers()
    if not providers and getattr(args, "llm_api_key", ""):
        providers = [
            {
                "name": "primary",
                "baseUrl": (getattr(args, "llm_base_url", "") or LEGACY_PROVIDER["baseUrl"]).rstrip("/"),
                "model": getattr(args, "llm_model", "") or LEGACY_PROVIDER["model"],
                "keyEnv": "LLM_API_KEY",
            }
        ]
    if PREFERRED_PROVIDER.get("name"):
        preferred = [p for p in providers if p["name"] == PREFERRED_PROVIDER["name"]]
        providers = preferred + [p for p in providers if p["name"] != PREFERRED_PROVIDER["name"]]
    return providers


DEFAULT_MAX_TOKENS = 8192


def provider_payload(provider: dict[str, str], system_prompt: str, user_prompt: str) -> bytes:
    return json.dumps(
        {
            "model": provider["model"],
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.1,
            # Decisions are one JSON object each; large candidate batches need headroom.
            # Some models cap output lower than this, so it is configurable per provider.
            "max_tokens": provider.get("maxTokens", DEFAULT_MAX_TOKENS),
        }
    ).encode("utf-8")


def is_auth_or_capacity_failure(detail: str) -> bool:
    """Some providers signal bad keys or exhausted quota with HTTP 400 instead of 401/402/429.

    Gemini's OpenAI-compatible layer, for one, answers an invalid key with
    400 INVALID_ARGUMENT "Please pass a valid API key". Those are worth
    failing over to another provider; a malformed-request 400 is not.
    """
    text = detail.lower()
    markers = (
        "api key",
        "apikey",
        "unauthorized",
        "unauthenticated",
        "permission",
        "quota",
        "rate limit",
        "ratelimit",
        "too many requests",
        "billing",
        "credit",
        "exceeded",
        "capacity",
        "overloaded",
        "insufficient",
    )
    return any(marker in text for marker in markers)


def call_provider(provider: dict[str, str], system_prompt: str, user_prompt: str) -> str:
    """One provider, up to 3 attempts on transient errors. Raises RuntimeError on failure."""
    api_key = os.environ.get(provider["keyEnv"], "")
    body = provider_payload(provider, system_prompt, user_prompt)
    last_error = ""
    for _attempt in range(3):
        request = urllib.request.Request(
            f"{provider['baseUrl']}/chat/completions",
            data=body,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=180) as response:
                doc = json.loads(response.read().decode("utf-8"))
            return doc["choices"][0]["message"]["content"]
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", "replace")[:300]
            last_error = f"HTTP {error.code}: {detail}"
            if error.code == 400 and not is_auth_or_capacity_failure(detail):
                # Genuinely malformed request: our bug, not this provider's capacity.
                break
            if error.code not in (400, 401, 402, 403, 404, 408, 429) and error.code < 500:
                break
        except Exception as error:  # noqa: BLE001
            last_error = str(error)
    raise RuntimeError(f"{provider['name']} [{provider['model']} @ {provider['baseUrl']}]: {last_error}")


def startup_provider_report(args: argparse.Namespace) -> None:
    """Log which providers will be tried, so a typo in LLM_PROVIDERS is visible up front."""
    providers = resolve_providers(args)
    if not providers:
        print("::warning::no LLM provider resolved; check LLM_API_KEY / LLM_PROVIDERS")
        return
    print(f"LLM failover chain ({len(providers)} provider(s)):")
    for index, provider in enumerate(providers, start=1):
        print(f"  {index}. {provider['name']}: model={provider['model']} baseUrl={provider['baseUrl']} maxTokens={provider.get('maxTokens', DEFAULT_MAX_TOKENS)}")


def call_llm(system_prompt: str, user_prompt: str, args: argparse.Namespace) -> str:
    """Call the first provider that works, remembering it for the rest of the run."""
    providers = resolve_providers(args)
    if not providers:
        raise RuntimeError("no LLM provider configured (set LLM_API_KEY, or LLM_PROVIDERS)")
    failures: list[str] = []
    for provider in providers:
        try:
            text = call_provider(provider, system_prompt, user_prompt)
        except RuntimeError as error:
            failures.append(str(error))
            print(f"::warning::LLM provider {provider['name']} failed, trying next: {error}")
            continue
        PREFERRED_PROVIDER["name"] = provider["name"]
        if not PROVIDER_USAGE or PROVIDER_USAGE[-1].get("provider") != provider["name"]:
            PROVIDER_USAGE.append({"provider": provider["name"], "model": provider["model"]})
        return text
    raise RuntimeError("all LLM providers failed: " + " | ".join(failures))


def extract_json(text: str) -> dict[str, Any]:
    """Parse the JSON object in an LLM reply, tolerating ```json fences and stray prose."""
    stripped = text.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", stripped, flags=re.DOTALL)
    if fenced:
        stripped = fenced.group(1)
    start, end = stripped.find("{"), stripped.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("LLM reply contains no JSON object")
    return json.loads(stripped[start : end + 1])


def enrich_updates_with_release_notes(signals: dict[str, Any]) -> None:
    """Attach GitHub release notes to package updates that share the same client id."""
    notes_by_client: dict[str, dict[str, str]] = {}
    for row in signals.get("rows", []):
        if row.get("manager") == "github-release" and row.get("notes"):
            notes_by_client.setdefault(row["clientId"], {"url": row["url"], "tag": row["version"], "notes": row["notes"]})
    for update in signals.get("updates", []):
        release = notes_by_client.get(update.get("clientId", ""))
        if release:
            update["releaseNotes"] = release


TRIAGE_BATCH_SIZE = 20


def salvage_decisions(text: str) -> list[dict[str, Any]]:
    """Best-effort recovery when the model emits malformed JSON: pull out every
    complete decision object individually."""
    recovered: list[dict[str, Any]] = []
    for match in re.finditer(r"\{\s*\"subject\"\s*:.*?\}", text, flags=re.DOTALL):
        try:
            obj = json.loads(match.group(0))
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and "subject" in obj and "action" in obj:
            recovered.append(obj)
    return recovered


def parse_decisions(text: str) -> list[dict[str, Any]]:
    try:
        reply = extract_json(text)
    except (ValueError, json.JSONDecodeError):
        return salvage_decisions(text)
    decisions = reply.get("decisions") if isinstance(reply, dict) else None
    if not isinstance(decisions, list):
        return salvage_decisions(text)
    return [d for d in decisions if isinstance(d, dict)]


MAX_TRIAGE_ROUNDS = 6


def triage_once(system_prompt: str, user_template: str, payload: dict[str, Any], args: argparse.Namespace) -> tuple[list[dict[str, Any]], str]:
    """One LLM round trip. Returns (decisions, error); never raises."""
    user_prompt = user_template.replace("{{SIGNALS}}", json.dumps(payload, ensure_ascii=False, indent=1))
    try:
        text = call_llm(system_prompt, user_prompt, args)
    except Exception as error:  # noqa: BLE001 - one failed round must not sink the run
        return [], f"LLM call failed: {error}"
    decisions = parse_decisions(text)
    if not decisions:
        return [], "no parseable decisions from LLM reply"
    return decisions, ""


def dedupe_payload(payload: dict[str, list[dict[str, Any]]]) -> dict[str, list[dict[str, Any]]]:
    """Drop repeated names across signal kinds so one item costs one verdict.

    A package can legitimately appear both as a version update and as a registry
    problem; sending it twice wastes tokens and makes the batch look incomplete.
    """
    seen: set[str] = set()
    result: dict[str, list[dict[str, Any]]] = {}
    for kind in ("updates", "problems", "newCandidates"):
        kept = []
        for item in payload.get(kind, []):
            name = item.get("name")
            if name in seen:
                continue
            seen.add(name)
            kept.append(item)
        result[kind] = kept
    return result


def triage_batch(system_prompt: str, user_template: str, payload: dict[str, Any], args: argparse.Namespace, label: str) -> tuple[list[dict[str, Any]], str]:
    """Triage a batch, re-asking for whatever the model left out.

    Models routinely answer a 20-item batch with only the first handful, usually
    because they hit an output cap. Dropping the rest silently loses most of the
    batch, so the remaining items are sent again, up to MAX_TRIAGE_ROUNDS.
    """
    collected: list[dict[str, Any]] = []
    judged: set[str] = set()
    errors: list[str] = []
    pending = dedupe_payload(payload)
    for round_index in range(1, MAX_TRIAGE_ROUNDS + 1):
        remaining = sum(len(v) for v in pending.values())
        if remaining == 0:
            break
        before = len(collected)
        decisions, error = triage_once(system_prompt, user_template, pending, args)
        if error:
            errors.append(error)
            break
        for decision in decisions:
            subject = decision.get("subject")
            if isinstance(subject, str) and subject not in judged:
                judged.add(subject)
                collected.append(decision)
        # Re-ask only for items still unjudged, across all three signal kinds.
        missing_candidates = [c for c in pending.get("newCandidates", []) if c.get("name") not in judged]
        missing_updates = [u for u in pending.get("updates", []) if u.get("name") not in judged]
        missing_problems = [p for p in pending.get("problems", []) if p.get("name") not in judged]
        if not (missing_candidates or missing_updates or missing_problems):
            break
        if len(collected) == before:
            # No progress at all: the model is refusing or broken, another round will not help.
            errors.append(f"{label}: model returned no new decisions in round {round_index}")
            break
        pending = {"updates": missing_updates, "problems": missing_problems, "newCandidates": missing_candidates}
    # Decisions are keyed by subject, so an item that shows up under two signal kinds
    # (e.g. a package with both a version update and a registry problem) only needs one
    # verdict. Count unique subjects, not raw rows, or the batch can never look complete.
    expected = len({item.get("name") for kind in payload.values() for item in kind})
    if expected and len(collected) < expected:
        errors.append(f"{label}: judged {len(collected)}/{expected} items after {MAX_TRIAGE_ROUNDS} round(s)")
    return collected, "；".join(errors)


def cmd_analyze(args: argparse.Namespace) -> int:
    signals = read_json(SIGNALS_FILE)
    enrich_updates_with_release_notes(signals)
    updates = signals.get("updates", [])
    problems = signals.get("problems", [])
    candidates = [{k: v for k, v in c.items() if k != "firstSeen"} for c in signals.get("newCandidates", [])]
    # Registry findings are handled deterministically by pending, with their own
    # identities. A model verdict for a same-name release must not swallow one.
    has_signals = bool(updates or candidates)
    if not has_signals and not args.force:
        write_json(REPORT_FILE, {"schemaVersion": WATCH_SCHEMA_VERSION, "generatedAt": utc_now(), "model": args.llm_model, "decisions": [], "note": "no version updates or new candidates to triage"})
        print("no version updates or new candidates; skipped LLM call")
        return 0
    if not resolve_providers(args):
        print("::warning::no LLM provider configured; skipping triage. Set LLM_API_KEY (or LLM_PROVIDERS) in Settings > Secrets and variables > Actions.")
        write_json(REPORT_FILE, {"schemaVersion": WATCH_SCHEMA_VERSION, "generatedAt": utc_now(), "model": args.llm_model, "decisions": [], "note": "no LLM provider configured; triage skipped"})
        return 0
    startup_provider_report(args)
    prompts_dir = WATCH_DIR / "prompts"
    system_prompt = (prompts_dir / "triage-system.md").read_text(encoding="utf-8")
    user_template = (prompts_dir / "triage-user.md").read_text(encoding="utf-8")

    # Batch so one malformed reply cannot lose the whole run. Registry signals are few
    # and high-value, so they always get their own call; candidates go 20 at a time.
    batches: list[tuple[str, dict[str, Any]]] = []
    if updates:
        batches.append(("updates", {"updates": updates, "problems": [], "newCandidates": []}))
    for i in range(0, len(candidates), TRIAGE_BATCH_SIZE):
        batches.append((f"candidates {i + 1}-{min(i + TRIAGE_BATCH_SIZE, len(candidates))}", {"updates": [], "problems": [], "newCandidates": candidates[i : i + TRIAGE_BATCH_SIZE]}))

    decisions: list[dict[str, Any]] = []
    errors: list[str] = []
    for label, payload in batches:
        found, error = triage_batch(system_prompt, user_template, payload, args, label)
        decisions.extend(found)
        if error:
            errors.append(error)
            print(f"::warning::{error}")

    note = "" if not errors else "部分批次判定失败：" + "；".join(errors)
    write_json(
        REPORT_FILE,
        {
            "schemaVersion": WATCH_SCHEMA_VERSION,
            "generatedAt": utc_now(),
            "model": args.llm_model,
            "decisions": decisions,
            "errors": errors,
            "providers": PROVIDER_USAGE,
            "note": note,
            "updatesCount": len(updates),
            "problemsCount": len(problems),
            "newCandidatesCount": len(candidates),
        },
    )
    print(f"wrote {REPORT_FILE.name} with {len(decisions)} decisions from {len(batches)} batch(es); {len(errors)} error(s)")
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    signals = read_json(SIGNALS_FILE)
    heading = "## 🔎 AI Cleaner rules bot"
    if "sourceError" in signals:
        output_report([heading, "", "> [!WARNING]", "> 主仓库 manifest 监视来源同步失败，本次跳过注册表巡检。",
                       f"> {md_cell(signals['sourceError'], 250)}", ""])
        return 0
    report = read_json(REPORT_FILE) if REPORT_FILE.is_file() else {"decisions": []}
    decisions = report.get("decisions", [])
    problems = outstanding_registry_problems(signals.get("problems", []), load_pending())

    lines = [heading, ""]
    lines += ["| 检查项 | 结果 |", "| --- | --- |"]
    lines.append(f"| 监视的包 | {sum(signals.get('sources', {}).values(), 0)} |")
    lines.append(f"| 版本更新 | {len(signals.get('updates', []))} |")
    lines.append(f"| ⚠️ 注册表查找异常 | {len(problems)} |")
    expected = [md_code(row["name"]) for row in signals.get("rows", []) if row["status"] == "expected-deprecation"]
    if expected:
        lines.append(f"| 兼容卸载项的已知弃用 | {', '.join(expected)} |")
    lines.append(f"| 新客户端候选 | {len(signals.get('newCandidates', []))} |")
    lines.append(f"| 建议追加规则 (extension) | {sum(1 for d in decisions if d.get('action') == 'extension')} |")
    lines.append(f"| 建议修改内置规则 (core) | {sum(1 for d in decisions if d.get('action') == 'core-change')} |")
    lines.append(f"| 建议新插件 | {sum(1 for d in decisions if d.get('action') == 'new-plugin')} |")
    lines.append(f"| 判定无需处理 | {sum(1 for d in decisions if d.get('action') == 'none')} |")
    used = report.get("providers") or []
    if used:
        chain = " → ".join("{0} ({1})".format(p["provider"], p["model"]) for p in used)
        lines.append("| 判定所用模型 | {0} |".format(md_cell(chain, 120)))
    lines.append("")

    if problems:
        lines += ["### ⚠️ 注册表查找异常", ""]
        lines += ["| 包 | 声明的类型 | 状态 | 实际 |", "| --- | --- | --- | --- |"]
        for row in problems:
            kind = "formula" if row["manager"] == "brew-formula" else ("cask" if row["manager"] == "brew-cask" else row["manager"])
            actual = row.get("actualKind", "—")
            state = {"missing": "不存在", "mislabelled": "类型标错", "unreachable": "查询失败", "deprecated": "已弃用"}.get(row["status"], row["status"])
            if row["status"] == "deprecated":
                actual = row.get("deprecatedNotice") or actual
            lines.append(f"| {md_code(row['name'])} | {md_cell(kind)} | {state} | {md_cell(actual, 160)} |")
        lines.append("")

    if signals.get("updates"):
        lines += ["<details><summary>版本更新明细</summary>", "", "| 包 | 客户端 | 上一版 → 最新版 | 发布时间 |", "| --- | --- | --- | --- |"]
        for row in signals["updates"]:
            previous = md_code(row.get("previous") or "—")
            published = (row.get("publishedAt") or "")[:10]
            lines.append(f"| {md_code(row['name'])} | {md_cell(row.get('clientId'))} | {previous} → {md_code(row['version'])} | {published} |")
        lines += ["", "</details>", ""]

    actionable = [d for d in decisions if d.get("action") in ("extension", "core-change", "new-plugin")]
    if actionable:
        lines += ["### 建议的规则变更", ""]
        labels = {"extension": "追加规则 (extension)", "core-change": "内置规则需修改 (core)", "new-plugin": "新插件"}
        for decision in actionable:
            lines.append(f"- **{md_cell(decision.get('subject'))}** · {labels.get(decision.get('action'), md_cell(decision.get('action')))}")
            if decision.get("reason"):
                lines.append(f"  - {md_cell(decision.get('reason'), 400)}")
            evidence = md_cell(decision.get("evidence"), 300)
            lines.append(f"  - 置信度 {md_cell(decision.get('confidence'))} · 证据：{evidence}")
        lines.append("")

    if signals.get("newCandidates"):
        lines += ["<details><summary>新客户端候选（待判定）</summary>", "", "| 名称 | 来源 | 热度 | 描述 |", "| --- | --- | --- | --- |"]
        for item in signals["newCandidates"][:40]:
            if item["manager"] == "github":
                heat = f"★{item['stars']}"
            elif item["manager"] == "brew-cask":
                heat = "v" + item.get("version", "").split(",")[0][:16]
            elif item["manager"] == "llm":
                heat = f"★{item.get('stars', 0)}" if item.get("stars") else "LLM"
            else:
                downloads = item.get("weeklyDownloads")
                heat = f"{downloads:,}/周" if isinstance(downloads, int) else md_cell(item.get("version") or "—")
            lines.append(f"| {md_cell(item['name'])} | {md_cell(item['manager'])} | {heat} | {md_cell(item.get('description'), 120)} |")
        lines += ["", "</details>", ""]

    if report.get("errors"):
        lines += ["> [!WARNING]", f"> {len(report['errors'])} 个判定批次失败，结果不完整（失败的候选下次巡检会重试）：", ">"]
        for error in report["errors"]:
            lines.append(f"> - {md_cell(error, 200)}")
        lines.append("")
    elif report.get("note"):
        lines += [f"> {md_cell(report['note'], 200)}", ""]

    output_report(lines)
    return 0


def output_report(lines: list[str]) -> None:
    body = "\n".join(lines)
    print(body)
    write_step_summary(summary_path(), body)


# ---------------------------------------------------------------------------
# LLM-driven discovery (weekly): ask the model what's new, then verify every URL.
# The model only proposes; a candidate reaches the tracker only if its homepage
# actually resolves and it is not already a known client.
# ---------------------------------------------------------------------------

LLM_DISCOVERY_FILE = WATCH_DIR / "llm-discovery.json"
MAX_LLM_CANDIDATES = 30


def discover_via_llm(baseline: dict[str, Any]) -> list[dict[str, Any]]:
    """Candidates the weekly LLM discovery verified. Empty between weekly runs or on failure."""
    if not LLM_DISCOVERY_FILE.is_file():
        return []
    doc = read_json(LLM_DISCOVERY_FILE)
    results = [dict(c) for c in doc.get("verified", [])]
    with_first_seen(baseline, results)
    return results


def http_status(url: str, timeout: int = 15) -> int:
    """Return the HTTP status for a URL, following redirects. 0 means unreachable."""
    if not url:
        return 0
    if not re.match(r"^https?://", url):
        url = "https://" + url
    request = urllib.request.Request(url, headers={"User-Agent": "ai-cleaner-rules-bot"}, method="HEAD")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status
    except urllib.error.HTTPError as error:
        # Some sites reject HEAD; a GET often works. 4xx/5xx after GET is a real miss.
        if error.code in (403, 405, 501):
            request = urllib.request.Request(url, headers={"User-Agent": "ai-cleaner-rules-bot"})
            try:
                with urllib.request.urlopen(request, timeout=timeout) as response:
                    return response.status
            except urllib.error.HTTPError as second:
                return second.code
            except Exception:  # noqa: BLE001
                return 0
        return error.code
    except Exception:  # noqa: BLE001
        return 0


def verify_llm_candidates(raw: list[dict[str, Any]], known_ids: set[str], known_casks: set[str], known_names: set[str], token: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Drop hallucinations: keep only candidates whose homepage resolves and which are not already covered.

    Returns (verified, rejected) where rejected carries a reason for the Step Summary.
    """
    verified: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        name = str(item.get("name") or "").strip()
        homepage = str(item.get("homepage") or "").strip()
        repo_slug = normalize_github_slug(str(item.get("github") or ""))
        slug = name.lower()
        slug = re.sub(r"[^a-z0-9-]", "-", slug).strip("-")
        if not name or slug in seen:
            continue
        seen.add(slug)
        if slug in known_ids or slug in known_casks or slug in known_names or CASK_TOKEN_ALIASES.get(slug) in known_ids:
            rejected.append({**item, "reason": "already supported"})
            continue
        status = http_status(homepage)
        if status == 0 or status >= 400:
            rejected.append({**item, "reason": f"homepage unreachable (HTTP {status or 'n/a'})"})
            continue
        stars, created = 0, ""
        if repo_slug:
            repo = tolerate(f"github repo {repo_slug}", lambda s=repo_slug: api_json(f"{GITHUB_API}/repos/{s}", github_token=token))
            if repo and "id" in repo:
                stars = repo.get("stargazers_count", 0)
                created = repo.get("created_at", "")
        verified.append(
            {
                "manager": "llm",
                "name": name,
                "description": str(item.get("description") or "").strip(),
                "homepage": homepage,
                "repositorySlug": repo_slug,
                "url": homepage or (f"https://github.com/{repo_slug}" if repo_slug else ""),
                "stars": stars,
                "createdAt": created,
                "category": str(item.get("category") or "").strip(),
                "claimedRelease": str(item.get("released") or "").strip(),
            }
        )
    return verified, rejected


def cmd_discover_llm(args: argparse.Namespace) -> int:
    if not resolve_providers(args):
        print("::warning::no LLM provider configured; skipping LLM discovery")
        return 0
    try:
        manifests = fetch_main_client_manifests(args.github_token)
        sources = build_sources(manifests)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        warn(f"could not refresh built-in client manifests: {error}")
        return 1
    known_names, _, known_casks, known_ids = known_sets([], manifests, sources)
    startup_provider_report(args)
    prompts_dir = WATCH_DIR / "prompts"
    system_prompt = (prompts_dir / "discover-system.md").read_text(encoding="utf-8")
    user_prompt = (prompts_dir / "discover-user.md").read_text(encoding="utf-8").replace("{{TODAY}}", utc_now()[:10])
    raw = extract_json(call_llm(system_prompt, user_prompt, args)).get("candidates", [])
    if not isinstance(raw, list):
        raise ValueError("LLM reply field 'candidates' must be a list")
    verified, rejected = verify_llm_candidates(raw, known_ids, known_casks, known_names, args.github_token)
    write_json(
        LLM_DISCOVERY_FILE,
        {"schemaVersion": WATCH_SCHEMA_VERSION, "generatedAt": utc_now(), "model": args.llm_model, "providers": PROVIDER_USAGE, "verified": verified, "rejected": rejected},
    )
    print(f"LLM proposed {len(raw)}; verified {len(verified)}; rejected {len(rejected)}")
    for item in rejected:
        print(f"  - {item.get('name')}: {item['reason']}")
    return 0


# ---------------------------------------------------------------------------
# Issue (single rolling tracker)
# ---------------------------------------------------------------------------

ISSUE_TITLE = "[rules-bot] AI Client Rule Changes — Pending Review"
ISSUE_LABEL = "rules-bot"
ACTION_LABELS = {
    "core-change": ("内置规则需修改", "qiyuanjuzheng/ai-cleaner"),
    "extension": ("追加规则 (extension)", "qiyuanjuzheng/ai-cleaner-plugins"),
    "new-plugin": ("新插件", "qiyuanjuzheng/ai-cleaner-plugins"),
}


def gh_api(method: str, path: str, token: str, payload: dict[str, Any] | None = None) -> Any:
    """Call the GitHub REST API with the token. Returns parsed JSON or None on 404."""
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        f"{GITHUB_API}{path}",
        data=body,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "User-Agent": "ai-cleaner-rules-bot", "Content-Type": "application/json"},
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT) as response:
            raw = response.read().decode("utf-8")
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise


def find_tracker_issue(token: str, repo: str) -> dict[str, Any] | None:
    query = f'repo:{repo} is:issue in:title "{ISSUE_TITLE}"'
    result = gh_api("GET", f"/search/issues?q={urllib.parse.quote(query)}", token) or {}
    items = result.get("items", [])
    if not items:
        return None
    return gh_api("GET", f"/repos/{repo}/issues/{items[0]['number']}", token)


def plugin_skeleton(decision: dict[str, Any], signals: dict[str, Any]) -> str:
    """Render a Client Pack v1 skeleton for a new-plugin decision. Paths are deliberately placeholders."""
    candidate = next((c for c in signals.get("newCandidates", []) if c["name"] == decision.get("subject")), {})
    raw_id = candidate.get("name", decision.get("subject", "new-client")).split("/")[-1].lower()
    pack_id = re.sub(r"[^a-z0-9-]", "-", raw_id).strip("-")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,38}", pack_id):
        pack_id = f"{pack_id}-ai" if len(pack_id) < 2 else pack_id
    name = candidate.get("name") or pack_id
    homepage = candidate.get("url", "")
    skeleton = {
        "$schema": "../../protocol/client-pack-v1.schema.json",
        "schemaVersion": "1.0",
        "id": pack_id,
        "kind": "client",
        "version": "0.1.0",
        "minCoreVersion": "2.0.0",
        "name": name,
        "homepage": homepage,
        "description": "TODO: 一句话描述该客户端的本地数据（会话/缓存/日志）",
        "protectedSummary": "TODO: 已保护哪些凭据/配置",
        "accentColor": "#5B6CFF",
        "platforms": {
            "macos": {"rules": [{"id": f"{pack_id}-cache", "displayName": "TODO 显示名", "path": "{caches}/TODO", "category": "cache", "mode": "directory", "explanation": "TODO 说明"}]},
            "windows": {"rules": [{"id": f"{pack_id}-cache", "displayName": "TODO 显示名", "path": "{localAppData}/TODO", "category": "cache", "mode": "directory", "explanation": "TODO 说明"}]},
            "linux": {"rules": [{"id": f"{pack_id}-cache", "displayName": "TODO 显示名", "path": "{xdgCache}/todo", "category": "cache", "mode": "directory", "explanation": "TODO 说明"}]},
        },
    }
    return "```json\n" + json.dumps(skeleton, ensure_ascii=False, indent=2) + "\n```"


REGISTRY_ITEM_PREFIX = "registry:"


def registry_problem_key(row: dict[str, Any]) -> str:
    """Identify an anomaly independently of release versions and LLM verdicts."""
    evidence = [row.get(field) or "" for field in ("clientId", "status", "actualKind", "deprecatedNotice")]
    fingerprint = hashlib.sha256(json.dumps(evidence).encode()).hexdigest()[:20]
    return f"{REGISTRY_ITEM_PREFIX}{row['manager']}:{row['name']}:{fingerprint}"


def outstanding_registry_problems(rows: list[dict[str, Any]], pending: dict[str, Any]) -> list[dict[str, Any]]:
    acknowledged = set(pending.get("acknowledgedRegistryProblems", []))
    return [row for row in rows if registry_problem_key(row) not in acknowledged]


def pending_key(decision: dict[str, Any]) -> str:
    """Stable identity for a tracker item across runs."""
    return decision.get("registryProblemKey") or f"{decision.get('action')}:{decision.get('subject')}"


def load_pending() -> dict[str, Any]:
    if PENDING_FILE.is_file():
        data = read_json(PENDING_FILE)
        return data if isinstance(data, dict) and "items" in data else {"items": {}}
    return {"items": {}}


def merge_pending(pending: dict[str, Any], decisions: list[dict[str, Any]], now: str) -> dict[str, Any]:
    """Add new actionable decisions; keep firstSeen for existing ones."""
    items = pending.get("items", {})
    for decision in decisions:
        if decision.get("action") not in ACTION_LABELS:
            continue
        key = pending_key(decision)
        if key not in items:
            items[key] = {**decision, "firstSeen": now}
        else:
            items[key] = {**decision, "firstSeen": items[key]["firstSeen"]}
    return {**pending, "schemaVersion": WATCH_SCHEMA_VERSION, "items": items}


def drop_covered_new_plugins(pending: dict[str, Any]) -> int:
    """Retire queued new-plugin items whose subject is a covered client.

    Discovery stops proposing covered products, but an item judged before the id/alias
    mapping existed never expires (new-plugin items are exempt from the TTL), so it
    would keep occupying one of the tracker issue's slots. Subjects match exactly — a
    shipped pack id, or a curated CASK_TOKEN_ALIASES token — never by name similarity,
    so a distinct client with a similar name stays queued.
    Returns the number of dropped items.
    """
    covered_ids = {m["id"] for m in local_plugin_manifests()}
    items = pending.get("items", {})
    covered = set()
    for key, item in items.items():
        if not isinstance(item, dict):
            continue
        subject = item.get("subject")
        if (
            item.get("action") == "new-plugin"
            and isinstance(subject, str)
            and (subject in covered_ids or CASK_TOKEN_ALIASES.get(subject) in covered_ids)
        ):
            covered.add(key)
    for key in covered:
        del items[key]
    return len(covered)


def checked_keys_in_issue(body: str) -> set[str]:
    """Keys whose checkbox the maintainer ticked: `- [x] <!-- rules-bot:key -->`."""
    keys: set[str] = set()
    for match in re.finditer(r"-\s+\[[xX]\][^\n]*?<!--\s*rules-bot:([^\s]+?)\s*-->", body):
        keys.add(match.group(1))
    return keys


def tracker_item(key: str, text: str) -> str:
    return f"- [ ] {text} <!-- rules-bot:{key} -->"


def prune_pending(pending: dict[str, Any], done: set[str], now: str) -> dict[str, Any]:
    """Drop ticked items and stale ones.

    new-plugin candidates that never made it into the visible top-N must not
    expire: the maintainer never had a chance to tick them. Only one of them
    that WAS shown and left unticked for the whole TTL is dropped.
    """
    cutoff = (datetime.now(timezone.utc) - timedelta(days=PENDING_TTL_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    items = {}
    for key, item in pending.get("items", {}).items():
        if key in done:
            continue
        expired = item.get("firstSeen", "") < cutoff
        if expired and item.get("action") != "new-plugin":
            continue
        items[key] = item
    return {**pending, "schemaVersion": WATCH_SCHEMA_VERSION, "items": items}


def record_tracker_checks(pending: dict[str, Any], checked: set[str], now: str) -> dict[str, Any]:
    """Persist checked registry fingerprints before removing their checkboxes."""
    acknowledged = set(pending.get("acknowledgedRegistryProblems", []))
    acknowledged.update(key for key in checked if key.startswith(REGISTRY_ITEM_PREFIX))

    # Migrate only legacy fallback items whose evidence uniquely identifies the
    # same registry problem. Free-text verdicts cannot identify a fingerprint.
    items = pending["items"]
    legacy_matches: dict[str, list[str]] = {}
    for key, item in items.items():
        if key.startswith(REGISTRY_ITEM_PREFIX):
            legacy_key = f"core-change:{item['subject']}"
            legacy = items.get(legacy_key)
            if legacy and all(legacy.get(field) == item[field] for field in ("reason", "evidence")):
                legacy_matches.setdefault(legacy_key, []).append(key)

    migrated = set()
    for legacy_key, matches in legacy_matches.items():
        if len(matches) == 1:
            migrated.add(legacy_key)
            if legacy_key in checked:
                acknowledged.add(matches[0])
            else:
                items[matches[0]]["firstSeen"] = min(items[matches[0]]["firstSeen"], items[legacy_key]["firstSeen"])

    if acknowledged:
        pending["acknowledgedRegistryProblems"] = sorted(acknowledged)
    if checked or migrated:
        return prune_pending(pending, checked | migrated | acknowledged, now)
    return pending


def cmd_pending(args: argparse.Namespace) -> int:
    """Merge today's actionable decisions into _watch/pending.json."""
    report = read_json(REPORT_FILE) if REPORT_FILE.is_file() else {"decisions": []}
    signals = read_json(SIGNALS_FILE) if SIGNALS_FILE.is_file() else {}
    if "sourceError" in signals:
        return 0
    pending = load_pending()
    decisions = list(report.get("decisions", []))
    for row in outstanding_registry_problems(signals.get("problems", []), pending):
        if row["status"] != "unreachable":
            decisions.append({
                "subject": row["name"], "action": "core-change", "confidence": "high",
                "reason": f"注册表异常：{row['status']}",
                "evidence": row.get("deprecatedNotice") or row.get("actualKind") or "",
                "registryProblemKey": registry_problem_key(row), "registryManager": row["manager"],
            })
    pending = merge_pending(pending, decisions, utc_now())
    dropped = drop_covered_new_plugins(pending)
    write_json(PENDING_FILE, pending)
    note = f"; dropped {dropped} already-covered item(s)" if dropped else ""
    print(f"pending tracker items: {len(pending['items'])}{note}")
    return 0


def cmd_verdicts(args: argparse.Namespace) -> int:
    """Persist the LLM's 'none' verdicts into baseline.discovered so those candidates are never re-sent."""
    report = read_json(REPORT_FILE) if REPORT_FILE.is_file() else {"decisions": []}
    signals = read_json(SIGNALS_FILE) if SIGNALS_FILE.is_file() else {}
    candidates = signals.get("newCandidates", [])
    decisions = report.get("decisions", [])
    if not candidates or not decisions:
        return 0
    baseline = load_baseline()
    recorded = record_verdicts(baseline, candidates, decisions)
    if recorded:
        baseline["updatedAt"] = utc_now()
        write_json(BASELINE_FILE, baseline)
    judged_none = sum(1 for d in decisions if d.get("action") == "none")
    print(f"recorded {recorded} new 'none' verdict(s); {judged_none} judged none this run")
    return 0


MAX_NEW_PLUGINS_PER_RUN = 5


def priority_key(decision: dict[str, Any]) -> tuple[int, str]:
    """Order new-plugin items so the most promising ones surface first."""
    confidence_rank = {"high": 0, "medium": 1, "low": 2}.get(str(decision.get("confidence", "")).lower(), 3)
    return (confidence_rank, str(decision.get("subject", "")).lower())


def write_skeletons(plugins: list[dict[str, Any]], signals: dict[str, Any]) -> Path:
    """Full Client Pack skeletons live in an artifact, not in the issue body."""
    lines = ["# Client Pack skeletons", "", "Generated by rules-bot. Every path is a TODO placeholder — verify before use.", ""]
    for decision in plugins:
        lines += [f"## {decision.get('subject')}", "", plugin_skeleton(decision, signals), ""]
    path = WATCH_DIR / "skeletons.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def render_issue_body(pending: dict[str, Any], report: dict[str, Any], signals: dict[str, Any], run_url: str) -> tuple[str, int]:
    decisions = list(pending.get("items", {}).values())
    core = [d for d in decisions if d.get("action") == "core-change"]
    extensions = [d for d in decisions if d.get("action") == "extension"]
    plugins = sorted([d for d in decisions if d.get("action") == "new-plugin"], key=priority_key)
    actionable = len(core) + len(extensions) + len(plugins)

    lines = [
        f"> 这个 Issue 由 [rules-bot]({run_url or 'https://github.com/qiyuanjuzheng/ai-cleaner-plugins/actions/workflows/rules-bot.yml'}) 每天自动更新。处理完一项就把它的 `- [ ]` 改成 `- [x]`，下次巡检会自动移除；{PENDING_TTL_DAYS} 天内没再出现变化的项也会自动消失。",
        "",
        f"最近一次巡检：{report.get('generatedAt', utc_now())} · 模型 `{report.get('model', '')}`",
        "",
    ]
    if actionable == 0:
        lines += [
            "## ✅ Nothing pending",
            "",
            "No registry findings or rule changes are awaiting review.",
            "The next scheduled check runs daily; this issue stays open as the permanent tracker.",
            "",
        ]
        return "\n".join(lines), 0

    def section(title: str, intro: str, items: list[dict[str, Any]]) -> None:
        if not items:
            return
        lines.extend(["## " + title, "", intro, ""])
        for d in items:
            subject = f"**{md_cell(d.get('subject'))}**"
            if d.get("registryManager"):
                subject += f" ({md_cell(d['registryManager'])})"
            head = f"{subject} — {md_cell(d.get('reason'), 300)}"
            lines.append(tracker_item(pending_key(d), head))
            lines.append(f"  - 置信度 `{md_cell(d.get('confidence'))}` · 证据：{md_cell(d.get('evidence'), 300)} · 首次发现 {(d.get('firstSeen') or '')[:10]}")
        lines.append("")

    section("需要在本仓库修改内置规则", "改 `clients/<id>/manifest.json`，走正常 PR 与发版。改完回这里勾掉。", core)
    section("去 `ai-cleaner-plugins` 追加 extension pack", "只追加扫描路径，不涉及卸载和受保护路径。", extensions)

    if plugins:
        shown = plugins[:MAX_NEW_PLUGINS_PER_RUN]
        hidden = len(plugins) - len(shown)
        intro = (
            f"每周最多列 {MAX_NEW_PLUGINS_PER_RUN} 个，按置信度排序；处理完的勾掉后下一批自动补上。"
            "**路径必须核实**，不要直接用 LLM 猜的。"
        )
        section("去 `ai-cleaner-plugins` 新建 client pack", intro, shown)
        if hidden:
            lines += [f"> 另有 {hidden} 个候选在队列里，等上面这些处理完再出现。", ""]
        run_hint = run_url or "最近一次运行"
        lines += [
            f"**Client Pack 骨架**（路径均为 TODO 占位）：见 [本次运行的 artifacts]({run_hint}) 里的 `skeletons.md`。",
            "",
        ]
    return "\n".join(lines), actionable


def cmd_open_issue(args: argparse.Namespace) -> int:
    """Sync the single rolling tracker issue from _watch/pending.json.

    Maintainer workflow: tick a `- [ ]` checkbox in the issue. The next run reads the
    issue body, drops ticked keys from pending.json, and rewrites the body.
    """
    token = args.issue_token or args.github_token
    if not token:
        print("::warning::no GitHub token; skipping issue update")
        return 0
    if args.repo != args.fallback_repo and not args.issue_token:
        # The default GITHUB_TOKEN cannot write issues in another repository. Say so
        # instead of failing with an opaque 403 later.
        print(f"::warning::MAIN_REPO_ISSUE_TOKEN is not configured; falling back to the plugin repo for the tracker issue")
        args.repo = args.fallback_repo
    pending = load_pending()
    report = read_json(REPORT_FILE) if REPORT_FILE.is_file() else {}
    signals = read_json(SIGNALS_FILE) if SIGNALS_FILE.is_file() else {}
    run_url = os.environ.get("GITHUB_RUN_URL", "")
    existing = find_tracker_issue(token, args.repo)

    body = existing.get("body") if existing and existing.get("state") == "open" else None
    checked = checked_keys_in_issue(body or "")
    if args.tracker_phase == "publish":
        acknowledged = set(pending.get("acknowledgedRegistryProblems", []))
        if any(key in pending["items"] or (key.startswith(REGISTRY_ITEM_PREFIX) and key not in acknowledged) for key in checked):
            warn("tracker changed since acknowledgements were saved; leaving new checkboxes for the next run")
            return 0
    else:
        pending = record_tracker_checks(pending, checked, utc_now())
        write_json(PENDING_FILE, pending)
        if args.tracker_phase == "acknowledge":
            return 0

    plugins = [d for d in pending.get("items", {}).values() if d.get("action") == "new-plugin"]
    if plugins:
        write_skeletons(plugins, signals)
    body, actionable = render_issue_body(pending, report, signals, run_url)
    if existing:
        number = existing["number"]
        # The issue is a permanent dashboard: it stays open even when empty so the
        # pin, the history and the last run time survive. Closing it would drop the
        # pin and lose the only stable entry point.
        patch = {"body": body}
        if existing.get("state") != "open":
            patch["state"] = "open"
        if existing.get("state") != "open" or existing.get("body") != body or existing.get("title") != ISSUE_TITLE:
            patch["title"] = ISSUE_TITLE
            gh_api("PATCH", f"/repos/{args.repo}/issues/{number}", token, patch)
            print(f"updated tracker issue #{number} ({actionable} actionable)")
        return 0
    created = gh_api("POST", f"/repos/{args.repo}/issues", token, {"title": ISSUE_TITLE, "body": body, "labels": [ISSUE_LABEL]})
    print(f"created tracker issue #{created['number']} ({actionable} actionable)")
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--github-token", default=os.environ.get("GITHUB_TOKEN", ""))
    sub = parser.add_subparsers(dest="command", required=True)

    sources = sub.add_parser("sources", help="rebuild _watch/sources.json from built-in client manifests")
    sources.set_defaults(func=cmd_sources)

    collect = sub.add_parser("collect", help="query registries and refresh baseline + signals")
    collect.set_defaults(func=cmd_collect)

    analyze = sub.add_parser("analyze", help="LLM triage of collected signals")
    analyze.add_argument("--llm-api-key", default=os.environ.get("LLM_API_KEY", ""))
    analyze.add_argument("--llm-base-url", default=os.environ.get("LLM_BASE_URL", ""))
    analyze.add_argument("--llm-model", default=os.environ.get("LLM_MODEL", "glm-4.5"))
    analyze.add_argument("--force", action="store_true", help="call the LLM even when nothing changed")
    analyze.set_defaults(func=cmd_analyze)

    report = sub.add_parser("report", help="print Markdown summary")
    report.set_defaults(func=cmd_report)

    issue = sub.add_parser("open-issue", help="create or update the single rolling tracker issue")
    issue.add_argument("--repo", default=os.environ.get("RULES_BOT_ISSUE_REPO", "qiyuanjuzheng/ai-cleaner"))
    issue.add_argument("--fallback-repo", default=os.environ.get("GITHUB_REPOSITORY", "qiyuanjuzheng/ai-cleaner-plugins"))
    issue.add_argument("--issue-token", default=os.environ.get("MAIN_REPO_ISSUE_TOKEN", ""))
    issue.add_argument("--tracker-phase", choices=("acknowledge", "publish"),
                       help="record checkboxes or publish a tracker from already persisted acknowledgements")
    issue.set_defaults(func=cmd_open_issue)

    pending = sub.add_parser("pending", help="merge today's actionable decisions into _watch/pending.json")
    pending.set_defaults(func=cmd_pending)

    verdicts = sub.add_parser("verdicts", help="remember candidates the LLM judged 'none' so they are not re-sent")
    verdicts.set_defaults(func=cmd_verdicts)

    discover_llm = sub.add_parser("discover-llm", help="weekly: ask the LLM what new AI clients exist, verify URLs, save survivors")
    discover_llm.add_argument("--llm-api-key", default=os.environ.get("LLM_API_KEY", ""))
    discover_llm.add_argument("--llm-base-url", default=os.environ.get("LLM_BASE_URL", ""))
    discover_llm.add_argument("--llm-model", default=os.environ.get("LLM_MODEL", "glm-4.5"))
    discover_llm.set_defaults(func=cmd_discover_llm)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
