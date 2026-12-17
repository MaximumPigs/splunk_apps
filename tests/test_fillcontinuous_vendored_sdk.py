"""The vendored Splunk SDK can make a request on its own, as it must inside splunkd."""
import hashlib
import os
import subprocess
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIB = os.path.join(REPO_ROOT, "apps", "fillcontinuous", "lib")

# What binding.handler()'s request function does first is ask importlib.metadata
# for the "splunk-sdk" version (its User-Agent). The connection is replaced by a
# recorder, so nothing leaves the process.
SCRIPT = r"""
import sys
sys.path.insert(0, sys.argv[1])
import splunklib.binding as binding

sent = []

class Sock:
    def settimeout(self, value):
        pass

class Response:
    status = 200
    reason = "OK"
    def getheaders(self):
        return []
    def getheader(self, name, default=None):
        return default
    def read(self, *args):
        return b""

class Connection:
    def __init__(self, *args, **kwargs):
        self.sock = Sock()
    def request(self, method, path, body=None, headers=None):
        sent.append(dict(headers or {}))
    def getresponse(self):
        return Response()
    def close(self):
        pass

binding.client.HTTPSConnection = Connection
binding.handler()("https://127.0.0.1:8089/services", {"method": "GET", "headers": [], "body": ""})
print(sent[0]["User-Agent"])
"""


def stamped_version():
    with open(os.path.join(LIB, "SPLUNKLIB_VERSION"), encoding="utf-8") as handle:
        return handle.readline().split()[1]


def sha256(path):
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


def test_the_vendored_sdk_resolves_its_own_version_and_sends_a_request():
    # -I -S: no site-packages and no PYTHONPATH, so an installed splunk-sdk (or
    # another app's lib) cannot hide a missing dist-info, which is what
    # splunkd's Python would hit.
    run = subprocess.run([sys.executable, "-I", "-S", "-c", SCRIPT, LIB],
                         capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr
    assert run.stdout.strip() == "splunk-sdk-python/" + stamped_version()


def test_the_vendored_metadata_is_the_published_one():
    version = stamped_version()
    dist_info = os.path.join(LIB, "splunk_sdk-%s.dist-info" % version)
    assert sha256(os.path.join(dist_info, "METADATA")) == (
        "66aad371a98aff800d0627a86807d4daff189e95aa741143d1987d5b760b43da")
    assert sha256(os.path.join(dist_info, "licenses", "LICENSE")) == (
        "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30")
    # Exactly one, and only what the SDK reads: RECORD would list files not shipped.
    assert [n for n in os.listdir(LIB) if n.endswith(".dist-info")] == [os.path.basename(dist_info)]
    assert sorted(os.listdir(dist_info)) == ["METADATA", "licenses"]
