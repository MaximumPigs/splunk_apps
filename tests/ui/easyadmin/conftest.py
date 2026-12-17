"""Fixtures for easyadmin's tests on a real Splunk, on top of the shared ones in the parent conftest.

``index_sandbox`` tracks and removes the ``splktest_`` indexes a test creates, and ``_index_sweep``
removes any a killed run left; see tests/easyadmin_index_sandbox.py.
"""

from easyadmin_index_sandbox import _index_sweep, index_sandbox  # noqa: F401
