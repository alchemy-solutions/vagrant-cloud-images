#!/usr/bin/env python3
"""Unit tests for check_new_distros.py (no network)."""

from __future__ import annotations

import unittest
from datetime import date
from email.message import EmailMessage

from check_new_distros import (
    Distro,
    Finding,
    Release,
    check_all,
    check_distro,
    extract_alpine,
    extract_centos,
    extract_hrefs,
    extract_majors,
    extract_oracle,
    extract_ubuntu,
    format_report,
    format_subject,
    inventory_latest,
    is_newer_than_inventory,
    is_prerelease_label,
    listing_url_for,
    mail_config_from_env,
    parse_distros,
    send_mail,
    version_key,
)


SAMPLE_YAML = """
distros:
- name: Alpine Linux
  code: alpine
  cloud_image_base_url: !unsafe "https://dl-cdn.alpinelinux.org/alpine/{{ release.name }}/releases/cloud"
  releases:
  - name: "v3.24"
    version: "3.24"
  - name: "v3.23"
    version: "3.23"
- name: Debian
  code: debian
  cloud_image_base_url: !unsafe "https://cloud.debian.org/images/cloud/{{ release.name }}"
  releases:
  - name: trixie
    version: "13"
  - name: bookworm
    version: "12"
- name: Fedora
  code: fedora
  cloud_image_base_url: !unsafe "https://download.fedoraproject.org/pub/fedora/linux/releases/{{ release.name }}/Cloud/{{ arch.type }}/images"
  releases:
  - name: "44"
    version: "44"
- name: Oracle Linux
  code: oracle-linux
  cloud_image_base_url: "https://yum.oracle.com/oracle-linux-templates.html"
  releases:
  - name: "OL10"
    code: "10"
    version: "10"
- name: Ubuntu
  code: ubuntu
  cloud_image_base_url: !unsafe "https://cloud-images.ubuntu.com/{{ release.name }}"
  releases:
  - name: resolute
    version: "26.04"
  - name: noble
    version: "24.04"
- name: Arch Linux
  code: arch
  rolling: True
  cloud_image_base_url: !unsafe "https://fastly.mirror.pkgbuild.com/images/latest"
  releases:
  - name: "Linux"
    code: "linux"
- name: Amazon Linux
  code: amazon-linux
  cloud_image_base_url: !unsafe "https://cdn.amazonlinux.com/{{ release.name }}/os-images/latest/{{ arch.url }}/"
  releases:
  - name: al2023
    version: "2023"
  - name: amzn2
    version: "2"
- name: AlmaLinux
  code: almalinux
  cloud_image_base_url: !unsafe "https://repo.almalinux.org/almalinux/{{ release.name }}/cloud/{{ arch.type }}/images"
  releases:
  - name: "10"
    version: "10"
- name: CentOS
  code: centos
  cloud_image_base_url: !unsafe "https://cloud.centos.org/centos/{{ release.code }}/{{ arch.type }}/images"
  releases:
  - name: "Stream 10"
    code: "10-stream"
    version: "10"
"""


class ParseTests(unittest.TestCase):
    def test_parse_distros(self) -> None:
        distros = {d.code: d for d in parse_distros(SAMPLE_YAML)}
        self.assertEqual(distros["alpine"].name, "Alpine Linux")
        self.assertIn(
            "{{ release.name }}",
            distros["alpine"].cloud_image_base_url,
        )
        self.assertEqual(
            [r.version for r in distros["debian"].releases],
            ["13", "12"],
        )
        self.assertTrue(distros["arch"].rolling)
        self.assertEqual(distros["oracle-linux"].cloud_image_base_url.startswith("https://yum.oracle.com"), True)

    def test_listing_url_strips_release_placeholder(self) -> None:
        distros = {d.code: d for d in parse_distros(SAMPLE_YAML)}
        self.assertEqual(
            listing_url_for(distros["alpine"]),
            "https://dl-cdn.alpinelinux.org/alpine/",
        )
        self.assertEqual(
            listing_url_for(distros["fedora"]),
            "https://download.fedoraproject.org/pub/fedora/linux/releases/",
        )
        self.assertEqual(
            listing_url_for(distros["oracle-linux"]),
            "https://yum.oracle.com/oracle-linux-templates.html",
        )
        self.assertEqual(
            listing_url_for(distros["ubuntu"]),
            "https://cloud-images.ubuntu.com/releases/",
        )

    def test_prerelease_labels(self) -> None:
        self.assertTrue(is_prerelease_label("daily"))
        self.assertTrue(is_prerelease_label("Fedora-Cloud-Base-Generic-45-Beta"))
        self.assertTrue(is_prerelease_label("edge"))
        self.assertTrue(is_prerelease_label("rawhide"))
        self.assertFalse(is_prerelease_label("3.25"))
        self.assertFalse(is_prerelease_label("forky"))
        self.assertFalse(is_prerelease_label("45"))

    def test_version_key_and_newer(self) -> None:
        self.assertEqual(version_key("3.25"), (3, 25))
        self.assertEqual(version_key("v3.24"), (3, 24))
        self.assertEqual(version_key("10-stream"), (10,))
        self.assertEqual(version_key("26.04"), (26, 4))
        fedora = Distro(
            name="Fedora",
            code="fedora",
            releases=[Release(version="44"), Release(version="43")],
        )
        self.assertEqual(inventory_latest(fedora), "44")
        self.assertTrue(is_newer_than_inventory("45", fedora))
        self.assertFalse(is_newer_than_inventory("38", fedora))


class ExtractTests(unittest.TestCase):
    def test_extract_hrefs(self) -> None:
        html = '<html><a href="45/">45</a><a href="44/">44</a><a href="test/">test</a></html>'
        self.assertEqual(extract_hrefs(html), ["45/", "44/", "test/"])

    def test_majors_ignore_point_releases(self) -> None:
        hrefs = ["10/", "10.3/", "9/", "8.10/", "../"]
        self.assertEqual(extract_majors(hrefs), [("10", "10/"), ("9", "9/")])

    def test_alpine(self) -> None:
        hrefs = ["v3.25/", "v3.24/", "edge/", "latest-stable/"]
        self.assertEqual(extract_alpine(hrefs), [("3.25", "v3.25/"), ("3.24", "v3.24/")])

    def test_centos_stream(self) -> None:
        hrefs = ["10-stream/", "9-stream/", "8/", "scos/", "6/"]
        versions = [v for v, _ in extract_centos(hrefs)]
        self.assertEqual(versions, ["10-stream", "9-stream", "8", "6"])

    def test_ubuntu_ignores_point_releases(self) -> None:
        hrefs = ["26.04/", "26.04.1/", "25.10/", "resolute/"]
        self.assertEqual(
            extract_ubuntu(hrefs),
            [("26.04", "26.04/"), ("25.10", "25.10/")],
        )

    def test_oracle_from_links(self) -> None:
        hrefs = [
            "https://yum.oracle.com/templates/OracleLinux/OL11/u0/x86_64/OL11U0_x86_64-kvm-b1.qcow2",
            "https://yum.oracle.com/templates/OracleLinux/OL10/u1/x86_64/OL10U1_x86_64-kvm-b291.qcow2",
        ]
        pairs = extract_oracle(hrefs, "")
        self.assertEqual({v for v, _ in pairs}, {"11", "10"})


class CheckTests(unittest.TestCase):
    def setUp(self) -> None:
        self.pages: dict[str, bytes] = {}

        def opener(url: str) -> bytes:
            if url in self.pages:
                return self.pages[url]
            raise FileNotFoundError(url)

        self.opener = opener

    def test_fedora_45_not_in_inventory(self) -> None:
        distro = parse_distros(SAMPLE_YAML)
        fedora = next(d for d in distro if d.code == "fedora")
        listing = listing_url_for(fedora)
        self.pages[listing] = (
            b'<html><a href="44/">44</a><a href="45/">45</a>'
            b'<a href="38/">38</a><a href="test/">test</a></html>'
        )
        found = check_distro(fedora, opener=self.opener)
        self.assertEqual([f.version for f in found], ["45"])
        self.assertIn("/releases/45/Cloud", found[0].source_url)

    def test_alpine_325(self) -> None:
        alpine = next(d for d in parse_distros(SAMPLE_YAML) if d.code == "alpine")
        self.pages[listing_url_for(alpine)] = (
            b'<html><a href="v3.24/">v3.24</a><a href="v3.25/">v3.25</a>'
            b'<a href="edge/">edge</a></html>'
        )
        found = check_distro(alpine, opener=self.opener)
        self.assertEqual([f.version for f in found], ["3.25"])
        self.assertIn("v3.25/releases/cloud", found[0].source_url)

    def test_debian_forky_daily_not_ga(self) -> None:
        debian = next(d for d in parse_distros(SAMPLE_YAML) if d.code == "debian")
        listing = listing_url_for(debian)
        self.pages[listing] = (
            b'<html><a href="trixie/">trixie</a><a href="forky/">forky</a>'
            b'<a href="forky/">forky</a>'
            b'<a href="https://www.debian.org/intro/about">about</a>'
            b'<a href="/images/">images</a>'
            b'<a href="sid/">sid</a><a href="bookworm-backports/">bb</a>'
            b'<a href="stretch/">stretch</a></html>'
        )
        self.pages["https://cloud.debian.org/images/cloud/stretch/"] = (
            b'<html><a href="debian-9-generic-amd64.qcow2">old</a></html>'
        )
        self.pages["https://cloud.debian.org/images/cloud/forky/"] = (
            b'<html><a href="daily/">daily</a></html>'
        )
        self.pages["https://cloud.debian.org/images/cloud/forky/daily/latest/"] = (
            b'<html><a href="debian-14-generic-amd64-daily.qcow2">img</a></html>'
        )
        found = check_distro(debian, opener=self.opener)
        self.assertEqual(found, [])

    def test_debian_stable_new_major(self) -> None:
        debian = next(d for d in parse_distros(SAMPLE_YAML) if d.code == "debian")
        listing = listing_url_for(debian)
        self.pages[listing] = b'<html><a href="trixie/">trixie</a><a href="forky/">forky</a></html>'
        self.pages["https://cloud.debian.org/images/cloud/forky/"] = (
            b'<html><a href="20270815-3000/">20270815-3000</a>'
            b'<a href="debian-14-generic-amd64-20270815-3000.qcow2">img</a></html>'
        )
        found = check_distro(debian, opener=self.opener)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].version, "14")
        self.assertEqual(found[0].label, "forky")
        self.assertNotIn("daily", found[0].source_url)

    def test_oracle_11(self) -> None:
        oracle = next(d for d in parse_distros(SAMPLE_YAML) if d.code == "oracle-linux")
        self.pages[listing_url_for(oracle)] = (
            b'<html><a href="https://yum.oracle.com/templates/OracleLinux/OL11/'
            b'u0/x86_64/OL11U0_x86_64-kvm-b1.qcow2">OL11</a>'
            b'<a href="https://yum.oracle.com/templates/OracleLinux/OL10/'
            b'u1/x86_64/OL10U1_x86_64-kvm-b291.qcow2">OL10</a></html>'
        )
        found = check_distro(oracle, opener=self.opener)
        self.assertEqual([f.version for f in found], ["11"])

    def test_ubuntu_only_newer_than_latest_lts(self) -> None:
        ubuntu = next(d for d in parse_distros(SAMPLE_YAML) if d.code == "ubuntu")
        self.pages[listing_url_for(ubuntu)] = (
            b'<html><a href="26.04/">26.04</a><a href="25.10/">25.10</a>'
            b'<a href="26.10/">26.10</a><a href="24.04/">24.04</a></html>'
        )
        self.pages["https://cloud-images.ubuntu.com/releases/26.10/release/"] = b"ok"
        found = check_distro(ubuntu, opener=self.opener)
        self.assertEqual([f.version for f in found], ["26.10"])

    def test_ubuntu_without_release_pointer_skipped(self) -> None:
        ubuntu = next(d for d in parse_distros(SAMPLE_YAML) if d.code == "ubuntu")
        self.pages[listing_url_for(ubuntu)] = (
            b'<html><a href="26.04/">26.04</a><a href="26.10/">26.10</a></html>'
        )
        found = check_distro(ubuntu, opener=self.opener)
        self.assertEqual(found, [])

    def test_centos_11_stream(self) -> None:
        centos = next(d for d in parse_distros(SAMPLE_YAML) if d.code == "centos")
        self.pages[listing_url_for(centos)] = (
            b'<html><a href="10-stream/">10-stream</a>'
            b'<a href="11-stream/">11-stream</a><a href="scos/">scos</a></html>'
        )
        found = check_distro(centos, opener=self.opener)
        self.assertEqual([f.version for f in found], ["11-stream"])

    def test_almalinux_point_release_ignored(self) -> None:
        alma = next(d for d in parse_distros(SAMPLE_YAML) if d.code == "almalinux")
        self.pages[listing_url_for(alma)] = (
            b'<html><a href="10/">10</a><a href="10.3/">10.3</a>'
            b'<a href="9/">9</a></html>'
        )
        found = check_distro(alma, opener=self.opener)
        self.assertEqual(found, [])

    def test_arch_rolling_skipped(self) -> None:
        arch = next(d for d in parse_distros(SAMPLE_YAML) if d.code == "arch")
        found = check_distro(arch, opener=self.opener)
        self.assertEqual(found, [])

    def test_amazon_probes_next_year(self) -> None:
        amazon = next(d for d in parse_distros(SAMPLE_YAML) if d.code == "amazon-linux")
        self.pages["https://cdn.amazonlinux.com/al2027/os-images/latest/kvm/"] = b"ok"
        found = check_distro(amazon, opener=self.opener, today=date(2026, 12, 13))
        self.assertEqual([f.version for f in found], ["2027"])
        self.assertIn("al2027", found[0].source_url)

    def test_check_all_collects(self) -> None:
        distros = [
            d for d in parse_distros(SAMPLE_YAML) if d.code in {"fedora", "alpine"}
        ]
        self.pages[listing_url_for(distros[0] if distros[0].code == "alpine" else distros[1])] = (
            b'<html><a href="v3.25/">v3.25</a><a href="v3.24/">v3.24</a></html>'
        )
        fedora = next(d for d in distros if d.code == "fedora")
        alpine = next(d for d in distros if d.code == "alpine")
        self.pages[listing_url_for(fedora)] = b'<html><a href="45/">45</a></html>'
        self.pages[listing_url_for(alpine)] = (
            b'<html><a href="v3.25/">v3.25</a><a href="v3.24/">v3.24</a></html>'
        )
        findings, errors = check_all(distros, opener=self.opener)
        self.assertEqual(errors, [])
        self.assertEqual(
            [(f.distro_code, f.version) for f in findings],
            [("alpine", "3.25"), ("fedora", "45")],
        )


class MailTests(unittest.TestCase):
    def test_format_report_empty(self) -> None:
        self.assertIn("No new", format_report([]))

    def test_format_report_and_subject(self) -> None:
        findings = [
            Finding(
                distro_name="Alpine Linux",
                distro_code="alpine",
                version="3.25",
                source_url="https://dl-cdn.alpinelinux.org/alpine/v3.25/releases/cloud",
                inventory_latest="3.24",
            ),
            Finding(
                distro_name="Debian",
                distro_code="debian",
                version="14",
                source_url="https://cloud.debian.org/images/cloud/forky/daily/latest/",
                label="forky",
                inventory_latest="13",
            ),
        ]
        body = format_report(findings)
        self.assertIn("Distro: Alpine Linux (alpine)", body)
        self.assertIn("Detected version: 3.25", body)
        self.assertIn("not yet in inventory", body)
        self.assertIn("Detected version: 14 (forky)", body)
        self.assertIn("Source: https://cloud.debian.org/images/cloud/forky/daily/latest/", body)
        self.assertIn(
            "New distro version(s) not in inventory: Alpine Linux 3.25, Debian 14 (forky)",
            format_subject(findings),
        )

    def test_mail_config_requires_existing_names(self) -> None:
        self.assertIsNone(mail_config_from_env({}))
        cfg = mail_config_from_env(
            {
                "MAIL_USERNAME": "u",
                "MAIL_PASSWORD": "p",
                "MAIL_FROM": "from@example.com",
                "MAIL_TO": "to@example.com",
                "SMTP_SERVER": "smtp.example.com",
            }
        )
        self.assertEqual(cfg["SMTP_PORT"], "587")

    def test_send_mail(self) -> None:
        sent: dict[str, object] = {}

        class FakeSMTP:
            def __init__(self, host: str, port: int) -> None:
                sent["host"] = host
                sent["port"] = port

            def __enter__(self) -> "FakeSMTP":
                return self

            def __exit__(self, *args: object) -> None:
                return None

            def starttls(self) -> None:
                sent["starttls"] = True

            def login(self, username: str, password: str) -> None:
                sent["login"] = (username, password)

            def send_message(self, message: EmailMessage) -> None:
                sent["subject"] = message["Subject"]
                sent["to"] = message["To"]

        send_mail(
            "subj",
            "body",
            {
                "MAIL_USERNAME": "u",
                "MAIL_PASSWORD": "p",
                "MAIL_FROM": "from@example.com",
                "MAIL_TO": "to@example.com",
                "SMTP_SERVER": "smtp.example.com",
                "SMTP_PORT": "587",
            },
            smtp_factory=FakeSMTP,
        )
        self.assertEqual(sent["host"], "smtp.example.com")
        self.assertTrue(sent["starttls"])
        self.assertEqual(sent["login"], ("u", "p"))
        self.assertEqual(sent["subject"], "subj")


if __name__ == "__main__":
    unittest.main()
