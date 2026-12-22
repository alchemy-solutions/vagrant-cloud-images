import io
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ansible/filter_plugins"))
from utility import FilterModule, AnsibleFilterError


class Listing(io.BytesIO):
    headers = {"Content-Type": "text/html"}


class VersionTests(unittest.TestCase):
    def test_latest_numeric(self):
        cases = [
            (r"(?P<major>\d{8})-(?P<minor>\d+)", "20261201-9", "20261201-10", "minor", "10"),
            (r"(?P<version>\d+\.\d+\.\d+)-(?P<build>r\d+)", "3.25.0-r9", "3.25.0-r10", "build", "r10"),
            (r"(?P<version>\d+\.\d+)", "44.9", "44.10", "version", "44.10"),
            (r"(?P<major>\d+)\.(?P<minor>\d+)", "10.9", "10.10", "minor", "10"),
            (r"(?P<version>\d+\.\d+)-(?P<build>\d+\.\d+)", "10.3-9.0", "10.3-10.0", "build", "10.0"),
            (r"OL(?P<major>\d+)U(?P<minor>\d+)", "OL10U9", "OL10U10", "minor", "10"),
        ]
        for pattern, older, newer, group, expected in cases:
            with self.subTest(newer=newer):
                html = f'<a href="{newer}">new</a><a href="{older}">old</a>'
                with patch("urllib.request.urlopen", return_value=Listing(html.encode())):
                    self.assertEqual(FilterModule().get_latest_version("https://example.invalid/", pattern)[group], expected)

    def test_no_matching_version(self):
        with patch("urllib.request.urlopen", return_value=Listing(b"<p>empty</p>")):
            with self.assertRaises(AnsibleFilterError):
                FilterModule().get_latest_version("https://example.invalid/", r"\d+")

    def test_catalog_numeric_order(self):
        catalog = {"versions": [{"version": "9.9.0", "providers": []}]}
        result = FilterModule().merge_box_catalog(catalog, "example", "example", "9.10.0", {"name": "qemu", "architecture": "amd64"})
        self.assertEqual([v["version"] for v in result["versions"]], ["9.10.0", "9.9.0"])
