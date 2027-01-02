#!/usr/bin/env python3
import json
import unittest
import tempfile
from unittest.mock import patch
import subprocess
from pathlib import Path

import prune_github_releases as prune


DISTROS_FIXTURE = """
distros:
- name: AlmaLinux
  code: almalinux
  releases:
  - name: "10"
    version: "10"
  - name: "9"
    version: "9"
- name: Amazon Linux
  code: amazon-linux
  releases:
  - name: al2023
    code: "2023"
    version: "2023"
  - name: amzn2
    code: "2"
    version: "2"
- name: Arch Linux
  code: arch
  releases:
  - name: "Linux"
    code: "linux"
    description: Arch Linux
- name: CentOS
  code: centos
  releases:
  - name: "Stream 10"
    code: "10-stream"
    version: "10"
  - name: "8"
    version: "8"
- name: Ubuntu
  code: ubuntu
  releases:
  - name: noble
    version: "24.04"
"""


class BoxNameTests(unittest.TestCase):
    def test_distros_parser_uses_release_code_or_version(self):
        names = prune.box_names_from_distros(DISTROS_FIXTURE)
        self.assertEqual(
            names,
            {
                "almalinux-10",
                "almalinux-9",
                "amazon-linux-2023",
                "amazon-linux-2",
                "arch-linux",
                "centos-10-stream",
                "centos-8",
                "ubuntu-24.04",
            },
        )

    def test_real_distros_yaml_box_names(self):
        root = Path(__file__).resolve().parents[1]
        distros = root / "distros.yaml"
        if not distros.is_file():
            self.skipTest("distros.yaml not present")
        names = prune.box_names_from_distros(distros.read_text(encoding="utf-8"))
        for expected in (
            "almalinux-10",
            "alpine-3.24",
            "amazon-linux-2023",
            "amazon-linux-2",
            "arch-linux",
            "centos-10-stream",
            "debian-13",
            "fedora-44",
            "oracle-linux-9",
            "rocky-10",
            "ubuntu-24.04",
            "ubuntu-14.04",
        ):
            self.assertIn(expected, names)
        self.assertNotIn("almalinux", names)
        self.assertNotIn("amazon-linux", names)
        self.assertNotIn("oracle-linux", names)


class TagMatchTests(unittest.TestCase):
    BOXES = {
        "almalinux-10",
        "almalinux-8",
        "amazon-linux-2",
        "amazon-linux-2023",
        "alpine-3.24",
        "arch-linux",
        "centos-8",
        "centos-8-stream",
        "centos-10-stream",
        "opensuse-leap-15.6",
        "ubuntu-24.04",
    }

    def test_standard_and_hyphenated_versions(self):
        cases = {
            "almalinux-10-10.3.20261207.0": ("almalinux-10", "10.3.20261207.0"),
            "amazon-linux-2023-12.20261211.0": ("amazon-linux-2023", "12.20261211.0"),
            "amazon-linux-2-2.0.20260629.0": ("amazon-linux-2", "2.0.20260629.0"),
            "alpine-3.24-3.24.1-r0": ("alpine-3.24", "3.24.1-r0"),
            "arch-linux-20261201.633489.0": ("arch-linux", "20261201.633489.0"),
            "centos-10-stream-20261207.0.0": ("centos-10-stream", "20261207.0.0"),
            "centos-8-stream-20240603.0.0": ("centos-8-stream", "20240603.0.0"),
            "centos-8-8.4.2105": ("centos-8", "8.4.2105"),
            "opensuse-leap-15.6-15.6.258": ("opensuse-leap-15.6", "15.6.258"),
            "ubuntu-24.04-20261017.0.0": ("ubuntu-24.04", "20261017.0.0"),
        }
        for tag, expected in cases.items():
            self.assertEqual(prune.match_release_tag(tag, self.BOXES), expected)

    def test_amazon_linux_2_does_not_steal_2023(self):
        self.assertEqual(
            prune.match_release_tag("amazon-linux-2023-12.20261211.0", self.BOXES),
            ("amazon-linux-2023", "12.20261211.0"),
        )

    def test_unmatched_and_prefix_only(self):
        self.assertIsNone(prune.match_release_tag("nightly", self.BOXES))
        self.assertIsNone(prune.match_release_tag("almalinux-10", self.BOXES))


class PlanPruneTests(unittest.TestCase):
    def test_keeps_five_newest_deletes_older(self):
        releases = [
            {
                "tagName": f"almalinux-10-10.0.{i}.0",
                "publishedAt": f"2026-01-{i:02d}T00:00:00Z",
                "createdAt": f"2026-01-{i:02d}T00:00:00Z",
                "isDraft": False,
            }
            for i in range(1, 8)
        ]
        plan = prune.plan_prune(releases, ["almalinux-10"], keep=5)
        kept_tags = [r["tagName"] for r in plan["keep_by_box"]["almalinux-10"]]
        deleted_tags = [r["tagName"] for r in plan["delete_by_box"]["almalinux-10"]]
        self.assertEqual(
            kept_tags,
            [
                "almalinux-10-10.0.7.0",
                "almalinux-10-10.0.6.0",
                "almalinux-10-10.0.5.0",
                "almalinux-10-10.0.4.0",
                "almalinux-10-10.0.3.0",
            ],
        )
        self.assertEqual(
            deleted_tags,
            ["almalinux-10-10.0.2.0", "almalinux-10-10.0.1.0"],
        )

    def test_amazon_linux_variants_are_separate_groups(self):
        releases = [
            {
                "tagName": "amazon-linux-2023-12.20261211.0",
                "publishedAt": "2026-12-11T00:00:00Z",
                "createdAt": "2026-12-11T00:00:00Z",
                "isDraft": False,
            },
            {
                "tagName": "amazon-linux-2-2.0.20260629.0",
                "publishedAt": "2026-06-29T00:00:00Z",
                "createdAt": "2026-06-29T00:00:00Z",
                "isDraft": False,
            },
        ]
        plan = prune.plan_prune(
            releases, ["amazon-linux-2", "amazon-linux-2023"], keep=5
        )
        self.assertEqual(
            plan["keep_by_box"]["amazon-linux-2023"][0]["tagName"],
            "amazon-linux-2023-12.20261211.0",
        )
        self.assertEqual(
            plan["keep_by_box"]["amazon-linux-2"][0]["tagName"],
            "amazon-linux-2-2.0.20260629.0",
        )
        self.assertEqual(plan["delete_by_box"]["amazon-linux-2023"], [])
        self.assertEqual(plan["delete_by_box"]["amazon-linux-2"], [])

    def test_groups_independently_and_skips_drafts(self):
        releases = [
            {
                "tagName": "ubuntu-24.04-20261017.0.0",
                "publishedAt": "2026-10-17T00:00:00Z",
                "createdAt": "2026-10-17T00:00:00Z",
                "isDraft": False,
            },
            {
                "tagName": "ubuntu-24.04-20260901.0.0",
                "publishedAt": "2026-09-01T00:00:00Z",
                "createdAt": "2026-09-01T00:00:00Z",
                "isDraft": True,
            },
            {
                "tagName": "mystery-1.0.0",
                "publishedAt": "2026-01-01T00:00:00Z",
                "createdAt": "2026-01-01T00:00:00Z",
                "isDraft": False,
            },
        ]
        plan = prune.plan_prune(
            releases, ["ubuntu-24.04", "almalinux-10"], keep=5
        )
        self.assertEqual(len(plan["keep_by_box"]["ubuntu-24.04"]), 1)
        self.assertEqual(plan["delete_by_box"]["ubuntu-24.04"], [])
        self.assertEqual(plan["unmatched"][0]["tagName"], "mystery-1.0.0")
        self.assertEqual(plan["skipped_drafts"][0]["tagName"], "ubuntu-24.04-20260901.0.0")


class CatalogPruneTests(unittest.TestCase):
    def test_partial_deletion_persists_successful_catalog_change(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "example.json"
            versions = [
                {"version": str(i), "providers": [{"url": f"https://github.com/owner/repo/releases/download/example-{i}/image.box"}]}
                for i in (1, 2, 3)
            ]
            path.write_text(json.dumps({"name": "cloud-image/example", "versions": versions}))
            releases = [
                {"tagName": f"example-{i}", "publishedAt": f"2026-01-0{i}T00:00:00Z"}
                for i in (1, 2, 3)
            ]
            def delete(repo, tag, token):
                if tag == "example-1":
                    raise subprocess.CalledProcessError(1, ["gh"])
            with patch.object(prune, "list_github_releases", return_value=releases), patch.object(prune, "delete_github_release", side_effect=delete):
                result = prune.main(["--repo", "owner/repo", "--keep", "1", "--boxes-dir", str(root), "--distros", str(root / "missing.yaml")])
            self.assertEqual(result, 1)
            self.assertEqual([v["version"] for v in json.loads(path.read_text())["versions"]], ["1", "3"])

    def test_unlisted_releases_do_not_authorize_catalog_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "example.json"
            entry = {"url": "https://github.com/owner/repo/releases/download/example-1/box"}
            catalog = {"name": "cloud-image/example", "versions": [{"version": "1", "providers": [entry]}]}
            path.write_text(json.dumps(catalog))
            with patch.object(prune, "list_github_releases", return_value=[]):
                self.assertEqual(prune.main(["--boxes-dir", tmp, "--repo", "owner/repo", "--distros", str(path.parent / "none")]), 0)
            self.assertEqual(json.loads(path.read_text()), catalog)

    def test_bad_catalog_stops_before_pruning(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "example.json").write_text("{")
            with patch.object(prune, "list_github_releases") as listing:
                with self.assertRaises(ValueError):
                    prune.main(["--boxes-dir", tmp])
                listing.assert_not_called()

    def test_preserve_other_repository_asset(self):
        provider = {"url": "https://github.com/other/repo/releases/download/example-1/box"}
        catalog = {"name": "cloud-image/example", "versions": [{"version": "1", "providers": [provider]}]}
        self.assertEqual(prune.prune_catalog(catalog, {"example-1"}, "owner/repo"), catalog)

    def test_removes_deleted_version_and_asset_urls(self):
        catalog = {
            "name": "cloud-image/almalinux-10",
            "description": "AlmaLinux 10 Cloud Image",
            "versions": [
                {
                    "version": "10.3.20261207.0",
                    "providers": [
                        {
                            "name": "libvirt",
                            "url": "https://github.com/alchemy-solutions/vagrant-cloud-images/releases/download/almalinux-10-10.3.20261207.0/almalinux-10-10.3.20261207.0-amd64-libvirt.box",
                        }
                    ],
                },
                {
                    "version": "10.3.20261116.0",
                    "providers": [
                        {
                            "name": "libvirt",
                            "url": "https://github.com/alchemy-solutions/vagrant-cloud-images/releases/download/almalinux-10-10.3.20261116.0/almalinux-10-10.3.20261116.0-amd64-libvirt.box",
                        }
                    ],
                },
            ],
        }
        updated = prune.prune_catalog(catalog, {"almalinux-10-10.3.20261116.0"})
        self.assertEqual([v["version"] for v in updated["versions"]], ["10.3.20261207.0"])

    def test_dump_catalog_is_stable_json(self):
        dumped = prune.dump_catalog({"name": "cloud-image/x", "versions": []})
        self.assertTrue(dumped.endswith("\n"))
        self.assertEqual(json.loads(dumped)["name"], "cloud-image/x")

    def test_asset_url_parser(self):
        url = "https://github.com/alchemy-solutions/vagrant-cloud-images/releases/download/alpine-3.24-3.24.1-r0/alpine-3.24-3.24.1-r0-amd64-libvirt.box"
        self.assertEqual(prune.release_tag_from_asset_url(url), "alpine-3.24-3.24.1-r0")
        self.assertIsNone(prune.release_tag_from_asset_url("https://example.com/file.box"))


if __name__ == "__main__":
    unittest.main()
