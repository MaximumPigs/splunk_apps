"""restcollector.log: the input and every endpoint set it up one way, and a line holding half a
surrogate pair (which has no UTF-8 bytes) is written, not dropped (issue #384)."""
import glob
import importlib
import logging
import os
import sys
import types

import pytest

import restcollector as rc
import restcollector_auth_core as auth_core

BIN = os.path.dirname(rc.__file__)
ENDPOINTS = sorted(os.path.basename(path)[:-len(".py")]
                   for path in glob.glob(os.path.join(BIN, "*_rest.py")))
BAD = chr(0xD800)


@pytest.fixture
def splunk_home(tmp_path, monkeypatch):
    (tmp_path / "var" / "log" / "splunk").mkdir(parents=True)
    monkeypatch.setenv("SPLUNK_HOME", str(tmp_path))
    return tmp_path / "var" / "log" / "splunk" / "restcollector.log"


@pytest.fixture
def stand_ins(monkeypatch):
    """The splunk modules an endpoint script imports at the top, and no handler left behind."""
    for name in ("splunk", "splunk.persistconn", "splunk.persistconn.application"):
        module = types.ModuleType(name)
        module.__path__ = []
        monkeypatch.setitem(sys.modules, name, module)
    sys.modules["splunk.persistconn.application"].PersistentServerConnectionApplication = object
    loggers = []
    yield loggers
    for logger in loggers:
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()


def endpoint(monkeypatch, loggers, name):
    monkeypatch.delitem(sys.modules, name, raising=False)
    module = importlib.import_module(name)
    monkeypatch.delitem(sys.modules, name)
    for handler in list(module.logger.handlers):
        module.logger.removeHandler(handler)
        handler.close()
    loggers.append(module.logger)
    handlers = [value for value in vars(module).values()
                if isinstance(value, type) and value.__module__ == name]
    handlers[0]("", "")  # the handler class sets the logger up
    handlers[0]("", "")  # and a second request's instance adds nothing
    return module.logger


def test_there_are_five_endpoints():
    assert len(ENDPOINTS) == 5, ENDPOINTS


@pytest.mark.parametrize("name", ENDPOINTS)
def test_an_endpoint_keeps_a_line_holding_half_a_pair(splunk_home, stand_ins, monkeypatch, name):
    logger = endpoint(monkeypatch, stand_ins, name)
    lost = []
    assert len(logger.handlers) == 1
    assert logger.level == logging.INFO and not logger.propagate
    assert any(isinstance(f, auth_core.RedactingFilter) for f in logger.handlers[0].filters)
    logger.handlers[0].handleError = lost.append
    logger.info("changed by %s", "a" + BAD + "b")
    logger.handlers[0].flush()
    assert not lost
    assert splunk_home.read_text(encoding="utf-8").endswith(" INFO changed by a\\ud800b\n")


def test_the_input_keeps_a_line_holding_half_a_pair(splunk_home):
    rc.setup_logging()
    try:
        lost = []
        rc.log.handlers[0].handleError = lost.append
        rc.log.info("collected %s", "a" + BAD + "b")
        rc.log.handlers[0].flush()
        assert not lost
        assert splunk_home.read_text(encoding="utf-8").endswith(" INFO collected a\\ud800b\n")
    finally:
        for handler in list(rc.log.handlers):
            rc.log.removeHandler(handler)
            handler.close()


def test_a_secret_holding_half_a_pair_is_masked_in_the_log(splunk_home):
    rc.setup_logging()
    try:
        rc.redactor.add("s3cret" + BAD + "value")
        rc.log.warning("echoed %s", "s3cret" + BAD + "value")
        rc.log.handlers[0].flush()
        text = splunk_home.read_text(encoding="utf-8")
        assert "s3cret" not in text and "echoed ********" in text
    finally:
        rc.redactor.clear()
        for handler in list(rc.log.handlers):
            rc.log.removeHandler(handler)
            handler.close()


def test_a_log_file_that_cannot_be_opened_falls_back_to_stderr_still_masked(tmp_path, capsys):
    rc.setup_logging(str(tmp_path / "missing"))
    try:
        rc.redactor.add("s3cret-value")
        rc.log.warning("echoed %s", "s3cret-value")
        assert "echoed ********" in capsys.readouterr().err
    finally:
        rc.redactor.clear()
        for handler in list(rc.log.handlers):
            rc.log.removeHandler(handler)
            handler.close()


def test_only_the_shared_set_up_opens_a_log_file():
    # A second handler built elsewhere would drop the lines this one keeps.
    openers = []
    for path in glob.glob(os.path.join(BIN, "*.py")):
        with open(path, encoding="utf-8") as source:
            if "FileHandler(" in source.read():
                openers.append(os.path.basename(path))
    assert openers == ["restcollector_log.py"]
