"""One shared list of hostile values and shapes for the tests of every reader.

Imported by ``test_hostile_values.py`` (the sweep over every ``parse_*`` and
``decode_*`` reader in ``apps/*/bin``) and free for any other test that wants
the same cases. Each value has a *kind*, so a reader that documents text only
is given the text values and a reader that documents an object the objects.

Why one list: the lesson ``python-api-values-crash-converters`` was hit four
times because each implement step tested only the values it thought of. A
value added here reaches every registered reader at once.
"""
import math
from collections import namedtuple

Hostile = namedtuple("Hostile", ["label", "value", "kind"])

NONE, TEXT, NUMBER, LIST, OBJECT = "none", "text", "number", "list", "object"
# Every shape a JSON value or a setting can take. Bytes are not one of them: only a
# reader of a response body takes bytes, and it says so with ``takes=(BYTES,)``.
ALL_KINDS = (NONE, TEXT, NUMBER, LIST, OBJECT)
BYTES = "bytes"

# 5000 digits is past the 4300-digit limit of int(str) on 3.11+, and past 10
# digits of a Retry-After value.
DIGITS_5000 = "9" * 5000

HOSTILE = (
    Hostile("None", None, NONE),
    Hostile("empty text", "", TEXT),
    Hostile("empty list", [], LIST),
    Hostile("empty object", {}, OBJECT),
    Hostile("-1", -1, NUMBER),
    Hostile("0", 0, NUMBER),
    # Larger than a float and than any C integer; json.loads accepts it.
    Hostile("huge int", 10 ** 400, NUMBER),
    Hostile("5000-digit text", DIGITS_5000, TEXT),
    Hostile("inf", math.inf, NUMBER),
    Hostile("nan", math.nan, NUMBER),
    Hostile("1e400 text", "1e400", TEXT),
    # json.loads accepts "\ud800"; it raises UnicodeEncodeError when encoded.
    Hostile("lone surrogate", "\ud800", TEXT),
    Hostile("NUL", "\x00", TEXT),
    Hostile("NBSP", "\u00a0", TEXT),
    Hostile("U+2028", "\u2028", TEXT),
    Hostile("list of None", [None], LIST),
    Hostile("object of None", {"a": None}, OBJECT),
    # Response bodies, as the HTTP client hands them over.
    Hostile("empty body", b"", BYTES),
    Hostile("NUL body", b"\x00", BYTES),
    Hostile("invalid UTF-8", b"\xc3\x28", BYTES),
    Hostile("encoded surrogate", b"\xed\xa0\x80", BYTES),
    Hostile("BOM only", b"\xef\xbb\xbf", BYTES),
    Hostile("5000-digit body", DIGITS_5000.encode("ascii"), BYTES),
    Hostile("1e400 body", b"1e400", BYTES),
    Hostile("NaN body", b'{"a": NaN, "b": -Infinity}', BYTES),
    Hostile("escaped surrogate", b'"\\ud800"', BYTES),
    # Past the recursion limit of json.loads and of a recursive XML walk.
    Hostile("deep nesting", b"[" * 100000, BYTES),
    Hostile("deep XML", b"<a>" * 100000, BYTES),
    Hostile("XML entity", b'<?xml version="1.0"?><!DOCTYPE a [<!ENTITY x "xx">]><a>&x;</a>',
            BYTES),
)

# Content-Type values a response may carry: none, an unknown character set, and
# codec names Python knows but that are not text encodings (LookupError).
HOSTILE_CONTENT_TYPES = (
    None, "", "application/json", "application/json; charset=bogus",
    "text/plain; charset=utf-16", "text/plain; charset=utf-7", "text/plain; charset=rot13",
    "text/plain; charset=base64", "text/plain; charset=unicode_escape",
    "text/plain; charset=" + "x" * 5000,
)


def values_of(kinds=ALL_KINDS):
    """The hostile values whose kind is in ``kinds``, as ``(label, value)``."""
    return [(h.label, h.value) for h in HOSTILE if h.kind in kinds]


def text_values():
    return [h.value for h in HOSTILE if h.kind == TEXT]


# Text a writer must carry to its reader and back unchanged, or refuse
# cleanly. Built per size cap by ``texts_at_cap``.
_SAMPLES = ("a", "\u00e9", "\u20ac", "\U0001f600", "\u00a0", "\u2028", "\x85", '"', "\\")


def texts_at_cap(chars):
    """Texts of exactly ``chars`` characters that stress the *encoded* size:
    one, two, three and four bytes a character, and a character JSON writes as
    six (a control character), plus quotes and backslashes that double."""
    cases = [(repr(sample), sample * chars) for sample in _SAMPLES]
    cases.append(("control characters", "\x01" * chars))
    cases.append(("NUL", "\x00" * chars))
    cases.append(("lone surrogate", "\ud800" * chars))
    return cases
