#!/usr/bin/env python3
"""Prune GitHub Releases so each distro version keeps at most N newest.

A "distro version" is a Vagrant box name (`vagrant_box_name`), e.g.
`almalinux-10` or `ubuntu-24.04`. GitHub Release tags follow
`{box}-{version}` (see BUILD.md).

Does not talk to HCP / Vagrant Cloud. Only GitHub Releases and
`boxes/*.json` catalogs.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path
from typing import Iterable
from urllib.parse import unquote, urlparse


DEFAULT_KEEP = 5
CATALOG_NAMESPACE = "cloud-image/"


def _unquote_yaml_scalar(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
        return value[1:-1]
    return value


def box_names_from_catalogs(boxes_dir: Path) -> set[str]:
    names: set[str] = set()
    if not boxes_dir.is_dir():
        return names
    for path in boxes_dir.glob("*.json"):
        names.add(path.stem)
        try:
            catalog = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        catalog_name = catalog.get("name")
        if isinstance(catalog_name, str) and catalog_name.startswith(CATALOG_NAMESPACE):
            names.add(catalog_name[len(CATALOG_NAMESPACE) :])
    return {name for name in names if name}


def box_names_from_distros(text: str) -> set[str]:
    """Parse `distros.yaml` box names: `{distro.code}-{release.code|version}`."""
    names: set[str] = set()
    distro_code: str | None = None
    release_code: str | None = None
    release_version: str | None = None

    def flush_release() -> None:
        nonlocal release_code, release_version
        suffix = release_code if release_code is not None else release_version
        if distro_code and suffix:
            names.add(f"{distro_code}-{suffix}")
        release_code = None
        release_version = None

    for raw in text.splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        if line.startswith("- name:"):
            flush_release()
            distro_code = None
            continue
        match = re.match(r"^  code:\s*(.+)$", line)
        if match:
            distro_code = _unquote_yaml_scalar(match.group(1))
            continue
        if re.match(r"^  - name:", line):
            flush_release()
            continue
        match = re.match(r"^    code:\s*(.+)$", line)
        if match:
            release_code = _unquote_yaml_scalar(match.group(1))
            continue
        match = re.match(r"^    version:\s*(.+)$", line)
        if match:
            release_version = _unquote_yaml_scalar(match.group(1))
            continue
    flush_release()
    return names


def load_box_names(boxes_dir: Path | None, distros_path: Path | None) -> set[str]:
    names: set[str] = set()
    if boxes_dir is not None:
        names.update(box_names_from_catalogs(boxes_dir))
    if distros_path is not None and distros_path.is_file():
        names.update(box_names_from_distros(distros_path.read_text(encoding="utf-8")))
    return names


def match_release_tag(tag: str, box_names: Iterable[str]) -> tuple[str, str] | None:
    """Return `(box, version)` for `{box}-{version}` using the longest box prefix."""
    for box in sorted(box_names, key=len, reverse=True):
        prefix = f"{box}-"
        if tag.startswith(prefix) and len(tag) > len(prefix):
            return box, tag[len(prefix) :]
    return None


def published_sort_key(release: dict) -> tuple[str, str, str]:
    return (
        str(release.get("publishedAt") or ""),
        str(release.get("createdAt") or ""),
        str(release.get("tagName") or ""),
    )


def plan_prune(
    releases: Iterable[dict],
    box_names: Iterable[str],
    keep: int = DEFAULT_KEEP,
) -> dict:
    """Group published releases by box and split into keep / delete lists.

    Newest (by GitHub `publishedAt`, then `createdAt`, then tag) are kept.
    Drafts are ignored. Tags that do not match a known box are unmatched.
    """
    if keep < 1:
        raise ValueError("keep must be >= 1")

    box_names = set(box_names)
    grouped: dict[str, list[dict]] = defaultdict(list)
    unmatched: list[dict] = []
    skipped_drafts: list[dict] = []

    for release in releases:
        if release.get("isDraft"):
            skipped_drafts.append(release)
            continue
        tag = release.get("tagName") or ""
        matched = match_release_tag(tag, box_names)
        if matched is None:
            unmatched.append(release)
            continue
        box, version = matched
        item = dict(release)
        item["box"] = box
        item["version"] = version
        grouped[box].append(item)

    keep_by_box: dict[str, list[dict]] = {}
    delete_by_box: dict[str, list[dict]] = {}
    for box, items in grouped.items():
        items.sort(key=published_sort_key, reverse=True)
        keep_by_box[box] = items[:keep]
        delete_by_box[box] = items[keep:]

    return {
        "keep_by_box": keep_by_box,
        "delete_by_box": delete_by_box,
        "unmatched": unmatched,
        "skipped_drafts": skipped_drafts,
    }


def release_tag_from_asset_url(url: str) -> str | None:
    """Extract `{tag}` from `/releases/download/{tag}/{asset}` URLs."""
    if not url:
        return None
    path = unquote(urlparse(url).path)
    marker = "/releases/download/"
    if marker not in path:
        return None
    rest = path.split(marker, 1)[1]
    tag, sep, _asset = rest.partition("/")
    if not sep or not tag:
        return None
    return tag


def prune_catalog(catalog: dict, deleted_tags: set[str], repo: str | None = None) -> dict:
    """Drop versions/providers that point at deleted GitHub Release tags."""
    result = json.loads(json.dumps(catalog))
    versions = result.get("versions")
    if not isinstance(versions, list):
        return result

    kept_versions = []
    for version_entry in versions:
        if not isinstance(version_entry, dict):
            continue
        version = str(version_entry.get("version", ""))
        providers = version_entry.get("providers")
        if not isinstance(providers, list):
            providers = []

        kept_providers = []
        for provider in providers:
            if not isinstance(provider, dict):
                continue
            url = str(provider.get("url") or "")
            tag = release_tag_from_asset_url(url)
            parsed = urlparse(url)
            owned = repo is None or (parsed.netloc.lower() == "github.com" and parsed.path.lower().startswith(f"/{repo.lower()}/releases/download/"))
            if owned and tag and tag in deleted_tags:
                continue
            kept_providers.append(provider)

        catalog_name = result.get("name")
        box = None
        if isinstance(catalog_name, str) and catalog_name.startswith(CATALOG_NAMESPACE):
            box = catalog_name[len(CATALOG_NAMESPACE) :]
        if repo is None and box and version and f"{box}-{version}" in deleted_tags:
            continue
        if not kept_providers and providers:
            continue
        version_entry = dict(version_entry)
        if "providers" in version_entry:
            version_entry["providers"] = kept_providers
        kept_versions.append(version_entry)

    result["versions"] = kept_versions
    return result


def dump_catalog(catalog: dict) -> str:
    return json.dumps(catalog, indent=4, sort_keys=True) + "\n"


def update_catalog_files(
    boxes_dir: Path,
    deleted_tags: set[str],
    dry_run: bool,
    repo: str | None = None,
) -> list[Path]:
    changed: list[Path] = []
    if not deleted_tags or not boxes_dir.is_dir():
        return changed
    for path in sorted(boxes_dir.glob("*.json")):
        try:
            catalog = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            print(f"skip invalid catalog JSON: {path}", file=sys.stderr)
            continue
        if not isinstance(catalog, dict):
            continue
        updated = prune_catalog(catalog, deleted_tags, repo)
        if updated == catalog:
            continue
        changed.append(path)
        versions_before = [v.get("version") for v in catalog.get("versions", [])]
        versions_after = [v.get("version") for v in updated.get("versions", [])]
        print(f"catalog {path}: versions {versions_before} -> {versions_after}")
        if not dry_run:
            with tempfile.TemporaryDirectory(dir=path.parent) as directory:
                tmp = Path(directory) / path.name
                tmp.write_text(dump_catalog(updated), encoding="utf-8")
                tmp.chmod(path.stat().st_mode & 0o777)
                tmp.replace(path)
    return changed


def gh_env(token: str | None) -> dict[str, str]:
    env = os.environ.copy()
    if token:
        env["GH_TOKEN"] = token
        env["GITHUB_TOKEN"] = token
    return env


def list_github_releases(repo: str, token: str | None) -> list[dict]:
    cmd = [
        "gh",
        "release",
        "list",
        "--repo",
        repo,
        "--limit",
        "10000",
        "--json",
        "tagName,name,createdAt,publishedAt,isDraft,isPrerelease",
    ]
    result = subprocess.run(
        cmd,
        check=True,
        capture_output=True,
        text=True,
        env=gh_env(token),
    )
    releases = json.loads(result.stdout or "[]")
    if not isinstance(releases, list) or len(releases) >= 10000:
        raise RuntimeError("Release listing is incomplete; refusing to prune")
    return releases


def delete_github_release(repo: str, tag: str, token: str | None) -> None:
    cmd = [
        "gh",
        "release",
        "delete",
        tag,
        "--repo",
        repo,
        "--yes",
        "--cleanup-tag",
    ]
    subprocess.run(cmd, check=True, env=gh_env(token))


def format_release_line(release: dict) -> str:
    tag = release.get("tagName", "")
    published = release.get("publishedAt") or release.get("createdAt") or "?"
    return f"{tag}  published={published}"


def print_plan(plan: dict, keep: int) -> list[dict]:
    to_delete: list[dict] = []
    boxes = sorted(set(plan["keep_by_box"]) | set(plan["delete_by_box"]))
    if not boxes:
        print("No matching GitHub Releases for known distro versions.")
    for box in boxes:
        kept = plan["keep_by_box"].get(box, [])
        deleted = plan["delete_by_box"].get(box, [])
        total = len(kept) + len(deleted)
        print(f"== {box}  ({total} release(s); keep {min(keep, total)} newest)")
        for release in kept:
            print(f"  KEEP    {format_release_line(release)}")
        for release in deleted:
            print(f"  DELETE  {format_release_line(release)}")
            to_delete.append(release)
    if plan["skipped_drafts"]:
        print(f"Skipped {len(plan['skipped_drafts'])} draft release(s).")
    if plan["unmatched"]:
        print(f"Unmatched (left untouched): {len(plan['unmatched'])}")
        for release in plan["unmatched"]:
            print(f"  SKIP    {format_release_line(release)}")
    return to_delete


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--repo",
        default=os.environ.get("GITHUB_REPOSITORY", "alchemy-solutions/vagrant-cloud-images"),
        help="GitHub repository (owner/name)",
    )
    parser.add_argument(
        "--keep",
        type=int,
        default=DEFAULT_KEEP,
        help=f"Maximum GitHub Releases to keep per distro version (default {DEFAULT_KEEP})",
    )
    parser.add_argument(
        "--boxes-dir",
        type=Path,
        default=Path("boxes"),
        help="Directory of Vagrant catalog JSON files",
    )
    parser.add_argument(
        "--distros",
        type=Path,
        default=Path("distros.yaml"),
        help="distros.yaml used to discover box names",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print deletions without deleting releases or writing catalogs",
    )
    parser.add_argument(
        "--token",
        default=os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN"),
        help="GitHub token (defaults to GH_TOKEN / GITHUB_TOKEN)",
    )
    args = parser.parse_args(argv)
    if args.keep < 1:
        parser.error("--keep must be at least 1")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    box_names = load_box_names(args.boxes_dir, args.distros)
    if not box_names:
        print("No box names found in catalogs or distros.yaml", file=sys.stderr)
        return 1

    # Validate inputs before making irreversible changes.
    for path in args.boxes_dir.glob("*.json"):
        document = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(document, dict) or not isinstance(document.get("versions"), list):
            raise ValueError(f"Invalid catalog: {path}")
        for version in document["versions"]:
            if (not isinstance(version, dict) or not isinstance(version.get("providers"), list)
                    or any(not isinstance(item, dict) for item in version["providers"])):
                raise ValueError(f"Invalid version or providers in {path}")

    releases = list_github_releases(args.repo, args.token)
    plan = plan_prune(releases, box_names, keep=args.keep)
    to_delete = print_plan(plan, keep=args.keep)
    deleted_tags = {release["tagName"] for release in to_delete}

    if args.dry_run:
        print(f"Dry-run: would delete {len(to_delete)} release(s).")
        update_catalog_files(args.boxes_dir, deleted_tags, dry_run=True, repo=args.repo)
        return 0

    failures = []
    for release in to_delete:
        tag = release["tagName"]
        try:
            delete_github_release(args.repo, tag, args.token)
            print(f"Deleted GitHub Release {tag}")
        except subprocess.CalledProcessError as exc:
            failures.append(tag)
            print(f"Failed to delete {tag}: {exc}", file=sys.stderr)

    deleted_ok = deleted_tags - set(failures)
    changed = update_catalog_files(args.boxes_dir, deleted_ok, dry_run=False, repo=args.repo)
    if changed:
        print(f"Updated {len(changed)} catalog file(s).")
    elif deleted_ok:
        print("No catalog files listed the deleted versions.")
    else:
        print("Nothing to delete.")

    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
