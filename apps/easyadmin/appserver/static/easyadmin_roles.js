/*
 * Easy Admin - role management page.
 *
 * Renders the role model returned by the app's REST endpoint as tabs:
 *
 *   matrix tabs    a grid of checkboxes, roles down the side and items
 *                  (indexes, capabilities, roles) across the top
 *   settings tabs  a grid of fields, roles down the side and settings across
 *
 * It tracks every cell the user has changed, on every tab, and submits all of
 * them in one request. Save first opens a "Review changes" panel listing every staged change,
 * each with its own x; its Apply button sends the request. Nothing is sent before that.
 *
 * On the settings tabs a tick box beside each role selects it; a staged value, or a saved one while
 * its field has focus, then offers "Copy to N selected", which stages the same value for those roles.
 * The one selection serves all three tabs, whose rows are the same roles.
 *
 * Rendering only: what a cell means, validation and the writes themselves all
 * live server-side in bin/easyadmin_core.py, where they are unit tested.
 *
 * Every name and value shown here comes from the server and is inserted with
 * text(), val() or attr(), never as HTML, so a role, index or setting with
 * markup in it cannot inject script into an administrator's session.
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
    var ENDPOINT = splunkUtil.make_url('/splunkd/__raw/services/easyadmin/roles');

    var $root = $('#easyadmin-roles');

    // What a new role may be called. Mirrors easyadmin_core (ROLE_NAME_RE, MAX_ROLE_NAME,
    // MAX_NEW_ROLES); an asset test keeps them equal. The server checks again.
    var ROLE_NAME_RE = /^[a-z0-9][a-z0-9_.-]*$/;
    var ROLE_NAME_MAX = 100;
    var MAX_NEW_ROLES = 100;

    // The Delete panel looks for objects whose permissions name the role with App management's own
    // endpoint, as the signed-in user. Each list in the panel is cut at this many names.
    var APPS_ENDPOINT = splunkUtil.make_url('/splunkd/__raw/services/easyadmin/apps');
    var DELETE_LIST_CUT = 20;

    // ---------------------------------------------------------------- shared helpers
    //
    // The helpers both management pages use (theme, CSV, select-all boxes, ...) live in
    // easyadmin_common.js. The dashboard's script= attribute loads that file first, which
    // defines the module this page asks for above. What differs per page (the root element,
    // which cells a select-all box covers, what to do before loading) is passed in here.
    var SEP = common.SEP;
    var newMap = common.newMap;
    var key = common.key;
    var size = common.size;
    var el = common.el;
    var quoted = common.quoted;
    var quotedList = common.quotedList;
    var errorText = common.errorText;
    var fitColumnHeads = common.fitColumnHeads;
    var redrawAfterPress = common.afterPress($root);
    var copyCell = common.copyCell($root, redrawAfterPress, 'data-role', {
        offers: function (name, field) { return copySource(name, fieldNamed(field)) !== null; },
        sync: function ($row, name, field) { syncCopyButton($row, name, field); }
    });
    var rowCells = common.rowCells;
    var columnCells = common.columnCells;
    var explainCell = common.explainCell;
    var csvText = common.csvText;
    var pad = common.pad;
    var parseList = common.parseList;

    function applyTheme() {
        common.applyTheme($root);
    }

    function lineChanged(input) {
        common.lineChanged(input, cellEligible);
    }

    function refreshSelectBoxes(table) {
        common.refreshSelectBoxes(table, cellEligible);
    }

    // Reads the saved theme preference, reloads in that theme if Splunk drew the other one,
    // and only then loads the data.
    function start() {
        common.start($root, function () {
            state.busy = true;
            render();
        }, load);
    }

    var state = {
        data: null,          // last model from the server
        tabId: null,         // the tab on show
        fieldByTab: {},      // matrix tab id -> the attribute it is showing
        filterByTab: {},     // matrix tab id -> column filter text the grid shows
        filterDraftByTab: {},// matrix tab id -> what its Filter columns field holds
        helpOpen: false,     // How this page works is open (kept for the visit, never stored)
        roleFilter: '',      // role filter text the grid shows (every tab)
        roleFilterDraft: '', // what the Filter roles field holds
        hideInternal: true,      // Hide internal indexes (page-wide, not remembered)
        hideDisabled: false,     // Hide disabled indexes (page-wide, not remembered)
        hideEmptyRows: false,    // Hide rows with no ticks
        hideEmptyColumns: false, // Hide columns with no ticks
        grid: null,              // what the matrix on show was drawn with (see shownGrid)
        extraColumns: {},    // matrix tab id -> names typed in by the user
        matrixPending: newMap(),   // role+field+item -> true (grant) / false (revoke)
        settingsPending: newMap(), // role+field -> {value, previous}
        settingsRefused: newMap(), // role+field -> the text typed, held back because it cannot be saved
        explicit: newMap(),  // role+field+item -> true for entries listed on the role
        newRoles: newMap(),  // name -> {name, cloneOf, initial}: roles staged with New role or Clone
        form: null,          // the open New role / Clone form: {cloneOf, name, touched}
        deleteRoles: newMap(),   // name -> {users, importers, objects}: roles staged for deletion (the counts are what the panel said)
        deleteForm: null,    // the open Delete panel: {name, loading, error, refs, token}
        exportInheritance: true,   // CSV: mark inherited cells and add (imported) columns
        selected: newMap(),  // role name -> true: ticked on a settings tab (one selection for all three; kept for the visit, never stored)
        drawn: [],           // the roles the settings tab on show has a row for (what a copy can reach)
        busy: false,
        review: false,       // the Review changes panel is open (Save opens it, Apply sends)
        focusAfterApply: false,  // after a save, put focus back on Save (or the filter) once redrawn
        message: null        // {kind: 'error' | 'success' | 'info', lines: [..]}
    };

    // A staged new role, and a staged deletion, is one change of its own, besides the ticks and values
    // staged for it.
    function pendingCount() {
        return size(state.matrixPending) + size(state.settingsPending) + size(state.newRoles) +
            size(state.deleteRoles);
    }

    function listsColumn(tab, name) {
        var found = false;
        $.each(tab.columns, function (i, column) {
            if (column.name === name) { found = true; }
        });
        return found;
    }

    // The Inheritance tab lists roles as columns; a staged new role is one too.
    function isRoleTab(tab) {
        return tab.type === 'matrix' && tab.fields.length === 1 && tab.fields[0].name === 'imported_roles';
    }

    function columnExists(tab, name) {
        return listsColumn(tab, name) || (isRoleTab(tab) && !!state.newRoles[name]);
    }

    // Columns typed in by the user that no role has on the server yet: staged
    // changes of their own, counted from the model so the count cannot drift.
    function addedColumnCount() {
        var count = 0;
        if (!state.data) { return 0; }
        $.each(state.data.tabs, function (i, tab) {
            if (tab.type !== 'matrix') { return; }
            $.each(state.extraColumns[tab.id] || [], function (j, name) {
                if (!columnExists(tab, name)) { count += 1; }
            });
        });
        return count;
    }

    function currentTab() {
        var found = null;
        $.each(state.data.tabs, function (i, tab) {
            if (tab.id === state.tabId) { found = tab; }
        });
        return found;
    }

    // Lists are compared as sets: splunkd stores them sorted, not as written.
    function sameList(a, b) {
        if (a.length !== b.length) { return false; }
        var seen = newMap();
        $.each(a, function (i, item) { seen[item] = true; });
        for (var i = 0; i < b.length; i += 1) {
            if (!seen[b[i]]) { return false; }
        }
        return true;
    }

    // ---------------------------------------------------------------- data

    function indexExplicit(data) {
        var map = newMap();
        $.each(data.tabs, function (i, tab) {
            if (tab.type !== 'matrix') { return; }
            $.each(tab.cells, function (role, fields) {
                $.each(fields, function (field, cell) {
                    $.each(cell.explicit, function (k, item) {
                        map[key(role, field, item)] = true;
                    });
                });
            });
        });
        return map;
    }

    // The value the server holds, or null when the role is not saved (a staged new role).
    function settingValue(role, field) {
        var found = null;
        $.each(state.data.tabs, function (i, tab) {
            if (tab.type === 'settings' && tab.values[role] && tab.values[role][field]) {
                found = tab.values[role][field].value;
            }
        });
        return found;
    }

    // Why the caller cannot change this setting of a saved role (a default app kept in user
    // preferences that the caller may not write), or null. The text is from the server.
    function settingLocked(role, field) {
        var found = null;
        $.each(state.data.tabs, function (i, tab) {
            if (tab.type === 'settings' && tab.values[role] && tab.values[role][field] &&
                    tab.values[role][field].locked) {
                found = tab.values[role][field].locked;
            }
        });
        return found;
    }

    // The server's sentence ("Only roles that ... can change a role's default app.") as the end of
    // another one, after a colon.
    function lowerFirst(text) {
        return text.charAt(0).toLowerCase() + text.slice(1);
    }

    // What a setting field starts from: the saved value, or for a staged new role its starting
    // value (a clone's copy of the source, nothing for New role). Staging compares with this.
    function settingBase(role, field, kind) {
        var fresh = state.newRoles[role];
        if (!fresh) { return settingValue(role, field); }
        if (fresh.initial && fresh.initial[field] !== undefined) { return fresh.initial[field]; }
        return kind === 'list' ? [] : '';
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
            state.explicit = indexExplicit(data);
            if (!state.tabId && data.tabs.length) {
                state.tabId = data.tabs[0].id;
            }
            $.each(data.tabs, function (i, tab) {
                if (tab.type === 'matrix' && !state.fieldByTab[tab.id]) {
                    state.fieldByTab[tab.id] = tab.fields[0].name;
                }
            });
            // A column the server now lists (a save gave it to a role) is an
            // ordinary column, not an added one: forget it, or it would come
            // back as "added here" when its last tick is removed.
            $.each(data.tabs, function (i, tab) {
                if (tab.type !== 'matrix' || !state.extraColumns[tab.id]) { return; }
                state.extraColumns[tab.id] = $.grep(state.extraColumns[tab.id], function (name) {
                    return !listsColumn(tab, name);
                });
            });
            // A staged role whose name now exists was created elsewhere: keep the saved one.
            var saved = newMap();
            $.each(data.roles, function (i, role) { saved[role.name] = true; });
            var lines = [];
            var name;
            for (name in state.newRoles) {
                if (saved[name]) {
                    var dropped = dropNewRole(name);
                    lines.push('A role named ' + quoted(name) + ' was created elsewhere since you staged it. ' +
                        'The staged role and its ' + dropped + ' unsaved change(s) were discarded.');
                }
            }
            if (state.form && state.form.cloneOf && !saved[state.form.cloneOf]) { state.form = null; }
            if (lines.length) {
                state.message = { kind: 'info', lines: lines.concat(state.message ? state.message.lines : []) };
            }
            // A staged deletion of a role that is gone, or that can no longer be deleted (a refusal now
            // applies: it was given a user's last role, say), is dropped, and the person is told why.
            var byName = newMap();
            $.each(data.roles, function (i, role) { byName[role.name] = role; });
            var gone = [];
            for (name in state.deleteRoles) {
                var target = byName[name];
                if (!target) {
                    delete state.deleteRoles[name];
                    gone.push('The role ' + quoted(name) + ' no longer exists, so its staged deletion was dropped.');
                } else if (!target.delete || !target.delete.allowed) {
                    delete state.deleteRoles[name];
                    gone.push('The staged deletion of ' + quoted(name) + ' was dropped: ' +
                        (target.delete ? target.delete.reason : name + ' cannot be deleted here.'));
                }
            }
            if (state.deleteForm && !(byName[state.deleteForm.name] && byName[state.deleteForm.name].delete &&
                    byName[state.deleteForm.name].delete.allowed)) {
                state.deleteForm = null;
            }
            if (gone.length) {
                // After what is there: a save's own result comes first and keeps its kind.
                state.message = state.message ?
                    { kind: state.message.kind, lines: state.message.lines.concat(gone) } :
                    { kind: 'info', lines: gone };
            }
            // A pending change the server state now already satisfies is no
            // longer a change (someone else made it, or the save applied it).
            for (name in state.matrixPending) {
                if (state.matrixPending[name] === (state.explicit[name] === true)) {
                    delete state.matrixPending[name];
                }
            }
            // A value held back because it cannot be saved stays whatever the server shows, as a pending
            // one does, unless its role is gone, or the server now holds that very text (someone saved
            // it elsewhere): then nothing would be sent for it, which problemWith treats as no problem,
            // so keeping it held back would leave an unmarked field with an x and a confirmation
            // that names it as left out.
            var known = newMap();
            $.each(data.roles, function (i, role) { known[role.name] = true; });
            for (name in state.settingsRefused) {
                var held = name.split(SEP);
                if (!known[held[0]] ||
                        String(state.settingsRefused[name]).trim() === settingValue(held[0], held[1])) {
                    delete state.settingsRefused[name];
                }
            }
            var locked = [];
            for (name in state.settingsPending) {
                var parts = name.split(SEP);
                var now = settingValue(parts[0], parts[1]);
                var wanted = state.settingsPending[name].value;
                if (now !== null && ($.isArray(now) ? sameList(now, wanted) : now === wanted)) {
                    delete state.settingsPending[name];
                } else if (settingLocked(parts[0], parts[1])) {
                    // A save found the default app locked for this account (or it became so): it
                    // cannot be saved, so it does not stay staged, and the person is told.
                    locked.push('The staged default app of ' + quoted(parts[0]) + ' was dropped: ' +
                        lowerFirst(settingLocked(parts[0], parts[1])));
                    delete state.settingsPending[name];
                }
            }
            if (locked.length) {
                if (state.message && state.message.unsavedHead && !pendingCount() &&
                        !size(state.settingsRefused)) {
                    // Nothing the save left staged still shows: the first line must not say it does.
                    state.message.lines[0] = state.message.lines[0]
                        .replace(/ and still show as unsaved:$/, ':');
                }
                state.message = state.message ?
                    { kind: state.message.kind, lines: state.message.lines.concat(locked) } :
                    { kind: 'info', lines: locked };
            }
            pruneSelection();
        }).fail(function (xhr) {
            state.message = common.readFailed(state.message, 'roles', 'table', errorText(xhr));
        }).always(function () {
            state.busy = false;
            render();
        });
    }

    // ------------------------------------------- selection (Providers, Restrictions, Resources)

    // The tick boxes only choose which roles a copy reaches. A role staged for deletion has a
    // disabled box and can never be in the selection; a staged new role is like any other.
    function tickable(role) {
        return !!(state.data.can_edit && !state.deleteRoles[role.name]);
    }

    // Computed once per pass so a table of thousands is not walked once per button.
    function selectionStats(roles) {
        var stats = common.selectionStats(roles, state.selected, tickable);
        stats.kept = newMap();   // per field, the ticked roles a copy must leave out (keptNames)
        return stats;
    }

    function listedRoles() {
        var listed = newMap();
        $.each(allRoles(), function (i, role) { listed[role.name] = role; });
        return listed;
    }

    // A role that has gone, or is staged for deletion, leaves the selection: a role of the same
    // name made later starts unticked.
    function pruneSelection() {
        var listed = listedRoles();
        var name;
        for (name in state.selected) {
            if (!(listed[name] && tickable(listed[name]))) { delete state.selected[name]; }
        }
    }

    function fieldNamed(name) {
        var found = null;
        $.each(state.data.tabs, function (i, tab) {
            if (tab.type !== 'settings') { return; }
            $.each(tab.fields, function (j, field) { if (field.name === name) { found = field; } });
        });
        return found;
    }

    // A value in a message and a button name: as the review says it.
    function settingText(field, value) {
        return common.reviewValueText(value, field.kind === 'app' ? '(not set)' : undefined);
    }

    // What "Copy to N selected" on this cell would copy, or null when there is no such button: a
    // staged value the server would accept, or, while the cell has focus, the role's saved one
    // (savedSource). Never the "imported:" one, and for a default app only one the account can still
    // see (the server refuses any other, and with it the whole save).
    function copySource(name, field) {
        var cellKey = key(name, field.name);
        if (cellKey in state.settingsRefused) { return null; }
        if (!(cellKey in state.settingsPending)) {
            return copyCell.is(name, field.name) ? savedSource(name, field) : null;
        }
        var value = state.settingsPending[cellKey].value;
        return field.kind === 'app' && value !== '' && !appKnown(value) ? null : value;
    }

    // The role's own saved value as typing it would send it, or null when there is none or the
    // server would refuse it on another role (and with it the whole save). From the model, not the
    // field: an input drops the line breaks of a search filter. A staged new role has no saved
    // value, so a clone's untouched starting values give null.
    function savedSource(name, field) {
        var value = settingValue(name, field.name);
        if (value === null) { return null; }
        value = field.kind === 'list' ? $.map(value, function (item) { return item.trim() || null; }) : value.trim();
        if (!value.length) { return null; }
        // Not appKnown, which is true when Splunk did not list the apps: a save that sets one lists them
        // again, and is refused whole when it cannot.
        if (field.kind === 'app' && !Object.prototype.hasOwnProperty.call(knownApps(), value)) { return null; }
        // Not problemWith: it accepts whatever Splunk already holds.
        return common.settingProblem(String(value), field.kind, field) ? null : value;
    }

    // Why a copy of this field must leave a ticked role out, as the end of a sentence, or ''. A
    // default app the account cannot change would be refused at Save. An empty list is not put on a
    // brand-new role: the page holds it as "Splunk default" (Splunk gives a new role every
    // provider), so "already holds it" would be untrue and staging it would send nothing.
    function keptReason(name, field, value) {
        var fresh = state.newRoles[name];
        if (!fresh) {
            var locked = settingLocked(name, field.name);
            return locked ? lowerFirst(locked) : '';
        }
        return field.kind === 'list' && !value.length && !fresh.cloneOf
            ? 'a new role starts with Splunk\'s default, and an empty list cannot be set before it is created.' : '';
    }

    // Once per field and pass: the answer does not depend on the source.
    function keptNames(stats, field, value) {
        var id = field.name + (field.kind === 'list' && !value.length ? SEP : '');
        if (!stats.kept[id]) {
            var kept = stats.kept[id] = newMap();
            var name;
            for (name in stats.names) {
                var reason = keptReason(name, field, value);
                if (reason) { kept[name] = reason; }
            }
        }
        return stats.kept[id];
    }

    function cellControl(selector, name, field) {
        return $root.find(selector).filter(function () {
            return this.getAttribute('data-role') === name && this.getAttribute('data-field') === field;
        });
    }

    // N counts the other selected roles shown that the copy can reach: the source holds the value.
    function updateCopyButton($button, stats) {
        var name = $button.attr('data-role');
        var field = fieldNamed($button.attr('data-field'));
        var value = copySource(name, field);
        var count = 0;
        if (value !== null) {
            var kept = keptNames(stats, field, value);
            count = common.targetCount(stats, name) - size(kept) + (kept[name] ? 1 : 0);
        }
        common.showCopyButton($button, count ? common.copyLabel(count, field.label, settingText(field, value),
            'selected role', 'selected roles') : null);
    }

    function copyButton(name, field) {
        return el('button', 'btn-link ea-copy-selected').attr({
            type: 'button', hidden: 'hidden', 'data-role': name, 'data-field': field
        }).prop('disabled', state.busy);
    }

    function setSelectAllBox($box, stats) {
        common.setSelectAllBox($box, stats, 'role', 'roles', 'Every role shown is staged for deletion');
    }

    // Ticking changes only what depends on the selection, in place: redrawing the table would take
    // the focus off the box just ticked.
    function selectionChanged() {
        var stats = selectionStats(state.drawn);
        setSelectAllBox($root.find('.ea-select-all'), stats);
        $root.find('.ea-copy-selected').each(function () { updateCopyButton($(this), stats); });
        $root.find('.ea-table-wrap').attr('data-selected', String(stats.ticked));
    }

    // Stages the source's value on every other selected role shown, as if typed there: each gets an
    // ordinary pending change (the same review, save and server checks). Roles a filter hides are
    // left alone, and said. state.drawn, not the filter again: a typed filter waits for a pause,
    // and the roles on screen are what the button counted.
    function copyToSelected(name, fieldName) {
        if (state.busy) { return; }
        var field = fieldNamed(fieldName);
        var value = copySource(name, field);
        if (value === null) { return; }
        var stats = selectionStats(state.drawn);
        var kept = keptNames(stats, field, value);
        var copied = 0;
        var already = 0;
        var keptCounts = newMap();
        var target;
        for (target in stats.names) {
            if (target === name) { continue; }
            if (kept[target]) {
                keptCounts[kept[target]] = (keptCounts[kept[target]] || 0) + 1;
                continue;
            }
            var cellKey = key(target, fieldName);
            var base = settingBase(target, fieldName, field.kind);
            delete state.settingsRefused[cellKey];
            if (field.kind === 'list' ? sameList(value, base) : value === base) {
                already += 1;
                delete state.settingsPending[cellKey];
                continue;
            }
            state.settingsPending[cellKey] = { value: field.kind === 'list' ? value.slice() : value, previous: base };
            copied += 1;
        }
        var hidden = 0;
        var listed = listedRoles();
        for (target in state.selected) {
            if (target !== name && !stats.names[target] && listed[target]) { hidden += 1; }
        }
        redrawKeepingScroll();
        refreshTabCounts();
        if (state.review) { drawReview(); }
        var lines = common.copyOutcome({ copied: copied, already: already, hidden: hidden, label: field.label,
            value: settingText(field, value), one: 'selected role', many: 'selected roles' });
        var reason;
        for (reason in keptCounts) {
            lines.push(plural(keptCounts[reason], 'selected role was', 'selected roles were') + ' not changed: ' + reason);
        }
        state.message = { kind: 'info', copy: true, lines: lines };
        $root.find('.ea-messages').replaceWith(renderMessage());
        // The table was drawn anew: focus goes back where it was.
        var $again = cellControl('.ea-copy-selected', name, fieldName)
            .filter(function () { return !this.hasAttribute('hidden'); });
        ($again.length ? $again : cellControl('.ea-setting-input', name, fieldName)).first().trigger('focus');
    }

    function redrawKeepingScroll() {
        var wrap = $root.find('.ea-table-wrap')[0];
        var top = wrap ? wrap.scrollTop : 0;
        var left = wrap ? wrap.scrollLeft : 0;
        renderBody(currentTab());
        wrap = $root.find('.ea-table-wrap')[0];
        if (wrap) { wrap.scrollTop = top; wrap.scrollLeft = left; }
    }

    function collectChanges() {
        var changes = [];
        var name;
        var parts;
        for (name in state.matrixPending) {
            parts = name.split(SEP);
            changes.push({ role: parts[0], field: parts[1], item: parts[2],
                grant: state.matrixPending[name] });
        }
        for (name in state.settingsPending) {
            parts = name.split(SEP);
            changes.push({ role: parts[0], field: parts[1],
                value: state.settingsPending[name].value,
                previous: state.settingsPending[name].previous });
        }
        // A clone starts from every value its source shows, so each one it has not been edited
        // away from is sent too (an emptied list means none). An empty text or number is what
        // Splunk gives a new role anyway, so it is not sent.
        $.each(state.newRoles, function (roleName, fresh) {
            if (fresh.cloneOf === null) { return; }
            $.each(state.data.tabs, function (i, tab) {
                if (tab.type !== 'settings') { return; }
                $.each(tab.fields, function (j, field) {
                    if (key(roleName, field.name) in state.settingsPending) { return; }
                    var value = fresh.initial[field.name];
                    if (value === undefined || (field.kind !== 'list' && value === '')) { return; }
                    changes.push({ role: roleName, field: field.name, value: value,
                        previous: field.kind === 'list' ? [] : '' });
                });
            });
        });
        return changes;
    }

    function collectNewRoles() {
        var list = [];
        $.each(state.newRoles, function (name, fresh) {
            list.push({ name: name, clone_of: fresh.cloneOf });
        });
        return list;
    }

    function collectDeleteRoles() {
        return Object.keys(state.deleteRoles);
    }

    // The note the review adds when a value was held back (too long, or not a whole number
    // in range): what is not in this save, so nobody finds out afterwards that it was left out.
    function refusedNote() {
        var labels = newMap();
        var names = [];
        var name;
        $.each(state.data.tabs, function (i, tab) {
            if (tab.type !== 'settings') { return; }
            $.each(tab.fields, function (j, field) { labels[field.name] = field.label; });
        });
        for (name in state.settingsRefused) {
            var parts = name.split(SEP);
            names.push(parts[0] + ' / ' + (labels[parts[1]] || parts[1]));
        }
        if (!names.length) { return ''; }
        var shown = names.slice(0, 5).join(', ');
        if (names.length > 5) { shown += ' and ' + (names.length - 5) + ' more'; }
        return names.length + (names.length === 1 ?
            ' setting cannot be saved as typed and is not included: ' :
            ' settings cannot be saved as typed and are not included: ') + shown + '.';
    }

    // Save opens the review. The size check stays here, before the panel: over the cap, nothing is
    // asked or sent and every staged edit stays staged. Discarding lines can only make the request
    // smaller, so Apply does not check again; the server enforces the same cap as the backstop.
    function save() {
        var changes = collectChanges();
        var newRoles = collectNewRoles();
        var deletes = collectDeleteRoles();
        if (!changes.length && !newRoles.length && !deletes.length) { return; }

        // The body is built once and the measured string is the one sent, so the size the page
        // checks is the size the server counts.
        var payload = { changes: changes };
        if (newRoles.length) { payload.new_roles = newRoles; }
        if (deletes.length) { payload.delete_roles = deletes; }
        var bytes = common.requestBytes(JSON.stringify(payload));
        var limit = common.requestLimit();
        if (bytes > limit) {
            state.message = { kind: 'error', cap: true,
                lines: ['Nothing was saved. ' + common.sizeRefusal(bytes, limit, 'save')] };
            $root.find('.ea-messages').replaceWith(renderMessage());
            return;
        }
        // A filter waits for a pause in typing. Save pressed inside that pause applies it now, so the
        // grid behind the review and the review's "hidden by filter" tags agree.
        if (filterTimer !== null) {
            flushFilters();
            renderBody(currentTab());
        }
        state.review = true;
        drawReview();
    }

    // The sentence the review opens with. Role edits take effect immediately for every user holding
    // the role, so the size of the submit is explicit before it happens.
    function reviewSummary(changes, newRoles, deletes) {
        var roles = newMap();
        var existing = 0;
        $.each(changes, function (i, change) {
            if (state.newRoles[change.role]) { return; }   // part of creating that role
            roles[change.role] = true;
            existing += 1;
        });
        var parts = [];
        if (newRoles.length) { parts.push('Create ' + newRoles.length + ' new role(s)'); }
        if (existing) {
            parts.push((parts.length ? 'apply ' : 'Apply ') + existing + ' change(s) to ' + size(roles) + ' role(s)');
        }
        if (deletes.length) { parts.push((parts.length ? 'delete ' : 'Delete ') + deletes.length + ' role(s)'); }
        var last = parts.pop();
        return (parts.length ? parts.join(', ') + ' and ' : '') + last + '?';
    }

    // What else the person should know before Apply, each as its own note. Editing a role you hold
    // yourself can remove your own access, so that one comes first and is drawn as an error.
    function reviewNotes(changes) {
        var notes = [];
        var roles = newMap();
        $.each(changes, function (i, change) {
            if (!state.newRoles[change.role]) { roles[change.role] = true; }
        });
        var own = $.grep(state.data.user_roles || [], function (role) { return roles[role]; });
        if (own.length) {
            notes.push({ error: true, text: 'This changes role(s) you hold yourself (' + quotedList(own) +
                '). Removing capabilities from them can lock you out of this page.' });
        }
        var reach = reachNotes(roles);
        for (var r = 0; r < reach.length; r += 1) { notes.push({ text: reach[r] }); }
        var refused = refusedNote();
        if (refused) { notes.push({ text: refused }); }
        if (state.form && state.form.name) {
            // Typed but not staged: Save would leave it out, so say so before anyone finds out later.
            notes.push({ text: 'The form for ' + quoted(state.form.name) +
                ' is still open: it is not staged, so it is not created.' });
        }
        return notes;
    }

    // Who a save reaches, for the saved roles it changes (``changed`` is a set of their names). One
    // informational note, not review lines: a line is a staged change with a Discard button, and this
    // is not one. Only direct holders are counted, as beside the role name; roles that import a
    // changed role pass the change on to their own users, so they are named, without a number.
    // Without the user list the note says so: silence would read as "nobody is affected". Names are
    // quoted, as elsewhere on the page: a role called "user" would otherwise read as a word.
    function reachNotes(changed) {
        var names = [];
        $.each(state.data.roles, function (i, role) {
            if (changed[role.name]) { names.push(role.name); }
        });
        if (!names.length) { return []; }
        var notes = [];
        if (!state.data.users_shown) {
            notes.push('Takes effect immediately for every user holding these roles directly (' +
                cutNames($.map(names, quoted), names.length) + '). ' + (state.data.users_note || USERS_NOT_SHOWN));
        } else {
            var counted = $.map(state.data.roles, function (role) {
                return changed[role.name] ? quoted(role.name) + ' (' + plural(role.users ? role.users.count : 0, 'user') + ')' : null;
            });
            notes.push('Takes effect immediately for the users holding these roles directly: ' +
                cutNames(counted, counted.length) + '.');
        }
        var passed = passedOnTo(changed);
        if (passed.length) {
            notes.push('Roles that import these roles pass the change on to their own users too: ' +
                cutNames($.map(passed, quoted), passed.length) + '.');
        }
        return notes;
    }

    // The saved roles that import a changed role, directly or through another role, and are not
    // changed themselves (their holders are already counted). A role staged for deletion in the
    // same save passes nothing on: it is gone once the save is done.
    function passedOnTo(changed) {
        var reached = newMap();
        var queue = [];
        var name;
        for (name in changed) { queue.push(name); }
        while (queue.length) {
            $.each(importersOf(queue.shift()), function (i, importer) {
                if (changed[importer] || reached[importer] || state.deleteRoles[importer]) { return; }
                reached[importer] = true;
                queue.push(importer);
            });
        }
        return $.grep($.map(state.data.roles, function (role) { return role.name; }),
            function (roleName) { return reached[roleName]; });
    }

    // "Indexes / Included", or just "Capabilities" where the attribute is the tab's only one.
    function whereText(tab, field) {
        return field.label === tab.label ? tab.label : tab.label + ' / ' + field.label;
    }

    // One line per staged change (their count is pendingCount, the Save button's). A role or column the
    // name filters hide is tagged: the change is kept and saved, and the list is how it is seen. The
    // hide boxes never hide a staged change, so they are not part of this.
    function reviewLines() {
        var lines = [];
        var where = newMap();   // attribute name -> its tab and place in the tab order
        $.each(state.data.tabs, function (ti, tab) {
            $.each(tab.fields, function (fi, field) {
                where[field.name] = { tab: tab, tabIndex: ti, field: field, fieldIndex: fi };
            });
        });
        var roleHidden = function (name) {
            return !!state.roleFilter && !roleFilterMatches(name);
        };
        var name;
        var parts;
        var at;
        for (name in state.matrixPending) {
            parts = name.split(SEP);
            at = where[parts[1]] || { tab: { id: '', label: parts[1] }, tabIndex: 999, field: { label: parts[1] },
                fieldIndex: 0 };
            var needle = (state.filterByTab[at.tab.id] || '').toLowerCase();
            lines.push({ owner: parts[0], kind: 'tick', key: name, tab: at.tab.id, field: parts[1], item: parts[2],
                tabIndex: at.tabIndex, fieldIndex: at.fieldIndex, where: whereText(at.tab, at.field),
                from: state.explicit[name] === true ? 'ticked' : 'unticked',
                to: state.matrixPending[name] ? 'ticked' : 'unticked',
                hidden: roleHidden(parts[0]) || (!!needle && parts[2].toLowerCase().indexOf(needle) === -1) });
        }
        for (name in state.settingsPending) {
            parts = name.split(SEP);
            at = where[parts[1]] || { tab: { id: '', label: parts[1] }, tabIndex: 999, field: { label: parts[1] },
                fieldIndex: 0 };
            lines.push({ owner: parts[0], kind: 'setting', key: name, tab: at.tab.id, field: parts[1],
                tabIndex: at.tabIndex, fieldIndex: at.fieldIndex, where: whereText(at.tab, at.field),
                // An empty default app reads as the choice's own empty option says.
                from: common.reviewValueText(state.settingsPending[name].previous,
                    at.field.kind === 'app' ? '(not set)' : undefined),
                to: common.reviewValueText(state.settingsPending[name].value,
                    at.field.kind === 'app' ? '(not set)' : undefined),
                hidden: roleHidden(parts[0]) });
        }
        $.each(state.newRoles, function (roleName, fresh) {
            lines.push({ owner: roleName, kind: 'new', key: roleName, tabIndex: -1, fieldIndex: -1,
                change: fresh.cloneOf ? 'Create role, copy of ' + fresh.cloneOf : 'Create role',
                note: fresh.cloneOf ? 'Its settings start as ' + fresh.cloneOf + '\'s own, as the settings tabs show.' : '',
                hidden: roleHidden(roleName) });
        });
        $.each(state.deleteRoles, function (roleName, counts) {
            // After every other line of the role (there are none: staging drops them), as the last word.
            lines.push({ owner: roleName, kind: 'delete', key: roleName, tabIndex: 1000, fieldIndex: 0,
                change: 'Delete role', note: deleteCountsText(counts), hidden: roleHidden(roleName) });
        });
        return lines;
    }

    // What the panel said was affected, as one sentence for the review: "Held by 3 users directly;
    // imported by 1 role; named in the permissions of 4 objects." Parts that were not known are left out.
    function deleteCountsText(counts) {
        var parts = [];
        if (counts.users) { parts.push('Held by ' + plural(counts.users, 'user') + ' directly'); }
        if (counts.importers) { parts.push('imported by ' + plural(counts.importers, 'role')); }
        if (counts.objects) { parts.push('named in the permissions of ' + plural(counts.objects, 'object')); }
        if (!parts.length) { return ''; }
        var text = parts.join('; ');
        return text.charAt(0).toUpperCase() + text.slice(1) + '.';
    }

    function plural(count, one, many) {
        return count + ' ' + (count === 1 ? one : (many || one + 's'));
    }

    function drawReview(focusIndex) {
        var changes = state.data ? collectChanges() : [];
        var newRoles = state.data ? collectNewRoles() : [];
        var deletes = state.data ? collectDeleteRoles() : [];
        if (!state.review || !changes.length && !newRoles.length && !deletes.length) {
            state.review = false;
            common.reviewPanel($root, null);
            return;
        }
        common.reviewPanel($root, {
            summary: reviewSummary(changes, newRoles, deletes),
            notes: reviewNotes(changes),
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

    // Focus goes to Save when it can take it (changes are still staged), else to the filter.
    function focusSaveOrFilter() {
        var $save = $root.find('.ea-save');
        ($save.length && !$save.prop('disabled') ? $save : $root.find('.ea-role-filter')).first().trigger('focus');
    }

    function closeReview() {
        state.review = false;
        common.reviewPanel($root, null);
        focusSaveOrFilter();
    }

    // The x on a line undoes the change the way the grid's own controls do, then the grid, the tab
    // counts and the Save count are brought up to date at once and the list is drawn again.
    function discardReviewLine(line, index) {
        if (state.busy) { return; }
        if (line.kind === 'tick') {
            delete state.matrixPending[line.key];
        } else if (line.kind === 'setting') {
            delete state.settingsPending[line.key];
        } else if (line.kind === 'delete') {
            delete state.deleteRoles[line.key];
        } else if (dropNewRoleConfirmed(line.owner) < 0) {
            return;   // the person kept it
        }
        redrawKeepingScroll();
        refreshTabCounts();
        if (pendingCount()) {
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
        var newRoles = collectNewRoles();
        var deletes = collectDeleteRoles();
        if (!changes.length && !newRoles.length && !deletes.length) { return; }
        var payload = { changes: changes };
        if (newRoles.length) { payload.new_roles = newRoles; }
        if (deletes.length) { payload.delete_roles = deletes; }
        var body = JSON.stringify(payload);

        state.focusAfterApply = true;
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
        }).done(function (body) {
            var failed = newMap();
            var lines = [];
            // A deleted role's saved default app: explained per role when it is still there,
            // counted in one line when it went with the role.
            var left = [];
            var cleared = 0;
            $.each(body.results || [], function (i, result) {
                if (result.status === 'error') {
                    failed[result.role] = true;
                    lines.push(result.role + ': ' + result.message);
                }
                // Made on the server, even when something after that failed: no longer staged.
                if (state.newRoles[result.role] &&
                        (result.status === 'created' || (result.status === 'error' && result.created))) {
                    delete state.newRoles[result.role];
                }
                // Gone from Splunk: no longer staged. A refusal keeps it staged, with the reason above.
                if (result.status === 'deleted') {
                    delete state.deleteRoles[result.role];
                    if (result.default_app === 'left') { left.push(result.role + ': ' + result.message); }
                    if (result.default_app === 'removed') { cleared += 1; }
                }
            });
            // Keep the edits for roles that failed, so they can be retried or
            // corrected; everything else has been applied. A role that was made but not fully
            // saved is an ordinary role now: load() drops what the server already holds.
            $.each([state.matrixPending, state.settingsPending], function (i, map) {
                var pendingName;
                for (pendingName in map) {
                    if (!failed[pendingName.split(SEP)[0]]) {
                        delete map[pendingName];
                    }
                }
            });
            var made = body.created || 0;
            var removed = body.deleted || 0;
            var said = [];
            if (made) { said.push('Created ' + made + ' role(s)'); }
            if (body.updated || (!made && !removed && !deletes.length)) {
                said.push((made ? 'updated ' : 'Updated ') + (body.updated || 0) + ' role(s)');
            }
            if (removed) { said.push((said.length ? 'deleted ' : 'Deleted ') + removed + ' role(s)'); }
            var about = left.concat(cleared ?
                ['Also removed the default app saved for ' + plural(cleared, 'deleted role') + '.'] : []);
            if (body.failed) {
                lines.unshift((said.length ? said.join('; ') + '; ' : '') + body.failed + ' could not be ' +
                    (newRoles.length || deletes.length ? 'saved' : 'updated') + ' and still show as unsaved:');
                // unsavedHead: load() may drop what was left (a default app found locked), and then
                // takes back "still show as unsaved".
                state.message = { kind: 'error', lines: lines.concat(about), unsavedHead: true };
            } else {
                // Something left behind is not a plain success: it is read in the information box.
                state.message = { kind: left.length ? 'info' : 'success', lines: [said.join('; ') + '.'].concat(about) };
            }
            load();
        }).fail(function (xhr) {
            state.busy = false;
            state.message = { kind: 'error', lines: ['Nothing was saved. ' + errorText(xhr)] };
            render();
        });
    }

    // -------------------------------------------------------------- render

    var KIND_LABELS = {
        wildcard: 'wildcard',
        unknown: 'not known here',
        added: 'added here',
        'new': 'new role'
    };

    function updateSaveButtons() {
        var count = pendingCount();
        $root.find('.ea-save').prop('disabled', state.busy || !count)
            .text(count ? 'Save ' + count + ' change(s)' : 'Save changes');
        // A refused value is not counted in Save (nothing of it is sent), but Discard clears it.
        $root.find('.ea-discard').prop('disabled',
            state.busy || !(count || addedColumnCount() || size(state.settingsRefused) || state.form ||
                state.deleteForm));
    }

    function renderTabs() {
        var $tabs = el('div', 'ea-tabs').attr('role', 'tablist');
        $.each(state.data.tabs, function (i, tab) {
            var count = 0;
            var name;
            var fields = newMap();
            $.each(tab.fields, function (j, field) { fields[field.name] = true; });
            $.each([state.matrixPending, state.settingsPending], function (j, map) {
                for (name in map) {
                    if (fields[name.split(SEP)[1]]) { count += 1; }
                }
            });
            var $tab = el('button', 'ea-tab', tab.label).attr({
                type: 'button', role: 'tab', 'aria-selected': tab.id === state.tabId ? 'true' : 'false'
            }).toggleClass('ea-tab-active', tab.id === state.tabId).on('click', function () {
                state.tabId = tab.id;
                render();
            });
            if (count) { $tab.append(el('span', 'ea-tab-count', String(count))); }
            $tabs.append($tab);
        });
        return $tabs;
    }

    function renderToolbar(tab) {
        var $bar = el('div', 'ea-toolbar');
        var canEdit = state.data.can_edit;

        if (tab.type === 'matrix') {
            if (tab.fields.length > 1) {
                var $field = el('select', 'ea-field').attr('aria-label', 'Attribute');
                $.each(tab.fields, function (i, field) {
                    $field.append(el('option', null, field.label + ' (' + field.name + ')')
                        .attr('value', field.name));
                });
                $field.val(state.fieldByTab[tab.id]).on('change', function () {
                    state.fieldByTab[tab.id] = $(this).val();
                    render();
                });
                $bar.append(el('label', 'ea-label', 'Show ')).append($field);
            } else {
                $bar.append(el('span', 'ea-label', tab.fields[0].label + ' (' + tab.fields[0].name + ')'));
            }
        }

        var $roleFilter = el('input', 'ea-role-filter')
            .attr({
                type: 'text', placeholder: 'Filter roles', 'aria-label': 'Filter roles',
                title: 'Shows only the roles whose name contains the text, on every tab. ' +
                    'Put a name in double quotes to show only that role.'
            })
            .val(state.roleFilterDraft)
            .on('input', function () {
                state.roleFilterDraft = $(this).val();
                filterSoon();
            });
        $bar.append($roleFilter);

        if (tab.type === 'matrix') {
            var $filter = el('input', 'ea-filter ea-column-filter')
                .attr({
                    type: 'text', placeholder: 'Filter columns', 'aria-label': 'Filter columns',
                    title: 'Shows only the columns whose name contains the text, on this tab'
                })
                .val(state.filterDraftByTab[tab.id] || '')
                .on('input', function () {
                    // Indexes can have hundreds of columns: wait for a pause, as Filter roles does.
                    state.filterDraftByTab[tab.id] = $(this).val();
                    filterSoon();
                });
            $bar.append($filter);
        }

        if (canEdit && tab.type === 'matrix') {
            var $add = el('input', 'ea-add')
                .attr({ type: 'text', placeholder: 'Add a column by name', 'aria-label': 'Add a column by name' });
            var addColumn = function () {
                var name = $.trim($add.val());
                var extra = state.extraColumns[tab.id] = state.extraColumns[tab.id] || [];
                if (name && $.inArray(name, extra) === -1 && !listsColumn(tab, name)) { extra.push(name); }
                $add.val('');
                renderBody(tab);
                updateSaveButtons();
            };
            $add.on('keydown', function (event) {
                if (event.which === 13) { addColumn(); }
            });
            $bar.append($add).append(el('button', 'btn', 'Add column').on('click', addColumn));
        }

        var $actions = el('span', 'ea-actions');
        // Export reads only saved data and changes nothing, so a read-only
        // user gets it too.
        $actions.append(el('input', 'ea-export-inherit').attr({ type: 'checkbox', id: 'ea-export-inherit' })
            .prop('checked', state.exportInheritance).on('change', function () {
                state.exportInheritance = this.checked;
            }));
        $actions.append(el('label', 'ea-export-inherit-label', 'Show inheritance in CSV')
            .attr('for', 'ea-export-inherit'));
        $actions.append(el('button', 'btn ea-export', 'Export CSV')
            .attr('type', 'button')
            .attr('title', 'Saved values of the roles and columns shown, as a CSV file')
            .on('click', function () { exportCsv(currentTab()); }));
        $actions.append(el('button', 'btn', 'Reload').prop('disabled', state.busy).on('click', function () {
            state.message = null;
            state.selected = newMap();
            load();
        }));
        if (canEdit) {
            $actions.append(el('button', 'btn ea-new-role-open', 'New role...').attr({
                type: 'button',
                title: 'Stage a new role. It is created when you save.'
            }).prop('disabled', state.busy).on('click', function () { openForm(null); }));
            $actions.append(el('button', 'btn ea-discard', 'Discard changes').on('click', function () {
                state.matrixPending = newMap();
                state.settingsPending = newMap();
                state.settingsRefused = newMap();
                state.extraColumns = {};
                state.newRoles = newMap();
                state.deleteRoles = newMap();
                state.form = null;
                state.deleteForm = null;
                state.message = null;
                pruneSelection();
                render();
            }));
            $actions.append(el('button', 'btn btn-primary ea-save', 'Save changes').on('click', save));
        }
        $bar.append($actions);
        return $bar;
    }

    function renderMessage() {
        // role=status and role=alert make a screen reader announce the outcome of
        // a save, an error, and the read-only notice.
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
                'Read-only: your account does not hold the edit_roles or edit_roles_grantable capability.'));
        }
        if (state.data && state.data.users_note) {
            // Standing, like the read-only notice: the counts stay missing until the page is loaded again.
            $box.append(el('div', 'ea-message ea-info', state.data.users_note));
        }
        if (state.data && state.data.apps_note) {
            // Standing too: the app list stays missing until the page is loaded again.
            $box.append(el('div', 'ea-message ea-info', state.data.apps_note));
        }
        return $box;
    }

    var USERS_NOT_SHOWN = 'Your account cannot list other users (it needs the edit_user ' +
        'capability), so this count is not shown.';

    // How many users hold the role directly, after its name. Text and attributes only: a role
    // name or a user name is data. A count is a link to User management filtered to the role;
    // 0 is not, because it would open an empty list. A staged role has no count until saved.
    function holdersElement(role, withBox) {
        if (role.isNew) { return null; }
        var users = role.users;
        if (!state.data.users_shown || !users) {
            return el('span', 'ea-role-users ea-role-users-none', 'users not shown')
                .attr('title', state.data.users_note || USERS_NOT_SHOWN);
        }
        var count = users.count;
        var label = count + (count === 1 ? ' user' : ' users');
        if (!count) {
            return el('span', 'ea-role-users ea-role-users-zero', label)
                .attr('title', 'No user holds ' + role.name + ' directly.');
        }
        var shown = users.names.join(', ');
        if (count > users.names.length) { shown += ', and ' + (count - users.names.length) + ' more'; }
        var $link = el('a', 'ea-role-users', label).attr({
            href: 'user_management?role=' + encodeURIComponent(role.name),
            title: 'Users holding ' + role.name + ' directly: ' + shown,
            'aria-label': label + ' hold' + (count === 1 ? 's ' : ' ') + role.name +
                ' directly. Open ' + (count === 1 ? 'it' : 'them') + ' in User management.'
        });
        // The arrow keys reach it (gridKeys); only one control of the grid is a tab stop.
        if (withBox) { $link.attr('tabindex', '-1'); }
        return $link;
    }

    // Delete... beside Clone... on a role that may be deleted here (the model gives built-in roles
    // none). A refused one stays on the page, aria-disabled so the arrow keys still reach it, with
    // the reason as its hover text and in its accessible name; activating it says the reason too.
    function deleteButton(role) {
        var allowed = role.delete.allowed;
        var $button = el('button', 'btn ea-delete', 'Delete...').prop('disabled', state.busy).attr({
            type: 'button',
            'data-role': role.name,
            'aria-label': allowed ? 'Delete ' + role.name : 'Delete ' + role.name + '. ' + role.delete.reason,
            title: allowed ? 'Stage the deletion of ' + role.name + '. It is deleted when you save.'
                : role.delete.reason
        });
        if (!allowed) { $button.attr('aria-disabled', 'true'); }
        return $button;
    }

    // withBox: a checkbox tab's row header gets the tick-all box; the settings
    // tabs have no cells to tick. The name sits in its own span so the header's
    // text stays exactly the role name.
    function roleHeader(role, withBox) {
        var $name = el('th', 'ea-role').attr('scope', 'row');
        if (withBox) {
            $name.append(el('input', 'ea-select-row').attr({
                type: 'checkbox',
                // Arrow keys move between a grid's controls; only one is a tab stop (gridKeys).
                tabindex: '-1',
                'aria-label': 'Tick or untick every column shown for ' + role.name,
                title: 'Tick or untick every column shown for ' + role.name
            }));
        }
        $name.append(el('span', 'ea-role-name', role.name));
        var $holders = holdersElement(role, withBox);
        if ($holders) { $name.append($holders); }
        if (role.imported_roles.length) {
            $name.attr('title', role.name + ' inherits from: ' + role.imported_roles.join(', '));
        }
        if (role.isNew) {
            // Staged, not saved: dashed outline and a text badge, so it is not told by colour alone.
            $name.addClass('ea-role-new');
            $name.append(el('span', 'ea-badge ea-badge-new',
                role.cloneOf ? 'new, copy of ' + role.cloneOf : 'new'));
            if (state.data.can_edit) {
                $name.append(el('button', 'ea-discard-one ea-discard-role', '\u00d7')
                    .prop('disabled', state.busy).attr({
                        type: 'button',
                        'data-role': role.name,
                        'aria-label': 'Discard the new role ' + role.name,
                        title: 'Discard this new role and its unsaved changes'
                    }));
            }
        } else if (state.data.can_edit) {
            if (state.deleteRoles[role.name]) {
                // Staged for deletion: struck through, with a text badge and the x that undoes it, so
                // it is not told by the strike-through or by colour alone.
                $name.addClass('ea-role-deleting');
                $name.append(el('span', 'ea-badge ea-badge-delete', 'will be deleted'));
                $name.append(el('button', 'ea-discard-one ea-discard-delete', '\u00d7')
                    .prop('disabled', state.busy).attr({
                        type: 'button',
                        'data-role': role.name,
                        'aria-label': 'Undo the deletion of ' + role.name,
                        title: 'Undo the staged deletion of ' + role.name
                    }));
            }
            $name.append(el('button', 'btn ea-clone', 'Clone...').prop('disabled', state.busy).attr({
                type: 'button',
                'data-role': role.name,
                'aria-label': 'Clone ' + role.name,
                title: 'Stage a new role that starts from ' + role.name + '\'s own settings'
            }));
            if (role.delete && !state.deleteRoles[role.name]) { $name.append(deleteButton(role)); }
        }
        if (withBox) {
            // One tab stop for the whole grid: the buttons in a row header join the arrow keys.
            $name.find('button').attr('tabindex', '-1');
        }
        return $name;
    }

    function visibleColumns(tab) {
        var columns = tab.columns.slice();
        var known = newMap();
        $.each(columns, function (i, column) { known[column.name] = true; });
        if (isRoleTab(tab)) {
            // A staged new role can be imported by, or import, others in the same save.
            $.each(state.newRoles, function (name) {
                if (!known[name]) {
                    known[name] = true;
                    columns.push({ name: name, kind: 'new', internal: false, disabled: false });
                }
            });
        }
        $.each(state.extraColumns[tab.id] || [], function (i, name) {
            if (!known[name]) {
                columns.push({ name: name, kind: 'added', internal: false, disabled: false });
            }
        });
        var needle = (state.filterByTab[tab.id] || '').toLowerCase();
        if (!needle) { return columns; }
        return $.grep(columns, function (column) {
            return column.name.toLowerCase().indexOf(needle) !== -1;
        });
    }

    // Every role the page draws: the saved ones and the staged new ones, by name.
    function allRoles() {
        if (!size(state.newRoles)) { return state.data.roles; }
        var list = state.data.roles.slice();
        $.each(state.newRoles, function (name, fresh) {
            list.push({ name: name, imported_roles: [], isNew: true, cloneOf: fresh.cloneOf });
        });
        list.sort(function (a, b) {
            var x = a.name.toLowerCase();
            var y = b.name.toLowerCase();
            return x < y ? -1 : (x > y ? 1 : 0);
        });
        return list;
    }

    // The name a quoted Filter roles asks for, else null (the text is a substring then). The same
    // rule User management follows, so the two pages read one input the same way.
    function exactRoleFilter() {
        var text = state.roleFilter;
        if (text.length >= 2 && text.charAt(0) === '"' && text.charAt(text.length - 1) === '"') {
            return text.slice(1, -1).toLowerCase();
        }
        return null;
    }

    // Whether the role filter keeps this role. One rule for the grid, the review's hidden tags, the
    // export and the notes after staging a role, so they cannot disagree.
    function roleFilterMatches(name) {
        var exact = exactRoleFilter();
        if (exact !== null) { return name.toLowerCase() === exact; }
        return name.toLowerCase().indexOf(state.roleFilter.toLowerCase()) !== -1;
    }

    // The filter as the person typed it, in quotes once, for a message: a quoted filter already has them.
    function roleFilterText() {
        return exactRoleFilter() !== null ? state.roleFilter : quoted(state.roleFilter);
    }

    // What the grid says when the role filter leaves no role.
    function noRolesText() {
        return exactRoleFilter() !== null
            ? 'No role is called ' + quoted(state.roleFilter.slice(1, -1))
            : 'No roles match ' + quoted(state.roleFilter);
    }

    // The roles the grid shows: every role the role filter keeps.
    function visibleRoles() {
        return $.grep(allRoles(), function (role) {
            return !state.roleFilter || roleFilterMatches(role.name);
        });
    }

    // ------------------------------------------------ hide boxes (matrix tabs)
    //
    // What the grid draws, in this order:
    //   a. the columns the column filter leaves, less internal indexes when
    //      "Hide internal indexes" is ticked (a wildcard such as _* is a grant,
    //      not an index) and less disabled ones when "Hide disabled indexes" is
    //      (one that is both counts as internal); a column with an unsaved
    //      change stays;
    //   b. the roles the role filter leaves;
    //   c. "Hide rows with no ticks": of (b), the roles with a tick or an
    //      unsaved change among the columns of (a);
    //   d. "Hide columns with no ticks": of (a), the columns with a tick or an
    //      unsaved change among the roles of (b); an added column stays, it
    //      has no ticks by definition.
    // (c) reads (a) and (d) reads (b), so a ticked cell keeps both its row and
    // its column and no second pass is needed. A tick is a box shown ticked
    // (saved or staged); a shaded, inherited cell is not one.

    function cellTicked(role, field, column) {
        var cellKey = key(role, field, column);
        return cellKey in state.matrixPending || state.explicit[cellKey] === true;
    }

    function hasInternal(tab) {
        return $.grep(tab.columns, function (column) { return column.internal; }).length > 0;
    }

    // Only a listed index can be tagged disabled: a wildcard or an added name never is.
    function hasDisabled(tab) {
        return $.grep(tab.columns, function (column) { return column.disabled; }).length > 0;
    }

    function shownGrid(tab) {
        var field = state.fieldByTab[tab.id];
        var named = visibleColumns(tab);
        var namedRoles = visibleRoles();
        var columns = named;
        var roles = namedRoles;
        var hidden = { internal: 0, disabled: 0, rows: 0, columns: 0 };
        var staged = newMap();
        var name;

        if (state.hideInternal || state.hideDisabled) {
            for (name in state.matrixPending) {
                var parts = name.split(SEP);
                if (parts[1] === field) { staged[parts[2]] = true; }
            }
            columns = $.grep(named, function (column) {
                if (staged[column.name]) { return true; }
                if (state.hideInternal && column.internal && column.kind !== 'wildcard') {
                    hidden.internal += 1;
                    return false;
                }
                if (state.hideDisabled && column.disabled) {
                    hidden.disabled += 1;
                    return false;
                }
                return true;
            });
        }
        if (state.hideEmptyRows) {
            roles = $.grep(namedRoles, function (role) {
                var i;
                if (role.isNew || state.deleteRoles[role.name]) { return true; }   // staged: the row is the change
                for (i = 0; i < columns.length; i += 1) {
                    if (cellTicked(role.name, field, columns[i].name)) { return true; }
                }
                return false;
            });
            hidden.rows = namedRoles.length - roles.length;
        }
        if (state.hideEmptyColumns) {
            var before = columns.length;
            columns = $.grep(columns, function (column) {
                var i;
                if (column.kind === 'added') { return true; }
                for (i = 0; i < namedRoles.length; i += 1) {
                    if (cellTicked(namedRoles[i].name, field, column.name)) { return true; }
                }
                return false;
            });
            hidden.columns = before - columns.length;
        }
        return { roles: roles, columns: columns, hidden: hidden,
            namedRoles: namedRoles.length, namedColumns: named.length };
    }

    function anyHidden(grid) {
        return !!(grid && (grid.hidden.internal || grid.hidden.disabled || grid.hidden.rows ||
            grid.hidden.columns));
    }

    // The text under the boxes: what they hid, so a short grid is never a mystery.
    function hiddenNote(grid) {
        var parts = [];
        if (grid.hidden.internal) { parts.push(grid.hidden.internal + ' internal index column(s)'); }
        if (grid.hidden.disabled) { parts.push(grid.hidden.disabled + ' disabled index column(s)'); }
        if (grid.hidden.rows) { parts.push(grid.hidden.rows + ' row(s) with no ticks'); }
        if (grid.hidden.columns) { parts.push(grid.hidden.columns + ' column(s) with no ticks'); }
        return parts.length ? 'Hidden: ' + parts.join(', ') + '.' : '';
    }

    // The ticked boxes, in a fixed order, stamped on the grid's wrap so a test
    // can wait for the redraw a box causes.
    function hideStamp(tab) {
        var on = [];
        if (state.hideInternal && hasInternal(tab)) { on.push('internal'); }
        if (state.hideDisabled && hasDisabled(tab)) { on.push('disabled'); }
        if (state.hideEmptyRows) { on.push('rows'); }
        if (state.hideEmptyColumns) { on.push('columns'); }
        return on.join(',');
    }

    // The message when the boxes (not the name filters) left nothing to draw.
    // An index box is named only when it hid a column. The rows box is named with the
    // no-ticks columns box: columns with no tick leave rows with no tick. When the index
    // boxes alone took every column, unticking the rows box would bring none back.
    function emptyByBoxes(grid) {
        var boxes = [];
        if (!grid.columns.length) {
            // "No column shown has a tick" is true only when the no-ticks box took one: the
            // index boxes hide columns whether or not they are ticked.
            var noTicks = grid.hidden.columns > 0;
            if (noTicks) { boxes.push('Hide columns with no ticks'); }
            if (grid.hidden.internal) { boxes.push('Hide internal indexes'); }
            if (grid.hidden.disabled) { boxes.push('Hide disabled indexes'); }
            if (noTicks && state.hideEmptyRows) { boxes.push('Hide rows with no ticks'); }
            return (noTicks ? 'No column shown has a tick.' : 'The boxes above hide every column.') +
                ' Untick ' + common.orList($.map(boxes, quoted)) + ' to see them.';
        }
        return 'No role shown has a tick. Untick "Hide rows with no ticks" to see them.';
    }

    function renderViewOptions(tab) {
        var $row = el('div', 'ea-view-options');
        var options = [
            { cls: 'ea-hide-empty-rows', prop: 'hideEmptyRows', label: 'Hide rows with no ticks',
                title: 'Hides roles with no tick in the columns shown. A role with an unsaved change stays.' },
            { cls: 'ea-hide-empty-columns', prop: 'hideEmptyColumns', label: 'Hide columns with no ticks',
                title: 'Hides columns with no tick for the roles shown. A column with an unsaved change stays.' }
        ];
        if (hasInternal(tab)) {
            options.push({ cls: 'ea-hide-internal', prop: 'hideInternal', label: 'Hide internal indexes',
                title: 'Hides indexes whose name starts with an underscore. A wildcard such as _* ' +
                    'is not an index and stays. A column with an unsaved change stays.' });
        }
        if (hasDisabled(tab)) {
            options.push({ cls: 'ea-hide-disabled', prop: 'hideDisabled', label: 'Hide disabled indexes',
                title: 'Hides indexes tagged disabled: Splunk is not indexing into them. A column with ' +
                    'an unsaved change stays.' });
        }
        $.each(options, function (i, option) {
            var $input = el('input', option.cls).attr('type', 'checkbox')
                .prop('checked', state[option.prop]).on('change', function () {
                    state[option.prop] = this.checked;
                    renderBody(tab);
                });
            $row.append(el('label', 'ea-check').attr('title', option.title)
                .append($input).append(el('span', null, option.label)));
        });
        $row.append(el('span', 'ea-hidden-note'));
        return $row;
    }

    function renderMatrix(tab, $wrap) {
        var grid = shownGrid(tab);
        state.grid = { tab: tab.id, grid: grid };
        var columns = grid.columns;
        var roles = grid.roles;
        var field = state.fieldByTab[tab.id];
        var canEdit = state.data.can_edit;
        $root.find('.ea-hidden-note').text(hiddenNote(grid));

        if (!grid.namedRoles || !grid.namedColumns) {
            $wrap.append(el('p', 'ea-empty',
                !grid.namedRoles && !grid.namedColumns
                    ? noRolesText() + ' and no columns match ' + quoted(columnFilterText(tab)) + '.'
                    : !grid.namedRoles ? noRolesText() + '.'
                        : 'No columns match ' + quoted(columnFilterText(tab)) + '.'));
            return;
        }
        if (!roles.length || !columns.length) {
            $wrap.append(el('p', 'ea-empty', emptyByBoxes(grid)));
            return;
        }

        // role=grid: a screen reader passes the arrow keys to the page (see common.gridKeys).
        var $table = el('table', 'ea-table').attr({ role: 'grid', 'aria-label': tab.label + ' for each role' });
        $table.append(common.colGroup(columns.length));
        var $head = el('tr').attr('data-row', '');
        $head.append(el('th', 'ea-corner', 'Role').attr({ scope: 'col', 'data-col': '' }));
        $.each(columns, function (i, column) {
            var $th = el('th', 'ea-column').attr({ scope: 'col', 'data-col': column.name });
            var $label = el('span', 'ea-column-label');
            // First, before the name: the label is capped in width and clipped, so an x after
            // a long name would be cut off. Inside the label, so the column stays one box wide.
            if (column.kind === 'added' && canEdit) {
                $label.append(el('button', 'ea-discard-one ea-discard-column', '\u00d7')
                    .prop('disabled', state.busy).attr({
                        type: 'button',
                        tabindex: '-1',
                        'data-item': column.name,
                        'aria-label': 'Discard the added column ' + column.name,
                        title: 'Discard this added column and its unsaved ticks'
                    }));
            }
            $label.append(el('span', 'ea-column-name', column.name));
            if (KIND_LABELS[column.kind]) {
                $label.append(el('span', 'ea-badge', KIND_LABELS[column.kind]));
            } else if (column.disabled) {
                $label.append(el('span', 'ea-badge', 'disabled'));
            }
            $th.attr('title', column.name);
            if (column.kind === 'added') { $th.addClass('ea-column-added'); }
            $th.append($label);
            $th.append(el('input', 'ea-select-column').attr({
                type: 'checkbox',
                tabindex: '-1',
                'data-col-index': String(i),
                'aria-label': 'Tick or untick ' + column.name + ' for every role shown',
                title: 'Tick or untick ' + column.name + ' for every role shown'
            }));
            $head.append($th);
        });
        $table.append(el('thead').append($head));

        // Built detached and attached once: a large grid is tens of thousands
        // of cells, and appending them live reflows on every row.
        var $body = el('tbody');
        var inherited = inheritanceModel(field);   // a ticked box is never shaded; see inheritanceModel
        // Cells are copies of one blank cell, filled in without jQuery: made through it, 500 roles x 200
        // indexes took 4.4 s to build in place of 0.8 s, and each reason added to a shaded cell cost
        // more than the one before.
        var blank = el('td', 'ea-cell').append(el('input').attr({
            type: 'checkbox',
            tabindex: '-1',
            'data-field': field
        }).prop('disabled', !canEdit))[0];
        $.each(roles, function (j, role) {
            var $tr = el('tr').attr('data-row', role.name).append(roleHeader(role, true));
            var tr = $tr[0];
            $.each(columns, function (i, column) {
                var cellKey = key(role.name, field, column.name);
                var explicit = state.explicit[cellKey] === true;
                var checked = cellKey in state.matrixPending ? state.matrixPending[cellKey] : explicit;
                var reason = checked ? '' : inherited.reason(role.name, column.name);
                var locked = deletionLock(role.name, field, column.name);
                var td = blank.cloneNode(true);
                var box = td.firstChild;
                box.setAttribute('data-role', role.name);
                box.setAttribute('data-item', column.name);
                box.setAttribute('aria-label', role.name + ' / ' + column.name);
                box.checked = checked;
                if (reason) { td.classList.add('ea-effective'); }
                if (column.kind === 'added') { td.classList.add('ea-added'); }
                if (cellKey in state.matrixPending) { td.classList.add('ea-changed'); }
                tr.appendChild(td);
                if (locked || reason) { explainCell(td, box, locked || reason, !!locked); }
            });
            $body.append($tr);
        });
        $table.append($body);
        refreshSelectBoxes($table[0]);
        $wrap.append($table);
        fitColumnHeads($table[0]);
        common.gridReady($table[0], tab.id + SEP + field);
    }

    // ------------------------------------------------- what each role will have after Save
    //
    // The shading says what a role gets without listing it: through an imported role, or a wildcard.
    // The server's own map (tab.cells[role][field].effective) is what is saved, and leaves out every
    // name the role lists itself, so it cannot say that an unticked box is still inherited, nor
    // follow an import, a deletion or a clone staged on the page. This works the same answer out in
    // the browser from the saved lists and the staged ticks. It reads each role's own list only:
    // splunkd's imported_* lists were seen equal to the union of those lists over the roles reached
    // through imported_roles (the UI test test_the_page_shades_what_the_server_says_when_nothing_is_staged
    // holds the shading to it on a real Splunk), and the reasons are the server's words, naming the
    // same role (easyadmin_core._imported_sources, _effective_by_import and _inherited_roles, which it
    // mirrors) so, with nothing staged, the page and the server agree. The CSV export holds what is
    // saved (shadingLeftOutCount says when its marks differ from the page). A role the page does not
    // list contributes nothing, and is neither named nor counted.
    // The "imported:" lines of the settings tabs walk the same staged imports (importedModel).

    // The attributes that take * wildcards (MATRIX_TABS "wildcards" on the server).
    var WILDCARD_FIELDS = { srchIndexesAllowed: true, srchIndexesDefault: true };

    function savedList(role, field) {
        var found = [];
        $.each(state.data.tabs, function (i, tab) {
            if (tab.type === 'matrix' && tab.cells[role] && tab.cells[role][field]) {
                found = tab.cells[role][field].explicit;
            }
        });
        return found;
    }

    // Built once per draw or refresh and no more: the staged ticks are grouped by role in one pass
    // and each role's list and reach are worked out when first asked for. `asSaved` leaves every
    // staged tick and deletion out, for comparing with what the CSV export holds.
    function inheritanceModel(field, asSaved) {
        var wild = WILDCARD_FIELDS[field] === true;
        var pending = asSaved ? newMap() : state.matrixPending;
        var deleting = asSaved ? newMap() : state.deleteRoles;
        var staged = newMap();      // role -> attribute -> item -> true / false, as staged
        var lists = newMap();       // role -> attribute -> the role's own entries as they will be
        var reaches = newMap();     // role -> what chain(role) found
        var contexts = newMap();    // role -> what its cells need, for one attribute
        var everyReach = newMap();  // role -> the names of every role it reaches
        var reported = newMap();    // role -> what listedAfterSave(role) found
        var anyStaged = false;
        var name;

        for (name in pending) {
            var parts = name.split(SEP);
            if (parts[1] !== field && parts[1] !== 'imported_roles') { continue; }
            staged[parts[0]] = staged[parts[0]] || newMap();
            staged[parts[0]][parts[1]] = staged[parts[0]][parts[1]] || newMap();
            staged[parts[0]][parts[1]][parts[2]] = pending[name];
            anyStaged = true;
        }

        function own(role, attribute) {
            var byRole = lists[role] = lists[role] || newMap();
            if (byRole[attribute]) { return byRole[attribute]; }
            var changes = (staged[role] && staged[role][attribute]) || newMap();
            var list = [];
            var listed = newMap();
            $.each(savedList(role, attribute), function (i, item) {
                if (changes[item] !== false && !listed[item]) { listed[item] = true; list.push(item); }
            });
            var stagedItem;
            for (stagedItem in changes) {
                if (changes[stagedItem] === true && !listed[stagedItem]) {
                    listed[stagedItem] = true;
                    list.push(stagedItem);
                }
            }
            // splunkd keeps a role's lists in name order, so after Save the staged entries are not last:
            // the order decides which role and route a reason names.
            if (staged[role] && staged[role][attribute]) { list.sort(common.byCodePoint); }
            byRole[attribute] = list;
            return list;
        }

        // A role staged for deletion is not imported by anyone at Save, and imports nothing itself.
        function imports(role) {
            if (deleting[role]) { return []; }
            return $.grep(own(role, 'imported_roles'), function (item) { return !deleting[item]; });
        }

        // _chain: the roles reached through imports of imports, each with the direct import it comes
        // through (the first, in the order imported), and cycle-safe. `order` is the walk's order: an
        // array, because an object's keys put names such as "10" first.
        function chain(role) {
            if (reaches[role]) { return reaches[role]; }
            var found = { via: newMap(), order: [] };
            $.each(imports(role), function (i, direct) {
                var stack = imports(direct).slice();
                var seen = newMap();
                seen[role] = true;
                seen[direct] = true;
                while (stack.length) {
                    var current = stack.pop();
                    if (seen[current]) { continue; }
                    seen[current] = true;
                    if (!(current in found.via)) { found.via[current] = direct; found.order.push(current); }
                    $.each(imports(current), function (j, next) { stack.push(next); });
                }
            });
            reaches[role] = found;
            return found;
        }

        // Every role reached through the role's imports, at any depth, never the role itself.
        function reached(role) {
            if (everyReach[role]) { return everyReach[role]; }
            var found = newMap();
            var names = [];
            function add(other) {
                if (other !== role && !found[other]) { found[other] = true; names.push(other); }
            }
            $.each(imports(role), function (i, direct) { add(direct); });
            chain(role).order.forEach(add);
            everyReach[role] = names;
            return names;
        }

        // The entries of a reached role that splunkd will list on it. It lists a capability that a role
        // also gets from an imported role under the imported role only, so a staged tick or import can
        // take one off this list, and a reason must not name or count the role for it. With nothing
        // staged the saved lists have that already. Two roles that import each other both keep theirs.
        function listedAfterSave(role) {
            // On the Inheritance tab the entries are the imports themselves, and a role staged for
            // deletion is imported by nobody.
            if (field === 'imported_roles') { return imports(role); }
            if (field !== 'capabilities' || !anyStaged) { return own(role, field); }
            if (reported[role]) { return reported[role]; }
            var given = newMap();
            $.each(reached(role), function (i, other) {
                if (reached(other).indexOf(role) >= 0) { return; }
                $.each(own(other, field), function (j, item) { given[item] = true; });
            });
            reported[role] = $.grep(own(role, field), function (item) { return !given[item]; });
            return reported[role];
        }

        // _imported_sources: for each inherited item, the first of the reached roles that lists it, the
        // direct import that role comes through ('' when it is one) and how many list it.
        function context(role) {
            if (contexts[role]) { return contexts[role]; }
            var ctx = { ticked: newMap(), inherited: newMap(), ownPatterns: [], importedPatterns: [] };
            $.each(own(role, field), function (i, item) {
                ctx.ticked[item] = true;
                if (wild && item.indexOf('*') >= 0) { ctx.ownPatterns.push(item); }
            });
            var direct = newMap();
            $.each(imports(role), function (i, name) { direct[name] = true; });
            $.each(reached(role), function (i, other) {
                $.each(listedAfterSave(other), function (j, item) {
                    if (ctx.inherited[item]) { ctx.inherited[item].count += 1; return; }
                    ctx.inherited[item] = { role: other, via: direct[other] ? '' : chain(role).via[other], count: 1 };
                    if (wild && item.indexOf('*') >= 0) { ctx.importedPatterns.push(item); }
                });
            });
            contexts[role] = ctx;
            return ctx;
        }

        // _from_imported: only a role the page lists can be found, so there is always one to name.
        function fromImported(source) {
            return 'from imported role ' + source.role + (source.via ? ' (through ' + source.via + ')' : '') +
                (source.count > 1 ? ' and ' + plural(source.count - 1, 'other') : '');
        }

        function firstMatch(patterns, item) {
            var found = '';
            $.each(patterns, function (i, pattern) {
                if (common.globMatch(pattern, item)) { found = pattern; return false; }
            });
            return found;
        }

        return {
            reached: reached,
            // Why the role will have `item` without listing it, or '' (also when it lists it).
            reason: function (role, item) {
                if (deleting[role]) { return ''; }
                // In an import cycle a role is imported by a role it reaches: not inherited by itself.
                if (item === role && field === 'imported_roles') { return ''; }
                var ctx = context(role);
                if (ctx.ticked[item]) { return ''; }
                if (ctx.inherited[item]) { return 'Inherited ' + fromImported(ctx.inherited[item]); }
                if (!wild || item.indexOf('*') >= 0) { return ''; }   // a wildcard column is only effective when listed
                var match = firstMatch(ctx.ownPatterns, item);
                if (match) { return 'Matched by wildcard ' + match + ' on this role'; }
                match = firstMatch(ctx.importedPatterns, item);
                return match ? 'Matched by wildcard ' + match + ' inherited ' + fromImported(ctx.inherited[match]) : '';
            },
            // Does a change to `changed` (a map of role names) alter what `role` will have?
            reaches: function (role, changed) {
                if (changed[role]) { return true; }
                var through = chain(role).via;
                var other;
                for (other in through) {
                    if (changed[other]) { return true; }
                }
                var hit = false;
                $.each(imports(role), function (i, direct) { if (changed[direct]) { hit = true; } });
                return hit;
            }
        };
    }

    // After boxes changed on the grid on show: brings the shading of the rows the change can reach up
    // to date without drawing the table again (the scroll, the focus and the column highlight stay).
    // `changed` maps the names of the roles whose boxes flipped.
    function refreshShading(changed) {
        var tab = currentTab();
        if (!tab || tab.type !== 'matrix') { return; }
        var model = inheritanceModel(state.fieldByTab[tab.id]);
        $.each($root.find('table.ea-table tbody tr'), function (i, tr) {
            if (!model.reaches(tr.getAttribute('data-row'), changed)) { return; }
            var role = tr.getAttribute('data-row');
            var j;
            for (j = 1; j < tr.cells.length; j += 1) {
                var td = tr.cells[j];
                var input = td.querySelector('input');
                var reason = input.checked ? '' : model.reason(role, input.getAttribute('data-item'));
                var locked = deletionLock(role, input.getAttribute('data-field'), input.getAttribute('data-item'));
                if (reason) { td.classList.add('ea-effective'); } else { td.classList.remove('ea-effective'); }
                explainCell(td, input, locked || reason, !!locked);
            }
        });
    }

    // ------------------------------------------------- the "imported:" values of a settings tab

    // What the saved role gets from its imports, as text: what Splunk reports for it, or '' for a
    // role that imports none. Splunk reports 0 or -1 for that one too, which would read as an
    // inherited "no limit". Judged by the saved imports, not by the value: a 0 that comes from an
    // import is a real one. `saved` is inheritanceModel('imported_roles', true). The "(imported)"
    // cell of the CSV and the line's "saved now" both come through here.
    function savedImported(tab, saved, role, field) {
        var reported = tab.values[role][field.name].imported;
        if (!saved.reached(role).length || reported === null) { return ''; }
        return String(displayValue(field, reported));
    }

    // tab.values[role][field].imported is what Splunk reports for what is saved. Where a staged
    // import, deletion, clone, new role or typed value changes what an importing role will be told,
    // the value is worked out here by the rules splunkd was seen to follow (common.importedSetting).
    // It never guesses: with a value it cannot know (a role not listed, a new role's value that
    // Splunk will choose, a Splunk that combines otherwise) the line says so instead.
    // Built once per draw or refresh. Answers, for one role and field, {line, title, differs}: the
    // line under the field ('' for none; a role that imports nothing has none), the cell's hover
    // text, and whether unsaved changes make the page show other than what the CSV export holds.
    function importedModel(tab) {
        var now = inheritanceModel('imported_roles');
        var saved = inheritanceModel('imported_roles', true);
        var verdicts = newMap();    // field name -> what trust(field) found

        function listed(role) { return Object.prototype.hasOwnProperty.call(tab.values, role); }

        function savedValue(role, field) {
            return listed(role) ? tab.values[role][field.name].value : undefined;
        }

        // What an imported role will hold after Save, or undefined when that cannot be known.
        function valueAfterSave(role, field) {
            var pending = state.settingsPending[key(role, field.name)];
            if (pending) { return pending.value; }
            var fresh = state.newRoles[role];
            if (!fresh) { return savedValue(role, field); }
            if (fresh.initial[field.name] !== undefined) { return fresh.initial[field.name]; }
            // A new role starts with no filter. Its other values are Splunk's defaults, which are
            // not known before the role exists.
            return field.kind === 'text' ? '' : undefined;
        }

        // The rule over the roles reached, or null when one of their values is not known.
        function combined(reached, field, valueOf) {
            var sources = [];
            var i;
            for (i = 0; i < reached.length; i += 1) {
                var value = valueOf(reached[i], field);
                if (value === undefined) { return null; }
                sources.push({ role: reached[i], value: value });
            }
            return common.importedSetting(field.name, sources);
        }

        function matches(field, worked, reported) {
            if (field.kind === 'list') { return sameList(worked, reported); }
            if (field.kind === 'int') { return Number(worked) === Number(reported); }
            return worked === reported;
        }

        // Does the rule give what this Splunk reports for what is saved? 'no' when it combines
        // otherwise somewhere or reports the value for some roles only, 'absent' when it reports it
        // for none.
        function trust(field) {
            if (verdicts[field.name]) { return verdicts[field.name]; }
            var roles = Object.keys(tab.values);
            var missing = $.grep(roles, function (role) {
                var reported = tab.values[role][field.name].imported;
                return reported === null || reported === undefined;
            }).length;
            var verdict = !missing ? 'yes' : (missing === roles.length ? 'absent' : 'no');
            $.each(verdict === 'yes' ? roles : [], function (i, role) {
                var reported = tab.values[role][field.name].imported;
                var reached = saved.reached(role);
                // A role the account cannot see is part of the reported value and not of ours.
                if (!reached.every(listed)) { return true; }
                var worked = combined(reached, field, savedValue);
                if (worked !== null && !matches(field, worked, reported)) { verdict = 'no'; return false; }
            });
            verdicts[field.name] = verdict;
            return verdict;
        }

        // Do the staged changes touch what the saved role imports for this field?
        function touched(role, field) {
            var after = now.reached(role);
            var before = saved.reached(role);
            var was = newMap();
            $.each(before, function (i, other) { was[other] = true; });
            return after.length !== before.length || after.some(function (other) {
                return !was[other] || !!state.settingsPending[key(other, field.name)];
            });
        }

        var NONE = { line: '', title: '', differs: false };

        return function (role, field) {
            if (state.deleteRoles[role]) { return NONE; }   // the row is about to go
            var isNew = !!state.newRoles[role];
            var reported = isNew ? null : tab.values[role][field.name].imported;
            var reached = now.reached(role);
            var importedBefore = !isNew && saved.reached(role).length > 0;
            var before = isNew ? '' : savedImported(tab, saved, role, field);
            if (!reached.length) { return { line: '', title: '', differs: before !== '' }; }
            var asSaved = before === '' ? NONE
                : { line: 'imported: ' + before, title: 'From imported roles: ' + before, differs: false };
            var ruled = common.importedSetting(field.name, []) !== null;
            if (isNew) {
                if (!ruled) { return NONE; }
            } else if (!ruled || !touched(role, field)) {
                return asSaved;   // so with nothing staged the server's own value, no rule used
            }
            var verdict = trust(field);
            if (verdict === 'absent') { return NONE; }
            var worked = verdict === 'yes' ? combined(reached, field, valueAfterSave) : null;
            if (worked === null) {
                // The caveat stands before the value: the line is cut with an ellipsis when long.
                return before === '' ? {
                    line: 'imported: not known until you save',
                    title: 'Easy Admin cannot tell what the imported roles will give before you save.',
                    differs: true
                } : {
                    line: 'imported (may change on Save): ' + before,
                    title: 'From imported roles, as saved: ' + before +
                        '. Easy Admin cannot tell what your unsaved changes will make it.',
                    differs: true
                };
            }
            if (importedBefore && matches(field, worked, reported)) { return asSaved; }
            var after = String(displayValue(field, worked));
            if (after === '') { return { line: '', title: '', differs: before !== '' }; }
            return {
                line: 'imported: ' + after,
                title: 'From imported roles after Save: ' + after + '.' +
                    (before === '' ? '' : ' Saved now: ' + before + '.'),
                differs: true   // the file holds another value, or an empty cell
            };
        };
    }

    // The line under a settings field and the cell's hover text. The draw and the refresh both
    // come through here, so they cannot drift.
    function showImported($td, shown) {
        var $line = $td.find('.ea-imported');
        if (!shown.line) {
            $line.remove();
            $td.removeAttr('title');
            return;
        }
        if (!$line.length) {
            $line = el('div', 'ea-imported');
            $td.append($line);
        }
        $line.text(shown.line);
        $td.attr('title', shown.title);
    }

    // After a staged value changed: brings the lines of the settings table on show up to date
    // without drawing it again, so the scroll, the focus and what is being typed stay.
    function refreshImported() {
        var tab = currentTab();
        if (!tab || tab.type !== 'settings') { return; }
        var imported = importedModel(tab);
        var fields = newMap();
        $.each(tab.fields, function (i, field) { fields[field.name] = field; });
        $.each($root.find('table.ea-settings .ea-setting-input'), function (i, input) {
            showImported($(input).closest('td'),
                imported(input.getAttribute('data-role'), fields[input.getAttribute('data-field')]));
        });
    }

    // ------------------------------------------------- tick boxes in headers
    //
    // The box in a column header ticks that column for every role shown, the
    // box in a row header ticks every column shown for that role. They work on
    // the drawn table, which holds exactly the rows and columns the filters
    // leave, and read the boxes' own state, so there is no second copy of it.
    // Anything new that reads state.matrixPending while drawing must also be
    // brought up to date in lineChanged / refreshSelectBoxes (pattern
    // large-list-filter-debounce: grep every reader first).

    // Why a cell cannot be ticked while a deletion is staged, or ''. The row of the role to be deleted
    // is dead, and so is its column on the Inheritance tab: nothing may start to import it.
    function deletionLock(role, field, item) {
        if (state.deleteRoles[role]) { return role + ' is staged for deletion.'; }
        if (field === 'imported_roles' && state.deleteRoles[item]) {
            return item + ' is staged for deletion, so no role can import it.';
        }
        return '';
    }

    // A role cannot import itself, so that one cell is left out of "tick all".
    function cellEligible(input) {
        if (!state.data.can_edit) { return false; }
        if (deletionLock(input.getAttribute('data-role'), input.getAttribute('data-field'),
                input.getAttribute('data-item'))) { return false; }
        return !(input.getAttribute('data-field') === 'imported_roles' &&
            input.getAttribute('data-item') === input.getAttribute('data-role'));
    }

    function displayValue(field, value) {
        return field.kind === 'list' ? value.join(', ') : value;
    }

    // The x beside a staged free-text change: discards that one change. Names go
    // in with attr() only. Rendered disabled while a save runs.
    function discardButton(role, field) {
        return el('button', 'ea-discard-one', '\u00d7').prop('disabled', state.busy).attr({
            type: 'button',
            'data-role': role,
            'data-field': field.name,
            'aria-label': 'Discard the unsaved change to ' + field.label + ' for ' + role,
            title: 'Discard this change'
        });
    }

    var problemSeq = 0;

    // The {minimum, maximum} a whole-number field was drawn with (from the endpoint's model), or
    // undefined for any other field.
    function inputRange($input) {
        if ($input.attr('data-kind') !== 'int' || $input.attr('data-minimum') === undefined) {
            return undefined;
        }
        return { minimum: Number($input.attr('data-minimum')), maximum: Number($input.attr('data-maximum')) };
    }

    // Why the server would refuse what the field holds, or '' when it would not, or when
    // nothing would be sent for it: text equal to the value the page loaded (a hand-edited
    // conf can load one that breaks a rule; returning to it is not a change). ``typing`` is
    // true for the input event: an unfinished whole number (empty, or a lone minus sign) is not
    // judged until the person leaves the field, so typing -1 never flashes an error and a screen
    // reader does not announce an alert for the minus sign.
    function problemWith(input, typing) {
        var $input = $(input);
        var kind = $input.attr('data-kind');
        var text = String($input.val());
        if (kind !== 'list') {
            var trimmed = text.trim();
            if (trimmed === settingBase($input.attr('data-role'), $input.attr('data-field'), kind)) { return ''; }
            if (typing && kind === 'int' && (trimmed === '' || trimmed === '-')) { return ''; }
        }
        return common.settingProblem(text, kind, inputRange($input));
    }

    // Marks a field whose text the server would refuse, or clears the mark: aria-invalid, the
    // cell's ea-too-long class and a note under the field. The note is created once and its
    // text updated in place while the person keeps typing. Its id comes from a counter, never
    // from a role name. Returns whether the text is refused.
    function markProblem(input, typing) {
        var $input = $(input);
        var $cell = $input.closest('td');
        var message = problemWith($input, typing);
        var $note = $cell.find('.ea-setting-problem');
        $cell.toggleClass('ea-too-long', !!message);
        if (!message) {
            $input.removeAttr('aria-invalid');
            if ($note.length) { $input.removeAttr('aria-describedby'); }
            $note.remove();
            return false;
        }
        if (!$note.length) {
            problemSeq += 1;
            $note = el('div', 'ea-setting-problem').attr({ role: 'alert', id: 'ea-setting-problem-' + problemSeq });
            $cell.find('.ea-setting-row').after($note);
        }
        $note.text(message);
        $input.attr({ 'aria-invalid': 'true', 'aria-describedby': $note.attr('id') });
        return true;
    }

    // The apps the caller can see, as a lookup built once per load: hundreds of roles are drawn
    // against a few hundred apps, so a scan per cell would be slow. The match is exact, as
    // splunkd's is. An old cached page meeting a new endpoint has no list, hence the default.
    function knownApps() {
        if (state.appsFor !== state.data) {
            state.appsFor = state.data;
            state.appLookup = {};
            $.each(state.data.apps || [], function (i, name) { state.appLookup[name] = true; });
        }
        return state.appLookup;
    }

    // When the apps could not be listed (apps_shown false, and the page says so), nothing is
    // known to be missing: a saved value is shown plainly and a clone copies it, as the server
    // lists the apps again when the save is sent.
    function appKnown(name) {
        return state.data.apps_shown === false ||
            Object.prototype.hasOwnProperty.call(knownApps(), name);
    }

    // The choice for a default app: (not set), then every app the caller can see. A value that is
    // not among them (set by hand, or the app was removed, or its permissions hide it) stays
    // choosable as "<name> (not found)", so it is shown as saved and only changes when the person
    // picks something else. Names go in with text() and attr() only.
    function appSelect(shown, saved) {
        var $select = el('select');
        $select.append(el('option').attr('value', '').text('(not set)'));
        var added = {};
        $.each(state.data.apps || [], function (i, name) {
            added[name] = true;
            $select.append(el('option').attr('value', name).text(name));
        });
        $.each([shown, saved], function (i, name) {
            if (name === '' || name === undefined || added[name] === true) { return; }
            added[name] = true;
            $select.append(el('option').attr('value', name).text(appKnown(name) ? name : name + ' (not found)'));
        });
        return $select.val(shown);
    }

    // The tick box beside a role. One staged for deletion has a disabled box, with the reason as its
    // hover text and on the cell (a disabled control shows no tooltip in every browser).
    function selectCell(role) {
        var $td = el('td', 'ea-select-cell');
        var $box = el('input', 'ea-select-role').attr({
            type: 'checkbox', 'data-role': role.name, 'aria-label': 'Select role ' + role.name
        });
        if (tickable(role)) {
            $box.prop('checked', !!state.selected[role.name]);
        } else {
            var reason = deletionLock(role.name);
            $box.prop('disabled', true).attr('title', reason);
            $td.attr('title', reason);
        }
        return $td.append($box);
    }

    function renderSettings(tab, $wrap) {
        var canEdit = state.data.can_edit;
        var roles = visibleRoles();
        if (!roles.length) {
            $wrap.append(el('p', 'ea-empty', noRolesText() + '.'));
            return;
        }

        var $table = el('table', 'ea-table ea-settings');
        var $head = el('tr');
        var stats = selectionStats(roles);
        state.drawn = roles;
        if (canEdit) {
            var $all = el('input', 'ea-select-all').attr('type', 'checkbox');
            setSelectAllBox($all, stats);
            $table.addClass('ea-has-select');
            $head.append(el('th', 'ea-corner ea-select-head').attr('scope', 'col').append($all));
        }
        $head.append(el('th', 'ea-corner' + (canEdit ? ' ea-name-head' : ''), 'Role').attr('scope', 'col'));
        $.each(tab.fields, function (i, field) {
            var $th = el('th', 'ea-setting').attr('scope', 'col');
            $th.append(el('div', null, field.label));
            $th.append(el('div', 'ea-attr', field.name));
            $head.append($th);
        });
        $table.append(el('thead').append($head));

        var $body = el('tbody');
        var imported = importedModel(tab);
        $.each(roles, function (j, role) {
            var $tr = el('tr');
            if (canEdit) { $tr.append(selectCell(role)); }
            $tr.append(roleHeader(role, false));
            $.each(tab.fields, function (i, field) {
                var loaded = role.isNew
                    ? { value: settingBase(role.name, field.name, field.kind) }
                    : tab.values[role.name][field.name];
                var cellKey = key(role.name, field.name);
                var pending = state.settingsPending[cellKey];
                var value = pending ? pending.value : loaded.value;
                var refused = cellKey in state.settingsRefused;
                var $td = el('td', 'ea-cell ea-setting-cell');
                // What was typed and held back is shown as typed, not the saved value.
                var $input = field.kind === 'app'
                    ? appSelect(value, loaded.value)
                    : el('input').attr({ type: 'text', spellcheck: 'false' })
                        .val(refused ? state.settingsRefused[cellKey] : displayValue(field, value));
                if (field.kind === 'app') {
                    // A select has no placeholder.
                } else if (role.isNew && !role.cloneOf) {
                    // Splunk's _new endpoint gives no defaults, so they are not known before the role exists.
                    $input.attr('placeholder', 'Splunk default');
                } else if (field.kind === 'list') {
                    $input.attr('placeholder', 'comma-separated');
                }
                $input.attr({
                    'data-role': role.name,
                    'data-field': field.name,
                    'data-kind': field.kind,
                    'data-label': field.label,
                    'aria-label': role.name + ' / ' + field.label
                }).addClass('ea-setting-input').prop('disabled', !canEdit || !!state.deleteRoles[role.name]);
                if (field.kind === 'int' && field.minimum !== undefined) {
                    $input.attr({ 'data-minimum': field.minimum, 'data-maximum': field.maximum });
                }
                var lockedText = role.isNew ? null : settingLocked(role.name, field.name);
                if (lockedText) { $input.prop('disabled', true); }
                var $row = el('div', 'ea-setting-row').append($input);
                if (pending || refused) { $row.append(discardButton(role.name, field)); }
                $td.append($row);
                if (copySource(role.name, field) !== null) {
                    var $copy = copyButton(role.name, field.name);
                    updateCopyButton($copy, stats);
                    $td.append($copy);
                }
                if (refused) { markProblem($input); }
                var describedBy = [];
                if (lockedText && canEdit) {
                    // Said in words, since a disabled select is skipped by Tab. Not shown on a page
                    // that cannot edit, where every field is disabled already.
                    problemSeq += 1;
                    $td.append(el('div', 'ea-setting-note', lockedText)
                        .attr('id', 'ea-setting-note-' + problemSeq));
                    describedBy.push('ea-setting-note-' + problemSeq);
                }
                if (field.kind === 'app' && loaded.value !== '' && !appKnown(loaded.value)) {
                    // Plain muted text, not an alert: the role is not wrong, the list is just what
                    // this account can see. A counter, never a role name, makes the id. Where the
                    // choice is disabled, it does not tell the person to pick another.
                    problemSeq += 1;
                    $td.append(el('div', 'ea-setting-note',
                        'Not an app your account can see: it is not installed, or its permissions ' +
                        'hide it.' + ($input.prop('disabled') ? '' : ' Pick another to change it.'))
                        .attr('id', 'ea-setting-note-' + problemSeq));
                    describedBy.push('ea-setting-note-' + problemSeq);
                }
                if (describedBy.length) { $input.attr('aria-describedby', describedBy.join(' ')); }
                // The value inherited from imported roles, so the person can
                // see what the role gets even where its own value is empty.
                showImported($td, imported(role.name, field));
                if (pending) { $td.addClass('ea-changed'); }
                $tr.append($td);
            });
            $body.append($tr);
        });
        $wrap.append($table.append($body));
        $wrap.attr('data-selected', String(stats.ticked));
    }

    function renderBody(tab) {
        // The stamp lets a UI test wait for the redraw: the role filter applies
        // after a pause, so the grid is not observable right after typing.
        var $wrap = $root.find('.ea-table-wrap').empty().attr({
            'data-role-filter': state.roleFilter,
            'data-column-filter': columnFilterText(tab),
            'data-hide': tab.type === 'matrix' ? hideStamp(tab) : '',
            'data-selected': '0'
        });
        state.grid = null;
        state.drawn = [];
        copyCell.recheck();
        common.clearReason();
        if (!state.data.roles.length) {
            updateExportButton(tab);
            $wrap.append(el('p', 'ea-empty', 'No roles are visible to your account.'));
            return;
        }
        if (tab.type === 'matrix') {
            renderMatrix(tab, $wrap);
        } else {
            renderSettings(tab, $wrap);
        }
        // After the grid: the export follows the grid just drawn.
        updateExportButton(tab);
    }

    // ---------------------------------------------------------------- CSV export
    //
    // Built here from the saved model (state.data), never from the pending
    // maps: the file is a record of what Splunk holds. Rows follow the tab's
    // filter. Nothing goes to the server.

    // The grid as last drawn: the file follows what the person sees, hide boxes
    // included. Cell ticks do not redraw, so this is never newer than the screen.
    function drawnGrid(tab) {
        return state.grid && state.grid.tab === tab.id ? state.grid.grid : shownGrid(tab);
    }

    function exportColumns(tab) {
        // Columns typed in by the person are not Splunk's state and have no
        // saved data, so they are not exported.
        return $.grep(drawnGrid(tab).columns, function (column) { return column.kind !== 'added'; });
    }

    // The role filter is one for the whole page, so it narrows the rows of
    // every tab; the column filter narrows a checkbox tab's columns.
    function drawnRoles(tab) {
        return tab.type === 'matrix' ? drawnGrid(tab).roles : visibleRoles();
    }

    // A staged new role is not saved, so it has no row in the file.
    function exportRoles(tab) {
        return $.grep(drawnRoles(tab), function (role) { return !role.isNew; });
    }

    function columnFilterText(tab) {
        return tab.type === 'matrix' ? (state.filterByTab[tab.id] || '') : '';
    }

    function isFiltered(tab) {
        return !!(state.roleFilter || columnFilterText(tab) ||
            (tab.type === 'matrix' && anyHidden(drawnGrid(tab))));
    }

    function exportIsEmpty(tab) {
        if (!state.data.roles.length) { return true; }
        return tab.type === 'matrix' ? !exportColumns(tab).length || !exportRoles(tab).length
            : !exportRoles(tab).length;
    }

    // Called from renderBody, which the filter's input handler calls, so the
    // label follows the text as it is typed.
    function updateExportButton(tab) {
        $root.find('.ea-export').text(isFiltered(tab) ? 'Export filtered CSV' : 'Export CSV')
            .prop('disabled', state.busy || exportIsEmpty(tab));
    }

    // "user count", not "users": a role (so an Inheritance column) can be called "users".
    var USER_COUNT_HEADING = 'user count';

    function userCountText(role) {
        return state.data.users_shown && role.users ? String(role.users.count) : 'not shown';
    }

    function matrixRows(tab) {
        var field = state.fieldByTab[tab.id];
        var columns = exportColumns(tab);
        var rows = [['role', USER_COUNT_HEADING].concat($.map(columns, function (column) { return column.name; }))];
        $.each(exportRoles(tab), function (i, role) {
            var cell = (tab.cells[role.name] || {})[field] || { explicit: [], effective: {} };
            var row = [role.name, userCountText(role)];
            $.each(columns, function (j, column) {
                if ($.inArray(column.name, cell.explicit) !== -1) {
                    row.push('X');
                } else if (state.exportInheritance &&
                        // Its own names only: a plain object has a "constructor" that is no reason.
                        Object.prototype.hasOwnProperty.call(cell.effective, column.name)) {
                    row.push('I');
                } else {
                    row.push('');
                }
            });
            rows.push(row);
        });
        return rows;
    }

    function settingsRows(tab) {
        var head = ['role', USER_COUNT_HEADING];
        $.each(tab.fields, function (i, field) {
            head.push(field.name);
            if (state.exportInheritance) { head.push(field.name + ' (imported)'); }
        });
        var rows = [head];
        var saved = inheritanceModel('imported_roles', true);
        $.each(exportRoles(tab), function (i, role) {
            var row = [role.name, userCountText(role)];
            $.each(tab.fields, function (j, field) {
                var loaded = tab.values[role.name][field.name];
                row.push(displayValue(field, loaded.value));
                if (state.exportInheritance) {
                    row.push(savedImported(tab, saved, role.name, field));
                }
            });
            rows.push(row);
        });
        return rows;
    }

    function exportFileName(tab) {
        var now = new Date();
        var parts = ['easyadmin-roles', tab.id];
        if (tab.type === 'matrix' && tab.fields.length > 1) { parts.push(state.fieldByTab[tab.id]); }
        parts.push(now.getFullYear() + '-' + pad(now.getMonth() + 1) + '-' + pad(now.getDate()));
        return parts.join('-') + '.csv';
    }

    // Unsaved changes that fall inside the file, which therefore does not show them.
    function leftOutCount(tab) {
        var count = 0;
        var name;
        if (tab.type === 'matrix') {
            var field = state.fieldByTab[tab.id];
            var shown = newMap();
            var rows = newMap();
            $.each(exportColumns(tab), function (i, column) { shown[column.name] = true; });
            $.each(drawnRoles(tab), function (i, role) { rows[role.name] = true; });
            for (name in state.matrixPending) {
                var parts = name.split(SEP);
                if (rows[parts[0]] && parts[1] === field && shown[parts[2]]) { count += 1; }
            }
        } else {
            var fields = newMap();
            var roles = newMap();
            $.each(tab.fields, function (i, f) { fields[f.name] = true; });
            $.each(drawnRoles(tab), function (i, role) { roles[role.name] = true; });
            for (name in state.settingsPending) {
                var bits = name.split(SEP);
                if (roles[bits[0]] && fields[bits[1]]) { count += 1; }
            }
        }
        // The staged roles (and the staged deletions) drawn are changes the file does not hold either.
        $.each(drawnRoles(tab), function (i, role) {
            if (role.isNew || state.deleteRoles[role.name]) { count += 1; }
        });
        return count;
    }

    // How many exported cells the page shades differently from the file's I, because of unsaved
    // changes leftOutCount does not count: a tick on another tab (an import), on a role the filter
    // hides, or a deletion. Both sides are worked out in the browser, so a role the account cannot
    // see (which the server's map does count) never makes them differ. Cells whose own box is
    // staged, and the rows of staged roles and deletions, are counted by leftOutCount already.
    function shadingLeftOutCount(tab) {
        if (tab.type !== 'matrix' || !state.exportInheritance) { return 0; }
        var field = state.fieldByTab[tab.id];
        var now = inheritanceModel(field);
        var saved = inheritanceModel(field, true);
        var count = 0;
        $.each(exportRoles(tab), function (i, role) {
            if (state.deleteRoles[role.name]) { return; }
            $.each(exportColumns(tab), function (j, column) {
                var cellKey = key(role.name, field, column.name);
                if (cellKey in state.matrixPending || state.explicit[cellKey] === true) { return; }
                if (!now.reason(role.name, column.name) !== !saved.reason(role.name, column.name)) { count += 1; }
            });
        });
        return count;
    }

    // How many of the file's "(imported)" values the page shows otherwise because of unsaved
    // changes. A staged new role has no row, and a staged deletion is counted by leftOutCount.
    function importedLeftOutCount(tab) {
        if (tab.type !== 'settings' || !state.exportInheritance) { return 0; }
        var imported = importedModel(tab);
        var count = 0;
        $.each(exportRoles(tab), function (i, role) {
            if (state.deleteRoles[role.name]) { return; }
            $.each(tab.fields, function (j, field) {
                if (imported(role.name, field).differs) { count += 1; }
            });
        });
        return count;
    }

    function exportCsv(tab) {
        if (exportIsEmpty(tab)) { return; }
        var rows = tab.type === 'matrix' ? matrixRows(tab) : settingsRows(tab);
        var fileName = exportFileName(tab);
        var blob = new Blob([csvText(rows)], { type: 'text/csv;charset=utf-8' });
        var url = URL.createObjectURL(blob);
        var link = document.createElement('a');
        link.href = url;
        link.download = fileName;
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
        setTimeout(function () { URL.revokeObjectURL(url); }, 1000);

        var lines = ['Exported ' + fileName + ': ' + (rows.length - 1) + ' role(s), ' +
            (rows[0].length - 1) + ' column(s).'];
        if (state.roleFilter) {
            lines.push(exactRoleFilter() !== null ?
                'Only the role ' + state.roleFilter + ' was exported.' :
                'Only the roles matching ' + quoted(state.roleFilter) + ' were exported.');
        }
        if (columnFilterText(tab)) {
            lines.push('Only the columns matching ' + quoted(columnFilterText(tab)) + ' were exported.');
        }
        if (tab.type === 'matrix') {
            var grid = drawnGrid(tab);
            if (grid.hidden.internal) {
                lines.push(grid.hidden.internal + ' internal index column(s) were left out.');
            }
            if (grid.hidden.disabled) {
                lines.push(grid.hidden.disabled + ' disabled index column(s) were left out.');
            }
            if (grid.hidden.rows) {
                lines.push(grid.hidden.rows + ' role(s) with no ticks were left out.');
            }
            if (grid.hidden.columns) {
                lines.push(grid.hidden.columns + ' column(s) with no ticks were left out.');
            }
        }
        var left = leftOutCount(tab);
        if (left) {
            lines.push(left + ' unsaved change(s) were left out: the file holds what Splunk has saved.');
        }
        var shadedOtherwise = shadingLeftOutCount(tab);
        if (shadedOtherwise) {
            lines.push(shadedOtherwise + ' cell(s) were shaded differently on the page because of unsaved ' +
                'changes elsewhere: the file\'s I cells are what Splunk has saved.');
        }
        var importedOtherwise = importedLeftOutCount(tab);
        if (importedOtherwise) {
            lines.push(importedOtherwise + ' "(imported)" value(s) were different on the page because of ' +
                'unsaved changes: the file holds what Splunk has saved.');
        }
        state.message = { kind: 'info', lines: lines };
        render();
    }

    // The wording behind "How this page works". What a person must get right when typing a value
    // (the list format, the tab's value note) is not in it: renderLegend keeps that in view.
    var USERS_LEGEND = ' The number after a role\'s name is how many users hold it directly, not ' +
        'through another role; it opens those users in User management. It reads "users not ' +
        'shown" when your account cannot list other users.';

    function legend(tab) {
        if (tab.type === 'matrix') {
            return 'A tick means the item is listed on the role itself. A shaded cell is already ' +
                'effective through an imported role or a wildcard. Hover the cell for the reason, which ' +
                'names any imported role it comes from; the line ' +
                'above the grid shows the reason when you click or tap in the cell beside its box' +
                (state.data.can_edit ? ' or move to the box with the arrow keys' : '') + '. ' +
                'Shading follows unsaved changes: it shows what the role will have after Save. ' +
                'An outlined cell is an unsaved change. A highlighted column was added here and is ' +
                'not saved yet: tick it for a role and save, or discard it with the \u00d7 before its name. ' +
                'Click an outlined cell again to undo that change. The box in a column ' +
                'or row header ticks or unticks every cell shown in it. The boxes above the grid ' +
                'hide rows or columns with no ticks, internal indexes and disabled indexes; a row or column with ' +
                'an unsaved change stays. In the grid, the arrow keys move between boxes, Home and ' +
                'End go to the ends of a row, Ctrl+Home and Ctrl+End to the first and last box, ' +
                'Space ticks, and Tab moves on past the grid.' +
                (state.data.can_edit ? ' A box locked by a staged deletion is dimmed: the arrow keys still ' +
                    'reach it, and the line above the grid says why it cannot be changed.' : '') +
                USERS_LEGEND + newRoleLegend();
        }
        return 'Each field is the value set on the role itself; "imported" shows what its ' +
            'imported roles provide. It follows unsaved changes: it shows what Splunk will report ' +
            'after Save. A role that imports no role has no such line. ' +
            (state.data.can_edit ? 'Tick the box beside a role to select it (the box in the header ' +
                'selects every role shown, except those staged for deletion); the selection is the same ' +
                'on Providers, Restrictions and Resources. A value you have staged then shows Copy to N ' +
                'selected, and so does a saved one while its field has focus: it stages the same value ' +
                'for each selected role shown that can take it, and each is an ordinary unsaved change ' +
                'you can review or discard. ' : '') +
            'An outlined cell is an unsaved change. ' +
            'The \u00d7 beside it discards that change. ' +
            'A value that cannot be saved is marked, with the reason, and not saved.' +
            USERS_LEGEND + newRoleLegend();
    }

    // The key above the grid: a sample of each cell look this tab can show, with a label that
    // says the look in words. Samples take the grid's own state classes (the stylesheet shares
    // the rules), and only the looks that can occur: nobody without edit rights stages anything.
    function keyItems(tab) {
        var canEdit = state.data.can_edit;
        var items = [];
        if (tab.type === 'matrix') {
            items.push({sample: common.keySample('', common.keyCheckbox(true)), label: 'Ticked: on the role'});
            items.push({sample: common.keySample('ea-effective', common.keyCheckbox(false)),
                label: 'Shaded: inherited'});
            if (canEdit) {
                items.push({sample: common.keySample('ea-changed', common.keyCheckbox(true)),
                    label: 'Outlined: unsaved'});
                items.push({sample: common.keySample('ea-added', common.keyCheckbox(false)),
                    label: 'Amber: added here'});
            }
            return items;
        }
        items.push({sample: common.keySample('ea-key-imported', el('span', 'ea-imported', 'imported: 3')),
            label: 'Imported: from imported roles'});
        if (canEdit) {
            items.push({sample: common.keySample('ea-changed', el('span', 'ea-key-text', 'value')),
                label: 'Outlined: unsaved'});
        }
        return items;
    }

    function renderLegend(tab) {
        var $legend = el('div', 'ea-legend');
        $legend.append(common.keyList(keyItems(tab)));
        var hasList = tab.type !== 'matrix' &&
            $.grep(tab.fields, function (field) { return field.kind === 'list'; }).length;
        var note = (hasList ? 'Lists are comma-separated. ' : '') + (tab.note || '');
        if (note) { $legend.append(el('p', 'ea-legend-note', note.replace(/\s+$/, ''))); }
        $legend.append(common.helpDisclosure(state.helpOpen, function (open) {
            state.helpOpen = open;
        }, legend(tab)));
        return $legend;
    }

    function newRoleLegend() {
        return state.data.can_edit ? ' A row marked "new" is a role staged with New role or Clone; ' +
            'it is created when you save.' : '';
    }

    // The filters wait for a pause in typing, as the filters on the apps
    // page do. A field holds the draft and state.roleFilter / state.filterByTab
    // is what the grid shows: a click during the pause acts on the rows and
    // columns the person can see.
    var FILTER_DELAY_MS = 250;
    var filterTimer = null;

    // Let a full render show the field's text, and leave no timer to redraw
    // the grid a second time.
    function flushFilters() {
        if (filterTimer !== null) {
            clearTimeout(filterTimer);
            filterTimer = null;
        }
        state.roleFilter = state.roleFilterDraft;
        $.each(state.filterDraftByTab, function (id, text) { state.filterByTab[id] = text; });
    }

    function filterSoon() {
        if (filterTimer !== null) { clearTimeout(filterTimer); }
        filterTimer = setTimeout(function () {
            filterTimer = null;
            if (!state.data) { return; }
            var tab = currentTab();
            var shownColumns = state.filterByTab[tab.id] || '';
            var draftColumns = state.filterDraftByTab[tab.id] || '';
            var changed = state.roleFilter !== state.roleFilterDraft || shownColumns !== draftColumns;
            // Copy every draft, not only the one on show: flushFilters does the same.
            flushFilters();
            if (changed) { renderBody(tab); }
        }, FILTER_DELAY_MS);
    }

    function render() {
        flushFilters();
        applyTheme();
        $root.empty();
        if (!state.data) {
            $root.append(renderMessage());
            if (!state.busy && !state.message) {
                $root.append(el('p', null, 'Loading roles...'));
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
        var tab = currentTab();
        $root.append(renderTabs());
        $root.append(renderToolbar(tab));
        var $form = renderForm();
        if ($form) {
            $root.append($form);
            renderFormNote(roleNameProblem(state.form.name, state.form.touched));
        }
        var $delete = renderDeleteForm();
        if ($delete) { $root.append($delete); }
        if (tab.type === 'matrix') { $root.append(renderViewOptions(tab)); }
        $root.append(renderMessage());
        $root.append(renderLegend(tab));
        if (tab.type === 'matrix') { $root.append(common.reasonLine()); }
        $root.append(el('div', 'ea-table-wrap'));
        renderBody(tab);
        updateSaveButtons();
        drawReview();
        if (state.focusAfterApply && !state.busy) {
            // After a save the page is redrawn and focus would be lost: Save if failures kept
            // changes staged, otherwise the filter.
            state.focusAfterApply = false;
            focusSaveOrFilter();
        }
    }

    function refreshTabCounts() {
        // A size refusal and a copy's outcome described the staged set as it was: any change to it
        // ends them.
        if (state.message && (state.message.cap || state.message.copy)) {
            state.message = null;
            redrawAfterPress(function () {
                $root.find('.ea-messages').replaceWith(renderMessage());
            });
        }
        // Not under a pressed button: the tab clicked straight after typing would be taken off the
        // page before the button comes up, and would not open.
        redrawAfterPress(function () { $root.find('.ea-tabs').replaceWith(renderTabs()); });
        updateSaveButtons();
    }

    // One delegated handler for every checkbox in a matrix, rather than one per cell.
    // Stages what one cell now shows. No tab-count refresh in here: a bulk tick
    // stages hundreds of cells and the tabs are rebuilt once afterwards.
    function stageCell(input) {
        var cellKey = key(input.getAttribute('data-role'), input.getAttribute('data-field'),
            input.getAttribute('data-item'));
        var explicit = state.explicit[cellKey] === true;
        if (input.checked === explicit) {
            delete state.matrixPending[cellKey];   // flipped back: no longer a change
        } else {
            state.matrixPending[cellKey] = input.checked;
        }
        $(input).closest('td').toggleClass('ea-changed', cellKey in state.matrixPending);
    }

    $root.on('change', '.ea-cell input[data-item]', function () {
        stageCell(this);
        lineChanged(this);
        var changedRole = newMap();
        changedRole[this.getAttribute('data-role')] = true;
        refreshShading(changedRole);
        refreshTabCounts();
    });

    // The header boxes: tick every cell they cover, or untick them all when
    // they are all ticked already. Each cell goes through stageCell, so one
    // flipped back to its saved state stops being a change.
    $root.on('change', '.ea-select-column, .ea-select-row', function () {
        var table = $(this).closest('table')[0];
        var inputs = $(this).hasClass('ea-select-row')
            ? rowCells($(this).closest('tr')[0])
            : columnCells(table, parseInt(this.getAttribute('data-col-index'), 10));
        var cells = $.grep(inputs, cellEligible);
        var target = !(cells.length && $.grep(cells, function (input) { return !input.checked; }).length === 0);
        var changedRoles = newMap();
        $.each(cells, function (i, input) {
            if (input.checked !== target) {
                input.checked = target;
                stageCell(input);
                changedRoles[input.getAttribute('data-role')] = true;
            }
        });
        refreshShading(changedRoles);
        refreshSelectBoxes(table);
        refreshTabCounts();
    });

    // And one for every settings field. "change" fires once editing is done,
    // not on each keystroke. A value the server would refuse is not staged (it would fail the
    // whole save): it is held in state.settingsRefused so a redraw keeps what was typed, and any
    // value staged earlier in this cell is dropped because the field no longer shows it.
    $root.on('change', '.ea-setting-input', function () {
        var role = this.getAttribute('data-role');
        var fieldName = this.getAttribute('data-field');
        var kind = this.getAttribute('data-kind');
        var cellKey = key(role, fieldName);
        var loaded = settingBase(role, fieldName, kind);
        var value;
        var same;
        var refused = !!problemWith(this);
        if (refused) {
            state.settingsRefused[cellKey] = this.value;
            delete state.settingsPending[cellKey];
            same = true;
        } else {
            delete state.settingsRefused[cellKey];
            if (kind === 'list') {
                value = parseList(this.value);
                same = sameList(value, loaded);
            } else {
                // Native trim, not $.trim: jQuery's regex backtracks badly on a long run of spaces.
                value = String(this.value).trim();
                same = value === loaded;
            }
            if (same) {
                delete state.settingsPending[cellKey];
            } else {
                state.settingsPending[cellKey] = { value: value, previous: loaded };
            }
        }
        var $cell = $(this).closest('td');
        $cell.toggleClass('ea-changed', !same);
        // An unfinished number (empty, or a lone minus sign) gets its note only now, and the note makes
        // the row taller: not under a pressed button, or a click on a row below would miss.
        var input = this;
        redrawAfterPress(function () { if (document.contains(input)) { markProblem(input); } });
        // Add the x only if there is none: a recreated button would swallow the
        // click that caused this blur (change fires on mousedown, click on mouseup).
        var $row = $cell.find('.ea-setting-row');
        var $button = $row.find('.ea-discard-one');
        if (same && !refused) {
            $button.remove();
        } else if (!$button.length) {
            $row.append(discardButton(role, { name: fieldName, label: this.getAttribute('data-label') }));
        }
        syncCopyButton($row, role, fieldName);
        refreshTabCounts();
        // The roles that import this one show the value too. "change" fires as the mouse goes down
        // on the next control, and a line that comes or goes would move it from under the pointer.
        redrawAfterPress(refreshImported);
    });

    // The button under a field follows what the field now has to copy. "change" fires as the mouse goes
    // down on the next control, and a button that comes, goes or hides (a new value can leave no
    // role it reaches) moves the rows below: all of it waits for that click.
    function syncCopyButton($row, name, fieldName) {
        var $cell = $row.closest('td');
        var field = fieldNamed(fieldName);
        redrawAfterPress(function () {
            if (!document.contains($cell[0])) { return; }
            var $button = $cell.find('.ea-copy-selected');
            if (copySource(name, field) === null) { $button.remove(); return; }
            if (!$button.length) {
                $button = copyButton(name, fieldName);
                $row.after($button);
            }
            updateCopyButton($button, selectionStats(state.drawn));
        });
    }

    $root.on('change', '.ea-select-role', function () {
        var name = this.getAttribute('data-role');
        if (this.checked) { state.selected[name] = true; } else { delete state.selected[name]; }
        selectionChanged();
    });

    $root.on('change', '.ea-select-all', function () {
        var on = this.checked;
        $root.find('.ea-select-role').each(function () {
            if (this.disabled) { return; }
            this.checked = on;
            if (on) { state.selected[this.getAttribute('data-role')] = true; }
            else { delete state.selected[this.getAttribute('data-role')]; }
        });
        selectionChanged();
    });

    $root.on('click', '.ea-copy-selected', function () {
        copyToSelected(this.getAttribute('data-role'), this.getAttribute('data-field'));
    });

    // While typing: only the mark and the note, so a long paste is told at once. Nothing is
    // staged here and no tab is redrawn; that waits for "change".
    $root.on('input', 'input.ea-setting-input', function () {
        markProblem(this, true);
    });

    // The x beside a staged setting. Updated in place, not with render(), so the
    // grid keeps its scroll position; focus goes back to the input.
    $root.on('click', '.ea-setting-cell .ea-discard-one', function () {
        if (state.busy) { return; }
        var role = this.getAttribute('data-role');
        var fieldName = this.getAttribute('data-field');
        var $cell = $(this).closest('td');
        var $input = $cell.find('.ea-setting-input');
        var loaded = settingBase(role, fieldName, $input.attr('data-kind'));
        delete state.settingsPending[key(role, fieldName)];
        delete state.settingsRefused[key(role, fieldName)];
        $input.val($input.attr('data-kind') === 'list' ? loaded.join(', ') : loaded);
        markProblem($input);
        $cell.removeClass('ea-changed');
        syncCopyButton($cell.find('.ea-setting-row'), role, fieldName);
        $(this).remove();
        refreshTabCounts();
        redrawAfterPress(refreshImported);
        $input.trigger('focus');
    });

    // The x on an added column: drops the column and every unsaved tick in it, under every
    // attribute of the tab (the Indexes tab has Allowed and Default), or those ticks would
    // still be saved with the column no longer drawn. Redraws only the grid, keeping its scroll.
    $root.on('click', '.ea-discard-column', function () {
        if (state.busy) { return; }
        var tab = currentTab();
        var name = this.getAttribute('data-item');
        state.extraColumns[tab.id] = $.grep(state.extraColumns[tab.id] || [], function (n) {
            return n !== name;
        });
        var fields = {};
        $.each(tab.fields, function (i, field) { fields[field.name] = true; });
        var dropped = 0;
        $.each(Object.keys(state.matrixPending), function (i, cellKey) {
            var parts = cellKey.split(SEP);   // role, attribute, item
            if (parts[2] === name && fields[parts[1]]) {
                delete state.matrixPending[cellKey];
                dropped += 1;
            }
        });
        state.message = { kind: 'info', lines: ['Discarded the added column ' + quoted(name) +
            (dropped ? ' and its ' + dropped + ' unsaved tick(s)' : '') + '.'] };
        var wrap = $root.find('.ea-table-wrap')[0];
        var top = wrap.scrollTop;
        var left = wrap.scrollLeft;
        $root.find('.ea-messages').replaceWith(renderMessage());
        renderBody(tab);
        wrap.scrollTop = top;
        wrap.scrollLeft = left;
        refreshTabCounts();
        $root.find('input.ea-add').trigger('focus');
    });

    // ------------------------------------------------- New role and Clone
    //
    // One inline form at a time. Its draft lives in state.form, so a redraw (a tab change, a
    // message) keeps what was typed. Staging puts the role in state.newRoles; nothing reaches
    // Splunk until Save, which creates new roles before it writes any edit.

    function roleNameTaken(name) {
        var wanted = name.toLowerCase();
        var found = false;
        $.each(state.data.roles, function (i, role) {
            if (role.name.toLowerCase() === wanted) { found = true; }
        });
        return found;
    }

    // Why the name cannot be used, as a sentence, or '' when it can. ``touched`` is false for
    // an empty field nobody has typed in yet: it is not valid, but it is not an error either.
    function roleNameProblem(name, touched) {
        if (!name) { return { valid: false, message: touched ? 'Enter a role name.' : '' }; }
        var message = '';
        if (name.length > ROLE_NAME_MAX) {
            message = 'A role name can be at most ' + ROLE_NAME_MAX + ' characters.';
        } else if (/[A-Z]/.test(name)) {
            message = 'Use lower case: Splunk saves role names in lower case.';
        } else if (!ROLE_NAME_RE.test(name)) {
            message = 'Use lower-case letters, digits, "_", "-" and ".", starting with a letter or digit.';
        } else if (roleNameTaken(name)) {
            message = 'A role named ' + quoted(name) + ' already exists.';
        } else if (state.newRoles[name]) {
            message = 'A new role named ' + quoted(name) + ' is already staged.';
        } else if (size(state.newRoles) >= MAX_NEW_ROLES) {
            message = 'At most ' + MAX_NEW_ROLES + ' new roles can be staged at once. Save or discard some first.';
        }
        return { valid: !message, message: message };
    }

    // The first free "<source>_copy", "<source>_copy_2", ...; the source is cut so it fits.
    function copyName(source) {
        return common.copyName(source, ROLE_NAME_MAX, function (name) {
            return roleNameTaken(name) || !!state.newRoles[name];
        });
    }

    function openForm(cloneOf) {
        if (state.busy) { return; }
        state.deleteForm = null;
        state.form = { cloneOf: cloneOf, name: cloneOf ? copyName(cloneOf) : '', touched: !!cloneOf };
        render();
        $root.find('.ea-new-role-name').trigger('focus');
    }

    function closeForm() {
        var opener = state.form ? state.form.cloneOf : null;
        state.form = null;
        render();
        var $back = $root.find('.ea-new-role-open');
        if (opener) {
            $back = $root.find('.ea-clone').filter(function () {
                return this.getAttribute('data-role') === opener;
            });
        }
        $back.first().trigger('focus');
    }

    // The staged ticks and values of a clone: the source's own, on every tab.
    function stageCloneOf(fresh) {
        $.each(state.data.tabs, function (i, tab) {
            if (tab.type === 'matrix') {
                $.each(tab.cells[fresh.cloneOf] || {}, function (field, cell) {
                    $.each(cell.explicit, function (j, item) {
                        // A role staged for deletion cannot be imported by a new one.
                        if (field === 'imported_roles' && state.deleteRoles[item]) { return; }
                        state.matrixPending[key(fresh.name, field, item)] = true;
                    });
                });
            } else {
                var appFields = {};
                $.each(tab.fields, function (j, field) {
                    if (field.kind === 'app') { appFields[field.name] = true; }
                });
                $.each(tab.values[fresh.cloneOf] || {}, function (field, loaded) {
                    // The server refuses an app the caller cannot see for the whole save, clone
                    // and all, so such a default app is left behind and the person is told.
                    if (appFields[field] && loaded.value !== '' && !appKnown(loaded.value)) {
                        fresh.leftBehind = loaded.value;
                        return;
                    }
                    // A copy would always be refused, and with it the clone's other changes.
                    if (appFields[field] && loaded.locked && loaded.value !== '') {
                        fresh.leftBehindLocked = { name: loaded.value, reason: loaded.locked };
                        return;
                    }
                    fresh.initial[field] = $.isArray(loaded.value) ? loaded.value.slice() : loaded.value;
                });
            }
        });
    }

    function stageForm() {
        var form = state.form;
        var check = roleNameProblem(form.name, true);
        if (!check.valid) {
            form.touched = true;
            renderFormNote(check);
            return;
        }
        var fresh = { name: form.name, cloneOf: form.cloneOf, initial: {} };
        if (fresh.cloneOf) { stageCloneOf(fresh); }
        state.newRoles[fresh.name] = fresh;
        state.form = null;
        var lines = ['Staged a new role ' + quoted(fresh.name) + '. Save to create it.'];
        if (fresh.cloneOf) {
            lines[0] += ' It starts with the ticks and settings set on ' + quoted(fresh.cloneOf) +
                ' itself, on every tab; inherited ones are not copied, the clone imports the same roles.';
        }
        if (fresh.leftBehind !== undefined) {
            lines[0] += ' Its default app, ' + quoted(fresh.leftBehind) +
                ', is not an app your account can see, so it is not copied.';
        }
        if (fresh.leftBehindLocked !== undefined) {
            lines[0] += ' Its default app, ' + quoted(fresh.leftBehindLocked.name) + ', is not copied: ' +
                lowerFirst(fresh.leftBehindLocked.reason);
        }
        if (state.roleFilter && !roleFilterMatches(fresh.name)) {
            lines.push('The role filter ' + roleFilterText() + ' hides it. Clear the filter to see it.');
        }
        state.message = { kind: 'info', lines: lines };
        render();
        $root.find('.ea-save').trigger('focus');
    }

    // Drops a staged role, every change staged for it and every staged import of it. Returns
    // how many staged changes went with it.
    function dropNewRole(name) {
        var dropped = 0;
        delete state.newRoles[name];
        delete state.selected[name];
        var pendingName;
        for (pendingName in state.matrixPending) {
            var parts = pendingName.split(SEP);
            if (parts[0] === name || (parts[1] === 'imported_roles' && parts[2] === name)) {
                delete state.matrixPending[pendingName];
                dropped += 1;
            }
        }
        for (pendingName in state.settingsPending) {
            if (pendingName.split(SEP)[0] === name) {
                delete state.settingsPending[pendingName];
                dropped += 1;
            }
        }
        for (pendingName in state.settingsRefused) {
            if (pendingName.split(SEP)[0] === name) { delete state.settingsRefused[pendingName]; }
        }
        return dropped;
    }

    function importsOf(name) {
        var count = 0;
        var pendingName;
        for (pendingName in state.matrixPending) {
            var parts = pendingName.split(SEP);
            if (parts[1] === 'imported_roles' && parts[2] === name && parts[0] !== name) { count += 1; }
        }
        return count;
    }

    function formHelp(form) {
        if (!form.cloneOf) {
            return 'Splunk gives a new role its default capabilities and limits. What you tick and ' +
                'type before saving is added to them.';
        }
        // A clone copies what is saved; say so when the source has edits that are not, or the
        // person finds out only after saving that their unsaved ticks did not come along.
        var unsaved = 0;
        $.each([state.matrixPending, state.settingsPending], function (i, map) {
            var pendingName;
            for (pendingName in map) {
                if (pendingName.split(SEP)[0] === form.cloneOf) { unsaved += 1; }
            }
        });
        return 'The new role starts with the ticks and settings set on ' + form.cloneOf + ' itself, ' +
            'shown as unsaved changes you can edit first. These attributes, which this page does ' +
            'not show, are copied unchanged where ' + form.cloneOf + ' sets them: ' +
            (state.data.clone_copies || []).join(', ') + '.' +
            (unsaved ? ' The ' + unsaved + ' unsaved change(s) to ' + form.cloneOf +
                ' are not copied: the clone starts from what is saved.' : '');
    }

    function renderFormNote(check) {
        common.nameFormNote($root, 'ea-new-role', check, {
            busy: state.busy, validTitle: 'Stage the role; it is created when you save.',
            emptyTitle: 'Enter a role name first.'
        });
    }

    function renderForm() {
        var form = state.form;
        if (!form || !state.data.can_edit) { return null; }
        // Drawn into the page before the note is judged, so renderFormNote can find the box.
        return common.nameForm({
            cls: 'ea-new-role',
            heading: form.cloneOf ? 'Clone ' + form.cloneOf : 'New role',
            help: formHelp(form),
            label: 'Role name',
            name: form.name,
            stageLabel: form.cloneOf ? 'Stage clone' : 'Stage role',
            onInput: function (text) {
                form.name = text;
                form.touched = true;
                renderFormNote(roleNameProblem(form.name, true));
            },
            onStage: stageForm,
            onCancel: closeForm
        });
    }

    $root.on('click', '.ea-clone', function () {
        openForm(this.getAttribute('data-role'));
    });

    // The x on a staged role's row header.
    // Drops a staged role the way its row's x does: after a confirmation when other staged ticks import
    // it. Returns how many staged changes went with it, or -1 when the person declined.
    function dropNewRoleConfirmed(name) {
        var imports = importsOf(name);
        if (imports && !window.confirm('Discard the new role ' + name + ' and ' + imports +
                ' staged change(s) that import it?')) {
            return -1;
        }
        return dropNewRole(name);
    }

    $root.on('click', '.ea-discard-role', function () {
        if (state.busy) { return; }
        var name = this.getAttribute('data-role');
        var dropped = dropNewRoleConfirmed(name);
        if (dropped < 0) { return; }
        state.message = { kind: 'info', lines: ['Discarded the new role ' + quoted(name) +
            (dropped ? ' and its ' + dropped + ' unsaved change(s)' : '') + '.'] };
        var wrap = $root.find('.ea-table-wrap')[0];
        var top = wrap ? wrap.scrollTop : 0;
        var left = wrap ? wrap.scrollLeft : 0;
        render();
        wrap = $root.find('.ea-table-wrap')[0];
        if (wrap) { wrap.scrollTop = top; wrap.scrollLeft = left; }
        $root.find('.ea-new-role-open').first().trigger('focus');
    });

    // ------------------------------------------------------------ Delete role
    //
    // One panel at a time, in the place of the New role form. Opening it stages nothing: it says
    // who holds the role, which roles import it and which objects name it in their permissions,
    // then Stage deletion puts the role in state.deleteRoles. Splunk is asked at Save, last.
    // Everything here is text and attributes: a role, user or object name is data.

    var deleteSeq = 0;

    function roleNamed(name) {
        var found = null;
        $.each(state.data.roles, function (i, role) {
            if (role.name === name) { found = role; }
        });
        return found;
    }

    // The saved roles that import ``name``, by name.
    function importersOf(name) {
        var names = [];
        $.each(state.data.roles, function (i, role) {
            if ($.inArray(name, role.imported_roles) !== -1) { names.push(role.name); }
        });
        return names;
    }

    // "a, b, c, and 3 more": at most DELETE_LIST_CUT names, the rest counted.
    function cutNames(names, total) {
        var shown = names.slice(0, DELETE_LIST_CUT);
        var text = shown.join(', ');
        if (total > shown.length) { text += ', and ' + (total - shown.length) + ' more'; }
        return text;
    }

    // Objects and apps whose read or write permissions hold exactly ``name`` (not a wildcard), from
    // App management's model: [{text}] for the panel.
    function permissionRefs(model, name) {
        var refs = [];
        var types = newMap();
        $.each(model.types || [], function (i, type) { types[type.id] = type.label; });
        var where = function (item) {
            var kinds = [];
            if ($.inArray(name, item.read || []) !== -1) { kinds.push('read'); }
            if ($.inArray(name, item.write || []) !== -1) { kinds.push('write'); }
            return kinds.join(', ');
        };
        $.each(model.objects || [], function (i, object) {
            var kinds = where(object);
            if (kinds) {
                refs.push((types[object.type] || object.type) + ' ' + quoted(object.name) + ' in ' + quoted(object.app) +
                    ' (' + kinds + ')');
            }
        });
        $.each(model.apps || [], function (i, app) {
            var kinds = where(app);
            if (kinds) { refs.push('App ' + quoted(app.name) + ' (' + kinds + ')'); }
        });
        return refs;
    }

    function openDeleteForm(name) {
        if (state.busy) { return; }
        var role = roleNamed(name);
        if (!role || !role.delete) { return; }
        if (!role.delete.allowed) {
            // Activated while refused: say why, in the message area, without redrawing the grid.
            state.message = { kind: 'info', lines: [role.delete.reason] };
            $root.find('.ea-messages').replaceWith(renderMessage());
            return;
        }
        deleteSeq += 1;
        var token = deleteSeq;
        state.form = null;
        state.deleteForm = { name: name, loading: true, error: null, refs: null, token: token };
        render();
        $root.find('.ea-delete-title').trigger('focus');
        $.ajax({
            url: APPS_ENDPOINT,
            type: 'GET',
            dataType: 'json',
            data: { output_mode: 'json' },
            cache: false
        }).done(function (model) {
            var form = state.deleteForm;
            if (!form || form.token !== token) { return; }   // closed, or opened for another role
            form.refs = permissionRefs(model || {}, name);
            form.loading = false;
            fillDeleteRefs(form);
        }).fail(function (xhr) {
            var form = state.deleteForm;
            if (!form || form.token !== token) { return; }
            form.error = String(errorText(xhr)).replace(/[\s.]+$/, '');
            form.loading = false;
            fillDeleteRefs(form);
        });
    }

    function closeDeleteForm() {
        var name = state.deleteForm ? state.deleteForm.name : null;
        state.deleteForm = null;
        render();
        var $back = $root.find('.ea-delete').filter(function () {
            return this.getAttribute('data-role') === name;
        });
        if (!$back.length) { $back = $root.find('.ea-new-role-open'); }
        $back.first().trigger('focus');
    }

    // The lookup has ended: its result goes into the region already on the page (role=status), so
    // it is announced (a live region inserted with its text is not), and focus stays where it is.
    function fillDeleteRefs(form) {
        $root.find('.ea-delete-refs').empty().append(renderDeleteRefs(form).children());
    }

    // The objects part: loading, the list, none, or why it could not be checked.
    function renderDeleteRefs(form) {
        var $refs = el('div', 'ea-delete-refs').attr({ role: 'status', 'aria-live': 'polite' });
        $refs.append(el('p', 'ea-delete-heading', 'Objects and apps whose permissions name it:'));
        if (form.loading) {
            $refs.append(el('p', 'ea-delete-loading', 'Looking for objects whose permissions name ' +
                form.name + '...'));
        } else if (form.error) {
            $refs.append(el('p', 'ea-delete-error', 'Could not check the objects\' permissions: ' +
                form.error + '.'));
        } else if (!form.refs.length) {
            $refs.append(el('p', 'ea-delete-none', 'No object or app you can see names it in its permissions.'));
        } else {
            var $list = el('ul', 'ea-delete-list');
            $.each(form.refs.slice(0, DELETE_LIST_CUT), function (i, text) {
                $list.append(el('li', null, text));
            });
            if (form.refs.length > DELETE_LIST_CUT) {
                $list.append(el('li', null, 'and ' + (form.refs.length - DELETE_LIST_CUT) + ' more'));
            }
            $refs.append($list);
        }
        $refs.append(el('p', 'ea-delete-note', 'Splunk does not remove the name from their permissions, so ' +
            form.name + ' stays in them. Only objects your account can see are listed.'));
        return $refs;
    }

    function renderDeleteForm() {
        var form = state.deleteForm;
        if (!form || !state.data.can_edit) { return null; }
        var role = roleNamed(form.name);
        if (!role) { return null; }
        var heading = 'Delete role ' + role.name + '?';
        var $box = el('div', 'ea-delete-panel').attr({ role: 'group', 'aria-label': heading });
        $box.append(el('h3', 'ea-delete-title', heading).attr('tabindex', '-1'));
        $box.append(el('p', 'ea-delete-help', 'It is deleted when you save. Creating a role of the same ' +
            'name again does not give it back to the users who held it or the roles that imported it.'));

        var users = role.users;
        if (!users || !users.count) {
            $box.append(el('p', 'ea-delete-users', 'No user holds it directly.'));
        } else {
            $box.append(el('p', 'ea-delete-heading', 'Users who hold it directly (' + users.count + '):'));
            $box.append(el('p', 'ea-delete-users', cutNames(users.names, users.count)));
            $box.append(el('p', 'ea-delete-after', 'They lose ' + role.name + ' at Save and keep their other roles.'));
        }
        var importers = importersOf(role.name);
        if (!importers.length) {
            $box.append(el('p', 'ea-delete-importers', 'No role imports it.'));
        } else {
            $box.append(el('p', 'ea-delete-heading', 'Roles that import it (' + importers.length + '):'));
            $box.append(el('p', 'ea-delete-importers', cutNames(importers, importers.length)));
            $box.append(el('p', 'ea-delete-after', 'They stop inheriting from ' + role.name + ' at Save.'));
        }
        $box.append(renderDeleteRefs(form));

        var unsaved = 0;
        var pendingName;
        for (pendingName in state.matrixPending) {
            if (pendingName.split(SEP)[0] === role.name) { unsaved += 1; }
        }
        for (pendingName in state.settingsPending) {
            if (pendingName.split(SEP)[0] === role.name) { unsaved += 1; }
        }
        var imports = importsOf(role.name);
        if (unsaved || imports) {
            var said = [];
            if (unsaved) { said.push(plural(unsaved, 'unsaved change') + ' to ' + role.name); }
            if (imports) {
                said.push(plural(imports, 'unsaved tick') + (imports === 1 ? ' that makes' : ' that make') +
                    ' another role import it');
            }
            $box.append(el('p', 'ea-delete-unsaved', 'Staging the deletion discards ' + said.join(' and ') + '.'));
        }

        $box.append(el('div', 'ea-delete-row')
            .append(el('button', 'btn btn-primary ea-delete-stage', 'Stage deletion').attr('type', 'button')
                .attr('title', 'Stage the deletion; the role is deleted when you save.').on('click', stageDelete))
            .append(el('button', 'btn ea-delete-cancel', 'Cancel').attr('type', 'button').on('click', closeDeleteForm)));
        $box.on('keydown', function (event) {
            if (event.key === 'Escape' || event.which === 27) {
                event.preventDefault();
                closeDeleteForm();
            }
        });
        return $box;
    }

    function stageDelete() {
        var form = state.deleteForm;
        var role = form && roleNamed(form.name);
        if (!role || !role.delete || !role.delete.allowed || state.busy) { return; }
        var name = role.name;
        // What it said, for the review; the lookup may not have finished or may have failed.
        var counts = { users: role.users ? role.users.count : 0, importers: importersOf(name).length,
            objects: form.loading || form.error ? 0 : form.refs.length };
        // Its unsaved ticks and values, and every unsaved tick that makes another role import it, are
        // dropped: the role is going, so they would be refused or lost.
        var imports = importsOf(name);
        var own = dropNewRole(name) - imports;
        state.deleteRoles[name] = counts;
        state.deleteForm = null;
        var discarded = [];
        if (own) { discarded.push(plural(own, 'unsaved change') + ' to it'); }
        if (imports) { discarded.push(plural(imports, 'unsaved tick') + (imports === 1 ? ' that imports' : ' that import') + ' it'); }
        var lines = ['Staged the deletion of ' + quoted(name) + '. Save to delete it.' +
            (discarded.length ? ' Discarded ' + discarded.join(' and ') + '.' : '')];
        if (state.roleFilter && !roleFilterMatches(name)) {
            lines.push('The role filter ' + roleFilterText() + ' hides it. Clear the filter to see it.');
        }
        state.message = { kind: 'info', lines: lines };
        render();
        $root.find('.ea-save').trigger('focus');
    }

    $root.on('click', '.ea-delete', function () {
        openDeleteForm(this.getAttribute('data-role'));
    });

    // The x beside "will be deleted": undoes the staging, and focus goes back to the row's Delete.
    $root.on('click', '.ea-discard-delete', function () {
        if (state.busy) { return; }
        var name = this.getAttribute('data-role');
        delete state.deleteRoles[name];
        state.message = { kind: 'info', lines: ['Undid the deletion of ' + quoted(name) + '.'] };
        var wrap = $root.find('.ea-table-wrap')[0];
        var top = wrap ? wrap.scrollTop : 0;
        var left = wrap ? wrap.scrollLeft : 0;
        render();
        wrap = $root.find('.ea-table-wrap')[0];
        if (wrap) { wrap.scrollTop = top; wrap.scrollLeft = left; }
        $root.find('.ea-delete').filter(function () {
            return this.getAttribute('data-role') === name;
        }).first().trigger('focus');
    });

    // Leaving with unsaved changes silently discards them; let the browser ask.
    $(window).on('beforeunload', function () {
        if (pendingCount() || size(state.settingsRefused)) {
            return 'There are unsaved role changes.';
        }
        return undefined;
    });

    common.columnHighlight($root);
    // Last, after every page handler on the root: it reads the disabled state they set.
    common.gridKeys($root);
    common.watchCellReasons($root);
    start();
}, function (err) {
    // A script this page needs did not load: most often easyadmin_common.js, the helpers it
    // shares with User management (an interrupted download, or a Splunk Web that ran this
    // script before that one). Without this the panel would say "Loading..." for ever. Plain
    // DOM, because the shared helpers may be what is missing; the module names come from
    // RequireJS, not from data, and go in as text.
    require(['splunkjs/mvc/simplexml/ready!'], function () {
        var root = document.getElementById('easyadmin-roles');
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
        message.textContent = 'Role management could not start: '
            + (missing.length ? 'the script "' + missing.join('", "') + '" did not load. '
                : 'a script it needs did not load. ')
            + 'Reload the page. If this keeps happening, reinstall the Easy Admin app.';
        root.textContent = '';
        root.appendChild(message);
    });
});
