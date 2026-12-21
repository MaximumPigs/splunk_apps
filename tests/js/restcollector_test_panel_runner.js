/*
 * Runs the pure functions of restcollector_test_panel.js (parseTime, testRange, howToFix, cutShort,
 * otherNotes, outcomeLine) in Node on a list of cases. Dev tooling, never packaged. The caller sets TZ, so
 * the snaps to a day or a week are the same on every machine.
 *
 * Usage: node restcollector_test_panel_runner.js <schema.json> <cases.json> <panel.js> <out.json>
 *   case: {parse: text, now: ms} | {range: [earliest, latest], now: ms} | {fix: answer, account} |
 *         {cut: answer} | {other: answer} | {outcome: answer} | {pattern: text} (does LIMIT_PATTERN match)
 */
'use strict';

var fs = require('fs');
var vm = require('vm');

var schema = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
var cases = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));
var source = fs.readFileSync(process.argv[4], 'utf8');

var exported = null;
// The pure functions use $.each, $.grep, $.inArray and $.isArray; nothing else runs at load.
var $ = {
    each: function (list, fn) {
        if (Array.isArray(list)) { list.forEach(function (v, i) { fn(i, v); }); }
        else { Object.keys(list).forEach(function (k) { fn(k, list[k]); }); }
    },
    grep: function (list, fn) { return list.filter(function (v, i) { return fn(v, i); }); },
    inArray: function (value, list) { return list.indexOf(value); },
    isArray: Array.isArray
};
var context = vm.createContext({
    define: function (name, deps, factory) { exported = factory($, {}); },
    Array: Array, RegExp: RegExp, JSON: JSON, Object: Object, String: String, Date: Date, Math: Math,
    parseInt: parseInt, isNaN: isNaN
});
vm.runInContext(source, context);

var out = cases.map(function (c) {
    if (c.parse !== undefined) { return exported.parseTime(c.parse, c.now); }
    if (c.range) { return exported.testRange(c.range[0], c.range[1], c.now); }
    if ('fix' in c) { return { text: exported.howToFix(c.fix, schema, c.account || '') }; }
    if ('cut' in c) { return { lines: exported.cutShort(c.cut) }; }
    if ('other' in c) { return { lines: exported.otherNotes(c.other) }; }
    if ('outcome' in c) { return { text: exported.outcomeLine(c.outcome) }; }
    if (c.pattern !== undefined) { return { match: exported.LIMIT_PATTERN.test(c.pattern) }; }
    throw new Error('unknown case');
});
fs.writeFileSync(process.argv[5], JSON.stringify(out));
