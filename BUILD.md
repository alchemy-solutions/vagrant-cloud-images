# Build

## Overview
This repository builds Vagrant boxes using the `build.sh` script and publishes them as **GitHub Release** assets (one Release per box version). It supports filtering by distro, architecture, provider, and custom patch selection.

## Prerequisites
- Bash 5.0+
- `qemu-img` and `libguestfs-tools` (or Docker/Podman for guestfs)
- `gh` CLI when uploading
- `GITHUB_TOKEN` / `GH_TOKEN` with permission to create Releases and upload assets

## Quick Start
```bash
export GITHUB_TOKEN=...   # or gh auth login
./build.sh
```

### Override Variables
Use `-e` to set a variable:
```bash
./build.sh -e filter_distro=centos -e filter_arch=arm64 -e preserve=true -e upload=false
```

## Environment Variables
| Variable          | Description |
|-------------------|-------------|
| `filter_distro`   | Target distribution (e.g., `centos`, `ubuntu`) |
| `filter_release`  | Release channel (`trusty`, `18.04`, ...) |
| `filter_arch`     | Target architecture (`x86_64`, `arm64`) |
| `filter_provider` | Provider to target (`virtualbox`, `qemu`, `libvirt`) |
| `overwrite`       | Replace existing Release asset (`true` / `false`) |
| `preserve`        | Keep intermediate artifacts after build (`true` / `false`) |
| `upload`          | Push the built image to GitHub Releases (`true` / `false`) |

## Publish layout
- Release tag: `{box}-{version}` e.g. `almalinux-10-10.2.20260817.0`
- Asset: `{box}-{version}-{arch}-{provider}.box`
- Catalog: `boxes/{box}.json` published on GitHub Pages for `box_url` (`application/json`; not `raw.githubusercontent.com`)

## GitHub Actions

| Workflow | Trigger | Purpose |
|----------|---------|---------|
| **Build and Deploy** | Daily `15 23 * * *` (23:15 UTC) + `workflow_dispatch` | Build boxes, publish GitHub Releases, commit `boxes/*.json` |
| **Check new distro versions** | Daily `15 6 * * *` (06:15 UTC) + `workflow_dispatch` | Compare upstream GA cloud-image indexes to `distros.yaml`; email if a released major/minor is not in inventory |
| **Prune GitHub Releases** | Weekly `15 11 * * 0` (Sunday 11:15 UTC, 12h after Build and Deploy) + `workflow_dispatch` | Keep at most 5 GitHub Releases per distro version |
| **Testing** | `workflow_dispatch` | Dry-run build (`dryrun=true`), no uploads |
| **Deploy box catalogs to GitHub Pages** | Push to `main` under `boxes/**` + `workflow_dispatch` | Serve catalogs as `application/json` |

### New distro version alerts

The daily check does **not** add releases to inventory. It lists each distro’s `cloud_image_base_url` (the same HTML sources `get_latest_version` uses) and compares the latest **major/minor as modeled in `distros.yaml`** against ansible inventory. Email is sent only when a **released / GA** cloud image is missing from inventory (same `MAIL_*` / `SMTP_*` vars and `MAIL_PASSWORD` secret as build-failure mail).

In-development trees are skipped, using listing layout and well-known status:

- **Debian:** ignore `sid` and testing/codename-only dirs that have only `daily/` images (e.g. forky / Debian 14 until dated `YYYYMMDD-N` official sets exist).
- **Fedora:** only `/releases/N` (not rawhide, `/development/`, or `/releases/test` betas).
- **Alpine:** ignore `edge`; versioned `vX.Y` branches are treated as released.
- **Ubuntu:** require `/releases/YY.MM/release/` (the released-image pointer).
- **Generic:** skip names matching alpha, beta, rc, daily, devel, pending, etc.

Manual run: **Actions → Check new distro versions → Run workflow**. Optional `dry_run` prints findings without sending mail.

Local:

```bash
python3 scripts/check_new_distros.py --dry-run
```

### Release retention

GitHub Release tags are `{box}-{version}` (the same `vagrant_box_name` used in catalogs, e.g. `almalinux-10`, `ubuntu-24.04`, `amazon-linux-2023`). **Distro version** for retention is that box name: at most **5** published Releases per box. Newest by GitHub `publishedAt` are kept; older extras are deleted (including the git tag). Drafts and unmatched tags are left alone.

After deletions, `boxes/{box}.json` is updated so catalogs no longer list removed versions or asset URLs. GitHub Pages serves those catalogs from `main`. HCP / Vagrant Cloud is not used.

Manual run: **Actions → Prune GitHub Releases → Run workflow**. Optional `dry_run` lists deletions without deleting or committing. Optional `keep` overrides the cap (default 5).

Local dry-run:

```bash
export GITHUB_TOKEN=...   # or gh auth login
python3 scripts/prune_github_releases.py --dry-run
```

## Troubleshooting
- `guestfish: command not found` – install the required packages (`libguestfs-tools`).
- `GITHUB_TOKEN` not set – export a token or run `gh auth login`.
- Image not uploading – check `gh` auth scopes (`repo` / Release write) and GitHub API rate limits.

## Contributing
1. Fork the repository.
2. Create a feature branch (`git checkout -b feature/foo`).
3. Implement, test, and ensure lint and tests pass.
4. Open a Pull Request with a clear description.
