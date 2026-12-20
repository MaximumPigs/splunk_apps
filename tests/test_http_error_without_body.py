"""Pins the conftest fixture that gives HTTPError its Python 3.9 behaviour.

On 3.9 an HTTPError built with ``fp=None`` has no ``file`` behind it, so
touching the response raises KeyError. 3.13 hides that behind an empty
BytesIO. The suite must see the 3.9 behaviour on both.
"""

import io
import traceback
import urllib.error

import pytest


def _bodyless():
    return urllib.error.HTTPError("https://x.invalid/", 503, "m", {}, None)


# Built while the module is imported, as a parametrize list does.
BUILT_AT_IMPORT = _bodyless()


def test_an_unknown_attribute_raises_keyerror():
    with pytest.raises(KeyError):
        getattr(_bodyless(), "x", None)


def test_close_raises_keyerror():
    with pytest.raises(KeyError):
        _bodyless().close()


def test_read_raises_keyerror():
    with pytest.raises(KeyError):
        _bodyless().read()


def test_the_plain_fields_stay_readable():
    err = _bodyless()
    assert (err.code, err.fp, err.headers, err.reason) == (503, None, {}, "m")
    assert err.filename == "https://x.invalid/"
    assert "503" in str(err)


def test_an_error_with_a_body_still_reads():
    err = urllib.error.HTTPError("https://x.invalid/", 500, "m", {}, io.BytesIO(b"abc"))
    assert err.read() == b"abc"
    err.close()


def test_an_error_built_at_import_behaves_as_on_39_too():
    with pytest.raises(KeyError):
        BUILT_AT_IMPORT.close()


def test_pytest_raises_with_match_still_works():
    with pytest.raises(urllib.error.HTTPError, match="HTTP Error 503"):
        raise _bodyless()


def test_a_traceback_of_it_has_no_ignored_error_line():
    try:
        raise _bodyless()
    except urllib.error.HTTPError as err:
        text = "".join(traceback.format_exception(type(err), err, err.__traceback__))
    assert "HTTP Error 503: m" in text
    assert "Ignored error" not in text
