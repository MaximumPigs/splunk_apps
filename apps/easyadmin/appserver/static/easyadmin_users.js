/*
 * Easy Admin - user management page.
 *
 * Renders the user model returned by the app's REST endpoint as two tabs:
 *
 *   Roles     a grid of checkboxes, users down the side and roles across
 *   Settings  one row per user: full name, email, time zone, default app, the date of the
 *             last sign-in (read-only), and two actions (unlock a locked-out account, require a new password
 *             at the next sign-in)
 *
 * "Not signed in for N days" beside Filter users keeps only users who have gone that long without
 * signing in (those who never have included); the Settings tab's Last sign-in column and its CSV
 * column come from the same model. All of it is read-only: nothing about it is ever sent back.
 *
 * A time zone or default app Splunk does not report to this account (null in the model) reads
 * "not reported" and has no control: Splunk refused such an account's writes of them too.
 *
 * On Settings a tick box beside each user selects them; a staged setting, or a saved one while its
 * field has focus, then offers "Copy to N selected", which stages the same value in the same setting
 * for every selected user shown (each an ordinary unsaved change).
 *
 * Clicking a user's name opens a read-only panel with what the user ends up with through all
 * their roles (see "effective access panel" below); it follows the unsaved role ticks.
 *
 * It tracks every cell the user has changed, on both tabs, and submits all of
 * them in one request. Save first opens a "Review changes" panel listing every staged change,
 * each with its own x; its Apply button sends the request. Nothing is sent before that. Either tab can also be exported to CSV, built in the
 * page from the saved state.
 *
 * Rendering only: what a change means, validation and the writes themselves
 * live server-side in bin/easyadmin_users_core.py, where they are unit tested.
 * The page never handles a password: nothing here can set one.
 *
 * Every name and value shown here comes from the server and is inserted with
 * text(), val() or attr(), never as HTML, so a user name or real name with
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
    var ENDPOINT = splunkUtil.make_url('/splunkd/__raw/services/easyadmin/users');
    var FILTER_DELAY_MS = 250;
    var TABS = [{ id: 'roles', label: 'Roles' }, { id: 'settings', label: 'Settings' }];
    // Shown in a cell, and written in the CSV, for what Splunk does not tell this account.
    var NOT_REPORTED = 'not reported';

    var $root = $('#easyadmin-users');
    var redrawAfterPress = common.afterPress($root);
    var copyCell = common.copyCell($root, redrawAfterPress, 'data-user', {
        offers: function (name, field) { return copySource(name, field) !== null; },
        sync: function ($row, name, field) { syncCopyButton($row, name, field); }
    });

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
    var rowCells = common.rowCells;
    var columnCells = common.columnCells;
    var explainCell = common.explainCell;
    var csvText = common.csvText;
    var pad = common.pad;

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
        data: null,            // last model from the server
        byName: newMap(),      // user name -> its row in data.users
        tabId: 'roles',
        helpOpen: false,       // How this page works is open (kept for the visit, never stored)
        filter: '',            // user filter text the grid shows
        filterDraft: '',       // what the Filter users field holds
        inactiveDays: '',      // "Not signed in for N days" text the grid shows
        inactiveDaysDraft: '', // what that field holds
        roleFilter: '',        // role filter text the grid shows (Roles tab only)
        roleFilterDraft: '',   // what the Filter roles field holds
        hideEmptyRows: false,     // Hide rows with no ticks (not remembered between visits)
        hideEmptyColumns: false,  // Hide columns with no ticks
        hideReadOnly: false,      // Hide read-only users (both tabs; not remembered between visits)
        grid: null,            // what the Roles grid on show was drawn with (see shownGrid)
        rolePending: newMap(),    // user+roles+role -> true (grant) / false (revoke)
        settingPending: newMap(), // user+field -> {value, previous}
        settingRefused: newMap(), // user+field -> the text typed, held back: the server would refuse it
        actionPending: newMap(),  // user+action -> true
        explicit: newMap(),    // user+roles+role -> true for roles the user holds
        selected: newMap(),    // user name -> true: ticked on Settings (kept for the visit, never stored)
        drawn: [],             // the users the Settings table shows now: what a tick or a copy reaches
        exportInheritance: true,  // CSV: mark inherited roles, add the roles' default app
        busy: false,
        review: false,         // the Review changes panel is open (Save opens it, Apply sends)
        focusAfterApply: false,  // after a save, put focus back on Save (or the filter) once redrawn
        message: null,         // {kind: 'error' | 'success' | 'info', lines: [..], cap / copy: true when it describes the staged set,
                               //  unchecked: true when it says a save could not be checked}
        rolesByName: newMap(), // role name -> {imported_roles, access}, for the access panel
        formats: newMap(),     // field -> {shape: RegExp, names: map or null}, as the endpoint sends them
        panelUser: null        // the user whose effective access the open panel shows
    };
    var filterTimer = null;

    // Role management links here with ?role=<name>: show the users who hold that role. The
    // value only ever goes into the Filter roles field and is compared as text; it never reaches
    // a request or the page's markup. Quotes make the filter an exact name (a plain "admin"
    // would also match sc_admin, and the rows would not match the count that sent the person).
    // The field and the box stay editable, and the address is left as it is, so a reload shows
    // the same list. An empty or malformed value (urlParam gives null) is ignored.
    (function applyRoleFromAddress() {
        var wanted = (common.urlParam('role') || '').replace(/^\s+|\s+$/g, '');
        if (!wanted) { return; }
        state.tabId = 'roles';
        // Filter syntax, not message wording, so not common.quoted: a new quote style must not change it.
        state.roleFilter = state.roleFilterDraft = '"' + wanted + '"';
        state.hideEmptyRows = true;
    }());

    // The name a quoted Filter roles asks for, else null (the text is a substring then).
    function exactRoleFilter() {
        var text = state.roleFilter;
        if (text.length >= 2 && text.charAt(0) === '"' && text.charAt(text.length - 1) === '"') {
            return text.slice(1, -1).toLowerCase();
        }
        return null;
    }

    // Whether the role filter keeps this role's column. One rule for the grid, the review list
    // and the export, so they cannot disagree.
    function roleFilterMatches(name) {
        var exact = exactRoleFilter();
        if (exact !== null) { return name.toLowerCase() === exact; }
        return name.toLowerCase().indexOf(state.roleFilter.toLowerCase()) !== -1;
    }

    // state.filter / state.roleFilter are what the grid shows; the drafts are
    // what the fields hold. Only the timer (or a full render, which rebuilds
    // the fields from the drafts) copies draft to shown, so a click during the
    // pause acts on the grid the person can see and the fields never disagree
    // with it after a redraw (pattern large-list-filter-debounce).
    function flushFilters() {
        if (filterTimer) {
            window.clearTimeout(filterTimer);
            filterTimer = null;
        }
        state.filter = state.filterDraft;
        state.inactiveDays = state.inactiveDaysDraft;
        state.roleFilter = state.roleFilterDraft;
    }

    function filterSoon() {
        if (filterTimer) { window.clearTimeout(filterTimer); }
        filterTimer = window.setTimeout(function () {
            filterTimer = null;
            if (!state.data || (state.filter === state.filterDraft &&
                    state.inactiveDays === state.inactiveDaysDraft &&
                    state.roleFilter === state.roleFilterDraft)) { return; }
            state.filter = state.filterDraft;
            state.inactiveDays = state.inactiveDaysDraft;
            state.roleFilter = state.roleFilterDraft;
            renderBody();
        }, FILTER_DELAY_MS);
    }

    function pendingCount() {
        return size(state.rolePending) + size(state.settingPending) + size(state.actionPending);
    }

    // ---------------------------------------------------------------- data

    function indexUsers(data) {
        state.byName = newMap();
        state.explicit = newMap();
        state.rolesByName = newMap();
        state.formats = newMap();
        // The server's own rules. Names go in a prototype-free map: "constructor" has a zone's shape.
        $.each(data.fields, function (i, field) {
            if (!field.pattern) { return; }
            var names = null;
            if (field.names && field.names.length) {
                names = newMap();
                $.each(field.names, function (j, name) { names[name] = true; });
            }
            state.formats[field.name] = { shape: new RegExp(field.pattern), names: names };
        });
        $.each(data.roles, function (i, role) { state.rolesByName[role.name] = role; });
        $.each(data.users, function (i, user) {
            state.byName[user.name] = user;
            // Read by role name, and a plain object has a "constructor" of its own to give as a reason.
            var inherited = newMap();
            var through;
            for (through in user.inherited) { inherited[through] = user.inherited[through]; }
            user.inherited = inherited;
            $.each(user.roles, function (j, role) {
                state.explicit[key(user.name, 'roles', role)] = true;
            });
        });
    }

    function loadedSetting(user, field) {
        var row = state.byName[user];
        return row ? row[field] : null;
    }

    // Whether Splunk does not report this setting of a listed user: the endpoint then sends null,
    // only for Time zone and Default app. An empty value is "", so it is not this.
    function settingWithheld(userName, field) {
        return loadedSetting(userName, field) === null;
    }

    // Drops staged changes the reloaded state already satisfies (someone else
    // made them, or the save applied them), and those for users who are gone.
    function pruneSatisfied() {
        var dropped = [];
        var unreported = [];
        var name;
        var parts;
        var row;
        for (name in state.rolePending) {
            parts = name.split(SEP);
            if (!state.byName[parts[0]] ||
                    state.rolePending[name] === (state.explicit[name] === true)) {
                delete state.rolePending[name];
            }
        }
        for (name in state.settingPending) {
            parts = name.split(SEP);
            row = state.byName[parts[0]];
            if (!row || row[parts[1]] === state.settingPending[name].value) {
                delete state.settingPending[name];
            } else if (settingWithheld(parts[0], parts[1])) {
                // No field is left to show it, and Splunk would refuse the write.
                unreported.push(parts[0] + ' / ' + fieldLabel(parts[1]));
                delete state.settingPending[name];
            } else if (row[parts[1]] !== state.settingPending[name].previous) {
                // Changed elsewhere since it was staged: a save would be refused
                // again, so drop it and say so instead of leaving it stuck.
                dropped.push(parts[0] + ' / ' + parts[1]);
                delete state.settingPending[name];
            } else if (settingProblem(parts[0], parts[1], state.settingPending[name].value, false)) {
                // Staged under rules the reload no longer sends (an endpoint process of the previous
                // version sent none): held back and marked now, as Apply would refuse the whole save.
                stageSetting(parts[0], parts[1], state.settingPending[name].value);
            }
        }
        // A refused value is the person's own text, so it stays whatever the reload shows. It is
        // judged again: if Splunk now holds that very text, or the server now accepts it, the refusal
        // ends (accepted text becomes an ordinary unsaved change). A user who is gone takes theirs.
        for (name in state.settingRefused) {
            parts = name.split(SEP);
            if (!state.byName[parts[0]]) { delete state.settingRefused[name]; continue; }
            if (settingWithheld(parts[0], parts[1])) {
                unreported.push(parts[0] + ' / ' + fieldLabel(parts[1]));
                delete state.settingRefused[name];
                continue;
            }
            if (!settingProblem(parts[0], parts[1], state.settingRefused[name], false)) {
                stageSetting(parts[0], parts[1], state.settingRefused[name]);
            }
        }
        for (name in state.actionPending) {
            parts = name.split(SEP);
            row = state.byName[parts[0]];
            if (!row || (parts[1] === 'unlock' && !row.locked_out)) {
                delete state.actionPending[name];
            }
        }
        if (state.message && !pendingCount()) {
            // Nothing the save left staged still shows: the first line must not say it does.
            state.message.lines[0] = state.message.lines[0].replace(/ and still show as unsaved:$/, ':');
        }
        if (dropped.length) {
            addLine('These settings changed in Splunk since you staged them, so your edit was ' +
                'dropped. Check the new value and edit again: ' + dropped.join(', ') + '.');
        }
        if (unreported.length) {
            addLine((unreported.length === 1
                ? 'This setting was dropped, because Splunk does not report it to your account and it ' +
                    'cannot be changed here: '
                : 'These settings were dropped, because Splunk does not report them to your account ' +
                    'and they cannot be changed here: ') + unreported.join(', ') + '.');
        }
    }

    // A line under what the page is already saying, or a message of its own.
    function addLine(line) {
        if (state.message) {
            state.message.lines.push(line);
        } else {
            state.message = { kind: 'info', lines: [line] };
        }
    }

    // ---------------------------------------------------------------- selection (Settings tab)
    //
    // The tick boxes only choose which users a copy reaches. A user the account may not change has a
    // disabled box, and without edit_user the tab has no tick column at all.

    function tickable(user) {
        return !!(state.data.can_edit && user.editable);
    }

    function selectionStats(users) {
        return common.selectionStats(users, state.selected, tickable);
    }

    // Keeps the selection to users who are still listed and may still be changed.
    function pruneSelection() {
        var name;
        for (name in state.selected) {
            var user = state.byName[name];
            if (!(user && tickable(user))) { delete state.selected[name]; }
        }
    }

    // The value a cell would copy: the staged one, never refused text, or, while the cell has focus,
    // the user's saved one (savedSource). A staged empty one is a value (it clears the setting, and
    // for Default app means "(role default)"), so only null is "nothing".
    function copySource(name, field) {
        var cellKey = key(name, field);
        if (cellKey in state.settingRefused) { return null; }
        if (cellKey in state.settingPending) { return state.settingPending[cellKey].value; }
        return copyCell.is(name, field) ? savedSource(name, field) : null;
    }

    // Control characters, as the server's CONTROL_RE: it refuses them in every setting.
    var CONTROL_CHARS = /[\x00-\x1f\x7f]/;

    // The user's saved value as typing it would send it, or null when there is none or the server
    // would refuse it on another user (and with it the whole save). A default app the page does not
    // list is not offered either: it could give users an app that is gone or hidden.
    function savedSource(name, field) {
        var value = trimmed(loadedSetting(name, field) || '');
        if (!value || CONTROL_CHARS.test(value) || lengthProblem(field, value) || formatProblem(field, value)) {
            return null;
        }
        return field === 'defaultApp' && $.inArray(value, state.data.apps) === -1 ? null : value;
    }

    // Names are compared as attribute values, never built into a selector.
    function cellControl(selector, name, field) {
        return $root.find(selector).filter(function () {
            return this.getAttribute('data-user') === name && this.getAttribute('data-field') === field;
        });
    }

    // The ticked users on show whose value of this field Splunk does not report: a copy cannot reach
    // them. Counted once per field and pass, as a table can hold a button per user.
    function withheldTicked(stats, field) {
        if (!stats.withheld) { stats.withheld = newMap(); }
        if (stats.withheld[field] === undefined) {
            var count = 0;
            var name;
            for (name in stats.names) {
                if (settingWithheld(name, field)) { count += 1; }
            }
            stats.withheld[field] = count;
        }
        return stats.withheld[field];
    }

    // Shows the button with how many users it reaches, or hides it when none. In place: it never
    // recreates the button, because change fires on mousedown and a new one would lose the click.
    function updateCopyButton($button, stats) {
        var name = $button.attr('data-user');
        var field = $button.attr('data-field');
        // The source is never one of the withheld: it has a value.
        var count = common.targetCount(stats, name) - withheldTicked(stats, field);
        var value = copySource(name, field);
        common.showCopyButton($button, count && value !== null ? common.copyLabel(count, fieldLabel(field),
            settingText(field, value), 'selected user', 'selected users') : null);
    }

    function copyButton(name, field) {
        return el('button', 'btn-link ea-copy-selected').attr({
            type: 'button', hidden: 'hidden', 'data-user': name, 'data-field': field
        }).prop('disabled', state.busy);
    }

    function setSelectAllBox($box, stats) {
        common.setSelectAllBox($box, stats, 'user', 'users');
    }

    // After a tick: the header box and every copy button, in place, so focus and scroll stay.
    function selectionChanged() {
        var stats = selectionStats(state.drawn);
        setSelectAllBox($root.find('.ea-select-all'), stats);
        $root.find('.ea-copy-selected').each(function () { updateCopyButton($(this), stats); });
        $root.find('.ea-table-wrap').attr('data-selected', String(stats.ticked));
    }

    // Stages the source's value in ``field`` for every ticked user who is shown and editable, other
    // than the source, as typing it there would. One redraw however many users. "Shown" is what is
    // drawn, not what a filter still being typed will keep.
    function copyToSelected(name, field) {
        if (state.busy) { return; }
        var value = copySource(name, field);
        if (value === null) { return; }
        var users = state.drawn;
        var stats = selectionStats(users);
        var copied = 0;
        var already = 0;
        var unreported = 0;
        $.each(users, function (i, user) {
            if (user.name === name || !stats.names[user.name]) { return; }
            if (settingWithheld(user.name, field)) { unreported += 1; return; }
            var cellKey = key(user.name, field);
            delete state.settingRefused[cellKey];
            if (user[field] === value) {
                // Splunk already holds it: nothing to stage, and a different staged value there
                // goes, as typing the saved value back would drop it.
                already += 1;
                delete state.settingPending[cellKey];
                return;
            }
            state.settingPending[cellKey] = { value: value, previous: user[field] };
            copied += 1;
        });
        var hidden = 0;
        $.each(state.selected, function (selectedName) {
            if (selectedName !== name && !stats.names[selectedName] && state.byName[selectedName]) { hidden += 1; }
        });
        redrawKeepingScroll();
        refreshTabCounts();
        if (field === 'defaultApp') { refreshPanel(); }
        if (state.review) { drawReview(); }
        // Set after refreshTabCounts, which ends the message of the staged set this one replaces.
        var lines = common.copyOutcome({ copied: copied, already: already, hidden: hidden, label: fieldLabel(field),
            value: settingText(field, value), one: 'selected user', many: 'selected users' });
        if (unreported) {
            lines.push((unreported === 1 ? '1 selected user was' : unreported + ' selected users were') +
                ' not changed: Splunk does not report this setting to your account.');
        }
        state.message = { kind: 'info', copy: true, lines: lines };
        $root.find('.ea-messages').replaceWith(renderMessage());
        var $again = cellControl('.ea-copy-selected', name, field)
            .filter(function () { return !this.hasAttribute('hidden'); });
        ($again.length ? $again : cellControl('.ea-setting-input', name, field)).first().trigger('focus');
    }

    // A reload that no longer lists the user whose panel is open closes it, and says why.
    function closeGonePanel() {
        if (!state.panelUser || state.byName[state.panelUser]) { return; }
        var line = state.panelUser + ' is no longer listed, so their access panel was closed.';
        state.panelUser = null;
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
            indexUsers(data);
            pruneSatisfied();
            pruneSelection();
            closeGonePanel();
        }).fail(function (xhr) {
            state.message = common.readFailed(state.message, 'users', 'table', errorText(xhr));
        }).always(function () {
            state.busy = false;
            render();
        });
    }

    function collectChanges() {
        var changes = [];
        var name;
        var parts;
        for (name in state.rolePending) {
            parts = name.split(SEP);
            changes.push({ user: parts[0], field: 'roles', item: parts[2],
                grant: state.rolePending[name] });
        }
        for (name in state.settingPending) {
            parts = name.split(SEP);
            changes.push({ user: parts[0], field: parts[1],
                value: state.settingPending[name].value,
                previous: state.settingPending[name].previous });
        }
        for (name in state.actionPending) {
            parts = name.split(SEP);
            changes.push({ user: parts[0], action: parts[1] });
        }
        return changes;
    }

    // True when a staged change alters the roles of the signed-in user's own row.
    function changesOwnRoles(changes) {
        var own = state.data.user_name;
        var found = false;
        $.each(changes, function (i, change) {
            if (own && change.user === own && change.field === 'roles') { found = true; }
        });
        return found;
    }

    function snapshotPending() {
        var list = [];
        $.each([state.rolePending, state.settingPending, state.actionPending], function (i, map) {
            var name;
            for (name in map) {
                list.push({ map: map, name: name, value: JSON.stringify(map[name]) });
            }
        });
        return list;
    }

    // The most characters a setting field holds: the server sends it with each text field (Splunk
    // stores 1023), so the page and the endpoint refuse at the same length.
    function fieldLimit(fieldName) {
        var found = null;
        $.each(state.data.fields, function (i, field) {
            if (field.name === fieldName) { found = field.max_length; }
        });
        return found || common.MAX_VALUE_LENGTH;
    }

    function fieldLabel(fieldName) {
        var label = fieldName;
        $.each(state.data.fields, function (i, field) {
            if (field.name === fieldName) { label = field.label; }
        });
        return label;
    }

    // The note the review adds when a value was held back (too long, or badly formed): what is not
    // in this save, so nobody finds out afterwards that it was left out. The note under each field
    // gives the reason.
    function refusedNote() {
        var labels = newMap();
        var names = [];
        var name;
        $.each(state.data.fields, function (i, field) { labels[field.name] = field.label; });
        for (name in state.settingRefused) {
            var parts = name.split(SEP);
            names.push(parts[0] + ' / ' + (labels[parts[1]] || parts[1]));
        }
        if (!names.length) { return ''; }
        var shown = names.slice(0, 5).join(', ');
        if (names.length > 5) { shown += ' and ' + (names.length - 5) + ' more'; }
        return names.length + (names.length === 1 ? ' setting' : ' settings') +
            ' cannot be saved as typed and ' + (names.length === 1 ? 'is' : 'are') + ' not included: ' + shown + '.';
    }

    // Save opens the review. The size check stays here, before the panel: over the cap, nothing is
    // asked or sent and every staged edit stays staged. Discarding lines can only make the request
    // smaller, so Apply does not check again; the server enforces the same cap as the backstop.
    function save() {
        var changes = collectChanges();
        if (!changes.length) { return; }

        // The body is built once and the measured string is the one sent, so the size the page
        // checks is the size the server counts.
        var bytes = common.requestBytes(JSON.stringify({ changes: changes }));
        var limit = common.requestLimit();
        if (bytes > limit) {
            state.message = { kind: 'error', cap: true,
                lines: ['Nothing was saved. ' + common.sizeRefusal(bytes, limit, 'save')] };
            $root.find('.ea-messages').replaceWith(renderMessage());
            return;
        }
        // A filter waits for a pause in typing. Save pressed inside that pause applies it now, so the
        // grid behind the review and the review's "hidden by filter" tags agree.
        if (filterTimer) {
            flushFilters();
            renderBody();
        }
        // The effective-access panel uses the same slot on the right: one panel at a time.
        if (state.panelUser) {
            state.panelUser = null;
            buildPanel();
        }
        state.review = true;
        drawReview();
    }

    // Role edits take effect at once, so the size of the submit is explicit first.
    function reviewSummary(changes) {
        var users = newMap();
        $.each(changes, function (i, change) { users[change.user] = true; });
        return 'Apply ' + changes.length + ' change(s) to ' + size(users) + ' user(s)?';
    }

    // Changing your own roles can remove your own access to this page and to Splunk administration,
    // so say so first, as an error; it is allowed.
    function reviewNotes(changes) {
        var notes = [];
        if (changesOwnRoles(changes)) {
            notes.push({ error: true, text: 'This changes the roles of your own account (' +
                state.data.user_name + '). Removing roles can lock you out of this page and of Splunk administration.' });
        }
        var refused = refusedNote();
        if (refused) { notes.push({ text: refused }); }
        return notes;
    }

    // What a value looks like in the list: an empty Default app takes the roles' default, any other
    // empty value is just empty.
    function settingText(field, value) {
        return common.reviewValueText(value, field === 'defaultApp' ? '(role default)' : '(empty)');
    }

    var ACTION_LABELS = { unlock: 'Unlock', force_password_change: 'Require a new password' };
    var ACTION_ORDER = ['unlock', 'force_password_change'];

    // One line per staged change (their count is pendingCount, the Save button's). A user or role the
    // name filters hide is tagged: the change is kept and saved, and the list is how it is seen. The
    // hide boxes never hide a staged change, so they are not part of this.
    function reviewLines() {
        var lines = [];
        var labels = newMap();
        var order = newMap();
        $.each(state.data.fields, function (i, field) {
            labels[field.name] = field.label;
            order[field.name] = i;
        });
        var inactive = inactiveFilter();
        // The same rule as the grid and the export (userShown), so they cannot disagree.
        var userHidden = function (name) {
            var row = state.byName[name];
            if (row) { return !userShown(row, inactive); }
            return !!state.filter && name.toLowerCase().indexOf(state.filter.toLowerCase()) === -1;
        };
        // A user must keep one role (the grid locks the last ticked box; splunkd refuses none). Discarding
        // the tick of the only role a user would hold leaves them none, so that line's x is locked, and the
        // note names the unticks to discard first. One pass over the staged ticks, not one per line: a column
        // box can stage a tick for every user at once.
        var staged = newMap();   // user -> role -> staged tick
        var stagedName;
        for (stagedName in state.rolePending) {
            var bits = stagedName.split(SEP);
            if (!staged[bits[0]]) { staged[bits[0]] = newMap(); }
            staged[bits[0]][bits[2]] = state.rolePending[stagedName];
        }
        var lastRoleNote = function (userName, role) {
            var mine = staged[userName];
            var row = state.byName[userName];
            if (!mine || !mine[role] || !row) { return ''; }
            var others = 0;
            var unticked = [];
            $.each(row.roles, function (i, held) {
                if (held !== role && mine[held] !== false) { others += 1; }
            });
            $.each(mine, function (held, tick) {
                if (held !== role && tick && $.inArray(held, row.roles) === -1) { others += 1; }
                if (!tick) { unticked.push(quoted(held)); }
            });
            if (others) { return ''; }
            unticked.sort();
            return 'Kept: ' + quoted(userName) + ' would have no role left. Discard the change to ' +
                (unticked.length > 1 ? 'one of ' : '') + unticked.join(', ') + ' first.';
        };
        var name;
        var parts;
        for (name in state.rolePending) {
            parts = name.split(SEP);
            var keep = lastRoleNote(parts[0], parts[2]);
            lines.push({ owner: parts[0], kind: 'tick', key: name, tab: 'roles', field: 'roles', item: parts[2],
                tabIndex: 0, fieldIndex: 0, where: 'Roles',
                from: state.explicit[name] === true ? 'ticked' : 'unticked',
                to: state.rolePending[name] ? 'ticked' : 'unticked',
                note: keep, locked: keep ? 'A user must keep at least one role.' : '',
                hidden: userHidden(parts[0]) ||
                    (!!state.roleFilter && !roleFilterMatches(parts[2])) });
        }
        for (name in state.settingPending) {
            parts = name.split(SEP);
            lines.push({ owner: parts[0], kind: 'setting', key: name, tab: 'settings', field: parts[1],
                tabIndex: 1, fieldIndex: order[parts[1]] || 0, where: 'Settings / ' + (labels[parts[1]] || parts[1]),
                from: settingText(parts[1], state.settingPending[name].previous),
                to: settingText(parts[1], state.settingPending[name].value),
                hidden: userHidden(parts[0]) });
        }
        for (name in state.actionPending) {
            parts = name.split(SEP);
            lines.push({ owner: parts[0], kind: 'action', key: name, tab: 'settings', field: parts[1],
                tabIndex: 1, fieldIndex: state.data.fields.length + $.inArray(parts[1], ACTION_ORDER),
                where: 'Settings / ' + (ACTION_LABELS[parts[1]] || parts[1]), hidden: userHidden(parts[0]) });
        }
        return lines;
    }

    function drawReview(focusIndex) {
        var changes = state.data ? collectChanges() : [];
        if (!state.review || !changes.length) {
            state.review = false;
            common.reviewPanel($root, null);
            return;
        }
        common.reviewPanel($root, {
            summary: reviewSummary(changes),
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

    // Focus goes to Save when it can take it (changes are still staged), else to the user filter.
    function focusSaveOrFilter() {
        var $save = $root.find('.ea-save');
        ($save.length && !$save.prop('disabled') ? $save : $root.find('.ea-filter')).first().trigger('focus');
    }

    function closeReview() {
        state.review = false;
        common.reviewPanel($root, null);
        focusSaveOrFilter();
    }

    // Redraws the grid where it was scrolled to.
    function redrawKeepingScroll() {
        var wrap = $root.find('.ea-table-wrap')[0];
        var top = wrap ? wrap.scrollTop : 0;
        var left = wrap ? wrap.scrollLeft : 0;
        renderBody();
        wrap = $root.find('.ea-table-wrap')[0];
        if (wrap) { wrap.scrollTop = top; wrap.scrollLeft = left; }
    }

    // The x on a line undoes the change the way the grid's own controls do, then the grid, the tab
    // counts and the Save count are brought up to date at once and the list is drawn again.
    function discardReviewLine(line, index) {
        if (state.busy || line.locked) { return; }
        if (line.kind === 'tick') {
            delete state.rolePending[line.key];
        } else if (line.kind === 'setting') {
            delete state.settingPending[line.key];
        } else {
            delete state.actionPending[line.key];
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
        if (!changes.length) { return; }
        var body = JSON.stringify({ changes: changes });

        state.focusAfterApply = true;
        // What this request carries. Edits made while it is in flight are not
        // in it, so only these are cleared when it succeeds.
        var submitted = snapshotPending();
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
            // A saved user can carry a note: the write went through but Splunk could not be asked
            // to check it. An unchanged user's message is counted below, not repeated.
            var notes = [];
            $.each(body.results || [], function (i, result) {
                if (result.status === 'error') {
                    failed[result.user] = true;
                    lines.push(result.user + ': ' + result.message);
                } else if (result.status === 'updated' && result.message) {
                    notes.push(result.user + ': ' + result.message);
                }
            });
            // Keep the edits of users that failed, so they can be retried or
            // corrected; everything else has been applied.
            $.each(submitted, function (i, entry) {
                if (!failed[entry.name.split(SEP)[0]] && JSON.stringify(entry.map[entry.name]) === entry.value) {
                    delete entry.map[entry.name];
                }
            });
            if (body.failed) {
                lines.unshift('Updated ' + body.updated + ' user(s); ' + body.failed +
                    ' could not be updated and still show as unsaved:');
                state.message = { kind: 'error', lines: lines.concat(notes) };
            } else {
                var done = 'Updated ' + body.updated + ' user(s).';
                if (body.unchanged) {
                    done += ' ' + body.unchanged + ' already matched what you asked for.';
                }
                state.message = notes.length ? { kind: 'info', unchecked: true, lines: [done].concat(notes) } :
                    { kind: 'success', lines: [done] };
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
        $root.find('.ea-save').prop('disabled', state.busy || !count)
            .text(count ? 'Save ' + count + ' change(s)' : 'Save changes');
        $root.find('.ea-discard').prop('disabled', state.busy || !(count || size(state.settingRefused)));
    }

    function tabCount(tabId) {
        if (tabId === 'roles') { return size(state.rolePending); }
        return size(state.settingPending) + size(state.actionPending);
    }

    function renderTabs() {
        var $tabs = el('div', 'ea-tabs').attr('role', 'tablist');
        $.each(TABS, function (i, tab) {
            var count = tabCount(tab.id);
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

    // "Not signed in for [ ] days" and the note beside it. The label wraps the box, so its visible
    // words are the box's name. Typing updates the note and aria-invalid in place (the toolbar is
    // not rebuilt, so the caret stays) and the grid after the usual pause.
    function inactiveControl() {
        var reported = state.data.last_login_reported;
        var $note = el('span', 'ea-inactive-note').attr({ id: 'ea-inactive-note', 'aria-live': 'polite' });
        var $input = el('input', 'ea-inactive-days').attr({
            type: 'text', inputmode: 'numeric', autocomplete: 'off',
            title: 'Shows only users who have not signed in for at least this many days, ' +
                'including users who never have. Leave blank to show everyone.'
        }).val(state.inactiveDaysDraft);
        if (!reported) { $input.attr('disabled', 'disabled'); }
        var showNote = function () {
            var problem = reported ? inactiveFilterFor($input.val()).problem : DAYS_OFF_NOTE;
            $note.text(problem);
            if (problem) {
                $input.attr('aria-describedby', 'ea-inactive-note');
            } else {
                $input.removeAttr('aria-describedby');
            }
            if (reported && problem) { $input.attr('aria-invalid', 'true'); } else { $input.removeAttr('aria-invalid'); }
        };
        $input.on('input', function () {
            state.inactiveDaysDraft = $(this).val();
            showNote();
            filterSoon();
        });
        showNote();
        return $([
            el('label', 'ea-inactive').append(el('span', null, 'Not signed in for')).append($input)
                .append(el('span', null, 'days'))[0],
            $note[0]
        ]);
    }

    function renderToolbar() {
        var $bar = el('div', 'ea-toolbar');
        var canEdit = state.data.can_edit;

        var $filter = el('input', 'ea-filter')
            .attr({
                type: 'text', placeholder: 'Filter users', 'aria-label': 'Filter users',
                title: 'Shows only the users whose name or full name contains the text'
            })
            .val(state.filterDraft);
        // A site can have hundreds of users: wait for a pause in typing, and
        // redraw only the grid, not the toolbar the person is typing in.
        $filter.on('input', function () {
            state.filterDraft = $(this).val();
            filterSoon();
        });
        $bar.append($filter);
        $bar.append(inactiveControl());
        // Not class ea-filter: the tests (and the page) find "Filter users" by it.
        if (state.tabId === 'roles') {
            $bar.append(el('input', 'ea-role-filter')
                .attr({
                    type: 'text', placeholder: 'Filter roles', 'aria-label': 'Filter roles',
                    title: 'Shows only the role columns whose name contains the text. ' +
                        'Put a name in double quotes to show only that role.'
                })
                .val(state.roleFilterDraft)
                .on('input', function () {
                    state.roleFilterDraft = $(this).val();
                    filterSoon();
                }));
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
            .attr({ type: 'button', title: 'Saved values of the users and roles shown, as a CSV file' })
            .on('click', exportCsv));
        $actions.append(el('button', 'btn ea-reload', 'Reload').prop('disabled', state.busy).on('click', function () {
            state.message = null;
            state.selected = newMap();
            load();
        }));
        if (canEdit) {
            $actions.append(el('button', 'btn ea-discard', 'Discard changes').on('click', function () {
                state.rolePending = newMap();
                state.settingPending = newMap();
                state.settingRefused = newMap();
                state.actionPending = newMap();
                state.message = null;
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
                'Read-only: your account does not hold the edit_user capability.'));
        }
        return $box;
    }

    // ------------------------------------------------ last sign-in and the inactivity filter
    //
    // The model says per user when they last signed in (last_login, an epoch), what that means
    // (last_login_status: signed_in, never, not_reported) and how many whole days ago it was on the
    // server's clock (last_login_days). Here it is only shown, filtered on and exported; nothing
    // about it is ever sent back.
    var DAYS_MAX = 36500;
    var DAYS_PROBLEM = 'Not applied: enter a whole number of days from 1 to 36,500, such as 90.';
    var DAYS_OFF_NOTE = 'Splunk does not report when users last signed in, so this filter is off.';

    // What a "Not signed in for" text asks for: {on, days, problem}. Blank is off, not a problem.
    // Only digits are accepted (no sign, point or exponent) and the number is bounded, so nothing
    // typed is used as anything but a count.
    function inactiveFilterFor(text) {
        var trimmed = String(text).replace(/^\s+|\s+$/g, '');
        var off = { on: false, days: 0, problem: '' };
        if (!trimmed || !state.data || !state.data.last_login_reported) { return off; }
        if (/^[0-9]{1,6}$/.test(trimmed)) {
            var days = parseInt(trimmed, 10);
            if (days >= 1 && days <= DAYS_MAX) { return { on: true, days: days, problem: '' }; }
        }
        off.problem = DAYS_PROBLEM;
        return off;
    }

    function inactiveFilter() { return inactiveFilterFor(state.inactiveDays); }

    function textMatches(user) {
        var needle = state.filter.toLowerCase();
        if (!needle) { return true; }
        return user.name.toLowerCase().indexOf(needle) !== -1 ||
            user.realname.toLowerCase().indexOf(needle) !== -1;
    }

    // Never signed in counts as inactive; a user whose sign-in Splunk does not report is neither
    // (they are left out and counted in the Hidden: line).
    function userInactive(user, days) {
        return user.last_login_status === 'never' ||
            (user.last_login_status === 'signed_in' && user.last_login_days >= days);
    }

    // The one rule for whether a user is shown: the grid, the review list and the export all use it.
    function userShown(user, inactive) {
        return textMatches(user) && (!inactive.on || userInactive(user, inactive.days));
    }

    // The users the text and the inactivity filter leave on show, before the read-only box.
    function namedUsers() {
        var inactive = inactiveFilter();
        if (!state.filter && !inactive.on) { return state.data.users; }
        return $.grep(state.data.users, function (user) { return userShown(user, inactive); });
    }

    // The users that have unsaved work of any kind (a role tick, a setting, an action, or a value
    // held back from the save), by name. One pass over the maps, so a large site is not
    // scanned once per user.
    function stagedUsers() {
        var staged = newMap();
        var maps = [state.rolePending, state.settingPending, state.actionPending, state.settingRefused];
        $.each(maps, function (i, map) {
            var name;
            for (name in map) { staged[name.split(SEP)[0]] = true; }
        });
        return staged;
    }

    // Hide read-only users: only with edit rights (without them every row is read-only and the
    // notice above says so), and never a user with an unsaved change, like the other hide boxes.
    function readOnlyHidesAny() {
        return !!(state.data.can_edit && state.hideReadOnly);
    }

    function withoutReadOnly(users) {
        if (!readOnlyHidesAny()) { return users; }
        var staged = stagedUsers();
        return $.grep(users, function (user) { return user.editable || staged[user.name]; });
    }

    function visibleUsers() {
        return withoutReadOnly(namedUsers());
    }

    // How many of the users the filters leave are left out by the read-only box. A user the
    // inactivity filter already left out (sign-in not reported) is counted there, not here.
    function hiddenReadOnly() {
        if (!readOnlyHidesAny()) { return 0; }
        return namedUsers().length - visibleUsers().length;
    }

    // Users the inactivity filter leaves out only because Splunk does not say when they signed in.
    function unreportedLeftOut(inactive) {
        if (!inactive.on) { return 0; }
        return $.grep(state.data.users, function (user) {
            return textMatches(user) && user.last_login_status === 'not_reported';
        }).length;
    }

    function localDate(epoch) {
        var d = new Date(epoch * 1000);
        return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate());
    }

    function localDateTime(epoch) {
        var d = new Date(epoch * 1000);
        return localDate(epoch) + ' ' + pad(d.getHours()) + ':' + pad(d.getMinutes());
    }

    function isoUtc(epoch) {
        return new Date(epoch * 1000).toISOString().replace(/\.\d{3}Z$/, 'Z');
    }

    // days counts whole 24-hour periods on the server's clock, not calendar days: a sign-in 20 hours
    // ago can carry yesterday's date, so 0 is "less than a day ago", never "today".
    function daysAgoText(days) {
        if (days === 0) { return 'less than a day ago'; }
        return days + (days === 1 ? ' day ago' : ' days ago');
    }

    // The Settings tab's Last sign-in cell. The date is the browser's local one; the hover text
    // has the time and how long ago it was.
    function lastLoginCell(user) {
        var $td = el('td', 'ea-cell ea-setting-cell');
        if (user.last_login_status === 'signed_in') {
            return $td.append(el('time', 'ea-last-login', localDate(user.last_login)).attr({
                datetime: isoUtc(user.last_login),
                title: 'Last signed in ' + localDateTime(user.last_login) + ' (your time zone), ' +
                    daysAgoText(user.last_login_days)
            }));
        }
        if (user.last_login_status === 'never') {
            return $td.append(el('span', 'ea-none', 'never').attr('title',
                'This user has not signed in successfully.'));
        }
        return $td.append(el('span', 'ea-none', NOT_REPORTED).attr('title',
            'Splunk does not report when this user last signed in.'));
    }

    // The words for the CSV: an ISO 8601 UTC time, never, or not reported.
    function lastLoginCsv(user) {
        if (user.last_login_status === 'signed_in') { return isoUtc(user.last_login); }
        return user.last_login_status === 'never' ? 'never' : NOT_REPORTED;
    }

    function daysPhrase(days) { return days + ' days or more'; }

    // The first column: the user's name, and on a line under it the marks: "you"
    // on the signed-in account and, for an account that cannot be edited here, a
    // tag with how it signs in. The reason is the tag's hover text (and read by
    // screen readers). The marks sit under the name so a long name never pushes
    // them past the column's edge.
    function userHeader(user, withBox) {
        var $name = el('th', 'ea-role ea-user').attr('scope', 'row');
        var $head = el('div', 'ea-user-head');
        var $label = el('div', 'ea-user-label');
        var $tags = el('div', 'ea-user-tags');
        if (withBox) {
            $head.append(el('input', 'ea-select-row').attr({
                type: 'checkbox',
                // Arrow keys move between a grid's controls; only one is a tab stop (gridKeys).
                tabindex: '-1',
                'aria-label': 'Tick or untick every role shown for ' + user.name,
                title: 'Tick or untick every role shown for ' + user.name
            }));
        }
        // A real button: the name opens the effective-access panel (keyboard and screen reader too).
        var $open = el('button', 'ea-user-name ea-user-open btn-link', user.name).attr({
            type: 'button', 'data-user': user.name, 'aria-haspopup': 'dialog',
            title: 'Show the effective access of ' + user.name
        });
        if (withBox) { $open.attr('tabindex', '-1'); }
        $label.append($open);
        if (user.name === state.data.user_name) {
            $tags.append(el('span', 'ea-badge ea-you', 'you'));
        }
        if (!user.editable) {
            $tags.append(el('span', 'ea-badge ea-readonly', 'read-only').attr('title', user.reason));
            $tags.append(el('span', 'ea-badge ea-signin', user.type).attr('title', user.reason));
        }
        if ($tags.children().length) {
            $label.append($tags);
        }
        if (!user.editable) {
            $label.append(el('span', 'ea-sr-only', user.reason));
        }
        $head.append($label);
        $name.append($head);
        if (user.realname) {
            $name.attr('title', user.name + ' (' + user.realname + ')');
        }
        return $name;
    }

    function roleChecked(userName, role) {
        var cellKey = key(userName, 'roles', role);
        return cellKey in state.rolePending ? state.rolePending[cellKey] : state.explicit[cellKey] === true;
    }

    // A user must keep one role (splunkd refuses none), so the last ticked
    // box is locked, and says why; a box nobody may change is disabled. An unticked
    // box of a role the user gets through another (`reasons`, see shadingModel) is
    // shaded and says which. Recomputed for one row whenever one of its boxes moves.
    function guardRow($tr, user, reasons) {
        var canEdit = state.data.can_edit && user.editable;
        // Cells only: the row's own tick-all box is not a role.
        // Plus the roles held in columns Filter roles hides: they still count.
        var ticked = $tr.find('td.ea-cell input:checked').length + outsideOf(user.name);
        $tr.find('td.ea-cell input').each(function () {
            var last = this.checked && ticked === 1;
            var locked = canEdit && last ? 'A user must keep at least one role.' : '';
            this.disabled = !canEdit;
            // `reasons` never names a role the user holds, so a ticked box is not shaded.
            var reason = reasons[this.getAttribute('data-item')] || '';
            this.parentNode.classList.toggle('ea-effective', !!reason);
            explainCell(this.parentNode, this, locked || reason, !!locked);
        });
    }

    // What each user will have through their roles after Save: user -> {role: reason}. Built once per
    // draw or change. With no role staged for the user it is the server's own map (user.inherited);
    // otherwise the same answer worked out here, in the server's words and order
    // (easyadmin_core._inherited_roles with held=True, _imported_sources and _chain, which it mirrors).
    function shadingModel() {
        var staged = newMap();    // user -> role -> true / false
        var walks = newMap();     // held role -> the roles reached through its imports, in the walk's order
        var answers = newMap();   // a set of held roles -> its reasons: many users hold the same set
        var name;
        for (name in state.rolePending) {
            var parts = name.split(SEP);
            staged[parts[0]] = staged[parts[0]] || newMap();
            staged[parts[0]][parts[2]] = state.rolePending[name];
        }

        function imports(role) {
            return state.rolesByName[role] ? state.rolesByName[role].imported_roles : [];
        }

        function walk(direct) {
            if (walks[direct]) { return walks[direct]; }
            var order = [];
            var seen = newMap();
            var stack = imports(direct).slice();
            seen[direct] = true;
            while (stack.length) {
                var current = stack.pop();
                if (seen[current]) { continue; }
                seen[current] = true;
                order.push(current);
                Array.prototype.push.apply(stack, imports(current));
            }
            walks[direct] = order;
            return order;
        }

        function reasonsFor(held) {
            var via = newMap();     // role reached -> the held role it comes through, '' when held
            var route = held.slice();
            var found = newMap();
            var reasons = newMap();
            var item;
            held.forEach(function (role) { via[role] = ''; });
            held.forEach(function (role) {
                walk(role).forEach(function (other) {
                    if (!(other in via)) { via[other] = role; route.push(other); }
                });
            });
            route.forEach(function (role) {
                var mine = newMap();
                imports(role).forEach(function (given) {
                    if (mine[given]) { return; }
                    mine[given] = true;
                    if (found[given]) { found[given].count += 1; } else { found[given] = { role: role, count: 1 }; }
                });
            });
            for (item in found) {
                if (via[item] === '') { continue; }   // held directly
                var from = found[item];
                reasons[item] = 'Inherited from ' + (via[from.role] ? 'imported role ' : 'role ') + from.role +
                    (via[from.role] ? ' (through ' + via[from.role] + ')' : '') +
                    (from.count > 1 ? ' and ' + common.plural(from.count - 1, 'other', 'others') : '');
            }
            return reasons;
        }

        return function (user) {
            var changes = staged[user.name];
            if (!changes) { return user.inherited; }
            var holds = newMap();
            var held = [];
            var role;
            $.each(user.roles, function (i, saved) { holds[saved] = true; });
            for (role in changes) { holds[role] = changes[role]; }
            for (role in holds) {
                if (holds[role]) { held.push(role); }
            }
            held.sort(common.byCodePoint);
            var id = held.join(SEP);
            answers[id] = answers[id] || reasonsFor(held);
            return answers[id];
        };
    }

    // ------------------------------------------------ hide boxes (Roles tab)
    //
    // The users the user filter leaves and the roles the role filter leaves,
    // then: "Hide rows with no ticks" keeps a user with a tick or an unsaved
    // change among those roles, "Hide columns with no ticks" keeps a role held
    // (or staged) for one of those users. The columns read the users before the
    // rows were hidden, so a ticked cell keeps both its row and its column. A tick is a box shown
    // ticked, saved or staged; a shaded, inherited cell is not one.

    function cellTicked(userName, roleName) {
        var cellKey = key(userName, 'roles', roleName);
        return cellKey in state.rolePending || state.explicit[cellKey] === true;
    }

    function visibleRoles() {
        if (!state.roleFilter) { return state.data.roles; }
        return $.grep(state.data.roles, function (role) { return roleFilterMatches(role.name); });
    }

    // For each user, how many roles they hold (saved or staged) in columns that
    // are not drawn because Filter roles removed them. The last-role guard adds
    // these to the ticks it can see. A column the boxes hide has no tick for any
    // user shown, so without a role filter this is empty. One pass over the
    // saved and staged roles, not one per cell.
    function heldOutside(roles) {
        var outside = newMap();
        if (!state.roleFilter) { return outside; }
        var drawn = newMap();
        var name;
        $.each(roles, function (i, role) { drawn[role.name] = true; });
        for (name in state.explicit) {
            var parts = name.split(SEP);
            if (!drawn[parts[2]] && state.rolePending[name] !== false) {
                outside[parts[0]] = (outside[parts[0]] || 0) + 1;
            }
        }
        for (name in state.rolePending) {
            var pendingParts = name.split(SEP);
            if (state.rolePending[name] === true && !drawn[pendingParts[2]] &&
                    state.explicit[name] !== true) {
                outside[pendingParts[0]] = (outside[pendingParts[0]] || 0) + 1;
            }
        }
        return outside;
    }

    function shownGrid(named) {
        var all = visibleRoles();
        var users = named;
        var roles = all;
        if (state.hideEmptyRows) {
            users = $.grep(named, function (user) {
                var i;
                for (i = 0; i < all.length; i += 1) {
                    if (cellTicked(user.name, all[i].name)) { return true; }
                }
                return false;
            });
        }
        if (state.hideEmptyColumns) {
            roles = $.grep(all, function (role) {
                var i;
                for (i = 0; i < named.length; i += 1) {
                    if (cellTicked(named[i].name, role.name)) { return true; }
                }
                return false;
            });
        }
        return { users: users, roles: roles, namedRoles: all.length, outside: heldOutside(roles),
            hidden: { rows: named.length - users.length, columns: all.length - roles.length } };
    }

    // Roles a user holds in columns that are not drawn.
    function outsideOf(userName) {
        return (state.grid && state.grid.outside[userName]) || 0;
    }

    // grid is null on the Settings tab, which has only the read-only and not-reported parts.
    function hiddenNote(grid, unreported, readOnly) {
        var parts = [];
        if (grid && grid.hidden.rows) { parts.push(grid.hidden.rows + ' user(s) with no ticks'); }
        if (grid && grid.hidden.columns) { parts.push(grid.hidden.columns + ' role column(s) with no ticks'); }
        if (readOnly) { parts.push(readOnly + ' read-only user(s)'); }
        if (unreported) { parts.push(unreported + ' user(s) whose last sign-in Splunk does not report'); }
        return parts.length ? 'Hidden: ' + parts.join(', ') + '.' : '';
    }

    function hideStamp() {
        var on = [];
        if (state.hideEmptyRows) { on.push('rows'); }
        if (state.hideEmptyColumns) { on.push('columns'); }
        if (readOnlyHidesAny()) { on.push('readonly'); }
        return on.join(',');
    }

    function renderViewOptions() {
        // Without a box (the Settings tab of an account that cannot edit) the row holds only the
        // note, and renderBody hides it while that is empty.
        var onRoles = state.tabId === 'roles';
        var options = !onRoles ? [] : [
            { cls: 'ea-hide-empty-rows', prop: 'hideEmptyRows', label: 'Hide rows with no ticks',
                title: 'Hides users with no tick in the roles shown. A user with an unsaved change stays.' },
            { cls: 'ea-hide-empty-columns', prop: 'hideEmptyColumns', label: 'Hide columns with no ticks',
                title: 'Hides roles that none of the users shown holds. A role with an unsaved change stays.' }
        ];
        // Without edit rights every row is read-only: the box would only empty the page.
        if (state.data.can_edit) {
            options.push({ cls: 'ea-hide-read-only', prop: 'hideReadOnly', label: 'Hide read-only users',
                title: 'Hides users tagged read-only (they sign in through LDAP, SAML or the like and are ' +
                    'managed there). A user with an unsaved change stays.' });
        }
        var $row = el('div', 'ea-view-options' + (options.length ? '' : ' ea-note-only'));
        $.each(options, function (i, option) {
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

    function renderRoles($wrap, users, roles) {
        // role=grid: a screen reader passes the arrow keys to the page (see common.gridKeys).
        var $table = el('table', 'ea-table').attr({ role: 'grid', 'aria-label': 'Roles of each user' });
        $table.append(common.colGroup(roles.length));
        var $head = el('tr').attr('data-row', '');
        $head.append(el('th', 'ea-corner', 'User').attr({ scope: 'col', 'data-col': '' }));
        $.each(roles, function (i, role) {
            var $th = el('th', 'ea-column').attr({ scope: 'col', 'data-col': role.name });
            $th.append(el('span', 'ea-column-label').append(el('span', 'ea-column-name', role.name)));
            var title = role.name;
            if (role.imported_roles.length) { title += ' inherits from: ' + role.imported_roles.join(', '); }
            $th.append(el('input', 'ea-select-column').attr({
                type: 'checkbox',
                tabindex: '-1',
                'data-col-index': String(i),
                'aria-label': 'Tick or untick ' + role.name + ' for every user shown',
                title: 'Tick or untick ' + role.name + ' for every user shown'
            }));
            $head.append($th.attr('title', title));
        });
        $table.append(el('thead').append($head));

        // Built detached and attached once: a large grid is tens of thousands
        // of cells, and appending them live reflows on every row.
        var $body = el('tbody');
        var shading = shadingModel();
        // Cells are copies of one blank cell, filled in without jQuery: made through it, a grid of
        // hundreds of users and roles takes seconds longer to appear (as in Role management's renderMatrix).
        var blank = el('td', 'ea-cell').append(el('input').attr({ type: 'checkbox', tabindex: '-1' }))[0];
        $.each(users, function (j, user) {
            var $tr = el('tr').attr('data-row', user.name).append(userHeader(user, true));
            var tr = $tr[0];
            $.each(roles, function (i, role) {
                var td = blank.cloneNode(true);
                var box = td.firstChild;
                box.setAttribute('data-user', user.name);
                box.setAttribute('data-item', role.name);
                box.setAttribute('aria-label', user.name + ' / ' + role.name);
                box.checked = roleChecked(user.name, role.name);
                if (key(user.name, 'roles', role.name) in state.rolePending) { td.classList.add('ea-changed'); }
                tr.appendChild(td);
            });
            guardRow($tr, user, shading(user));   // locks the last role, and says why a cell is shaded
            $body.append($tr);
        });
        $table.append($body);
        refreshSelectBoxes($table[0]);
        $wrap.append($table);
        fitColumnHeads($table[0]);
        common.gridReady($table[0], 'roles');
    }

    // ------------------------------------------------- tick boxes in headers
    //
    // The box in a role's column header ticks that role for every user shown;
    // the box in a user's row header ticks every role shown for that user. They
    // work on the drawn table (exactly the rows the filter leaves) and read the
    // boxes' own state. Anything new that reads state.rolePending while drawing
    // must also be brought up to date in lineChanged / refreshSelectBoxes
    // (pattern large-list-filter-debounce: grep every reader first).

    // Cells of a user this account may not edit are never ticked in bulk.
    function cellEligible(input) {
        var user = state.byName[input.getAttribute('data-user')];
        return !!(state.data.can_edit && user && user.editable);
    }

    function settingValue(user, field) {
        var cellKey = key(user.name, field);
        if (cellKey in state.settingRefused) { return state.settingRefused[cellKey]; }
        return cellKey in state.settingPending ? state.settingPending[cellKey].value : user[field];
    }

    // Native trim, not $.trim: jQuery's regex backtracks badly on a long run of spaces, and this
    // runs on whatever was pasted.
    function trimmed(text) {
        return String(text).trim();
    }

    var problemSeq = 0;

    // Fixed words: a note never repeats what was typed.
    var FORMAT_NOTES = {
        tz: 'Not a time zone name. Enter one such as Europe/London, capitals included.',
        email: 'Not an email address. Enter one such as name@example.com.'
    };

    // True when the field still says what Splunk holds, so there is nothing to stage or judge.
    function unchanged(raw, loaded) { return raw === loaded || trimmed(raw) === loaded; }

    // Why the server would refuse this (trimmed) text for its length, or "".
    function lengthProblem(field, text) {
        var limit = fieldLimit(field);
        if (!common.tooLong(text, limit)) { return ''; }
        return 'Too long to save: ' + common.grouped(common.valueLength(text)) +
            ' characters. Splunk stores at most ' + common.grouped(limit) + '.';
    }

    // Why the server would refuse this (trimmed) text as a time zone or email, or "". An empty one
    // clears the setting, and other fields have no format.
    function formatProblem(field, text) {
        var format = state.formats[field];
        if (!format || !text) { return ''; }
        return format.shape.test(text) && (!format.names || format.names[text]) ? '' : FORMAT_NOTES[field];
    }

    // Why the server would refuse this text, or "". Length first, as the server does. A format is
    // judged only for a value the person changed (an empty one clears the setting), and not while it
    // is first being typed: every time zone and email is wrong until it is nearly complete. Once
    // refused (the cell is in state.settingRefused) it is judged at every keystroke.
    function settingProblem(userName, field, raw, typing) {
        var text = trimmed(raw);
        var long = lengthProblem(field, text);
        if (long || unchanged(raw, loadedSetting(userName, field))) { return long; }
        if (typing && !(key(userName, field) in state.settingRefused)) { return ''; }
        return formatProblem(field, text);
    }

    // Stages what a text field or list now holds. A value the server would refuse (one refuses the
    // whole save) is held in state.settingRefused so a redraw keeps what was typed, and any value
    // staged earlier in this cell is dropped because the field no longer shows it.
    function stageSetting(userName, field, raw) {
        var cellKey = key(userName, field);
        var loaded = loadedSetting(userName, field);
        delete state.settingPending[cellKey];
        delete state.settingRefused[cellKey];
        if (settingProblem(userName, field, raw, false)) {
            state.settingRefused[cellKey] = raw;
        } else if (!unchanged(raw, loaded)) {
            state.settingPending[cellKey] = { value: trimmed(raw), previous: loaded };
        }
    }

    // Marks a field that has a problem, or clears the mark: aria-invalid, the cell's ea-too-long
    // class (for either reason) and a note under the field. The note is created once and its text
    // written only when it changes: it is an alert, so writing it at every key would announce it
    // again. Its id comes from a counter, never from a user name.
    function markProblem(input, typing) {
        var $input = $(input);
        var $cell = $input.closest('td');
        var message = settingProblem($input.attr('data-user'), $input.attr('data-field'), $input.val(), typing);
        var $note = $cell.find('.ea-setting-problem');
        $cell.toggleClass('ea-too-long', !!message);
        if (!message) {
            $input.removeAttr('aria-invalid aria-describedby');
            $note.remove();
            return;
        }
        if (!$note.length) {
            problemSeq += 1;
            $note = el('div', 'ea-setting-problem').attr({ role: 'alert', id: 'ea-setting-problem-' + problemSeq });
            $cell.append($note);
        }
        if ($note.text() !== message) { $note.text(message); }
        $input.attr({ 'aria-invalid': 'true', 'aria-describedby': $note.attr('id') });
    }

    // Whether the page can work out the app these roles give. Not when one of them is not in the role
    // list, nor when the endpoint sent the roles without values (the previous version, still running).
    // Only the user's own roles count: defaultApp is not inherited, so an unlisted role they import
    // changes nothing.
    function rolesAppKnown(roleNames) {
        if (!state.data.limits) { return false; }
        // rolesByName is a prototype-free map, so a lookup cannot hit an inherited name.
        return !$.grep(roleNames || [], function (role) { return !state.rolesByName[role]; }).length;
    }

    // The app the user's saved roles give, or null when it cannot be worked out. Splunk's own report
    // is that app only for a user without an app of their own: for one with their own it reports that
    // own app, so the roles are worked out here, as the access panel does.
    function appFromRoles(user) {
        if (!user.defaultApp) { return user.defaultAppEffective; }
        if (!rolesAppKnown(user.roles)) { return null; }
        return common.effectiveAccess(user.roles, state.rolesByName, '').default_app.value;
    }

    // What the first choice of Default app returns the user to. Where the roles cannot be worked out,
    // or Splunk reported no app, it says so: naming the report would name the user's own app.
    function roleDefaultApp(user) {
        return appFromRoles(user) || 'not known';
    }

    function appSelect(user, canEdit) {
        var current = settingValue(user, 'defaultApp');
        var inherited = '(role default: ' + roleDefaultApp(user) + ')';
        var $select = el('select', 'ea-setting-input').attr({
            'data-user': user.name, 'data-field': 'defaultApp', 'data-label': 'Default app',
            'aria-label': user.name + ' / Default app'
        });
        $select.append(el('option', null, inherited).attr('value', ''));
        var seen = newMap();
        var names = state.data.apps.slice();
        // An app the list does not hold (hidden from this account) still has to show.
        if (current && $.inArray(current, names) === -1) { names.push(current); }
        $.each(names, function (i, name) {
            if (seen[name]) { return; }
            seen[name] = true;
            $select.append(el('option', null, name).attr('value', name));
        });
        return $select.val(current).prop('disabled', !canEdit);
    }

    function textInput(user, field, label, canEdit, placeholder) {
        var $input = el('input', 'ea-setting-input').attr({
            type: 'text', spellcheck: 'false',
            'data-user': user.name, 'data-field': field, 'data-label': label,
            'aria-label': user.name + ' / ' + label
        }).val(settingValue(user, field)).prop('disabled', !canEdit);
        if (placeholder) { $input.attr('placeholder', placeholder); }
        return $input;
    }

    // What stands where a setting Splunk does not report would be. The capability is named only
    // where the account could otherwise change this user: elsewhere it would not help.
    function withheldText(label, canEdit) {
        return el('span', 'ea-none', NOT_REPORTED).attr('title',
            'Splunk does not report this user\'s ' + label.toLowerCase() + ' to your account.' +
            (canEdit ? ' It cannot be changed here: that needs the admin_all_objects capability too.' : ''));
    }

    // The x beside a staged setting: discards that one change. Names go in with attr() only.
    // Rendered disabled while a save runs.
    function discardButton(user, field) {
        return el('button', 'ea-discard-one', '\u00d7').prop('disabled', state.busy).attr({
            type: 'button',
            'data-user': user,
            'data-field': field.name,
            'aria-label': 'Discard the unsaved change to ' + field.label + ' for ' + user,
            title: 'Discard this change'
        });
    }

    function actionBox(user, action, label, canEdit) {
        var $label = el('label', 'ea-action-label');
        $label.append(el('input', 'ea-action').attr({
            type: 'checkbox', 'data-user': user.name, 'data-action': action
        }).prop('checked', key(user.name, action) in state.actionPending).prop('disabled', !canEdit));
        return $label.append(el('span', null, label));
    }

    // The tick box beside a user. One the account may not change has a disabled box, with the reason
    // on the box and on its cell (some browsers show no hover text on a disabled control).
    function selectCell(user) {
        var $td = el('td', 'ea-select-cell');
        var $box = el('input', 'ea-select-user').attr({
            type: 'checkbox', 'data-user': user.name, 'aria-label': 'Select user ' + user.name
        });
        if (tickable(user)) {
            $box.prop('checked', !!state.selected[user.name]);
        } else {
            $box.prop('disabled', true);
            $box.attr('title', user.reason || '');
            $td.attr('title', user.reason || '');
        }
        return $td.append($box);
    }

    function renderSettings($wrap, users) {
        var $table = el('table', 'ea-table ea-settings');
        var $head = el('tr');
        var selecting = !!state.data.can_edit;
        var stats = selectionStats(users);
        state.drawn = users;
        if (selecting) {
            var $all = el('input', 'ea-select-all').attr('type', 'checkbox');
            setSelectAllBox($all, stats);
            $table.addClass('ea-has-select');
            $head.append(el('th', 'ea-corner ea-select-head').append($all));
        }
        $head.append(el('th', 'ea-corner' + (selecting ? ' ea-name-head' : ''), 'User'));
        $.each(state.data.fields, function (i, field) {
            var $th = el('th', 'ea-setting');
            $th.append(el('div', null, field.label));
            $th.append(el('div', 'ea-attr', field.name));
            $head.append($th);
        });
        $head.append(el('th', 'ea-setting').append(el('div', null, 'Last sign-in'))
            .append(el('div', 'ea-attr', 'last_successful_login')));
        $head.append(el('th', 'ea-setting', 'Locked out'));
        $head.append(el('th', 'ea-setting', 'Next sign-in'));
        $table.append(el('thead').append($head));

        var $body = el('tbody');
        $.each(users, function (j, user) {
            var canEdit = state.data.can_edit && user.editable;
            var $tr = el('tr');
            if (selecting) { $tr.append(selectCell(user)); }
            $tr.append(userHeader(user, false));
            $.each(state.data.fields, function (i, field) {
                var $td = el('td', 'ea-cell ea-setting-cell');
                if (settingWithheld(user.name, field.name)) {
                    $tr.append($td.append(withheldText(field.label, canEdit)));
                    return;
                }
                var $row = el('div', 'ea-setting-row');
                if (field.name === 'defaultApp') {
                    $row.append(appSelect(user, canEdit));
                } else {
                    $row.append(textInput(user, field.name, field.label, canEdit,
                        field.name === 'tz' ? 'e.g. Europe/London' : null));
                }
                var cellKey = key(user.name, field.name);
                if (cellKey in state.settingPending) { $td.addClass('ea-changed'); }
                if (cellKey in state.settingPending || cellKey in state.settingRefused) {
                    $row.append(discardButton(user.name, field));
                }
                $td.append($row);
                if (copySource(user.name, field.name) !== null) {
                    var $copy = copyButton(user.name, field.name);
                    updateCopyButton($copy, stats);
                    $td.append($copy);
                }
                // A redraw keeps a refused value, so it keeps the mark and the note too.
                if (cellKey in state.settingRefused) { markProblem($row.find('.ea-setting-input'), false); }
                $tr.append($td);
            });
            $tr.append(lastLoginCell(user));
            var $locked = el('td', 'ea-cell ea-setting-cell');
            // Splunk can only be told to unlock: locking an account does nothing.
            if (user.locked_out) {
                $locked.append(el('div', 'ea-locked', 'Locked out'));
                $locked.append(actionBox(user, 'unlock', 'Unlock', canEdit));
                if (key(user.name, 'unlock') in state.actionPending) { $locked.addClass('ea-changed'); }
            } else {
                $locked.append(el('span', 'ea-none', 'No'));
            }
            $tr.append($locked);
            var $force = el('td', 'ea-cell ea-setting-cell');
            $force.append(actionBox(user, 'force_password_change', 'Require a new password', canEdit));
            if (key(user.name, 'force_password_change') in state.actionPending) {
                $force.addClass('ea-changed');
            }
            $tr.append($force);
            $body.append($tr);
        });
        $wrap.append($table.append($body));
        $wrap.attr('data-selected', String(stats.ticked));
    }

    // Why the grid is empty, in the words of the filters that are on.
    function noUsersText(inactive) {
        if (!inactive.on) { return 'No users match ' + quoted(state.filter) + '.'; }
        if (!state.filter) { return 'No user has gone ' + daysPhrase(inactive.days) + ' without signing in.'; }
        return 'No users match ' + quoted(state.filter) + ' and have gone ' + daysPhrase(inactive.days) +
            ' without signing in.';
    }

    // The empty state when the read-only box leaves nobody of the users the filters match.
    function allReadOnlyText(inactive) {
        return (state.filter || inactive.on ? 'Every user that matches is read-only.' : 'Every user is read-only.') +
            ' Untick "Hide read-only users" to see them.';
    }

    // Redraws the grid only. Stamps the filter it was drawn with so a test
    // (or anything watching) can tell the debounced redraw has happened.
    function renderBody() {
        var $wrap = $root.find('.ea-table-wrap').empty();
        copyCell.recheck();
        var inactive = inactiveFilter();
        $wrap.attr({ 'data-filter': state.filter, 'data-role-filter': state.roleFilter,
            'data-inactive': inactive.on ? String(inactive.days) : '', 'data-selected': '0' });
        state.grid = null;
        state.drawn = [];
        common.clearReason();
        var unreported = unreportedLeftOut(inactive);
        var readOnly = hiddenReadOnly();
        var note = hiddenNote(null, unreported, readOnly);
        $root.find('.ea-hidden-note').text(note);
        $root.find('.ea-note-only').toggleClass('ea-note-empty', !note);
        if (!state.data.users.length) {
            updateExportButton();
            $wrap.append(el('p', 'ea-empty', 'No users are visible to your account.'));
            return;
        }
        var users = visibleUsers();
        if (!users.length) {
            $wrap.append(el('p', 'ea-empty', readOnly ? allReadOnlyText(inactive) : noUsersText(inactive)));
            $wrap.attr('data-hide', hideStamp());
            updateExportButton();
            return;
        }
        if (state.tabId === 'roles') {
            var grid = shownGrid(users);
            state.grid = grid;
            $wrap.attr('data-hide', hideStamp());
            $root.find('.ea-hidden-note').text(hiddenNote(grid, unreported, readOnly));
            if (!grid.namedRoles && state.roleFilter) {
                $wrap.append(el('p', 'ea-empty', exactRoleFilter() !== null ?
                    'No role is called ' + quoted(state.roleFilter.slice(1, -1)) + '.' :
                    'No roles match ' + quoted(state.roleFilter) + '.'));
            } else if (!grid.roles.length) {
                // No role column left means no user has a tick either: name both boxes.
                var columnBoxes = ['Hide columns with no ticks'];
                if (state.hideEmptyRows) { columnBoxes.push('Hide rows with no ticks'); }
                if (readOnly) { columnBoxes.push('Hide read-only users'); }
                $wrap.append(el('p', 'ea-empty', 'No role column shown has a tick. Untick ' +
                    common.orList($.map(columnBoxes, quoted)) + ' to see them.'));
            } else if (!grid.users.length) {
                $wrap.append(el('p', 'ea-empty', 'No user shown has a tick. Untick ' +
                    common.orList($.map(readOnly ? ['Hide rows with no ticks', 'Hide read-only users']
                        : ['Hide rows with no ticks'], quoted)) + ' to see them.'));
            } else {
                renderRoles($wrap, grid.users, grid.roles);
            }
        } else {
            $wrap.attr('data-hide', hideStamp());
            renderSettings($wrap, users);
        }
        // After the grid: the export follows the grid just drawn.
        updateExportButton();
    }

    // ---------------------------------------------------------------- CSV export
    //
    // Built here from the saved model (state.data), never from the pending
    // maps: the file is a record of what Splunk holds. Rows follow the user
    // filter. Nothing goes to the server.

    // The Roles grid as last drawn: the file follows what the person sees, hide
    // boxes included. Cell ticks do not redraw, so this is never newer than the screen.
    function drawnGrid() {
        return state.grid || shownGrid(visibleUsers());
    }

    function exportUsers() {
        return state.tabId === 'roles' ? drawnGrid().users : visibleUsers();
    }

    function exportIsEmpty() {
        if (!state.data.users.length || !visibleUsers().length) { return true; }
        return state.tabId === 'roles' && (!drawnGrid().users.length || !drawnGrid().roles.length);
    }

    function isFiltered() {
        if (state.filter || inactiveFilter().on) { return true; }
        if (state.tabId === 'roles' && state.roleFilter) { return true; }
        if (hiddenReadOnly()) { return true; }
        var hidden = state.tabId === 'roles' ? drawnGrid().hidden : null;
        return !!(hidden && (hidden.rows || hidden.columns));
    }

    // Called from renderBody, which the filter's input handler calls, so the
    // label follows the text as it is typed.
    function updateExportButton() {
        $root.find('.ea-export').text(isFiltered() ? 'Export filtered CSV' : 'Export CSV')
            .prop('disabled', state.busy || exportIsEmpty());
    }

    function roleRows(users, roles) {
        var rows = [['user'].concat($.map(roles, function (role) { return role.name; }))];
        $.each(users, function (i, user) {
            var row = [user.name];
            $.each(roles, function (j, role) {
                if ($.inArray(role.name, user.roles) !== -1) {
                    row.push('X');
                } else if (state.exportInheritance && user.inherited[role.name]) {
                    row.push('I');
                } else {
                    row.push('');
                }
            });
            rows.push(row);
        });
        return rows;
    }

    // The settings table, less its two actions: neither is state Splunk
    // reports (a new password cannot be read back), and "locked out" is.
    function settingRows(users) {
        var head = ['user'];
        $.each(state.data.fields, function (i, field) {
            head.push(field.name);
            if (state.exportInheritance && field.name === 'defaultApp') {
                head.push('defaultApp (from roles)');
            }
        });
        head.push('last_successful_login', 'locked_out');
        var rows = [head];
        $.each(users, function (i, user) {
            var row = [user.name];
            $.each(state.data.fields, function (j, field) {
                row.push(settingWithheld(user.name, field.name) ? NOT_REPORTED : user[field.name]);
                if (state.exportInheritance && field.name === 'defaultApp') {
                    // Left blank when unknown: Splunk's report would repeat the user's own app.
                    row.push(appFromRoles(user));
                }
            });
            row.push(lastLoginCsv(user), user.locked_out ? 'Yes' : 'No');
            rows.push(row);
        });
        return rows;
    }

    function exportFileName() {
        var now = new Date();
        return ['easyadmin-users', state.tabId,
            now.getFullYear() + '-' + pad(now.getMonth() + 1) + '-' + pad(now.getDate())].join('-') + '.csv';
    }

    // Unsaved changes that fall inside the file, which therefore does not show them.
    function leftOutCount(users, roles) {
        var shown = newMap();
        var shownRoles = newMap();
        var count = 0;
        var name;
        $.each(users, function (i, user) { shown[user.name] = true; });
        $.each(roles || [], function (i, role) { shownRoles[role.name] = true; });
        var maps = state.tabId === 'roles' ? [state.rolePending] : [state.settingPending, state.actionPending];
        $.each(maps, function (i, map) {
            for (name in map) {
                var parts = name.split(SEP);
                // On the Roles tab a role column the boxes hid is not in the file either.
                if (shown[parts[0]] && (!roles || shownRoles[parts[2]])) { count += 1; }
            }
        });
        return count;
    }

    // The file's I marks are what is saved; the page's shading follows the unsaved ticks. How many cells
    // of the file that makes differ, apart from the ticks themselves, which leftOutCount counts.
    function shadingLeftOutCount(users, roles) {
        if (!state.exportInheritance) { return 0; }
        var shading = shadingModel();
        var count = 0;
        $.each(users, function (i, user) {
            var now = shading(user);
            $.each(roles, function (j, role) {
                var cellKey = key(user.name, 'roles', role.name);
                if (cellKey in state.rolePending) { return; }
                if (!now[role.name] !== !user.inherited[role.name]) { count += 1; }
            });
        });
        return count;
    }

    function exportCsv() {
        if (exportIsEmpty()) { return; }
        var onRoles = state.tabId === 'roles';
        var grid = onRoles ? drawnGrid() : null;
        var users = exportUsers();
        var rows = onRoles ? roleRows(users, grid.roles) : settingRows(users);
        var fileName = exportFileName();
        var blob = new Blob([csvText(rows)], { type: 'text/csv;charset=utf-8' });
        var url = URL.createObjectURL(blob);
        var link = document.createElement('a');
        link.href = url;
        link.download = fileName;
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
        setTimeout(function () { URL.revokeObjectURL(url); }, 1000);

        var lines = ['Exported ' + fileName + ': ' + (rows.length - 1) + ' user(s), ' +
            (rows[0].length - 1) + ' column(s).'];
        if (state.filter) {
            lines.push('Only the users matching ' + quoted(state.filter) + ' were exported.');
        }
        var inactive = inactiveFilter();
        if (inactive.on) {
            lines.push('Only users who have gone ' + daysPhrase(inactive.days) +
                ' without signing in were exported.');
            if (unreportedLeftOut(inactive)) {
                lines.push(unreportedLeftOut(inactive) +
                    ' user(s) whose last sign-in Splunk does not report were left out.');
            }
        }
        if (grid && state.roleFilter) {
            lines.push(exactRoleFilter() !== null ?
                'Only the role column ' + state.roleFilter + ' was exported.' :
                'Only the role columns matching ' + quoted(state.roleFilter) + ' were exported.');
        }
        if (grid && grid.hidden.rows) {
            lines.push(grid.hidden.rows + ' user(s) with no ticks were left out.');
        }
        if (grid && grid.hidden.columns) {
            lines.push(grid.hidden.columns + ' role column(s) with no ticks were left out.');
        }
        if (hiddenReadOnly()) {
            lines.push(hiddenReadOnly() + ' read-only user(s) were left out.');
        }
        var left = leftOutCount(users, grid ? grid.roles : null);
        if (left) {
            lines.push(left + ' unsaved change(s) were left out: the file holds what Splunk has saved.');
        }
        var shadedOtherwise = grid ? shadingLeftOutCount(users, grid.roles) : 0;
        if (shadedOtherwise) {
            lines.push(shadedOtherwise + ' cell(s) were shaded differently on the page because of unsaved ' +
                'changes: the file\'s I cells are what Splunk has saved.');
        }
        state.message = { kind: 'info', lines: lines };
        render();
    }

    // ------------------------------------------------ effective access panel
    //
    // Click a user's name: a read-only side panel with what the user ends up with through all
    // their roles (indexes, capabilities, search filter, limits, default app), each value with the
    // role it comes from. It is computed in the page, from the roles' own values the endpoint
    // sends (common.effectiveAccess, held to its Python twin by a unit test), so it follows the
    // role ticks and the Default app that are staged and not yet saved. Only the panel is redrawn on a tick, and only
    // one user's roles are merged. Same shape as App management's panel: non-modal, Close and
    // Escape, focus to the title and back.

    var ACCESS_HINT = 'Click a user\'s name to see what they can search and do through all their ' +
        'roles, including unsaved role and default app changes.';

    // The roles the user holds with the staged ticks applied: the rule of roleChecked, over every
    // role (also the columns Filter roles hides).
    function heldRoles(user) {
        var held = newMap();
        var name;
        var names = [];
        $.each(user.roles, function (i, role) { held[role] = true; });
        for (name in state.rolePending) {
            var parts = name.split(SEP);
            if (parts[0] === user.name) { held[parts[2]] = state.rolePending[name]; }
        }
        for (name in held) {
            if (held[name]) { names.push(name); }
        }
        return names.sort();
    }

    // The Default app the user would have after Save: the one staged on the Settings tab, else
    // the saved one. A value held back at its field is not staged, so it never reaches here.
    function heldDefaultApp(user) {
        var cellKey = key(user.name, 'defaultApp');
        return cellKey in state.settingPending ? state.settingPending[cellKey].value : user.defaultApp;
    }

    // A space between two parts of a line, as a text node: jQuery parses a string given to
    // append() as markup, so the page never passes it one (the page-script harness refuses it).
    function gap() {
        return document.createTextNode(' ');
    }

    // A label that names a role as a source quotes it, so "user" reads as a name. A list's own
    // entries (role, index, capability) stay bare.
    function sourceText(sources) {
        return 'from ' + $.map(sources, function (s) {
            return s.via ? quoted(s.role) + ' (through ' + quoted(s.via) + ')' : quoted(s.role);
        }).join(', ');
    }

    function oneSource(role, via) {
        return sourceText([{ role: role, via: via }]);
    }

    // Rows for a list, marked against the saved state when the staged ticks change the roles:
    // {item, status: 'same' | 'added' | 'removed'}.
    function diffRows(now, saved, keyOf, sorted, changed) {
        var rows = [];
        var nowKeys = newMap();
        var savedKeys = newMap();
        $.each(saved, function (i, item) { savedKeys[keyOf(item)] = true; });
        $.each(now, function (i, item) {
            nowKeys[keyOf(item)] = true;
            rows.push({ item: item, status: changed && !savedKeys[keyOf(item)] ? 'added' : 'same' });
        });
        if (changed) {
            $.each(saved, function (i, item) {
                if (!nowKeys[keyOf(item)]) { rows.push({ item: item, status: 'removed' }); }
            });
        }
        if (sorted) {
            rows.sort(function (a, b) {
                var x = keyOf(a.item);
                var y = keyOf(b.item);
                return x < y ? -1 : (x > y ? 1 : 0);
            });
        }
        return rows;
    }

    function byNameKey(item) { return item.name; }

    // The limit as one line: the combined value and where it comes from.
    function limitText(limit) {
        if (limit.no_limit) { return 'No limit (0 on ' + quoted(limit.source.role) + ')'; }
        if (limit.value === null) { return 'Unset'; }
        return limit.value + ', ' + oneSource(limit.source.role, limit.source.via);
    }

    // held is the roles access was merged from; only a changed state needs it.
    function defaultAppInfo(user, access, changed, held) {
        // Splunk reports no app where this account may not see it. The user may then have an app of
        // their own, which would win over any role, so only one staged here can be named.
        var reported = !!user.defaultAppEffective;
        if (changed) {
            var known = access.default_app.kind === 'user' || (reported && rolesAppKnown(held));
            return known ? access.default_app : { kind: 'unknown' };
        }
        // What Splunk reports for the roles as saved, not the page's own reading of them.
        if (user.defaultApp) { return { kind: 'user', value: user.defaultApp, source: null }; }
        if (!reported) { return { kind: 'unknown' }; }
        if (user.defaultAppSource && user.defaultAppSource !== 'system') {
            return { kind: 'role', value: user.defaultAppEffective, source: user.defaultAppSource };
        }
        return { kind: 'system', value: user.defaultAppEffective, source: null };
    }

    function defaultAppText(info) {
        if (info.kind === 'user') { return info.value + ', set on the user (overrides the roles)'; }
        if (info.kind === 'role') { return info.value + ', from ' + quoted(info.source); }
        if (info.kind === 'unknown') { return 'Not known: your account cannot see all that decides it'; }
        return 'Splunk\'s default (' + info.value + ')';
    }

    function accessItem(row, parts) {
        var $li = el('li', 'ea-access-item');
        $.each(parts, function (i, part) {
            $li.append(part);
        });
        if (row.status === 'added') {
            $li.append(gap()).append(el('span', 'ea-unsaved', '(unsaved)'));
        } else if (row.status === 'removed') {
            $li.addClass('ea-blocked').append(gap())
                .append(el('span', 'ea-unsaved', '(removed by an unsaved change)'));
        }
        return $li;
    }

    function accessList(rows, emptyText, describe) {
        if (!rows.length) { return el('p', 'ea-access-empty', emptyText); }
        var $ul = el('ul', 'ea-access-list');
        $.each(rows, function (i, row) { $ul.append(accessItem(row, describe(row.item))); });
        return $ul;
    }

    function sourced(name, sources) {
        return [el('span', 'ea-access-name', name), gap(), el('span', 'ea-source', sourceText(sources))];
    }

    function accessSection($panel, title, note) {
        $panel.append(el('h3', null, title));
        if (note) { $panel.append(el('p', 'ea-source', note)); }
    }

    function renderIndexes($panel, title, note, rows, blockedBy, emptyText) {
        accessSection($panel, title, note);
        $panel.append(accessList(rows, emptyText, function (entry) {
            var parts = sourced(entry.name, entry.sources);
            if (blockedBy[entry.name]) {
                parts.push(gap());
                parts.push(el('span', 'ea-blocked-note', 'not searchable: disallowed by ' +
                    quotedList(blockedBy[entry.name])));
            }
            return parts;
        }));
    }

    // The note's role sentence: which roles the staged ticks add and remove.
    function roleChangeSentence(user, held) {
        var savedSet = newMap();
        var heldSet = newMap();
        var added = [];
        var removed = [];
        var parts = [];
        $.each(user.roles, function (i, role) { savedSet[role] = true; });
        $.each(held, function (i, role) {
            heldSet[role] = true;
            if (!savedSet[role]) { added.push(role); }
        });
        $.each(user.roles.slice().sort(), function (i, role) {
            if (!heldSet[role]) { removed.push(role); }
        });
        // Each role is quoted on its own so a role named after an ordinary word ("user") reads as a name.
        if (added.length) { parts.push('adds ' + quotedList(added)); }
        if (removed.length) { parts.push('removes ' + quotedList(removed)); }
        return 'Includes unsaved role changes: ' + parts.join('; ') + '.';
    }

    function buildPanel() {
        var $old = $root.find('.ea-panel');
        var scroll = $old.length ? $old[0].scrollTop : 0;
        $old.remove();
        var user = state.panelUser && state.data ? state.byName[state.panelUser] : null;
        $root.toggleClass('ea-panel-open', !!user);
        if (!user) { return; }

        var held = heldRoles(user);
        var changed = held.join(SEP) !== user.roles.slice().sort().join(SEP);
        // changed is about the roles only: the role sections do not depend on the default app, so
        // an app-only change marks nothing in them.
        var app = heldDefaultApp(user);
        var appChanged = (app || '') !== (user.defaultApp || '');
        var now = common.effectiveAccess(held, state.rolesByName, app);
        var saved = changed ? common.effectiveAccess(user.roles, state.rolesByName, user.defaultApp) : now;

        var $panel = el('aside', 'ea-panel').attr({ role: 'dialog', 'aria-labelledby': 'ea-panel-title' });
        $panel.append(el('button', 'btn btn-link ea-panel-close', 'Close').attr('type', 'button')
            .on('click', closePanel));
        $panel.append(el('h2', 'ea-panel-title', 'Effective access of ' + user.name)
            .attr({ tabindex: '-1', id: 'ea-panel-title' }));
        $panel.append(el('p', 'ea-source', 'Read-only. What ' + user.name + ' gets through all of ' +
            'their roles, with the role each value comes from.'));
        if (!state.data.limits) {
            // The endpoint answered without the roles' access values: splunkd is still running
            // the previous version of the app's handler (a persistent handler outlives an
            // upgrade). Merging nothing would show "No capabilities", which is false, so say why.
            $panel.append(el('p', 'ea-message ea-error ea-panel-warning',
                'Splunk is still running the previous version of this app\'s endpoint, so ' +
                user.name + '\'s effective access cannot be shown. Restart Splunk (needed once ' +
                'after the app is upgraded), then click Reload.').attr('role', 'alert'));
            $root.append($panel);
            return;
        }
        if (now.unknown_roles.length) {
            $panel.append(el('p', 'ea-message ea-info ea-panel-warning',
                'Some of this user\'s roles are not visible to your account, so this view may be ' +
                'incomplete.').attr('role', 'status'));
        }
        if (changed || appChanged) {
            var sentences = [];
            if (changed) { sentences.push(roleChangeSentence(user, held)); }
            if (appChanged) {
                // The app is quoted so a name that is an ordinary word ("search") reads as a name.
                sentences.push('Includes an unsaved default app change: ' + (app ?
                    'sets it to ' + quoted(app) + '.' : 'clears the user\'s own, so their roles decide.'));
            }
            $panel.append(el('p', 'ea-unsaved-note', sentences.join(' ')));
        }

        // Roles: held first, then reached through imports; a role the account cannot see is named.
        accessSection($panel, 'Roles');
        var roleRows = diffRows(now.roles, saved.roles, byNameKey, false, changed);
        $.each(now.unknown_roles, function (i, role) {
            roleRows.push({ item: { name: role, via: null, unknown: true }, status: 'same' });
        });
        $panel.append(accessList(roleRows, 'No roles.', function (role) {
            if (role.unknown) {
                return [el('span', 'ea-access-name', role.name), gap(),
                    el('span', 'ea-source', '(not visible to your account: its access is not included)')];
            }
            return [el('span', 'ea-access-name', role.name), gap(),
                el('span', 'ea-source', role.via ? 'through ' + quoted(role.via) : 'held directly')];
        }));

        var blockedNow = newMap();
        $.each(now.blocked, function (i, b) { blockedNow[b.name] = b.by; });
        renderIndexes($panel, 'Searchable indexes',
            'Entries are shown as written on the roles. * does not cover indexes that start with ' +
            'an underscore; _* does.',
            diffRows(now.indexes_allowed, saved.indexes_allowed, byNameKey, true, changed),
            blockedNow, 'No indexes are searchable.');
        renderIndexes($panel, 'Default indexes', 'Searched when a search names no index.',
            diffRows(now.indexes_default, saved.indexes_default, byNameKey, true, changed),
            blockedNow, 'No default indexes.');
        accessSection($panel, 'Not searchable', 'Indexes the user\'s roles disallow, whatever ' +
            'another role allows.');
        $panel.append(accessList(
            diffRows(now.indexes_disallowed, saved.indexes_disallowed, byNameKey, true, changed),
            'No role disallows an index.', function (entry) { return sourced(entry.name, entry.sources); }));

        accessSection($panel, 'Capabilities (' + now.capabilities.length + ')');
        $panel.append(accessList(
            diffRows(now.capabilities, saved.capabilities, byNameKey, true, changed),
            'No capabilities.', function (entry) { return sourced(entry.name, entry.sources); }));

        accessSection($panel, 'Search filter');
        if (now.filters.length) {
            $panel.append(el('p', 'ea-source', 'Events matching any of these filters (Splunk ' +
                'combines them with OR). A role with no filter does not lift them.'));
        }
        $panel.append(accessList(
            diffRows(now.filters, saved.filters, function (f) {
                return f.filter + SEP + f.source.role;
            }, false, changed),
            'No search filter: the user\'s searches are not restricted by one.', function (entry) {
                return [el('code', 'ea-filter-text', entry.filter), gap(),
                    el('span', 'ea-source', oneSource(entry.source.role, entry.source.via))];
            }));

        accessSection($panel, 'Limits', 'Where roles disagree, Splunk applies the highest value; ' +
            '0 means no limit. Unset (-1) is ignored.');
        var $limits = el('ul', 'ea-access-list');
        $.each(state.data.limits || [], function (i, limit) {
            if (!limit.combined) { return; }
            var text = limitText(now.limits[limit.name]);
            var $li = el('li', 'ea-access-item')
                .append(el('span', 'ea-access-name', limit.label))
                .append(gap()).append(el('span', 'ea-attr', limit.name))
                .append(el('div', null, text));
            if (changed && text !== limitText(saved.limits[limit.name])) {
                $li.append(el('span', 'ea-unsaved', '(unsaved; was ' +
                    limitText(saved.limits[limit.name]) + ')'));
            }
            $limits.append($li);
        });
        $panel.append($limits);
        var perRole = $.grep(state.data.limits || [], function (limit) { return !limit.combined; });
        if (perRole.length) {
            $panel.append(el('h4', null, 'Per role'));
            $panel.append(el('p', 'ea-source', 'How Splunk combines these across roles has not been ' +
                'checked, so each role\'s value is shown.'));
            $.each(perRole, function (i, limit) {
                var $li = el('div', 'ea-access-item')
                    .append(el('span', 'ea-access-name', limit.label))
                    .append(gap()).append(el('span', 'ea-attr', limit.name));
                var rows = diffRows(now.per_role[limit.name], saved.per_role[limit.name],
                    function (v) { return v.role + SEP + v.value; }, false, changed);
                $panel.append($li).append(accessList(rows, 'No role sets it.', function (v) {
                    return [el('span', 'ea-access-name', String(v.value)), gap(),
                        el('span', 'ea-source', oneSource(v.role, v.via))];
                }));
            });
        }

        accessSection($panel, 'Default app');
        var info = defaultAppInfo(user, now, changed || appChanged, held);
        var $app = el('p', 'ea-access-item', defaultAppText(info));
        if ((changed || appChanged) &&
                defaultAppText(info) !== defaultAppText(defaultAppInfo(user, saved, false))) {
            $app.append(gap()).append(el('span', 'ea-unsaved', '(unsaved; was ' +
                defaultAppText(defaultAppInfo(user, saved, false)) + ')'));
        }
        $panel.append($app);

        $root.append($panel);
        $panel[0].scrollTop = scroll;
    }

    function openPanel(userName) {
        state.panelUser = userName;
        buildPanel();
        $root.find('#ea-panel-title').trigger('focus');
    }

    function closePanel() {
        var userName = state.panelUser;
        state.panelUser = null;
        buildPanel();
        // The name may no longer be drawn (a filter hides the row): the filter field is next best.
        var $name = $root.find('.ea-user-open').filter(function () {
            return this.getAttribute('data-user') === userName;
        });
        ($name.length ? $name : $root.find('.ea-filter')).first().trigger('focus');
    }

    // Redraws the panel after a role tick, when it is the open user's (or a column box ticked
    // several users).
    function refreshPanel(userName) {
        if (state.panelUser && (!userName || userName === state.panelUser)) { buildPanel(); }
    }

    $root.on('click', '.ea-user-open', function () {
        openPanel(this.getAttribute('data-user'));
    });

    $(document).on('keydown.easyadmin-users', function (event) {
        if (event.key === 'Escape' && state.panelUser) { closePanel(); }
    });

    // The wording behind "How this page works": everything the key above the grid does not show.
    function legend() {
        if (state.tabId === 'roles') {
            return ACCESS_HINT + ' A tick means the user holds the role directly. A shaded cell is ' +
                'effective through another of the user\'s roles. Hover the cell for the reason, which names ' +
                'the role that imports it; the line ' +
                'above the grid shows the reason when you click or tap in the cell beside its box' +
                (state.data.can_edit ? ' or move to the box with the arrow keys (not in a read-only ' +
                    'user\'s row)' : '') + '. ' +
                'Shading follows unsaved changes: it shows what the user will have after Save. ' +
                'An outlined cell is an unsaved change; click it again to undo it. The box in a column or row header ticks ' +
                'or unticks every cell shown in it, but a user always keeps at least one role. ' +
                'Filter roles shows only the role columns whose name contains the text (put a name in ' +
                'double quotes to show only that role); an unsaved ' +
                'change on a role it hides is kept and still counted in Save. ' +
                'The boxes above the grid hide users or roles with no ticks; a user or role with ' +
                'an unsaved change stays. Hide read-only users hides the users tagged read-only, on both tabs; ' +
                'a user with an unsaved change stays. In the grid, the arrow keys move between boxes, Home and ' +
                'End go to the ends of a row, Ctrl+Home and Ctrl+End to the first and last box, ' +
                'Space ticks, and Tab moves on past the grid. ' +
                (state.data.can_edit ? 'The last role of a user you can change is dimmed: the arrow keys ' +
                    'still reach it, and the line above the grid says why it cannot be unticked. ' : '') +
                'Not signed in for N days shows only users who have gone that long without signing in, ' +
                'users who never have included (leave it blank to show everyone); it works on both tabs. ' +
                'A user Splunk does not report as a native Splunk user is read-only and tagged with how it signs in (such as SAML); hover the tag for why.';
        }
        return ACCESS_HINT + ' Not signed in for N days shows only users who have gone that long without ' +
            'signing in, users who never have included; leave it blank to show everyone. ' +
            'Hide read-only users hides the users tagged read-only, on both tabs; ' +
            'a user with an unsaved change stays. ' +
            'Tick the box beside a user to select them (the box in the header selects every user shown ' +
            'that you can change). A staged value then shows Copy to N selected, and so does a saved one ' +
            'while its field has focus: it stages the same value for each selected user shown, and each is an ordinary unsaved change you can review or discard. ' +
            'Each field is the value set on the user itself. An empty default app means the ' +
            'user takes the default of their roles. A time zone or default app that reads not reported ' +
            'is one Splunk does not tell your account: it is not the same as empty, and cannot be changed ' +
            'here. An outlined cell is an unsaved change. ' +
            'The \u00d7 beside it discards that change; untick Unlock or Require a new password to undo that. ' +
            'An unknown time zone name, a badly formed email address or a value too long for Splunk ' +
            'to store is marked, with the reason, and not saved. ' +
            'Last sign-in is the date Splunk last saw the user sign in successfully, in your time zone ' +
            '(hover for the time); it is read-only and "never" means no successful sign-in. ' +
            'Splunk does not report whether a new password has been required, so that box ' +
            'stays empty after a save.';
    }

    // The key above the grid: a sample of each look a cell can have on this tab, labelled in
    // words. Only the looks that can occur: no unsaved change without edit rights or when every
    // listed user is read-only, and no read-only sample when every listed user is editable.
    function keyItems() {
        var items = [];
        var roles = state.tabId === 'roles';
        var readOnly = $.grep(state.data.users, function (user) { return !user.editable; }).length;
        if (roles) {
            items.push({sample: common.keySample('', common.keyCheckbox(true)), label: 'Ticked: held directly'});
            items.push({sample: common.keySample('ea-effective', common.keyCheckbox(false)),
                label: 'Shaded: inherited'});
        }
        if (state.data.can_edit && readOnly < state.data.users.length) {
            items.push({sample: common.keySample('ea-changed',
                roles ? common.keyCheckbox(true) : el('span', 'ea-key-text', 'value')), label: 'Outlined: unsaved'});
        }
        if (readOnly) {
            items.push({sample: common.keySample('ea-key-badge', el('span', 'ea-badge ea-readonly', 'read-only')),
                label: 'Read-only: managed elsewhere'});
        }
        return items;
    }

    function renderLegend() {
        var $legend = el('div', 'ea-legend');
        var items = keyItems();
        if (items.length) { $legend.append(common.keyList(items)); }
        $legend.append(common.helpDisclosure(state.helpOpen, function (open) {
            state.helpOpen = open;
        }, legend()));
        return $legend;
    }

    function render() {
        flushFilters();
        applyTheme();
        $root.empty();
        if (!state.data) {
            $root.append(renderMessage());
            if (!state.busy && !state.message) {
                $root.append(el('p', null, 'Loading users...'));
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
        $root.append(renderTabs());
        $root.append(renderToolbar());
        $root.append(renderViewOptions());
        $root.append(renderMessage());
        $root.append(renderLegend());
        if (state.tabId === 'roles') { $root.append(common.reasonLine()); }
        $root.append(el('div', 'ea-table-wrap'));
        renderBody();
        updateSaveButtons();
        buildPanel();
        drawReview();
        if (state.focusAfterApply && !state.busy) {
            // After a save the page is redrawn and focus would be lost: Save if failures kept
            // changes staged, otherwise the filter.
            state.focusAfterApply = false;
            focusSaveOrFilter();
        }
    }

    function refreshTabCounts() {
        // A size refusal, or the outcome of a copy, described the staged set as it was: any change to
        // it ends the message. Ticking a box changes no staged value, so it does not.
        if (state.message && (state.message.cap || state.message.copy)) {
            state.message = null;
            // Not under a pressed button: the table would move and the click be lost.
            redrawAfterPress(function () {
                $root.find('.ea-messages').replaceWith(renderMessage());
            });
        }
        // Nor the tab strip: the tab clicked straight after typing would be taken off the page before
        // the button comes up, and would not open.
        redrawAfterPress(function () { $root.find('.ea-tabs').replaceWith(renderTabs()); });
        updateSaveButtons();
    }

    // One delegated handler for every checkbox in the grid, rather than one per cell.
    // Stages what one cell now shows. No tab-count refresh in here: a bulk tick
    // stages hundreds of cells and the tabs are rebuilt once afterwards.
    function stageCell(input) {
        var cellKey = key(input.getAttribute('data-user'), 'roles', input.getAttribute('data-item'));
        var explicit = state.explicit[cellKey] === true;
        if (input.checked === explicit) {
            delete state.rolePending[cellKey];   // flipped back: no longer a change
        } else {
            state.rolePending[cellKey] = input.checked;
        }
        $(input).closest('td').toggleClass('ea-changed', cellKey in state.rolePending);
    }

    $root.on('change', '.ea-cell input[data-item]', function () {
        stageCell(this);
        var user = state.byName[this.getAttribute('data-user')];
        guardRow($(this).closest('tr'), user, shadingModel()(user));
        lineChanged(this);
        refreshTabCounts();
        refreshPanel(this.getAttribute('data-user'));
    });

    function unticked(input) { return !input.checked; }

    // Unticking a whole row keeps one role, as a user must hold one: the first
    // role (in column order) the user held when the page loaded, else the first
    // still ticked. Returns the input kept.
    function roleToKeep(inputs) {
        var kept = null;
        $.each(inputs, function (i, input) {
            if (input.checked && state.explicit[key(input.getAttribute('data-user'), 'roles',
                    input.getAttribute('data-item'))] === true) {
                kept = input;
                return false;
            }
            return true;
        });
        return kept || $.grep(inputs, function (input) { return input.checked; })[0] || null;
    }

    // The header boxes: tick every cell they cover, or untick them when they are
    // all ticked already. Each cell goes through stageCell, so one flipped back
    // to its saved state stops being a change; each affected row is guarded again.
    $root.on('change', '.ea-select-column, .ea-select-row', function () {
        var table = $(this).closest('table')[0];
        var isRow = $(this).hasClass('ea-select-row');
        var inputs = isRow ? rowCells($(this).closest('tr')[0])
            : columnCells(table, parseInt(this.getAttribute('data-col-index'), 10));
        var cells = $.grep(inputs, cellEligible);
        var tick = !!$.grep(cells, unticked).length;
        var lines = [];
        var skipped = 0;
        var lastRole = '';
        var keepName = '';

        var outsideRole = isRow && !tick && cells.length &&
            outsideOf(cells[0].getAttribute('data-user')) > 0;
        if (isRow && !tick && cells.length && !outsideRole) {
            var keep = roleToKeep(cells);
            keepName = keep ? keep.getAttribute('data-item') : '';
            cells = $.grep(cells, function (input) { return input !== keep; });
            if (keep) {
                lines.push(keep.getAttribute('data-user') + ' keeps ' + keepName +
                    ': a user must keep at least one role.');
            }
        }
        $.each(cells, function (i, input) {
            if (input.checked === tick) { return; }
            if (!tick && !isRow && outsideOf(input.getAttribute('data-user')) === 0 &&
                    $(input).closest('tr').find('td.ea-cell input:checked').length === 1) {
                skipped += 1;   // the user's last role: it stays
                lastRole = input.getAttribute('data-item');
                return;
            }
            input.checked = tick;
            stageCell(input);
        });
        if (skipped) {
            lines.push(skipped + ' user(s) kept ' + lastRole + ': a user must keep at least one role.');
        }
        var $rows = isRow ? $(this).closest('tr') : $(table).find('tbody tr');
        var shading = shadingModel();
        $rows.each(function () {
            var name = $(this).find('td.ea-cell input').first().attr('data-user');
            guardRow($(this), state.byName[name], shading(state.byName[name]));
        });
        refreshSelectBoxes(table);
        refreshTabCounts();
        refreshPanel();
        // Only the message box is replaced: a full render would redraw a grid
        // of thousands of rows. A bulk tick that kept nothing also clears the
        // last "kept" note, which no longer describes the grid; what a save said
        // it could not check still holds, so that stays.
        if (lines.length || (state.message && state.message.kind === 'info' && !state.message.unchecked)) {
            state.message = lines.length ? { kind: 'info', lines: lines } : null;
            $root.find('.ea-messages').replaceWith(renderMessage());
        }
    });

    // And one for every settings field. "change" fires once editing is done,
    // not on each keystroke.
    $root.on('change', '.ea-setting-input', function () {
        var userName = this.getAttribute('data-user');
        var field = this.getAttribute('data-field');
        var cellKey = key(userName, field);
        var input = this;
        stageSetting(userName, field, $(this).val());
        var $cell = $(this).closest('td');
        $cell.toggleClass('ea-changed', cellKey in state.settingPending);
        // A note first shown here makes the row taller while the mouse may be going down on a row
        // below, so it waits for that click. A click that redraws the table has marked the field itself,
        // and this then writes only to the cell that was taken off.
        redrawAfterPress(function () { markProblem(input, false); });
        // Only the Default app is in the effective-access panel; no other setting needs a redraw.
        if (field === 'defaultApp') { refreshPanel(userName); }
        // Add the x only if there is none: a recreated button would swallow the click that
        // caused this blur (change fires on mousedown, click on mouseup).
        var $row = $cell.find('.ea-setting-row');
        var $button = $row.find('.ea-discard-one');
        if (cellKey in state.settingPending || cellKey in state.settingRefused) {
            if (!$button.length) {
                $row.append(discardButton(userName, { name: field, label: this.getAttribute('data-label') }));
            }
        } else {
            $button.remove();
        }
        syncCopyButton($row, userName, field);
        refreshTabCounts();
    });

    // Brings the cell's copy button in line with its value: added when there is one to copy, removed
    // when there is none. A button on show is only refreshed: the one pressed right after typing must
    // be the same element. Adding or removing it changes the row's height, so that waits for the
    // mouse button, or a click on a row below would miss.
    function syncCopyButton($row, name, field) {
        var $cell = $row.closest('td');
        if (copySource(name, field) !== null && $cell.find('.ea-copy-selected').length) {
            updateCopyButton($cell.find('.ea-copy-selected'), selectionStats(state.drawn));
            return;
        }
        redrawAfterPress(function () {
            // The click may have redrawn the table, with the button already right.
            if (!document.contains($cell[0])) { return; }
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
        });
    }

    // While typing: only the mark and the note, so a long paste is told at once and a refused value
    // is cleared as soon as it is right. Nothing is staged here and no tab is redrawn; that waits
    // for "change".
    $root.on('input', 'input.ea-setting-input', function () {
        markProblem(this, true);
    });

    // The x beside a staged setting. Updated in place, not with render(), so the grid keeps its
    // scroll position; focus goes back to the field.
    $root.on('click', '.ea-setting-cell .ea-discard-one', function () {
        if (state.busy) { return; }
        var userName = this.getAttribute('data-user');
        var field = this.getAttribute('data-field');
        var $cell = $(this).closest('td');
        var $input = $cell.find('.ea-setting-input');
        var loaded = loadedSetting(userName, field);
        delete state.settingPending[key(userName, field)];
        delete state.settingRefused[key(userName, field)];
        $input.val(loaded === null || loaded === undefined ? '' : loaded);
        markProblem($input, false);
        $cell.removeClass('ea-changed');
        syncCopyButton($cell.find('.ea-setting-row'), userName, field);
        $(this).remove();
        refreshTabCounts();
        if (field === 'defaultApp') { refreshPanel(userName); }
        $input.trigger('focus');
    });

    $root.on('change', 'input.ea-action', function () {
        var cellKey = key(this.getAttribute('data-user'), this.getAttribute('data-action'));
        if (this.checked) {
            state.actionPending[cellKey] = true;
        } else {
            delete state.actionPending[cellKey];
        }
        $(this).closest('td').toggleClass('ea-changed', this.checked);
        refreshTabCounts();
    });

    // A tick box on Settings: the selection and what depends on it are updated in place, never redrawn.
    $root.on('change', '.ea-select-user', function () {
        var name = this.getAttribute('data-user');
        if (this.checked) { state.selected[name] = true; } else { delete state.selected[name]; }
        selectionChanged();
    });

    $root.on('change', '.ea-select-all', function () {
        var on = this.checked;
        $root.find('.ea-select-user').each(function () {
            if (this.disabled) { return; }
            this.checked = on;
            if (on) { state.selected[this.getAttribute('data-user')] = true; }
            else { delete state.selected[this.getAttribute('data-user')]; }
        });
        selectionChanged();
    });

    $root.on('click', '.ea-copy-selected', function () {
        copyToSelected(this.getAttribute('data-user'), this.getAttribute('data-field'));
    });

    // Leaving with unsaved changes silently discards them; let the browser ask.
    $(window).on('beforeunload', function () {
        if (pendingCount() || size(state.settingRefused)) {
            return 'There are unsaved user changes.';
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
    // shares with Role management (an interrupted download, or a Splunk Web that ran this
    // script before that one). Without this the panel would say "Loading..." for ever. Plain
    // DOM, because the shared helpers may be what is missing; the module names come from
    // RequireJS, not from data, and go in as text.
    require(['splunkjs/mvc/simplexml/ready!'], function () {
        var root = document.getElementById('easyadmin-users');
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
        message.textContent = 'User management could not start: '
            + (missing.length ? 'the script "' + missing.join('", "') + '" did not load. '
                : 'a script it needs did not load. ')
            + 'Reload the page. If this keeps happening, reinstall the Easy Admin app.';
        root.textContent = '';
        root.appendChild(message);
    });
});
