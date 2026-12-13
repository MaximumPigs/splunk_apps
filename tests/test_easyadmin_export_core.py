"""Unit tests for easyadmin_export_core: packing an app folder into <app>-<version>.spl.

The module is new, so before it existed every test here failed with an
ImportError. Files are passed in as (relative path, bytes, mode) entries, as
the rest script's folder reader returns them.
"""

import io
import json
import tarfile

import pytest

import easyadmin_conf_core as conf_core
import easyadmin_core as core
import easyadmin_export_core as export
from easyadmin_core import EasyAdminError, GatewayError

APP_CONF = (b"[launcher]\nversion = 1.0.0\n\n[id]\nname = demo\nversion = 1.0.0\n\n"
            b"[ui]\nlabel = Demo\n")


def entries(**extra):
    base = {
        "default/app.conf": APP_CONF,
        "default/macros.conf": b"# shipped macros\n[one]\ndefinition = a\niseval = 0\n\n[two]\ndefinition = b\n",
        "local/macros.conf": b"[one]\ndefinition = changed\n\n[three]\ndefinition = c\n",
        "default/data/ui/views/v.xml": b"<view>default</view>",
        "local/data/ui/views/v.xml": b"<view>local</view>",
        "default/only.conf": b"# keep this comment\n[s]\nk = v\n",
        "metadata/default.meta": b"[]\naccess = read : [ * ]\n",
        "metadata/local.meta": b"[macros/one]\nowner = admin\n",
        "bin/script.py": b"print('x')\n",
        "lookups/l.csv": b"a,b\n1,2\n",
    }
    base.update(extra)
    return [(path, data, 0o644) for path, data in sorted(base.items())]


def open_package(gz_bytes):
    return tarfile.open(fileobj=io.BytesIO(gz_bytes), mode="r:gz")


def members(gz_bytes):
    with open_package(gz_bytes) as tar:
        return {m.name: tar.extractfile(m).read() for m in tar.getmembers() if m.isfile()}


def conf_of(files, path):
    return dict(conf_core.parse_conf(files[path].decode("utf-8")))


# ------------------------------------------------------------------ merged

def test_merged_local_keys_win_and_new_stanzas_are_appended():
    _name, gz, _info = export.build_package("demo", entries(), merge=True)
    files = members(gz)
    macros = conf_of(files, "demo/default/macros.conf")
    assert macros["one"] == {"definition": "changed", "iseval": "0"}
    assert macros["two"] == {"definition": "b"}
    assert macros["three"] == {"definition": "c"}
    assert [name for name, _ in conf_core.parse_conf(files["demo/default/macros.conf"].decode())] == ["one", "two", "three"]


def test_merged_has_no_local_folder_and_no_local_meta():
    _name, gz, _info = export.build_package("demo", entries(), merge=True)
    names = members(gz)
    assert not [n for n in names if "/local/" in n or n.endswith("local.meta")]


def test_merged_default_only_files_are_byte_identical():
    _name, gz, _info = export.build_package("demo", entries(), merge=True)
    files = members(gz)
    assert files["demo/default/only.conf"] == b"# keep this comment\n[s]\nk = v\n"
    assert files["demo/default/app.conf"] == APP_CONF
    assert files["demo/bin/script.py"] == b"print('x')\n"
    assert files["demo/lookups/l.csv"] == b"a,b\n1,2\n"


def test_merged_local_view_replaces_the_default_one():
    _name, gz, _info = export.build_package("demo", entries(), merge=True)
    assert members(gz)["demo/default/data/ui/views/v.xml"] == b"<view>local</view>"


def test_merged_local_meta_is_folded_into_default_meta():
    _name, gz, _info = export.build_package("demo", entries(), merge=True)
    text = members(gz)["demo/metadata/default.meta"].decode()
    # The app-wide stanza is "[]" in a .meta file: it must not turn into "[default]".
    assert text.startswith("[]\n") and "[default]" not in text
    assert "[macros/one]\nowner = admin" in text
    assert "access = read : [ * ]" in text


def test_merged_with_no_default_counterpart_the_local_file_moves_to_default():
    _name, gz, _info = export.build_package(
        "demo", entries(**{"local/new.conf": b"[x]\na = 1\n"}), merge=True)
    assert conf_of(members(gz), "demo/default/new.conf") == {"x": {"a": "1"}}


def test_merged_continuation_lines_survive():
    text = b"[s]\nsearch = a \\\nb \\\nc\n"
    _name, gz, _info = export.build_package(
        "demo", entries(**{"default/savedsearches.conf": b"[s]\nx = 1\n", "local/savedsearches.conf": text}),
        merge=True)
    merged = members(gz)["demo/default/savedsearches.conf"].decode()
    assert conf_core.parse_conf(merged)[0][1]["search"] == conf_core.parse_conf(text.decode())[0][1]["search"]
    assert conf_core.parse_conf(merged)[0][1]["x"] == "1"


def test_merged_local_install_state_keys_are_dropped_and_defaults_kept():
    _name, gz, _info = export.build_package("demo", entries(**{
        "default/app.conf": APP_CONF + b"\n[install]\nstate = enabled\nis_configured = false\nbuild = 3\n",
        "local/app.conf": (b"[install]\nstate = disabled\nis_configured = true\n"
                           b"install_source_checksum = abc\ninstall_source_local_checksum = def\nbuild = 4\n\n"
                           b"[ui]\nlabel = Changed\n")}), merge=True)
    app_conf = conf_of(members(gz), "demo/default/app.conf")
    assert app_conf["install"] == {"state": "enabled", "is_configured": "false", "build": "4"}
    assert app_conf["ui"]["label"] == "Changed"


def test_merged_local_only_app_conf_is_filtered_too():
    items = [e for e in entries(**{
        "local/app.conf": (b"[launcher]\nversion = 2.0.0\n\n[install]\nis_configured = true\n"
                           b"install_source_checksum = abc\n")}) if e[0] != "default/app.conf"]
    name, gz, _info = export.build_package("demo", items, merge=True)
    app_conf = conf_of(members(gz), "demo/default/app.conf")
    assert "install" not in app_conf and app_conf["launcher"] == {"version": "2.0.0"}
    assert name == "demo-2.0.0.spl"


def test_merged_install_stanza_emptied_by_the_drop_is_not_written():
    _name, gz, _info = export.build_package("demo", entries(**{
        "local/app.conf": b"[install]\ninstall_source_checksum = abc\n"}), merge=True)
    text = members(gz)["demo/default/app.conf"].decode()
    assert "[install]" not in text and "install_source_checksum" not in text


def test_drop_install_state_leaves_its_input_and_other_stanzas_alone():
    stanzas = [("install", {"state": "disabled", "build": "2"}), ("package", {"state": "x"})]
    result = export.drop_install_state(stanzas)
    assert result == [("install", {"build": "2"}), ("package", {"state": "x"})]
    assert stanzas[0][1] == {"state": "disabled", "build": "2"}


# ---------------------------------------------------------------- unmerged

def test_unmerged_keeps_local_and_local_meta_unchanged():
    _name, gz, _info = export.build_package("demo", entries(), merge=False)
    files = members(gz)
    assert files["demo/local/macros.conf"] == b"[one]\ndefinition = changed\n\n[three]\ndefinition = c\n"
    assert files["demo/metadata/local.meta"] == b"[macros/one]\nowner = admin\n"
    assert files["demo/default/macros.conf"].startswith(b"# shipped macros")
    assert files["demo/local/data/ui/views/v.xml"] == b"<view>local</view>"


def test_unmerged_keeps_local_app_conf_install_keys_byte_for_byte():
    text = b"[install]\nis_configured = true\ninstall_source_checksum = abc\n"
    _name, gz, _info = export.build_package("demo", entries(**{"local/app.conf": text}), merge=False)
    assert members(gz)["demo/local/app.conf"] == text


# ----------------------------------------------------------------- left out

@pytest.mark.parametrize("merge", [True, False])
def test_passwords_conf_is_left_out_and_reported(merge):
    extra = {"local/passwords.conf": b"[credential::a]\npassword = $1$x\n",
             "default/passwords.conf": b"[x]\n"}
    _name, gz, info = export.build_package("demo", entries(**extra), merge=merge)
    assert not [n for n in members(gz) if n.endswith("passwords.conf")]
    assert "local/passwords.conf" in info["excluded"] and "default/passwords.conf" in info["excluded"]


@pytest.mark.parametrize("merge", [True, False])
def test_compiled_python_is_left_out(merge):
    extra = {"bin/__pycache__/x.cpython-39.pyc": b"\0", "bin/y.pyc": b"\0"}
    _name, gz, info = export.build_package("demo", entries(**extra), merge=merge)
    assert not [n for n in members(gz) if "__pycache__" in n or n.endswith(".pyc")]
    assert "bin/y.pyc" in info["excluded"]


def test_every_member_sits_under_the_app_folder_with_neutral_ownership():
    _name, gz, _info = export.build_package("demo", entries(), merge=False)
    with open_package(gz) as tar:
        for member in tar.getmembers():
            assert member.name == "demo" or member.name.startswith("demo/")
            assert not member.name.startswith("/") and ".." not in member.name.split("/")
            assert member.uid == 0 and member.gid == 0 and member.uname == "" and member.gname == ""
            assert member.mode in (0o644, 0o755)


def test_executable_files_stay_executable_and_the_archive_is_deterministic():
    items = entries()
    items.append(("bin/run.sh", b"#!/bin/sh\n", 0o750))
    first = export.build_package("demo", items, merge=True)
    second = export.build_package("demo", items, merge=True)
    assert first[1] == second[1]
    with open_package(first[1]) as tar:
        assert tar.getmember("demo/bin/run.sh").mode == 0o755


def test_unsafe_entry_paths_are_refused():
    for bad in ("../x.conf", "/etc/passwd", "default/../../x"):
        with pytest.raises(EasyAdminError):
            export.build_package("demo", [(bad, b"x", 0o644)], merge=False)


# -------------------------------------------------------------------- names

def test_the_name_uses_the_version_in_effect():
    files = {"default/app.conf": APP_CONF, "local/app.conf": b"[launcher]\nversion = 2.0.1\n"}
    assert export.package_name("demo", files) == "demo-2.0.1.spl"


def test_the_name_falls_back_to_the_id_version_then_to_the_app_name():
    assert export.package_name("demo", {"default/app.conf": b"[id]\nversion = 3.1\n"}) == "demo-3.1.spl"
    assert export.package_name("demo", {"default/app.conf": b"[ui]\nlabel = x\n"}) == "demo.spl"
    assert export.package_name("demo", {}) == "demo.spl"


@pytest.mark.parametrize("version", ["1.0/../x", "a b", "1.0;rm", "", "v" * 200])
def test_an_unsafe_version_gives_the_plain_name(version):
    files = {"default/app.conf": ("[launcher]\nversion = %s\n" % version).encode()}
    assert export.package_name("demo", files) == "demo.spl"


@pytest.mark.parametrize("version", ["1.0.0+build.5", "9" * 64])
def test_every_name_package_name_gives_can_be_sent_as_the_download(version):
    # Review of item 174: VERSION_RE allows "+" and 64 characters with a 100-character app name; the
    # download's Content-Disposition check refused them, so a valid app could not be exported.
    app = "a" * 100
    files = {"default/app.conf": ("[launcher]\nversion = %s\n" % version).encode()}
    name = export.package_name(app, files, "tgz")
    assert name == "%s-%s.tgz" % (app, version)
    headers, _body = core.file_response(core.FileResult(name, b"x", "application/gzip", {"filename": name}))
    assert headers["Content-Disposition"] == 'attachment; filename="%s"' % name


def test_the_package_is_named_for_the_version_in_both_modes():
    for merge in (True, False):
        name, _gz, _info = export.build_package("demo", entries(), merge=merge)
        assert name == "demo-1.0.0.spl"


# ------------------------------------------------------------ serialise_conf

def test_serialise_round_trips_continuations_and_keys_before_a_header():
    stanzas = [("default", {"top": "1"}), ("s", {"search": "a\nb\nc", "k": "v"}), ("empty", {})]
    again = conf_core.parse_conf(export.serialise_conf(stanzas))
    assert again == stanzas


# -------------------------------------------------------------- query / gate

def test_query_accepts_a_name_and_a_merge_flag():
    assert export.parse_export_query({"export": "my_app-1.x", "merge": "0"}) == ("my_app-1.x", False, False, "spl")
    assert export.parse_export_query({"export": "my_app"}) == ("my_app", True, False, "spl")
    assert export.parse_export_query({"export": "a", "merge": "1"}) == ("a", True, False, "spl")


def test_query_accepts_contents_and_format():
    assert export.parse_export_query({"export": "a", "contents": "config", "format": "tgz"}) == ("a", True, True, "tgz")
    assert export.parse_export_query({"export": "a", "contents": "all", "format": "spl"}) == ("a", True, False, "spl")


@pytest.mark.parametrize("query", [{"export": ""}, {"export": ".."}, {"export": "."}, {"export": "a/b"},
                                   {"export": "a\\b"}, {"export": "a\n"}, {"export": "x" * 101},
                                   {"export": "a", "merge": "2"}, {"export": "a", "merge": ""},
                                   {"export": "a", "merge": "true"},
                                   {"export": "a", "contents": ""}, {"export": "a", "contents": "everything"},
                                   {"export": "a", "contents": "CONFIG"},
                                   {"export": "a", "format": ""}, {"export": "a", "format": "tar"},
                                   {"export": "a", "format": "SPL"}, {"export": "a", "format": "tar.gz"}])
def test_query_refuses_bad_values_with_400(query):
    with pytest.raises(EasyAdminError) as caught:
        export.parse_export_query(query)
    assert caught.value.status == 400


class Gateway(object):
    def __init__(self, capabilities=("admin_all_objects",), files=None, error=None):
        self.capabilities = capabilities
        self.files = entries() if files is None else files
        self.error = error
        self.read = []
        self.folders = []

    def caller_capabilities(self):
        return list(self.capabilities)

    def read_app_files(self, app, folders=None):
        self.read.append(app)
        self.folders.append(folders)
        if self.error:
            raise self.error
        return self.files


def test_export_needs_admin_all_objects_and_reads_nothing_without_it():
    gateway = Gateway(capabilities=("edit_local_apps", "search"))
    with pytest.raises(EasyAdminError) as caught:
        export.export_app(gateway, {"export": "demo"}, "alice")
    assert caught.value.status == 403 and gateway.read == []


def test_a_bad_query_is_refused_before_anything_is_read():
    gateway = Gateway()
    with pytest.raises(EasyAdminError):
        export.export_app(gateway, {"export": "../x"}, "alice")
    assert gateway.read == []


def test_an_app_that_is_not_listed_is_a_404():
    gateway = Gateway(error=GatewayError("No such app.", status=404))
    with pytest.raises(GatewayError) as caught:
        export.export_app(gateway, {"export": "nope"}, "alice")
    assert caught.value.status == 404


def test_the_result_is_a_gzip_tar_file_with_a_summary():
    gateway = Gateway()
    result = export.export_app(gateway, {"export": "demo", "merge": "1"}, "alice")
    assert isinstance(result, core.FileResult) and result.content_type == "application/gzip"
    payload = result.summary
    assert "data" not in payload and result.filename == payload["filename"]
    assert payload["filename"] == "demo-1.0.0.spl" and payload["merged"] is True
    raw = result.data
    assert payload["bytes"] == len(raw) and payload["files"] == len(members(raw))
    assert "demo/default/macros.conf" in members(raw)
    assert payload["excluded"] == []
    json.dumps(payload)


def test_compiled_python_is_counted_not_listed_in_the_summary():
    class Compiled(Gateway):
        def read_app_files(self, app, folders=None):
            return super(Compiled, self).read_app_files(app, folders) + [
                ("bin/__pycache__/x.cpython-39.pyc", b"\0", 0o644), ("bin/y.pyc", b"\0", 0o644),
                ("local/passwords.conf", b"[x]\n", 0o644)]
    summary = export.export_app(Compiled(), {"export": "demo"}, "alice").summary
    assert summary["excluded_compiled"] == 2 and summary["excluded"] == ["local/passwords.conf"]


def test_the_audit_line_names_the_user_and_the_app_but_no_file_content(caplog):
    caplog.set_level("INFO", logger="easyadmin")
    export.export_app(Gateway(), {"export": "demo", "merge": "0"}, "alice")
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "alice" in text and "demo" in text and "merged=False" in text
    assert "definition" not in text


# --------------------------------------------------------------------- caps

def test_a_package_over_the_byte_cap_is_a_413(monkeypatch):
    monkeypatch.setattr(export, "MAX_EXPORT_BYTES", 100)
    with pytest.raises(EasyAdminError) as caught:
        export.build_package("demo", [("default/a.bin", b"x" * 101, 0o644)], merge=False)
    assert caught.value.status == 413 and "MB" in str(caught.value)


def test_the_413_wording_is_the_shared_megabytes(monkeypatch):
    """One wording for every size message: the export has no copy of megabytes."""
    monkeypatch.setattr(core, "megabytes", lambda count: "<%d bytes>" % count)
    monkeypatch.setattr(export, "MAX_EXPORT_BYTES", 100)
    with pytest.raises(EasyAdminError) as caught:
        export.build_package("demo", [("default/a.bin", b"x" * 101, 0o644)], merge=False)
    assert "<100 bytes>" in str(caught.value) and "<101 bytes>" in str(caught.value)
    assert not hasattr(export, "_megabytes")


def test_a_package_over_the_file_cap_is_a_413(monkeypatch):
    monkeypatch.setattr(export, "MAX_EXPORT_FILES", 3)
    many = [("default/f%d.txt" % i, b"x", 0o644) for i in range(4)]
    with pytest.raises(EasyAdminError) as caught:
        export.build_package("demo", many, merge=False)
    assert caught.value.status == 413


# ------------------------------------------------- configuration only / .tgz (item 148)
# New arguments: before the change these failed with a TypeError or a wrong tuple.

CONFIG_EXTRAS = {"appserver/static/a.js": b"x", "README.md": b"r", "app.manifest": b"{}",
                 "lib/x/y.py": b"y", "defaults.txt": b"top level file, not a folder"}


@pytest.mark.parametrize("merge", [True, False])
def test_config_only_keeps_default_local_metadata_and_lookups(merge):
    _name, gz, info = export.build_package("demo", entries(**CONFIG_EXTRAS), merge=merge, config_only=True)
    files = members(gz)
    tops = {name.split("/")[1] for name in files}
    assert tops == ({"default", "metadata", "lookups"} if merge else {"default", "local", "metadata", "lookups"})
    assert files["demo/lookups/l.csv"] == b"a,b\n1,2\n"
    for gone in ("bin/script.py", "appserver/static/a.js", "README.md", "app.manifest", "lib/x/y.py", "defaults.txt"):
        assert "demo/" + gone not in files
        assert gone not in info["excluded"]
    assert info["config_only"] is True


def test_config_only_still_merges_local_and_leaves_out_passwords():
    extra = {"local/passwords.conf": b"[credential::a]\npassword = $1$x\n"}
    _name, gz, info = export.build_package("demo", entries(**extra), merge=True, config_only=True)
    files = members(gz)
    assert "three" in conf_of(files, "demo/default/macros.conf")
    assert not [n for n in files if "/local/" in n or n.endswith("passwords.conf")]
    assert "local/passwords.conf" in info["excluded"]


def test_everything_is_still_the_default():
    _name, gz, info = export.build_package("demo", entries(**CONFIG_EXTRAS), merge=True)
    files = members(gz)
    assert "demo/bin/script.py" in files and "demo/README.md" in files
    assert info["config_only"] is False and info["format"] == "spl"


def test_is_config_path_wants_a_file_inside_one_of_the_folders():
    assert export.is_config_path("default/app.conf") and export.is_config_path("lookups/a/b.csv")
    assert not export.is_config_path("default") and not export.is_config_path("defaults.txt")
    assert not export.is_config_path("bin/default/x.conf") and not export.is_config_path("README.md")


def test_tgz_is_the_same_bytes_with_a_tgz_name():
    spl = export.build_package("demo", entries(), merge=True, fmt="spl")
    tgz = export.build_package("demo", entries(), merge=True, fmt="tgz")
    assert spl[0] == "demo-1.0.0.spl" and tgz[0] == "demo-1.0.0.tgz"
    assert spl[1] == tgz[1] and tgz[2]["format"] == "tgz"
    assert export.package_name("demo", {}, fmt="tgz") == "demo.tgz"


def test_export_reads_everything_by_default_and_only_the_config_folders_when_asked():
    gateway = Gateway()
    export.export_app(gateway, {"export": "demo"}, "alice")
    export.export_app(gateway, {"export": "demo", "contents": "config"}, "alice")
    assert gateway.folders == [None, export.CONFIG_FOLDERS]


def test_the_payload_and_audit_line_carry_contents_and_format(caplog):
    caplog.set_level("INFO", logger="easyadmin")
    result = export.export_app(Gateway(), {"export": "demo", "contents": "config", "format": "tgz"}, "alice")
    payload = result.summary
    assert payload["contents"] == "config" and payload["format"] == "tgz"
    assert payload["filename"] == "demo-1.0.0.tgz"
    assert not [n for n in members(result.data) if "/bin/" in n]
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "contents=config" in text and "format=tgz" in text
    default = export.export_app(Gateway(), {"export": "demo"}, "alice").summary
    assert default["contents"] == "all" and default["format"] == "spl"
