"""Test bootstrap for the app monorepo.

Each app's ``bin`` directory is put on sys.path so its modules import the same
way they do under Splunk, where the script's own directory is importable.

Module names must therefore be unique across apps. The convention in this repo
is to prefix helper modules with the app name, as in ``fillcontinuous_core``.
"""

import os
import sys
import urllib.error

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APPS_DIR = os.path.join(REPO_ROOT, "apps")
SCRIPTS_DIR = os.path.join(REPO_ROOT, "scripts")


if os.path.isdir(SCRIPTS_DIR) and SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)



def _register_app_bin_directories():
    if not os.path.isdir(APPS_DIR):
        return
    for app_name in sorted(os.listdir(APPS_DIR)):
        bin_dir = os.path.join(APPS_DIR, app_name, "bin")
        if os.path.isdir(bin_dir) and bin_dir not in sys.path:
            sys.path.insert(0, bin_dir)


_register_app_bin_directories()


def _http_error_init_as_on_python_39(self, url, code, msg, hdrs, fp):
    """``HTTPError.__init__`` as Python 3.9 has it.

    3.9 leaves the response base class uninitialised when ``fp`` is None, so
    ``err.read()``, ``err.close()`` and any attribute the class does not set
    raise ``KeyError: 'file'``. 3.13 swaps in an empty ``io.BytesIO`` instead,
    so a test run on 3.13 alone passes code that fails on Splunk's 3.9.
    """
    self.code = code
    self.msg = msg
    self.hdrs = hdrs
    self.fp = fp
    self.filename = url
    # 3.9 never asks an exception for ``__notes__``; 3.11+ does (traceback,
    # pytest's ``raises(match=)``), and pytest copes with the KeyError only
    # before 3.12. Without this, code that is fine on 3.9 would go red here.
    self.__notes__ = []
    if fp is not None:
        self._HTTPError__super_init(fp, hdrs, url, code)


_REAL_HTTP_ERROR_INIT = urllib.error.HTTPError.__init__


def pytest_configure(config):
    """Make the offline suite on a newer Python catch what 3.9 would.

    CI's 3.9 leg went red three times on an ``HTTPError`` built without a
    body (a test fake, ``describe_error``'s getattr, ``exc.close()``) while
    3.13 was green. Patched for the whole session, not per test, so an error
    built when a test module is imported (a parametrize list) behaves as on
    3.9 too. On 3.9 itself nothing changes.
    """
    if sys.version_info >= (3, 10):
        urllib.error.HTTPError.__init__ = _http_error_init_as_on_python_39


def pytest_unconfigure(config):
    urllib.error.HTTPError.__init__ = _REAL_HTTP_ERROR_INIT
