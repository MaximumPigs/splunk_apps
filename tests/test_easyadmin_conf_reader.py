"""ConfFileReader.read_local and read_conf: .conf files read-only, confined to etc/ and size-capped."""

import importlib
import os
import sys
import types

import pytest


@pytest.fixture
def conf_rest(monkeypatch):
    """easyadmin_conf_rest with stand-ins for the splunk modules it imports at the top.

    The reader under test never calls them. The stand-ins and the modules
    imported through them are removed again so no other test sees them.
    """
    for name in ("easyadmin_conf_rest", "easyadmin_rest"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    stand_ins = {}
    for name in ("splunk", "splunk.persistconn", "splunk.persistconn.application", "splunk.rest"):
        stand_ins[name] = types.ModuleType(name)
        monkeypatch.setitem(sys.modules, name, stand_ins[name])
    stand_ins["splunk"].__path__ = []
    stand_ins["splunk.persistconn"].__path__ = []
    stand_ins["splunk.persistconn.application"].PersistentServerConnectionApplication = object
    module = importlib.import_module("easyadmin_conf_rest")
    yield module
    for name in ("easyadmin_conf_rest", "easyadmin_rest"):
        sys.modules.pop(name, None)


@pytest.fixture
def reader(conf_rest, tmp_path):
    local = tmp_path / "etc" / "apps" / "myapp" / "local"
    local.mkdir(parents=True)
    (local / "savedsearches.conf").write_text(u"[a]\nx = 1\n", encoding="utf-8")
    system = tmp_path / "etc" / "system" / "local"
    system.mkdir(parents=True)
    (system / "macros.conf").write_text(u"[m]\ny = 2\n", encoding="utf-8")
    (tmp_path / "etc" / "apps" / "other").mkdir()
    (tmp_path / "secret.conf").write_text(u"[s]\nz = 3\n", encoding="utf-8")
    return conf_rest.ConfFileReader(str(tmp_path))


def test_reads_the_local_file_of_an_app_and_of_system(reader):
    assert reader.read_local("savedsearches", "myapp") == u"[a]\nx = 1\n"
    assert reader.read_local("macros", "system") == u"[m]\ny = 2\n"


def test_none_for_a_missing_file_an_unknown_app_or_a_bad_name(reader):
    assert reader.read_local("savedsearches", "other") is None
    assert reader.read_local("savedsearches", "nope") is None
    assert reader.read_local("savedsearches", "..") is None
    assert reader.read_local("../../secret", "myapp") is None
    assert reader.read_local("savedsearches", "../myapp") is None


def test_a_link_out_of_etc_is_not_followed(reader, tmp_path):
    link = tmp_path / "etc" / "apps" / "other" / "local"
    try:
        os.symlink(str(tmp_path), str(link), target_is_directory=True)
    except (OSError, NotImplementedError, AttributeError):
        pytest.skip("symbolic links need a privilege here")
    assert reader.read_local("secret", "other") is None


def test_the_app_listing_is_read_once(reader, conf_rest, monkeypatch):
    calls = []
    real = os.listdir
    monkeypatch.setattr(conf_rest.os, "listdir", lambda p: calls.append(p) or real(p))
    reader.read_local("savedsearches", "myapp")
    reader.read_local("savedsearches", "myapp")
    assert len(calls) == 1


def test_read_conf_returns_each_layer_that_has_the_file(reader):
    assert reader.read_conf("savedsearches") == {("myapp", "local"): u"[a]\nx = 1\n"}
    assert reader.read_conf("macros") == {("system", "local"): u"[m]\ny = 2\n"}


def test_read_conf_does_not_follow_a_link_out_of_etc(reader, tmp_path):
    link = tmp_path / "etc" / "apps" / "other" / "local"
    try:
        os.symlink(str(tmp_path), str(link), target_is_directory=True)
    except (OSError, NotImplementedError, AttributeError):
        pytest.skip("symbolic links need a privilege here")
    assert reader.read_conf("secret") == {}


def test_a_file_over_the_per_file_limit_is_skipped_by_both_readers(reader, conf_rest, monkeypatch):
    monkeypatch.setattr(conf_rest.conf_core, "MAX_FILE_CHARS", 5)
    assert reader.read_conf("savedsearches") == {}
    assert reader.read_local("savedsearches", "myapp") is None


def test_read_conf_refuses_a_conf_over_the_total_limit_with_413(reader, conf_rest, tmp_path, monkeypatch):
    other = tmp_path / "etc" / "apps" / "other" / "local"
    other.mkdir()
    (other / "savedsearches.conf").write_text(u"[b]\ny = 22\n", encoding="utf-8")
    monkeypatch.setattr(conf_rest.conf_core, "MAX_TOTAL_CHARS", 15)
    with pytest.raises(conf_rest.core.EasyAdminError) as caught:
        reader.read_conf("savedsearches")
    assert caught.value.status == 413


# ------------------------------ the check after a settings edit: unreadable is not "not there" (item 364)

def test_a_layer_that_must_be_read_is_returned_and_a_missing_file_is_an_answer(reader):
    assert reader.read_own_layers("savedsearches", "myapp", must_read="local") == {"local": u"[a]\nx = 1\n"}
    assert reader.read_own_layers("macros", "system", must_read="local") == {"local": u"[m]\ny = 2\n"}
    assert reader.read_own_layers("macros", "myapp", must_read="local") == {}
    assert reader.read_own_layers("macros", "nope", must_read="local") == {}


def _refused(conf_rest, reader, *args, **kw):
    with pytest.raises(conf_rest.core.GatewayError) as caught:
        reader.read_own_layers(*args, **kw)
    assert caught.value.status == 500   # not 404: that would read as an answer
    return str(caught.value)


def test_a_file_linked_out_of_etc_cannot_be_checked(conf_rest, reader, tmp_path):
    # An app whose folder is a link to a working copy elsewhere: Splunk reads and writes it.
    outside = tmp_path / "work"
    (outside / "local").mkdir(parents=True)
    (outside / "local" / "macros.conf").write_text(u"[m]\n", encoding="utf-8")
    try:
        os.symlink(str(outside), str(tmp_path / "etc" / "apps" / "linked"), target_is_directory=True)
    except (OSError, NotImplementedError, AttributeError):
        pytest.skip("symbolic links need a privilege here")
    assert reader.read_own_layers("macros", "linked") == {}
    assert reader.read_own_layers("macros", "linked", must_read="user") == {}   # another layer was written
    assert _refused(conf_rest, reader, "macros", "linked", must_read="local") == "it links outside etc/"


def test_a_file_over_the_size_limit_cannot_be_checked(conf_rest, reader, monkeypatch):
    monkeypatch.setattr(conf_rest.conf_core, "MAX_FILE_CHARS", 5)
    assert reader.read_own_layers("savedsearches", "myapp") == {}
    assert _refused(conf_rest, reader, "savedsearches", "myapp",
                    must_read="local") == "it is longer than 5 characters"


def test_a_file_that_cannot_be_opened_or_looked_at_cannot_be_checked(conf_rest, reader, monkeypatch):
    def refuse(*_args, **_kw):
        raise PermissionError(13, "Permission denied")
    with monkeypatch.context() as patch:
        patch.setattr(conf_rest.io, "open", refuse)
        assert reader.read_own_layers("savedsearches", "myapp") == {}
        assert _refused(conf_rest, reader, "savedsearches", "myapp", must_read="local") == "it could not be opened"
    # A folder on the way that may not be entered: isfile() only says False.
    with monkeypatch.context() as patch:
        patch.setattr(conf_rest.os.path, "isfile", lambda path: False)
        patch.setattr(conf_rest.os, "stat", refuse)
        assert _refused(conf_rest, reader, "savedsearches", "myapp", must_read="local") == "it could not be opened"


@pytest.mark.parametrize("folder, user, layer", [("apps", None, "local"), ("users", "alice", "user")])
def test_a_folder_that_cannot_be_listed_is_not_an_app_or_user_without_the_file(conf_rest, reader, monkeypatch,
                                                                             folder, user, layer):
    real = os.listdir

    def listdir(path):
        if os.path.basename(str(path)) == folder:
            raise PermissionError(13, "Permission denied")
        return real(path)
    monkeypatch.setattr(conf_rest.os, "listdir", listdir)
    reader.read_own_layers("savedsearches", "myapp", user)   # as before: what can be read
    assert _refused(conf_rest, reader, "savedsearches", "myapp", user,
                    must_read=layer) == "the folder etc/%s could not be listed" % folder
