"""The repository's front page keeps up with the apps: Easy Admin's pages, the page-script tests,
the AppInspect warnings each app gets, and the docs folder.

Each had fallen behind: two pages added after the Apps table was written were never put in it,
the testing section did not mention restcollector's page tests (item 371), and the apps gave
warnings the "Current status" table did not list (item 506).

These tests do not run AppInspect. They look for what makes each listed check warn, so they cannot
see a warning from a check that is not listed, or a change in what a new AppInspect version does.
"""

import ipaddress
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

import test_easyadmin_page_scripts as easyadmin_pages
import test_restcollector_page_scripts as restcollector_pages

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text(encoding="utf-8")
UI = ROOT / "apps" / "easyadmin" / "default" / "data" / "ui"


def test_the_easyadmin_row_names_every_page_in_its_menu():
    rows = [line for line in README.splitlines() if line.startswith("| [`easyadmin`]")]
    assert len(rows) == 1
    views = [view.get("name") for view in ET.parse(UI / "nav" / "default.xml").iter("view")]
    assert views
    for view in views:
        label = ET.parse(UI / "views" / (view + ".xml")).findtext("label")
        assert label in rows[0], label


def section(heading, lines=False):
    """The text under a heading, up to the next one, on one line so a re-wrap changes nothing."""
    found = re.search(r"^%s\n(.*?)(?=^##)" % re.escape(heading), README, flags=re.M | re.S)
    return found.group(1) if lines else " ".join(found.group(1).split())


def test_the_page_script_section_names_both_apps_tests_and_harnesses():
    text = section("### Page-script tests")
    for path in ("tests/test_easyadmin_page_scripts.py", "tests/js/easyadmin_page_harness.js",
                 "tests/test_easyadmin_recent_changes.py",
                 "tests/test_restcollector_page_scripts.py", "tests/js/restcollector_page_harness.js"):
        assert (ROOT / path).is_file(), path
        assert path in text, path


def test_the_page_script_section_lists_the_pages_the_tests_load():
    """Taken from the tests' own tables: Index management was loaded before the README said so."""
    text = section("### Page-script tests")
    easyadmin = [view.replace("_management", "").capitalize() for view in easyadmin_pages.PAGES]
    assert "loads the %s and %s management pages" % (", ".join(easyadmin[:-1]), easyadmin[-1]) in text
    restcollector = [view.capitalize() for view in restcollector_pages.PAGES]
    assert "loads the %s pages" % " and ".join(restcollector) in text


def test_the_ci_section_says_both_apps_page_script_tests_need_node():
    assert "the Easy Admin and restcollector page-script tests, which use the Node.js" in section("## CI")


APPS = sorted(conf.parents[1].name for conf in (ROOT / "apps").glob("*/default/app.conf"))

# The .conf files Splunk itself defines, as AppInspect 4.4.1 lists them. Any other is the app's own.
SPLUNK_CONFS = set("""
    alert_actions app audit authentication authorize bookmarks checklist collections commands
    datamodels datatypesbnf default-mode default.meta deployment deploymentclient distsearch
    event_renderers eventdiscoverer eventtypes federated fields global-banner health indexes
    inputs instance.cfg limits literals macros messages metric_alerts metric_rollups multikv
    outputs passwords procmon-filters props pubsub restmap savedsearches searchbnf segmenters
    server serverclass serverclass.seed.xml setup.xml source-classifier sourcetypes
    splunk-launch tags telemetry times transactiontypes transforms ui-prefs ui-tour user-prefs
    user-seed viewstates visualizations web web-features wmi workflow_actions workload_policy
    workload_pools workload_rules
""".split())

# Public DNS servers and placeholders: the addresses AppInspect lets an app name, beside loopback.
ALLOWED_ADDRESSES = set("""
    0.0.0.0 255.255.255.255 208.67.222.222 208.67.220.220 1.1.1.1 1.0.0.1 8.8.8.8 8.8.4.4
    199.85.126.10 199.85.127.10 8.26.56.26 8.20.247.20 9.9.9.9 149.112.112.112
""".split())


def read(path):
    return path.read_text(encoding="utf-8", errors="ignore") if path.is_file() else ""


def files(app, *suffixes):
    """The app's packaged files, by suffix when any are given."""
    for path in sorted(app.rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts and "local" not in path.parts:
            if not suffixes or path.suffix in suffixes:
                yield path


def uncommented(path):
    """A file's text as AppInspect searches it for addresses: without code comments and docstrings.

    It cuts Python comments first, so a `#` in a one-line docstring takes the closing quotes with it.
    From there on it searches docstrings and skips code, and this has to do the same.
    """
    if path.suffix == ".py":
        kept, inside = [], False
        for line in re.sub(r"#[^\n]*", "", read(path)).splitlines():
            quotes = re.findall(r'''^\s*(?:"{3}|'{3})|(?:"{3}|'{3})\s*$''', line)
            if len(quotes) == 1:
                inside = not inside
            elif not quotes and not inside:
                kept.append(line)
        return "\n".join(kept)
    if path.suffix == ".js":
        return re.sub(r"(?s)/\*.*?\*/|(?<!:)//[^\n]*", "", read(path))
    return read(path)


def holds_an_address(app):
    """An IPv4 address, or a version number that reads as one, in any file."""
    for path in files(app):
        for found in re.finditer(r"(?<![\w.])\d{1,3}(?:\.\d{1,3}){3}(?!/[1-3]?\d(?![\w.]))(?![\w.])",
                                 uncommented(path)):
            try:
                address = ipaddress.ip_address(found.group())
            except ValueError:
                continue
            if not address.is_loopback and found.group() not in ALLOWED_ADDRESSES:
                return True
    return False


def has_an_unreplicated_conf(app):
    own = {conf.stem for conf in (app / "default").glob("*.conf")} - SPLUNK_CONFS
    stanza = re.search(r"(?ms)^\[shclustering\]$(.*?)(?=^\[|\Z)", read(app / "default" / "server.conf"))
    replicated = re.findall(r"(?m)^conf_replication_include\.(\w+)\s*=", stanza.group(1) if stanza else "")
    return bool(own) and (stanza is None or bool(own - set(replicated)))


# What makes each check in the "Current status" table warn, given an app's folder.
CAUSES = {
    "check_collections_conf": lambda app: (app / "default" / "collections.conf").is_file(),
    "check_custom_conf_replication": has_an_unreplicated_conf,
    "check_for_indexer_synced_configs": lambda app: any(
        (app / "default" / (name + ".conf")).is_file() for name in ("inputs", "limits", "outputs")),
    "check_for_modular_inputs": lambda app: (app / "README" / "inputs.conf.spec").is_file(),
    "check_for_python_script_existence": lambda app: any(files(app, ".py")),
    "check_for_splunk_js": lambda app: any(
        re.search(r"(?i)splunkjs/mvc", read(path)) for path in files(app, ".html", ".js", ".map")),
    "check_for_updates_disabled": lambda app: not re.search(
        r"(?mi)^check_for_updates\s*=\s*(false|0)\s*$", read(app / "default" / "app.conf")),
    "check_hostnames_and_ips": holds_an_address,
    "check_python_sdk_version": lambda app: any(app.glob("lib/splunk_sdk-*.dist-info/METADATA")),
}

# For each check: files that give an app its cause, then files that come close and do not.
EXAMPLES = {
    "check_collections_conf": ({"default/collections.conf": ""}, {"default/app.conf": ""}),
    "check_custom_conf_replication": (
        {"default/myapp_settings.conf": "", "default/server.conf": "[general]\n"},
        {"default/alert_actions.conf": "", "default/myapp_settings.conf": "", "default/server.conf":
         "[shclustering]\nconf_replication_include.myapp_settings = true\n"}),
    "check_for_indexer_synced_configs": ({"default/inputs.conf": ""}, {"default/props.conf": ""}),
    "check_for_modular_inputs": (
        {"README/inputs.conf.spec": ""}, {"README/myapp.conf.spec": ""}),
    "check_for_python_script_existence": ({"bin/command.py": ""}, {"appserver/static/page.js": ""}),
    "check_for_splunk_js": (
        {"appserver/static/page.js": 'require(["splunkjs/mvc"]);'},
        {"appserver/static/page.js": 'require(["jquery"]);', "README.md": "splunkjs/mvc"}),
    "check_for_updates_disabled": (
        {"default/app.conf": "[package]\nid = myapp\n"},
        {"default/app.conf": "[package]\ncheck_for_updates = false\n"}),
    "check_hostnames_and_ips": (
        {"README.md": "Seen on Splunk 10.6.1.1).\n"},
        {"README.md": "Seen on Splunk 10.6.1. Ask 127.0.0.1, 8.8.8.8 or 10.0.0.0/8, build 10.6.1.1.5\n",
         "bin/command.py": '"""Seen on 10.6.1.1."""\nx = 1  # on 10.6.1.1\n',
         "appserver/static/page.js": "// on 10.6.1.1\n/* and\n   10.6.1.1 */\n"}),
    "check_python_sdk_version": (
        {"lib/splunk_sdk-3.0.0.dist-info/METADATA": ""}, {"lib/splunklib/client.py": ""}),
}


def warning_rows():
    """The warnings table, as {check: (apps it names, reason)}."""
    rows = re.findall(r"^\| `(check_\w+)` \|([^|\n]*)\|([^|\n]*)\|$", section("### Current status", lines=True),
                      flags=re.M)
    assert len(rows) == len({check for check, _, _ in rows}), "a check has two rows"
    return {check: (re.findall(r"`(\w+)`", apps), reason.strip()) for check, apps, reason in rows}


def test_the_warnings_table_has_a_row_and_a_reason_for_each_check():
    rows = warning_rows()
    assert sorted(rows) == sorted(CAUSES)
    for check, (_, reason) in rows.items():
        assert reason, check


@pytest.mark.parametrize("check", sorted(CAUSES))
def test_the_warnings_table_names_the_apps_that_give_each_warning(check):
    assert warning_rows()[check][0] == [app for app in APPS if CAUSES[check](ROOT / "apps" / app)]


@pytest.mark.parametrize("check", sorted(CAUSES))
def test_the_cause_of_each_warning_is_noticed_when_an_app_gains_or_loses_it(check, tmp_path):
    for name, example, expected in zip(("with", "without"), EXAMPLES[check], (True, False)):
        for relative, text in example.items():
            path = tmp_path / name / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        assert CAUSES[check](tmp_path / name) is expected, name


def test_an_address_in_a_docstring_is_noticed_where_appinspect_searches_it(tmp_path):
    script = tmp_path / "bin" / "command.py"
    script.parent.mkdir()
    docstring = 'def f():\n    """Adds rows.\n\n    Seen on 10.6.1.1 too.\n    """\n'
    script.write_text(docstring, encoding="utf-8")
    assert not holds_an_address(tmp_path)
    script.write_text('def e():\n    """Reads ``&#38;``."""\n\n\n' + docstring, encoding="utf-8")
    assert holds_an_address(tmp_path)


def test_the_cluster_warning_is_explained_by_clusters_not_being_supported():
    reason = warning_rows()["check_custom_conf_replication"][1]
    assert "not supported in a search head cluster" in reason
    assert "every member would" in reason and "index each record" in reason
    app_readme = " ".join(read(ROOT / "apps" / "restcollector" / "README.md").split())
    assert "Not supported in a search head cluster" in app_readme


def test_a_warning_the_table_does_not_list_is_said_to_be_new():
    text = section("### Current status")
    assert "none actionable" not in text
    assert "is new: read it before releasing" in text


def test_every_file_in_docs_is_linked_and_the_layout_lists_the_folder():
    block = re.search(r"^## Layout\n\n```\n(.*?)^```", README, flags=re.M | re.S).group(1)
    assert re.search(r"^docs/ ", block, flags=re.M)
    docs = sorted(path.relative_to(ROOT).as_posix() for path in files(ROOT / "docs"))
    assert docs
    assert sorted(set(re.findall(r"\]\((docs/[^)#]+)", README))) == docs
