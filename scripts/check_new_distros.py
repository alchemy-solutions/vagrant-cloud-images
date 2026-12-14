#!/usr/bin/env python3
"""Check upstream cloud-image indexes for distro releases not in inventory.

Compares the latest major/minor (as modeled in distros.yaml) advertised at each
distro's cloud_image_base_url listing — the same HTML sources used by
get_latest_version — against ansible inventory. Notify only; never edit inventory.

Only GA / production-ready cloud images are mailed. In-development trees are
skipped from listing signals (and well-known distro status):

- Debian: skip sid (unstable) and testing/codename-only trees that have only
  ``daily/`` images. A release is GA when the codename dir has dated
  ``YYYYMMDD-N`` folders (the same pattern get_latest_version uses).
- Fedora: list ``/releases/N`` only (not rawhide, ``/development/``, or
  ``/releases/test`` betas). Skip names with alpha/beta/rc.
- Alpine: skip ``edge``; versioned ``vX.Y`` branches are treated as released.
- Ubuntu: skip unless ``/releases/YY.MM/release/`` exists (the released image
  pointer). Daily/devel trees are not listed.
- Generic: skip hrefs/labels matching alpha, beta, rc, rawhide, testing,
  unstable, devel, daily, snapshot, pending, nightly, edge.
"""

from __future__ import annotations

import argparse
import os
import re
import smtplib
import sys
import time
from dataclasses import dataclass, field
from datetime import date
from email.message import EmailMessage
from html.parser import HTMLParser
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin
from urllib.request import Request, urlopen


USER_AGENT = (
    "vagrant-cloud-images-check/1.0 "
    "(+https://github.com/alchemy-solutions/vagrant-cloud-images)"
)
FETCH_TIMEOUT = 30
FETCH_RETRIES = 3
FETCH_DELAY = 2

RELEASE_TEMPLATE = re.compile(r"\{\{\s*release\.[^}]+\}\}")
YAML_UNSAFE = re.compile(r"^!unsafe\s+")
DEBIAN_SKIP_NAMES = {
    "sid",
    "openstack",
    "daily",
    # Older than inventory (buster/10); listing may 403 and they are not "new".
    "stretch",
    "jessie",
    "wheezy",
    "squeeze",
}
DEBIAN_VERSION_RE = re.compile(r"debian-(\d+)-generic")
DEBIAN_DATED_RELEASE_RE = re.compile(r"(?:\./)?(\d{8}-\d+)/?$")
ORACLE_MAJOR_RE = re.compile(r"OL(?P<major>\d+)", re.IGNORECASE)
# In-development / pre-release tokens in hrefs, filenames, and labels.
PRERELEASE_RE = re.compile(
    r"(?i)(?:^|[^a-z0-9])"
    r"(?:alpha|beta|rc\d*|rawhide|testing|unstable|devel|daily|"
    r"snapshot|pending|nightly|edge)"
    r"(?:[^a-z0-9]|$)"
)

# Ubuntu YY.MM versions live under /releases/ of the cloud-images tree.
LISTING_URL_OVERRIDES = {
    "ubuntu": "https://cloud-images.ubuntu.com/releases/",
}


class AnchorHrefExtractor(HTMLParser):
    """Collect <a href> values, matching ansible get_links / get_latest_version."""

    def __init__(self) -> None:
        super().__init__()
        self.hrefs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "a":
            return
        for attr, value in attrs:
            if attr.lower() == "href" and value:
                self.hrefs.append(value)


@dataclass
class Release:
    name: str | None = None
    code: str | None = None
    version: str | None = None


@dataclass
class Distro:
    name: str
    code: str
    rolling: bool = False
    cloud_image_base_url: str = ""
    releases: list[Release] = field(default_factory=list)


@dataclass
class Finding:
    distro_name: str
    distro_code: str
    version: str
    source_url: str
    label: str | None = None
    inventory_latest: str | None = None

    def display_version(self) -> str:
        if self.label and self.label != self.version:
            return f"{self.version} ({self.label})"
        return self.version


def _unquote_yaml_scalar(value: str) -> str:
    value = YAML_UNSAFE.sub("", value.strip())
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
        return value[1:-1]
    return value


def parse_distros(text: str) -> list[Distro]:
    """Parse distros.yaml without requiring PyYAML (!unsafe Jinja URLs)."""
    distros: list[Distro] = []
    current: Distro | None = None
    release: Release | None = None
    in_releases = False

    def flush_release() -> None:
        nonlocal release
        if current is not None and release is not None:
            current.releases.append(release)
        release = None

    def flush_distro() -> None:
        nonlocal current
        flush_release()
        if current is not None and current.code:
            distros.append(current)
        current = None

    for raw in text.splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip():
            continue

        if line.startswith("- name:"):
            flush_distro()
            current = Distro(name=_unquote_yaml_scalar(line.split(":", 1)[1]), code="")
            in_releases = False
            continue
        if current is None:
            continue

        match = re.match(r"^  code:\s*(.+)$", line)
        if match:
            current.code = _unquote_yaml_scalar(match.group(1))
            continue
        match = re.match(r"^  rolling:\s*(.+)$", line)
        if match:
            current.rolling = _unquote_yaml_scalar(match.group(1)).lower() in {
                "true",
                "yes",
                "1",
            }
            continue
        match = re.match(r"^  cloud_image_base_url:\s*(.+)$", line)
        if match:
            current.cloud_image_base_url = _unquote_yaml_scalar(match.group(1))
            continue
        if re.match(r"^  releases:\s*$", line):
            in_releases = True
            continue
        if not in_releases:
            continue

        if re.match(r"^  - name:", line):
            flush_release()
            release = Release(name=_unquote_yaml_scalar(line.split(":", 1)[1]))
            continue
        if release is None:
            continue
        match = re.match(r"^    code:\s*(.+)$", line)
        if match:
            release.code = _unquote_yaml_scalar(match.group(1))
            continue
        match = re.match(r"^    version:\s*(.+)$", line)
        if match:
            release.version = _unquote_yaml_scalar(match.group(1))
            continue

    flush_distro()
    return distros


def listing_url_for(distro: Distro) -> str:
    override = LISTING_URL_OVERRIDES.get(distro.code)
    if override:
        return override
    url = distro.cloud_image_base_url
    if not url:
        return ""
    if not RELEASE_TEMPLATE.search(url):
        return url
    prefix = RELEASE_TEMPLATE.split(url, maxsplit=1)[0]
    if prefix.endswith("/"):
        return prefix
    return prefix.rsplit("/", 1)[0] + "/"


def version_key(text: str) -> tuple[int, ...]:
    """Comparable tuple for inventory-style major/minor strings."""
    nums = re.findall(r"\d+", text.lstrip("vV"))
    return tuple(int(n) for n in nums) if nums else (0,)


def inventory_tokens(distro: Distro) -> set[str]:
    tokens: set[str] = set()
    for release in distro.releases:
        for value in (release.version, release.name, release.code):
            if value:
                tokens.add(str(value).strip())
                tokens.add(str(value).strip().lstrip("v"))
    return tokens


def inventory_latest(distro: Distro) -> str | None:
    keyed: list[tuple[tuple[int, ...], str]] = []
    for release in distro.releases:
        raw = release.version or release.code or release.name
        if not raw:
            continue
        keyed.append((version_key(raw), str(raw)))
    if not keyed:
        return None
    keyed.sort()
    return keyed[-1][1]


def is_newer_than_inventory(version: str, distro: Distro) -> bool:
    latest = inventory_latest(distro)
    if latest is None:
        return True
    return version_key(version) > version_key(latest)


def href_basename(href: str) -> str:
    path = href.split("?", 1)[0].rstrip("/")
    return path.rsplit("/", 1)[-1]


def is_prerelease_label(*parts: str) -> bool:
    """True if any fragment looks like development / alpha / daily / etc."""
    for part in parts:
        if part and PRERELEASE_RE.search(part):
            return True
    return False


def skip_in_development(distro_code: str, version: str, *labels: str) -> None:
    shown = " ".join(p for p in (version,) + labels if p)
    print(
        f"skip: {distro_code} {shown} is not a released/GA cloud image",
        file=sys.stderr,
    )


def fetch_bytes(
    url: str,
    opener: Callable[[str], bytes] | None = None,
) -> bytes:
    if opener is not None:
        return opener(url)
    req = Request(url, headers={"User-Agent": USER_AGENT})
    last_error: Exception | None = None
    for attempt in range(1, FETCH_RETRIES + 1):
        try:
            with urlopen(req, timeout=FETCH_TIMEOUT) as response:
                return response.read()
        except HTTPError as exc:
            last_error = exc
            if exc.code < 500 and exc.code != 429:
                raise
        except (URLError, TimeoutError, OSError) as exc:
            last_error = exc
        if attempt < FETCH_RETRIES:
            time.sleep(FETCH_DELAY)
    raise last_error  # type: ignore[misc]


def fetch_html(url: str, opener: Callable[[str], bytes] | None = None) -> str:
    return fetch_bytes(url, opener=opener).decode("utf-8", errors="ignore")


def extract_hrefs(html: str) -> list[str]:
    parser = AnchorHrefExtractor()
    parser.feed(html)
    return parser.hrefs


def url_exists(url: str, opener: Callable[[str], bytes] | None = None) -> bool:
    if opener is not None:
        try:
            opener(url)
            return True
        except Exception:
            return False
    req = Request(url, headers={"User-Agent": USER_AGENT}, method="HEAD")
    try:
        with urlopen(req, timeout=FETCH_TIMEOUT) as response:
            return 200 <= getattr(response, "status", 200) < 400
    except HTTPError as exc:
        return 300 <= exc.code < 400
    except (URLError, TimeoutError, OSError):
        return False


def candidate_source_url(listing_url: str, href: str, version: str, distro: Distro) -> str:
    if href.startswith("http://") or href.startswith("https://"):
        return href
    base = listing_url if listing_url.endswith("/") else listing_url + "/"
    name = href_basename(href) or version
    if distro.code == "alpine":
        folder = name if name.startswith("v") else f"v{version}"
        return f"https://dl-cdn.alpinelinux.org/alpine/{folder}/releases/cloud"
    if distro.code == "fedora":
        return (
            "https://download.fedoraproject.org/pub/fedora/linux/releases/"
            f"{version}/Cloud"
        )
    if distro.code == "debian":
        return f"{base}{name}/"
    if distro.code == "ubuntu":
        return f"{base}{version}/"
    if distro.code in {"almalinux", "rocky", "centos"}:
        return f"{base}{name}/"
    return f"{base}{name}/"


def extract_majors(hrefs: list[str]) -> list[tuple[str, str]]:
    """Integer directory names (8, 9, 10) — not point releases (10.3)."""
    found: list[tuple[str, str]] = []
    for href in hrefs:
        name = href_basename(href)
        if re.fullmatch(r"\d+", name):
            found.append((name, href))
    return found


def extract_alpine(hrefs: list[str]) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for href in hrefs:
        name = href_basename(href)
        match = re.fullmatch(r"v(\d+\.\d+)", name)
        if match:
            found.append((match.group(1), href))
    return found


def extract_centos(hrefs: list[str]) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for href in hrefs:
        name = href_basename(href)
        if re.fullmatch(r"\d+(?:-stream)?", name):
            found.append((name, href))
    return found


def extract_ubuntu(hrefs: list[str]) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for href in hrefs:
        name = href_basename(href)
        if re.fullmatch(r"\d+\.\d+", name):
            found.append((name, href))
    return found


def extract_oracle(hrefs: list[str], html: str) -> list[tuple[str, str]]:
    seen: dict[str, str] = {}
    for href in hrefs:
        if is_prerelease_label(href):
            continue
        match = ORACLE_MAJOR_RE.search(href)
        if match:
            major = match.group("major")
            seen.setdefault(major, href)
    if not seen:
        for match in ORACLE_MAJOR_RE.finditer(html):
            if is_prerelease_label(match.group(0)):
                continue
            seen.setdefault(match.group("major"), match.group(0))
    return [(major, href) for major, href in seen.items()]


def debian_codenames(hrefs: list[str]) -> list[str]:
    """Relative index directories like forky/ — not site-nav URLs."""
    names: list[str] = []
    seen: set[str] = set()
    for href in hrefs:
        match = re.fullmatch(r"(?:\./)?([A-Za-z][A-Za-z0-9-]*)/", href.strip())
        if not match:
            continue
        name = match.group(1).lower()
        if name in DEBIAN_SKIP_NAMES or name.endswith("-backports"):
            continue
        if name in seen:
            continue
        seen.add(name)
        names.append(name)
    return names


def debian_version_from_html(html: str) -> str | None:
    match = DEBIAN_VERSION_RE.search(html)
    return match.group(1) if match else None


def debian_dated_dirs(hrefs: list[str]) -> list[str]:
    """Official image sets: YYYYMMDD-N (get_latest_version), not daily/."""
    found: list[str] = []
    for href in hrefs:
        match = DEBIAN_DATED_RELEASE_RE.search(href.split("?", 1)[0])
        if match:
            found.append(match.group(1) + "/")
    return found


def find_debian(
    distro: Distro,
    listing: str,
    hrefs: list[str],
    opener: Callable[[str], bytes] | None,
) -> list[Finding]:
    findings: list[Finding] = []
    tokens = inventory_tokens(distro)
    latest = inventory_latest(distro)
    base = listing if listing.endswith("/") else listing + "/"
    for name in debian_codenames(hrefs):
        if name in tokens or is_prerelease_label(name):
            continue
        source = f"{base}{name}/"
        try:
            html = fetch_html(source, opener=opener)
        except Exception as exc:
            print(f"warning: debian {name}: {exc}", file=sys.stderr)
            continue
        dated = debian_dated_dirs(extract_hrefs(html))
        if not dated:
            skip_in_development(
                distro.code,
                name,
                "(testing/unstable: no dated YYYYMMDD-N cloud images)",
            )
            continue
        version = debian_version_from_html(html)
        if version is None:
            nested_url = urljoin(source, dated[-1])
            try:
                version = debian_version_from_html(
                    fetch_html(nested_url, opener=opener)
                )
            except Exception as exc:
                print(f"warning: debian {name} {dated[-1]}: {exc}", file=sys.stderr)
        if version is None or not version.isdigit():
            continue
        if version in tokens or name in tokens:
            continue
        if not is_newer_than_inventory(version, distro):
            continue
        findings.append(
            Finding(
                distro_name=distro.name,
                distro_code=distro.code,
                version=version,
                source_url=source,
                label=name if name != version else None,
                inventory_latest=latest,
            )
        )
    return findings


def find_amazon(
    distro: Distro,
    opener: Callable[[str], bytes] | None,
    today: date | None = None,
) -> list[Finding]:
    """Amazon CDN has no index; probe alYYYY/os-images/latest like inventory URLs."""
    latest = inventory_latest(distro)
    max_year = 0
    for release in distro.releases:
        key = version_key(release.version or "")
        if key and key[0] >= 2000:
            max_year = max(max_year, key[0])
    if max_year == 0:
        max_year = 2023
    year_now = (today or date.today()).year
    findings: list[Finding] = []
    tokens = inventory_tokens(distro)
    for year in range(max_year + 1, max(year_now, max_year) + 5):
        version = str(year)
        if version in tokens:
            continue
        url = f"https://cdn.amazonlinux.com/al{year}/os-images/latest/kvm/"
        if not url_exists(url, opener=opener):
            continue
        findings.append(
            Finding(
                distro_name=distro.name,
                distro_code=distro.code,
                version=version,
                source_url=url,
                inventory_latest=latest,
            )
        )
    return findings


def findings_from_pairs(
    distro: Distro,
    listing: str,
    pairs: list[tuple[str, str]],
    opener: Callable[[str], bytes] | None = None,
) -> list[Finding]:
    tokens = inventory_tokens(distro)
    latest = inventory_latest(distro)
    findings: list[Finding] = []
    seen: set[str] = set()
    for version, href in pairs:
        if version in seen:
            continue
        seen.add(version)
        if version in tokens:
            continue
        if not is_newer_than_inventory(version, distro):
            continue
        if is_prerelease_label(version, href, href_basename(href)):
            skip_in_development(distro.code, version, href_basename(href))
            continue
        source = candidate_source_url(listing, href, version, distro)
        if distro.code == "ubuntu":
            pointer = urljoin(
                source if source.endswith("/") else source + "/",
                "release/",
            )
            if not url_exists(pointer, opener=opener):
                skip_in_development(
                    distro.code,
                    version,
                    "(no /release/ cloud-image pointer)",
                )
                continue
        findings.append(
            Finding(
                distro_name=distro.name,
                distro_code=distro.code,
                version=version,
                source_url=source,
                inventory_latest=latest,
            )
        )
    return findings


def check_distro(
    distro: Distro,
    opener: Callable[[str], bytes] | None = None,
    today: date | None = None,
) -> list[Finding]:
    if distro.rolling:
        return []
    if distro.code == "amazon-linux":
        return find_amazon(distro, opener=opener, today=today)

    listing = listing_url_for(distro)
    if not listing:
        return []
    html = fetch_html(listing, opener=opener)
    hrefs = extract_hrefs(html)

    if distro.code == "debian":
        return find_debian(distro, listing, hrefs, opener)
    if distro.code == "alpine":
        pairs = extract_alpine(hrefs)
    elif distro.code == "centos":
        pairs = extract_centos(hrefs)
    elif distro.code == "ubuntu":
        pairs = extract_ubuntu(hrefs)
    elif distro.code == "oracle-linux":
        pairs = extract_oracle(hrefs, html)
    elif distro.code in {"almalinux", "fedora", "rocky"}:
        pairs = extract_majors(hrefs)
    else:
        pairs = extract_majors(hrefs)
        if not pairs:
            pairs = extract_ubuntu(hrefs)
    return findings_from_pairs(distro, listing, pairs, opener=opener)


def check_all(
    distros: list[Distro],
    opener: Callable[[str], bytes] | None = None,
    today: date | None = None,
) -> tuple[list[Finding], list[str]]:
    findings: list[Finding] = []
    errors: list[str] = []
    for distro in distros:
        try:
            found = check_distro(distro, opener=opener, today=today)
        except Exception as exc:
            errors.append(f"{distro.name}: {exc}")
            print(f"warning: {distro.name}: {exc}", file=sys.stderr)
            continue
        findings.extend(found)
    findings.sort(key=lambda item: (item.distro_code, version_key(item.version)))
    return findings, errors


def format_report(findings: list[Finding]) -> str:
    if not findings:
        return "No new upstream distro versions.\n"
    lines = [
        "The following upstream distribution versions are not yet in ansible inventory (distros.yaml).",
        "This check does not add them; add a release entry if you want boxes built.",
        "",
    ]
    for item in findings:
        latest = item.inventory_latest or "(none)"
        lines.extend(
            [
                f"Distro: {item.distro_name} ({item.distro_code})",
                f"Detected version: {item.display_version()}",
                f"Source: {item.source_url}",
                "Status: not yet in inventory",
                f"Latest in inventory: {latest}",
                "",
            ]
        )
    return "\n".join(lines).rstrip() + "\n"


def format_subject(findings: list[Finding]) -> str:
    names = ", ".join(
        f"{item.distro_name} {item.display_version()}" for item in findings
    )
    return f"New distro version(s) not in inventory: {names}"


def mail_config_from_env(env: dict[str, str] | None = None) -> dict[str, str] | None:
    env = os.environ if env is None else env
    required = ("MAIL_USERNAME", "MAIL_PASSWORD", "MAIL_FROM", "MAIL_TO", "SMTP_SERVER")
    values = {key: env.get(key, "").strip() for key in required}
    if not all(values.values()):
        return None
    values["SMTP_PORT"] = env.get("SMTP_PORT", "587").strip() or "587"
    return values


def send_mail(
    subject: str,
    body: str,
    config: dict[str, str],
    smtp_factory: Callable[..., smtplib.SMTP] | None = None,
) -> None:
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = config["MAIL_FROM"]
    message["To"] = config["MAIL_TO"]
    message.set_content(body)

    factory = smtp_factory or smtplib.SMTP
    with factory(config["SMTP_SERVER"], int(config["SMTP_PORT"])) as smtp:
        smtp.starttls()
        smtp.login(config["MAIL_USERNAME"], config["MAIL_PASSWORD"])
        smtp.send_message(message)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--distros",
        type=str,
        default="distros.yaml",
        help="Path to distros.yaml inventory",
    )
    parser.add_argument(
        "--mail",
        action="store_true",
        help="Send email when new versions are found (uses MAIL_* / SMTP_* env)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print findings without sending email",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    path = args.distros
    try:
        text = open(path, encoding="utf-8").read()
    except OSError as exc:
        print(f"Failed to read {path}: {exc}", file=sys.stderr)
        return 1

    distros = parse_distros(text)
    if not distros:
        print(f"No distros parsed from {path}", file=sys.stderr)
        return 1

    findings, errors = check_all(distros)
    report = format_report(findings)
    print(report, end="")

    if errors and not findings:
        print(f"Failed to check {len(errors)} distro(s) and found nothing new.", file=sys.stderr)
        return 1

    if not findings:
        return 0

    if args.dry_run or not args.mail:
        return 0

    config = mail_config_from_env()
    if config is None:
        print(
            "New versions found but MAIL_USERNAME, MAIL_PASSWORD, MAIL_FROM, "
            "MAIL_TO, and SMTP_SERVER are not all set.",
            file=sys.stderr,
        )
        return 1

    subject = format_subject(findings)
    try:
        send_mail(subject, report, config)
    except (OSError, smtplib.SMTPException) as exc:
        print(f"Failed to send mail: {exc}", file=sys.stderr)
        return 1
    print(
        f"Mail sent. From: {config['MAIL_FROM']}  To: {config['MAIL_TO']}  "
        f"Subject: {subject}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
