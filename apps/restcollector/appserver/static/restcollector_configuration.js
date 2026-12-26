/*
 * REST API Collector - Configuration page.
 *
 * Two tabs. Accounts: the credentials collectors choose by name (list, add, edit, delete);
 * secrets are write-only, so the page shows only whether each is set, never a value, and sends
 * one only when it is typed. Logging: the log level the collectors write at.
 *
 * Everything goes through /services/restcollector/accounts and /services/restcollector/settings
 * with the signed-in user's own permissions. The account form is built from the "schema" the
 * accounts endpoint sends (the settings of each authentication type, their help text and rules),
 * so the rules the page checks as you type are the ones the endpoint and the input check.
 * Every name and value shown is inserted with text(), val() or attr(), never as HTML.
 *
 * Plain ES5 on purpose: no build step, and it runs as shipped.
 */
require([
    'jquery',
    'splunk.util',
    'restcollector_common',
    'splunkjs/mvc/simplexml/ready!'
], function ($, splunkUtil, common) {
    'use strict';

    var el = common.el;
    var $root = $('#restcollector-configuration');

    var TABS = [['accounts', 'Accounts'], ['logging', 'Logging']];
    var LEVELS = [['DEBUG', 'Debug'], ['INFO', 'Info'], ['WARNING', 'Warning'], ['ERROR', 'Error']];
    var READ_ONLY_NOTE = 'You can see this page but not change it: only the admin and sc_admin roles, or a ' +
        'role with the admin_all_objects capability, can add, change or ' +
        'delete accounts and change the log level.';
    var FORBIDDEN_ACCOUNTS = 'Only the admin and sc_admin roles, or a role with the admin_all_objects ' +
        'capability, can see and change accounts.';
    var LOG_HELP = 'The level of the lines collectors write to restcollector.log (index _internal). Debug adds a ' +
        'line for each request; Warning and Error leave out each run\'s summary. The endpoints\' audit lines are ' +
        'always written.';
    var DISCARD = 'Discard what you typed? The account has not been saved.';
    var NOT_RECORDED_ROW = 'Identity not recorded: save the key again to record it.';
    var NOT_RECORDED_FORM = 'The service account of the stored key is not recorded. Paste or choose its key file ' +
        'again and save to record it.';
    var IDENTITY_UNKNOWN = 'Reload the page to see which key is stored.';
    var WILL_DELETE = 'Will be deleted when you save';

    var state = {
        tab: 'accounts',
        settings: { loaded: false, failed: false, canEdit: null, level: 'INFO', draft: 'INFO', saving: false },
        accounts: { loaded: false, failed: false, forbidden: false, list: [], schema: null },
        form: null,
        busy: Object.create(null),
        writes: 0   // saves and deletes sent, so a read that is older than the last one is dropped
    };

    var live;
    var $note;
    var $tabs;
    var panels = {};

    // ---------------------------------------------------------------- helpers

    function levelLabel(value) {
        var found = value;
        $.each(LEVELS, function (i, pair) { if (pair[0] === value) { found = pair[1]; } });
        return found;
    }

    function byName(a, b) {
        var x = a.name.toLowerCase();
        var y = b.name.toLowerCase();
        return x < y ? -1 : (x > y ? 1 : (a.name < b.name ? -1 : (a.name > b.name ? 1 : 0)));
    }

    function typeOf(id) {
        var found = null;
        var schema = state.accounts.schema;
        $.each((schema && schema.types) || [], function (i, type) { if (type.id === id) { found = type; } });
        return found;
    }

    function accountsEditable() {
        var accounts = state.accounts;
        var settings = state.settings;
        // The accounts endpoint refuses anyone who may not change accounts, so a list that
        // arrived is the editor's. The settings answer can only take the buttons away, and they
        // wait for it so they do not appear and then vanish.
        return accounts.loaded && !accounts.forbidden && (settings.loaded || settings.failed) &&
            settings.canEdit !== false;
    }

    function secretNamesOfTypes() {
        var names = Object.create(null);
        $.each((state.accounts.schema && state.accounts.schema.types) || [], function (i, type) {
            $.each(type.secrets || [], function (j, secret) { names[secret.name] = true; });
        });
        return names;
    }

    // ---------------------------------------------------------------- tabs

    function selectTab(id, focus) {
        state.tab = id;
        $.each(TABS, function (i, pair) {
            var on = pair[0] === id;
            var $tab = $tabs.find('[data-tab]').filter(function () { return $(this).attr('data-tab') === pair[0]; });
            $tab.attr('aria-selected', on ? 'true' : 'false').attr('tabindex', on ? '0' : '-1');
            $tab.toggleClass('rc-tab-on', on);
            if (on && focus) { $tab.focus(); }
            if (on) { panels[pair[0]].removeAttr('hidden'); } else { panels[pair[0]].attr('hidden', 'hidden'); }
        });
        // The tab is kept in the address, so a link or a reload comes back to it. replaceState
        // adds no history entry, so Back still leaves the page.
        if (window.history && window.history.replaceState) {
            window.history.replaceState(null, '', window.location.pathname + window.location.search + '#' + id);
        }
    }

    function onTabKey(event) {
        var key = event.key;
        var which = event.which;
        var at = -1;
        $.each(TABS, function (i, pair) { if (pair[0] === state.tab) { at = i; } });
        var next = null;
        if (key === 'ArrowRight' || which === 39) { next = (at + 1) % TABS.length; }
        else if (key === 'ArrowLeft' || which === 37) { next = (at + TABS.length - 1) % TABS.length; }
        else if (key === 'Home' || which === 36) { next = 0; }
        else if (key === 'End' || which === 35) { next = TABS.length - 1; }
        if (next === null) { return; }
        event.preventDefault();
        selectTab(TABS[next][0], true);
    }

    // ---------------------------------------------------------------- the stored key's identity

    function usesKeyFile(typeId) {
        var found = false;
        var type = typeOf(typeId);
        $.each((type && type.secrets) || [], function (i, secret) { if (secret.kind === 'json_key') { found = true; } });
        return found;
    }

    // Which service account and key a stored key file is. The endpoint writes both from the key
    // file and neither is secret; the conf they come from can be edited by hand, so they are shown
    // as text only. `identity_unknown` is set by this page when a save failed part way.
    function fillKeyIdentity($box, account, inForm) {
        $box.empty();
        function note(text) { $box.append(el('div', 'rc-key-note', text)); }
        if (account.identity_unknown) { note(IDENTITY_UNKNOWN); return; }
        if (account.service_account_key_set !== true) { return; }
        var email = account.service_account_email;
        if (!email) { note(inForm ? NOT_RECORDED_FORM : NOT_RECORDED_ROW); return; }
        $box.append(el('div', 'rc-key-email', (inForm ? 'Stored key: ' : '') + email),
            el('div', 'rc-key-id', 'Key ID: ' + (account.service_account_key_id || 'no valid one in the key file')));
    }

    function keyIdentity(account, inForm) {
        var $box = el('div', 'rc-key-identity').attr('aria-live', 'polite');
        fillKeyIdentity($box, account, inForm);
        return $box;
    }

    // Under the key field of an open form. Also drawn for a key not known to be stored when a save
    // failed part way, because that save may have stored it.
    function drawFormIdentity(form) {
        if (!form.$keyControl) { return; }
        if (form.$identity) {
            fillKeyIdentity(form.$identity, form.account, true);
        } else if (form.account && (form.held.service_account_key || form.account.identity_unknown)) {
            form.$identity = keyIdentity(form.account, true);
            form.$keyControl.after(form.$identity);
        }
    }

    function drawHeld($pill, held) {
        $pill.toggleClass('rc-secret-set', held).toggleClass('rc-secret-unset', !held).text(held ? 'Set' : 'Not set');
    }

    function readHeld(form, account) {
        $.each(secretNamesOfTypes(), function (name) { form.held[name] = !!(account && account[name + '_set'] === true); });
    }

    // The badge, the field and the Delete or Keep button of a type secret, from what is stored and
    // what was chosen. Updated in place, so the focus, the other fields and their problems stay.
    function drawRemoval(form, name) {
        var held = !!form.held[name];
        // Nothing to delete: a choice made before the account was read again is forgotten.
        if (!held) { delete form.removed[name]; }
        var chosen = !!form.removed[name];
        var $pill = form.$held[name];
        drawHeld($pill, held && !chosen);
        if (chosen) { $pill.text(WILL_DELETE); }
        form.fields[name].$control.prop('disabled', chosen);
        var removal = form.$removals[name];
        if (!removal) { return; }
        removal.$row.prop('hidden', !held);
        removal.$button.text(chosen ? 'Keep' : 'Delete')
            .attr('aria-label', (chosen ? 'Keep the secret ' : 'Delete the secret ') + removal.label);
    }

    function removalControl(form, secret) {
        var name = secret.name;
        var $button = common.button('rc-secret-remove', 'Delete', 'Delete the secret ' + secret.label,
            'secret-remove:' + name);
        var $row = el('div', 'rc-secret-remove-row').append($button);
        form.$removals[name] = { $row: $row, $button: $button, label: secret.label };
        $button.on('click', function () {
            if (form.removed[name]) {
                delete form.removed[name];
            } else {
                form.removed[name] = true;
                delete form.typed[name];
                form.fields[name].$control.val('');
            }
            // What was said of the typed value, or of the last save, no longer applies.
            form.$error.text('');
            showProblem(form, name, '');
            drawRemoval(form, name);
        });
        return $row;
    }

    // Puts a newer view of an account in the list and in whatever is showing it. An open form has
    // only what it says is stored redrawn: its controls, what was typed and the focus stay.
    function showIdentity(account) {
        replaceAccount(account);
        var form = state.form;
        if (!form) { drawAccounts(); return; }
        if (form.mode !== 'edit' || form.name !== account.name) { return; }
        form.account = account;
        if (!account.identity_unknown) {
            readHeld(form, account);
            $.each(form.$held, function (secret) {
                drawRemoval(form, secret);
                if (!form.held[secret]) { return; }
                // A stored secret may be left blank, so it is no longer required.
                form.fields[secret].$field.find('.rc-required').remove();
                form.fields[secret].$control.removeAttr('aria-required');
            });
        }
        drawFormIdentity(form);
    }

    // Whether a save as this type may have deleted a stored secret: when asked to, and also when
    // the type changed (the old type's secrets go) or the token URL did, which the endpoint decides.
    function mayDeleteSecret(form, typeId) {
        if (typeId !== form.account.authentication) { return true; }
        var type = typeOf(typeId);
        var found = false;
        $.each((type && type.secrets) || [], function (i, secret) {
            if (secret.deletable && form.held[secret.name]) { found = true; }
        });
        return found;
    }

    // A save that failed with anything but a refusal may have replaced the stored key or deleted a
    // secret, or not, so the account is read again. Until it has been, the old key's identity is
    // not shown.
    function rereadAccount(form, deleting) {
        var keyFile = usesKeyFile(form.account.authentication) || usesKeyFile(form.auth);
        if (!keyFile && !deleting) { return; }
        var name = form.name;
        var writes = state.writes;
        if (keyFile) { showIdentity($.extend({}, form.account, { identity_unknown: true })); }
        common.request('GET', 'accounts/' + encodeURIComponent(name)).done(function (body) {
            var account = body && body.account;
            if (writes === state.writes && account && account.name === name) { showIdentity(account); }
        });
    }

    // ---------------------------------------------------------------- the account list

    function secretsCell(account) {
        var $cell = el('td', 'rc-secrets-cell');
        var shown = 0;
        var type = typeOf(account.authentication);
        var typed = Object.create(null);
        $.each((type && type.secrets) || [], function (i, secret) {
            typed[secret.name] = true;
            var isSet = account[secret.name + '_set'] === true;
            $cell.append(el('span', 'rc-secret ' + (isSet ? 'rc-secret-set' : 'rc-secret-unset'),
                secret.label + ': ' + (isSet ? 'set' : 'not set')));
            if (secret.kind === 'json_key' && isSet) { $cell.append(keyIdentity(account, false)); }
            shown += 1;
        });
        var everyType = secretNamesOfTypes();
        $.each(account.secret_names || [], function (i, name) {
            if (typed[name] || everyType[name]) { return; }
            $cell.append(el('span', 'rc-secret rc-secret-set', name + ': set'));
            shown += 1;
        });
        if (!shown) { $cell.text('None'); }
        return $cell;
    }

    function accountRow(account) {
        var type = typeOf(account.authentication);
        var $row = el('tr', 'rc-row').attr('data-name', account.name);
        var $actions = el('td', 'rc-actions');
        if (accountsEditable()) {
            var $edit = common.button('rc-edit', 'Edit', 'Edit ' + account.name, 'edit:' + account.name);
            var $delete = common.button('rc-delete', 'Delete', 'Delete ' + account.name, 'delete:' + account.name);
            if (state.busy[account.name]) {
                $edit.prop('disabled', true);
                $delete.prop('disabled', true);
            }
            $edit.on('click', function () { openForm('edit', account); });
            $delete.on('click', function () { removeAccount(account.name); });
            $actions.append($edit, $delete);
        }
        $row.append(common.breakableText(el('th', 'rc-name'), account.name).attr('scope', 'row'),
            el('td', 'rc-auth', type ? type.label : account.authentication),
            secretsCell(account), $actions);
        return $row;
    }

    function drawAccounts(refocus) {
        var $panel = panels.accounts;
        var focus = refocus || common.activeFid($panel);
        $panel.empty();
        var accounts = state.accounts;
        if (!accounts.loaded && !accounts.failed) {
            $panel.append(el('p', 'rc-loading', 'Loading accounts...'));
            return;
        }
        if (accounts.forbidden) {
            $panel.append(el('p', 'rc-message rc-forbidden', accounts.forbidden));
            return;
        }
        if (accounts.failed) {
            $panel.append(el('p', 'rc-empty', 'The accounts could not be loaded.'));
            return;
        }
        if (state.form) {
            $panel.append(state.form.$view);
            return;
        }
        $panel.append(el('p', 'rc-intro', 'An account holds the credentials a collector signs in with. Define it ' +
            'once and choose it by name in each collector that calls the same API. Secrets are write-only: ' +
            'they are stored in Splunk and never shown again.'));
        var editable = accountsEditable();
        if (editable) {
            var $toolbar = el('div', 'rc-toolbar');
            var $add = common.button('rc-primary rc-add', 'Add account', null, 'add-account');
            $add.on('click', function () { openForm('create', null); });
            $toolbar.append($add);
            $panel.append($toolbar);
        }
        if (!accounts.list.length) {
            var $none = el('div', 'rc-empty');
            $none.append(el('p', 'rc-empty-title', 'No accounts yet.'));
            if (editable) {
                $none.append(el('p', null, 'Add an account to give collectors credentials. A collector with no ' +
                    'account sends no authentication.'));
            }
            $panel.append($none);
            return;
        }
        var $table = el('table', 'rc-table');
        $table.append(el('caption', 'rc-sr', 'Accounts'));
        var $head = el('tr');
        $.each(['Name', 'Authentication', 'Secrets'], function (i, title) {
            $head.append(el('th', null, title).attr('scope', 'col'));
        });
        if (editable) { $head.append(el('th', null, 'Actions').attr('scope', 'col')); }
        $table.append(el('thead').append($head));
        var $body = el('tbody');
        $.each(accounts.list, function (i, account) { $body.append(accountRow(account)); });
        $table.append($body);
        $panel.append($table);
        common.focusFid($panel, focus);
    }

    function replaceAccount(account) {
        if (!account || typeof account.name !== 'string') { return; }
        var list = state.accounts.list;
        var i;
        for (i = 0; i < list.length; i += 1) {
            if (list[i].name === account.name) { list[i] = account; return; }
        }
        list.push(account);
        list.sort(byName);
    }

    function removeAccount(name) {
        if (state.busy[name]) { return; }
        var question = 'Delete the account "' + name + '"? Its stored secrets are removed. A collector that uses it ' +
            'must be changed first.';
        if (!window.confirm(question)) { return; }
        live.clear();
        state.busy[name] = true;
        state.writes += 1;
        drawAccounts('delete:' + name);
        common.request('POST', 'accounts/' + encodeURIComponent(name), { action: 'delete' }).done(function () {
            var list = state.accounts.list;
            var i;
            for (i = 0; i < list.length; i += 1) {
                if (list[i].name === name) { list.splice(i, 1); break; }
            }
            live.status('Deleted the account "' + name + '".');
        }).fail(function (xhr) {
            // A refusal (409) names the collectors that use the account.
            live.alert(common.errorText(xhr));
        }).always(function () {
            delete state.busy[name];
            drawAccounts('add-account');
        });
    }

    // ---------------------------------------------------------------- the account form

    // Whether a setting of the chosen type applies to what the form holds: each of its `when` entries
    // names another setting and the words that one may hold (a blank one counts as its default).
    function applies(type, setting, values) {
        var shown = true;
        $.each(setting.when || {}, function (other, allowed) {
            var word = $.trim(values[other] || '').toLowerCase();
            if (!word) {
                $.each(type.settings, function (i, item) { if (item.name === other) { word = item['default'] || ''; } });
            }
            if ($.inArray(word, allowed) < 0) { shown = false; }
        });
        return shown;
    }

    // Hides the settings that do not apply. The controls are never redrawn, so typed text and focus
    // stay, and choosing back shows what was typed.
    function applyVisibility(form) {
        var type = typeOf(form.auth);
        $.each((type && type.settings) || [], function (i, setting) {
            if (!setting.when || !form.fields[setting.name]) { return; }
            var shown = applies(type, setting, form.values);
            form.fields[setting.name].$field.prop('hidden', !shown);
            if (!shown) { showProblem(form, setting.name, ''); }
        });
    }

    // What a value must be, from the schema's kind. Returns the problem as a sentence, or ''.
    function settingProblem(setting, value) {
        var label = setting.label;
        var text = value || '';
        if (!$.trim(text)) {
            return setting.required ? label + ' is required.' : '';
        }
        if (setting.kind !== 'choice' && setting.max_length && text.length > setting.max_length) {
            return label + ' must be at most ' + setting.max_length + ' characters.';
        }
        // Loose on purpose (a filtered ${token|base64} is fine): the server decides the rest.
        if (setting.must_use && !new RegExp('\\$\\{[\\s\\S]*' + setting.must_use).test(text)) {
            return label + ' must contain ${' + setting.must_use + '}, where the ' + setting.must_use + ' goes.';
        }
        if (setting.kind === 'url' && !/^https:\/\/[^\s\/?#]+\S*$/.test($.trim(text))) {
            return label + ' must be an https URL with no spaces, such as https://example.com/login.';
        }
        if (setting.kind === 'header_name') {
            var pattern = state.accounts.schema.header_name_pattern;
            if (!new RegExp(pattern).test($.trim(text))) {
                return label + ' must be a header name: letters, digits and these characters: ' +
                    '! # $ % & \' * + - . ^ _ ` | ~';
            }
        }
        if (setting.kind === 'pairs') {
            var parsed = null;
            try { parsed = JSON.parse(text); } catch (error) { parsed = null; }
            if (!$.isArray(parsed)) {
                return label + ' must be a JSON array of {"name": "...", "value": "..."} objects.';
            }
        }
        return '';
    }

    function nameProblem(form) {
        var schema = state.accounts.schema;
        var name = form.name;
        if (!name) { return 'Name is required.'; }
        if (!new RegExp('^(?:' + schema.name_pattern + ')$').test(name)) { return 'Name ' + schema.name_rule + '.'; }
        var reserved = false;
        $.each(schema.reserved_names || [], function (i, word) { if (word === name.toLowerCase()) { reserved = true; } });
        if (reserved) { return 'Name cannot be "' + name.toLowerCase() + '"; choose another name.'; }
        var taken = false;
        $.each(state.accounts.list, function (i, account) {
            if (account.name.toLowerCase() === name.toLowerCase()) { taken = true; }
        });
        return taken ? 'An account named "' + name + '" already exists. Choose another name, or edit that account.' : '';
    }

    var MAX_KEY_FILE_BYTES = 64 * 1024;

    // What a pasted service account key file is checked for here, with the endpoint's own words:
    // a person is told before the request, and the endpoint still checks everything again.
    function keyFileProblem(name, text) {
        var data = null;
        try { data = JSON.parse(text); } catch (error) { data = undefined; }
        if (data === undefined) { return name + ': is not valid JSON; paste the whole key file'; }
        if (!data || typeof data !== 'object' || $.isArray(data) || data.type !== 'service_account') {
            return name + ': is not a service account key file (its "type" must be "service_account")';
        }
        var missing = [];
        $.each(['client_email', 'private_key', 'token_uri'], function (i, field) {
            if (typeof data[field] !== 'string' || !$.trim(data[field])) { missing.push(field); }
        });
        return missing.length ? name + ': the key file has no ' + missing.join(', ') : '';
    }

    // The checks of the secrets the chosen type keeps under their own names, as {name: problem}.
    function typeSecretProblems(form) {
        var type = typeOf(form.auth);
        var found = {};
        $.each((type && type.secrets) || [], function (i, secret) {
            var typed = form.typed[secret.name] || '';
            var max = secret.max_chars || state.accounts.schema.max_secret_chars;
            if (secret.required && !typed && !form.held[secret.name]) {
                found[secret.name] = secret.label + ' is required.';
            } else if (typed && typed.length > max) {
                found[secret.name] = secret.label + ' must be at most ' + max + ' characters.';
            } else if (typed && secret.kind === 'json_key') {
                var problem = keyFileProblem(secret.name, typed);
                if (problem) { found[secret.name] = problem; }
            }
        });
        return found;
    }

    function newSecretProblems(form) {
        var schema = state.accounts.schema;
        var problems = { name: '', value: '' };
        var name = $.trim(form.newName);
        if (!name && !form.newValue) { return problems; }
        if (!name) {
            problems.name = 'Give the new secret a name.';
        } else if (!new RegExp('^(?:' + schema.secret_name_pattern + ')$').test(name)) {
            problems.name = 'A secret name ' + (schema.secret_name_rule || 'must be 1 to 128 letters, digits, . _ or -') + '.';
        } else if (secretNamesOfTypes()[name]) {
            problems.name = '"' + name + '" is set with its own field, not here.';
        } else if (form.heldNamed[name]) {
            problems.name = 'A secret named "' + name + '" is already set. Replace it in the list above.';
        }
        if (!form.newValue) {
            problems.value = 'Give the new secret a value.';
        } else if (form.newValue.length > schema.max_secret_chars) {
            problems.value = 'The value must be at most ' + schema.max_secret_chars + ' characters.';
        }
        return problems;
    }

    // The fields shown and their checks, as {id: problem}. Empty when the form can be saved.
    function formProblems(form) {
        var found = {};
        var type = typeOf(form.auth);
        if (form.mode === 'create') {
            var problem = nameProblem(form);
            if (problem) { found.name = problem; }
        }
        $.each((type && type.settings) || [], function (i, setting) {
            if (!applies(type, setting, form.values)) { return; }
            var message = settingProblem(setting, form.values[setting.name]);
            if (message) { found[setting.name] = message; }
        });
        $.each(typeSecretProblems(form), function (name, message) { found[name] = message; });
        var added = newSecretProblems(form);
        if (added.name) { found.newname = added.name; }
        if (added.value) { found.newvalue = added.value; }
        $.each(form.named, function (name, item) {
            if (item.value && item.value.length > state.accounts.schema.max_secret_chars) {
                found['secret:' + name] = 'The value must be at most ' + state.accounts.schema.max_secret_chars +
                    ' characters.';
            }
        });
        var count = 0;
        $.each(form.heldNamed, function (name) { if (!form.named[name].remove) { count += 1; } });
        if (newSecretProblems(form).name === '' && $.trim(form.newName) && form.newValue) { count += 1; }
        if (count > state.accounts.schema.max_named_secrets) {
            found.newname = 'An account holds at most ' + state.accounts.schema.max_named_secrets +
                ' named secrets; delete some first.';
        }
        return found;
    }

    function snapshot(form) {
        return JSON.stringify([form.name, form.auth, form.values, form.typed, form.removed, form.named,
            form.newName, form.newValue]);
    }

    function dirty(form) {
        return snapshot(form) !== form.initial;
    }

    // One labelled field: label, control, help and the place its problem is written. The control
    // is described by both, so a screen reader reads the help and the problem with it.
    function field(form, key, labelText, $control, help, required) {
        var id = 'rc-f-' + key;
        var $field = el('div', 'rc-field').attr('data-field', key);
        var $label = el('label', 'rc-label', labelText).attr('for', id);
        if (required) { $label.append(el('span', 'rc-required', ' (required)')); }
        $control.attr('id', id).attr('aria-describedby', id + '-help ' + id + '-error');
        if (required) { $control.attr('aria-required', 'true'); }
        var $help = el('div', 'rc-help', help).attr('id', id + '-help');
        var $error = el('div', 'rc-field-error').attr('id', id + '-error');
        $field.append($label, $control, $help, $error);
        form.fields[key] = { $control: $control, $error: $error, $field: $field };
        return $field;
    }

    function showProblem(form, key, message) {
        var entry = form.fields[key];
        if (!entry) { return; }
        entry.$error.text(message || '');
        entry.$control.attr('aria-invalid', message ? 'true' : 'false');
        // The page's own refusal only points at the marked fields, so it goes with the last mark. The
        // server's stays: it says something the page cannot check.
        if (form.pointsAtMarks && !anyMarked(form)) {
            form.pointsAtMarks = false;
            form.$error.text('');
        }
    }

    function anyMarked(form) {
        var found = false;
        $.each(form.fields, function (key, entry) { if (entry && entry.$error.text()) { found = true; } });
        return found;
    }

    // Re-checks one field as it is typed, never the others: a person is not told about a field
    // they have not reached.
    function recheck(form, key) {
        var found = formProblems(form);
        showProblem(form, key, found[key] || '');
    }

    // A true/false setting: a checkbox that stores the words the conf holds. The stored word is what it
    // was opened with, so ticking and unticking again leaves the form as it was.
    function flagControl(form, setting) {
        var started = form.values[setting.name] || '';
        var $box = el('input', 'rc-checkbox').attr('type', 'checkbox');
        $box.prop('checked', /^(?:true|1|yes|t|on)$/i.test($.trim(started)));
        $box.on('change', function () {
            form.values[setting.name] = $box.prop('checked') ? 'true' : (/^(?:true|1|yes|t|on)$/i.test($.trim(started)) ? 'false' : started);
            recheck(form, setting.name);
        });
        return $box;
    }

    // A setting with a fixed list of words: a select showing each word's name and storing the word.
    // A blank value (an account saved without it) shows the default and stays blank until the person
    // chooses, so opening and closing the form changes nothing; a stored word that is not in the list
    // is shown as it is, and the server's refusal says what is allowed.
    function choiceControl(form, setting) {
        var $select = el('select', 'rc-input');
        var stored = $.trim(form.values[setting.name] || '');
        var known = false;
        $.each(setting.choices || [], function (i, pair) {
            $select.append(el('option', null, pair[1]).attr('value', pair[0]));
            if (pair[0] === stored) { known = true; }
        });
        if (stored && !known) { $select.append(el('option', null, stored).attr('value', stored)); }
        $select.val(stored || setting.default || '');
        $select.on('change input', function () {
            if (form.values[setting.name] === $select.val()) { return; }
            form.values[setting.name] = $select.val();
            recheckSecretsNaming(form, setting.name);
            if (decidesWhatShows(typeOf(form.auth), setting.name)) {
                // A refusal of the last save spoke of the fields as they were: its banner and
                // what it said of the secret go. What it said beside a setting is checked again,
                // so it goes too unless the page finds the same fault itself. A field with no
                // message is not told anything new.
                form.$error.text('');
                $.each(typeOf(form.auth).secrets || [], function (i, secret) { showProblem(form, secret.name, ''); });
                applyVisibility(form);
                $.each(typeOf(form.auth).settings || [], function (i, item) {
                    var entry = form.fields[item.name];
                    if (entry && entry.$error.text()) { recheck(form, item.name); }
                });
            }
            recheck(form, setting.name);
        });
        return $select;
    }

    // A refusal of a secret that names this setting (an HMAC key that is not the base64 the key
    // encoding says it is) no longer applies when the setting changes: it and its banner go, unless
    // the page finds a fault of its own with the secret.
    function recheckSecretsNaming(form, settingName) {
        $.each(typeOf(form.auth).secrets || [], function (i, secret) {
            var entry = form.fields[secret.name];
            var said = entry ? entry.$error.text() : '';
            if (said.indexOf(settingName) === -1) { return; }
            form.$error.text('');
            recheck(form, secret.name);
        });
    }

    function decidesWhatShows(type, name) {
        var found = false;
        $.each((type && type.settings) || [], function (i, item) {
            if (item.when && item.when[name]) { found = true; }
        });
        return found;
    }

    function settingControl(form, setting) {
        if (setting.kind === 'flag') { return flagControl(form, setting); }
        if (setting.kind === 'choice') { return choiceControl(form, setting); }
        var $control = setting.kind === 'textarea' || setting.kind === 'pairs'
            ? el('textarea', 'rc-input rc-textarea').attr('rows', setting.kind === 'pairs' ? '4' : '5')
            : el('input', 'rc-input').attr('type', 'text');
        $control.attr('autocomplete', 'off').attr('spellcheck', 'false');
        if (setting.max_length) { $control.attr('maxlength', String(setting.max_length)); }
        if (setting.default) { $control.attr('placeholder', setting.default); }
        $control.val(form.values[setting.name] || '');
        $control.on('input', function () {
            form.values[setting.name] = $control.val();
            recheck(form, setting.name);
        });
        return $control;
    }

    function passwordControl(onInput, label) {
        var $control = el('input', 'rc-input rc-secret-input').attr('type', 'password')
            .attr('autocomplete', 'new-password').attr('spellcheck', 'false');
        if (label) { $control.attr('aria-label', label); }
        $control.on('input', function () { onInput($control.val()); });
        return $control;
    }

    // A write-only key file: pasted into a masked field, or read from a file the person chooses.
    // The text is kept in the form model only, and never shown.
    function keyFileControl(form, secret, $field, $control) {
        var id = 'rc-f-' + secret.name;
        var $chosen = el('div', 'rc-help rc-key-file-status').attr('id', id + '-file').attr('aria-live', 'polite');
        var $file = el('input', 'rc-visually-hidden').attr('type', 'file')
            .attr('accept', '.json,application/json').attr('tabindex', '-1').attr('aria-hidden', 'true')
            .attr('data-fid', 'key-file-input');
        // No aria-label: the name a screen reader or voice control hears is the visible text.
        var $choose = common.button('rc-choose-file', 'Choose key file', null, 'key-file');
        $choose.on('click', function () { $file.trigger('click'); });
        $file.on('change', function () {
            var chosen = $file[0].files && $file[0].files[0];
            if (!chosen) { return; }
            if (chosen.size > MAX_KEY_FILE_BYTES) {
                $chosen.text('The key file is over 64 KiB; choose the JSON key file of the service account.');
                showProblem(form, secret.name, '');
                $file.val('');
                return;
            }
            var reader = new window.FileReader();
            reader.onload = function () {
                form.typed[secret.name] = String(reader.result || '');
                $control.val('');
                $chosen.text('Key file chosen: ' + chosen.name);
                recheck(form, secret.name);
                $file.val('');
            };
            reader.onerror = function () {
                $chosen.text('The key file could not be read; paste its content instead.');
                $file.val('');
            };
            reader.readAsText(chosen);
        });
        $control.attr('aria-describedby', ($control.attr('aria-describedby') || '') + ' ' + id + '-file');
        $field.find('.rc-help').after($chosen);
        $chosen.after(el('div', 'rc-key-file-row').append($choose, $file));
        $control.on('input', function () { $chosen.text(''); });
    }

    function drawSecrets(form) {
        var $box = form.$secrets;
        $box.empty();
        form.$identity = null;
        form.$keyControl = null;
        form.$held = Object.create(null);
        form.$removals = Object.create(null);
        var type = typeOf(form.auth);
        $.each((type && type.secrets) || [], function (i, secret) {
            var name = secret.name;
            var $control = passwordControl(function (value) {
                form.typed[name] = value;
                recheck(form, name);
            });
            $control.val(form.typed[name] || '');
            var help = secret.help || '';
            if (form.held[name] && !/blank/i.test(help)) { help += ' Leave it blank to keep the stored one.'; }
            var $field = field(form, name, secret.label, $control, $.trim(help), secret.required && !form.held[name]);
            var $stateLine = el('div', 'rc-secret-line');
            form.$held[name] = el('span', 'rc-secret');
            $stateLine.append(form.$held[name]);
            $field.find('.rc-label').after($stateLine);
            // Not "not required": the endpoint says which secrets a save may delete.
            if (secret.deletable) {
                $stateLine.attr('aria-live', 'polite');
                $control.after(removalControl(form, secret));
            }
            drawRemoval(form, name);
            if (secret.kind === 'json_key') {
                keyFileControl(form, secret, $field, $control);
                form.$keyControl = $control;
                drawFormIdentity(form);
            }
            $box.append($field);
        });
        // Named secrets: the ones held (replaceable, deletable) and one more to add.
        var $named = el('div', 'rc-named');
        $named.append(el('h4', 'rc-subtitle', 'Other secrets'));
        $named.append(el('p', 'rc-help', 'Write-only values that a collector\'s templates read as ${secret:name}, ' +
            'such as an API key. A stored value is never shown: type a new one to replace it.'));
        var names = [];
        $.each(form.heldNamed, function (name) { names.push(name); });
        names.sort();
        $.each(names, function (i, name) {
            var item = form.named[name];
            var $item = el('div', 'rc-named-item').attr('data-secret', name);
            $item.append(el('span', 'rc-named-name', name));
            $item.append(el('span', 'rc-secret ' + (item.remove ? 'rc-secret-unset' : 'rc-secret-set'),
                item.remove ? WILL_DELETE : 'Set'));
            var $value = passwordControl(function (value) {
                item.value = value;
                recheck(form, 'secret:' + name);
            }, 'New value for ' + name);
            $value.attr('id', 'rc-f-secret-' + i).attr('placeholder', 'Leave blank to keep')
                .attr('data-fid', 'secret-value:' + name);
            // Still sent on Save, so a redraw must not make the field look blank.
            $value.val(item.value);
            if (item.remove) { $value.prop('disabled', true); }
            // The problem is read with the control, as it is for every other field.
            var $error = el('div', 'rc-field-error').attr('id', 'rc-f-secret-' + i + '-error');
            $value.attr('aria-describedby', 'rc-f-secret-' + i + '-error');
            form.fields['secret:' + name] = { $control: $value, $error: $error };
            var $toggle = common.button('rc-secret-remove', item.remove ? 'Keep' : 'Delete',
                (item.remove ? 'Keep the secret ' : 'Delete the secret ') + name, 'secret-remove:' + name);
            $toggle.on('click', function () {
                item.remove = !item.remove;
                if (item.remove) { item.value = ''; }
                // The redraw drops what the last save's refusal said beside the fields; its banner goes too.
                form.$error.text('');
                drawSecrets(form);
                common.focusFid(form.$view, 'secret-remove:' + name);
            });
            $item.append($value, $toggle, $error);
            $named.append($item);
        });
        var $newName = el('input', 'rc-input').attr('type', 'text').attr('autocomplete', 'off').attr('spellcheck', 'false')
            .attr('placeholder', 'for example apikey');
        $newName.val(form.newName);
        $newName.on('input', function () {
            form.newName = $newName.val();
            recheck(form, 'newname');
            recheck(form, 'newvalue');
        });
        $named.append(field(form, 'newname', 'New secret name', $newName,
            'Optional. Letters, digits, . _ or -; collectors read it as ${secret:<name>}.', false));
        var $newValue = passwordControl(function (value) {
            form.newValue = value;
            recheck(form, 'newname');
            recheck(form, 'newvalue');
        });
        $newValue.val(form.newValue);
        $named.append(field(form, 'newvalue', 'New secret value', $newValue, 'Stored write-only; it is not shown again.', false));
        $box.append($named);
    }

    function drawFields(form) {
        var type = typeOf(form.auth);
        form.$typeHelp.text(type ? type.help || '' : '');
        form.$fields.empty();
        $.each((type && type.settings) || [], function (i, setting) {
            form.$fields.append(field(form, setting.name, setting.label, settingControl(form, setting),
                setting.help || '', setting.required));
        });
        applyVisibility(form);
        drawSecrets(form);
    }

    // The error the endpoint sent, at the top of the form and beside the field it names.
    function showServerError(form, text) {
        form.$error.text(text);
        var match = /^([A-Za-z_][A-Za-z0-9_.-]*)/.exec(text);
        if (!match) { return; }
        var token = match[1];
        var key = token;
        if (token.indexOf('secrets.') === 0) {
            key = form.fields['secret:' + token.slice(8)] ? 'secret:' + token.slice(8) : 'newvalue';
        }
        if (form.fields[key]) { showProblem(form, key, text); }
    }

    function clearProblems(form) {
        form.$error.text('');
        $.each(form.fields, function (key) { showProblem(form, key, ''); });
    }

    function requestBody(form) {
        var type = typeOf(form.auth);
        var body = { action: form.mode === 'create' ? 'create' : 'update', authentication: form.auth };
        if (form.mode === 'create') { body.name = form.name; }
        // An update clears every setting it leaves out, so every setting of the chosen type is sent.
        $.each((type && type.settings) || [], function (i, setting) {
            body[setting.name] = applies(type, setting, form.values) ? form.values[setting.name] || '' : '';
        });
        // A secret is sent only when typed; a blank one keeps the stored value.
        var secrets = Object.create(null);
        var any = false;
        $.each((type && type.secrets) || [], function (i, secret) {
            if (form.typed[secret.name]) { body[secret.name] = form.typed[secret.name]; }
            // A choice made for one type says nothing about another, so only the chosen type's count.
            if (form.removed[secret.name]) { secrets[secret.name] = null; any = true; }
        });
        $.each(form.named, function (name, item) {
            if (item.remove) { secrets[name] = null; any = true; }
            else if (item.value) { secrets[name] = item.value; any = true; }
        });
        if ($.trim(form.newName) && form.newValue) { secrets[$.trim(form.newName)] = form.newValue; any = true; }
        if (any) { body.secrets = secrets; }
        return body;
    }

    function closeForm(returnFid) {
        var form = state.form;
        if (form) {
            // The typed secrets are dropped with the model, not left to be read from memory later.
            form.typed = {};
            form.newValue = '';
        }
        state.form = null;
        live.clear();
        drawAccounts(returnFid);
        // Again after the key press has finished: a browser can move focus to the body when the
        // focused field is removed during the key's own event, which the first call does not survive.
        window.setTimeout(function () {
            if (!state.form && returnFid) { common.focusFid(panels.accounts, returnFid); }
        }, 0);
    }

    function cancelForm() {
        var form = state.form;
        if (!form || form.saving) { return; }
        if (dirty(form) && !window.confirm(DISCARD)) { return; }
        closeForm(form.mode === 'edit' ? 'edit:' + form.name : 'add-account');
    }

    function saveForm() {
        var form = state.form;
        if (!form || form.saving) { return; }
        clearProblems(form);
        live.clear();
        var found = formProblems(form);
        var keys = [];
        $.each(found, function (key) { keys.push(key); });
        if (keys.length) {
            $.each(found, function (key, message) { showProblem(form, key, message); });
            form.$error.text('The account was not saved: ' + (keys.length === 1 ? 'one field needs' : keys.length +
                ' fields need') + ' attention. Each is marked below.');
            form.pointsAtMarks = true;
            if (form.fields[keys[0]]) { form.fields[keys[0]].$control.focus(); }
            return;
        }
        form.saving = true;
        state.writes += 1;
        form.$save.prop('disabled', true);
        live.status('Saving the account...');
        var path = form.mode === 'create' ? 'accounts' : 'accounts/' + encodeURIComponent(form.name);
        var sent = requestBody(form);
        common.request('POST', path, sent).done(function (body) {
            replaceAccount(body && body.account ? body.account : null);
            live.status((form.mode === 'create' ? 'Created the account "' : 'Saved the account "') + form.name + '".');
            form.saving = false;
            state.form = null;
            form.typed = {};
            form.newValue = '';
            drawAccounts(form.mode === 'edit' ? 'edit:' + form.name : 'add-account');
        }).fail(function (xhr) {
            form.saving = false;
            form.$save.prop('disabled', false);
            live.status('');
            showServerError(form, common.errorText(xhr));
            form.$error.attr('tabindex', '-1').focus();
            if (form.mode === 'edit' && !(xhr.status >= 400 && xhr.status < 500)) {
                rereadAccount(form, mayDeleteSecret(form, sent.authentication));
            }
        });
    }

    function openForm(mode, account) {
        if (!state.accounts.schema || state.form) { return; }
        live.clear();
        var schema = state.accounts.schema;
        var form = {
            // The account as last read, for what the form shows and never sends.
            account: account, $identity: null, $keyControl: null, $held: Object.create(null),
            mode: mode, name: account ? account.name : '', auth: account ? account.authentication : 'none',
            values: {}, typed: {}, removed: {}, $removals: Object.create(null), named: Object.create(null), heldNamed: Object.create(null), newName: '', newValue: '',
            held: Object.create(null), fields: Object.create(null), saving: false, initial: '', pointsAtMarks: false
        };
        if (!typeOf(form.auth)) { form.auth = schema.types.length ? schema.types[0].id : 'none'; }
        readHeld(form, account);
        if (account) {
            $.each(schema.types, function (i, type) {
                $.each(type.settings, function (j, setting) {
                    if (typeof account[setting.name] === 'string') { form.values[setting.name] = account[setting.name]; }
                });
            });
            var typeSecrets = secretNamesOfTypes();
            $.each(account.secret_names || [], function (i, name) {
                if (typeSecrets[name]) { return; }
                form.heldNamed[name] = true;
                form.named[name] = { value: '', remove: false };
            });
        }
        form.$view = el('div', 'rc-form');
        form.$view.append(el('h3', 'rc-form-title', mode === 'create' ? 'Add an account' : 'Edit the account "' + form.name + '"'));
        form.$error = el('div', 'rc-form-error').attr('role', 'alert');
        form.$view.append(form.$error);

        if (mode === 'create') {
            var $name = el('input', 'rc-input').attr('type', 'text').attr('autocomplete', 'off').attr('spellcheck', 'false')
                .attr('maxlength', String(schema.name_max || 64));
            $name.on('input', function () {
                form.name = $name.val();
                recheck(form, 'name');
            });
            form.$view.append(field(form, 'name', 'Name', $name, 'Collectors choose the account by this name, and it ' +
                'cannot be changed later. The name ' + schema.name_rule + '.', true));
        } else {
            form.$view.append(el('p', 'rc-fixed-name').append(el('span', 'rc-label', 'Name: '), el('strong', null, form.name)));
        }

        var $auth = el('select', 'rc-input rc-auth-select');
        $.each(schema.types, function (i, type) {
            $auth.append(el('option', null, type.label).attr('value', type.id));
        });
        $auth.val(form.auth);
        form.$typeHelp = el('div', 'rc-type-help');
        $auth.on('change input', function () {
            if (form.auth === $auth.val()) { return; }
            form.auth = $auth.val();
            form.$error.text('');
            drawFields(form);
        });
        form.$view.append(field(form, 'authentication', 'Authentication', $auth,
            'How each request of a collector that uses this account is authenticated.', false));
        form.$view.append(form.$typeHelp);
        form.$fields = el('div', 'rc-fields');
        form.$secrets = el('div', 'rc-secrets');
        form.$view.append(form.$fields, form.$secrets);
        drawFields(form);

        var $buttons = el('div', 'rc-form-buttons');
        form.$save = common.button('rc-primary rc-save', 'Save', null, 'save');
        var $cancel = common.button('rc-cancel', 'Cancel', null, 'cancel');
        form.$save.on('click', saveForm);
        $cancel.on('click', cancelForm);
        $buttons.append(form.$save, $cancel);
        form.$view.append($buttons);

        form.initial = snapshot(form);
        state.form = form;
        drawAccounts();
        (mode === 'create' ? form.fields.name.$control : $auth).focus();
    }

    // ---------------------------------------------------------------- logging

    function drawLogging() {
        var $panel = panels.logging;
        $panel.empty();
        var settings = state.settings;
        if (!settings.loaded && !settings.failed) {
            $panel.append(el('p', 'rc-loading', 'Loading the log level...'));
            return;
        }
        if (settings.failed) {
            $panel.append(el('p', 'rc-empty', 'The log level could not be loaded.'));
            return;
        }
        var $select = el('select', 'rc-input rc-loglevel').attr('id', 'rc-loglevel')
            .attr('aria-describedby', 'rc-loglevel-help').attr('data-fid', 'loglevel');
        $.each(LEVELS, function (i, pair) { $select.append(el('option', null, pair[1]).attr('value', pair[0])); });
        $select.val(settings.draft);
        var $save = common.button('rc-primary rc-save-level', 'Save', null, 'save-level');
        // Nothing to save until the choice differs from the saved level (a failed save keeps the choice).
        $save.prop('disabled', settings.draft === settings.level);
        if (!settings.canEdit) { $select.prop('disabled', true); }
        var update = function () {
            settings.draft = $select.val();
            $save.prop('disabled', settings.saving || settings.draft === settings.level);
        };
        $select.on('change input', update);
        $save.on('click', saveLevel);
        var $field = el('div', 'rc-field');
        $field.append(el('label', 'rc-label', 'Log level').attr('for', 'rc-loglevel'), $select,
            el('div', 'rc-help', LOG_HELP).attr('id', 'rc-loglevel-help'));
        $panel.append($field);
        if (settings.canEdit) { $panel.append(el('div', 'rc-form-buttons').append($save)); }
    }

    function saveLevel() {
        var settings = state.settings;
        if (settings.saving || !settings.canEdit) { return; }
        settings.saving = true;
        live.clear();
        panels.logging.find('.rc-save-level').prop('disabled', true);
        var wanted = settings.draft;
        live.status('Saving the log level...');
        common.request('POST', 'settings', { loglevel: wanted }).done(function (body) {
            var saved = body && body.logging && typeof body.logging.loglevel === 'string' ? body.logging.loglevel : wanted;
            settings.level = saved;
            settings.draft = saved;
            live.status('Saved. Runs that start from now use ' + levelLabel(saved) + '.');
        }).fail(function (xhr) {
            live.clear();
            live.alert(common.errorText(xhr));
        }).always(function () {
            settings.saving = false;
            drawLogging();
            common.focusFid(panels.logging, 'loglevel');
        });
    }

    // ---------------------------------------------------------------- loading

    function drawNote() {
        var readOnly = state.settings.loaded && !state.settings.canEdit;
        $note.text(readOnly ? READ_ONLY_NOTE : '');
        $note.toggleClass('rc-on', readOnly);
    }

    function load() {
        live.clear();
        var errors = [];
        var pending = 2;
        state.accounts = { loaded: false, failed: false, forbidden: false, list: [], schema: null };
        state.settings.loaded = false;
        state.settings.failed = false;
        state.settings.canEdit = null;
        drawAccounts();
        drawLogging();
        var finished = function () {
            pending -= 1;
            if (pending === 0 && errors.length) { live.alert(errors.join(' '), load); }
        };
        common.request('GET', 'accounts').done(function (body) {
            if (!body || !$.isArray(body.accounts) || !body.schema || !$.isArray(body.schema.types)) {
                state.accounts.failed = true;
                errors.push('The accounts endpoint answered something this page cannot read. Reload the page; ' +
                    'if this keeps happening, reinstall the REST API Collector app.');
                return;
            }
            state.accounts.list = body.accounts.slice().sort(byName);
            state.accounts.schema = body.schema;
            state.accounts.loaded = true;
        }).fail(function (xhr) {
            if (xhr && xhr.status === 403) {
                state.accounts.forbidden = common.errorText(xhr) || FORBIDDEN_ACCOUNTS;
                state.accounts.loaded = true;
            } else {
                state.accounts.failed = true;
                errors.push(common.errorText(xhr));
            }
        }).always(function () {
            drawAccounts();
            finished();
        });
        common.request('GET', 'settings').done(function (body) {
            var level = body && body.logging && typeof body.logging.loglevel === 'string' ? body.logging.loglevel : null;
            if (!level) {
                state.settings.failed = true;
                errors.push('The settings endpoint answered something this page cannot read. Reload the page.');
                return;
            }
            state.settings.level = level;
            state.settings.draft = level;
            state.settings.canEdit = body.can_edit === true;
            state.settings.loaded = true;
        }).fail(function (xhr) {
            state.settings.failed = true;
            errors.push(common.errorText(xhr));
        }).always(function () {
            drawNote();
            drawLogging();
            drawAccounts();
            finished();
        });
    }

    // ---------------------------------------------------------------- page

    function build() {
        $root.empty();
        live = common.liveRegions($root);
        $note = el('p', 'rc-note');
        $root.append($note);
        $tabs = el('div', 'rc-tablist').attr('role', 'tablist').attr('aria-label', 'Configuration');
        $.each(TABS, function (i, pair) {
            var $tab = el('button', 'rc-tab', pair[1]).attr('type', 'button').attr('role', 'tab')
                .attr('id', 'rc-tab-' + pair[0]).attr('aria-controls', 'rc-panel-' + pair[0])
                .attr('data-tab', pair[0]).attr('data-fid', 'tab:' + pair[0]);
            $tab.on('click', function () { selectTab(pair[0], false); });
            $tabs.append($tab);
        });
        $tabs.on('keydown', onTabKey);
        $root.append($tabs);
        $.each(TABS, function (i, pair) {
            panels[pair[0]] = el('div', 'rc-panel').attr('role', 'tabpanel').attr('id', 'rc-panel-' + pair[0])
                .attr('aria-labelledby', 'rc-tab-' + pair[0]);
            $root.append(panels[pair[0]]);
        });
        var wanted = /^#(accounts|logging)$/.exec(window.location.hash || '');
        selectTab(wanted ? wanted[1] : 'accounts', false);
        drawAccounts();
        drawLogging();
    }

    // Escape closes the account form, asking first when typing would be lost.
    // An Escape that was pressed in Splunk's own chrome (a menu, a dropdown) is not ours: only one
    // from the page, or from nothing in particular (the body), reaches the form.
    $(document).on('keydown', function (event) {
        if (!((event.key === 'Escape' || event.which === 27) && state.form && state.tab === 'accounts')) { return; }
        var target = event.target;
        var outside = target && target.nodeType === 1 && target.tagName !== 'BODY' && target.tagName !== 'HTML' &&
            !$root[0].contains(target);
        if (!outside) { cancelForm(); }
    });

    // Leaving with an unsaved account form discards what was typed (secrets included).
    $(window).on('beforeunload', function () {
        if (state.form && dirty(state.form)) { return DISCARD; }
        return undefined;
    });

    common.start($root, function () {
        common.applyTheme($root);
        build();
    }, load);
}, function (err) {
    // A script this page needs did not load: most often restcollector_common.js, the helpers it
    // shares with the Inputs page. Without this the panel would say "Loading..." for ever. Plain
    // DOM, because the shared helpers may be what is missing; the module names come from
    // RequireJS, not from data, and go in as text.
    require(['splunkjs/mvc/simplexml/ready!'], function () {
        var root = document.getElementById('restcollector-configuration');
        if (!root) { return; }
        var dark = false;
        for (var node = root.parentNode; node && node.nodeType === 1; node = node.parentNode) {
            var rgb = /rgba?\(\s*([\d.]+)[,\s]+([\d.]+)[,\s]+([\d.]+)(?:[,\s/]+([\d.]+%?))?/
                .exec(window.getComputedStyle(node).backgroundColor || '');
            if (!rgb || (rgb[4] !== undefined && parseFloat(rgb[4]) === 0)) { continue; }
            var lin = function (v) {
                var c = parseFloat(v) / 255;
                return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
            };
            dark = 0.2126 * lin(rgb[1]) + 0.7152 * lin(rgb[2]) + 0.0722 * lin(rgb[3]) < 0.2;
            break;
        }
        root.classList.toggle('rc-dark', dark);
        var missing = (err && err.requireModules) || [];
        var message = document.createElement('div');
        message.className = 'rc-alert rc-on';
        message.setAttribute('role', 'alert');
        message.textContent = 'Configuration could not start: '
            + (missing.length ? 'the script "' + missing.join('", "') + '" did not load. '
                : 'a script it needs did not load. ')
            + 'Reload the page. If this keeps happening, reinstall the REST API Collector app.';
        root.textContent = '';
        root.appendChild(message);
    });
});
