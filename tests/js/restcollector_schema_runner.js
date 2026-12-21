/*
 * Runs the pure rules of restcollector_collector_form.js (checkValue, shownNames) in Node, on a
 * corpus, so a test can compare them with restcollector_schema.py value by value. Dev tooling,
 * never packaged.
 *
 * Usage: node restcollector_schema_runner.js <schema.json> <cases.json> <form.js> <out.json>
 *   cases: [{name, text, values}] -> out: [{problem}], and shown for {values} cases; also {read: text, options},
 *   {doc: true, name, values} and {bytes: text} for the JSON view.
 */
'use strict';

var fs = require('fs');
var vm = require('vm');

var schema = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
var cases = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));
var source = fs.readFileSync(process.argv[4], 'utf8');

var exported = null;
// The pure functions use only Array.from, RegExp and JSON, and $.each / $.isArray / $.Deferred never
// run at load: a minimal $ is enough.
var $ = {
    each: function (list, fn) {
        if (Array.isArray(list)) { list.forEach(function (v, i) { fn(i, v); }); }
        else { Object.keys(list).forEach(function (k) { fn(k, list[k]); }); }
    },
    isArray: Array.isArray
};
var context = vm.createContext({
    define: function (name, deps, factory) { exported = factory($, { make_url: function (p) { return p; } }, { el: function () {} }); },
    Array: Array, RegExp: RegExp, JSON: JSON, Object: Object, String: String, parseInt: parseInt, parseFloat: parseFloat
});
vm.runInContext(source, context);

var out = cases.map(function (c) {
    // The JSON view's pure functions: {read: text, options} -> {name, values, problems}; {doc: true, name,
    // values} -> {doc}; {bytes: text} -> {bytes}.
    if (c.read !== undefined) { return exported.readDocument(schema, c.read, c.options || {}); }
    if (c.doc) { return { doc: exported.toDocument(schema, c.name, c.values) }; }
    if (c.bytes !== undefined) { return { bytes: exported.utf8Bytes(c.bytes) }; }
    if (c.shown) { return { shown: exported.shownNames(schema, c.values) }; }
    return { problem: exported.checkValue(schema, c.name, c.text, c.values || {}) };
});
fs.writeFileSync(process.argv[5], JSON.stringify(out));
