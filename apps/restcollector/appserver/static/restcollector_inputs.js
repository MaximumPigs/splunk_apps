/*
 * REST API Collector - Inputs page.
 *
 * The list of collectors (modular input stanzas restcollector://<name>) the signed-in user can
 * see: name, the URL's host, schedule, index, account, app, whether it is enabled, and what its
 * last run did. An administrator can switch one on or off, clone it or delete it; anyone else
 * sees the list read-only. Add and Edit open Splunk's own input form until the app has its own.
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
    'splunkjs/mvc/simplexml/ready!'
], function ($, splunkUtil, common) {
    'use strict';

    var el = common.el;
    var $root = $('#restcollector-inputs');
    var NEW_PATH = '/manager/restcollector/data/inputs/restcollector/_new?action=edit';
    var READ_ONLY_NOTE = 'You can see the collectors but not change them: only the admin and sc_admin roles, ' +
        'or a role with the admin_all_objects capability, can add, ' +
        'change or delete collectors.';
    var COLUMNS = ['Name', 'Host', 'Schedule', 'Index', 'Account', 'App', 'Enabled', 'Last run', 'Last result'];

    var state = {
        collectors: [],
        canEdit: false,
        loaded: false,
        loading: true,
        loadFailed: false,
        filter: '',
        busy: Object.create(null)
    };

    var live;
    var $note;
    var $addSlot;
    var $count;
    var $filter;
    var $wrap;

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

    function editHref(row) {
        // A row always names its app; were one ever blank, the app's own namespace is where a
        // collector is created, rather than a URL with an empty segment.
        return splunkUtil.make_url('/manager/' + encodeURIComponent(row.app || 'restcollector') +
            '/data/inputs/restcollector/' +
            encodeURIComponent(row.name) + '?action=edit');
    }

    function drawToolbar() {
        $addSlot.empty();
        if (state.loaded && state.canEdit) {
            var $add = el('a', 'rc-button rc-primary rc-add', 'Add collector')
                .attr('href', splunkUtil.make_url(NEW_PATH))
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
            .attr('href', editHref(row))
            .attr('aria-label', 'Edit ' + row.name)
            .attr('data-fid', 'edit:' + row.name);
        var $clone = common.button('rc-clone', 'Clone', 'Clone ' + row.name, 'clone:' + row.name);
        var $delete = common.button('rc-delete', 'Delete', 'Delete ' + row.name, 'delete:' + row.name);
        if (busy) {
            $clone.prop('disabled', true);
            $delete.prop('disabled', true);
        }
        $clone.on('click', function () { clone(row.name); });
        $delete.on('click', function () { remove(row.name); });
        return $cell.append($edit, $clone, $delete);
    }

    function resultCell(row) {
        var result = common.lastResult(row.last_run);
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
        var $name = el('th', 'rc-name', row.name).attr('scope', 'row');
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
        });
    }

    // ---------------------------------------------------------------- actions

    // One POST for one collector. The row is marked busy (its controls are disabled) until the
    // answer, and on every path afterwards: success, failure and a refusal all clear it.
    function act(name, action, onDone, fid) {
        if (state.busy[name]) { return; }
        live.clear();
        // Said before the answer, so a screen reader user knows the click did something.
        live.status(({ enable: 'Enabling "', disable: 'Disabling "', delete: 'Deleting "', clone: 'Cloning "' })[action] + name +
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

    function clone(name) {
        act(name, 'clone', function (body) {
            replaceRow(body.collector);
            var copy = body.collector && body.collector.name ? body.collector.name : name + '-CLONE';
            live.status('Cloned "' + name + '" as "' + copy + '". The copy is disabled and starts with no saved ' +
                'state: check its settings, then enable it.');
        }, 'clone:' + name);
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
        $note = el('p', 'rc-note');
        $root.append($note);
        var $toolbar = el('div', 'rc-toolbar');
        $addSlot = el('span', 'rc-add-slot');
        $filter = el('input', 'rc-filter').attr('type', 'search').attr('placeholder', 'Filter by name, host, index or account')
            .attr('aria-label', 'Filter collectors').attr('autocomplete', 'off').attr('data-fid', 'filter');
        $count = el('span', 'rc-count').attr('aria-live', 'polite');
        var $refresh = common.button('rc-refresh', 'Refresh', 'Refresh the list of collectors', 'refresh');
        $toolbar.append($addSlot, $filter, $count, $refresh);
        $root.append($toolbar);
        $wrap = el('div', 'rc-table-wrap').attr('tabindex', '0').attr('role', 'region')
            .attr('aria-label', 'Collectors');
        $root.append($wrap);

        var applyFilter = common.debounced(function () {
            state.filter = $filter.val();
            drawTable();
        });
        $filter.on('input', applyFilter);
        $refresh.on('click', load);
        drawTable();
    }

    common.start($root, function () {
        common.applyTheme($root);
        build();
    }, load);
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
