"""The accounts endpoint's logic for an HMAC account: its key (required, write-only, kept by a
save that does not give one), its settings and their refusals, and what changing the type drops."""
import json

import pytest

from test_restcollector_accountscore import Gateway, call, create, message

KEY = "hmac-key-Zq81xT"
HMAC = {"name": "signed", "authentication": "hmac", "hmac_key": KEY}


def update(gateway, name="signed", **body):
    return call(gateway, "POST", name, dict({"action": "update"}, **body))


def test_create_with_the_defaults_stores_the_key_and_reports_only_that_it_is_set():
    g = Gateway()
    status, payload = create(g, **HMAC)
    assert status == 201
    account = payload["account"]
    assert account["authentication"] == "hmac" and account["hmac_key_set"] is True
    assert KEY not in json.dumps(payload) and KEY not in json.dumps(g.accounts)
    assert g.secrets == {("signed", "hmac_key"): KEY}


def test_create_needs_the_key():
    g = Gateway()
    status, payload = create(g, **{k: v for k, v in HMAC.items() if k != "hmac_key"})
    assert status == 400
    assert message(payload) == "hmac_key is required for hmac: set it with the hmac_key field."
    assert g.accounts == {} and g.secrets == {}


@pytest.mark.parametrize("change,expected", [
    ({"hmac_algorithm": "md5"}, "hmac_algorithm: must be one of sha256, sha512, sha1"),
    ({"hmac_encoding": "base32"}, "hmac_encoding: must be one of hex, base64"),
    ({"hmac_string_to_sign": "${foo}"}, "hmac_string_to_sign: position 3: unknown placeholder; "
                                         "the placeholders are"),
    ({"hmac_string_to_sign": "a\nb"}, "hmac_string_to_sign: must be one line; write \\n"),
    ({"hmac_string_to_sign": "${nonce}"}, "hmac_nonce_header: is blank, and hmac_string_to_sign "
                                          "uses ${nonce}"),
    ({"hmac_signature_expression": "none"}, "hmac_signature_expression: must contain ${signature}"),
    ({"hmac_signature_header": "bad header"}, "hmac_signature_header: must be a valid header name"),
    ({"hmac_algorithm": 5}, "hmac_algorithm must be text."),
    ({"hmac_string_to_sign": ["a"]}, "hmac_string_to_sign must be text."),
    ({"hmac_string_to_sign": "\ud800"}, "hmac_string_to_sign holds a character that cannot be stored"),
    ({"hmac_nonce_header": "x\u00a0y"}, "hmac_nonce_header: must be a valid header name"),
])
def test_a_bad_setting_is_refused_naming_it_and_nothing_is_stored(change, expected):
    g = Gateway()
    status, payload = create(g, **dict(HMAC, **change))
    assert status == 400 and message(payload).startswith(expected), message(payload)
    assert g.accounts == {} and g.secrets == {}
    assert KEY not in message(payload)


def test_the_settings_are_stored_in_the_words_the_conf_spec_names():
    g = Gateway()
    create(g, **dict(HMAC, hmac_algorithm=" SHA512 ", hmac_encoding="Base64",
                     hmac_nonce_header="X-Nonce", hmac_string_to_sign="${method}\\n${nonce}"))
    stored = g.accounts["signed"]
    assert stored["hmac_algorithm"] == "sha512" and stored["hmac_encoding"] == "base64"
    assert stored["hmac_nonce_header"] == "X-Nonce"
    assert stored["hmac_string_to_sign"] == "${method}\\n${nonce}"
    assert "client_secret" not in stored


def test_a_save_without_a_key_keeps_the_stored_one_and_a_given_key_replaces_it():
    g = Gateway()
    create(g, **HMAC)
    status, payload = update(g, authentication="hmac", hmac_algorithm="sha512")
    assert status == 200 and payload["account"]["hmac_key_set"] is True
    assert g.secrets[("signed", "hmac_key")] == KEY
    assert g.accounts["signed"]["hmac_algorithm"] == "sha512"
    update(g, authentication="hmac", hmac_key="another-key-9999")
    assert g.secrets[("signed", "hmac_key")] == "another-key-9999"


def test_the_key_is_in_no_audit_line():
    g = Gateway()
    audit = []
    create(g, name="signed", authentication="basic", username="u", password="pw-123456")
    call(g, "POST", "signed", {"action": "update", "authentication": "hmac", "hmac_key": KEY},
         log=audit.append)
    assert any("deleted password" in line for line in audit)
    assert KEY not in "".join(audit)


def test_a_key_over_the_limit_is_refused():
    g = Gateway()
    status, payload = create(g, **dict(HMAC, hmac_key="k" * 8193))
    assert status == 400 and "hmac_key must be at most 8192 characters" in message(payload)
    assert create(Gateway(), **dict(HMAC, hmac_key="k" * 8192))[0] == 201


def test_the_key_is_not_a_named_secret():
    g = Gateway()
    status, payload = create(g, **dict(HMAC, secrets={"hmac_key": "x-value-12"}))
    assert status == 400 and "secrets.hmac_key" in message(payload)


def test_a_secret_of_another_type_is_refused():
    g = Gateway()
    status, _ = create(g, **dict(HMAC, password="pw-123456"))
    assert status == 400


def test_changing_to_hmac_drops_the_old_types_secrets_and_needs_the_key():
    g = Gateway()
    create(g, name="signed", authentication="basic", username="u", password="pw-123456")
    status, payload = update(g, authentication="hmac")
    assert status == 400 and "hmac_key is required for hmac" in message(payload)
    status, _ = update(g, authentication="hmac", hmac_key=KEY)
    assert status == 200 and {n for _, n in g.secrets} == {"hmac_key"}


def test_changing_away_from_hmac_drops_the_key_and_the_settings():
    g = Gateway()
    create(g, **dict(HMAC, hmac_algorithm="sha512"))
    status, _ = update(g, authentication="none")
    assert status == 200 and g.secrets == {}
    assert not g.accounts["signed"].get("hmac_algorithm")


def test_the_listing_shows_the_settings_and_never_the_key():
    g = Gateway()
    create(g, **dict(HMAC, hmac_algorithm="sha1"))
    _, payload = call(g, "GET")
    listed = payload["accounts"][0]
    assert listed["hmac_algorithm"] == "sha1" and listed["hmac_key_set"] is True
    assert KEY not in json.dumps(payload)
    assert any(t["id"] == "hmac" for t in payload["schema"]["types"])


# ------------------------------------------------------------- the key's encoding

B64_KEY = "aG1hYy1rZXktWnE4MXhU"  # "hmac-key-Zq81xT"
HEX_KEY = "686d61632d6b65792d5a713831785478"
ENCODED = {"base64": B64_KEY, "hex": HEX_KEY}


def writes(gateway):
    return [c for c in gateway.calls if c in ("create", "update", "delete", "write_secret",
                                              "delete_secret")]


@pytest.mark.parametrize("encoding", ["base64", "hex"])
def test_an_encoded_key_is_stored_trimmed_and_the_word_as_the_spec_names_it(encoding):
    g = Gateway()
    status, payload = create(g, **dict(HMAC, hmac_key_encoding=" %s " % encoding.upper(),
                                       hmac_key=" \t%s\r\n" % ENCODED[encoding]))
    assert status == 201, message(payload)
    assert g.secrets == {("signed", "hmac_key"): ENCODED[encoding]}
    assert g.accounts["signed"]["hmac_key_encoding"] == encoding
    assert payload["account"]["hmac_key_encoding"] == encoding
    assert ENCODED[encoding] not in json.dumps(payload)
    assert "read_secret" not in g.calls


def test_a_text_key_is_stored_exactly_as_typed():
    g = Gateway()
    status, payload = create(g, **dict(HMAC, hmac_key="  spaced key \n"))
    assert status == 201, message(payload)
    assert g.secrets == {("signed", "hmac_key"): "  spaced key \n"}
    assert g.accounts["signed"]["hmac_key_encoding"] == "text"


BAD_KEYS = [("base64", "not base64 Zq81!", "hmac_key: is not valid base64"),
            ("hex", "not hex Zq81", "hmac_key: is not valid hex"),
            ("base64", "  \n ", "hmac_key: is blank; type the key in base64"),
            ("hex", "  ", "hmac_key: is blank; type the key in hex")]


@pytest.mark.parametrize("encoding,typed,expected", BAD_KEYS)
def test_a_key_that_does_not_decode_is_refused_on_create_and_nothing_is_written(
        encoding, typed, expected):
    g = Gateway()
    audit = []
    status, payload = call(g, "POST", None, dict(HMAC, action="create", hmac_key_encoding=encoding,
                                                 hmac_key=typed), log=audit.append)
    assert status == 400 and message(payload).startswith(expected), message(payload)
    assert g.accounts == {} and g.secrets == {} and writes(g) == []
    assert "Zq81" not in json.dumps(payload) + "".join(audit)


@pytest.mark.parametrize("encoding,typed,expected", BAD_KEYS)
def test_a_key_that_does_not_decode_is_refused_on_update_and_nothing_is_written(
        encoding, typed, expected):
    g = Gateway()
    create(g, **HMAC)
    before = dict(g.accounts["signed"])
    del g.calls[:]
    status, payload = update(g, authentication="hmac", hmac_key_encoding=encoding, hmac_key=typed)
    assert status == 400 and message(payload).startswith(expected), message(payload)
    assert g.accounts["signed"] == before and g.secrets == {("signed", "hmac_key"): KEY}
    assert writes(g) == []
    # The key typed now is the one judged: the stored one is not read.
    assert "read_secret" not in g.calls


def test_a_key_given_in_the_same_save_is_judged_instead_of_the_stored_one():
    g = Gateway()
    create(g, **HMAC)  # the stored key is no base64
    status, payload = update(g, authentication="hmac", hmac_key_encoding="base64", hmac_key=B64_KEY)
    assert status == 200, message(payload)
    assert g.secrets[("signed", "hmac_key")] == B64_KEY and "read_secret" not in g.calls


@pytest.mark.parametrize("encoding", ["base64", "hex"])
def test_changing_the_encoding_without_a_key_is_allowed_when_the_stored_key_fits(encoding):
    g = Gateway()
    create(g, **dict(HMAC, hmac_key=ENCODED[encoding]))  # saved as text
    audit = []
    status, payload = call(g, "POST", "signed", {"action": "update", "authentication": "hmac",
                                                 "hmac_key_encoding": encoding}, log=audit.append)
    assert status == 200, message(payload)
    assert g.accounts["signed"]["hmac_key_encoding"] == encoding
    assert g.secrets == {("signed", "hmac_key"): ENCODED[encoding]}
    assert g.calls.count("read_secret") == 1
    assert ENCODED[encoding] not in json.dumps(payload) + "".join(audit)


@pytest.mark.parametrize("encoding", ["base64", "hex"])
def test_changing_the_encoding_is_refused_when_the_stored_key_does_not_fit(encoding):
    g = Gateway()
    create(g, **HMAC)
    before = dict(g.accounts["signed"])
    del g.calls[:]
    audit = []
    status, payload = call(g, "POST", "signed", {"action": "update", "authentication": "hmac",
                                                 "hmac_key_encoding": encoding}, log=audit.append)
    assert status == 400
    assert message(payload).startswith("hmac_key: the stored key is not valid %s, " % encoding)
    assert g.accounts["signed"] == before and writes(g) == []
    assert KEY not in json.dumps(payload) + "".join(audit)


def test_a_blank_stored_key_is_refused_as_the_stored_one():
    g = Gateway()
    create(g, **HMAC)
    g.secrets[("signed", "hmac_key")] = "   "
    status, payload = update(g, authentication="hmac", hmac_key_encoding="hex")
    assert status == 400
    assert message(payload) == ("hmac_key: the stored key is blank; type the key in hex, as "
                                "hmac_key_encoding says it is")


def test_a_stored_key_deleted_meanwhile_is_reported_as_required():
    g = Gateway()
    create(g, **HMAC)
    g.read_secret = lambda account, field: None
    status, payload = update(g, authentication="hmac", hmac_key_encoding="hex")
    assert status == 400
    assert message(payload) == "hmac_key is required for hmac: set it with the hmac_key field."
    assert g.accounts["signed"]["hmac_key_encoding"] == "text"


@pytest.mark.parametrize("failure,status", [(403, 403), (500, 503), (0, 503)])
def test_a_store_that_cannot_give_the_stored_key_changes_nothing(failure, status):
    g = Gateway()
    create(g, **HMAC)
    before = dict(g.accounts["signed"])
    del g.calls[:]
    g.fail_on = {"read_secret": failure}
    got, payload = update(g, authentication="hmac", hmac_key_encoding="base64")
    assert got == status, message(payload)
    assert g.accounts["signed"] == before and writes(g) == []


@pytest.mark.parametrize("body", [{}, {"hmac_key_encoding": "text"}])
def test_a_save_with_a_text_key_never_reads_it(body):
    g = Gateway()
    create(g, **HMAC)
    status, _ = update(g, authentication="hmac", **body)
    assert status == 200 and "read_secret" not in g.calls


def test_a_save_without_the_setting_goes_back_to_text():
    g = Gateway()
    create(g, **dict(HMAC, hmac_key_encoding="base64", hmac_key=B64_KEY))
    status, payload = update(g, authentication="hmac")
    assert status == 200 and payload["account"]["hmac_key_encoding"] == "text"


def test_changing_to_hmac_judges_the_new_key_and_reads_none():
    g = Gateway()
    create(g, name="signed", authentication="basic", username="u", password="pw-123456")
    status, payload = update(g, authentication="hmac", hmac_key_encoding="hex")
    assert status == 400 and "hmac_key is required for hmac" in message(payload)
    assert "read_secret" not in g.calls


def test_changing_away_from_hmac_clears_the_key_encoding():
    g = Gateway()
    create(g, **dict(HMAC, hmac_key_encoding="base64", hmac_key=B64_KEY))
    status, _ = update(g, authentication="none")
    assert status == 200 and not g.accounts["signed"].get("hmac_key_encoding")


def test_an_unknown_key_encoding_is_refused_naming_it():
    g = Gateway()
    status, payload = create(g, **dict(HMAC, hmac_key_encoding="base64url"))
    assert status == 400
    assert message(payload) == "hmac_key_encoding: must be one of text, base64, hex"
    assert g.accounts == {} and g.secrets == {}
