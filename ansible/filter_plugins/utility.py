import copy
import json
import re
import time
import urllib.request
import urllib.parse

from datetime import datetime
from html.parser import HTMLParser
from typing import NamedTuple

# Transient TLS/network errors against distro mirrors (e.g. AlmaLinux CDN).
_URLOPEN_RETRIES = 3
_URLOPEN_RETRY_DELAY_SEC = 5
_URLOPEN_TIMEOUT_SEC = 60

try:
    from ansible.errors import AnsibleFilterError
except ImportError:
    AnsibleFilterError = Exception


class SemanticVersion:
    version = []
    build = None

    def __init__(self, text, sep='.', build_sep='-'):
        assert isinstance(text, str), "Initial value of wrong type"
        version, self.build, *_ = text.split(build_sep) + [None]
        self.version = [int(number) for number in version.split(sep)]
        while len(self.version) < 3:
            self.version.append(0)

    def __repr__(self):
        version = '.'.join([str(number) for number in self.version])
        if self.build is None:
            return version
        else:
            return f"{version}-{self.build}"


class AnchorLinkExtractor(HTMLParser):
    def __init__(self, base_url, pattern):
        super().__init__()
        self.base_url = base_url
        self.links = set()
        try:
            self.regex = re.compile(pattern)
        except re.error as e:
            raise AnsibleFilterError(f"Invalid regex: {e}")

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "a":
            for attr, value in attrs:
                if attr.lower() == "href":
                    if self.regex.search(value):
                        self.links.add(value)


class FilterModule(object):
    def filters(self):
        return {
            'is_expired': self.is_expired,
            'shell_escape': self.shell_escape,
            'get_checksum': self.get_checksum,
            'get_links': self.get_links,
            'get_latest_version': self.get_latest_version,
            'semantic_version': self.semantic_version,
            'merge_box_catalog': self.merge_box_catalog,
        }

    def merge_box_catalog(self, catalog, box_name, description, version, provider_entry):
        """Merge one provider/arch entry into a Vagrant box catalog dict."""
        if catalog in (None, '', {}):
            catalog = {}
        elif isinstance(catalog, str):
            try:
                catalog = json.loads(catalog) if catalog.strip() else {}
            except json.JSONDecodeError as e:
                raise AnsibleFilterError(f"Invalid box catalog JSON: {e}")
        elif not isinstance(catalog, dict):
            raise AnsibleFilterError("Box catalog must be a dict or JSON string")

        result = copy.deepcopy(catalog)
        result['name'] = box_name
        if description:
            result['description'] = description
        versions = result.setdefault('versions', [])

        version_entry = next((v for v in versions if str(v.get('version')) == str(version)), None)
        if version_entry is None:
            version_entry = {'version': str(version), 'providers': []}
            versions.insert(0, version_entry)

        providers = version_entry.setdefault('providers', [])
        match_keys = ('name', 'architecture')
        existing = next(
            (
                p for p in providers
                if all(str(p.get(k)) == str(provider_entry.get(k)) for k in match_keys)
            ),
            None,
        )
        if existing is not None:
            existing.update(provider_entry)
        else:
            providers.append(dict(provider_entry))

        # Newest versions first; keep provider list stable-ish by name then arch
        versions.sort(key=lambda v: str(v.get('version', '')), reverse=True)
        for v in versions:
            v.get('providers', []).sort(
                key=lambda p: (str(p.get('name', '')), str(p.get('architecture', '')))
            )
        return result

    def is_expired(self, str_date=None):
        if not str_date:
            return False
        months = ['january', 'february', 'march', 'april', 'may', 'june', 'july', 'august', 'september', 'october', 'november', 'december']
        try:
            (month, year) = str_date.split(' ')
            month = month.lower()
            year = int(year)
            assert len(month) >= 3
            month = next((i+1 for i, value in enumerate(months) if value.startswith(month)))
        except Exception as e:
            raise AnsibleFilterError(f"Date string '{str_date}' does not respect compact form 'MMM YYYY' (e.g. 'Oct 1974')")
        return f"{year}-{month:02}" < datetime.today().strftime('%Y-%m')

    def shell_escape(self, shell_string):
        escaped_string = ''
        for char in shell_string:
            if char in ['\\', '"']:
                escaped_string += '\\'
            escaped_string += char
        return escaped_string

    def get_checksum(self, text, filename=None, algorithm=''):
        # TODO: GPG check
        algorithms = ['md5', 'sha1', 'sha256', 'sha512']
        if algorithm and algorithm not in algorithms:
            raise AnsibleFilterError(f"Checksum algorithm '{algorithm}' not supported")
        lines = text.splitlines()
        lines = [line for line in lines if not line.startswith('#')]
        re_chk = [
            re.compile(r'\w+\s+\(\S+\)\s+=\s+([0-9a-fA-F]+)'),  # BSD
            re.compile(r'([0-9a-fA-F]+)\s+\S+'),  # GNU
            re.compile(r'([0-9a-fA-F]+)')
        ]
        if len(lines) > 1 and filename:
            lines = [
                line for line in lines
                if re.search(r'\b' + filename + r'\b', line)]
        if len(lines) == 0:
            raise AnsibleFilterError("No checksum found"+(f" for {filename}" if filename else ""))
        #if len(lines) != 1:
        #    raise AnsibleFilterError("Multiple checksums found")
        for chk in re_chk:
            if match := chk.fullmatch(lines[0]):
                return match.group(1)
        raise AnsibleFilterError("Uknown checksum format")

    def _urlopen_html(self, url):
        """Fetch URL as HTML, retrying transient network/TLS failures."""
        last_error = None
        for attempt in range(_URLOPEN_RETRIES):
            try:
                with urllib.request.urlopen(url, timeout=_URLOPEN_TIMEOUT_SEC) as response:
                    content_type = response.headers.get("Content-Type", "")
                    if "text/html" not in content_type:
                        raise AnsibleFilterError("Error: URL does not contain HTML content.")
                    return response.read().decode("utf-8", errors="ignore")
            except AnsibleFilterError:
                raise
            except Exception as e:
                last_error = e
                if attempt + 1 < _URLOPEN_RETRIES:
                    time.sleep(_URLOPEN_RETRY_DELAY_SEC)
        raise AnsibleFilterError(f"Error: {last_error}")

    def get_links(self, url, pattern=''):
        try:
            html = self._urlopen_html(url)
            parser = AnchorLinkExtractor(url, pattern)
            parser.feed(html)
            return sorted(parser.links)
        except AnsibleFilterError:
            raise
        except Exception as e:
            raise AnsibleFilterError(f"Error: {e}")

    def get_latest_version(self, url, pattern=''):
        try:
            html = self._urlopen_html(url)
            parser = AnchorLinkExtractor(url, pattern)
            parser.feed(html)
            if not parser.links:
                raise AnsibleFilterError("Error: No matching version links found.")
            last = sorted(parser.links)[-1]
            version = parser.regex.search(last)
            if version is None:
                raise AnsibleFilterError(f"Error: Version pattern did not match '{last}'.")
            return {k: v for k, v in version.groupdict().items() if v is not None}
        except AnsibleFilterError:
            raise
        except Exception as e:
            raise AnsibleFilterError(f"Error: {e}")

    def semantic_version(self, text, major=None, minor=None, patch=None, build=None):
        ver = SemanticVersion(text)
        try:
            if major is not None:
                ver.version[0] = int(major)
            if minor is not None:
                ver.version[1] = int(minor)
            if patch is not None:
                ver.version[2] = int(patch)
        except Exception as e:
            raise AnsibleFilterError(f"Not integer components: {e}")
        if build is not None:
            ver.build = build
        return f"{ver}"
