import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ansible/filter_plugins'))
from utility import FilterModule, AnsibleFilterError


class ChecksumTests(unittest.TestCase):
    def test_standard_formats(self):
        digest = 'ab' * 32
        for text in [digest, f'{digest}  image.qcow2', f'{digest} *image.qcow2', f'SHA256 (image.qcow2) = {digest}']:
            with self.subTest(text=text):
                self.assertEqual(FilterModule().get_checksum(text, 'image.qcow2', 'sha256'), digest)

    def test_reject_wrong_file_conflicting_or_truncated_checksums(self):
        digest = 'ab' * 32
        for data in [digest + '  other.img', 'aa  test.img', digest + '  other.img' + chr(10) + digest,
                     digest + '  test.img' + chr(10) + 'cd' * 32 + '  test.img']:
            with self.assertRaises(AnsibleFilterError):
                FilterModule().get_checksum(data, 'test.img', 'sha256')

    def test_missing_and_malformed(self):
        with self.assertRaises(AnsibleFilterError):
            FilterModule().get_checksum('not a checksum', 'test.img', 'sha256')
