/*
 * Recent changes: makes the page follow the signed-in user's light/dark theme.
 *
 * Why this file exists at all: Classic dashboards ignore the user's theme preference
 * and draw light unless the URL says ?theme=, so (like the three other Easy Admin pages)
 * the page reads the preference and reloads once in the right theme. The table, the
 * dropdowns and the messages are Splunk's own and are not touched here.
 *
 * Plain ES5, no DOM writes, nothing from the server reaches the page.
 */
require(['jquery', 'easyadmin_common', 'splunkjs/mvc/simplexml/ready!'], function ($, common) {
    'use strict';

    // Splunk draws the dashboard's background on its body, which is what the theme check measures.
    var $root = $('.dashboard-body').first();
    if (!$root.length) { $root = $('body'); }

    common.start($root, function () {}, function () {});
});
