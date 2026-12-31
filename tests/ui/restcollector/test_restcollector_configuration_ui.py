"""UI tests for restcollector's Configuration page (Accounts and Logging tabs), in a real browser.

The node harness tests prove the form's logic and wording against made-up answers; these prove
what only a browser against a real splunkd shows: an account made on the page lands in splunkd
(its secret in the secret store, never in the page), editing with a blank password keeps the
stored one, an account that collectors use cannot be deleted, the tabs work from the keyboard,
and a user without the admin role gets a read-only page.

The log level is a setting that ships with the app and that the sandbox cannot put back, so no
test here saves one for real: the save is answered in the browser (``page.route``) and the test
checks that splunkd's value did not change.

Accounts are ``splktest_*`` names, removed afterwards through the endpoint (see ``accounts``).
"""

import json
import os

import pytest
from playwright.sync_api import expect

from splk import ui as splk_ui
from splk import ux
from splk.sandbox import new_name, write_user_prefs

import restcollector_sa_testkeys as sa_keys
from restcollector_ui_helpers import APP, error_answer

VIEW = "configuration"
ROOT = "#restcollector-configuration"
# The accounts panel after its data arrived: a table, the empty message or the refusal.
READY = ", ".join("%s #rc-panel-accounts %s" % (ROOT, part) for part in ("table", ".rc-empty", ".rc-forbidden"))
SETTINGS = "**/services/restcollector/settings*"
PASSWORD = "Pw-ui-4417-xQ"
READ_ONLY = ("You can see this page but not change it: only the admin and sc_admin roles, or a role with the admin_all_objects capability, can add, change or delete "
             "accounts and change the log level.")


def _row(page, name):
    return page.locator('%s tr[data-name="%s"]' % (ROOT, name))


def _accept_next_dialog(page, seen=None):
    def handle(dialog):
        if seen is not None:
            seen.append(dialog.message)
        dialog.accept()
    page.once("dialog", handle)


# ------------------------------------------------------------------ tabs

def test_the_tabs_work_from_the_keyboard_and_keep_the_address(open_view, shot):
    page = open_view(APP, VIEW, ready=READY)
    accounts, logging = page.locator("#rc-tab-accounts"), page.locator("#rc-tab-logging")
    expect(accounts).to_have_attribute("aria-selected", "true")
    expect(accounts).to_have_attribute("tabindex", "0")
    expect(logging).to_have_attribute("tabindex", "-1")
    accounts.focus()
    page.keyboard.press("ArrowRight")
    expect(logging).to_have_attribute("aria-selected", "true")
    expect(logging).to_be_focused()
    expect(page.locator("#rc-panel-logging")).to_be_visible()
    expect(page.locator("#rc-panel-accounts")).to_be_hidden()
    assert page.url.endswith("#logging"), page.url
    shot(page, "configuration-logging")
    page.keyboard.press("ArrowLeft")
    expect(accounts).to_have_attribute("aria-selected", "true")
    page.keyboard.press("End")
    expect(logging).to_have_attribute("aria-selected", "true")
    page.keyboard.press("Home")
    expect(accounts).to_have_attribute("aria-selected", "true")
    assert page.url.endswith("#accounts"), page.url


def test_a_link_to_the_logging_tab_opens_it(open_view, page):
    first = open_view(APP, VIEW, ready=READY)
    address = first.url.split("#")[0]
    page.goto("about:blank")
    page.goto(address + "#logging")
    # A whole page load gets the time open_view gives one (30 s): expect's own 5 s is too short on a busy host.
    # The level's box is visible only on the Logging tab, so a link that opens another tab still fails here.
    page.wait_for_selector("#rc-loglevel")
    expect(page.locator("#rc-tab-logging")).to_have_attribute("aria-selected", "true")
    expect(page.locator("#rc-loglevel")).to_be_visible()


# ------------------------------------------------------------------ accounts

def test_an_account_is_created_edited_and_deleted_on_the_page(open_view, accounts, shot, page_log):
    name = new_name("acct")
    accounts.track(name)
    page = open_view(APP, VIEW, ready=READY)

    # Create: only the chosen type's settings are shown, and a bad value is flagged as it is typed.
    page.locator(ROOT + " .rc-add").click()
    page.locator("#rc-f-name").fill(name)
    page.locator("#rc-f-authentication").select_option("login")
    expect(page.locator("#rc-f-login_url")).to_be_visible()
    page.locator("#rc-f-login_url").fill("http://plain.example.com/login")
    expect(page.locator("#rc-f-login_url-error")).to_contain_text("https")
    expect(page.locator("#rc-f-login_url")).to_have_attribute("aria-invalid", "true")
    shot(page, "configuration-account-form-login")
    page.locator("#rc-f-authentication").select_option("basic")
    expect(page.locator("#rc-f-login_url")).to_have_count(0)
    expect(page.locator("#rc-f-username")).to_be_visible()
    expect(page.locator("#rc-f-password")).to_have_attribute("type", "password")
    expect(page.locator("#rc-f-password")).to_have_attribute("autocomplete", "new-password")
    page.locator("#rc-f-username").fill("splktest-user")
    page.locator("#rc-f-password").fill(PASSWORD)
    page.locator(ROOT + " .rc-save").click()
    expect(page.locator(ROOT + " .rc-status")).to_have_text('Created the account "%s".' % name)
    row = _row(page, name)
    expect(row.locator(".rc-auth")).to_have_text("Basic")
    expect(row.locator(".rc-secrets-cell")).to_have_text("Password: set")
    assert PASSWORD not in page.content()
    stored = accounts.stanza(name)
    assert stored is not None and stored["authentication"] == "basic" and stored["username"] == "splktest-user"
    assert accounts.secret_names(name) == ["password"]
    shot(page, "configuration-accounts-list")

    # Edit: a blank password keeps the stored one.
    row.locator(".rc-edit").click()
    expect(page.locator("#rc-f-username")).to_have_value("splktest-user")
    expect(page.locator("#rc-f-password")).to_have_value("")
    expect(page.locator(ROOT + " .rc-secret-line")).to_have_text("Set")
    page.locator("#rc-f-username").fill("splktest-user-2")
    page.locator(ROOT + " .rc-save").click()
    expect(page.locator(ROOT + " .rc-status")).to_have_text('Saved the account "%s".' % name)
    assert accounts.stanza(name)["username"] == "splktest-user-2"
    assert accounts.secret_names(name) == ["password"]
    assert PASSWORD not in page.content()

    # Delete.
    seen = []
    _accept_next_dialog(page, seen)
    _row(page, name).locator(".rc-delete").click()
    expect(_row(page, name)).to_have_count(0)
    expect(page.locator(ROOT + " .rc-status")).to_have_text('Deleted the account "%s".' % name)
    assert len(seen) == 1 and name in seen[0]
    assert accounts.stanza(name) is None
    assert accounts.secret_names(name) == []
    assert page_log(page).page_errors == []


def test_a_named_secret_is_listed_by_name_and_can_be_replaced_or_deleted(open_view, accounts):
    name = accounts.create(authentication="none", secrets={"apikey": "key-ui-5512-zT"})
    page = open_view(APP, VIEW, ready=READY)
    row = _row(page, name)
    expect(row.locator(".rc-secrets-cell")).to_have_text("apikey: set")
    assert "key-ui-5512-zT" not in page.content()
    row.locator(".rc-edit").click()
    item = page.locator('%s .rc-named-item[data-secret="apikey"]' % ROOT)
    expect(item).to_have_count(1)
    item.locator(".rc-secret-remove").click()
    expect(item).to_contain_text("Will be deleted when you save")
    page.locator(ROOT + " .rc-save").click()
    expect(page.locator(ROOT + " .rc-status")).to_have_text('Saved the account "%s".' % name)
    assert accounts.secret_names(name) == []


def test_cancel_and_escape_ask_before_discarding_what_was_typed(open_view, accounts):
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").click()
    expect(page.locator("#rc-f-name")).to_be_focused()
    # Nothing typed: Escape closes it without asking.
    page.keyboard.press("Escape")
    expect(page.locator(ROOT + " .rc-form")).to_have_count(0)
    expect(page.locator(ROOT + " .rc-add")).to_be_focused()
    # Typed: it asks, and a refusal keeps the form and the text.
    page.locator(ROOT + " .rc-add").click()
    page.locator("#rc-f-name").fill("half-done")
    asked = []
    page.once("dialog", lambda dialog: (asked.append(dialog.message), dialog.dismiss()))
    page.locator(ROOT + " .rc-cancel").click()
    expect(page.locator("#rc-f-name")).to_have_value("half-done")
    assert len(asked) == 1
    _accept_next_dialog(page)
    page.locator(ROOT + " .rc-cancel").click()
    expect(page.locator(ROOT + " .rc-form")).to_have_count(0)


def test_an_account_a_collector_uses_cannot_be_deleted_and_the_refusal_names_it(
        open_view, accounts, collector, shot):
    name = accounts.create(authentication="none")
    made = collector(account=name)
    page = open_view(APP, VIEW, ready=READY)
    _accept_next_dialog(page)
    _row(page, name).locator(".rc-delete").click()
    alert = page.locator(ROOT + " .rc-alert-text")
    expect(alert).to_contain_text(made.stanza)
    expect(alert).to_contain_text("is used by")
    shot(page, "configuration-account-in-use")
    expect(_row(page, name)).to_have_count(1)
    assert accounts.stanza(name) is not None


def test_the_servers_refusal_is_shown_in_the_form_and_the_typing_is_kept(open_view, accounts):
    name = new_name("acct")
    accounts.track(name)
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").click()
    page.locator("#rc-f-name").fill(name)
    page.locator("#rc-f-authentication").select_option("basic")
    page.locator("#rc-f-username").fill("bad:colon")
    page.locator("#rc-f-password").fill(PASSWORD)
    page.locator(ROOT + " .rc-save").click()
    expect(page.locator(ROOT + " .rc-form-error")).not_to_have_text("")
    expect(page.locator("#rc-f-username-error")).not_to_have_text("")
    expect(page.locator(ROOT + " .rc-save")).to_be_enabled()
    expect(page.locator("#rc-f-password")).to_have_value(PASSWORD)
    assert accounts.stanza(name) is None


def test_the_username_help_talks_about_the_colon_on_the_basic_form_only(open_view):
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").click()
    page.locator("#rc-f-authentication").select_option("basic")
    expect(page.locator("#rc-f-username-help")).to_have_text(
        "Required. The user name sent with the password. It must not hold a colon.")
    page.locator("#rc-f-authentication").select_option("login")
    expect(page.locator("#rc-f-username-help")).to_have_text("Required. The user name sent with the password.")


# ----------------------------------------------- Google service account

GOOGLE_SCOPE = "https://www.googleapis.com/auth/admin.directory.user.readonly"
KEY_RUNS = None


def _key_runs():
    pem = sa_keys.pem(2048)
    body = "".join(pem.splitlines()[1:-1])
    return [body[i:i + 16] for i in range(0, len(body) - 16, 40)]


def _fill_google(page, name):
    page.locator(ROOT + " .rc-add").click()
    page.locator("#rc-f-name").fill(name)
    page.locator("#rc-f-authentication").select_option("google_service_account")
    page.locator("#rc-f-scopes").fill(GOOGLE_SCOPE)


def test_a_google_account_is_made_by_pasting_the_key_and_the_key_is_never_shown(
        open_view, accounts, shot, page_log):
    name = new_name("acct")
    accounts.track(name)
    page = open_view(APP, VIEW, ready=READY)
    _fill_google(page, name)
    key = page.locator("#rc-f-service_account_key")
    expect(key).to_have_attribute("type", "password")
    expect(page.locator(ROOT + ' [data-fid="key-file"]')).to_have_text("Choose key file")
    shot(page, "configuration-account-form-google")
    # A key of the wrong kind is refused beside the field, before anything is sent.
    key.fill(json.dumps({"type": "authorized_user"}))
    page.locator(ROOT + " .rc-save").click()
    expect(page.locator("#rc-f-service_account_key-error")).to_contain_text("is not a service account key file")
    assert accounts.stanza(name) is None
    key.fill(sa_keys.key_file_json(2048))
    page.locator(ROOT + " .rc-save").click()
    expect(page.locator(ROOT + " .rc-status")).to_have_text('Created the account "%s".' % name)
    row = _row(page, name)
    expect(row.locator(".rc-auth")).to_have_text("Google service account")
    expect(row.locator(".rc-secrets-cell .rc-secret")).to_have_text("Service account key (JSON): set")
    expect(row.locator(".rc-key-email")).to_have_text(sa_keys.EMAIL)
    expect(row.locator(".rc-key-id")).to_have_text("Key ID: " + sa_keys.key_file(2048)["private_key_id"])
    stored = accounts.stanza(name)
    assert stored["authentication"] == "google_service_account" and stored["scopes"] == GOOGLE_SCOPE
    assert accounts.secret_names(name) == ["service_account_key"]
    content = page.content()
    for run in _key_runs():
        assert run not in content
    # Editing: the key shows as set, never its value, and a blank field keeps it.
    row.locator(".rc-edit").click()
    expect(page.locator("#rc-f-service_account_key")).to_have_value("")
    expect(page.locator(ROOT + " .rc-secret-line")).to_have_text("Set")
    stored_key = page.locator(ROOT + ' [data-field="service_account_key"] .rc-key-identity')
    expect(stored_key.locator(".rc-key-email")).to_have_text("Stored key: " + sa_keys.EMAIL)
    expect(stored_key.locator(".rc-key-id")).to_have_text("Key ID: " + sa_keys.key_file(2048)["private_key_id"])
    page.locator("#rc-f-subject").fill("boss@example.com")
    page.locator(ROOT + " .rc-save").click()
    expect(page.locator(ROOT + " .rc-status")).to_have_text('Saved the account "%s".' % name)
    assert accounts.stanza(name)["subject"] == "boss@example.com"
    assert accounts.secret_names(name) == ["service_account_key"]
    for run in _key_runs():
        assert run not in page.content()
    assert page_log(page).page_errors == []


def test_a_google_account_is_made_with_the_choose_key_file_button(open_view, accounts, tmp_path):
    name = new_name("acct")
    accounts.track(name)
    path = os.path.join(str(tmp_path), "key.json")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(sa_keys.key_file_json(2048))
    page = open_view(APP, VIEW, ready=READY)
    _fill_google(page, name)
    page.locator(ROOT + ' [data-fid="key-file-input"]').set_input_files(path)
    expect(page.locator("#rc-f-service_account_key-file")).to_have_text("Key file chosen: key.json")
    page.locator(ROOT + " .rc-save").click()
    expect(page.locator(ROOT + " .rc-status")).to_have_text('Created the account "%s".' % name)
    assert accounts.secret_names(name) == ["service_account_key"]
    for run in _key_runs():
        assert run not in page.content()


def test_a_key_file_over_64_kib_is_refused_without_being_read(open_view, accounts, tmp_path):
    name = new_name("acct")
    accounts.track(name)
    path = os.path.join(str(tmp_path), "big.json")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(" " * (64 * 1024 + 1))
    page = open_view(APP, VIEW, ready=READY)
    _fill_google(page, name)
    page.locator(ROOT + ' [data-fid="key-file-input"]').set_input_files(path)
    expect(page.locator("#rc-f-service_account_key-file")).to_contain_text("is over 64 KiB")
    page.locator(ROOT + " .rc-save").click()
    expect(page.locator("#rc-f-service_account_key-error")).to_have_text("Service account key (JSON) is required.")
    assert accounts.stanza(name) is None


def test_the_servers_refusal_of_a_key_is_shown_beside_the_key_field(open_view, accounts):
    name = new_name("acct")
    accounts.track(name)
    page = open_view(APP, VIEW, ready=READY)
    _fill_google(page, name)
    # Passes the page's own checks; only the endpoint refuses it (a token_uri on another host).
    page.locator("#rc-f-service_account_key").fill(
        sa_keys.key_file_json(2048, token_uri="https://example.invalid/token"))
    page.locator(ROOT + " .rc-save").click()
    expect(page.locator("#rc-f-service_account_key-error")).to_contain_text("other hosts are refused")
    expect(page.locator(ROOT + " .rc-save")).to_be_enabled()
    assert accounts.stanza(name) is None
    for run in _key_runs():
        assert run not in page.locator(ROOT + " .rc-form-error").inner_text()


# ------------------------------------------------------------------ logging

def _level(client):
    return client.request("GET", "/services/restcollector/settings")["logging"]["loglevel"]


# ----------------------------------------------------------- OAuth

CLIENT_SECRET = "ui-client-secret-7391"


def test_an_oauth_account_is_made_with_the_rotation_box_and_no_secret_is_shown(
        open_view, accounts, shot, page_log):
    name = new_name("acct")
    accounts.track(name)
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").click()
    page.locator("#rc-f-name").fill(name)
    page.locator("#rc-f-authentication").select_option("oauth")
    expect(page.locator('label[for="rc-f-login_url"]')).to_contain_text("Token URL")
    box = page.locator("#rc-f-rotate_refresh_token")
    expect(box).to_have_attribute("type", "checkbox")
    expect(box).not_to_be_checked()
    expect(page.locator("#rc-f-client_secret")).to_have_attribute("type", "password")
    shot(page, "configuration-account-form-oauth")
    # The token URL and the client secret are required: nothing is sent without them.
    page.locator(ROOT + " .rc-save").click()
    expect(page.locator("#rc-f-login_url-error")).to_have_text("Token URL is required.")
    expect(page.locator("#rc-f-client_secret-error")).to_have_text("Client secret is required.")
    assert accounts.stanza(name) is None
    page.locator("#rc-f-login_url").fill("https://idp.example.test/oauth/token")
    page.locator("#rc-f-client_secret").fill(CLIENT_SECRET)
    box.check()
    page.locator(ROOT + " .rc-save").click()
    expect(page.locator(ROOT + " .rc-status")).to_have_text('Created the account "%s".' % name)
    row = _row(page, name)
    expect(row.locator(".rc-auth")).to_have_text("OAuth")
    expect(row.locator(".rc-secrets-cell")).to_contain_text("Client secret: set")
    expect(row.locator(".rc-secrets-cell")).to_contain_text("Refresh token: not set")
    stored = accounts.stanza(name)
    assert stored["authentication"] == "oauth" and stored["rotate_refresh_token"] in ("true", "1")  # the conf REST shows a boolean as 1
    assert accounts.secret_names(name) == ["client_secret"]
    assert CLIENT_SECRET not in page.content()
    # Editing shows the box ticked and the secret as set, never its value.
    row.locator(".rc-edit").click()
    expect(page.locator("#rc-f-rotate_refresh_token")).to_be_checked()
    expect(page.locator("#rc-f-client_secret")).to_have_value("")
    expect(page.locator(ROOT + " .rc-secret-line").first).to_have_text("Set")
    page.locator("#rc-f-rotate_refresh_token").uncheck()
    page.locator(ROOT + " .rc-save").click()
    expect(page.locator(ROOT + " .rc-status")).to_have_text('Saved the account "%s".' % name)
    assert accounts.stanza(name)["rotate_refresh_token"] in ("false", "0")
    assert accounts.secret_names(name) == ["client_secret"]
    assert CLIENT_SECRET not in page.content()
    assert page_log(page).page_errors == []


def test_an_oauth_account_whose_token_request_reads_the_client_secret_is_refused_at_that_field(
        open_view, accounts, shot, page_log):
    name = new_name("acct")
    accounts.track(name)
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").click()
    page.locator("#rc-f-name").fill(name)
    page.locator("#rc-f-authentication").select_option("oauth")
    page.locator("#rc-f-login_url").fill("https://idp.example.test/oauth/token")
    page.locator("#rc-f-client_secret").fill(CLIENT_SECRET)
    params = page.locator("#rc-f-auth_request_params")
    typed = '[{"name": "audience", "value": "${secret:client_secret}"}]'
    params.fill(typed)
    page.locator(ROOT + " .rc-save").click()
    refused = ("auth_request_params: the secret client_secret of an OAuth account is sent with the "
               "token request only; it cannot be used in a template")
    expect(page.locator("#rc-f-auth_request_params-error")).to_contain_text(refused)
    expect(page.locator(ROOT + " .rc-form-error")).to_contain_text(refused)
    expect(params).to_have_value(typed)
    expect(params).to_have_attribute("aria-invalid", "true")
    expect(page.locator("#rc-f-client_secret")).to_have_value(CLIENT_SECRET)
    shot(page, "configuration-account-form-oauth-secret-in-template-refused")
    assert accounts.stanza(name) is None
    assert accounts.secret_names(name) == []
    assert page_log(page).page_errors == []


def test_an_oauth_account_that_uses_http_basic_is_made_and_moved_back_to_form_fields(
        open_view, accounts, shot, page_log):
    name = new_name("acct")
    accounts.track(name)
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").click()
    page.locator("#rc-f-name").fill(name)
    page.locator("#rc-f-authentication").select_option("oauth")
    choice = page.locator("#rc-f-client_authentication")
    expect(choice).to_have_value("post")
    expect(page.locator("#rc-f-client_id")).to_be_hidden()
    expect(page.locator("#rc-f-client_secret_param")).to_be_visible()
    choice.select_option("basic")
    expect(page.locator("#rc-f-client_id")).to_be_visible()
    expect(page.locator("#rc-f-client_secret_param")).to_be_hidden()
    expect(page.locator('label[for="rc-f-client_id"]')).to_have_text("Client ID (required)")
    page.locator("#rc-f-login_url").fill("https://idp.example.test/oauth/token")
    page.locator("#rc-f-client_secret").fill(CLIENT_SECRET)
    page.locator(ROOT + " .rc-save").click()
    expect(page.locator("#rc-f-client_id-error")).to_have_text("Client ID is required.")
    assert accounts.stanza(name) is None
    page.locator("#rc-f-client_id").fill("splktest-client")
    # The id typed where it went before: the server refuses it, beside the field.
    params = page.locator("#rc-f-auth_request_params")
    params.fill('[{"name": "client_id", "value": "splktest-client"}]')
    page.locator(ROOT + " .rc-save").click()
    refusal = page.locator("#rc-f-auth_request_params-error")
    expect(refusal).to_contain_text("client_id is sent in the Authorization header")
    shot(page, "configuration-account-form-oauth-basic-refused")
    # With form fields the parameter is fine, and what was said of it goes.
    choice.select_option("post")
    expect(refusal).to_have_text("")
    expect(page.locator(ROOT + " .rc-form-error")).to_have_text("")
    choice.select_option("basic")
    params.fill("")
    page.locator(ROOT + " .rc-save").click()
    expect(page.locator(ROOT + " .rc-status")).to_have_text('Created the account "%s".' % name)
    stored = accounts.stanza(name)
    assert stored["client_authentication"] == "basic" and stored["client_id"] == "splktest-client"
    assert accounts.secret_names(name) == ["client_secret"]
    assert CLIENT_SECRET not in page.content()
    _row(page, name).locator(".rc-edit").click()
    expect(choice).to_have_value("basic")
    expect(page.locator("#rc-f-client_id")).to_have_value("splktest-client")
    expect(page.locator("#rc-f-client_secret")).to_have_value("")
    choice.select_option("post")
    page.locator(ROOT + " .rc-save").click()
    expect(page.locator(ROOT + " .rc-status")).to_have_text('Saved the account "%s".' % name)
    stored = accounts.stanza(name)
    assert stored["client_authentication"] == "post" and not stored.get("client_id")
    assert accounts.secret_names(name) == ["client_secret"]
    assert CLIENT_SECRET not in page.content()
    assert page_log(page).page_errors == []


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_a_stored_refresh_token_is_deleted_from_the_keyboard_when_the_account_is_saved(
        sandbox, web, accounts, shot, theme):
    name = new_name("acct")
    accounts.create(name, authentication="oauth", login_url="https://idp.example.test/oauth/token",
                    client_secret=CLIENT_SECRET, refresh_token="ui-refresh-token-5521")
    page = _page_in_theme(sandbox, web, theme)
    row = _row(page, name)
    row.locator(".rc-edit").click()
    field = page.locator(ROOT + ' [data-field="refresh_token"]')
    badge, box = field.locator(".rc-secret"), page.locator("#rc-f-refresh_token")
    toggle = field.locator(".rc-secret-remove")
    expect(badge).to_have_text("Set")
    expect(toggle).to_have_text("Delete")
    expect(page.locator(ROOT + " .rc-secret-remove:visible")).to_have_count(1)
    shot(page, "configuration-account-form-refresh-token-stored-%s" % theme)
    box.fill("typed-then-dropped")
    box.press("Tab")
    expect(toggle).to_be_focused()
    expect(toggle).to_have_accessible_name("Delete the secret Refresh token")
    page.keyboard.press("Enter")
    expect(badge).to_have_text("Will be deleted when you save")
    expect(box).to_be_disabled()
    expect(box).to_have_value("")
    expect(toggle).to_have_text("Keep")
    expect(toggle).to_have_accessible_name("Keep the secret Refresh token")
    expect(toggle).to_be_focused()
    shot(page, "configuration-account-form-refresh-token-delete-%s" % theme)
    ux.assert_accessible(page, APP, VIEW, "account-form-refresh-token-delete-%s" % theme)
    # Nothing is sent until Save.
    assert accounts.secret_names(name) == ["client_secret", "refresh_token"]
    page.keyboard.press("Space")
    expect(badge).to_have_text("Set")
    expect(box).to_be_enabled()
    page.keyboard.press("Space")
    expect(badge).to_have_text("Will be deleted when you save")
    page.locator(ROOT + " .rc-save").click()
    expect(page.locator(ROOT + " .rc-status")).to_have_text('Saved the account "%s".' % name)
    expect(row.locator(".rc-secrets-cell")).to_contain_text("Refresh token: not set")
    expect(row.locator(".rc-secrets-cell")).to_contain_text("Client secret: set")
    assert accounts.secret_names(name) == ["client_secret"]
    # Editing again: nothing is stored, so there is nothing to delete.
    row.locator(".rc-edit").click()
    expect(badge).to_have_text("Not set")
    expect(toggle).to_be_hidden()


def test_the_rotation_box_is_reached_with_tab_and_toggled_with_space(open_view, accounts):
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").click()
    page.locator("#rc-f-authentication").select_option("oauth")
    box = page.locator("#rc-f-rotate_refresh_token")
    box.focus()
    page.keyboard.press("Space")
    expect(box).to_be_checked()
    page.keyboard.press("Space")
    expect(box).not_to_be_checked()


def test_saving_the_log_level_posts_the_choice_and_says_when_it_applies(open_view, sandbox, shot):
    before = _level(sandbox.client)
    wanted = "WARNING" if before != "WARNING" else "ERROR"
    sent = []

    def answer(route):
        if route.request.method == "POST":
            sent.append(route.request.post_data)
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"logging": {"loglevel": wanted}, "can_edit": True}))
        else:
            route.continue_()

    page = open_view(APP, VIEW, ready=READY)
    page.route(SETTINGS, answer)
    page.locator("#rc-tab-logging").click()
    select = page.locator("#rc-loglevel")
    expect(select).to_have_value(before)
    expect(page.locator(ROOT + " .rc-save-level")).to_be_disabled()
    select.select_option(wanted)
    expect(page.locator(ROOT + " .rc-save-level")).to_be_enabled()
    page.locator(ROOT + " .rc-save-level").click()
    expect(page.locator(ROOT + " .rc-status")).to_have_text(
        "Saved. Runs that start from now use %s." % wanted.capitalize())
    shot(page, "configuration-logging-saved")
    assert [json.loads(body) for body in sent] == [{"loglevel": wanted}]
    # The answer was given in the browser: the shipped setting is as it was.
    assert _level(sandbox.client) == before


def test_a_refused_log_level_save_is_an_alert_and_keeps_the_choice(open_view, sandbox):
    before = _level(sandbox.client)
    wanted = "DEBUG" if before != "DEBUG" else "ERROR"
    refusal = error_answer(400, "loglevel must be one of DEBUG, INFO, WARNING, ERROR.")
    page = open_view(APP, VIEW, ready=READY)
    page.route(SETTINGS, lambda route: route.fulfill(**refusal) if route.request.method == "POST"
               else route.continue_())
    page.locator("#rc-tab-logging").click()
    page.locator("#rc-loglevel").select_option(wanted)
    page.locator(ROOT + " .rc-save-level").click()
    expect(page.locator(ROOT + " .rc-alert-text")).to_have_text("loglevel must be one of DEBUG, INFO, WARNING, ERROR.")
    expect(page.locator("#rc-loglevel")).to_have_value(wanted)
    expect(page.locator(ROOT + " .rc-save-level")).to_be_enabled()
    assert _level(sandbox.client) == before


# ------------------------------------------------------------------ states and theme

def test_a_user_who_may_not_change_the_configuration_sees_it_read_only(reader_page, web, shot):
    page = reader_page()
    try:
        web.open_view(page, APP, VIEW, ready_selector=ROOT + " .rc-note.rc-on")
    except splk_ui.UiError as exc:
        pytest.fail("Read-only session failed: %s" % exc)
    expect(page.locator(ROOT + " .rc-note")).to_have_text(READ_ONLY)
    expect(page.locator(ROOT + " .rc-forbidden")).to_have_text("Only the admin and sc_admin roles, or a role with the admin_all_objects capability, can see and change accounts.")
    expect(page.locator(ROOT + " .rc-add")).to_have_count(0)
    shot(page, "configuration-read-only-accounts")
    page.locator("#rc-tab-logging").click()
    expect(page.locator("#rc-loglevel")).to_be_disabled()
    expect(page.locator(ROOT + " .rc-save-level")).to_have_count(0)
    shot(page, "configuration-read-only-logging")


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_a_common_script_that_does_not_load_is_reported_not_left_loading(open_view, page, shot, theme):
    page.route("**/restcollector_common.js*", lambda route: route.abort())
    page = open_view(APP, VIEW, theme=theme, ready=ROOT + " .rc-alert")
    # The script that reloads the page in the saved theme is the one blocked, so ?theme= decides here.
    classes = (page.locator(ROOT).get_attribute("class") or "").split()
    assert ("rc-dark" in classes) == (theme == "dark"), classes
    shot(page, "configuration-common-script-missing-%s" % theme)
    alert = page.locator(ROOT + ' .rc-alert[role="alert"]')
    expect(alert).to_have_count(1)
    expect(alert).to_contain_text('"restcollector_common"')
    expect(page.locator(ROOT)).not_to_contain_text("Loading configuration")


def test_the_page_follows_the_users_theme_and_loads_its_data_once(open_view):
    page = open_view(APP, VIEW, ready=READY)
    stored = page.evaluate(
        """async () => {
            const get = async (url) => (await (await fetch(url, {credentials: "same-origin",
                headers: {"X-Requested-With": "XMLHttpRequest"}})).json()).entry[0].content;
            const base = "/splunkd/__raw";
            const user = (await get(base + "/services/authentication/current-context?output_mode=json")).username;
            return (await get(base + "/servicesNS/" + encodeURIComponent(user)
                              + "/user-prefs/data/user-prefs/general?output_mode=json")).theme;
        }""")
    preference = stored
    if stored == "default_system_theme":  # the page asks the browser for this one
        dark = page.evaluate("() => window.matchMedia('(prefers-color-scheme: dark)').matches")
        preference = "dark" if dark else "light"
    if preference not in ("light", "dark"):
        pytest.skip("signed-in user has no light/dark theme preference")
    other = "light" if preference == "dark" else "dark"
    fetched = []

    def on_request(request):
        if request.method == "GET" and request.url.split("?")[0].endswith("/services/restcollector/accounts"):
            fetched.append(request.frame.url)

    page.on("request", on_request)
    try:
        page = open_view(APP, VIEW, theme=other, ready=READY)
        page.wait_for_timeout(1000)
    finally:
        page.remove_listener("request", on_request)
    assert "theme=%s" % preference in page.url
    assert len(fetched) == 1, "the accounts were fetched %d times: %r" % (len(fetched), fetched)
    classes = (page.locator(ROOT).get_attribute("class") or "").split()
    assert ("rc-dark" in classes) == (preference == "dark"), classes


def _placeholders(page, root):
    """[[colour, opacity]] of every placeholder under ``root``, as the browser draws it."""
    return page.locator(root + " [placeholder]").evaluate_all(
        "els => els.map(e => { const s = getComputedStyle(e, '::placeholder'); return [s.color, s.opacity]; })")


def _colour(locator):
    return locator.evaluate("e => getComputedStyle(e).color")


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_a_placeholder_is_drawn_fainter_than_typed_text(sandbox, web, shot, theme):
    """A blank field shows its default as a placeholder: it takes the muted colour of the help text on
    both pages, not the typed text's. The pages follow the saved theme, so a throwaway admin holds each."""
    name, password = sandbox.create_user(roles=["admin"], label="rcui_placeholder")
    write_user_prefs(sandbox.client, name, {"theme": theme})
    try:
        page = web.new_user_page(name, password)
        web.open_view(page, APP, VIEW, ready_selector=READY, settle_ms=1000)
    except splk_ui.UiError as exc:
        pytest.fail("Session as the throwaway admin failed: %s" % exc)
    classes = (page.locator(ROOT).get_attribute("class") or "").split()
    assert ("rc-dark" in classes) == (theme == "dark"), classes
    page.locator(ROOT + " .rc-add").click()
    page.locator("#rc-f-authentication").select_option("token")
    page.locator("#rc-f-name").fill("orders_api")
    header = page.locator("#rc-f-auth_header")
    expect(header).to_have_attribute("placeholder", "Authorization")
    shot(page, "configuration-account-form-placeholders-%s" % theme)
    muted = _colour(page.locator(ROOT + " .rc-help").first)
    assert muted != _colour(page.locator("#rc-f-name"))
    drawn = _placeholders(page, ROOT)
    assert len(drawn) >= 2 and all(one == [muted, "1"] for one in drawn), (muted, drawn)

    # The Inputs page: the filter box, then the collector form's defaults.
    inputs = "#restcollector-inputs"
    web.open_view(page, APP, "inputs", ready_selector="%s table, %s .rc-empty" % (inputs, inputs),
                  settle_ms=1000)
    muted = _colour(page.locator(inputs + " .rc-intro"))
    drawn = _placeholders(page, inputs)
    assert drawn and all(one == [muted, "1"] for one in drawn), (muted, drawn)
    page.locator(inputs + " .rc-add").click()
    expect(page.locator("#rc-f-collect_url")).to_be_visible()
    page.locator("#rc-f-collect_url").fill("https://api.example.com/v1/orders")
    shot(page, "inputs-collector-form-placeholders-%s" % theme)
    drawn = _placeholders(page, inputs)
    assert len(drawn) >= 3 and all(one == [muted, "1"] for one in drawn), (muted, drawn)


# ------------------------------------------------------------------- HMAC

HMAC_KEY = "ui-hmac-key-5527-Qz"


def test_an_hmac_account_is_made_with_selects_chosen_from_the_keyboard_and_the_key_is_never_shown(
        open_view, accounts, shot, page_log):
    name = new_name("acct")
    accounts.track(name)
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").click()
    page.locator("#rc-f-name").fill(name)
    page.locator("#rc-f-authentication").select_option("hmac")
    algorithm = page.locator("#rc-f-hmac_algorithm")
    encoding = page.locator("#rc-f-hmac_encoding")
    key_encoding = page.locator("#rc-f-hmac_key_encoding")
    expect(page.locator('label[for="rc-f-hmac_algorithm"]')).to_contain_text("Algorithm")
    expect(page.locator('label[for="rc-f-hmac_encoding"]')).to_have_text("Signature encoding")
    expect(page.locator('label[for="rc-f-hmac_key_encoding"]')).to_have_text("Key encoding")
    expect(algorithm).to_have_value("sha256")
    expect(encoding).to_have_value("hex")
    expect(key_encoding).to_have_value("text")
    expect(page.locator("#rc-f-hmac_key")).to_have_attribute("type", "password")
    expect(page.locator("#rc-f-hmac_string_to_sign")).to_have_attribute("placeholder", "${method}\\n${path}\\n${query}\\n${timestamp}\\n${body_sha256}")
    shot(page, "configuration-account-form-hmac")
    # The key is required: nothing is sent without it.
    page.locator(ROOT + " .rc-save").click()
    expect(page.locator("#rc-f-hmac_key-error")).to_have_text("HMAC key is required.")
    assert accounts.stanza(name) is None
    # From the keyboard: Tab-focus the select, then the arrows choose.
    algorithm.focus()
    page.keyboard.press("ArrowDown")
    expect(algorithm).to_have_value("sha512")
    encoding.focus()
    page.keyboard.press("ArrowDown")
    expect(encoding).to_have_value("base64")
    key_encoding.focus()
    page.keyboard.press("ArrowDown")
    expect(key_encoding).to_have_value("base64")
    page.keyboard.press("ArrowDown")
    expect(key_encoding).to_have_value("hex")
    page.keyboard.press("ArrowUp")
    page.keyboard.press("ArrowUp")
    expect(key_encoding).to_have_value("text")
    page.locator("#rc-f-hmac_key").fill(HMAC_KEY)
    page.locator(ROOT + " .rc-save").click()
    expect(page.locator(ROOT + " .rc-status")).to_have_text('Created the account "%s".' % name)
    row = _row(page, name)
    expect(row.locator(".rc-auth")).to_have_text("HMAC signature")
    expect(row.locator(".rc-secrets-cell")).to_contain_text("HMAC key: set")
    stored = accounts.stanza(name)
    assert stored["authentication"] == "hmac"
    assert stored["hmac_algorithm"] == "sha512" and stored["hmac_encoding"] == "base64"
    assert stored["hmac_key_encoding"] == "text"
    assert accounts.secret_names(name) == ["hmac_key"]
    assert HMAC_KEY not in page.content() and HMAC_KEY not in json.dumps(stored)
    # Editing shows the stored words in the selects and the key as set, never its value.
    row.locator(".rc-edit").click()
    expect(page.locator("#rc-f-hmac_algorithm")).to_have_value("sha512")
    expect(page.locator("#rc-f-hmac_encoding")).to_have_value("base64")
    expect(page.locator("#rc-f-hmac_key")).to_have_value("")
    expect(page.locator(ROOT + " .rc-secret-line").first).to_have_text("Set")
    page.locator("#rc-f-hmac_algorithm").select_option("sha1")
    page.locator(ROOT + " .rc-save").click()
    expect(page.locator(ROOT + " .rc-status")).to_have_text('Saved the account "%s".' % name)
    assert accounts.stanza(name)["hmac_algorithm"] == "sha1"
    assert accounts.secret_names(name) == ["hmac_key"]
    assert HMAC_KEY not in page.content()
    assert page_log(page).page_errors == []


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_a_key_that_is_not_base64_is_refused_beside_it_until_another_key_encoding_is_chosen(
        accounts, shot, sandbox, web, theme):
    name = new_name("acct")
    accounts.track(name)
    page = _page_in_theme(sandbox, web, theme)
    page.locator(ROOT + " .rc-add").click()
    page.locator("#rc-f-name").fill(name)
    page.locator("#rc-f-authentication").select_option("hmac")
    page.locator("#rc-f-hmac_key_encoding").select_option("base64")
    key = page.locator("#rc-f-hmac_key")
    key.fill("abc123-_" + "Zq81")
    page.locator(ROOT + " .rc-save").click()
    refusal = ("hmac_key: is not valid base64, which hmac_key_encoding says it is: copy the key again "
               "as the API issued it (letters, digits, + and /, with = padding; - and _ are not "
               "accepted), or choose another key encoding")
    expect(page.locator("#rc-f-hmac_key-error")).to_have_text(refusal)
    expect(page.locator(ROOT + " .rc-form-error")).to_have_text(refusal)
    expect(key).to_have_attribute("aria-invalid", "true")
    expect(key).to_have_value("abc123-_Zq81")
    assert accounts.stanza(name) is None
    shot(page, "configuration-account-hmac-key-refused-%s" % theme)
    ux.assert_accessible(page, APP, VIEW, "account-hmac-key-refused-%s" % theme)
    page.locator("#rc-f-hmac_key_encoding").select_option("text")
    expect(page.locator("#rc-f-hmac_key-error")).to_have_text("")
    expect(page.locator(ROOT + " .rc-form-error")).to_have_text("")
    expect(key).to_have_attribute("aria-invalid", "false")
    page.locator(ROOT + " .rc-save").click()
    expect(page.locator(ROOT + " .rc-status")).to_have_text('Created the account "%s".' % name)
    assert accounts.stanza(name)["hmac_key_encoding"] == "text"
    assert accounts.secret_names(name) == ["hmac_key"]


def test_the_servers_refusal_of_an_hmac_setting_is_shown_beside_it_and_the_typing_is_kept(open_view, accounts):
    name = new_name("acct")
    accounts.track(name)
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").click()
    page.locator("#rc-f-name").fill(name)
    page.locator("#rc-f-authentication").select_option("hmac")
    page.locator("#rc-f-hmac_key").fill(HMAC_KEY)
    page.locator("#rc-f-hmac_string_to_sign").fill("${nope}")
    page.locator(ROOT + " .rc-save").click()
    expect(page.locator("#rc-f-hmac_string_to_sign-error")).to_contain_text("unknown placeholder")
    expect(page.locator("#rc-f-hmac_string_to_sign")).to_have_value("${nope}")
    assert accounts.stanza(name) is None


# ------------------------------------------------------------------- token

API_TOKEN = "ui-api-token-7731-Qz"


def test_a_token_account_is_made_with_where_the_token_goes_chosen_from_the_keyboard(
        open_view, accounts, shot, page_log):
    name = new_name("acct")
    accounts.track(name)
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").click()
    page.locator("#rc-f-name").fill(name)
    page.locator("#rc-f-authentication").select_option("token")
    location = page.locator("#rc-f-token_location")
    header, value = page.locator("#rc-f-auth_header"), page.locator("#rc-f-authorize_expression")
    expect(page.locator('label[for="rc-f-token_location"]')).to_contain_text("Where the token goes")
    expect(location).to_have_value("header")
    expect(header).to_have_attribute("placeholder", "Authorization")
    expect(value).to_have_attribute("placeholder", "Bearer ${token}")
    expect(page.locator("#rc-f-api_token")).to_have_attribute("type", "password")
    header.fill("X-API-Key")
    value.fill("Bearer")
    expect(page.locator("#rc-f-authorize_expression-error")).to_have_text(
        "Header value must contain ${token}, where the token goes.")
    shot(page, "configuration-account-form-token")
    # The token is required: nothing is sent without it.
    page.locator(ROOT + " .rc-save").click()
    expect(page.locator("#rc-f-api_token-error")).to_have_text("API token is required.")
    assert accounts.stanza(name) is None
    # From the keyboard: the arrows choose, focus stays, and what does not apply goes.
    location.focus()
    page.keyboard.press("ArrowDown")
    expect(location).to_have_value("body")
    expect(location).to_be_focused()
    expect(header).to_be_hidden()
    expect(value).to_be_hidden()
    expect(page.locator(ROOT + " .rc-form-error")).to_have_text("")
    shot(page, "configuration-account-form-token-body")
    page.keyboard.press("ArrowUp")
    expect(header).to_be_visible()
    expect(header).to_have_value("X-API-Key")
    value.fill("${token}")
    page.locator("#rc-f-api_token").fill("  %s  " % API_TOKEN)
    page.locator(ROOT + " .rc-save").click()
    expect(page.locator(ROOT + " .rc-status")).to_have_text('Created the account "%s".' % name)
    row = _row(page, name)
    expect(row.locator(".rc-auth")).to_have_text("Token")
    expect(row.locator(".rc-secrets-cell")).to_contain_text("API token: set")
    stored = accounts.stanza(name)
    assert stored["authentication"] == "token" and stored["token_location"] == "header"
    assert stored["auth_header"] == "X-API-Key" and stored["authorize_expression"] == "${token}"
    assert accounts.secret_names(name) == ["api_token"]
    assert API_TOKEN not in page.content() and API_TOKEN not in json.dumps(stored)
    # Editing shows the token as set and never its value; moving it to the body drops the header settings.
    row.locator(".rc-edit").click()
    expect(page.locator("#rc-f-api_token")).to_have_value("")
    expect(page.locator(ROOT + " .rc-secret-line").first).to_have_text("Set")
    page.locator("#rc-f-token_location").select_option("body")
    page.locator(ROOT + " .rc-save").click()
    expect(page.locator(ROOT + " .rc-status")).to_have_text('Saved the account "%s".' % name)
    stored = accounts.stanza(name)
    assert stored["token_location"] == "body"
    assert not stored.get("auth_header") and not stored.get("authorize_expression")
    assert accounts.secret_names(name) == ["api_token"]
    row.locator(".rc-edit").click()
    expect(page.locator("#rc-f-token_location")).to_have_value("body")
    expect(page.locator("#rc-f-auth_header")).to_be_hidden()
    assert API_TOKEN not in page.content()
    assert page_log(page).page_errors == []


def test_the_servers_refusal_of_a_pasted_token_is_shown_beside_it_and_the_typing_is_kept(open_view, accounts, shot):
    name = new_name("acct")
    accounts.track(name)
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").click()
    page.locator("#rc-f-name").fill(name)
    page.locator("#rc-f-authentication").select_option("token")
    page.locator("#rc-f-api_token").fill("t\u00f6ken-not-for-a-header")
    page.locator(ROOT + " .rc-save").click()
    error = page.locator("#rc-f-api_token-error")
    expect(error).to_contain_text("api_token: holds a character a header cannot carry")
    expect(error).not_to_contain_text("not-for-a-header")
    expect(page.locator("#rc-f-api_token")).to_have_value("t\u00f6ken-not-for-a-header")
    shot(page, "configuration-account-form-token-refused")
    assert accounts.stanza(name) is None


def _page_in_theme(sandbox, web, theme):
    """The view as a throwaway admin whose saved theme is ``theme``: the page follows the saved one."""
    user, password = sandbox.create_user(roles=["admin"], label="rcui_identity")
    write_user_prefs(sandbox.client, user, {"theme": theme})
    try:
        page = web.new_user_page(user, password)
        web.open_view(page, APP, VIEW, ready_selector=READY, settle_ms=1000)
    except splk_ui.UiError as exc:
        pytest.fail("Session as the throwaway admin failed: %s" % exc)
    classes = (page.locator(ROOT).get_attribute("class") or "").split()
    assert ("rc-dark" in classes) == (theme == "dark"), classes
    return page


LONG_EMAIL = "c" * 64 + "@" + "-".join(["project"] * 24)[:185] + ".com"   # 254 characters


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_the_stored_keys_identity_reads_in_both_themes_and_fits_beside_a_long_name(
        sandbox, web, accounts, shot, theme):
    """The longest email beside a long account name, at a normal and a narrow width, and a key whose
    identity was never recorded. The pages follow the saved theme, so a throwaway admin holds each."""
    long_name = (new_name("acct") + "_" + "n" * 64)[:64]
    old_name = new_name("acct")
    key_id = sa_keys.key_file(2048)["private_key_id"]
    for name, key in ((long_name, sa_keys.key_file_json(2048, client_email=LONG_EMAIL)),
                      (old_name, sa_keys.key_file_json(2048))):
        accounts.create(name, authentication="google_service_account", scopes=GOOGLE_SCOPE,
                        service_account_key=key)
    # As a key saved by an earlier version of the app left the stanza.
    accounts.forget_identity(old_name)
    page = _page_in_theme(sandbox, web, theme)
    row, old = _row(page, long_name), _row(page, old_name)
    expect(row.locator(".rc-key-email")).to_have_text(LONG_EMAIL)
    expect(row.locator(".rc-key-id")).to_have_text("Key ID: " + key_id)
    expect(old.locator(".rc-key-note")).to_have_text(
        "Identity not recorded: save the key again to record it.")
    for width in (1400, 1000):
        page.set_viewport_size({"width": width, "height": 900})
        shot(page, "configuration-accounts-identity-%s-%d" % (theme, width))
        # Neither the email nor the name pushes the table out of its panel.
        assert page.locator(ROOT + " .rc-table").evaluate(
            "t => t.getBoundingClientRect().right <= t.parentNode.getBoundingClientRect().right + 1")
        assert row.locator(".rc-key-email").evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    ux.assert_accessible(page, APP, VIEW, "accounts-identity-%s" % theme)
    for name, account, words in ((long_name, row, ".rc-key-email"), (old_name, old, ".rc-key-note")):
        account.locator(".rc-edit").click()
        identity = page.locator(ROOT + ' [data-field="service_account_key"] .rc-key-identity')
        expect(identity.locator(words)).to_be_visible()
        # Read after the key field, before the help for typing a new one.
        assert identity.evaluate("e => e.previousElementSibling.id") == "rc-f-service_account_key"
        for width in (1400, 1000):
            page.set_viewport_size({"width": width, "height": 900})
            shot(page, "configuration-account-form-identity-%s-%s-%d" % (words[8:], theme, width))
        ux.assert_accessible(page, APP, VIEW, "account-form-identity-%s-%s" % (words[8:], theme))
        page.locator(ROOT + " .rc-cancel").click()


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_a_save_whose_answer_failed_after_the_key_was_stored_shows_the_key_that_is_stored(
        sandbox, web, accounts, shot, theme):
    """The endpoint stores the key and the page is told the save failed: beside the error, the form
    says what the account now holds, and what was typed is still there."""
    name = new_name("acct")
    accounts.create(name, authentication="basic", username="u", password=PASSWORD)
    page = _page_in_theme(sandbox, web, theme)

    def store_then_fail(route):
        if route.request.method != "POST":
            route.continue_()
            return
        assert route.fetch().ok
        route.fulfill(**error_answer(503, "The accounts could not be read or saved (HTTP 500)."))

    page.route("**/services/restcollector/accounts/%s?*" % name, store_then_fail)
    _row(page, name).locator(".rc-edit").click()
    page.locator("#rc-f-authentication").select_option("google_service_account")
    key = page.locator(ROOT + ' [data-field="service_account_key"]')
    expect(key.locator(".rc-secret")).to_have_text("Not set")
    expect(key.locator(".rc-required")).to_have_count(1)
    page.locator("#rc-f-scopes").fill(GOOGLE_SCOPE)
    page.locator("#rc-f-service_account_key").fill(sa_keys.key_file_json(2048))
    page.locator(ROOT + " .rc-save").click()
    expect(page.locator(ROOT + " .rc-form-error")).to_contain_text("could not be read or saved")
    expect(key.locator(".rc-key-email")).to_have_text("Stored key: " + sa_keys.EMAIL)
    expect(key.locator(".rc-key-id")).to_have_text("Key ID: " + sa_keys.key_file(2048)["private_key_id"])
    expect(key.locator(".rc-secret")).to_have_text("Set")
    expect(key.locator(".rc-required")).to_have_count(0)
    expect(page.locator("#rc-f-service_account_key")).not_to_have_value("")
    shot(page, "configuration-account-form-save-failed-%s" % theme)
