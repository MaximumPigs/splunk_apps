/*
 * REST API Collector - the saved state panel of the Inputs page.
 *
 * What a collector with state_tracking keeps between runs: one record (or, with discover_type, one
 * record per discovered item), shown as JSON. An administrator can change a record and save it, or
 * delete it; anyone else who can read it sees it read-only. A record left from an earlier discover_type
 * setting (an item's on a collector without discover, the collector's own on one with it) is shown with
 * a note that no run reads it, and each record then has its own Delete. The panel opens in place of the list
 * (the address is #state=<name>), like the collector form.
 *
 * Everything goes through /services/restcollector/state with the signed-in user's own permissions.
 * The page only decides what to draw: the endpoint checks again who may change what, which keys a
 * collector keeps, and whether a run is going, and the page shows its words. Every name and value
 * is inserted with text(), val() or attr(), never as HTML.
 *
 * Plain ES5 on purpose: no build step, and it runs as shipped.
 */
define('restcollector_state_panel', ['jquery', 'restcollector_common'], function ($, common) {
    'use strict';

    var el = common.el;
    var MAX_STATE_BYTES = 64 * 1024;
    var DISCARD = 'Discard your changes to the saved state? They have not been saved.';
    var EXPLAIN = 'Values a run reads as ${state.<key>} and updates after it indexes records.';
    var READ_ONLY_NOTE = 'You can see this saved state but not change it: changing it needs write access to the ' +
        'collector\'s input, which your roles do not have.';
    // Records the collector's current discover_type proves unused: a run reads only the collector's own record
    // without discover, and only each discovered item's with it (restcollector.py _Tracking.begin).
    var UNUSED_ITEM = 'Not used by a run: this item\'s record was kept from when discover_type was set, and without ' +
        'discover_type a run reads only the collector\'s own state.';
    var UNUSED_OWN = 'Not used by a run: this record was kept from before discover_type was set, and with ' +
        'discover_type a run reads only each discovered item\'s state.';
    // Only said to someone who has a Delete.
    var UNUSED_DELETE = ' Delete it to remove it; the next run is not affected.';
    var OWN_HEADING = 'The collector\'s own state';
    var NO_OWN_YET = 'This collector has no saved state of its own yet: the next run starts as a first run.';
    var CONSEQUENCE = 'Its next run starts as a first run: every ${state.<key>} is empty (or its |default), ' +
        'so it may collect again data it already indexed.';

    // ---------------------------------------------------------------- the text a person typed

    // The bytes of text in UTF-8, or -1 when it holds an unpaired surrogate (UTF-8 cannot carry one).
    function utf8Bytes(text) {
        var bytes = 0;
        var i;
        for (i = 0; i < text.length; i += 1) {
            var code = text.charCodeAt(i);
            if (code < 0x80) {
                bytes += 1;
            } else if (code < 0x800) {
                bytes += 2;
            } else if (code >= 0xD800 && code <= 0xDBFF) {
                var next = text.charCodeAt(i + 1);
                if (!(next >= 0xDC00 && next <= 0xDFFF)) { return -1; }
                bytes += 4;
                i += 1;
            } else if (code >= 0xDC00 && code <= 0xDFFF) {
                return -1;
            } else {
                bytes += 3;
            }
        }
        return bytes;
    }

    function keyList(keys) {
        return keys.join(', ');
    }

    // The state the text holds: {state: {...}}, or {problem: 'what is wrong'} (nothing is sent then).
    // `keys` is the keys the collector keeps, or null when that is not known (then the server decides).
    function readState(text, keys) {
        var value;
        try {
            value = JSON.parse(text);
        } catch (error) {
            return { problem: 'The JSON could not be read: ' + (error && error.message ? error.message : 'it is not valid JSON') +
                '. Fix it, or use Refresh to go back to the saved values.' };
        }
        if (value === null || typeof value !== 'object' || $.isArray(value)) {
            return { problem: 'The state must be a JSON object, like {"cursor": "abc"}.' };
        }
        // The size the server measures: the compact text, as UTF-8.
        var bytes = utf8Bytes(JSON.stringify(value));
        if (bytes < 0) {
            return { problem: 'The JSON holds an unpaired surrogate character, which cannot be saved. Remove it.' };
        }
        if (bytes > MAX_STATE_BYTES) {
            return { problem: 'The state is ' + common.pluralise(bytes, 'byte') + '; at most ' + (MAX_STATE_BYTES / 1024) +
                ' KB are kept. Remove keys or shorten values.' };
        }
        if (keys) {
            var names = Object.keys(value);
            var i;
            for (i = 0; i < names.length; i += 1) {
                if ($.inArray(names[i], keys) < 0) {
                    return { problem: names[i] + ' is not a key this collector keeps (state_update_expression keeps: ' +
                        keyList(keys) + '). Remove it, or add it to state_update_expression in Edit.' };
                }
            }
        }
        return { state: value };
    }

    // ---------------------------------------------------------------- the panel

    function open(options) {
        var name = options.name;
        var live = options.live;
        var url = 'state?collector=' + encodeURIComponent(name);
        var $view = el('div', 'rc-form rc-state-panel');
        var $title = el('h3', 'rc-form-title', 'Saved state of "' + name + '"').attr('tabindex', '-1');
        var $explain = el('p', 'rc-hint', EXPLAIN);
        var $notes = el('div', 'rc-state-notes');
        var $body = el('div', 'rc-state-body');
        var $more = el('div', 'rc-state-more');
        var $buttons = el('div', 'rc-form-buttons');
        var $back = common.button('rc-cancel', 'Back to collectors', null, 'cancel');
        var $refresh = common.button('rc-refresh', 'Refresh', 'Refresh the saved state of ' + name, 'state-refresh');
        var $deleteAllSlot = el('span', 'rc-delete-all-slot');
        $buttons.append($back, $refresh, $deleteAllSlot);
        $view.append($title, $explain, $notes, $body, $more, $buttons);
        options.$host.append($view);
        $title.focus();

        var model = null;      // the last GET: {records, more, exists, can_edit, tracking, ...}
        var blocks = [];       // one per record shown: {record, $block, $text, base, ...}
        var busy = false;
        var closed = false;
        var generation = 0;    // a late answer of an older load is ignored

        function dirty() {
            var i;
            for (i = 0; i < blocks.length; i += 1) {
                if (blocks[i].$text && blocks[i].$text.val() !== blocks[i].base) { return true; }
            }
            return false;
        }

        function pretty(state) {
            return JSON.stringify(state, null, 2);
        }

        function canSave() {
            return !!(model && model.can_edit && model.tracking && !model.problem);
        }

        function isOwn(record) {
            return !record.item;
        }

        // A collector without discover that holds item records left from when discover_type was set.
        function mixed() {
            var i;
            if (!model || model.discover) { return false; }
            for (i = 0; i < model.records.length; i += 1) {
                if (!isOwn(model.records[i])) { return true; }
            }
            return false;
        }

        // Each record has its own Delete (and a heading) when more than one kind of record can be shown.
        function perRecord() {
            return !!(model && (model.discover || mixed()));
        }

        // Whether a run never reads this record, whatever the state settings say: which record a run reads
        // depends only on discover_type. The delete question goes by this, so it never promises a first run.
        function ignored(record) {
            if (!model || !model.exists) { return false; }
            return model.discover ? isOwn(record) : !isOwn(record);
        }

        // Whether the hint says so. Only while the panel's own notes (tracking off, settings that do not parse,
        // no such collector) are not already explaining every record.
        function unused(record) {
            return !!(model && model.tracking && !model.problem && ignored(record));
        }

        function lastWritten(record) {
            var $line = el('p', 'rc-hint rc-state-written');
            if (typeof record.updated === 'number' && isFinite(record.updated)) {
                $line.text('Last written: ' + common.relativeTime(record.updated, new Date().getTime()));
                var absolute = common.absoluteTime(record.updated);
                if (absolute) { $line.attr('title', absolute); }
            } else {
                $line.text('Not written yet.');
            }
            return $line;
        }

        function refuse(block, text) {
            block.$refusal.text(text || '');
        }

        function setBusy(on) {
            busy = on;
            $view.find('button').each(function () {
                var $each = $(this);
                if (on) {
                    $each.prop('disabled', true);
                } else {
                    $each.prop('disabled', false);
                }
            });
        }

        // The question before a delete: what it does to the next run, and that it cannot be undone.
        function deleteQuestion(record, all) {
            if (all || !record.key) {
                return 'Delete all saved state of "' + name + '"? This cannot be undone. ' + CONSEQUENCE;
            }
            if (ignored(record)) {
                return (isOwn(record) ? 'Delete the collector\'s own saved state of "' + name + '"? This cannot be undone. ' +
                    'Runs do not use it while discover_type is set, so deleting it does not affect the next run.' :
                    'Delete the saved state of this item of "' + name + '"? This cannot be undone. Runs do not use it, ' +
                    'so deleting it does not affect the next run.');
            }
            if (isOwn(record)) {
                return 'Delete the collector\'s own saved state of "' + name + '"? This cannot be undone. ' + CONSEQUENCE;
            }
            return 'Delete the saved state of this item of "' + name + '"? This cannot be undone. Its next collect of ' +
                'this item starts as a first run: every ${state.<key>} is empty (or its |default), so it may ' +
                'collect again data it already indexed.';
        }

        function post(body, block) {
            live.clear();
            if (block) { refuse(block, ''); }
            setBusy(true);
            return common.request('POST', 'state', body).always(function () {
                if (!closed) { setBusy(false); }
            });
        }

        function save(block) {
            var found = readState(block.$text.val(), model.tracking ? model.keys : null);
            if (found.problem) {
                // Nothing is sent and the text stays as typed.
                refuse(block, found.problem);
                block.$text.attr('aria-invalid', 'true');
                block.$text.focus();
                return;
            }
            block.$text.removeAttr('aria-invalid');
            var body = { action: 'set', collector: name, state: found.state, updated: block.record.updated === undefined ?
                null : block.record.updated };
            // The collector's own record needs no key; an item is named by its own. That holds for an item record
            // left from when discover_type was set, too: without its key the save would land on another record.
            if (block.record.key && (model.discover || block.record.item)) { body.key = block.record.key; }
            live.status('Saving the saved state of "' + name + '"...');
            post(body, block).done(function (answer) {
                if (closed) { return; }
                var record = answer && answer.record;
                if (!record || typeof record !== 'object') {
                    live.clear();
                    refuse(block, 'The state endpoint answered something this page cannot read. Use Refresh to see ' +
                        'whether the state was saved.');
                    return;
                }
                var at = $.inArray(block, blocks);
                var fresh = recordBlock(record, false);
                blocks[at] = fresh;
                // The model keeps what the server answered, so a redraw (Show more) shows it too.
                if (block.synthetic) {
                    // The collector's own record sorts before every item's, as the server lists them.
                    model.records = [record].concat(model.records);
                    if (block.$empty) { block.$empty.remove(); }
                } else {
                    var shown = $.inArray(block.record, model.records);
                    if (shown >= 0) { model.records[shown] = record; }
                }
                block.$block.replaceWith(fresh.$block);
                live.status('Saved the state of "' + name + '".');
                if (fresh.$save) { fresh.$save.focus(); }
                drawButtons();
            }).fail(function (xhr) {
                if (closed) { return; }
                live.clear();
                refuse(block, common.errorText(xhr));
            });
        }

        function remove(block, all) {
            // Cancel sends nothing and changes nothing.
            if (!window.confirm(deleteQuestion(block ? block.record : { key: null }, all))) { return; }
            var body = { action: 'delete', collector: name };
            if (!all && block && block.record.key) { body.key = block.record.key; }
            live.status('Deleting the saved state of "' + name + '"...');
            post(body, block).done(function () {
                if (closed) { return; }
                live.status('Deleted the saved state of "' + name + '".');
                if (all) {
                    model.records = [];
                    model.more = false;
                } else {
                    model.records = $.grep(model.records, function (record) { return record.key !== block.record.key; });
                }
                drawRecords();
                $title.focus();
            }).fail(function (xhr) {
                if (closed) { return; }
                live.clear();
                if (block) { refuse(block, common.errorText(xhr)); } else { live.alert(common.errorText(xhr)); }
            });
        }

        // One record: its textarea, and what can be done with it.
        function recordBlock(record, synthetic) {
            var block = { record: record, synthetic: !!synthetic };
            var item = record.item ? record.item : '';
            // A record is named by its item whenever it has one (also one left from when discover_type was set),
            // so two editors never share a label; the collector's own record is named once it is not alone.
            var own = isOwn(record);
            var separate = perRecord();
            var named = separate || !own;
            var $block = el('div', 'rc-state-record');
            var id = 'rc-state-' + (record.key || 'one');
            if (named) {
                $block.append(el('h4', 'rc-state-item', own ? OWN_HEADING : 'Item ' + item));
            }
            var $hint = null;
            if (unused(record)) {
                $hint = el('p', 'rc-hint rc-state-unused', (own ? UNUSED_OWN : UNUSED_ITEM) +
                    (model.can_edit ? UNUSED_DELETE : '')).attr('id', 'rc-state-unused-' + (record.key || 'one'));
                $block.append($hint);
            }
            var label = !named ? 'State as JSON' : own ? 'State of the collector as JSON' :
                'State of item ' + item + ' as JSON';
            var $label = el('label', 'rc-label', label).attr('for', id);
            var editable = canSave();
            var $text = el('textarea', 'rc-input rc-textarea rc-state-text').attr('id', id).attr('rows', '8')
                .attr('spellcheck', 'false').attr('data-fid', 'state-text:' + (record.key || 'one'));
            if ($hint) { $text.attr('aria-describedby', $hint.attr('id')); }
            block.base = pretty(record.state || {});
            $text.val(block.base);
            if (!editable) { $text.attr('readonly', 'readonly'); }
            block.$text = $text;
            block.$refusal = el('p', 'rc-field-error rc-state-refusal').attr('role', 'alert');
            $block.append($label, $text, lastWritten(record));
            var $row = el('div', 'rc-state-buttons');
            if (editable) {
                block.$save = common.button('rc-primary rc-save', 'Save', named && !own ? 'Save the state of item ' + item :
                    'Save the saved state of ' + name, 'save:' + (record.key || 'one'));
                block.$save.on('click', function () { save(block); });
                $row.append(block.$save);
            }
            if (model.can_edit && !synthetic) {
                var $delete = common.button('rc-delete', separate ? 'Delete' : 'Delete saved state',
                    !separate ? 'Delete saved state of ' + name : own ? 'Delete the collector\'s own saved state of ' + name :
                        'Delete the saved state of item ' + item, 'delete:' + (record.key || 'one'));
                $delete.on('click', function () { remove(block, !separate); });
                $row.append($delete);
            }
            $block.append($row, block.$refusal);
            block.$block = $block;
            return block;
        }

        function note(text, cls) {
            return el('p', 'rc-note rc-on' + (cls ? ' ' + cls : ''), text);
        }

        function drawNotes() {
            $notes.empty();
            if (!model) { return; }
            if (!model.exists) {
                $notes.append(note('There is no collector named "' + name + '". It may have been deleted: go back to the ' +
                    'list and refresh.'));
                return;
            }
            if (model.problem) {
                $notes.append(note('The state settings of "' + name + '" need attention: ' + model.problem +
                    '. Fix them in Edit, then try again.'));
            } else if (!model.tracking) {
                $notes.append(note('Saved state is off for "' + name + '" (state_tracking), so a run would not use it. ' +
                    'Turn on state tracking in Edit to keep state.'));
            } else if (model.keys.length) {
                $notes.append(el('p', 'rc-hint rc-state-keys', 'Keys this collector keeps: ' + keyList(model.keys)));
            }
            if (!model.can_edit) { $notes.append(note(READ_ONLY_NOTE)); }
            if (model.running) {
                $notes.append(note('A run of "' + name + '" is in progress. Saving and deleting are refused until it ' +
                    'ends; use Refresh to check again.'));
            }
        }

        function drawButtons() {
            var any = !!(model && model.can_edit && model.records.length);
            // "Delete all" is for several items; one record has its own Delete.
            $deleteAllSlot.empty();
            if (any && perRecord() && model.records.length > 1) {
                var $deleteAll = common.button('rc-delete rc-delete-all', 'Delete all saved state',
                    'Delete all saved state of ' + name, 'delete-all');
                $deleteAll.on('click', function () { remove(null, true); });
                $deleteAllSlot.append($deleteAll);
            }
            $more.empty();
            if (model && model.more) {
                var $show = common.button('rc-show-more', 'Show more', 'Show more saved state of ' + name, 'state-more');
                $show.on('click', showMore);
                $more.append($show);
            }
        }

        function drawRecords() {
            $body.empty();
            blocks = [];
            if (!model) { return; }
            if (model.records.length) {
                // Item records and no record of the collector's own: nothing a run reads is kept yet. The own record
                // sorts first, so the first record says whether there is one, however many pages follow.
                if (!model.discover && model.tracking && !model.problem && !isOwn(model.records[0])) {
                    var $none = el('p', 'rc-empty', NO_OWN_YET);
                    $body.append($none);
                    if (canSave()) {
                        var first = recordBlock({ key: null, item: '', state: {}, updated: null }, true);
                        first.$empty = $none;
                        blocks.push(first);
                        $body.append(first.$block);
                    }
                }
                $.each(model.records, function (i, record) {
                    var block = recordBlock(record, false);
                    blocks.push(block);
                    $body.append(block.$block);
                });
            } else if (!model.exists) {
                // Nothing to show: the note says why.
            } else if (model.discover) {
                $body.append(el('p', 'rc-empty', 'No discovered item has saved state yet.'));
            } else if (canSave()) {
                var seed = recordBlock({ key: null, item: '', state: {}, updated: null }, true);
                seed.$empty = el('p', 'rc-empty', 'No saved state yet: the next run starts as a first run.');
                blocks.push(seed);
                $body.append(seed.$empty, seed.$block);
            } else {
                $body.append(el('p', 'rc-empty', 'No saved state yet: the next run starts as a first run.'));
            }
            drawNotes();
            drawButtons();
        }

        function accept(answer, append) {
            if (!answer || !$.isArray(answer.records)) { return false; }
            var keep = model && append ? model.records : [];
            model = {
                records: keep.concat(answer.records),
                more: answer.more === true,
                exists: answer.exists !== false,
                can_edit: answer.can_edit === true,
                tracking: answer.tracking === true,
                discover: answer.discover === true,
                keys: $.isArray(answer.keys) ? answer.keys : [],
                running: answer.running === true,
                problem: typeof answer.problem === 'string' ? answer.problem : null
            };
            return true;
        }

        function load(append) {
            var mine = generation += 1;
            live.clear();
            if (!append) {
                $body.empty();
                $more.empty();
                $notes.empty();
                $body.append(el('p', 'rc-loading', 'Loading saved state...'));
                $deleteAllSlot.empty();
                blocks = [];
            }
            var skip = append && model ? model.records.length : 0;
            return common.request('GET', url + (skip ? '&skip=' + skip : '')).done(function (answer) {
                if (closed || mine !== generation) { return; }
                if (!accept(answer, append)) {
                    // Show more keeps what is shown, and what was typed in it.
                    if (!append) { $body.empty(); }
                    live.alert('The state endpoint answered something this page cannot read. Reload the page; if this ' +
                        'keeps happening, reinstall the REST API Collector app.', function () { load(false); });
                    return;
                }
                drawRecords();
            }).fail(function (xhr) {
                if (closed || mine !== generation) { return; }
                // A failed Show more leaves the records shown (and what was typed in them) as they are.
                if (!append) {
                    $body.empty();
                    model = null;
                }
                live.alert(common.errorText(xhr), function () { if (append) { showMore(); } else { load(false); } });
            });
        }

        function showMore() {
            if (busy) { return; }
            // New records are appended; the ones already shown keep what was typed in them.
            var shown = blocks.slice();
            var edits = $.map(shown, function (block) { return block.$text ? block.$text.val() : null; });
            var request = load(true);
            var mine = generation;
            request.done(function () {
                // A Refresh made meanwhile drew other records: what was typed belongs to the old ones.
                if (closed || mine !== generation) { return; }
                $.each(blocks, function (i, block) {
                    if (i < shown.length && edits[i] !== null && block.$text) { block.$text.val(edits[i]); }
                });
            });
        }

        $refresh.on('click', function () {
            if (busy) { return; }
            if (dirty() && !window.confirm(DISCARD)) { return; }
            load(false);
        });
        $back.on('click', function () {
            if (busy) { return; }
            if (dirty() && !window.confirm(DISCARD)) { return; }
            options.onClose();
        });
        load(false);

        return {
            discard: DISCARD,
            dirty: dirty,
            isSaving: function () { return busy; },
            destroy: function () {
                closed = true;
                $view.remove();
            }
        };
    }

    return {
        DISCARD: DISCARD,
        READ_ONLY_NOTE: READ_ONLY_NOTE,
        UNUSED_ITEM: UNUSED_ITEM,
        UNUSED_OWN: UNUSED_OWN,
        UNUSED_DELETE: UNUSED_DELETE,
        MAX_STATE_BYTES: MAX_STATE_BYTES,
        open: open,
        readState: readState,
        utf8Bytes: utf8Bytes
    };
});
