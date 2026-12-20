/*
 * REST API Collector - the form that creates and edits one collector (opened from the Inputs page).
 *
 * The form is drawn from restcollector_collector_schema.json, the one definition of a collector's
 * settings that the modular input reads too: names, sections, labels, help text, defaults, allowed
 * values, ranges, and which settings belong to which type. What is typed is checked here against
 * the same rules (checkValue below mirrors restcollector_schema.check_value in bin/); what only the
 * server can judge (templates, conditions, the account) comes back from the save and is shown next
 * to the field it names.
 *
 * Nothing secret is on this form: the collector names an account, and the account holds the
 * credentials. Every name and value shown is inserted with text(), val() or attr(), never as HTML.
 *
 * No build step: it runs as shipped, in the browsers Splunk Web supports (it uses Array.from and
 * codePointAt to count characters as the server does). The pure functions (strip, checkValue,
 * shownNames) touch no browser API, so a test can run them in Node.
 */
define('restcollector_collector_form', ['jquery', 'splunk.util', 'restcollector_common'], function ($, splunkUtil, common) {
    'use strict';

    var el = common.el;
    var SCHEMA_URL = '/static/app/restcollector/restcollector_collector_schema.json';
    var DISCARD = 'Discard what you typed? The collector has not been saved.';
    var LOAD_FAILED = 'The collector form could not be loaded: its settings file did not load. Reload the page; ' +
        'if this keeps happening, reinstall the REST API Collector app.';
    var NAME_FIXED = 'A collector\'s name cannot be changed. Clone it to make a copy with another name.';
    var NO_INDEX = 'No index of this name is visible to you; events sent to an index that does not exist are dropped.';
    var TRUE_WORDS = ['1', 'true', 'yes', 't', 'on'];
    var FALSE_WORDS = ['0', 'false', 'no', 'f', 'off'];
    // What Python's str.strip() removes (JavaScript's trim() differs on U+001C-U+001F, U+0085 and U+FEFF),
    // so the browser and the server agree on a value that starts or ends with an odd space.
    var WS = '[\\t-\\r\\u001c-\\u0020\\u0085\\u00a0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000]';
    var STRIP_START = new RegExp('^' + WS + '+');
    var STRIP_END = new RegExp(WS + '+$');
    var WS_CHAR = new RegExp('^' + WS + '$');
    var PAIR_SHAPE = 'must be a JSON array of {"name": "...", "value": "..."} objects';
    var CODES_RULE = 'must be a comma-separated list of HTTP status codes from 100 to 599, for example 429,503';

    var cachedSchema = null;

    // ---------------------------------------------------------------- pure rules

    function strip(text) {
        return String(text).replace(STRIP_START, '').replace(STRIP_END, '');
    }

    function chars(text) { return Array.from(text); }

    function length(text) { return chars(text).length; }

    function fullMatch(pattern, text) {
        return new RegExp('^(?:' + pattern + ')$').test(text);
    }

    function indexOfWord(list, word) {
        var i;
        for (i = 0; i < list.length; i += 1) { if (list[i] === word) { return i; } }
        return -1;
    }

    // A value as the conditions read it: stripped, in the setting's case, blank meaning the default, a
    // flag as true or false.
    function normal(item, text) {
        var value = typeof text === 'string' ? strip(text) : '';
        if (item.kind === 'choice') {
            value = item['case'] === 'upper' ? value.toUpperCase() : value.toLowerCase();
        } else if (item.kind === 'flag') {
            value = value.toLowerCase();
            if (indexOfWord(TRUE_WORDS, value) >= 0) { value = 'true'; }
            else if (indexOfWord(FALSE_WORDS, value) >= 0) { value = 'false'; }
        }
        if (!value && item['default'] !== undefined && (item.kind === 'choice' || item.kind === 'flag')) {
            value = item['default'];
        }
        return value;
    }

    function byName(schema) {
        if (!schema.byName) {
            schema.byName = {};
            $.each(schema.settings, function (i, item) { schema.byName[item.name] = item; });
        }
        return schema.byName;
    }

    function holds(schema, conditions, values) {
        var found = true;
        $.each(conditions || {}, function (other, allowed) {
            var value = normal(byName(schema)[other], values[other]);
            if (indexOfWord(allowed, value) < 0) { found = false; }
        });
        return found;
    }

    // The names of the settings that apply to these values, in the form's order.
    function shownNames(schema, values) {
        var found = [];
        $.each(schema.settings, function (i, item) {
            if (holds(schema, item.when, values)) { found.push(item.name); }
        });
        return found;
    }

    function isRequired(schema, item, values) {
        return !!item.required || (!!item.required_when && holds(schema, item.required_when, values));
    }

    function pairsProblem(item, text) {
        var entries;
        try { entries = JSON.parse(text); } catch (error) { return PAIR_SHAPE; }
        if (!$.isArray(entries)) { return PAIR_SHAPE; }
        if (entries.length > item.max_entries) { return 'may hold at most ' + item.max_entries + ' entries'; }
        var i;
        for (i = 0; i < entries.length; i += 1) {
            var where = 'entry ' + (i + 1);
            var entry = entries[i];
            if (entry === null || typeof entry !== 'object' || $.isArray(entry) ||
                    Object.keys(entry).sort().join(',') !== 'name,value') {
                return where + ': ' + PAIR_SHAPE;
            }
            if (typeof entry.name !== 'string' || typeof entry.value !== 'string') {
                return where + ': "name" and "value" must both be text (put numbers in quotes)';
            }
            var name = strip(entry.name);
            var value = item.headers ? strip(entry.value) : entry.value;
            if (!name || length(name) > 256) { return where + ': the name must be 1 to 256 characters'; }
            if (length(value) > 8192) { return where + ': the value must be at most 8192 characters'; }
            if (/[\r\n\u0000]/.test(name)) { return where + ': the name must not contain a line break or NUL character'; }
            if (/[\r\n\u0000]/.test(value)) { return where + ': the value must not contain a line break or NUL character'; }
        }
        return '';
    }

    function codesProblem(item, text) {
        var parts = text.split(',');
        if (parts.length > item.max_entries) { return 'must list at most ' + item.max_entries + ' status codes'; }
        var i;
        for (i = 0; i < parts.length; i += 1) {
            var part = strip(parts[i]);
            if (!/^[0-9]{3}$/.test(part) || parseInt(part, 10) < 100 || parseInt(part, 10) > 599) { return CODES_RULE; }
            if (parseInt(part, 10) >= 200 && parseInt(part, 10) <= 299) {
                return 'a 2xx answer is never retried; remove ' + parseInt(part, 10);
            }
        }
        return '';
    }

    function namesProblem(item, text) {
        var names = text.split(',');
        if (names.length > item.max_entries) { return 'may hold at most ' + item.max_entries + ' names'; }
        var i;
        for (i = 0; i < names.length; i += 1) {
            var name = strip(names[i]);
            if (!name || length(name) > 256) {
                return 'name ' + (i + 1) + ' must be 1 to 256 characters, and the list has no empty name';
            }
            if (/[\u0000-\u001f\u007f]/.test(name)) { return 'name ' + (i + 1) + ' must not contain control characters'; }
        }
        return '';
    }

    function badChar(text, how, surrogate) {
        var found = false;
        $.each(chars(text), function (i, ch) {
            var code = ch.codePointAt(0);
            if (how !== 'none' && (code < 32 || code === 127)) { found = true; }
            if (how === 'c0c1' && code >= 127 && code <= 159) { found = true; }
            if (surrogate && code >= 0xD800 && code <= 0xDFFF) { found = true; }
        });
        return found;
    }

    function textProblem(item, text) {
        if (item.max_length && length(text) > item.max_length) { return item.length_message; }
        if (item.names_list) { return namesProblem(item, text); }
        if ((item.control || item.surrogate) && badChar(text, item.control || 'c0', !!item.surrogate)) {
            return item.control_message;
        }
        if (item.name_chars) {
            var bad = false;
            $.each(chars(text), function (i, ch) {
                var code = ch.codePointAt(0);
                if (WS_CHAR.test(ch) || ch === '=' || ch === '&' || code < 32 || (code >= 127 && code <= 159) ||
                        (code >= 0xD800 && code <= 0xDFFF)) { bad = true; }
            });
            if (bad) { return item.rule; }
        }
        if (item.dotted) {
            var empty = false;
            $.each(text.split('.'), function (i, part) { if (!part) { empty = true; } });
            if (empty) { return item.dotted_message; }
        }
        if (item.pattern && !fullMatch(item.pattern, text)) { return item.rule; }
        return '';
    }

    // The problem with one setting's text as a sentence that follows its name, or ''. Mirrors
    // restcollector_schema.check_value.
    function checkValue(schema, name, text, values) {
        var item = byName(schema)[name];
        var kind = item.kind;
        if (typeof text !== 'string') { return 'must be text'; }
        if (kind === 'textarea') {
            if (length(text) > item.max_length) { return item.length_message; }
            if (text.indexOf('\u0000') >= 0) { return item.nul_message; }
            return badChar(text, 'none', true) ? item.surrogate_message : '';
        }
        var value = strip(text);
        if (!value) {
            return isRequired(schema, item, values || {}) ? (item.required_message || 'is required') : '';
        }
        var number;
        if (kind === 'choice') {
            value = item['case'] === 'upper' ? value.toUpperCase() : value.toLowerCase();
            return indexOfWord(item.choices, value) >= 0 ? '' : item.rule;
        }
        if (kind === 'flag') {
            value = value.toLowerCase();
            return indexOfWord(TRUE_WORDS, value) >= 0 || indexOfWord(FALSE_WORDS, value) >= 0 ? '' : item.rule;
        }
        if (kind === 'whole') {
            if (!new RegExp('^[0-9]{1,' + (item.digits || 13) + '}$').test(value)) { return item.rule; }
            number = parseInt(value, 10);
            return number >= item.min && number <= item.max ? '' : item.rule;
        }
        if (kind === 'decimal') {
            if (!fullMatch(item.pattern, value)) { return item.rule; }
            number = parseFloat(value);
            return number >= item.min && number <= item.max ? '' : item.rule;
        }
        if (kind === 'pairs') { return pairsProblem(item, value); }
        if (kind === 'codes') { return codesProblem(item, value); }
        if (kind === 'json') {
            if (length(text) > item.max_length) { return item.length_message; }
            var parsed;
            try { parsed = JSON.parse(value); } catch (error) { return item.rule; }
            return item.json_shape === 'array' && !$.isArray(parsed) ? item.rule : '';
        }
        if (kind === 'url') {
            if (length(value) > item.max_length) { return item.length_message; }
            return value.slice(0, 8).toLowerCase() === 'https://' ? '' : item.rule;
        }
        if (kind === 'account' || kind === 'index') { return fullMatch(item.pattern, value) ? '' : item.rule; }
        return textProblem(item, value);
    }

    function nameProblem(schema, name, existing) {
        if (!name) { return 'is required'; }
        if (!fullMatch(schema.name.pattern, name)) { return schema.name.rule; }
        var lower = name.toLowerCase();
        var clash = false;
        $.each(existing || [], function (i, other) { if (other.toLowerCase() === lower) { clash = true; } });
        return clash ? 'A collector named "' + name + '" already exists.' : '';
    }

    // ---------------------------------------------------------------- loading the schema

    function loadSchema() {
        var done = $.Deferred();
        if (cachedSchema) { return done.resolve(cachedSchema).promise(); }
        $.ajax({ url: splunkUtil.make_url(SCHEMA_URL), type: 'GET', dataType: 'json', cache: false })
            .done(function (data) {
                if (!data || !$.isArray(data.settings) || !$.isArray(data.sections) || !data.name) {
                    done.reject();
                    return;
                }
                cachedSchema = data;
                done.resolve(data);
            }).fail(function () { done.reject(); });
        return done.promise();
    }

    // ---------------------------------------------------------------- the form

    function accountLabel(account, types) {
        var label = account.authentication;
        $.each(types || [], function (i, type) { if (type.id === account.authentication) { label = type.label; } });
        return account.name + ' (' + label + ')';
    }

    // options: $host, schema, mode ('add' | 'edit' | 'clone'), source (the collector being edited or
    // cloned: its name, its app and its settings), existing (the names in use), indexes, accounts
    // ({list, types, reload: function returning a promise}), onSaved(collector, created), onCancel().
    function open(options) {
        var schema = options.schema;
        var mode = options.mode;
        var source = options.source || null;
        var form = {
            schema: schema, mode: mode, name: mode === 'edit' ? source.name : '', values: {}, fields: Object.create(null),
            wrappers: Object.create(null), saving: false, initial: '', closed: false
        };
        $.each(schema.settings, function (i, item) {
            var stored = source && source.settings && typeof source.settings[item.name] === 'string'
                ? source.settings[item.name] : '';
            form.values[item.name] = stored;
        });
        var accounts = options.accounts || { list: [], types: [] };

        function snapshot() { return JSON.stringify([form.name, form.values]); }

        function fieldKey(name) { return name; }

        function showProblem(key, message) {
            var entry = form.fields[fieldKey(key)];
            if (!entry) { return; }
            entry.$error.text(message || '');
            entry.$control.attr('aria-invalid', message ? 'true' : 'false');
        }

        function problemFor(name) {
            if (name === 'name') {
                return mode === 'edit' ? '' : (function () {
                    var found = nameProblem(schema, form.name, options.existing);
                    // The server's wording for a bad name names the setting; a clash is a sentence.
                    return found && found.indexOf('A collector named') === 0 ? found : (found ? 'name: ' + found : '');
                }());
            }
            var found = checkValue(schema, name, form.values[name], form.values);
            return found ? name + ': ' + found : '';
        }

        function allProblems() {
            var found = {};
            var message = problemFor('name');
            if (message) { found.name = message; }
            $.each(shownNames(schema, form.values), function (i, name) {
                var problem = problemFor(name);
                if (problem) { found[name] = problem; }
            });
            return found;
        }

        // Shows or hides the settings of the types that are (not) chosen; never redraws a control, so
        // what was typed in a hidden setting is still there when its type is chosen again.
        function applyVisibility() {
            var shown = {};
            $.each(shownNames(schema, form.values), function (i, name) { shown[name] = true; });
            $.each(schema.settings, function (i, item) {
                var $wrap = form.wrappers[item.name];
                if (!$wrap) { return; }
                $wrap.prop('hidden', !shown[item.name]);
                $wrap.toggleClass('rc-hidden', !shown[item.name]);
            });
            $.each(schema.sections, function (i, section) {
                var any = false;
                $.each(schema.settings, function (j, item) { if (item.section === section.id && shown[item.name]) { any = true; } });
                var $set = form.sections[section.id];
                if ($set) { $set.prop('hidden', !any); $set.toggleClass('rc-hidden', !any); }
            });
        }

        // After a change: re-check the changed field, and any field already showing a problem (its
        // rule may have changed with the type), never the others.
        function changed(name) {
            applyVisibility();
            var shown = {};
            $.each(shownNames(schema, form.values), function (i, n) { shown[n] = true; });
            var key;
            for (key in form.fields) {
                if (form.fields[key] && (key === name || form.fields[key].$error.text())) {
                    showProblem(key, key === 'name' || shown[key] ? problemFor(key) : '');
                }
            }
            if (name === 'interval') { updateIntervalHint(); }
            if (name === 'index') { updateIndexWarning(); }
        }

        function field(name, labelText, $control, help, required, settingName) {
            var id = 'rc-f-' + name;
            var $field = el('div', 'rc-field').attr('data-field', name);
            var $label = el('label', 'rc-label', labelText).attr('for', id);
            if (settingName) { $label.append(el('code', 'rc-setting-name', settingName)); }
            if (required) { $label.append(el('span', 'rc-required', ' (required)')); }
            $control.attr('id', id).attr('aria-describedby', id + '-help ' + id + '-error');
            if (required) { $control.attr('aria-required', 'true'); }
            var $help = el('div', 'rc-help', help).attr('id', id + '-help');
            var $error = el('div', 'rc-field-error').attr('id', id + '-error');
            $field.append($label, $control, $help, $error);
            form.fields[name] = { $control: $control, $error: $error };
            form.wrappers[name] = $field;
            return $field;
        }

        function textControl(item) {
            var multi = item.kind === 'textarea' || item.kind === 'pairs' || item.kind === 'json';
            var $control = multi ? el('textarea', 'rc-input rc-textarea').attr('rows', item.kind === 'textarea' ? '4' : '5')
                : el('input', 'rc-input').attr('type', 'text');
            $control.attr('autocomplete', 'off').attr('spellcheck', 'false');
            if (item.default) { $control.attr('placeholder', item['default']); }
            $control.val(form.values[item.name]);
            $control.on('input', function () {
                form.values[item.name] = $control.val();
                changed(item.name);
            });
            return $control;
        }

        function flagControl(item) {
            var $box = el('input', 'rc-checkbox').attr('type', 'checkbox');
            var started = form.values[item.name];
            $box.prop('checked', normal(item, started) === 'true');
            $box.on('change', function () {
                // What was stored is kept while the box shows what it showed, so ticking and unticking
                // again leaves the form as it was.
                var word = $box.prop('checked') ? 'true' : 'false';
                form.values[item.name] = word === normal(item, started) ? started : word;
                changed(item.name);
            });
            return $box;
        }

        function choiceControl(item) {
            var $select = el('select', 'rc-input');
            var stored = strip(form.values[item.name] || '');
            var known = false;
            $.each(item.choices, function (i, word) {
                $select.append(el('option', null, word).attr('value', word));
                if (word === normal(item, stored)) { known = true; }
            });
            if (stored && !known) { $select.append(el('option', null, stored).attr('value', stored)); }
            $select.val(stored ? (known ? normal(item, stored) : stored) : item['default'] || item.choices[0]);
            $select.on('change input', function () {
                form.values[item.name] = $select.val();
                changed(item.name);
            });
            return $select;
        }

        function accountControl(item) {
            var $select = el('select', 'rc-input');
            function fill() {
                $select.empty();
                $select.append(el('option', null, 'None: no authentication').attr('value', ''));
                var held = strip(form.values.account || '');
                var found = !held;
                $.each(accounts.list, function (i, account) {
                    $select.append(el('option', null, accountLabel(account, accounts.types)).attr('value', account.name));
                    if (account.name === held) { found = true; }
                });
                if (!found) { $select.append(el('option', null, held + ' (not found)').attr('value', held)); }
                $select.val(held);
            }
            fill();
            $select.on('change input', function () {
                form.values.account = $select.val();
                changed('account');
            });
            form.fillAccounts = fill;
            return $select;
        }

        function indexControl(item) {
            var $control = textControl(item);
            var listId = 'rc-f-index-list';
            var $list = el('datalist').attr('id', listId);
            $.each(options.indexes || [], function (i, name) { $list.append(el('option').attr('value', name)); });
            $control.attr('list', listId);
            form.$indexList = $list;
            return $control;
        }

        function controlFor(item) {
            if (item.kind === 'flag') { return flagControl(item); }
            if (item.kind === 'choice') { return choiceControl(item); }
            if (item.kind === 'account') { return accountControl(item); }
            if (item.kind === 'index') { return indexControl(item); }
            return textControl(item);
        }

        function updateIntervalHint() {
            var text = strip(form.values.interval || '');
            var seconds = /^[0-9]{1,9}$/.test(text) ? parseInt(text, 10) : parseInt(schema.byName.interval['default'], 10);
            form.$intervalHint.text(seconds > 0 ? common.intervalText(seconds) : '');
        }

        function updateIndexWarning() {
            var name = strip(form.values.index || '');
            var known = !name || !(options.indexes || []).length || indexOfWord(options.indexes, name) >= 0;
            form.$indexWarning.text(known ? '' : NO_INDEX);
        }

        function dirty() { return !form.closed && snapshot() !== form.initial; }

        // A refused save is said beside Save, where the person who pressed it is (the form is long), and beside
        // the field it names.
        function showServerError(text) {
            form.$saveError.text(text);
            var match = /^([A-Za-z_][A-Za-z0-9_.-]*):/.exec(text);
            if (match && form.fields[match[1]]) { showProblem(match[1], text); }
        }

        function clearProblems() {
            form.$error.text('');
            form.$saveError.text('');
            $.each(form.fields, function (key) { showProblem(key, ''); });
        }

        function requestBody() {
            var settings = {};
            $.each(shownNames(schema, form.values), function (i, name) { settings[name] = form.values[name] || ''; });
            var body = { action: mode === 'edit' ? 'update' : 'create', name: form.name, settings: settings };
            return body;
        }

        function close() {
            form.closed = true;
            form.$view.remove();
        }

        function cancel() {
            if (form.saving) { return; }
            if (dirty() && !window.confirm(DISCARD)) { return; }
            close();
            options.onCancel();
        }

        function save() {
            if (form.saving || form.closed) { return; }
            clearProblems();
            options.live.clear();
            var found = allProblems();
            var keys = [];
            $.each(found, function (key) { keys.push(key); });
            if (keys.length) {
                $.each(found, function (key, message) { showProblem(key, message); });
                form.$error.text('The collector was not saved: ' + (keys.length === 1 ? 'one field needs' : keys.length +
                    ' fields need') + ' attention. Each is marked below.');
                // The first in the form's order, not in the order the problems were found.
                var first = keys[0];
                $.each(schema.settings, function (i, item) { if (found[item.name] && keys.indexOf(first) > keys.indexOf(item.name)) { first = item.name; } });
                if (found.name) { first = 'name'; }
                if (form.fields[first]) { form.fields[first].$control.focus(); }
                return;
            }
            form.saving = true;
            form.$save.prop('disabled', true);
            options.live.status('Saving the collector...');
            common.request('POST', 'collectors', requestBody()).done(function (body) {
                form.saving = false;
                var created = mode !== 'edit';
                close();
                options.onSaved(body && body.collector ? body.collector : null, created, form.name);
            }).fail(function (xhr) {
                form.saving = false;
                form.$save.prop('disabled', false);
                options.live.status('');
                showServerError(common.errorText(xhr));
                form.$saveError.attr('tabindex', '-1').focus();
            });
        }

        // ------------------------------------------------------------ drawing

        form.$view = el('div', 'rc-form rc-collector-form').attr('data-mode', mode);
        var title = mode === 'edit' ? 'Edit the collector "' + source.name + '"'
            : (mode === 'clone' ? 'Clone the collector "' + source.name + '"' : 'Add a collector');
        form.$title = el('h3', 'rc-form-title', title).attr('tabindex', '-1');
        form.$error = el('div', 'rc-form-error').attr('role', 'alert');
        form.$view.append(form.$title, form.$error);
        form.sections = Object.create(null);

        $.each(schema.sections, function (i, section) {
            var $set = el('fieldset', 'rc-section').attr('data-section', section.id);
            $set.append(el('legend', 'rc-legend', section.label));
            $set.append(el('p', 'rc-section-help', section.help));
            if (section.id === 'general') {
                var $name;
                if (mode === 'edit') {
                    $name = el('input', 'rc-input').attr('type', 'text').attr('readonly', 'readonly').val(form.name);
                    $set.append(field('name', 'Name', $name, NAME_FIXED, false));
                } else {
                    $name = el('input', 'rc-input').attr('type', 'text').attr('autocomplete', 'off')
                        .attr('spellcheck', 'false').attr('maxlength', String(schema.name.max_length));
                    $name.on('input', function () {
                        form.name = $name.val();
                        changed('name');
                    });
                    $set.append(field('name', 'Name', $name, 'The name of the collector. It cannot be changed later; ' +
                        'it ' + schema.name.rule + '.', true));
                }
            }
            form.sections[section.id] = $set;
            $.each(schema.settings, function (j, item) {
                if (item.section !== section.id) { return; }
                var $control = controlFor(item);
                var $field = field(item.name, item.label, $control, item.help, isRequired(schema, item, {}) && !!item.required,
                    item.name);
                if (item.name === 'interval') {
                    form.$intervalHint = el('div', 'rc-hint');
                    $field.append(form.$intervalHint);
                }
                if (item.name === 'index') {
                    form.$indexWarning = el('div', 'rc-field-warn').attr('role', 'status');
                    $field.append(form.$indexWarning, form.$indexList);
                }
                if (item.name === 'account') {
                    var $tools = el('div', 'rc-account-tools');
                    var $reload = common.button('rc-reload-accounts', 'Reload', 'Reload the list of accounts', 'reload-accounts');
                    $reload.on('click', function () {
                        if (!accounts.reload) { return; }
                        accounts.reload().done(function (fresh) {
                            accounts.list = fresh.list;
                            accounts.types = fresh.types;
                            form.fillAccounts();
                            options.live.status('The list of accounts was reloaded.');
                        }).fail(function () {
                            options.live.alert('The accounts could not be loaded. Try again.');
                        });
                    });
                    var $add = el('a', 'rc-button rc-add-account', 'Add an account')
                        .attr('href', splunkUtil.make_url('/app/restcollector/configuration#accounts'))
                        .attr('target', '_blank').attr('rel', 'noopener');
                    $tools.append($add, $reload);
                    $field.append($tools);
                }
                $set.append($field);
            });
            form.$view.append($set);
        });

        var $buttons = el('div', 'rc-form-buttons');
        form.$saveError = el('div', 'rc-save-error').attr('role', 'alert');
        form.$save = common.button('rc-primary rc-save', 'Save', null, 'save');
        var $cancel = common.button('rc-cancel', 'Cancel', null, 'cancel');
        form.$save.on('click', save);
        $cancel.on('click', cancel);
        $buttons.append(form.$saveError, form.$save, $cancel);
        form.$view.append($buttons);

        options.$host.append(form.$view);
        applyVisibility();
        updateIntervalHint();
        updateIndexWarning();
        form.initial = snapshot();
        form.$title.focus();

        return {
            dirty: dirty,
            cancel: cancel,
            destroy: function () { if (!form.closed) { close(); } },
            isSaving: function () { return form.saving; }
        };
    }

    // What a person who may not change collectors sees: the values the list already shows. Never the URL's path,
    // parameters, headers or body (a query or header can hold a key).
    function openReadOnly(options) {
        var row = options.row;
        var $view = el('div', 'rc-form rc-collector-form rc-collector-readonly');
        $view.append(el('h3', 'rc-form-title', 'The collector "' + row.name + '"').attr('tabindex', '-1'));
        $view.append(el('p', 'rc-note rc-on', options.note));
        var $list = el('dl', 'rc-facts');
        var facts = [['Name', row.name], ['Host', row.host || 'Not set'], ['Schedule', common.intervalText(row.interval)],
            ['Index', row.index || 'default'], ['Source type', row.sourcetype || 'restcollector'],
            ['Account', row.account || 'None']];
        $.each(facts, function (i, pair) {
            $list.append(el('dt', null, pair[0]), el('dd', null, pair[1]));
        });
        $view.append($list);
        var $back = common.button('rc-cancel', 'Back', 'Back to the list of collectors', 'cancel');
        $back.on('click', function () { $view.remove(); options.onCancel(); });
        $view.append(el('div', 'rc-form-buttons').append($back));
        options.$host.append($view);
        $view.find('.rc-form-title').focus();
        return { dirty: function () { return false; }, cancel: function () {}, destroy: function () { $view.remove(); }, isSaving: function () { return false; } };
    }

    return {
        DISCARD: DISCARD,
        LOAD_FAILED: LOAD_FAILED,
        loadSchema: loadSchema,
        open: open,
        openReadOnly: openReadOnly,
        strip: strip,
        checkValue: checkValue,
        shownNames: shownNames,
        nameProblem: nameProblem
    };
});
