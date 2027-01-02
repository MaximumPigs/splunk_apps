/*
 * REST API Collector - Inputs page.
 *
 * The list of collectors (modular input stanzas restcollector://<name>) the signed-in user can
 * see: name, the URL's host, schedule, index, account, app, whether it is enabled, and what its
 * last run did. An administrator can switch one on or off, delete it, or add, edit or clone one in
 * the form of restcollector_collector_form.js, which opens in place of the list (the address becomes
 * #add, #edit=<name> or #clone=<name>, so a reload reopens it); anyone else sees the list read-only.
 * An administrator can also open a collector's saved state (restcollector_state_panel.js, #state=<name>),
 * to read, change or delete it.
 *
 * Everything goes through /services/restcollector/collectors with the signed-in user's own
 * permissions; the endpoint never returns a URL's path or query (it can hold a key) or a secret.
 * Every name and value shown is inserted with text(), val() or attr(), never as HTML.
 *
 * Plain ES5 on purpose: no build step, and it runs as shipped.
 */
require([
    'jquery',
    'splunk.util',
    'restcollector_common',
    'restcollector_collector_form',
    'restcollector_state_panel',
    'splunkjs/mvc/simplexml/ready!'
], function ($, splunkUtil, common, collectorForm, statePanel) {
    'use strict';

    var el = common.el;
    var $root = $('#restcollector-inputs');
    var READ_ONLY_NOTE = 'You can see the collectors but not change them: only the admin and sc_admin roles, ' +
        'or a role with the admin_all_objects capability, can add, ' +
        'change or delete collectors. Saved state is shown only to those roles, as it can hold an API cursor or token.';
    var COLUMNS = ['Name', 'Host', 'Schedule', 'Index', 'Account', 'App', 'Enabled', 'Last run', 'Last result'];

    var state = {
        collectors: [],
        canEdit: false,
        loaded: false,
        loading: true,
        loadFailed: false,
        filter: '',
        busy: Object.create(null),
        form: null,          // the open form (restcollector_collector_form), or null
        route: null,         // the address the open form belongs to
        opening: false,
        hash: ''
    };

    var live;
    var $note;
    var $addSlot;
    var $count;
    var $filter;
    var $wrap;
    var $listArea;
    var $formHost;

    // ---------------------------------------------------------------- the list

    function byName(a, b) {
        var x = a.name.toLowerCase();
        var y = b.name.toLowerCase();
        return x < y ? -1 : (x > y ? 1 : (a.name < b.name ? -1 : (a.name > b.name ? 1 : 0)));
    }

    function indexOf(name) {
        var i;
        for (i = 0; i < state.collectors.length; i += 1) {
            if (state.collectors[i].name === name) { return i; }
        }
        return -1;
    }

    function matches(row, needle) {
        if (!needle) { return true; }
        var haystack = [row.name, row.host || '', row.index || '', row.account || ''].join('\n').toLowerCase();
        return haystack.indexOf(needle) >= 0;
    }

    function visibleRows() {
        var needle = $.trim(state.filter).toLowerCase();
        return $.grep(state.collectors, function (row) { return matches(row, needle); });
    }

    // ---------------------------------------------------------------- drawing

    function hashFor(mode, name) {
        return mode === 'add' ? '#add' : '#' + mode + '=' + encodeURIComponent(name);
    }

    // The form the address names: {mode: 'add'} or {mode: 'edit' | 'clone' | 'state', name}, else null (the list).
    function parseHash(hash) {
        if (hash === '#add') { return { mode: 'add' }; }
        var match = /^#(edit|clone|state)=(.+)$/.exec(hash || '');
        if (!match) { return null; }
        try {
            return { mode: match[1], name: decodeURIComponent(match[2]) };
        } catch (error) {
            return null;
        }
    }

    function drawToolbar() {
        $addSlot.empty();
        if (state.loaded && state.canEdit) {
            var $add = el('a', 'rc-button rc-primary rc-add', 'Add collector')
                .attr('href', hashFor('add'))
                .attr('data-fid', 'add');
            $addSlot.append($add);
        }
        $note.text(state.loaded && !state.canEdit ? READ_ONLY_NOTE : '');
        $note.toggleClass('rc-on', state.loaded && !state.canEdit);
    }

    function stateCell(row) {
        var $cell = el('td', 'rc-enabled');
        var word = row.enabled ? 'Enabled' : 'Disabled';
        if (state.canEdit) {
            var $switch = el('button', 'rc-switch' + (row.enabled ? ' rc-switch-on' : ''))
                .attr('type', 'button')
                .attr('role', 'switch')
                .attr('aria-checked', row.enabled ? 'true' : 'false')
                .attr('aria-label', 'Enable ' + row.name)
                .attr('data-fid', 'toggle:' + row.name)
                .append(el('span', 'rc-switch-knob'));
            if (state.busy[row.name]) { $switch.prop('disabled', true); }
            $switch.on('click', function () { toggle(row.name); });
            $cell.append($switch);
        }
        $cell.append(el('span', 'rc-state ' + (row.enabled ? 'rc-state-on' : 'rc-state-off'), word));
        return $cell;
    }

    function actionsCell(row) {
        var $cell = el('td', 'rc-actions');
        if (!state.canEdit) { return $cell; }
        var busy = !!state.busy[row.name];
        var $edit = el('a', 'rc-button rc-edit', 'Edit')
            .attr('href', hashFor('edit', row.name))
            .attr('aria-label', 'Edit ' + row.name)
            .attr('data-fid', 'edit:' + row.name);
        var $clone = el('a', 'rc-button rc-clone', 'Clone')
            .attr('href', hashFor('clone', row.name))
            .attr('aria-label', 'Clone ' + row.name)
            .attr('data-fid', 'clone:' + row.name);
        var $saved = el('a', 'rc-button rc-state-link', 'Saved state')
            .attr('href', hashFor('state', row.name))
            .attr('aria-label', 'Saved state of ' + row.name)
            .attr('data-fid', 'state:' + row.name);
        var $delete = common.button('rc-delete', 'Delete', 'Delete ' + row.name, 'delete:' + row.name);
        if (busy) { $delete.prop('disabled', true); }
        $delete.on('click', function () { remove(row.name); });
        return $cell.append($edit, $clone, $saved, $delete);
    }

    function resultCell(row) {
        var result = common.lastResult(row.last_run);
        if (result.warning) {
            // The counts as usual, then why the run stopped early, in a style of its own.
            return el('td', 'rc-result rc-result-incomplete', result.text + '. ')
                .append(el('span', 'rc-result-warning', result.warning));
        }
        var cls = result.ok === null ? 'rc-result-none' : (result.ok ? 'rc-result-ok' : 'rc-result-failed');
        return el('td', 'rc-result ' + cls, result.text);
    }

    function runCell(row) {
        var $cell = el('td', 'rc-run');
        if (!row.last_run || typeof row.last_run.finished !== 'number') {
            return $cell.text('Never');
        }
        $cell.text(common.relativeTime(row.last_run.finished, new Date().getTime()));
        var absolute = common.absoluteTime(row.last_run.finished);
        if (absolute) { $cell.attr('title', absolute); }
        return $cell;
    }

    function rowFor(row) {
        var $row = el('tr', 'rc-row' + (row.enabled ? '' : ' rc-row-off')).attr('data-name', row.name);
        var $name = common.breakableText(el('th', 'rc-name'), row.name).attr('scope', 'row');
        var $host = el('td', 'rc-host', row.host || 'Not set');
        var $schedule = el('td', 'rc-schedule', common.intervalText(row.interval));
        if (typeof row.interval === 'number') { $schedule.attr('title', row.interval + ' seconds'); }
        $row.append($name, $host, $schedule,
            el('td', 'rc-index', row.index || 'default'),
            el('td', 'rc-account', row.account || 'None'),
            el('td', 'rc-app', row.app || 'Unknown'),
            stateCell(row), runCell(row), resultCell(row), actionsCell(row));
        return $row;
    }

    function tableFor(rows) {
        var $table = el('table', 'rc-table');
        $table.append(el('caption', 'rc-sr', 'Collectors'));
        var $head = el('tr');
        $.each(COLUMNS, function (i, title) { $head.append(el('th', null, title).attr('scope', 'col')); });
        // Each control in the last column names itself and its collector for a screen reader.
        if (state.canEdit) { $head.append(el('th', null, 'Actions').attr('scope', 'col')); }
        $table.append(el('thead').append($head));
        var $body = el('tbody');
        $.each(rows, function (i, row) { $body.append(rowFor(row)); });
        $table.append($body);
        return $table;
    }

    // Redraws the table only: the toolbar, the filter box and the live regions stay, so typing in
    // the filter and a screen reader's place are not lost.
    function drawTable(refocus) {
        var focus = refocus || common.activeFid($wrap);
        $wrap.empty();
        $wrap.attr('data-filter', state.filter);
        $count.text('');
        if (state.loading) {
            $wrap.append(el('p', 'rc-loading', 'Loading collectors...'));
            return;
        }
        if (state.loadFailed) {
            $wrap.append(el('p', 'rc-empty', 'The collectors could not be loaded.'));
            return;
        }
        var total = state.collectors.length;
        if (!total) {
            var $none = el('div', 'rc-empty');
            if (state.canEdit) {
                $none.append(el('p', 'rc-empty-title', 'No collectors yet.'));
                $none.append(el('p', null, 'Add a collector to start collecting.'));
            } else {
                // splunkd hides the inputs from a role it does not let read them, so an empty list
                // here does not prove there are none.
                $none.append(el('p', 'rc-empty-title', 'No collectors are visible to your account.'));
            }
            $wrap.append($none);
            return;
        }
        var rows = visibleRows();
        $count.text(rows.length + ' of ' + total + ' ' + (total === 1 ? 'collector' : 'collectors'));
        if (!rows.length) {
            $wrap.append(el('p', 'rc-empty', 'No collector matches "' + $.trim(state.filter).slice(0, 60) + '".'));
            return;
        }
        $wrap.append(tableFor(rows));
        // After a delete the focus moves to Add, which sits in the toolbar, outside the table.
        if (!common.focusFid($wrap, focus)) { common.focusFid($root, focus); }
    }

    // ---------------------------------------------------------------- loading

    function load() {
        state.loading = true;
        state.loadFailed = false;
        live.clear();
        drawTable();
        common.request('GET', 'collectors').done(function (body) {
            if (!body || !$.isArray(body.collectors)) {
                state.loadFailed = true;
                live.alert('The collectors endpoint answered something this page cannot read. Reload the page; ' +
                    'if this keeps happening, reinstall the REST API Collector app.', load);
                return;
            }
            state.collectors = body.collectors.slice().sort(byName);
            state.canEdit = body.can_edit === true;
            state.loaded = true;
        }).fail(function (xhr) {
            state.loadFailed = true;
            live.alert(common.errorText(xhr), load);
        }).always(function () {
            state.loading = false;
            drawToolbar();
            drawTable();
            if (state.loaded && !state.form) {
                var route = parseHash(window.location.hash || '');
                state.hash = window.location.hash || '';
                if (route) { openRoute(route); }
            }
        });
    }

    // ---------------------------------------------------------------- actions

    // One POST for one collector. The row is marked busy (its controls are disabled) until the
    // answer, and on every path afterwards: success, failure and a refusal all clear it.
    function act(name, action, onDone, fid) {
        if (state.busy[name]) { return; }
        live.clear();
        // Said before the answer, so a screen reader user knows the click did something.
        live.status(({ enable: 'Enabling "', disable: 'Disabling "', delete: 'Deleting "' })[action] + name +
            '"...');
        state.busy[name] = true;
        drawTable(fid);
        common.request('POST', 'collectors', { action: action, name: name }).done(function (body) {
            onDone(body || {});
        }).fail(function (xhr) {
            live.clear();
            live.alert(common.errorText(xhr));
        }).always(function () {
            delete state.busy[name];
            drawToolbar();
            drawTable(fid);
        });
    }

    function replaceRow(collector) {
        if (!collector || typeof collector.name !== 'string') { return; }
        var at = indexOf(collector.name);
        if (at >= 0) { state.collectors[at] = collector; } else { state.collectors.push(collector); }
        state.collectors.sort(byName);
    }

    function toggle(name) {
        var at = indexOf(name);
        if (at < 0) { return; }
        var turnOn = !state.collectors[at].enabled;
        act(name, turnOn ? 'enable' : 'disable', function (body) {
            replaceRow(body.collector);
            live.status((turnOn ? 'Enabled "' : 'Disabled "') + name + '".');
        }, 'toggle:' + name);
    }

    function remove(name) {
        var question = 'Delete the collector "' + name + '"? It stops collecting and its settings are removed. ' +
            'Events already indexed stay. Its saved state is kept and is used again by a new collector with ' +
            'this name.';
        // Cancel sends nothing and changes nothing.
        if (!window.confirm(question)) { return; }
        act(name, 'delete', function () {
            var at = indexOf(name);
            if (at >= 0) { state.collectors.splice(at, 1); }
            live.status('Deleted "' + name + '".');
        }, 'add');
    }

    // ---------------------------------------------------------------- page

    function build() {
        $root.empty();
        live = common.liveRegions($root);
        $root.append(el('p', 'rc-intro', 'Each collector calls a REST API on a schedule and indexes one event per ' +
            'record. Collectors are ordinary inputs, so they also appear under Settings > Data inputs.'));
        $listArea = el('div', 'rc-list');
        $formHost = el('div', 'rc-form-host');
        $root.append($listArea, $formHost);
        $note = el('p', 'rc-note');
        $listArea.append($note);
        var $toolbar = el('div', 'rc-toolbar');
        $addSlot = el('span', 'rc-add-slot');
        $filter = el('input', 'rc-filter').attr('type', 'search').attr('placeholder', 'Filter by name, host, index or account')
            .attr('aria-label', 'Filter collectors').attr('autocomplete', 'off').attr('data-fid', 'filter');
        $count = el('span', 'rc-count').attr('aria-live', 'polite');
        var $refresh = common.button('rc-refresh', 'Refresh', 'Refresh the list of collectors', 'refresh');
        $toolbar.append($addSlot, $filter, $count, $refresh);
        $listArea.append($toolbar);
        $wrap = el('div', 'rc-table-wrap').attr('tabindex', '0').attr('role', 'region')
            .attr('aria-label', 'Collectors');
        $listArea.append($wrap);

        var applyFilter = common.debounced(function () {
            state.filter = $filter.val();
            drawTable();
        });
        $filter.on('input', applyFilter);
        $refresh.on('click', load);
        drawTable();
    }

    // ---------------------------------------------------------------- the form

    function showList(returnFid) {
        $listArea.prop('hidden', false);
        $listArea.toggleClass('rc-hidden', false);
        drawToolbar();
        drawTable(returnFid);
        if (returnFid) { common.focusFid($listArea, returnFid); }
    }

    function hideList() {
        $listArea.prop('hidden', true);
        $listArea.toggleClass('rc-hidden', true);
    }

    // The address without a form. replaceState rather than "#": the list keeps its place and the
    // Back button does not step through a form that was just closed.
    function clearHash() {
        window.history.replaceState(null, '', window.location.pathname + window.location.search);
        state.hash = '';
    }

    function closeForm(returnFid) {
        if (state.form) { state.form.destroy(); }
        state.form = null;
        state.route = null;
        clearHash();
        showList(returnFid);
        // Again after the event that closed the form: focus can fall to the body while the form's own
        // control is being removed.
        window.setTimeout(function () {
            if (!state.form && returnFid) { common.focusFid($listArea, returnFid); }
        }, 0);
    }

    function accountsFor() {
        var done = $.Deferred();
        function read() {
            var inner = $.Deferred();
            common.request('GET', 'accounts').done(function (body) {
                var list = body && $.isArray(body.accounts) ? body.accounts : [];
                var types = body && body.schema && $.isArray(body.schema.types) ? body.schema.types : [];
                inner.resolve({ list: list, types: types });
            }).fail(function () {
                // A role that cannot read accounts still gets a form; the select holds what the collector names.
                inner.resolve({ list: [], types: [], failed: true });
            });
            return inner.promise();
        }
        read().done(function (found) {
            found.reload = function () {
                var again = $.Deferred();
                common.request('GET', 'accounts').done(function (body) {
                    again.resolve({ list: body && $.isArray(body.accounts) ? body.accounts : [],
                        types: body && body.schema && $.isArray(body.schema.types) ? body.schema.types : [] });
                }).fail(function () { again.reject(); });
                return again.promise();
            };
            done.resolve(found);
        });
        return done.promise();
    }

    function sourceFor(route) {
        if (route.mode === 'add') { return common.request('GET', 'collectors?form=1'); }
        return common.request('GET', 'collectors?name=' + encodeURIComponent(route.name));
    }

    function failOpen(text, retry) {
        state.opening = false;
        state.route = null;
        clearHash();
        showList();
        live.status('');
        live.alert(text, retry);
    }

    // The saved state of one collector, in place of the list. The endpoint decides what the person may do
    // with it; a name the list does not hold is still asked for, so a reload after a delete explains itself.
    function openState(route) {
        hideList();
        state.route = route;
        state.form = statePanel.open({
            $host: $formHost, name: route.name, live: live,
            onClose: function () { closeForm('state:' + route.name); }
        });
    }

    function openRoute(route) {
        if (!state.loaded || state.form || state.opening) { return; }
        live.clear();
        if (route.mode !== 'edit' && !state.canEdit) {
            // Only an administrator adds, clones or opens saved state (the endpoint answers no one else).
            clearHash();
            showList();
            return;
        }
        if (route.mode === 'state') {
            openState(route);
            return;
        }
        var row = route.name ? state.collectors[indexOf(route.name)] : null;
        if (!state.canEdit) {
            // The values the list already shows, and no settings.
            if (!row) { clearHash(); showList(); return; }
            hideList();
            state.route = route;
            state.form = collectorForm.openReadOnly({ $host: $formHost, row: row, note: READ_ONLY_NOTE,
                onCancel: function () { closeForm('edit:' + row.name); } });
            return;
        }
        state.opening = true;
        live.status('Loading the collector form...');
        var retry = function () { openRoute(route); };
        $.when(collectorForm.loadSchema(), accountsFor()).done(function (schema, accounts) {
            sourceFor(route).done(function (body) {
                state.opening = false;
                live.status('');
                if (!body || (route.mode !== 'add' && (!body.collector || !body.collector.settings))) {
                    failOpen('The collectors endpoint answered something this page cannot read. Reload the page; if ' +
                        'this keeps happening, reinstall the REST API Collector app.', retry);
                    return;
                }
                if (body.can_edit !== true) {
                    state.canEdit = false;
                    failOpen(READ_ONLY_NOTE);
                    return;
                }
                var names = [];
                $.each(state.collectors, function (i, item) { names.push(item.name); });
                hideList();
                state.route = route;
                state.form = collectorForm.open({
                    $host: $formHost, schema: schema, mode: route.mode, source: route.mode === 'add' ? null : body.collector,
                    existing: names, indexes: body.indexes || [], accounts: accounts, live: live,
                    onCancel: function () {
                        closeForm(route.mode === 'add' ? 'add' : (route.mode + ':' + route.name));
                    },
                    onSaved: function (collector, created, name) {
                        state.form = null;
                        replaceRow(collector);
                        var shown = collector && collector.name ? collector.name : name;
                        closeForm(created ? 'add' : 'edit:' + shown);
                        live.status((created ? 'Created "' : 'Saved "') + shown + '".');
                    }
                });
            }).fail(function (xhr) {
                failOpen(common.errorText(xhr), retry);
            });
        }).fail(function () {
            failOpen(collectorForm.LOAD_FAILED, retry);
        });
    }

    // The address changed (a link, Back, a reload): open, change or close the form it names. A form
    // with typing in it asks first; "Cancel" puts the address back.
    function onHash() {
        var hash = window.location.hash || '';
        if (hash === state.hash) { return; }
        var route = parseHash(hash);
        if (state.form) {
            if (state.form.isSaving()) { window.location.hash = state.hash; return; }
            if (state.form.dirty() && !window.confirm(state.form.discard || collectorForm.DISCARD)) {
                window.location.hash = state.hash;
                return;
            }
            state.form.destroy();
            state.form = null;
            state.route = null;
            showList();
        }
        state.hash = hash;
        if (route) { openRoute(route); } else if (state.loaded) { showList(); }
    }

    $(window).on('hashchange', onHash);
    // Closing the tab with a collector half typed asks first.
    $(window).on('beforeunload', function () {
        if (state.form && state.form.dirty()) { return state.form.discard || collectorForm.DISCARD; }
        return undefined;
    });

    common.start($root, function () {
        common.applyTheme($root);
        build();
    }, function () {
        load();
    });
}, function (err) {
    // A script this page needs did not load: most often restcollector_common.js, the helpers it
    // shares with the Configuration page (an interrupted download, or a Splunk Web that ran this
    // script before that one). Without this the panel would say "Loading..." for ever. Plain DOM,
    // because the shared helpers may be what is missing; the module names come from RequireJS,
    // not from data, and go in as text.
    require(['splunkjs/mvc/simplexml/ready!'], function () {
        var root = document.getElementById('restcollector-inputs');
        if (!root) { return; }
        // The shared splunkIsDark lives in the file that failed, so this repeats its rule: the
        // first opaque background behind the panel, dark when its luminance is below 0.2.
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
        message.textContent = 'Inputs could not start: '
            + (missing.length ? 'the script "' + missing.join('", "') + '" did not load. '
                : 'a script it needs did not load. ')
            + 'Reload the page. If this keeps happening, reinstall the REST API Collector app.';
        root.textContent = '';
        root.appendChild(message);
    });
});
