/*
 * Easy Admin - index management page.
 *
 * Renders the index model returned by the app's REST endpoint as one table, a row per index:
 * what Splunk reports about it (type, app, size, events, earliest and latest event, paths: read
 * only) and six settings that splunkd applies without a restart (retention, total, home and cold
 * size limits, bucket size, hot buckets), each an editable field.
 *
 * It tracks every field the person has changed and submits all of them in one request. Save first
 * opens a "Review changes" panel listing every staged change, each with its own x; its Apply
 * button sends the request. Nothing is sent before that. The table can also be exported to CSV,
 * built in the page from the saved state.
 *
 * A tick box beside each index selects it; a staged value then offers "Copy to N selected", which
 * stages the same value in the same setting on every selected index shown (each an ordinary
 * unsaved change). The selection is kept for the visit and never stored.
 *
 * New index and Clone... stage a new row (the name checked as it is typed, the type and app chosen);
 * Save creates it, in the same review and Apply as the edits.
 *
 * Rendering only: which values are valid, what a change means and the writes themselves live
 * server-side in bin/easyadmin_indexes_core.py, where they are unit tested. The page checks the
 * same rules as a value is typed so a bad one is told at once, but the server decides.
 *
 * Every name and value shown here comes from the server and is inserted with text(), val() or
 * attr(), never as HTML, so an index name or path with markup in it cannot inject script into an
 * administrator's session.
 *
 * Plain ES5 on purpose: no build step, and it runs as shipped.
 */
require([
    'jquery',
    'splunk.util',
    'easyadmin_common',
    'splunkjs/mvc/simplexml/ready!'
], function ($, splunkUtil, common) {
    'use strict';

    // Splunk Web's proxy to splunkd; default/web.conf exposes this endpoint.
    var ENDPOINT = splunkUtil.make_url('/splunkd/__raw/services/easyadmin/indexes');
    var FILTER_DELAY_MS = 250;
    var DAY_SECONDS = 86400;
    // The same rules as easyadmin_indexes_core (tests/test_easyadmin_assets.py keeps them equal).
    var INDEX_NAME_RE = /^[a-z0-9][a-z0-9_-]*$/;
    var INDEX_NAME_MAX = 100;
    var MAX_NEW_INDEXES = 100;
    var RESERVED = ['default', 'kvstore'];

    var $root = $('#easyadmin-indexes');

    var key = common.key;
    var newMap = common.newMap;
    var size = common.size;
    var el = common.el;
    var errorText = common.errorText;
    var csvText = common.csvText;
    var pad = common.pad;
    var SEP = common.SEP;

    // What each setting means, under its column name. Splunk's own words for the 0.
    var HINTS = {
        frozenTimePeriodInSecs: 'Older events are frozen (deleted unless archived)',
        maxTotalDataSizeMB: 'Oldest buckets are frozen above this',
        'homePath.maxDataSizeMB': '0 = no limit',
        'coldPath.maxDataSizeMB': '0 = no limit',
        maxDataSize: 'auto, auto_high_volume or MB',
        maxHotBuckets: 'auto or a number'
    };
    // The settings a lower value of which can freeze, and so delete, data. The home limit is not one
    // of them: it rolls the oldest buckets from home to cold, which keeps them.
    var LIMITING = { frozenTimePeriodInSecs: true, maxTotalDataSizeMB: true,
        'coldPath.maxDataSizeMB': true };
    var LOWER_NOTE = 'Lower than now: Splunk may freeze older data at its next check, and freezing ' +
        'deletes it unless the index has a frozen archive.';

    var state = {
        data: null,            // last model from the server
        byName: newMap(),      // index name -> its row in data.indexes
        fields: newMap(),      // setting name -> its record in data.fields
        filter: '',            // index filter text the table shows
        filterDraft: '',       // what the Filter indexes field holds
        helpOpen: false,       // How this page works is open (kept for the visit, never stored)
        hideInternal: true,    // Hide internal indexes (not remembered between visits)
        hideDisabled: false,   // Hide disabled indexes (not remembered between visits)
        hideReadOnly: false,   // Hide read-only indexes (not remembered between visits)
        pending: newMap(),     // index+field -> {value, previous}
        invalid: newMap(),     // index+field -> the text typed, held back for being refused
        newIndexes: newMap(),  // name -> {name, datatype, app, cloneOf, values, seq, error, row}: staged by New index or Clone
        form: null,            // the open New index / Clone form: {cloneOf, name, touched, datatype, app, why}
        selected: newMap(),    // index name -> true: the ticked rows (kept for the visit, never stored)
        drawn: [],             // the rows the table shows now: what a tick or a copy reaches
        busy: false,
        review: false,         // the Review changes panel is open (Save opens it, Apply sends)
        focusAfterApply: false,
        message: null          // {kind: 'error' | 'success' | 'info', lines: [..], cap / copy: true when it describes the staged set}
    };
    var filterTimer = null;
    var problemSeq = 0;
    var formSeq = 0;
    var newSeq = 0;

    function applyTheme() {
        common.applyTheme($root);
    }

    // Reads the saved theme preference, reloads in that theme if Splunk drew the other one, and
    // only then loads the data.
    function start() {
        common.start($root, function () {
            state.busy = true;
            render();
        }, load);
    }

    // ---------------------------------------------------------------- the rules for a value
    //
    // The same rules as easyadmin_indexes_core.field_problem, so a value is refused as it is
    // typed. The server sends each field's minimum, maximum and words with the model.

    function leadingZerosOff(text) {
        return text.replace(/^0+(?=[0-9])/, '');
    }

    // Digits compared as text, so a number past 2^53 is not rounded on the way.
    function digitsOver(text, limit) {
        var a = leadingZerosOff(text);
        var b = String(limit);
        return a.length > b.length || (a.length === b.length && a > b);
    }

    // Why the server would refuse ``text`` for ``field``, as a sentence, or ''.
    function valueProblem(field, text) {
        var value = String(text).trim();
        var words = field.words || [];
        var wordText = words.length ? ' or ' + words.join(' or ') : '';
        var range = 'a whole number from ' + common.grouped(field.minimum) + ' to ' +
            common.grouped(field.maximum) + wordText;
        if (!value) { return 'Enter ' + range + '.'; }
        if (common.tooLong(value)) {
            return 'Too long to save: ' + common.grouped(common.valueLength(value)) +
                ' characters. Easy Admin saves at most ' + common.grouped(common.MAX_VALUE_LENGTH) + '.';
        }
        if ($.inArray(value, words) !== -1) { return ''; }
        if (/^-[0-9]+$/.test(value)) { return 'Cannot be negative. Enter ' + range + '.'; }
        if (!/^[0-9]+$/.test(value)) { return 'Not a valid value. Enter ' + range + '.'; }
        if (digitsOver(value, field.maximum)) {
            return 'Too large to save. Easy Admin saves at most ' + common.grouped(field.maximum) + '.';
        }
        if (Number(value) < field.minimum) {
            return 'Must be at least ' + common.grouped(field.minimum) + '.';
        }
        return '';
    }

    // The text splunkd reports for a valid value: leading zeros dropped, words as they are.
    function canonical(text) {
        return leadingZerosOff(String(text).trim());
    }

    function daysText(text) {
        if (!/^[0-9]+$/.test(text)) { return ''; }
        var days = Number(text) / DAY_SECONDS;
        if (days < 1) { return 'less than a day'; }
        if (days < 10 && days !== Math.floor(days)) { return 'about ' + days.toFixed(1) + ' days'; }
        return 'about ' + common.grouped(Math.round(days)) + (Math.round(days) === 1 ? ' day' : ' days');
    }

    // Whether a staged value is lower than the saved one, in a setting where that can freeze data.
    // For the cold size limit 0 means no limit, so any limit is lower than that.
    function lowers(field, previous, value) {
        if (!LIMITING[field] || !/^[0-9]+$/.test(previous) || !/^[0-9]+$/.test(value)) { return false; }
        if (previous === '0') { return value !== '0'; }
        if (value === '0') { return false; }
        return Number(value) < Number(previous);
    }

    // ---------------------------------------------------------------- filters

    // The name a quoted filter asks for, else null (the text is a substring then).
    function exactFilter() {
        var text = state.filter;
        if (text.length >= 2 && text.charAt(0) === '"' && text.charAt(text.length - 1) === '"') {
            return text.slice(1, -1).toLowerCase();
        }
        return null;
    }

    function nameMatches(name) {
        var exact = exactFilter();
        var low = name.toLowerCase();
        if (exact !== null) { return low === exact; }
        return low.indexOf(state.filter.toLowerCase()) !== -1;
    }

    // state.filter is what the table shows; the draft is what the field holds. Only the timer (or a
    // full render, which rebuilds the field from the draft) copies draft to shown, so a click during
    // the pause acts on the table the person can see (pattern large-list-filter-debounce).
    function flushFilters() {
        if (filterTimer) {
            window.clearTimeout(filterTimer);
            filterTimer = null;
        }
        state.filter = state.filterDraft;
    }

    function filterSoon() {
        if (filterTimer) { window.clearTimeout(filterTimer); }
        filterTimer = window.setTimeout(function () {
            filterTimer = null;
            if (!state.data || state.filter === state.filterDraft) { return; }
            state.filter = state.filterDraft;
            renderBody();
        }, FILTER_DELAY_MS);
    }

    function hasStaged(name) {
        var cellKey;
        for (cellKey in state.pending) {
            if (cellKey.split(SEP)[0] === name) { return true; }
        }
        for (cellKey in state.invalid) {
            if (cellKey.split(SEP)[0] === name) { return true; }
        }
        return false;
    }

    // The rows the filter box keeps, internal or not.
    function matching() {
        return $.grep(state.data.indexes, function (row) {
            return !state.filter || nameMatches(row.name);
        });
    }

    // The hide boxes, in the order they are drawn, counted and named. ``hides`` is what a ticked box
    // would hide, before the unsaved-change exception; ``word`` is how its rows are counted.
    var HIDE_RULES = [
        { key: 'internal', prop: 'hideInternal', cls: 'ea-hide-internal', label: 'Hide internal indexes',
            word: 'internal',
            title: 'Hides indexes whose name starts with an underscore or that Splunk marks as ' +
                'internal. An index with an unsaved change stays.',
            hides: function (row) { return row.internal; } },
        { key: 'disabled', prop: 'hideDisabled', cls: 'ea-hide-disabled', label: 'Hide disabled indexes',
            word: 'disabled',
            title: 'Hides indexes tagged Disabled: Splunk is not indexing into them. An index with an ' +
                'unsaved change stays.',
            // The saved state: a row the page shows as Disabled.
            hides: function (row) { return row.disabled; } },
        // Without edit rights every row is read-only: the box would only empty the page.
        { key: 'readonly', prop: 'hideReadOnly', cls: 'ea-hide-read-only', label: 'Hide read-only indexes',
            word: 'read-only', needsEdit: true,
            title: 'Hides indexes tagged read-only: Splunk does not let your account change them. ' +
                'An index with an unsaved change stays.',
            hides: function (row) { return !row.editable; } }
    ];

    // The boxes this page has.
    function hideRules() {
        return $.grep(HIDE_RULES, function (rule) { return !rule.needsEdit || state.data.can_edit; });
    }

    function tickedRules() {
        return $.grep(hideRules(), function (rule) { return state[rule.prop]; });
    }

    // One pass over the rows the filter keeps: those to show, and how many each box hid. A row
    // several boxes would hide is counted under the first only, so the counts add up to the rows not
    // drawn. A staged change is never hidden by a box (only by the filter text).
    function sortRows() {
        var rules = tickedRules();
        var result = { shown: [], hidden: {}, total: 0 };
        $.each(matching(), function (i, row) {
            var by = $.grep(rules, function (rule) { return rule.hides(row); })[0];
            if (by && !hasStaged(row.name)) {
                result.hidden[by.key] = (result.hidden[by.key] || 0) + 1;
                result.total += 1;
            } else {
                result.shown.push(row);
            }
        });
        return result;
    }

    // Staged new indexes, oldest first.
    function newList() {
        var list = [];
        $.each(state.newIndexes, function (name, fresh) { list.push(fresh); });
        return list.sort(function (a, b) { return a.seq - b.seq; });
    }

    // What the table draws: the staged new indexes first, so they are seen, then the saved rows. A
    // new one follows the filter text and is never hidden by a hide box.
    function shownRows(saved) {
        var fresh = $.grep(newList(), function (item) {
            return !state.filter || nameMatches(item.name);
        });
        return $.map(fresh, function (item) { return item.row; }).concat(saved);
    }

    function hiddenNote(sorted) {
        var sentences = [];
        $.each(hideRules(), function (i, rule) {
            var count = sorted.hidden[rule.key];
            if (!count) { return; }
            sentences.push(count + ' ' + rule.word + ' ' + (count === 1 ? 'index is' : 'indexes are') +
                ' hidden. Untick "' + rule.label + '" to show ' + (count === 1 ? 'it.' : 'them.'));
        });
        return sentences.join(' ');
    }

    // The ticked hide boxes that are in force, for data-hide.
    function hideStamp() {
        return $.map(tickedRules(), function (rule) { return rule.key; }).join(',');
    }

    function pendingCount() {
        return size(state.pending) + size(state.newIndexes);
    }

    // ---------------------------------------------------------------- selection
    //
    // The tick boxes only choose which rows a copy reaches. A row the account may not change has a
    // disabled box, and without indexes_edit the page has no tick column at all.

    function tickable(row) {
        return !!(state.data.can_edit && row.editable);
    }

    function plural(count, one, many) {
        return count + ' ' + (count === 1 ? one : many);
    }

    // What is selected among the rows on show: how many can be ticked, how many are, and which.
    // Computed once per pass so a table of thousands is not walked once per button.
    function selectionStats(rows) {
        var stats = { eligible: 0, ticked: 0, names: newMap() };
        $.each(rows, function (i, row) {
            if (!tickable(row)) { return; }
            stats.eligible += 1;
            if (state.selected[row.name]) {
                stats.ticked += 1;
                stats.names[row.name] = true;
            }
        });
        return stats;
    }

    // Selected rows that are on show and editable, other than the source.
    function targetCount(stats, name) {
        return stats.ticked - (stats.names[name] ? 1 : 0);
    }

    // Keeps the selection to rows that are still listed and may still be changed: a name that is
    // gone, a row that is read-only now, a staged index that was discarded.
    function pruneSelection() {
        var name;
        for (name in state.selected) {
            var row = state.byName[name];
            if (!(row && tickable(row)) && !state.newIndexes[name]) { delete state.selected[name]; }
        }
    }

    // The value a cell would copy: the staged one, never refused text and never a staged new
    // index's empty setting (Splunk's default). null when there is nothing to copy.
    function copySource(name, field) {
        var cellKey = key(name, field);
        if (cellKey in state.invalid) { return null; }
        var fresh = state.newIndexes[name];
        if (fresh) { return fresh.values[field] !== '' ? fresh.values[field] : null; }
        return cellKey in state.pending ? state.pending[cellKey].value : null;
    }

    function copyButtonFor(name, field) {
        return $root.find('.ea-copy-selected').filter(function () {
            return this.getAttribute('data-index') === name && this.getAttribute('data-field') === field;
        });
    }

    // Shows the button with how many rows it reaches, or hides it when none. In place: it never
    // recreates the button, because change fires on mousedown and a new one would lose the click.
    function updateCopyButton($button, stats) {
        var name = $button.attr('data-index');
        var field = $button.attr('data-field');
        var count = targetCount(stats, name);
        var value = copySource(name, field);
        if (!count || value === null) {
            $button.attr('hidden', 'hidden').text('').removeAttr('aria-label');
            return;
        }
        // The accessible name starts with the visible words (WCAG label in name) and then says what is copied.
        $button.removeAttr('hidden').text('Copy to ' + count + ' selected').attr('aria-label',
            'Copy to ' + count + ' selected: ' + state.fields[field].label + ' ' + value + ' to ' +
            plural(count, 'selected index', 'selected indexes'));
    }

    function copyButton(name, field) {
        return el('button', 'btn-link ea-copy-selected').attr({
            type: 'button', hidden: 'hidden', 'data-index': name, 'data-field': field
        }).prop('disabled', state.busy);
    }

    function setSelectAllBox($box, stats) {
        $box.prop('disabled', !stats.eligible);
        $box.prop('checked', stats.eligible > 0 && stats.ticked === stats.eligible);
        $box.prop('indeterminate', stats.ticked > 0 && stats.ticked < stats.eligible);
        var none = 'No index shown can be changed by your account';
        $box.attr({
            title: stats.eligible ? 'Select every index shown that you can change' : none,
            'aria-label': stats.eligible ? 'Select all ' + plural(stats.eligible, 'index', 'indexes') +
                ' shown that you can change' : none
        });
    }

    // After a tick: the header box and every copy button, in place, so focus and scroll stay.
    function selectionChanged() {
        var stats = selectionStats(state.drawn);
        setSelectAllBox($root.find('.ea-select-all'), stats);
        $root.find('.ea-copy-selected').each(function () { updateCopyButton($(this), stats); });
        $root.find('.ea-table-wrap').attr('data-selected', String(stats.ticked));
    }

    // Stages ``value`` in ``field`` on every ticked row that is shown and editable, other than the
    // source, as typing it there would. One redraw however many rows. "Shown" is what is drawn, not
    // what the filters would keep now: a row whose change was just discarded stays until a redraw.
    function copyToSelected(name, field) {
        if (state.busy) { return; }
        var value = copySource(name, field);
        if (value === null) { return; }
        var rows = state.drawn;
        var stats = selectionStats(rows);
        var copied = 0;
        var already = 0;
        $.each(rows, function (i, row) {
            if (row.name === name || !stats.names[row.name]) { return; }
            var cellKey = key(row.name, field);
            var fresh = state.newIndexes[row.name];
            if (fresh) {
                if (fresh.values[field] === value && !(cellKey in state.invalid)) { already += 1; return; }
                fresh.values[field] = value;
                fresh.error = '';
            } else if (row.values[field] === value) {
                // Splunk already holds it: nothing to stage, and a different staged value or refused
                // text there goes, as typing the saved value back would drop it.
                already += 1;
                delete state.pending[cellKey];
                delete state.invalid[cellKey];
                return;
            } else {
                state.pending[cellKey] = { value: value, previous: row.values[field] };
            }
            delete state.invalid[cellKey];
            copied += 1;
        });
        var hidden = 0;
        $.each(state.selected, function (selectedName) {
            // Not listed at all (created, then the reload failed) is not hidden by a filter.
            if (selectedName !== name && !stats.names[selectedName] &&
                    (state.byName[selectedName] || state.newIndexes[selectedName])) { hidden += 1; }
        });
        var wrap = $root.find('.ea-table-wrap')[0];
        var top = wrap ? wrap.scrollTop : 0;
        var left = wrap ? wrap.scrollLeft : 0;
        renderBody();
        wrap = $root.find('.ea-table-wrap')[0];
        if (wrap) { wrap.scrollTop = top; wrap.scrollLeft = left; }
        refreshCounts();
        if (state.review) { drawReview(); }
        var lines = [];
        if (copied) {
            lines.push('Copied ' + state.fields[field].label + ' ' + value + ' to ' +
                plural(copied, 'selected index', 'selected indexes') + '.');
        }
        if (already && !copied) {
            lines.push('Nothing was staged: ' + plural(already, 'selected index already holds ',
                'selected indexes already hold ') + state.fields[field].label + ' ' + value + '.');
        } else if (already) {
            lines.push(already + (already === 1 ? ' already holds it, so nothing was staged for it.'
                : ' already hold it, so nothing was staged for them.'));
        }
        if (hidden) {
            lines.push(hidden === 1 ? '1 selected index is hidden by the filters and was not changed.'
                : hidden + ' selected indexes are hidden by the filters and were not changed.');
        }
        // Set after refreshCounts, which ends the message of the staged set it replaces.
        state.message = { kind: 'info', copy: true, lines: lines };
        $root.find('.ea-messages').replaceWith(renderMessage());
        var $again = copyButtonFor(name, field).filter(function () { return !this.hasAttribute('hidden'); });
        ($again.length ? $again : $root.find('.ea-setting-input').filter(function () {
            return this.getAttribute('data-index') === name && this.getAttribute('data-field') === field;
        })).first().trigger('focus');
    }

    // ---------------------------------------------------------------- data

    function indexData(data) {
        state.byName = newMap();
        state.fields = newMap();
        $.each(data.fields, function (i, field) { state.fields[field.name] = field; });
        $.each(data.indexes, function (i, row) { state.byName[row.name] = row; });
    }

    // What a field held when it was last good: Splunk's value for a saved index, the last accepted
    // text for a staged one.
    function loadedValue(name, field) {
        var fresh = state.newIndexes[name];
        if (fresh) { return fresh.values[field]; }
        var row = state.byName[name];
        return row ? row.values[field] : null;
    }

    // Drops staged changes the reloaded state already satisfies (someone else made them, or the
    // save applied them), and those for indexes that are gone or changed elsewhere since staged.
    function pruneSatisfied() {
        var dropped = [];
        var cellKey;
        var parts;
        var row;
        for (cellKey in state.pending) {
            parts = cellKey.split(SEP);
            row = state.byName[parts[0]];
            if (!row || row.values[parts[1]] === state.pending[cellKey].value) {
                delete state.pending[cellKey];
            } else if (row.values[parts[1]] !== state.pending[cellKey].previous) {
                dropped.push(parts[0] + ' / ' + (state.fields[parts[1]] || { label: parts[1] }).label);
                delete state.pending[cellKey];
            }
        }
        for (cellKey in state.invalid) {
            var owner = cellKey.split(SEP)[0];
            if (!state.byName[owner] && !state.newIndexes[owner]) { delete state.invalid[cellKey]; }
        }
        // A staged name that exists after the reload (made elsewhere): creating it would be refused.
        var existing = [];
        $.each(newList(), function (i, fresh) {
            if (state.byName[fresh.name]) {
                existing.push(fresh.name);
                // The name is a saved row now: a ticked box stays ticked.
                dropNewIndex(fresh.name, true);
            }
        });
        if (existing.length) {
            addInfoLine('Splunk now has ' + (existing.length === 1 ? 'an index' : 'indexes') + ' named ' +
                $.map(existing, function (name) { return '"' + name + '"'; }).join(', ') + ', so the new ' + (existing.length === 1 ? 'index' : 'indexes') +
                ' you staged with ' + (existing.length === 1 ? 'that name was' : 'those names were') +
                ' dropped.');
        }
        if (dropped.length) {
            addInfoLine('These settings changed in Splunk since you staged them, so your edit was ' +
                'dropped. Check the new value and edit again: ' + dropped.join(', ') + '.');
        }
    }

    function addInfoLine(line) {
        if (state.message) {
            state.message.lines.push(line);
        } else {
            state.message = { kind: 'info', lines: [line] };
        }
    }

    function load() {
        state.busy = true;
        render();
        $.ajax({
            url: ENDPOINT,
            type: 'GET',
            dataType: 'json',
            data: { output_mode: 'json' },
            cache: false
        }).done(function (data) {
            state.data = data;
            indexData(data);
            pruneSatisfied();
            pruneSelection();
        }).fail(function (xhr) {
            if (state.message) {
                // After a save: what it did is still true, and the table on show is the old one.
                state.message.kind = 'error';
                state.message.lines.push('The indexes could not be read again, so the table may show ' +
                    'values from before the save: ' + errorText(xhr));
            } else {
                state.message = { kind: 'error', lines: [errorText(xhr)] };
            }
        }).always(function () {
            state.busy = false;
            render();
        });
    }

    function collectChanges() {
        var changes = [];
        var cellKey;
        var parts;
        for (cellKey in state.pending) {
            parts = cellKey.split(SEP);
            changes.push({ index: parts[0], field: parts[1], value: state.pending[cellKey].value,
                previous: state.pending[cellKey].previous });
        }
        return changes;
    }

    // What the request carries for each staged new index. A clone sends no datatype: the server
    // copies the source's when it reads it. An empty setting is left out (Splunk's default).
    function collectNewIndexes() {
        return $.map(newList(), function (fresh) {
            var values = {};
            $.each(state.data.fields, function (i, field) {
                if (fresh.values[field.name] !== '') { values[field.name] = fresh.values[field.name]; }
            });
            return [{ name: fresh.name, datatype: fresh.cloneOf ? null : fresh.datatype, app: fresh.app,
                clone_of: fresh.cloneOf, values: values }];
        });
    }

    function requestPayload(changes, newIndexes) {
        var payload = { changes: changes };
        if (newIndexes.length) { payload.new_indexes = newIndexes; }
        return payload;
    }

    function snapshotNew() {
        return $.map(newList(), function (fresh) {
            return [{ name: fresh.name, value: JSON.stringify([fresh.datatype, fresh.app, fresh.cloneOf, fresh.values]) }];
        });
    }

    function snapshotPending() {
        var list = [];
        var cellKey;
        for (cellKey in state.pending) {
            list.push({ name: cellKey, value: JSON.stringify(state.pending[cellKey]) });
        }
        return list;
    }

    // ---------------------------------------------------------------- review and save

    function reviewSummary(changes, newIndexes) {
        var names = newMap();
        $.each(changes, function (i, change) { names[change.index] = true; });
        var edits = changes.length ? (newIndexes.length ? 'apply ' : 'Apply ') + changes.length +
            ' change(s) to ' + size(names) + ' index(es)' : '';
        if (!newIndexes.length) { return edits + '?'; }
        return 'Create ' + newIndexes.length + ' new index(es)' + (edits ? ' and ' + edits : '') + '?';
    }

    function typeText(datatype) {
        return datatype === 'metric' ? 'Metrics' : 'Events';
    }

    // The sentence under a staged index in the review: its type and app, and the settings it sets.
    function newIndexNote(fresh) {
        var sets = [];
        $.each(state.data.fields, function (i, field) {
            if (fresh.values[field.name] !== '') { sets.push(field.label + ' ' + fresh.values[field.name]); }
        });
        return typeText(fresh.datatype) + ' index in app ' + fresh.app + '. ' +
            (sets.length ? 'Sets ' + sets.join(', ') + '.' : 'Splunk\'s defaults for every setting.');
    }

    function reviewLines() {
        var lines = [];
        var order = newMap();
        $.each(state.data.fields, function (i, field) { order[field.name] = i; });
        var cellKey;
        var parts;
        $.each(newList(), function (i, fresh) {
            lines.push({
                owner: fresh.name, kind: 'new', key: fresh.name, tabIndex: -1, fieldIndex: -1,
                change: fresh.cloneOf ? 'Create index, copy of ' + fresh.cloneOf : 'Create index',
                note: newIndexNote(fresh), hidden: !!state.filter && !nameMatches(fresh.name)
            });
        });
        for (cellKey in state.pending) {
            parts = cellKey.split(SEP);
            var staged = state.pending[cellKey];
            var shown = !state.filter || nameMatches(parts[0]);
            lines.push({
                owner: parts[0], kind: 'setting', key: cellKey, tab: 'indexes', field: parts[1],
                tabIndex: 0, fieldIndex: order[parts[1]] || 0,
                where: (state.fields[parts[1]] || { label: parts[1] }).label,
                from: staged.previous, to: staged.value,
                note: lowers(parts[1], staged.previous, staged.value) ? LOWER_NOTE : '',
                hidden: !shown
            });
        }
        return lines;
    }

    // Save opens the review. The size check stays here, before the panel: over the cap, nothing is
    // asked or sent and every staged edit stays staged.
    function save() {
        var changes = collectChanges();
        var newIndexes = collectNewIndexes();
        if ((!changes.length && !newIndexes.length) || size(state.invalid)) { return; }
        var bytes = common.requestBytes(JSON.stringify(requestPayload(changes, newIndexes)));
        var limit = common.requestLimit();
        if (bytes > limit) {
            state.message = { kind: 'error', cap: true,
                lines: ['Nothing was saved. ' + common.sizeRefusal(bytes, limit, 'save')] };
            $root.find('.ea-messages').replaceWith(renderMessage());
            return;
        }
        // A filter waits for a pause in typing. Save pressed inside that pause applies it now, so the
        // table behind the review and the review's "hidden by filter" tags agree.
        if (filterTimer) {
            flushFilters();
            renderBody();
        }
        state.review = true;
        drawReview();
    }

    function drawReview(focusIndex) {
        var changes = state.data ? collectChanges() : [];
        var newIndexes = state.data ? collectNewIndexes() : [];
        if (!state.review || (!changes.length && !newIndexes.length)) {
            state.review = false;
            common.reviewPanel($root, null);
            return;
        }
        var notes = [];
        if (state.form && state.form.name) {
            // Typed but not staged: Apply would leave it out, so say so before anyone finds out later.
            notes.push({ text: 'The form for "' + state.form.name +
                '" is still open: it is not staged, so it is not created.' });
        }
        common.reviewPanel($root, {
            summary: reviewSummary(changes, newIndexes),
            notes: notes,
            lines: reviewLines(),
            applyLabel: 'Apply ' + pendingCount() + ' change(s)',
            onApply: function () {
                state.review = false;
                common.reviewPanel($root, null);
                applySave();
            },
            onKeep: function () { closeReview(); },
            onDiscard: discardReviewLine,
            focusIndex: focusIndex
        });
    }

    function focusSaveOrFilter() {
        var $save = $root.find('.ea-save');
        ($save.length && !$save.prop('disabled') ? $save : $root.find('.ea-filter')).first().trigger('focus');
    }

    function closeReview() {
        state.review = false;
        common.reviewPanel($root, null);
        focusSaveOrFilter();
    }

    // The x on a line undoes the change the way the table's own x does, then the table and the Save
    // count are brought up to date at once and the list is drawn again.
    function discardReviewLine(line, index) {
        if (state.busy || line.locked) { return; }
        if (line.kind === 'new') {
            dropNewIndex(line.owner);
        } else {
            delete state.pending[line.key];
        }
        var wrap = $root.find('.ea-table-wrap')[0];
        var top = wrap ? wrap.scrollTop : 0;
        var left = wrap ? wrap.scrollLeft : 0;
        renderBody();
        wrap = $root.find('.ea-table-wrap')[0];
        if (wrap) { wrap.scrollTop = top; wrap.scrollLeft = left; }
        updateSaveButtons();
        if (pendingCount()) {
            clearCopyMessage();
            drawReview(index);
            return;
        }
        state.review = false;
        common.reviewPanel($root, null);
        state.message = { kind: 'info', lines: ['Nothing left to save: every change was discarded.'] };
        $root.find('.ea-messages').replaceWith(renderMessage());
        focusSaveOrFilter();
    }

    // What Apply sends: whatever is staged at that moment, built again so a line discarded in the
    // review is not in it.
    function applySave() {
        var changes = collectChanges();
        var newIndexes = collectNewIndexes();
        if (!changes.length && !newIndexes.length) { return; }
        var body = JSON.stringify(requestPayload(changes, newIndexes));
        $.each(state.newIndexes, function (name, fresh) { fresh.error = ''; });

        state.focusAfterApply = true;
        // What this request carries. Edits made while it is in flight are not in it, so only these
        // are cleared when it succeeds.
        var submitted = snapshotPending();
        var creating = newIndexes.length > 0;
        state.busy = true;
        state.message = null;
        render();
        $.ajax({
            url: ENDPOINT + '?output_mode=json',
            type: 'POST',
            contentType: 'application/json',
            data: body,
            dataType: 'json',
            // Splunk Web rejects a state-changing request without its CSRF token.
            headers: {
                'X-Splunk-Form-Key': splunkUtil.getFormKey(),
                'X-Requested-With': 'XMLHttpRequest'
            }
        }).done(function (reply) {
            var failed = newMap();
            var lines = [];
            // A saved index can carry a note too: the write went through but Splunk could not be
            // asked for the new value afterwards. It is said, so the person knows to reload.
            var notes = [];
            var refused = 0;
            var anyError = false;
            $.each(reply.results || [], function (i, result) {
                var fresh = state.newIndexes[result.index];
                if (result.status === 'error') { anyError = true; }
                if (result.status === 'error' && !result.created) {
                    refused += 1;
                    lines.push(result.index + ': ' + result.message);
                    if (fresh) {
                        // Stays staged, with the reason under its name, so it can be corrected.
                        fresh.error = result.message;
                    } else {
                        failed[result.index] = true;
                    }
                    return;
                }
                if (result.message) { notes.push(result.index + ': ' + result.message); }
                // Created: the index exists now, so it is no longer staged (it shows as a saved
                // row after the reload), even when Splunk did not apply one of its settings.
                if (result.created && fresh) { dropNewIndex(result.index, true); }
            });
            // Keep the edits of indexes that were refused, so they can be corrected; everything
            // else has been applied.
            $.each(submitted, function (i, entry) {
                if (!failed[entry.name.split(SEP)[0]] &&
                        JSON.stringify(state.pending[entry.name]) === entry.value) {
                    delete state.pending[entry.name];
                }
            });
            // Say what was asked for: a save of new indexes only is not "Updated 0 index(es)".
            var done = [];
            if (creating) { done.push('Created ' + (reply.created || 0) + ' index(es).'); }
            if (changes.length || !creating) { done.push('Updated ' + (reply.updated || 0) + ' index(es).'); }
            if (refused) {
                var head = creating ? done.join(' ') + ' ' + refused + ' could not be saved and still show as unsaved:'
                    : 'Updated ' + reply.updated + ' index(es); ' + refused +
                        ' could not be updated and still show as unsaved:';
                lines.unshift(head);
                state.message = { kind: 'error', lines: lines.concat(notes) };
            } else if (notes.length) {
                state.message = { kind: anyError ? 'error' : 'info', lines: done.concat(notes) };
            } else {
                if (reply.unchanged) {
                    done.push(reply.unchanged + ' already matched what you asked for.');
                }
                state.message = { kind: 'success', lines: [done.join(' ')] };
            }
            load();
        }).fail(function (xhr) {
            state.busy = false;
            state.message = { kind: 'error', lines: ['Nothing was saved. ' + errorText(xhr)] };
            render();
        });
    }

    // -------------------------------------------------------------- render

    function updateSaveButtons() {
        var count = pendingCount();
        var blocked = size(state.invalid) > 0;
        $root.find('.ea-save').prop('disabled', state.busy || !count || blocked)
            .text(count ? 'Save ' + count + ' change(s)' : 'Save changes')
            .attr('title', blocked ? 'Correct the values marked in the table first' : '');
        $root.find('.ea-discard').prop('disabled', state.busy || !(count || blocked || state.form));
    }

    function renderToolbar() {
        var $bar = el('div', 'ea-toolbar');
        var $filter = el('input', 'ea-filter').attr({
            type: 'text', placeholder: 'Filter indexes', 'aria-label': 'Filter indexes',
            title: 'Shows only the indexes whose name contains the text. ' +
                'Put a name in double quotes to show only that index.'
        }).val(state.filterDraft);
        // A site can have hundreds of indexes: wait for a pause in typing, and redraw only the
        // table, not the toolbar the person is typing in.
        $filter.on('input', function () {
            state.filterDraft = $(this).val();
            filterSoon();
        });
        $bar.append($filter);

        var $actions = el('span', 'ea-actions');
        // Export reads only saved data and changes nothing, so a read-only user gets it too.
        $actions.append(el('button', 'btn ea-export', 'Export CSV')
            .attr({ type: 'button', title: 'Saved values of the indexes shown, as a CSV file' })
            .on('click', exportCsv));
        $actions.append(el('button', 'btn ea-reload', 'Reload').attr('type', 'button')
            .prop('disabled', state.busy).on('click', reload));
        if (state.data.can_edit) {
            $actions.append(newIndexButton());
            $actions.append(el('button', 'btn ea-discard', 'Discard changes').attr('type', 'button')
                .on('click', function () {
                    state.pending = newMap();
                    state.invalid = newMap();
                    state.newIndexes = newMap();
                    state.form = null;
                    state.message = null;
                    pruneSelection();
                    render();
                }));
            $actions.append(el('button', 'btn btn-primary ea-save', 'Save changes').attr('type', 'button')
                .on('click', save));
        }
        $bar.append($actions);
        return $bar;
    }

    // Reload keeps what is staged: a staged value Splunk now holds is dropped as satisfied, one
    // Splunk changed since is dropped with a message, and every other stays (as on User management).
    function reload() {
        state.message = null;
        state.selected = newMap();
        load();
    }

    function renderViewOptions() {
        var $row = el('div', 'ea-view-options');
        $.each(hideRules(), function (i, option) {
            var $input = el('input', option.cls).attr('type', 'checkbox')
                .prop('checked', state[option.prop]).on('change', function () {
                    state[option.prop] = this.checked;
                    renderBody();
                });
            $row.append(el('label', 'ea-check').attr('title', option.title)
                .append($input).append(el('span', null, option.label)));
        });
        $row.append(el('span', 'ea-hidden-note'));
        return $row;
    }

    function renderMessage() {
        // role=status and role=alert make a screen reader announce the outcome of a save, an error
        // and the read-only notice.
        var $box = el('div', 'ea-messages').attr({ role: 'status', 'aria-live': 'polite' });
        if (state.busy) {
            $box.append(el('div', 'ea-message ea-info', 'Working...'));
        }
        if (state.message) {
            var $message = el('div', 'ea-message ea-' + state.message.kind);
            if (state.message.kind === 'error') { $message.attr('role', 'alert'); }
            $.each(state.message.lines, function (i, line) {
                $message.append(el('div', null, line));
            });
            $box.append($message);
        }
        if (state.data && !state.data.can_edit) {
            $box.append(el('div', 'ea-message ea-info',
                'You can see indexes but not change them: your roles do not have the indexes_edit capability.'));
        }
        return $box;
    }

    function localDateTime(epoch) {
        var d = new Date(epoch * 1000);
        return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()) + ' ' +
            pad(d.getHours()) + ':' + pad(d.getMinutes());
    }

    function isoUtc(epoch) {
        return new Date(epoch * 1000).toISOString().replace(/\.\d{3}Z$/, 'Z');
    }

    function settingValue(row, field) {
        var cellKey = key(row.name, field);
        if (cellKey in state.invalid) { return state.invalid[cellKey]; }
        return cellKey in state.pending ? state.pending[cellKey].value : row.values[field];
    }

    function helpFor(field, text) {
        return field === 'frozenTimePeriodInSecs' ? daysText(String(text).trim()) : '';
    }

    // The x beside a staged setting: discards that one change. Names go in with attr() only.
    function discardButton(row, field) {
        return el('button', 'ea-discard-one', '×').prop('disabled', state.busy).attr({
            type: 'button',
            'data-index': row.name,
            'data-field': field.name,
            'aria-label': 'Discard the change to ' + field.label + ' of ' + row.name,
            title: 'Discard this change'
        });
    }

    // Marks a field whose text the server would refuse, or clears the mark: aria-invalid, and a
    // note under the field in words. The note is created once and its text updated in place while
    // the person keeps typing. Its id comes from a counter, never from an index name.
    function markProblem(input) {
        var $input = $(input);
        var $cell = $input.closest('td');
        var field = state.fields[$input.attr('data-field')];
        // An empty setting on a staged index means Splunk's default: it is not sent.
        var problem = state.newIndexes[$input.attr('data-index')] && !$.trim($input.val()) ? '' :
            valueProblem(field, $input.val());
        var $note = $cell.find('.ea-setting-problem');
        var $help = $cell.find('.ea-setting-help');
        if (!problem) {
            $input.removeAttr('aria-invalid aria-describedby');
            $note.remove();
            $help.text(helpFor(field.name, $input.val()));
            return false;
        }
        if (!$note.length) {
            problemSeq += 1;
            $note = el('div', 'ea-setting-problem').attr({ role: 'alert', id: 'ea-setting-problem-' + problemSeq });
            $cell.append($note);
        }
        $note.text(problem);
        $help.text('');
        $input.attr({ 'aria-invalid': 'true', 'aria-describedby': $note.attr('id') });
        return true;
    }

    function textInput(row, field, canEdit) {
        var $input = el('input', 'ea-setting-input').attr({
            type: 'text', spellcheck: 'false', autocomplete: 'off', inputmode: 'text',
            'data-index': row.name, 'data-field': field.name, 'data-label': field.label,
            'aria-label': field.label + ' for index ' + row.name
        }).val(settingValue(row, field.name)).prop('disabled', !canEdit);
        if (row.staged) { $input.attr('placeholder', 'Splunk default'); }
        return $input;
    }

    function nameCell(row) {
        var $name = el('th', 'ea-user' + (row.staged ? ' ea-row-new' : '')).attr('scope', 'row');
        var $label = el('div', 'ea-user-label');
        $label.append(el('span', 'ea-user-name', row.name));
        var $tags = el('div', 'ea-user-tags');
        if (row.disabled) {
            $tags.append(el('span', 'ea-badge ea-disabled', 'Disabled')
                .attr('title', 'Splunk is not indexing into this index'));
        }
        if (!row.editable && state.data.can_edit) {
            $tags.append(el('span', 'ea-badge ea-readonly', 'read-only').attr('title', row.reason));
            $label.append(el('span', 'ea-sr-only', row.reason));
        }
        if (row.staged) {
            var fresh = state.newIndexes[row.name];
            $tags.append(el('span', 'ea-badge ea-badge-new', fresh.cloneOf ? 'new, copy of ' + fresh.cloneOf : 'new')
                .attr('title', 'Not created yet: Save creates it'));
            $tags.append(el('button', 'ea-discard-one ea-discard-new', '\u00d7').prop('disabled', state.busy).attr({
                type: 'button', 'data-index': row.name,
                'aria-label': 'Discard the new index ' + row.name,
                title: 'Discard this new index'
            }));
        }
        if ($tags.children().length) { $label.append($tags); }
        if (row.staged && state.newIndexes[row.name].error) {
            $label.append(el('div', 'ea-new-index-error', state.newIndexes[row.name].error)
                .attr('role', 'alert'));
        }
        if (!row.staged && state.data.can_edit) {
            var unavailable = cannotCreate();
            $label.append(el('button', 'btn ea-clone', 'Clone...').prop('disabled', state.busy || !!unavailable).attr({
                type: 'button', 'data-index': row.name,
                'aria-label': 'Clone ' + row.name,
                title: unavailable || 'Stage a new index that starts from ' + row.name + '\'s type and settings'
            }));
        }
        return $name.append($label);
    }

    // The tick box beside an index. A row the account may not change has a disabled one, with the
    // reason on the box and on its cell (some browsers show no hover text on a disabled control).
    function selectCell(row) {
        var $td = el('td', 'ea-select-cell');
        var $box = el('input', 'ea-select-row').attr({
            type: 'checkbox', 'data-index': row.name, 'aria-label': 'Select index ' + row.name
        });
        if (tickable(row)) {
            $box.prop('checked', !!state.selected[row.name]);
        } else {
            $box.prop('disabled', true);
            $box.attr('title', row.reason || '');
            $td.attr('title', row.reason || '');
        }
        return $td.append($box);
    }

    function fact(text, className) {
        return el('td', 'ea-fact' + (className ? ' ' + className : ''), text);
    }

    function numberText(value) {
        return value === null || value === undefined ? '' : common.grouped(value);
    }

    function timeText(epoch) {
        return epoch ? localDateTime(epoch) : 'No events';
    }

    var FACT_HEADS = [
        { label: 'Type' }, { label: 'App' }, { label: 'Size (MB)', attr: 'currentDBSizeMB' },
        { label: 'Events', attr: 'totalEventCount' }, { label: 'Earliest event', attr: 'minTime' },
        { label: 'Latest event', attr: 'maxTime' }
    ];

    function head(label, attr, hint) {
        var $th = el('th', 'ea-setting');
        $th.append(el('div', null, label));
        if (attr) { $th.append(el('div', 'ea-attr', attr)); }
        if (hint) { $th.append(el('div', 'ea-attr', hint)); }
        return $th;
    }

    function renderTable($wrap, rows) {
        var $table = el('table', 'ea-table ea-settings');
        var $head = el('tr');
        var selecting = !!state.data.can_edit;
        var stats = selectionStats(rows);
        if (selecting) {
            var $all = el('input', 'ea-select-all').attr('type', 'checkbox');
            setSelectAllBox($all, stats);
            $table.addClass('ea-has-select');
            $head.append(el('th', 'ea-corner ea-select-head').append($all));
        }
        $head.append(el('th', 'ea-corner ea-name-head', 'Index'));
        // The six settings are what the page is for, so they come straight after the name and are
        // on screen when it opens (at 1280 px they were past six read-only columns); what Splunk
        // reports about each index follows them.
        $.each(state.data.fields, function (i, field) {
            $head.append(head(field.label, field.name, HINTS[field.name]));
        });
        $.each(FACT_HEADS, function (i, h) { $head.append(head(h.label, h.attr)); });
        $head.append(head('Home path', 'homePath'));
        $head.append(head('Cold path', 'coldPath'));
        $table.append(el('thead').append($head));

        var $body = el('tbody');
        $.each(rows, function (j, row) {
            var $tr = el('tr', row.staged ? 'ea-tr-new' : null);
            if (selecting) { $tr.append(selectCell(row)); }
            $tr.append(nameCell(row));
            $.each(state.data.fields, function (i, field) {
                var cellKey = key(row.name, field.name);
                var $td = el('td', 'ea-cell ea-setting-cell');
                var $row = el('div', 'ea-setting-row');
                $row.append(textInput(row, field, row.editable));
                if (cellKey in state.pending) { $td.addClass('ea-changed'); }
                if (cellKey in state.pending || cellKey in state.invalid) {
                    $row.append(discardButton(row, field));
                }
                $td.append($row);
                if (copySource(row.name, field.name) !== null) {
                    var $copy = copyButton(row.name, field.name);
                    updateCopyButton($copy, stats);
                    $td.append($copy);
                }
                $td.append(el('div', 'ea-setting-help', helpFor(field.name, settingValue(row, field.name))));
                // A redraw keeps a refused value, so it keeps the mark and the note too.
                if (cellKey in state.invalid) { markProblem($row.find('.ea-setting-input')); }
                $tr.append($td);
            });
            $tr.append(fact(row.datatype === 'metric' ? 'Metrics' : 'Events'));
            $tr.append(fact(row.app));
            $tr.append(fact(numberText(row.size_mb), 'ea-number'));
            $tr.append(fact(numberText(row.events), 'ea-number'));
            $tr.append(fact(timeText(row.earliest)));
            $tr.append(fact(timeText(row.latest)));
            $tr.append(fact(row.staged ? 'Splunk default' : row.home_path, 'ea-path'));
            $tr.append(fact(row.staged ? 'Splunk default' : row.cold_path, 'ea-path'));
            $body.append($tr);
        });
        $wrap.append($table.append($body));
    }

    // Why no row is drawn: the filter text, else the boxes that hid something, and only those.
    function noIndexesText(sorted) {
        if (state.filter && !matching().length) {
            return 'No indexes match these filters. Clear "' + state.filter + '" in Filter indexes to see them.';
        }
        var rules = $.grep(hideRules(), function (rule) { return sorted.hidden[rule.key]; });
        var names = $.map(rules, function (rule) { return '"' + rule.label + '"'; });
        return 'No indexes match these filters. Untick ' + common.orList(names) + ' to see the ' +
            (rules.length === 1 ? rules[0].word + ' ones.' : 'ones they hide.');
    }

    // Redraws the table only. Stamps the filter it was drawn with so a test (or anything watching)
    // can tell the debounced redraw has happened.
    function renderBody() {
        var $wrap = $root.find('.ea-table-wrap').empty();
        $wrap.attr({ 'data-filter': state.filter, 'data-hide': hideStamp(), 'data-selected': '0' });
        var sorted = sortRows();
        $root.find('.ea-hidden-note').text(hiddenNote(sorted));
        if (!state.data.indexes.length && !size(state.newIndexes)) {
            state.drawn = [];
            updateExportButton(sorted);
            $wrap.append(el('p', 'ea-empty', 'No indexes to show: your account cannot see any index.'));
            return;
        }
        var rows = shownRows(sorted.shown);
        state.drawn = rows;
        if (!rows.length) {
            updateExportButton(sorted);
            $wrap.append(el('p', 'ea-empty', noIndexesText(sorted)));
            return;
        }
        renderTable($wrap, rows);
        $wrap.attr('data-selected', String(selectionStats(rows).ticked));
        updateExportButton(sorted);
    }

    // ---------------------------------------------------------------- CSV export
    //
    // Built here from the saved model (state.data), never from the pending map: the file is a
    // record of what Splunk holds. Rows follow the filter and the hide boxes. Nothing goes to the
    // server.

    function updateExportButton(sorted) {
        $root.find('.ea-export').text(state.filter || sorted.total ? 'Export filtered CSV' : 'Export CSV')
            .prop('disabled', state.busy || !sorted.shown.length);
    }

    function exportRows(rows) {
        var head = ['index', 'app', 'type', 'disabled', 'size_mb', 'events', 'earliest', 'latest'];
        $.each(state.data.fields, function (i, field) { head.push(field.name); });
        head.push('homePath', 'coldPath');
        var out = [head];
        $.each(rows, function (i, row) {
            var line = [row.name, row.app, row.datatype === 'metric' ? 'Metrics' : 'Events',
                row.disabled ? 'Yes' : 'No',
                row.size_mb === null ? '' : row.size_mb, row.events === null ? '' : row.events,
                row.earliest ? isoUtc(row.earliest) : '', row.latest ? isoUtc(row.latest) : ''];
            $.each(state.data.fields, function (j, field) { line.push(row.values[field.name]); });
            line.push(row.home_path, row.cold_path);
            out.push(line);
        });
        return out;
    }

    function exportFileName() {
        var now = new Date();
        return 'easyadmin-indexes-' + now.getFullYear() + '-' + pad(now.getMonth() + 1) + '-' +
            pad(now.getDate()) + '.csv';
    }

    function exportCsv() {
        var sorted = sortRows();
        var rows = sorted.shown;
        if (!rows.length) { return; }
        var table = exportRows(rows);
        var fileName = exportFileName();
        var blob = new Blob([csvText(table)], { type: 'text/csv;charset=utf-8' });
        var url = URL.createObjectURL(blob);
        var link = document.createElement('a');
        link.href = url;
        link.download = fileName;
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
        setTimeout(function () { URL.revokeObjectURL(url); }, 1000);

        var lines = ['Exported ' + fileName + ': ' + rows.length + ' index(es), ' +
            (table[0].length) + ' column(s).'];
        if (state.filter) {
            lines.push('Only the indexes matching "' + state.filter + '" were exported.');
        }
        $.each(hideRules(), function (i, rule) {
            if (sorted.hidden[rule.key]) {
                lines.push(sorted.hidden[rule.key] + ' ' + rule.word + ' index(es) were left out.');
            }
        });
        var left = 0;
        var shown = newMap();
        $.each(rows, function (i, row) { shown[row.name] = true; });
        var cellKey;
        for (cellKey in state.pending) {
            if (shown[cellKey.split(SEP)[0]]) { left += 1; }
        }
        if (left) {
            lines.push(left + ' unsaved change(s) were left out: the file holds what Splunk has saved.');
        }
        if (size(state.newIndexes)) {
            lines.push(size(state.newIndexes) + ' staged new index(es) were left out: the file holds what ' +
                'Splunk has saved.');
        }
        state.message = { kind: 'info', lines: lines };
        render();
    }

    // ------------------------------------------------- New index and Clone
    //
    // One inline form at a time. Its draft lives in state.form, so a redraw (a message, a reload)
    // keeps what was typed. Staging puts the index in state.newIndexes; nothing reaches Splunk until
    // Save, which creates new indexes before it writes any edit. The server checks everything again.

    function cannotCreate() {
        if (state.data.apps.length) { return ''; }
        return state.data.apps_error ||
            'Your account cannot write to any app, so there is no app to create an index in.';
    }

    function newIndexButton() {
        var unavailable = cannotCreate();
        return el('button', 'btn ea-new-index-open', 'New index...').attr({
            type: 'button', title: unavailable || 'Stage a new index. It is created when you save.'
        }).prop('disabled', state.busy || !!unavailable).on('click', function () { openForm(null); });
    }

    function indexNameTaken(name) {
        var wanted = name.toLowerCase();
        var found = false;
        $.each(state.data.indexes, function (i, row) {
            if (row.name.toLowerCase() === wanted) { found = true; }
        });
        return found;
    }

    // The index that keeps its data in the folder a new index of this name would get, else null.
    function folderOwner(name) {
        var prefix = '$SPLUNK_DB/' + name + '/';
        var owner = null;
        $.each(state.data.indexes, function (i, row) {
            if (owner === null && (row.home_path.indexOf(prefix) === 0 || row.cold_path.indexOf(prefix) === 0)) {
                owner = row.name;
            }
        });
        return owner;
    }

    // Why the name cannot be used, as a sentence, in the order the server's check uses; or ''.
    // ``touched`` is false for an empty field nobody has typed in yet: it is not valid, but it is
    // not an error either.
    function indexNameProblem(name, touched) {
        if (!name) { return { valid: false, message: touched ? 'Enter an index name.' : '' }; }
        var message = '';
        var owner;
        if (name.length > INDEX_NAME_MAX) {
            message = 'An index name can be at most ' + INDEX_NAME_MAX + ' characters.';
        } else if (name !== name.toLowerCase()) {
            message = 'Use lower case: Splunk refuses capitals in index names.';
        } else if (/^[_-]/.test(name)) {
            message = 'Start with a lower-case letter or a digit: names starting with "_" or "-" are Splunk\'s own.';
        } else if (!INDEX_NAME_RE.test(name)) {
            message = 'Use lower-case letters, digits, "_" and "-" only.';
        } else if ($.inArray(name, RESERVED) !== -1) {
            message = '"' + name + '" is reserved by Splunk and cannot name an index.';
        } else if (indexNameTaken(name)) {
            message = 'An index named "' + name + '" already exists.';
        } else if (state.newIndexes[name]) {
            message = 'A new index named "' + name + '" is already staged.';
        } else if ((owner = folderOwner(name)) !== null) {
            message = 'Splunk would keep this index in the folder $SPLUNK_DB/' + name + ', which index "' +
                owner + '" already uses.';
        } else if (size(state.newIndexes) >= MAX_NEW_INDEXES) {
            message = 'At most ' + MAX_NEW_INDEXES + ' new indexes can be staged at once. Save or discard some first.';
        }
        return { valid: !message, message: message };
    }

    function copyName(source) {
        return common.copyName(source, INDEX_NAME_MAX, function (name) {
            return indexNameTaken(name) || !!state.newIndexes[name] || $.inArray(name, RESERVED) !== -1;
        });
    }

    function appOffered(name) {
        var found = false;
        $.each(state.data.apps, function (i, app) {
            if (app.name === name) { found = true; }
        });
        return found;
    }

    // "Label (name)" when the two differ, so two apps with the same label can be told apart.
    function appText(app) {
        return app.label === app.name ? app.name : app.label + ' (' + app.name + ')';
    }

    function appTextOf(name) {
        var text = name;
        $.each(state.data.apps, function (i, app) {
            if (app.name === name) { text = appText(app); }
        });
        return text;
    }

    function openForm(cloneOf) {
        if (state.busy || cannotCreate()) { return; }
        var source = cloneOf ? state.byName[cloneOf] : null;
        var form = { cloneOf: cloneOf, name: cloneOf ? copyName(cloneOf) : '', touched: !!cloneOf,
            datatype: source ? source.datatype : 'event', app: state.data.default_app, why: '' };
        if (source) {
            if (appOffered(source.app)) {
                form.app = source.app;
            } else {
                form.why = '"' + cloneOf + '" is defined in ' + (source.app ? 'the app "' + source.app + '"' : 'an app') +
                    ', which is not an app you can create indexes in, so the app starts as ' +
                    appTextOf(form.app) + '. Choose another if you prefer.';
            }
        }
        state.form = form;
        render();
        $root.find('.ea-new-index-name').trigger('focus');
    }

    function closeForm() {
        var opener = state.form ? state.form.cloneOf : null;
        state.form = null;
        render();
        var $back = $root.find('.ea-new-index-open');
        if (opener) {
            $back = $root.find('.ea-clone').filter(function () {
                return this.getAttribute('data-index') === opener;
            });
        }
        $back.first().trigger('focus');
    }

    function stageForm() {
        var form = state.form;
        var check = indexNameProblem(form.name, true);
        if (!check.valid) {
            form.touched = true;
            renderFormNote(check);
            return;
        }
        var source = form.cloneOf ? state.byName[form.cloneOf] : null;
        var fresh = { name: form.name, datatype: source ? source.datatype : form.datatype, app: form.app,
            cloneOf: form.cloneOf, values: {}, seq: ++newSeq, error: '' };
        var notCopied = [];
        $.each(state.data.fields, function (i, field) {
            var value = source ? source.values[field.name] : '';
            // A value of the source that the server would refuse for a new index (it cannot be
            // saved, and would refuse the whole save) is left empty and said.
            if (value !== '' && valueProblem(field, value)) {
                notCopied.push(field.label + ' ' + value);
                value = '';
            }
            fresh.values[field.name] = value;
        });
        fresh.row = { name: fresh.name, staged: true, editable: true, internal: false, disabled: false,
            app: fresh.app, datatype: fresh.datatype, size_mb: null, events: null, earliest: null,
            latest: null, home_path: '', cold_path: '', values: fresh.values };
        state.newIndexes[fresh.name] = fresh;
        state.form = null;
        var lines = ['Staged a new index "' + fresh.name + '". Save to create it.'];
        if (fresh.cloneOf) {
            lines[0] += ' It starts with the type and retention and size settings of "' + fresh.cloneOf + '"; its ' +
                'paths are Splunk\'s defaults for the new name, and no data is copied.';
        }
        if (notCopied.length) {
            lines.push('Not copied, because Splunk would refuse the value for a new index: ' + notCopied.join(', ') + '.');
        }
        if (state.filter && !nameMatches(fresh.name)) {
            lines.push('The filter "' + state.filter + '" hides it. Clear the filter to see it.');
        }
        state.message = { kind: 'info', lines: lines };
        render();
        $root.find('.ea-save').trigger('focus');
    }

    // Drops a staged index and the refused texts held for its settings.
    function dropNewIndex(name, keepSelection) {
        delete state.newIndexes[name];
        if (!keepSelection) { delete state.selected[name]; }
        var cellKey;
        for (cellKey in state.invalid) {
            if (cellKey.split(SEP)[0] === name) { delete state.invalid[cellKey]; }
        }
    }

    function formHelp(form) {
        if (!form.cloneOf) {
            return 'Splunk keeps the new index in its default folders for the name, so it needs no restart. ' +
                'A setting left empty uses Splunk\'s default. The type and app are chosen now.';
        }
        return 'The new index starts with the type and retention and size settings of "' + form.cloneOf + '", ' +
            'shown as unsaved values you can edit first. Its paths are Splunk\'s defaults for the new name, ' +
            'and no data is copied.' + (form.why ? ' ' + form.why : '');
    }

    function renderFormNote(check) {
        common.nameFormNote($root, 'ea-new-index', check, {
            busy: state.busy, validTitle: 'Stage the index; it is created when you save.',
            emptyTitle: 'Enter an index name first.'
        });
    }

    function renderForm() {
        var form = state.form;
        if (!form || !state.data.can_edit) { return null; }
        formSeq += 1;
        var extra = [];
        if (form.cloneOf) {
            extra.push(el('span', 'ea-new-index-fixed', typeText(form.datatype) + ', as ' + form.cloneOf));
        } else {
            var typeId = 'ea-new-index-type-' + formSeq;
            var $type = el('select', 'ea-new-index-type').attr('id', typeId)
                .append(el('option', null, 'Events').val('event'))
                .append(el('option', null, 'Metrics').val('metric'))
                .val(form.datatype).on('change', function () { form.datatype = $(this).val(); });
            extra.push(el('label', 'ea-label', 'Type').attr('for', typeId), $type);
        }
        var appId = 'ea-new-index-app-' + formSeq;
        var $app = el('select', 'ea-new-index-app').attr('id', appId);
        $.each(state.data.apps, function (i, app) {
            $app.append(el('option', null, appText(app)).val(app.name));
        });
        $app.val(form.app).on('change', function () { form.app = $(this).val(); });
        extra.push(el('label', 'ea-label', 'App').attr('for', appId), $app);
        // Drawn into the page before the note is judged, so renderFormNote can find the box.
        return common.nameForm({
            cls: 'ea-new-index',
            heading: form.cloneOf ? 'Clone ' + form.cloneOf : 'New index',
            help: formHelp(form),
            label: 'Index name',
            name: form.name,
            stageLabel: form.cloneOf ? 'Stage clone' : 'Stage index',
            extra: extra,
            onInput: function (text) {
                form.name = text;
                form.touched = true;
                renderFormNote(indexNameProblem(form.name, true));
            },
            onStage: stageForm,
            onCancel: closeForm
        });
    }

    $root.on('click', '.ea-clone', function () {
        openForm(this.getAttribute('data-index'));
    });

    // The x on a staged index's name cell.
    $root.on('click', '.ea-discard-new', function () {
        if (state.busy) { return; }
        var name = this.getAttribute('data-index');
        dropNewIndex(name);
        state.message = { kind: 'info', lines: ['Discarded the new index "' + name + '".'] };
        var wrap = $root.find('.ea-table-wrap')[0];
        var top = wrap ? wrap.scrollTop : 0;
        var left = wrap ? wrap.scrollLeft : 0;
        render();
        wrap = $root.find('.ea-table-wrap')[0];
        if (wrap) { wrap.scrollTop = top; wrap.scrollLeft = left; }
        $root.find('.ea-new-index-open').first().trigger('focus');
    });

    // ---------------------------------------------------------------- the page

    var HELP = 'Type a new value in a setting to stage it: its cell is outlined, and the \u00d7 beside it ' +
        'discards that change. Save opens a review of every change before anything is sent. Splunk ' +
        'applies these settings without a restart. A lower retention, total size or cold size limit can make Splunk ' +
        'freeze older data at its next check, and freezing deletes it unless the index has a frozen ' +
        'archive. 0 for a home or cold size limit means no limit. A change is saved in the app that ' +
        'defines the index. Filter indexes shows only the indexes whose name contains the text (put a ' +
        'name in double quotes to show only that index); an index with an unsaved change stays when ' +
        'Hide internal indexes is ticked. Hide disabled indexes hides the indexes tagged Disabled (Splunk is ' +
        'not indexing into them); an index with an unsaved change stays. Hide read-only indexes hides the indexes tagged read-only (Splunk ' +
        'does not let your account change them); an index with an unsaved change stays. Size, events and times are read-only and come from Splunk. ' +
        'New index... and Clone... stage a new index: its name is checked as you type, you choose its type ' +
        'and app, and it is created when you save. Its paths are Splunk\'s defaults for the new name, and ' +
        'a setting left empty uses Splunk\'s default. A staged index is outlined and badged "new"; its \u00d7 ' +
        'discards it. Tick the box beside an index to select it (the box in the header selects every ' +
        'index shown that you can change). A staged value then shows Copy to N selected: it stages the same value on ' +
        'each selected index shown, and each is an ordinary unsaved change you can review or discard. This page does not delete, disable or move an index; use Settings > Indexes for those.';

    function renderLegend() {
        return el('div', 'ea-legend').append(common.helpDisclosure(state.helpOpen, function (open) {
            state.helpOpen = open;
        }, HELP));
    }

    function render() {
        flushFilters();
        applyTheme();
        $root.empty();
        if (!state.data) {
            $root.append(renderMessage());
            if (!state.busy && !state.message) {
                $root.append(el('p', null, 'Loading indexes...'));
            }
            if (!state.busy && state.message) {
                // The first load failed: there is no toolbar yet, so offer a retry here.
                $root.append(el('button', 'btn ea-retry', 'Try again').attr('type', 'button').on('click', function () {
                    state.message = null;
                    load();
                }));
            }
            return;
        }
        $root.append(renderToolbar());
        var $form = renderForm();
        if ($form) {
            $root.append($form);
            renderFormNote(indexNameProblem(state.form.name, state.form.touched));
        }
        $root.append(renderViewOptions());
        $root.append(renderMessage());
        $root.append(renderLegend());
        $root.append(el('div', 'ea-table-wrap'));
        renderBody();
        updateSaveButtons();
        drawReview();
        if (state.focusAfterApply && !state.busy) {
            // After a save the page is redrawn and focus would be lost: Save if failures kept
            // changes staged, otherwise the filter.
            state.focusAfterApply = false;
            focusSaveOrFilter();
        }
    }

    // A size refusal, or the outcome of a copy, described the staged set as it was: any change to
    // it ends the message. Ticking a box changes no staged value, so it does not.
    function clearCopyMessage() {
        if (state.message && (state.message.cap || state.message.copy)) {
            state.message = null;
            $root.find('.ea-messages').replaceWith(renderMessage());
        }
    }

    function refreshCounts() {
        clearCopyMessage();
        updateSaveButtons();
    }

    // One delegated handler for every field. "change" fires once editing is done, not on each
    // keystroke. A value the server would refuse is not staged (a save would be refused whole): it
    // is held in state.invalid so a redraw keeps what was typed, and any value staged earlier in
    // this cell is dropped because the field no longer shows it.
    $root.on('change', '.ea-setting-input', function () {
        var name = this.getAttribute('data-index');
        var field = this.getAttribute('data-field');
        var cellKey = key(name, field);
        var loaded = loadedValue(name, field);
        var raw = $(this).val();
        var fresh = state.newIndexes[name];
        var problem = fresh && !$.trim(raw) ? '' : valueProblem(state.fields[field], raw);
        if (fresh) {
            // A staged index has no saved value to compare with: the text is the value, and empty
            // is Splunk's default. A refused text is held back, as for a saved one.
            if (problem) {
                state.invalid[cellKey] = raw;
            } else {
                delete state.invalid[cellKey];
                fresh.values[field] = $.trim(raw) ? canonical(raw) : '';
                fresh.error = '';
            }
        } else if (problem) {
            state.invalid[cellKey] = raw;
            delete state.pending[cellKey];
        } else {
            delete state.invalid[cellKey];
            var value = canonical(raw);
            if (value === loaded) {
                delete state.pending[cellKey];
            } else {
                state.pending[cellKey] = { value: value, previous: loaded };
            }
        }
        var $cell = $(this).closest('td');
        $cell.toggleClass('ea-changed', cellKey in state.pending);
        markProblem(this);
        // Add the x only if there is none: a recreated button would swallow the click that caused
        // this blur (change fires on mousedown, click on mouseup).
        var $row = $cell.find('.ea-setting-row');
        var $button = $row.find('.ea-discard-one');
        if (cellKey in state.pending || cellKey in state.invalid) {
            if (!$button.length) {
                $row.append(discardButton({ name: name }, state.fields[field]));
            }
        } else {
            $button.remove();
        }
        syncCopyButton($row, name, field);
        refreshCounts();
    });

    // Adds the cell's copy button when it has a value to copy, removes it when it has none, and
    // otherwise only refreshes it: the one pressed right after typing must be the same element.
    function syncCopyButton($row, name, field) {
        var $cell = $row.closest('td');
        var $button = $cell.find('.ea-copy-selected');
        if (copySource(name, field) === null) {
            $button.remove();
            return;
        }
        if (!$button.length) {
            $button = copyButton(name, field);
            $row.after($button);
        }
        updateCopyButton($button, selectionStats(state.drawn));
    }

    // While typing: only the note, so a bad value is told at once. Nothing is staged here; that
    // waits for "change".
    $root.on('input', 'input.ea-setting-input', function () {
        markProblem(this);
    });

    // The x beside a staged setting. Updated in place, not with render(), so the table keeps its
    // scroll position; focus goes back to the field.
    $root.on('click', '.ea-setting-cell .ea-discard-one', function () {
        if (state.busy) { return; }
        var name = this.getAttribute('data-index');
        var field = this.getAttribute('data-field');
        var $cell = $(this).closest('td');
        var $input = $cell.find('.ea-setting-input');
        delete state.pending[key(name, field)];
        delete state.invalid[key(name, field)];
        $input.val(loadedValue(name, field) || '');
        markProblem($input);
        $cell.removeClass('ea-changed');
        $cell.find('.ea-copy-selected').remove();
        $(this).remove();
        refreshCounts();
        $input.trigger('focus');
    });

    // A tick box: the selection and what depends on it are updated in place, never redrawn.
    $root.on('change', '.ea-select-row', function () {
        var name = this.getAttribute('data-index');
        if (this.checked) { state.selected[name] = true; } else { delete state.selected[name]; }
        selectionChanged();
    });

    $root.on('change', '.ea-select-all', function () {
        var on = this.checked;
        $root.find('.ea-select-row').each(function () {
            if (this.disabled) { return; }
            this.checked = on;
            if (on) { state.selected[this.getAttribute('data-index')] = true; }
            else { delete state.selected[this.getAttribute('data-index')]; }
        });
        selectionChanged();
    });

    $root.on('click', '.ea-copy-selected', function () {
        copyToSelected(this.getAttribute('data-index'), this.getAttribute('data-field'));
    });

    // Leaving with unsaved changes silently discards them; let the browser ask.
    $(window).on('beforeunload', function () {
        if (pendingCount() || size(state.invalid)) {
            return 'There are unsaved index changes.';
        }
        return undefined;
    });

    start();
}, function (err) {
    // A script this page needs did not load: most often easyadmin_common.js, the helpers the pages
    // share (an interrupted download, or a Splunk Web that ran this script before that one).
    // Without this the panel would say "Loading..." for ever. Plain DOM, because the shared
    // helpers may be what is missing; the module names come from RequireJS, not from data, and go
    // in as text.
    require(['splunkjs/mvc/simplexml/ready!'], function () {
        var root = document.getElementById('easyadmin-indexes');
        if (!root) { return; }
        // The shared splunkIsDark lives in the file that failed, so this repeats its rule: the
        // first opaque background behind the panel, dark when its luminance is below 0.2. It
        // runs before the alert is drawn so the message is never a pale box on a dark page.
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
        root.classList.toggle('ea-dark', dark);
        var missing = (err && err.requireModules) || [];
        var message = document.createElement('div');
        message.className = 'ea-message ea-error';
        message.setAttribute('role', 'alert');
        message.textContent = 'Index management could not start: '
            + (missing.length ? 'the script "' + missing.join('", "') + '" did not load. '
                : 'a script it needs did not load. ')
            + 'Reload the page. If this keeps happening, reinstall the Easy Admin app.';
        root.textContent = '';
        root.appendChild(message);
    });
});
