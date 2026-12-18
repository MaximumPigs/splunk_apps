"""The documented syntax must list every option the command declares.

The README, the Splunkbase listing and the command's own docstring each carry a
synopsis, and a new option (maxrows) once reached the option table but not the
synopsis. searchbnf.conf carries a fourth, the one the Search Assistant shows
while a search is typed, for the command and for its fillgaps alias. Reading the
options from the command keeps all of them from drifting.
"""

import os
import re

import pytest

fillcontinuous = pytest.importorskip(
    "fillcontinuous",
    reason="vendored splunklib is missing; run scripts/vendor_splunklib.py",
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = os.path.join(ROOT, "apps", "fillcontinuous")


def declared_options():
    """Options this command adds, not the SDK's inherited ones or the by list."""
    from splunklib.searchcommands.decorators import Option
    cls = fillcontinuous.FillContinuousCommand
    inherited = {name for base in cls.__mro__[1:] for name, value in vars(base).items()
                 if isinstance(value, Option)}
    return sorted(name for name, value in vars(cls).items()
                  if isinstance(value, Option) and name not in inherited and name != "by")


def synopsis(text):
    """The first fenced block after a line that starts the syntax."""
    match = re.search(r"\n(?:```[a-z]*\n|\s+\.\. code-block::\n)(\s*fillcontinuous \[.*?)(?:\n```|\n\s*\n)",
                      text, re.S)
    assert match, "no fillcontinuous synopsis found"
    return match.group(1)


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as handle:
        return handle.read()


def test_the_command_declares_the_options_we_expect():
    # Guards the helper itself: an empty list would make every check below pass.
    assert {"span", "fillvalue", "marker", "start", "end", "maxbuckets", "maxrows"} <= set(declared_options())


@pytest.mark.parametrize("where", [
    ("apps", "fillcontinuous", "README.md"),
    ("splunkbase", "fillcontinuous", "listing.md"),
    ("apps", "fillcontinuous", "bin", "fillcontinuous.py"),
])
def test_every_option_is_in_the_synopsis(where):
    text = synopsis(read(*where))
    missing = [name for name in declared_options() if name + "=" not in text]
    assert not missing, "%s synopsis lacks %s" % ("/".join(where), missing)


def searchbnf_syntax(stanza):
    """The syntax line of one searchbnf.conf stanza."""
    text = read("apps", "fillcontinuous", "default", "searchbnf.conf")
    match = re.search(r"^\[%s-command\]\n(?:(?!\[).*\n)*?syntax = (.*)$" % re.escape(stanza),
                      text, re.M)
    assert match, "no syntax line in [%s-command]" % stanza
    return match.group(1)


@pytest.mark.parametrize("stanza", ["fillcontinuous", "fillgaps"])
def test_every_option_is_in_the_search_assistant_syntax(stanza):
    text = searchbnf_syntax(stanza)
    missing = [name for name in declared_options() if "(%s=" % name not in text]
    assert not missing, "searchbnf.conf [%s-command] syntax lacks %s" % (stanza, missing)


@pytest.mark.parametrize("where", [
    ("apps", "fillcontinuous", "README.md"),
    ("apps", "fillcontinuous", "default", "searchbnf.conf"),
    ("splunkbase", "fillcontinuous", "listing.md"),
])
def test_the_documented_ranges_follow_the_ceilings(where):
    # The ceilings are enforced in the core; a documented range that drifted
    # from them would tell people the wrong thing to type.
    text = read(*where)
    for ceiling in (fillcontinuous.DEFAULT_MAX_BUCKETS, fillcontinuous.DEFAULT_MAX_ROWS):
        assert re.search(r"from 1 to %d\b" % ceiling, re.sub(r"\\\n\s*", "", text)), \
            "%s does not say 'from 1 to %d'" % ("/".join(where), ceiling)


@pytest.mark.parametrize("where", [
    ("apps", "fillcontinuous", "README.md"),
    ("splunkbase", "fillcontinuous", "listing.md"),
    ("apps", "fillcontinuous", "bin", "fillcontinuous.py"),
])
def test_the_synopsis_shows_the_search_window_keywords(where):
    text = synopsis(read(*where))
    assert "start=<epoch>|earliest" in text and "end=<epoch>|latest" in text


@pytest.mark.parametrize("stanza", ["fillcontinuous", "fillgaps"])
def test_the_search_assistant_syntax_shows_the_search_window_keywords(stanza):
    text = searchbnf_syntax(stanza)
    assert "(start=(<epoch>|earliest))?" in text and "(end=(<epoch>|latest))?" in text


@pytest.mark.parametrize("where", [
    ("apps", "fillcontinuous", "README.md"),
    ("splunkbase", "fillcontinuous", "listing.md"),
    ("apps", "fillcontinuous", "default", "searchbnf.conf"),
])
def test_the_documents_use_the_keywords_in_their_example(where):
    assert "start=earliest end=latest" in read(*where)
