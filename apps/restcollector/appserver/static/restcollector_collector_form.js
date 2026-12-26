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
 * Each section's heading is a button that closes and opens it. Every section starts open and nothing
 * remembers what was closed once the form is gone. A problem reported in a closed section (by Save, Test,
 * the server or the JSON) opens it, so no message points at a field nobody can see; typing never does, so
 * the page does not move under the person.
 *
 * Nothing secret is on this form: the collector names an account, and the account holds the
 * credentials. Every name and value shown is inserted with text(), val() or attr(), never as HTML.
 *
 * "Configure as JSON" is a second view of the same state: { "name", "settings" } with the settings
 * the chosen types use. It is read with JSON.parse only, after a size check, and every key and value
 * is checked against the schema and with checkValue before anything is sent; the server checks the
 * same request again. A secret is never in it for the same reason it is not on the form: the
 * account holds it.
 *
 * The Test run section (restcollector_test_panel.js) sits under both views and runs the settings as they
 * are, saved or not, through the test endpoint. It is part of this form, so it is there only for the users
 * the Inputs page opens this form for (those who may change collectors). Testing neither saves nor changes
 * the form: Earliest and Latest are not settings, and a test makes the form no more "changed" than it was.
 *
 * No build step: it runs as shipped, in the browsers Splunk Web supports (it uses Array.from and
 * codePointAt to count characters as the server does). The pure functions (strip, checkValue,
 * shownNames, toDocument, readDocument) touch no browser API, so a test can run them in Node.
 */
define('restcollector_collector_form', ['jquery', 'splunk.util', 'restcollector_common', 'restcollector_test_panel'], function ($, splunkUtil, common, testPanel) {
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

    // The server's own cap on a save (restcollector_collectorscore.MAX_SAVE_BYTES); the browser refuses
    // earlier so that nothing huge is parsed, and the server stays the authority.
    var MAX_JSON_BYTES = 4 * 1024 * 1024;
    var DOC_SHAPE = 'The JSON must be an object with "name" and "settings".';
    var SETTINGS_SHAPE = 'must be an object of setting names and values.';
    var SWITCH_REFUSED = 'The form was not shown: the JSON needs attention. Fix the JSON to go back to the form.';
    var SAVE_REFUSED = 'The collector was not saved: the JSON needs attention. Each problem is listed below.';
    var TEST_JSON_REFUSED = 'The test did not run: the JSON needs attention. Each problem is listed below.';
    var JSON_HELP = 'The same settings as the form, as JSON: "name" and "settings", with the settings the chosen types ' +
        'use. Values are text, so put numbers in quotes; lists of headers and parameters are JSON arrays. A setting you ' +
        'leave out is blank, and a blank one uses its default where it has one. The account holds the credentials, so ' +
        'no secret appears here. Save checks the JSON first.';
    var DEFAULTS_TITLE = 'What a blank means for these settings:';
    var MAX_SHOWN = 20;
    // A list or object nested deeper than this stays text (and is refused when typed): pretty-printing a deep one
    // would write a line for every level, each indented by it.
    var MAX_DEPTH = 64;
    var UNSTORABLE = 'holds a character that cannot be stored (a NUL or an unpaired surrogate); remove it.';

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
            if (item.name_pattern && !fullMatch(item.name_pattern, name)) { return where + ': ' + item.name_rule; }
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

    // ---------------------------------------------------------------- the JSON view (pure)

    function hasOwn(object, key) { return Object.prototype.hasOwnProperty.call(object, key); }

    function plain(value) { return value !== null && typeof value === 'object' && !$.isArray(value); }

    function withCommas(number) { return String(number).replace(/\B(?=(\d{3})+(?!\d))/g, ','); }

    // The bytes the text takes as UTF-8 (a lone surrogate counts three, as the encoder sends U+FFFD for it).
    // Counted by code unit so a huge text is not copied.
    function utf8Bytes(text) {
        var total = 0;
        var i;
        for (i = 0; i < text.length; i += 1) {
            var code = text.charCodeAt(i);
            if (code < 0x80) { total += 1; }
            else if (code < 0x800) { total += 2; }
            else if (code >= 0xD800 && code <= 0xDBFF && i + 1 < text.length &&
                    text.charCodeAt(i + 1) >= 0xDC00 && text.charCodeAt(i + 1) <= 0xDFFF) {
                total += 4;
                i += 1;
            } else { total += 3; }
        }
        return total;
    }

    // A NUL or an unpaired surrogate: what the server refuses to store.
    function unstorable(text) {
        var i;
        for (i = 0; i < text.length; i += 1) {
            var code = text.charCodeAt(i);
            if (code === 0) { return true; }
            if (code >= 0xD800 && code <= 0xDBFF) {
                var next = text.charCodeAt(i + 1);
                if (next >= 0xDC00 && next <= 0xDFFF) { i += 1; } else { return true; }
            } else if (code >= 0xDC00 && code <= 0xDFFF) { return true; }
        }
        return false;
    }

    // A key from outside as it may be shown in a message: cut, with control characters, line separators and
    // unpaired surrogates replaced by '?', so that a crafted key cannot break the line or hide in it.
    function safeKey(key) {
        var shown = Array.from(String(key).slice(0, 200)).slice(0, 64).map(function (ch) {
            var code = ch.codePointAt(0);
            var bad = code < 32 || (code >= 127 && code <= 159) || code === 0x2028 || code === 0x2029 ||
                (code >= 0xD800 && code <= 0xDFFF);
            return bad ? '?' : ch;
        }).join('');
        return shown + (length(String(key)) > 64 ? '...' : '');
    }

    // Whether a parsed value nests deeper than MAX_DEPTH. Walks with its own stack, so no depth can overflow it.
    function tooDeep(value) {
        var stack = [[value, 1]];
        while (stack.length) {
            var top = stack.pop();
            var node = top[0];
            if (node !== null && typeof node === 'object') {
                if (top[1] > MAX_DEPTH) { return true; }
                var keys = Object.keys(node);
                var i;
                for (i = 0; i < keys.length; i += 1) { stack.push([node[keys[i]], top[1] + 1]); }
            }
        }
        return false;
    }

    function isNative(item) { return item.kind === 'pairs' || item.kind === 'json'; }

    // A setting's stored text as the document shows it: a list or object as native JSON, anything else
    // (including text that is not JSON, or JSON text that is a string or a number) as the text itself.
    function documentValue(item, text) {
        if (!isNative(item) || !text) { return text; }
        var parsed;
        try { parsed = JSON.parse(text); } catch (error) { return text; }
        // Too deep to be written back as JSON: shown as the text it is.
        return parsed !== null && typeof parsed === 'object' && !tooDeep(parsed) ? parsed : text;
    }

    // The document of a collector: its name and every setting the chosen types use, in the form's order.
    function toDocument(schema, name, values, textOnly) {
        var settings = {};
        $.each(shownNames(schema, values), function (i, key) {
            var text = typeof values[key] === 'string' ? values[key] : '';
            settings[key] = textOnly ? text : documentValue(byName(schema)[key], text);
        });
        return { name: name, settings: settings };
    }

    // "pagination_type is offset_limit", "a is x and b is y or z": when a setting applies.
    function whenText(item) {
        var parts = [];
        $.each(item.when || {}, function (other, allowed) { parts.push(other + ' is ' + allowed.join(' or ')); });
        return parts.join(' and ');
    }

    function whenNames(item) {
        var names = [];
        $.each(item.when || {}, function (other) { names.push(other); });
        return names.join(' or ');
    }

    // Reads the text of the JSON view. options: mode ('add' | 'edit' | 'clone'), fixedName (an edit's name),
    // existing (the names in use), loaded (the values the text was built from: a list or object that is
    // unchanged keeps its stored text byte for byte). Returns {name, values, problems}: values holds every
    // setting of the schema as text (a setting the JSON leaves out is blank, its default), and each problem is
    // {key, message, text, value}: `text` is the line to show, `value` is true for a problem with the value
    // of a setting that was read (the form can show it beside the field) and false for one that stops the
    // reading (the text is not JSON, a key is unknown, a value is not text).
    function readDocument(schema, text, options) {
        var problems = [];
        var values = {};
        var result = { name: options.mode === 'edit' ? options.fixedName : '', values: values, problems: problems };
        $.each(schema.settings, function (i, item) { values[item.name] = ''; });

        function add(path, message, key, isValue) {
            problems.push({ key: key || '', message: message, text: path ? path + ': ' + message : message, value: !!isValue });
        }

        try {
            if (typeof text !== 'string') { add('', DOC_SHAPE); return result; }
            var bytes = utf8Bytes(text);
            if (bytes > MAX_JSON_BYTES) {
                add('', 'The JSON is ' + withCommas(bytes) + ' bytes; at most ' + withCommas(MAX_JSON_BYTES) +
                    ' are accepted. Shorten its values.');
                return result;
            }
            var parsed;
            try { parsed = JSON.parse(text); } catch (error) {
                add('', 'The JSON could not be read: ' + String(error && error.message ? error.message : error));
                return result;
            }
            if (!plain(parsed)) { add('', DOC_SHAPE); return result; }
            $.each(Object.keys(parsed), function (i, key) {
                if (key !== 'name' && key !== 'settings') {
                    add(safeKey(key), 'is not accepted: the JSON holds only "name" and "settings".');
                }
            });
            var nameBad = false;
            if (hasOwn(parsed, 'name')) {
                if (typeof parsed.name !== 'string') { add('name', 'must be text'); nameBad = true; }
                else if (unstorable(parsed.name)) { add('name', UNSTORABLE); nameBad = true; }
                else if (options.mode === 'edit') {
                    if (parsed.name !== options.fixedName) { add('name', NAME_FIXED); }
                } else { result.name = parsed.name; }
            }
            if (!hasOwn(parsed, 'settings') || !plain(parsed.settings)) {
                add('settings', SETTINGS_SHAPE);
                return result;
            }
            var given = Object.keys(parsed.settings);
            var bad = {};
            $.each(given, function (i, key) {
                var path = 'settings.' + safeKey(key);
                if (!hasOwn(byName(schema), key)) { add(path, 'is not a setting of a collector.'); return; }
                var item = byName(schema)[key];
                var value = parsed.settings[key];
                var asText = value;
                if (typeof value !== 'string') {
                    if (isNative(item) && value !== null && typeof value === 'object') {
                        if (tooDeep(value)) {
                            add(path, 'is nested too deeply (at most ' + MAX_DEPTH + ' levels).');
                            bad[key] = true;
                            return;
                        }
                        var kept = options.loaded && typeof options.loaded[key] === 'string' ? options.loaded[key] : '';
                        try {
                            var now = JSON.stringify(value);
                            // Unchanged since it was shown: its stored text, not a re-serialised copy.
                            asText = JSON.stringify(documentValue(item, kept)) === now ? kept : now;
                        } catch (error) {
                            add(path, 'is nested too deeply.');
                            bad[key] = true;
                            return;
                        }
                    } else {
                        add(path, isNative(item) ? 'must be text or a JSON array or object.'
                            : 'must be text: put the value in quotes' + (item['default'] ? ', for example "' + item['default'] + '"' : '') + '.');
                        bad[key] = true;
                        return;
                    }
                } else if (unstorable(value)) {
                    add(path, UNSTORABLE);
                    bad[key] = true;
                    return;
                }
                values[key] = asText;
            });
            // What the chosen types do not use is refused, not dropped, unless it is blank (a blank carries nothing).
            var shown = {};
            $.each(shownNames(schema, values), function (i, key) { shown[key] = true; });
            $.each(given, function (i, key) {
                if (!hasOwn(byName(schema), key) || bad[key] || shown[key] || strip(values[key]) === '') { return; }
                var item = byName(schema)[key];
                add('settings.' + safeKey(key), 'is not used with these settings; it applies when ' + whenText(item) +
                    '. Remove it, or change ' + whenNames(item) + '.');
                bad[key] = true;
                values[key] = '';
            });
            // An edit's name is fixed (checked above); a new collector needs a valid one that is not in use.
            if (options.mode !== 'edit' && !nameBad) {
                var named = nameProblem(schema, result.name, options.existing);
                if (named) { add(named.indexOf('A collector named') === 0 ? '' : 'name', named, 'name', true); }
            }
            $.each(shownNames(schema, values), function (i, key) {
                if (bad[key]) { return; }
                var found = checkValue(schema, key, values[key], values);
                if (found) { add('settings.' + key, found, key, true); }
            });
        } catch (error) {
            add('', 'The JSON could not be checked: ' + String(error && error.message ? error.message : error));
        }
        return result;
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
            wrappers: Object.create(null), refreshers: Object.create(null), saving: false, initial: '', closed: false,
            // jsonBuilt: the JSON as first shown (for "was it edited"); jsonHeld: the JSON the form's state came from or was
            // written to (for "is there anything to read").
            view: 'form', jsonBuilt: '', jsonHeld: '', jsonValues: null
        };
        $.each(schema.settings, function (i, item) {
            var stored = source && source.settings && typeof source.settings[item.name] === 'string'
                ? source.settings[item.name] : '';
            form.values[item.name] = stored;
        });
        var accounts = options.accounts || { list: [], types: [] };

        function snapshot() { return JSON.stringify([form.name, form.values]); }

        function fieldKey(name) { return name; }

        // Closing hides a section's fields only (never the heading or its one-line help) and changes no value.
        function setExpanded(id, open) {
            var part = form.disclosures[id];
            if (!part) { return; }
            part.$toggle.attr('aria-expanded', open ? 'true' : 'false');
            if (open) { part.$body.removeAttr('hidden'); } else { part.$body.attr('hidden', 'hidden'); }
        }

        // Opens the section a setting is in, before its problem is shown or focused.
        function reveal(key) {
            var item = key === 'name' ? { section: 'general' } : byName(schema)[key];
            if (item) { setExpanded(item.section, true); }
        }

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

        function anyMarked(except) {
            var found = false;
            $.each(form.fields, function (key, entry) { if (entry && key !== except && entry.$error.text()) { found = true; } });
            return found;
        }

        // Called where marks are taken away (a Save of the form marks again whatever is still wrong). The sentence
        // above the form only ever points at the marked fields, so it goes with the last mark. A test does not ask
        // for the name, so a mark there does not keep the sentence of a refused test.
        function marksSettled() {
            if (!anyMarked()) { form.$error.text(''); }
            if (form.test && !anyMarked('name')) { form.test.refusalMended('settings'); }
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
            marksSettled();
            if (name === 'interval') { updateIntervalHint(); }
            if (name === 'index') { updateIndexWarning(); }
            if (form.test) { form.test.markChanged(); }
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
            form.refreshers[item.name] = function () { $control.val(form.values[item.name]); };
            return $control;
        }

        function flagControl(item) {
            var $box = el('input', 'rc-checkbox').attr('type', 'checkbox');
            var started = form.values[item.name];
            $box.prop('checked', normal(item, started) === 'true');
            form.refreshers[item.name] = function () {
                started = form.values[item.name];
                $box.prop('checked', normal(item, started) === 'true');
            };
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
            // The stored word, even one the schema does not list, stays an option, so it is not lost on save.
            // A list with no default (the verbs) also has an empty choice, so that it shows what will be saved
            // while nothing is chosen. It stays once a word is picked, so the pick can be undone.
            function fill() {
                var stored = strip(form.values[item.name] || '');
                var known = false;
                $select.empty();
                if (item['default'] === undefined) {
                    $select.append(el('option', null, 'Choose a ' + item.label.toLowerCase()).attr('value', ''));
                }
                $.each(item.choices, function (i, word) {
                    $select.append(el('option', null, word).attr('value', word));
                    if (word === normal(item, stored)) { known = true; }
                });
                if (stored && !known) { $select.append(el('option', null, stored).attr('value', stored)); }
                $select.val(stored ? (known ? normal(item, stored) : stored) : item['default'] || '');
            }
            fill();
            form.refreshers[item.name] = fill;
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
            form.refreshers[item.name] = fill;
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

        // Typing in the JSON that has not been read yet counts too: Cancel and leaving by address ask first.
        function dirty() {
            if (form.closed) { return false; }
            return snapshot() !== form.initial || (form.view === 'json' && form.$json.val() !== form.jsonBuilt);
        }

        // A refused save is said beside Save, where the person who pressed it is (the form is long), and beside
        // the field it names.
        function showServerError(text) {
            form.$saveError.text(text);
            var match = /^([A-Za-z_][A-Za-z0-9_.-]*):/.exec(text);
            if (match && form.fields[match[1]]) {
                reveal(match[1]);
                showProblem(match[1], text);
            }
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

        // ---------------------------------------------------------- the JSON view

        // A form list with a default shows that word while the setting is blank; the JSON shows only "". So each
        // default is named beside it, from the settings file, and all of them: the JSON can be edited to another
        // type while this is on the screen. A list with no default (the verbs, whose form list shows an empty
        // choice) is left out: a blank one there is refused.
        function choiceDefaults() {
            var $list = el('ul', 'rc-json-default-list').attr('aria-labelledby', 'rc-json-defaults-title');
            $.each(schema.settings, function (i, item) {
                if (item.kind === 'choice' && item['default'] !== undefined) {
                    $list.append(el('li').append(el('code', 'rc-setting-name', item.name),
                        el('span', null, ': ' + item['default'])));
                }
            });
            return el('div', 'rc-json-defaults').attr('id', 'rc-json-defaults')
                .append(el('p', null, DEFAULTS_TITLE).attr('id', 'rc-json-defaults-title'), $list);
        }

        function readJson() {
            return readDocument(schema, form.$json.val(), {
                mode: mode, fixedName: form.name, existing: options.existing, loaded: form.jsonValues
            });
        }

        // A refused test's sentence points at this list, so it goes when the list does.
        function clearJsonProblems() {
            form.$jsonError.empty();
            form.$json.attr('aria-invalid', 'false');
            if (form.test) { form.test.refusalMended('json'); }
        }

        // The problems of the text, one line each (the first MAX_SHOWN), said where the person is looking.
        function showJsonProblems(summary, problems) {
            var $list = el('ul', 'rc-json-problems');
            $.each(problems.slice(0, MAX_SHOWN), function (i, found) { $list.append(el('li', null, found.text)); });
            if (problems.length > MAX_SHOWN) { $list.append(el('li', null, 'and ' + (problems.length - MAX_SHOWN) + ' more')); }
            clearJsonProblems();
            form.$jsonError.append(el('p', 'rc-json-summary', summary), $list);
            form.$json.attr('aria-invalid', 'true');
            form.$jsonError.attr('tabindex', '-1').focus();
        }

        function stopping(problems) {
            return $.grep(problems, function (found) { return !found.value; });
        }

        // Puts what the JSON says into the form's state and its controls (no save).
        function applyDocument(result) {
            if (mode !== 'edit') {
                form.name = result.name;
                form.$name.val(form.name);
            }
            $.each(schema.settings, function (i, item) { form.values[item.name] = result.values[item.name]; });
            $.each(schema.settings, function (i, item) {
                if (form.refreshers[item.name]) { form.refreshers[item.name](); }
            });
            applyVisibility();
            updateIntervalHint();
            updateIndexWarning();
        }

        function showJson() {
            var kept = {};
            $.each(schema.settings, function (i, item) { kept[item.name] = form.values[item.name]; });
            form.jsonValues = kept;
            try {
                form.jsonBuilt = JSON.stringify(toDocument(schema, form.name, form.values), null, 2);
            } catch (error) {
                // A stored list nested too deeply to write back (RangeError): every value as the text it is.
                form.jsonBuilt = JSON.stringify(toDocument(schema, form.name, form.values, true), null, 2);
            }
            form.$json.val(form.jsonBuilt);
            form.jsonHeld = form.$json.val();
            clearJsonProblems();
        }

        // Leaves the JSON for the form: refused (false) when the text cannot be read; otherwise what it says is
        // in the form, with each value problem marked at its field as if it had been typed.
        function leaveJson() {
            if (form.$json.val() === form.jsonHeld) {
                clearJsonProblems();
                return true;
            }
            var result = readJson();
            if (stopping(result.problems).length) {
                showJsonProblems(SWITCH_REFUSED, result.problems);
                return false;
            }
            clearJsonProblems();
            clearProblems();
            applyDocument(result);
            // Said above the form too: a marked field can be far below the tabs, out of sight.
            var marked = 0;
            $.each(allProblems(), function (key, message) {
                reveal(key);
                showProblem(key, message);
                marked += 1;
            });
            marksSettled();
            if (marked) {
                form.$error.text('The JSON is in the form but not saved: ' + (marked === 1 ? 'one field needs' : marked +
                    ' fields need') + ' attention. Each is marked below.');
            }
            return true;
        }

        function setView(id, focusTab) {
            form.view = id;
            $.each(['form', 'json'], function (i, view) {
                var on = view === id;
                form.$tabs[view].attr('aria-selected', on ? 'true' : 'false').attr('tabindex', on ? '0' : '-1')
                    .toggleClass('rc-tab-on', on);
                if (on) { form.$panels[view].removeAttr('hidden'); } else { form.$panels[view].attr('hidden', 'hidden'); }
            });
            if (focusTab) { form.$tabs[id].focus(); }
        }

        function selectView(id, focusTab) {
            if (form.saving || form.closed) { return; }
            if (id === form.view) {
                if (focusTab) { form.$tabs[id].focus(); }
                return;
            }
            if (id === 'json') { showJson(); } else if (!leaveJson()) { return; }
            setView(id, focusTab);
        }

        function onViewKey(event) {
            var key = event.key;
            var which = event.which;
            var next = null;
            if (key === 'ArrowRight' || which === 39 || key === 'End' || which === 35) { next = 'json'; }
            else if (key === 'ArrowLeft' || which === 37 || key === 'Home' || which === 36) { next = 'form'; }
            if (next === null) { return; }
            event.preventDefault();
            selectView(next, true);
        }

        function close() {
            form.closed = true;
            if (form.test) { form.test.destroy(); }
            form.$view.remove();
        }

        function cancel() {
            if (form.saving) { return; }
            if (dirty() && !window.confirm(DISCARD)) { return; }
            close();
            options.onCancel();
        }

        // Marks each problem at its field and focuses the first, in the form's order (the name first). Returns how
        // many there were.
        function markFound(found) {
            var keys = [];
            $.each(found, function (key, message) {
                reveal(key);
                showProblem(key, message);
                keys.push(key);
            });
            if (!keys.length) { return 0; }
            var first = keys[0];
            $.each(schema.settings, function (i, item) { if (found[item.name] && keys.indexOf(first) > keys.indexOf(item.name)) { first = item.name; } });
            if (found.name) { first = 'name'; }
            if (form.fields[first]) { form.fields[first].$control.focus(); }
            return keys.length;
        }

        function attention(count) {
            return count === 1 ? 'one field needs' : count + ' fields need';
        }

        // What a test sends: {body: {settings, name?}} from the form or, in the JSON view, from what the JSON says (read
        // and checked as Save does, but the form is left as it is); or {refused: sentence} after the problems are shown,
        // with pointsAt: what the sentence points at, the marked fields ('settings') or the JSON's list ('json').
        // A name is not needed to test: an unsaved collector is tested from its settings alone.
        function testRequest() {
            var values = form.values;
            if (form.view === 'json') {
                var result = readJson();
                var blocking = $.grep(result.problems, function (found) {
                    return found.key !== 'name' && found.text.indexOf('name: ') !== 0;
                });
                if (blocking.length) {
                    showJsonProblems(TEST_JSON_REFUSED, blocking);
                    return { refused: 'The test did not run: the JSON needs attention.', pointsAt: 'json' };
                }
                clearJsonProblems();
                values = result.values;
            } else {
                var found = allProblems();
                delete found.name;
                var count = markFound(found);
                if (count) {
                    return { refused: 'The test did not run: ' + attention(count) + ' attention. Each is marked below.', pointsAt: 'settings' };
                }
            }
            var settings = {};
            $.each(shownNames(schema, values), function (i, name) { settings[name] = values[name] || ''; });
            var body = { settings: settings };
            // Only a saved collector has a name the server can read its checkpoint and saved state under.
            if (mode === 'edit') { body.name = form.name; }
            // The account that is tested (the JSON's, in the JSON view), so a message can name it.
            return { body: body, account: strip(values.account || '') };
        }

        function save() {
            if (form.saving || form.closed) { return; }
            clearProblems();
            options.live.clear();
            var found = {};
            if (form.view === 'json') {
                // The JSON is the form here: read and checked as a whole (the name and every shown setting)
                // before anything is sent, then put into the form's state as what is saved.
                marksSettled();
                var result = readJson();
                if (result.problems.length) {
                    showJsonProblems(SAVE_REFUSED, result.problems);
                    return;
                }
                clearJsonProblems();
                if (form.$json.val() !== form.jsonHeld) {
                    applyDocument(result);
                    // Also when the server then refuses it: going back to the text first shown is a change to read.
                    form.jsonHeld = form.$json.val();
                }
            } else {
                found = allProblems();
            }
            var count = markFound(found);
            if (count) {
                form.$error.text('The collector was not saved: ' + attention(count) + ' attention. Each is marked below.');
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
        form.disclosures = Object.create(null);

        // Two views of one state: the form, and the same settings as JSON.
        form.$tabs = {};
        form.$panels = {};
        var $views = el('div', 'rc-tablist').attr('role', 'tablist').attr('aria-label', 'View of the collector');
        $.each([['form', 'Form'], ['json', 'Configure as JSON']], function (i, pair) {
            form.$tabs[pair[0]] = el('button', 'rc-tab', pair[1]).attr('type', 'button').attr('role', 'tab')
                .attr('id', 'rc-view-' + pair[0]).attr('aria-controls', 'rc-viewpanel-' + pair[0])
                .attr('data-fid', 'view:' + pair[0]);
            form.$tabs[pair[0]].on('click', function () { selectView(pair[0], false); });
            form.$panels[pair[0]] = el('div', 'rc-view-panel').attr('role', 'tabpanel')
                .attr('id', 'rc-viewpanel-' + pair[0]).attr('aria-labelledby', 'rc-view-' + pair[0]);
            $views.append(form.$tabs[pair[0]]);
        });
        $views.on('keydown', onViewKey);
        form.$view.append($views, form.$panels.form, form.$panels.json);
        form.$testHost = el('div', 'rc-test-host');
        form.$view.append(form.$testHost);

        $.each(schema.sections, function (i, section) {
            var $set = el('fieldset', 'rc-section').attr('data-section', section.id);
            var bodyId = 'rc-s-' + section.id;
            var $toggle = el('button', 'rc-section-toggle', section.label).attr('type', 'button')
                .attr('aria-expanded', 'true').attr('aria-controls', bodyId)
                .attr('aria-describedby', bodyId + '-help').attr('data-fid', 'section:' + section.id);
            var $body = el('div', 'rc-section-body').attr('id', bodyId);
            $toggle.on('click', function () { setExpanded(section.id, $toggle.attr('aria-expanded') !== 'true'); });
            $set.append(el('legend', 'rc-legend').append($toggle));
            $set.append(el('p', 'rc-section-help', section.help).attr('id', bodyId + '-help'), $body);
            form.disclosures[section.id] = { $toggle: $toggle, $body: $body };
            if (section.id === 'general') {
                var $name;
                if (mode === 'edit') {
                    $name = el('input', 'rc-input').attr('type', 'text').attr('readonly', 'readonly').val(form.name);
                    form.$name = $name;
                    $body.append(field('name', 'Name', $name, NAME_FIXED, false));
                } else {
                    $name = el('input', 'rc-input').attr('type', 'text').attr('autocomplete', 'off')
                        .attr('spellcheck', 'false').attr('maxlength', String(schema.name.max_length));
                    form.$name = $name;
                    $name.on('input', function () {
                        form.name = $name.val();
                        changed('name');
                    });
                    $body.append(field('name', 'Name', $name, 'The name of the collector. It cannot be changed later; ' +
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
                $body.append($field);
            });
            form.$panels.form.append($set);
        });

        form.$json = el('textarea', 'rc-input rc-textarea rc-json').attr('id', 'rc-json-text').attr('rows', '24')
            .attr('wrap', 'off').attr('spellcheck', 'false').attr('autocomplete', 'off').attr('aria-invalid', 'false')
            .attr('aria-describedby', 'rc-json-help rc-json-error');
        form.$jsonError = el('div', 'rc-json-error').attr('id', 'rc-json-error').attr('role', 'alert');
        form.$panels.json.append(el('p', 'rc-section-help', JSON_HELP).attr('id', 'rc-json-help'), choiceDefaults(),
            el('label', 'rc-label', 'Collector as JSON').attr('for', 'rc-json-text'), form.$json, form.$jsonError);

        form.$json.on('input', function () { if (form.test) { form.test.markChanged(); } });
        form.test = testPanel.attach({
            $host: form.$testHost, $form: form.$view, schema: schema, live: options.live, request: testRequest, reveal: reveal,
            fieldFor: function (setting, text) {
                reveal(setting);
                showProblem(setting, text);
            }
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
        setView('form', false);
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
        nameProblem: nameProblem,
        utf8Bytes: utf8Bytes,
        toDocument: toDocument,
        readDocument: readDocument,
        MAX_JSON_BYTES: MAX_JSON_BYTES
    };
});
