"""scripts/vendor_splunklib.py: the dist-info it writes beside splunklib/ (no network)."""
import io
import os
import tarfile

import pytest

import vendor_splunklib as vendor

PKG_INFO = b"Metadata-Version: 2.4\nName: splunk-sdk\nVersion: 3.0.0\nSummary: x\n\nbody\n"
LICENSE = b"Apache License\n"


@pytest.fixture
def apps(tmp_path, monkeypatch):
    monkeypatch.setattr(vendor, "APPS_DIR", str(tmp_path / "apps"))
    conf = tmp_path / "apps" / "demo" / "default"
    conf.mkdir(parents=True)
    (conf / "app.conf").write_text("[launcher]\n")
    return tmp_path / "apps" / "demo"


@pytest.fixture
def source(tmp_path):
    root = tmp_path / "sdist" / "splunk_sdk-3.0.0"
    (root / "splunklib").mkdir(parents=True)
    (root / "splunklib" / "__init__.py").write_text("x = 1\n")
    (root / "PKG-INFO").write_bytes(PKG_INFO)
    (root / "LICENSE").write_bytes(LICENSE)
    return str(root)


def tree(path):
    found = {}
    for base, _, files in os.walk(path):
        for name in files:
            full = os.path.join(base, name)
            with open(full, "rb") as handle:
                found[os.path.relpath(full, path)] = handle.read()
    return found


def test_install_writes_the_dist_info_unchanged_and_replaces_an_older_one(apps, source):
    lib = apps / "lib"
    (lib / "splunk_sdk-2.1.1.dist-info").mkdir(parents=True)
    (lib / "splunk_sdk-2.1.1.dist-info" / "METADATA").write_text("old")
    (lib / "other-1.0.dist-info").mkdir()
    (lib / "other-1.0.dist-info" / "METADATA").write_text("keep")

    vendor.install_into("demo", source, "3.0.0")

    dist_info = lib / "splunk_sdk-3.0.0.dist-info"
    assert (dist_info / "METADATA").read_bytes() == PKG_INFO
    assert (dist_info / "licenses" / "LICENSE").read_bytes() == LICENSE
    assert sorted(os.listdir(dist_info)) == ["METADATA", "licenses"]
    assert not (lib / "splunk_sdk-2.1.1.dist-info").exists()
    assert (lib / "other-1.0.dist-info" / "METADATA").read_text() == "keep"
    assert "splunk_sdk-3.0.0.dist-info" in (lib / "SPLUNKLIB_VERSION").read_text()


def test_installing_twice_gives_the_same_tree(apps, source):
    vendor.install_into("demo", source, "3.0.0")
    first = tree(str(apps / "lib"))
    vendor.install_into("demo", source, "3.0.0")
    assert tree(str(apps / "lib")) == first


def test_metadata_must_name_the_sdk_at_the_version_asked_for():
    vendor.check_metadata(PKG_INFO, "3.0.0")
    for data in (PKG_INFO.replace(b"splunk-sdk", b"other"),
                 PKG_INFO.replace(b"3.0.0", b"2.1.1"),
                 b"Summary: nothing\n\n",
                 b""):
        with pytest.raises(SystemExit):
            vendor.check_metadata(data, "3.0.0")


def make_archive(path, members):
    with tarfile.open(path, "w:gz") as archive:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))


def test_an_sdist_without_pkg_info_is_refused_and_writes_nothing(tmp_path):
    archive = str(tmp_path / "a.tar.gz")
    make_archive(archive, {"splunk_sdk-3.0.0/splunklib/__init__.py": b"x = 1\n"})
    work = tmp_path / "work"
    work.mkdir()
    with pytest.raises(SystemExit):
        vendor.extract_sdist(archive, str(work), "3.0.0")


def test_extract_returns_the_package_and_its_metadata(tmp_path):
    archive = str(tmp_path / "a.tar.gz")
    make_archive(archive, {"splunk_sdk-3.0.0/splunklib/__init__.py": b"x = 1\n",
                           "splunk_sdk-3.0.0/splunklib/ai/m.py": b"match x: pass\n",
                           "splunk_sdk-3.0.0/PKG-INFO": PKG_INFO,
                           "splunk_sdk-3.0.0/LICENSE": LICENSE})
    work = tmp_path / "work"
    work.mkdir()
    root = vendor.extract_sdist(archive, str(work), "3.0.0")
    assert os.path.isfile(os.path.join(root, "splunklib", "__init__.py"))
    assert not os.path.exists(os.path.join(root, "splunklib", "ai"))
    assert open(os.path.join(root, "PKG-INFO"), "rb").read() == PKG_INFO


def sdk_files(lib):
    """The SDK's files under an app's lib/, without the caches an import leaves."""
    found = {}
    for base, dirs, files in os.walk(lib):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for name in files:
            if name.endswith(".pyc"):
                continue
            rel = os.path.relpath(os.path.join(base, name), lib)
            top = rel.split(os.sep)[0]
            if top == "SPLUNKLIB_VERSION" or top == "splunklib" or (
                    top.startswith("splunk_sdk-") and top.endswith(".dist-info")):
                with open(os.path.join(base, name), "rb") as handle:
                    found[rel] = handle.read()
    return found


def test_every_app_ships_the_same_sdk_tree():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    trees = {}
    for app in sorted(os.listdir(os.path.join(root, "apps"))):
        lib = os.path.join(root, "apps", app, "lib")
        if os.path.isdir(os.path.join(lib, "splunklib")):
            trees[app] = sdk_files(lib)
    assert len(trees) >= 2, "expected at least two apps vendoring splunklib, found %s" % sorted(trees)
    first, *others = sorted(trees)
    for app in others:
        assert sorted(trees[app]) == sorted(trees[first]), (
            "%s and %s ship different SDK files: %s" % (
                first, app, sorted(set(trees[app]) ^ set(trees[first]))))
        changed = [n for n in trees[first] if trees[app][n] != trees[first][n]]
        assert not changed, "%s and %s differ in %s" % (first, app, changed)
