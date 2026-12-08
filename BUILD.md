# Build

## Overview
This repository builds Vagrant boxes using the `build.sh` script and publishes them as **GitHub Release** assets (one Release per box version). It supports filtering by distro, architecture, provider, and custom patch selection.

## Prerequisites
- Bash 5.0+
- `qemu-img` and `libguestfs-tools` (or Docker/Podman for guestfs)
- `gh` CLI when uploading (`publish_backend=github`, default)
- `GITHUB_TOKEN` / `GH_TOKEN` with permission to create Releases and upload assets
- Legacy only: `hcp` + `VAGRANT_CLOUD_TOKEN` when `-e publish_backend=hcp`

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
| `publish_backend` | `github` (default) or legacy `hcp` |

## Publish layout
- Release tag: `{box}-{version}` e.g. `almalinux-10-10.2.20260817.0`
- Asset: `{box}-{version}-{arch}-{provider}.box`
- Catalog: `boxes/{box}.json` published on GitHub Pages for `box_url` (`application/json`; not `raw.githubusercontent.com`)

## One-time HCP → GitHub sync

Before HCP Vagrant EOL, mirror boxes that exist only on `cloud-image/*` into GitHub Releases + `boxes/*.json`:

```bash
# Inventory gaps (HCP vs Releases/catalogs)
./migrate_hcp.sh --inventory

# Download missing current versions (+ arch backfills) and publish
export GITHUB_TOKEN=...   # contents:write; or gh auth login
./migrate_hcp.sh --missing-boxes-only

# Optional filters
./migrate_hcp.sh --box oracle-linux-10
./migrate_hcp.sh --box oracle-linux-10 --version 10.1.291
./migrate_hcp.sh --missing-boxes-only --dry-run
./migrate_hcp.sh --box alpine-3.19 --all-versions   # every HCP version (heavy)
```

Public `cloud-image` downloads usually need **no HCP token**. If a download returns 401/403, set `VAGRANT_CLOUD_TOKEN` (HCP Vagrant token / `hcp auth print-access-token`). This does **not** delete HCP content and is not an ongoing dual-publish path.

## Troubleshooting
- `guestfish: command not found` – install the required packages (`libguestfs-tools`).
- `GITHUB_TOKEN` not set – export a token or run `gh auth login`.
- Image not uploading – check `gh` auth scopes (`repo` / Release write) and GitHub API rate limits.
- Legacy HCP – `VAGRANT_CLOUD_TOKEN` / `hcp auth login` only when `publish_backend=hcp`.
- HCP migrate 401/403 – set `VAGRANT_CLOUD_TOKEN` or `HCP_ACCESS_TOKEN` (or `hcp auth login`).

## Contributing
1. Fork the repository.
2. Create a feature branch (`git checkout -b feature/foo`).
3. Implement, test, and ensure lint and tests pass.
4. Open a Pull Request with a clear description.
