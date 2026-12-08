#!/usr/bin/env python3
"""One-time migration: HCP Vagrant Cloud (cloud-image/*) → GitHub Releases + boxes/*.json.

Downloads missing .box assets from the public HCP download API, creates/updates
GitHub Releases using the same naming as ansible github publish, and merges
catalog metadata under boxes/.

Auth:
  - GitHub: GITHUB_TOKEN / GH_TOKEN, or an authenticated `gh` CLI session
    (contents:write — create Releases + upload assets).
  - HCP: not required for public cloud-image boxes. Optional VAGRANT_CLOUD_TOKEN
    / HCP access token is only needed if a download returns 401/403.

Examples:
  # Inventory gaps (no downloads / uploads)
  ./scripts/migrate_hcp_to_github.py --inventory

  # Sync current HCP version for boxes with no GitHub Release yet
  ./scripts/migrate_hcp_to_github.py --missing-boxes-only

  # Sync one box
  ./scripts/migrate_hcp_to_github.py --box oracle-linux-10

  # Dry-run
  ./scripts/migrate_hcp_to_github.py --missing-boxes-only --dry-run
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

HCP_API = "https://api.cloud.hashicorp.com/vagrant/2022-09-30"
V2_API = "https://app.vagrantup.com/api/v2"
DEFAULT_USER = "cloud-image"
DEFAULT_REPO = "alchemy-solutions/vagrant-cloud-images"
USER_AGENT = "vagrant-cloud-images-hcp-migrate/1.0"


def repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def http_json(url: str, token: str | None = None, retries: int = 3) -> Any:
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=120) as resp:
                return json.load(resp)
        except Exception as exc:  # noqa: BLE001 — surface then retry
            last_err = exc
            time.sleep(2 ** attempt)
    assert last_err is not None
    raise last_err


def github_token() -> str | None:
    for key in ("GITHUB_TOKEN", "GH_TOKEN"):
        val = os.environ.get(key)
        if val:
            return val
    try:
        return subprocess.check_output(["gh", "auth", "token"], text=True).strip() or None
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None


def hcp_token() -> str | None:
    for key in ("VAGRANT_CLOUD_TOKEN", "HCP_ACCESS_TOKEN"):
        val = os.environ.get(key)
        if val:
            return val
    # Optional: hcp CLI
    try:
        return subprocess.check_output(
            ["hcp", "auth", "print-access-token"], text=True, stderr=subprocess.DEVNULL
        ).strip() or None
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None


def merge_box_catalog(
    catalog: dict | str | None,
    box_name: str,
    description: str,
    version: str,
    provider_entry: dict,
) -> dict:
    """Same semantics as ansible/filter_plugins/utility.py:merge_box_catalog."""
    if catalog in (None, "", {}):
        catalog = {}
    elif isinstance(catalog, str):
        catalog = json.loads(catalog) if catalog.strip() else {}
    result = copy.deepcopy(catalog)
    result["name"] = box_name
    if description:
        result["description"] = description
    versions = result.setdefault("versions", [])
    version_entry = next((v for v in versions if str(v.get("version")) == str(version)), None)
    if version_entry is None:
        version_entry = {"version": str(version), "providers": []}
        versions.insert(0, version_entry)
    providers = version_entry.setdefault("providers", [])
    existing = next(
        (
            p
            for p in providers
            if str(p.get("name")) == str(provider_entry.get("name"))
            and str(p.get("architecture")) == str(provider_entry.get("architecture"))
        ),
        None,
    )
    if existing is not None:
        existing.update(provider_entry)
    else:
        providers.append(dict(provider_entry))
    versions.sort(key=lambda v: str(v.get("version", "")), reverse=True)
    for v in versions:
        v.get("providers", []).sort(
            key=lambda p: (str(p.get("name", "")), str(p.get("architecture", "")))
        )
    return result


def asset_name(box: str, version: str, arch: str, provider: str) -> str:
    return f"{box}-{version}-{arch}-{provider}.box"


def release_tag(box: str, version: str) -> str:
    return f"{box}-{version}"


def asset_url(repo: str, box: str, version: str, arch: str, provider: str) -> str:
    tag = release_tag(box, version)
    name = asset_name(box, version, arch, provider)
    return f"https://github.com/{repo}/releases/download/{tag}/{name}"


def list_hcp_boxes(user: str, token: str | None) -> list[dict]:
    data = http_json(f"{HCP_API}/registry/{user}/boxes?pagination.page_size=100", token=token)
    return data.get("boxes") or []


def v2_box(user: str, box: str) -> dict:
    return http_json(f"{V2_API}/box/{user}/{box}")


def list_version_providers(user: str, box: str, version: str, token: str | None) -> list[dict]:
    """Return [{provider, architecture}, ...] for a box version."""
    data = http_json(
        f"{HCP_API}/registry/{user}/box/{box}/version/{version}/providers",
        token=token,
    )
    out: list[dict] = []
    for p in data.get("providers") or []:
        pname = p["name"]
        arches = p.get("architectures") or []
        if not arches:
            ar = http_json(
                f"{HCP_API}/registry/{user}/box/{box}/version/{version}/provider/{pname}/architectures",
                token=token,
            )
            arches = ar.get("architectures") or []
        for a in arches:
            atype = a.get("architecture_type") or a.get("name") or a.get("architecture")
            if atype:
                out.append({"provider": pname, "architecture": atype})
    return out


def download_url(user: str, box: str, version: str, provider: str, arch: str, token: str | None) -> str:
    data = http_json(
        f"{HCP_API}/registry/{user}/box/{box}/version/{version}/provider/{provider}/architecture/{arch}/download",
        token=token,
    )
    url = data.get("url")
    if not url:
        raise RuntimeError(f"No download URL for {box}/{version}/{provider}/{arch}: {data}")
    return url


def download_file(url: str, dest: Path, token: str | None = None) -> str:
    """Download URL to dest; return sha256 hex digest (retries on timeout)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    headers = {"User-Agent": USER_AGENT}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    last_err: Exception | None = None
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, headers=headers)
            h = hashlib.sha256()
            # Large boxes; allow long idle reads.
            with urllib.request.urlopen(req, timeout=1800) as resp, open(dest, "wb") as fh:
                while True:
                    chunk = resp.read(1024 * 1024)
                    if not chunk:
                        break
                    fh.write(chunk)
                    h.update(chunk)
            return h.hexdigest()
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            if dest.exists():
                dest.unlink()
            print(f"  download retry {attempt + 1}: {exc}", file=sys.stderr)
            time.sleep(5 * (attempt + 1))
            # Refresh signed HCP URL by re-raising to caller for new URL on last fails
            if attempt == 3:
                break
    assert last_err is not None
    raise last_err


def gh_env(token: str) -> dict[str, str]:
    env = os.environ.copy()
    env["GH_TOKEN"] = token
    env["GITHUB_TOKEN"] = token
    return env


def gh_release_assets(repo: str, tag: str, token: str) -> set[str] | None:
    """Return asset names, or None if release does not exist."""
    proc = subprocess.run(
        ["gh", "release", "view", tag, "--repo", repo, "--json", "assets", "--jq", ".assets[].name"],
        capture_output=True,
        text=True,
        env=gh_env(token),
    )
    if proc.returncode != 0:
        return None
    return {line.strip() for line in proc.stdout.splitlines() if line.strip()}


def ensure_release(
    repo: str,
    box: str,
    version: str,
    description: str,
    catalog_url: str,
    token: str,
    dry_run: bool,
) -> None:
    tag = release_tag(box, version)
    # Prefer a freshly resolved token (installation tokens can rotate).
    token = github_token() or token
    existing = gh_release_assets(repo, tag, token)
    if existing is not None:
        return
    notes = (
        f"Vagrant box `cloud-image/{box}` version `{version}`.\n\n"
        f"Catalog metadata: {catalog_url}\n\n"
        f"Migrated from HCP Vagrant Cloud (one-time sync).\n"
    )
    title = f"{box} {version}"
    cmd = [
        "gh",
        "release",
        "create",
        tag,
        "--repo",
        repo,
        "--title",
        title,
        "--notes",
        notes,
        "--latest=false",
    ]
    if dry_run:
        print(f"  [dry-run] {' '.join(cmd)}")
        return
    for attempt in range(3):
        token = github_token() or token
        proc = subprocess.run(cmd, capture_output=True, text=True, env=gh_env(token))
        if proc.returncode == 0:
            return
        err = (proc.stderr or proc.stdout or "").strip()
        # Race / retry after transient 401: release may already exist.
        if gh_release_assets(repo, tag, token) is not None:
            return
        if "already exists" in err.lower():
            return
        print(f"  release create attempt {attempt + 1} failed: {err}", file=sys.stderr)
        time.sleep(5 * (attempt + 1))
    raise RuntimeError(f"Failed to ensure GitHub Release {tag}")


def upload_asset(repo: str, tag: str, path: Path, token: str, clobber: bool, dry_run: bool) -> None:
    cmd = ["gh", "release", "upload", tag, str(path), "--repo", repo]
    if clobber:
        cmd.append("--clobber")
    if dry_run:
        print(f"  [dry-run] {' '.join(cmd)}")
        return
    for attempt in range(3):
        proc = subprocess.run(cmd, capture_output=True, text=True, env=gh_env(token))
        if proc.returncode == 0:
            return
        print(f"  upload attempt {attempt + 1} failed: {proc.stderr.strip()}", file=sys.stderr)
        time.sleep(5 * (attempt + 1))
    raise RuntimeError(f"Failed to upload {path.name} to {tag}")


def list_github_release_tags(repo: str, token: str) -> set[str]:
    proc = subprocess.check_output(
        ["gh", "release", "list", "--repo", repo, "--limit", "500", "--json", "tagName", "-q", ".[].tagName"],
        text=True,
        env=gh_env(token),
    )
    return {line.strip() for line in proc.splitlines() if line.strip()}


def boxes_with_github_releases(tags: set[str], hcp_box_names: list[str]) -> set[str]:
    present: set[str] = set()
    # Longer names first so amazon-linux-2023 wins over amazon-linux-2 prefixes incorrectly
    for box in sorted(hcp_box_names, key=len, reverse=True):
        prefix = box + "-"
        if any(tag.startswith(prefix) for tag in tags):
            present.add(box)
    return present


def version_sort_key(text: str) -> tuple:
    """Loose version key so 3.19.9-r0 > 3.19.6-r0 and 15.6.258 > 15.6.93."""
    normalized = str(text).replace("-r", ".")
    parts: list[tuple] = []
    for piece in normalized.replace("_", ".").split("."):
        if piece.isdigit():
            parts.append((0, int(piece), ""))
        else:
            num = ""
            rest = piece
            while rest and rest[0].isdigit():
                num += rest[0]
                rest = rest[1:]
            parts.append((0, int(num) if num else -1, rest))
    return tuple(parts)


def list_active_versions(user: str, box: str, token: str | None) -> list[dict]:
    versions = http_json(
        f"{HCP_API}/registry/{user}/box/{box}/versions?pagination.page_size=100",
        token=token,
    ).get("versions") or []
    active = [v for v in versions if str(v.get("state", "")).upper() == "ACTIVE"]
    pool = active or versions
    pool.sort(key=lambda v: version_sort_key(str(v.get("name"))), reverse=True)
    return pool


def box_description(user: str, box: str, token: str | None) -> str:
    desc = f"{box} Cloud Image"
    try:
        data = v2_box(user, box)
        return str(data.get("short_description") or desc)
    except Exception as exc:  # noqa: BLE001
        print(f"  warn: v2 metadata failed for {box}: {exc}", file=sys.stderr)
    try:
        box_meta = http_json(f"{HCP_API}/registry/{user}/box/{box}", token=token).get("box") or {}
        return str(box_meta.get("short_description") or desc)
    except Exception:  # noqa: BLE001
        return desc


def pick_current_version(user: str, box: str, token: str | None) -> tuple[str, str]:
    """Return (version, description) — newest ACTIVE HCP version (V2 current can be stale)."""
    pool = list_active_versions(user, box, token)
    if not pool:
        raise RuntimeError(f"No versions for {box}")
    return str(pool[0]["name"]), box_description(user, box, token)


def plan_latest_complete(user: str, box: str, token: str | None) -> list[dict]:
    """Plan uploads for newest ACTIVE version, plus newer-arch backfills from older versions.

    Some HCP boxes split amd64/arm64 across versions. We always sync the newest
    ACTIVE version, then for any (provider, arch) still missing we take it from
    the newest older version that has it — each as its own Release tag.
    """
    desc = box_description(user, box, token)
    pool = list_active_versions(user, box, token)
    if not pool:
        return []

    planned: list[dict] = []
    covered: set[tuple[str, str]] = set()
    for ver_obj in pool:
        ver = str(ver_obj["name"])
        providers = list_version_providers(user, box, ver, token)
        # On the newest version, take everything. On older ones, only gaps.
        if not planned:
            take = providers
        else:
            take = [p for p in providers if (p["provider"], p["architecture"]) not in covered]
        if not take:
            continue
        planned.append({"box": box, "version": ver, "description": desc, "providers": take})
        for p in take:
            covered.add((p["provider"], p["architecture"]))
        # Stop once we have at least one arch for common providers, but keep
        # scanning until no gaps remain worth filling — capped by pool.
        # Always include newest; continue while older versions add arches.
    return planned


def write_catalog(path: Path, catalog: dict, dry_run: bool) -> None:
    text = json.dumps(catalog, indent=4, sort_keys=False) + "\n"
    # Match existing boxes/*.json key order loosely: description, name, versions
    ordered = {
        "description": catalog.get("description"),
        "name": catalog.get("name"),
        "versions": catalog.get("versions"),
    }
    text = json.dumps(ordered, indent=4) + "\n"
    if dry_run:
        print(f"  [dry-run] write {path}")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def inventory(
    user: str,
    repo: str,
    token_gh: str,
    token_hcp: str | None,
    boxes_dir: Path,
) -> dict:
    hcp_boxes = list_hcp_boxes(user, token_hcp)
    names = [b["name"] for b in hcp_boxes]
    tags = list_github_release_tags(repo, token_gh)
    on_gh = boxes_with_github_releases(tags, names)
    catalogs = {p.stem for p in boxes_dir.glob("*.json")}

    missing_boxes = sorted(
        n
        for n, b in ((b["name"], b) for b in hcp_boxes)
        if n not in on_gh and int((b.get("summary") or {}).get("versions_count") or 0) > 0
    )
    empty_boxes = sorted(
        b["name"]
        for b in hcp_boxes
        if int((b.get("summary") or {}).get("versions_count") or 0) == 0
    )
    catalog_missing = sorted(set(missing_boxes) - catalogs)

    targets = []
    for box in missing_boxes:
        for item in plan_latest_complete(user, box, token_hcp):
            targets.append(
                {
                    **item,
                    "assets": [
                        asset_name(box, item["version"], p["architecture"], p["provider"])
                        for p in item["providers"]
                    ],
                }
            )

    report = {
        "hcp_box_count": len(hcp_boxes),
        "github_release_count": len(tags),
        "boxes_with_github_releases": sorted(on_gh),
        "boxes_missing_from_github": missing_boxes,
        "boxes_empty_on_hcp": empty_boxes,
        "catalogs_missing": catalog_missing,
        "sync_targets_latest": targets,
        "asset_count": sum(len(t["providers"]) for t in targets),
    }
    return report


def sync_box(
    user: str,
    repo: str,
    box: str,
    version: str | None,
    description: str | None,
    token_gh: str,
    token_hcp: str | None,
    work_dir: Path,
    boxes_dir: Path,
    pages_base: str,
    dry_run: bool,
    clobber: bool,
    keep: bool,
) -> dict:
    if not version or not description:
        ver, desc = pick_current_version(user, box, token_hcp)
        version = version or ver
        description = description or desc
    assert version and description

    providers = list_version_providers(user, box, version, token_hcp)
    if not providers:
        return {"box": box, "version": version, "status": "no_providers", "uploaded": []}

    catalog_url = f"{pages_base}/boxes/{box}.json"
    tag = release_tag(box, version)
    ensure_release(repo, box, version, description, catalog_url, token_gh, dry_run)

    existing = set() if dry_run else (gh_release_assets(repo, tag, token_gh) or set())
    catalog_path = boxes_dir / f"{box}.json"
    catalog: dict = {}
    if catalog_path.exists():
        catalog = json.loads(catalog_path.read_text())

    uploaded = []
    skipped = []
    failed = []

    for p in providers:
        provider = p["provider"]
        arch = p["architecture"]
        name = asset_name(box, version, arch, provider)
        if name in existing and not clobber:
            skipped.append(name)
            # Still ensure catalog entry if we can hash from remote? skip without checksum change
            continue

        dest = work_dir / name
        try:
            print(f"  download {box}/{version}/{provider}/{arch}")
            if dry_run:
                print(f"  [dry-run] would download → upload {name}")
                uploaded.append(name)
                continue
            checksum = None
            last_dl_err: Exception | None = None
            for dl_attempt in range(3):
                try:
                    url = download_url(user, box, version, provider, arch, token_hcp)
                    checksum = download_file(url, dest)
                    break
                except urllib.error.HTTPError as exc:
                    last_dl_err = exc
                    if exc.code in (401, 403):
                        raise RuntimeError(
                            "HCP download unauthorized. Set VAGRANT_CLOUD_TOKEN "
                            "(or run `hcp auth login` / HCP_ACCESS_TOKEN)."
                        ) from exc
                    print(f"  download HTTP {exc.code}, retrying with fresh URL…", file=sys.stderr)
                    time.sleep(3)
                except Exception as exc:  # noqa: BLE001
                    last_dl_err = exc
                    print(f"  download failed ({exc}), retrying with fresh URL…", file=sys.stderr)
                    time.sleep(3)
            if checksum is None:
                assert last_dl_err is not None
                raise last_dl_err

            print(f"  upload {name} ({dest.stat().st_size} bytes, sha256={checksum[:12]}…)")
            token_gh = github_token() or token_gh
            ensure_release(repo, box, version, description, catalog_url, token_gh, dry_run=False)
            upload_asset(repo, tag, dest, token_gh, clobber=clobber, dry_run=False)

            catalog = merge_box_catalog(
                catalog,
                f"{user}/{box}",
                description if description.endswith("Cloud Image") else f"{description}",
                version,
                {
                    "name": provider,
                    "url": asset_url(repo, box, version, arch, provider),
                    "checksum_type": "sha256",
                    "checksum": checksum,
                    "architecture": arch,
                },
            )
            write_catalog(catalog_path, catalog, dry_run=False)
            uploaded.append(name)
        except Exception as exc:  # noqa: BLE001
            print(f"  ERROR {name}: {exc}", file=sys.stderr)
            failed.append({"asset": name, "error": str(exc)})
        finally:
            if not keep and dest.exists():
                dest.unlink()

    return {
        "box": box,
        "version": version,
        "status": "ok" if not failed else "partial",
        "uploaded": uploaded,
        "skipped": skipped,
        "failed": failed,
        "catalog": str(catalog_path),
    }


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", DEFAULT_REPO))
    p.add_argument("--user", default=os.environ.get("VAGRANT_CLOUD_USER", DEFAULT_USER))
    p.add_argument("--boxes-dir", type=Path, default=repo_root() / "boxes")
    p.add_argument("--work-dir", type=Path, default=repo_root() / "build" / "hcp-migrate")
    p.add_argument(
        "--pages-base",
        default="https://alchemy-solutions.github.io/vagrant-cloud-images",
        help="GitHub Pages base used in release notes / consumer catalog URLs",
    )
    p.add_argument("--inventory", action="store_true", help="Print gap inventory JSON and exit")
    p.add_argument("--inventory-out", type=Path, help="Write inventory JSON to this path")
    p.add_argument("--missing-boxes-only", action="store_true", help="Sync boxes with no GH Release")
    p.add_argument("--box", action="append", dest="boxes", help="Box name to sync (repeatable)")
    p.add_argument("--version", help="Override version (only with a single --box)")
    p.add_argument("--all-versions", action="store_true", help="Sync every HCP version (heavy)")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--clobber", action="store_true", help="Overwrite existing Release assets")
    p.add_argument("--keep", action="store_true", help="Keep downloaded .box files")
    p.add_argument("--limit", type=int, help="Max boxes to process")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    token_gh = github_token()
    if not token_gh:
        print("GITHUB_TOKEN / GH_TOKEN (or gh auth) is required.", file=sys.stderr)
        return 2
    token_hcp = hcp_token()  # optional for public boxes

    do_sync = bool(args.missing_boxes_only or args.boxes)
    if not do_sync and not args.inventory and not args.inventory_out:
        args.inventory = True

    report = inventory(args.user, args.repo, token_gh, token_hcp, args.boxes_dir)
    text = json.dumps(report, indent=2)
    if args.inventory_out:
        args.inventory_out.parent.mkdir(parents=True, exist_ok=True)
        args.inventory_out.write_text(text + "\n")
        print(f"Wrote {args.inventory_out}", file=sys.stderr)
    if args.inventory or not do_sync:
        print(text)
    if not do_sync:
        return 0

    if args.boxes:
        todo = []
        for box in args.boxes:
            version = args.version if len(args.boxes) == 1 else None
            if version:
                desc = box_description(args.user, box, token_hcp)
                providers = list_version_providers(args.user, box, version, token_hcp)
                todo.append({"box": box, "version": version, "description": desc, "providers": providers})
            else:
                matches = [t for t in report["sync_targets_latest"] if t["box"] == box]
                if matches:
                    todo.extend(matches)
                else:
                    todo.extend(plan_latest_complete(args.user, box, token_hcp))
    else:
        todo = list(report["sync_targets_latest"])

    if args.all_versions:
        print("--all-versions: expanding every HCP version for selected boxes", file=sys.stderr)
        boxes = sorted({t["box"] for t in todo})
        expanded = []
        for box in boxes:
            desc = box_description(args.user, box, token_hcp)
            for v in list_active_versions(args.user, box, token_hcp):
                ver = v["name"]
                providers = list_version_providers(args.user, box, ver, token_hcp)
                expanded.append(
                    {"box": box, "version": ver, "description": desc, "providers": providers}
                )
        todo = expanded

    if args.limit is not None:
        # Limit by unique box name order, keeping all planned versions for those boxes
        seen_boxes: list[str] = []
        for t in todo:
            if t["box"] not in seen_boxes:
                seen_boxes.append(t["box"])
        keep = set(seen_boxes[: args.limit])
        todo = [t for t in todo if t["box"] in keep]

    args.work_dir.mkdir(parents=True, exist_ok=True)
    results = []
    print(f"Syncing {len(todo)} box versions ({sum(len(t['providers']) for t in todo)} assets)")
    for item in todo:
        print(f"\n=== {item['box']} {item['version']} ({len(item['providers'])} assets) ===")
        token_gh = github_token() or token_gh
        try:
            result = sync_box(
                user=args.user,
                repo=args.repo,
                box=item["box"],
                version=item["version"],
                description=item["description"],
                token_gh=token_gh,
                token_hcp=token_hcp,
                work_dir=args.work_dir,
                boxes_dir=args.boxes_dir,
                pages_base=args.pages_base.rstrip("/"),
                dry_run=args.dry_run,
                clobber=args.clobber,
                keep=args.keep,
            )
        except Exception as exc:  # noqa: BLE001 — continue remaining boxes
            print(f"  FATAL for {item['box']} {item['version']}: {exc}", file=sys.stderr)
            result = {
                "box": item["box"],
                "version": item["version"],
                "status": "fatal",
                "uploaded": [],
                "skipped": [],
                "failed": [{"asset": "*", "error": str(exc)}],
            }
        results.append(result)
        print(f"  → {result['status']}: uploaded={len(result.get('uploaded') or [])} skipped={len(result.get('skipped') or [])} failed={len(result.get('failed') or [])}")

    summary = {
        "results": results,
        "uploaded_total": sum(len(r.get("uploaded") or []) for r in results),
        "failed_total": sum(len(r.get("failed") or []) for r in results),
    }
    print("\n" + json.dumps(summary, indent=2))
    return 1 if summary["failed_total"] else 0


if __name__ == "__main__":
    sys.exit(main())
