#!/usr/bin/env python3
"""Validate Client Pack v1 plugin directories and optionally build registry.json."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, ValidationError
from referencing import Registry
from referencing.jsonschema import DRAFT202012

REPO = Path(__file__).resolve().parents[1]
PROTOCOL_DIR = REPO / "protocol"
CLIENTS_DIR = REPO / "clients"
PROTOCOL_BASE_URI = "https://qiyuanjuzheng.github.io/ai-cleaner/protocol/"

ALLOWED_FILES = {
    "manifest.json",
    "logo.png",
    "logo-light.png",
    "logo-dark.png",
    "i18n/en.json",
    "i18n/zh-CN.json",
}
ALLOWED_DIRS = {"i18n"}
PNG_FILES = {"logo.png", "logo-light.png", "logo-dark.png"}
I18N_FILES = {"i18n/en.json", "i18n/zh-CN.json"}
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

MAX_MANIFEST_BYTES = 256 * 1024
MAX_ASSET_BYTES = 128 * 1024

WINDOWS_RESERVED_NAMES = {
    "con",
    "prn",
    "aux",
    "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}

PLATFORM_ORDER = ("macos", "windows", "linux")
ROOTS = {
    "macos": {"home", "appSupport", "caches", "logs", "tmp"},
    "windows": {"home", "appData", "localAppData", "tmp"},
    "linux": {"home", "xdgConfig", "xdgCache", "xdgData", "tmp"},
}
INSTALL_ROOTS = {**ROOTS, "macos": ROOTS["macos"] | {"applications"}}
ROOT_PATTERN = re.compile(r"\{([A-Za-z]+)\}/(.+)")
PARAMETER_PATTERN = re.compile(r"\{\{([A-Za-z][A-Za-z0-9]*)\}\}")


def read_json_bytes(raw: bytes, label: str) -> Any:
    def unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"{label}: duplicate JSON key {key!r}")
            result[key] = value
        return result

    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{label}: invalid UTF-8 encoding: {exc}") from exc
    try:
        return json.loads(text, object_pairs_hook=unique_keys)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{label}: invalid JSON: {exc}") from exc


def build_schema_validators() -> tuple[Draft202012Validator, Draft202012Validator]:
    schema_files = (
        "rules-v1.schema.json",
        "install-rules-v1.schema.json",
        "client-pack-v1.schema.json",
        "registry-v1.schema.json",
    )
    loaded: dict[str, dict[str, Any]] = {}
    resources: list[tuple[str, Any]] = []
    for filename in schema_files:
        schema_obj = json.loads((PROTOCOL_DIR / filename).read_text(encoding="utf-8"))
        loaded[filename] = schema_obj
        resource = DRAFT202012.create_resource(schema_obj)
        resources.append((PROTOCOL_BASE_URI + filename, resource))
        if "$id" in schema_obj:
            resources.append((schema_obj["$id"], resource))

    registry = Registry().with_resources(resources)
    client_pack_validator = Draft202012Validator(
        loaded["client-pack-v1.schema.json"],
        registry=registry,
    )
    registry_validator = Draft202012Validator(
        loaded["registry-v1.schema.json"],
        registry=registry,
    )
    return client_pack_validator, registry_validator


def load_builtin_catalog() -> tuple[set[str], dict[str, dict[str, Any]]]:
    builtin_ids: set[str] = set()
    templates: dict[str, dict[str, Any]] = {}
    order_path = CLIENTS_DIR / "_order.json"
    if order_path.is_file():
        order_doc = json.loads(order_path.read_text(encoding="utf-8"))
        for cid in order_doc.get("clients", []):
            if isinstance(cid, str) and cid:
                builtin_ids.add(cid)
    if CLIENTS_DIR.is_dir():
        for entry in CLIENTS_DIR.iterdir():
            if entry.is_dir() and not entry.name.startswith("_") and (entry / "manifest.json").is_file():
                builtin_ids.add(entry.name)
    templates_path = CLIENTS_DIR / "_templates.json"
    if templates_path.is_file():
        templates_doc = json.loads(templates_path.read_text(encoding="utf-8"))
        for tpl_name, tpl_body in templates_doc.get("templates", {}).items():
            templates.setdefault(tpl_name, tpl_body)
    return builtin_ids, templates


def split_path(path: str, platform: str, roots: dict[str, set[str]]) -> tuple[str, str]:
    match = ROOT_PATTERN.fullmatch(path)
    if match is None or match[1] not in roots[platform]:
        raise ValueError(f"invalid {platform} path root in {path!r}")
    components = match[2].split("/")
    wildcard_count = 0
    for component in components:
        if component in {"", ".", ".."} or any(
            char in "~\\{}:\x00" or ord(char) < 32 for char in component
        ):
            raise ValueError(f"invalid path component in {path!r}")
        if "*" in component:
            if not component.endswith("*") or component.count("*") > 1:
                raise ValueError(f"wildcard must be a single trailing '*' in {path!r}")
            wildcard_count += 1
            if wildcard_count > 1:
                raise ValueError(f"at most one wildcard segment allowed in {path!r}")
            prefix = component[:-1]
            if len(prefix) < 3 or prefix.startswith("."):
                raise ValueError(f"wildcard prefix must be at least 3 non-hidden chars in {path!r}")
            check_part = prefix
        else:
            check_part = component
        if platform == "windows":
            if check_part.rstrip(" .") != check_part or any(char in '*?<>|"' for char in check_part):
                raise ValueError(f"invalid Windows path component in {path!r}")
    return match[1], match[2]


def render_text(value: str, parameters: dict[str, Any]) -> str:
    def substitute(match: re.Match[str]) -> str:
        argument = parameters.get(match[1])
        if not isinstance(argument, str):
            raise ValueError(f"template parameter {match[1]} must be a string here")
        return argument

    rendered = PARAMETER_PATTERN.sub(substitute, value)
    if "{{" in rendered or "}}" in rendered:
        raise ValueError(f"unexpanded template parameter in {rendered!r}")
    return rendered


def expand_rule(entry: dict[str, Any], templates: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    if "use" not in entry:
        return [entry]

    template_name = entry["use"]
    template = templates.get(template_name)
    if template is None:
        raise ValueError(f"unknown template {template_name!r}")

    arguments = dict(entry["with"])
    if template_name == "electronCache" and "includeCachedData" not in arguments:
        arguments["includeCachedData"] = False
    if set(arguments.keys()) != set(template["params"]):
        raise ValueError(f"{template_name} requires parameters {', '.join(template['params'])}")

    expanded_rules: list[dict[str, Any]] = []
    for rule in template["rules"]:
        if "when" in rule:
            parameter = PARAMETER_PATTERN.fullmatch(rule["when"])[1]
            if not isinstance(arguments.get(parameter), bool):
                raise ValueError(f"template condition {parameter} requires a boolean")
            if not arguments[parameter]:
                continue
        expanded = {key: value for key, value in rule.items() if key != "when"}
        for key in ("id", "displayName", "explanation", "path"):
            if key in expanded:
                expanded[key] = render_text(expanded[key], arguments)
        if "paths" in expanded:
            expanded["paths"] = {
                plat: [render_text(p, arguments) for p in val]
                if isinstance(val, list)
                else render_text(val, arguments)
                for plat, val in expanded["paths"].items()
            }
        expanded_rules.append(expanded)
    return expanded_rules


def collect_pack_files(pack_dir: Path) -> dict[str, bytes]:
    if pack_dir.is_symlink():
        raise ValueError(f"{pack_dir.name}: pack root must not be a symlink")
    if not pack_dir.is_dir():
        raise ValueError(f"{pack_dir}: pack path is not a directory")

    discovered: dict[str, bytes] = {}

    def walk_dir(current: Path, rel_prefix: str) -> None:
        with os.scandir(current) as it:
            entries = sorted(it, key=lambda e: e.name)
        for entry in entries:
            rel_posix = f"{rel_prefix}/{entry.name}" if rel_prefix else entry.name
            if entry.is_symlink():
                raise ValueError(f"{pack_dir.name}: symlink is forbidden: {rel_posix}")
            if entry.is_dir(follow_symlinks=False):
                if rel_posix not in ALLOWED_DIRS:
                    raise ValueError(f"{pack_dir.name}: disallowed directory: {rel_posix}")
                walk_dir(Path(entry.path), rel_posix)
                continue
            if not entry.is_file(follow_symlinks=False):
                raise ValueError(f"{pack_dir.name}: disallowed file type: {rel_posix}")
            if rel_posix not in ALLOWED_FILES:
                raise ValueError(f"{pack_dir.name}: disallowed file: {rel_posix}")

            raw = Path(entry.path).read_bytes()
            max_bytes = MAX_MANIFEST_BYTES if rel_posix == "manifest.json" else MAX_ASSET_BYTES
            if len(raw) == 0:
                raise ValueError(f"{pack_dir.name}: {rel_posix} must not be empty")
            if len(raw) > max_bytes:
                raise ValueError(
                    f"{pack_dir.name}: {rel_posix} exceeds max size ({len(raw)} > {max_bytes} bytes)"
                )
            if rel_posix in PNG_FILES and not raw.startswith(PNG_MAGIC):
                raise ValueError(f"{pack_dir.name}: {rel_posix} has invalid PNG magic bytes")
            discovered[rel_posix] = raw

    walk_dir(pack_dir, "")
    if "manifest.json" not in discovered:
        raise ValueError(f"{pack_dir.name}: missing required manifest.json")
    return discovered


def validate_i18n_bundle(data: Any, rel_path: str, pack_name: str) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ValueError(f"{pack_name}: {rel_path} i18n bundle must be a JSON object")

    allowed_top = {"name", "description", "protectedSummary", "rules", "installEntries"}
    unknown_top = set(data.keys()) - allowed_top
    if unknown_top:
        raise ValueError(
            f"{pack_name}: {rel_path} i18n contains unexpected keys: {', '.join(sorted(unknown_top))}"
        )

    for key in ("name", "description", "protectedSummary"):
        if key in data:
            val = data[key]
            if not isinstance(val, str) or not val:
                raise ValueError(f"{pack_name}: {rel_path} i18n field {key!r} must be a non-empty string")

    if "rules" in data:
        rules_map = data["rules"]
        if not isinstance(rules_map, dict):
            raise ValueError(f"{pack_name}: {rel_path} i18n field 'rules' must be an object")
        for rule_id, rule_copy in rules_map.items():
            if not isinstance(rule_id, str) or not rule_id or not isinstance(rule_copy, dict):
                raise ValueError(
                    f"{pack_name}: {rel_path} i18n rules[{rule_id!r}] must be an object"
                )
            unknown_rule_keys = set(rule_copy.keys()) - {"displayName", "explanation"}
            if unknown_rule_keys:
                raise ValueError(
                    f"{pack_name}: {rel_path} i18n rules[{rule_id!r}] has unexpected keys: {', '.join(sorted(unknown_rule_keys))}"
                )
            for field_name, field_val in rule_copy.items():
                if not isinstance(field_val, str) or not field_val:
                    raise ValueError(
                        f"{pack_name}: {rel_path} i18n rules[{rule_id!r}].{field_name} must be a non-empty string"
                    )

    if "installEntries" in data:
        entries_map = data["installEntries"]
        if not isinstance(entries_map, dict):
            raise ValueError(f"{pack_name}: {rel_path} i18n field 'installEntries' must be an object")
        for entry_id, entry_label in entries_map.items():
            if not isinstance(entry_id, str) or not entry_id or not isinstance(entry_label, str) or not entry_label:
                raise ValueError(
                    f"{pack_name}: {rel_path} i18n installEntries[{entry_id!r}] must be a non-empty string"
                )

    return data


def validate_pack(
    pack_dir: Path,
    client_pack_validator: Draft202012Validator,
    builtin_ids: set[str],
    templates: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    files = collect_pack_files(pack_dir)
    manifest = read_json_bytes(files["manifest.json"], f"{pack_dir.name}/manifest.json")

    if isinstance(manifest, dict):
        raw_id = manifest.get("id")
        if isinstance(raw_id, str) and raw_id in WINDOWS_RESERVED_NAMES:
            raise ValueError(f"{pack_dir.name}: id {raw_id!r} is a Windows reserved device name")

    try:
        client_pack_validator.validate(manifest)
    except ValidationError as exc:
        path_str = ".".join(str(part) for part in exc.absolute_path) or "<root>"
        raise ValueError(
            f"{pack_dir.name}: manifest.json schema error at {path_str}: {exc.message}"
        ) from exc

    for field in ("sharedTempLockMarkers", "clientDataProtection", "sessionIndexAdapter", "encodedProjectNameMarkers"):
        if field in manifest:
            raise ValueError(f"{pack_dir.name}: {field} requires a built-in client")

    plugin_id = manifest["id"]
    if pack_dir.name != plugin_id:
        raise ValueError(
            f"{pack_dir.name}: directory name {pack_dir.name!r} must match manifest id {plugin_id!r}"
        )

    if manifest["kind"] == "client" and plugin_id in builtin_ids:
        raise ValueError(
            f"{pack_dir.name}: client plugin id {plugin_id!r} collides with built-in client"
        )

    for platform, entry in manifest["platforms"].items():
        seen_rule_ids: set[str] = set()
        for raw_rule in entry["rules"]:
            for rule in expand_rule(raw_rule, templates):
                if "workspaceCompletion" in rule:
                    raise ValueError(f"{pack_dir.name}: workspaceCompletion requires a built-in client")
                metadata = rule.get("sessionMetadata", {})
                if "directoryAdapter" in metadata or "artifactAdapter" in metadata:
                    raise ValueError(f"{pack_dir.name}: private session adapters require a built-in client")
                rule_id = rule["id"]
                if rule_id in seen_rule_ids:
                    raise ValueError(
                        f"{pack_dir.name}: duplicate rule id {rule_id!r} on platform {platform}"
                    )
                seen_rule_ids.add(rule_id)

                if "path" in rule:
                    split_path(rule["path"], platform, ROOTS)
                else:
                    if platform not in rule["paths"]:
                        raise ValueError(
                            f"{pack_dir.name}: rule {rule_id!r} paths missing platform {platform}"
                        )
                    plat_paths = rule["paths"][platform]
                    path_list = plat_paths if isinstance(plat_paths, list) else [plat_paths]
                    for p in path_list:
                        split_path(p, platform, ROOTS)

        uninstall = entry.get("uninstall")
        if uninstall:
            seen_uninstall_ids: set[str] = set()
            for section in ("apps", "binaries"):
                for item in uninstall.get(section, []):
                    item_id = item["id"]
                    if item_id in seen_uninstall_ids:
                        raise ValueError(
                            f"{pack_dir.name}: duplicate uninstall id {item_id!r} on platform {platform}"
                        )
                    seen_uninstall_ids.add(item_id)
                    for p in item["paths"]:
                        split_path(p, platform, INSTALL_ROOTS)
            for item in uninstall.get("packages", []):
                item_id = item["id"]
                if item_id in seen_uninstall_ids:
                    raise ValueError(
                        f"{pack_dir.name}: duplicate uninstall id {item_id!r} on platform {platform}"
                    )
                seen_uninstall_ids.add(item_id)
            for section in ("residues", "dataRoots"):
                for item in uninstall.get(section, []):
                    item_id = item["id"]
                    if item_id in seen_uninstall_ids:
                        raise ValueError(
                            f"{pack_dir.name}: duplicate uninstall id {item_id!r} on platform {platform}"
                        )
                    seen_uninstall_ids.add(item_id)
                    split_path(item["path"], platform, INSTALL_ROOTS)

    i18n_bundles: dict[str, dict[str, Any]] = {}
    for rel_path in sorted(I18N_FILES):
        if rel_path in files:
            bundle = read_json_bytes(files[rel_path], f"{pack_dir.name}/{rel_path}")
            i18n_bundles[rel_path] = validate_i18n_bundle(bundle, rel_path, pack_dir.name)

    file_digests = {
        rel_path: {
            "sha256": hashlib.sha256(files[rel_path]).hexdigest(),
            "bytes": len(files[rel_path]),
        }
        for rel_path in sorted(files.keys())
    }

    return {
        "manifest": manifest,
        "i18n": i18n_bundles,
        "files": file_digests,
    }


def has_nonempty_uninstall(manifest: dict[str, Any]) -> bool:
    for entry in manifest["platforms"].values():
        uninstall = entry.get("uninstall")
        if isinstance(uninstall, dict) and any(bool(v) for v in uninstall.values()):
            return True
    return False


def build_registry(
    packs: list[dict[str, Any]],
    base_url: str,
    registry_validator: Draft202012Validator,
) -> dict[str, Any]:
    if not base_url.startswith("https://"):
        raise ValueError(f"--base-url must start with https:// (got {base_url!r})")
    if not base_url.endswith("/"):
        base_url = base_url + "/"

    plugins: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for pack in sorted(packs, key=lambda p: p["manifest"]["id"]):
        manifest = pack["manifest"]
        plugin_id = manifest["id"]
        if plugin_id in seen_ids:
            raise ValueError(f"duplicate plugin id {plugin_id!r} in registry")
        seen_ids.add(plugin_id)

        entry: dict[str, Any] = {
            "id": plugin_id,
            "kind": manifest["kind"],
            "version": manifest["version"],
            "minCoreVersion": manifest["minCoreVersion"],
            "name": manifest["name"],
            "description": manifest["description"],
            "platforms": [p for p in PLATFORM_ORDER if p in manifest["platforms"]],
            "hasUninstall": has_nonempty_uninstall(manifest),
            "files": pack["files"],
        }
        if "extendsClientId" in manifest:
            entry["extendsClientId"] = manifest["extendsClientId"]
        if "author" in manifest:
            entry["author"] = manifest["author"]
        if "homepage" in manifest:
            entry["homepage"] = manifest["homepage"]
        if "accentColor" in manifest:
            entry["accentColor"] = manifest["accentColor"]

        en_bundle = pack["i18n"].get("i18n/en.json", {})
        if isinstance(en_bundle.get("description"), str) and en_bundle["description"]:
            entry["descriptionEn"] = en_bundle["description"]

        plugins.append(entry)

    registry = {
        "registryVersion": "1.0",
        "generatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "baseUrl": base_url,
        "plugins": plugins,
    }
    try:
        registry_validator.validate(registry)
    except ValidationError as exc:
        path_str = ".".join(str(part) for part in exc.absolute_path) or "<root>"
        raise ValueError(f"generated registry schema error at {path_str}: {exc.message}") from exc
    return registry


def discover_pack_dirs(target: Path) -> tuple[bool, list[Path]]:
    if target.is_symlink():
        raise ValueError(f"target path must not be a symlink: {target}")
    if not target.exists() or not target.is_dir():
        raise ValueError(f"target path must be an existing directory: {target}")

    if (target / "manifest.json").exists() or (target / "manifest.json").is_symlink():
        return True, [target]

    pack_dirs: list[Path] = []
    with os.scandir(target) as it:
        entries = sorted(it, key=lambda e: e.name)
    for entry in entries:
        if entry.is_symlink():
            raise ValueError(f"plugins root must not contain symlinks: {entry.name}")
        if not entry.is_dir(follow_symlinks=False):
            raise ValueError(f"plugins root contains disallowed file: {entry.name}")
        pack_dirs.append(Path(entry.path))

    if not pack_dirs:
        raise ValueError(f"no plugin pack directories found in {target}")
    return False, pack_dirs


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Validate Client Pack v1 directories and optionally build registry.json."
    )
    parser.add_argument(
        "target",
        type=Path,
        help="Path to a single plugin pack directory or a plugins root directory.",
    )
    parser.add_argument(
        "--build-registry",
        type=Path,
        default=None,
        help="Write generated registry.json to this path.",
    )
    parser.add_argument(
        "--base-url",
        type=str,
        default=None,
        help="HTTPS base URL ending with '/' for --build-registry.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])
    if (args.build_registry is None) != (args.base_url is None):
        print(
            "Error: --build-registry and --base-url must be provided together.",
            file=sys.stderr,
        )
        return 2

    try:
        client_pack_validator, registry_validator = build_schema_validators()
        builtin_ids, templates = load_builtin_catalog()
        is_single, pack_dirs = discover_pack_dirs(args.target)
        if is_single and args.build_registry is not None:
            raise ValueError("--build-registry requires a plugins root directory, not a single pack")

        validated_packs = [
            validate_pack(pack_dir, client_pack_validator, builtin_ids, templates)
            for pack_dir in pack_dirs
        ]

        if args.build_registry is not None:
            registry = build_registry(validated_packs, args.base_url, registry_validator)
            args.build_registry.parent.mkdir(parents=True, exist_ok=True)
            args.build_registry.write_text(
                json.dumps(registry, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
    except ValueError as exc:
        print(f"Validation failed: {exc}", file=sys.stderr)
        return 1

    print(f"Validated {len(validated_packs)} client pack(s) successfully.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
