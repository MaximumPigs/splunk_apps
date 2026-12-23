"""What splunkd reports as ``imported_<field>`` for a role's settings, and cases that pin it.

Shared by three kinds of test, so a rule is written once and checked everywhere: the page script's
``importedSetting`` (``tests/test_easyadmin_common_helpers.py``), a real splunkd
(``tests/live/easyadmin/test_easyadmin_imported_live.py``) and the page tests' stand-in endpoint.
Every rule was observed on Splunk 10.6.1.

``sources`` are the roles a role reaches through ``imported_roles`` (any depth, never itself) as
``(role, value)``, the value as the app's model holds it: text, or a list for a list setting.
"""

# The highest wins, 0 means no limit and wins over it, and a role that reaches nothing reports 0.
QUOTAS = ("srchJobsQuota", "rtSrchJobsQuota", "srchDiskQuota")
LISTS = ("srchFederatedProvidersAllowed", "srchFederatedProvidersDefault")
# splunkd reports no imported_ field for these.
NOT_REPORTED = ("defaultApp", "cumulativeSrchJobsQuota", "cumulativeRTSrchJobsQuota")
RULED = QUOTAS + ("srchTimeWin", "srchTimeEarliest", "srchFilter") + LISTS


def splunkd_imported(field, sources):
    """splunkd's ``imported_<field>``, or None for a field it does not report."""
    if field in QUOTAS:
        values = [int(value) for _role, value in sources]
        return "0" if not values or 0 in values else str(max(values))
    if field == "srchTimeWin":
        values = [int(value) for _role, value in sources]
        positive = [value for value in values if value > 0]
        return "-1" if 0 in values or not positive else str(max(positive))
    if field == "srchTimeEarliest":
        # Not a limit at all: the value of the role that comes last by name.
        if not sources:
            return "-1"
        value = int(max(sources, key=lambda source: source[0])[1])
        return str(value) if value > 0 else "-1"
    if field == "srchFilter":
        return " OR ".join(sorted(set(value for _role, value in sources if value != "")))
    if field in LISTS:
        return sorted(set(item for _role, value in sources for item in value))
    return None


ALLOWED, DEFAULT = LISTS
LARGEST = str(2 ** 53 - 1)

# name -> (field, sources, what splunkd reports)
CASES = {
    "a-quota-takes-the-highest": ("srchJobsQuota", [("a", "1"), ("b", "3"), ("c", "2")], "3"),
    "a-quota-of-0-wins": ("rtSrchJobsQuota", [("a", "5"), ("b", "0")], "0"),
    "a-disk-quota-takes-the-highest": ("srchDiskQuota", [("a", "100"), ("b", "500")], "500"),
    "a-quota-with-no-source-is-0": ("srchJobsQuota", [], "0"),
    "the-largest-value-the-app-saves": ("srchJobsQuota", [("a", LARGEST), ("b", "1")], LARGEST),
    "a-window-takes-the-highest": ("srchTimeWin", [("a", "60"), ("b", "3600")], "3600"),
    "a-window-of-0-is-unlimited": ("srchTimeWin", [("a", "60"), ("b", "0")], "-1"),
    "an-unset-window-adds-nothing": ("srchTimeWin", [("a", "60"), ("b", "-1")], "60"),
    "only-negative-windows": ("srchTimeWin", [("a", "-1"), ("b", "-5")], "-1"),
    "no-window-at-all": ("srchTimeWin", [], "-1"),
    "earliest-is-the-last-roles-not-the-highest": ("srchTimeEarliest", [("a", "86400"), ("b", "60")], "60"),
    "earliest-with-the-names-the-other-way": ("srchTimeEarliest", [("b", "86400"), ("a", "60")], "86400"),
    "earliest-0-on-the-last-role": ("srchTimeEarliest", [("a", "60"), ("b", "0")], "-1"),
    "earliest-unset-on-the-last-role": ("srchTimeEarliest", [("a", "60"), ("b", "-1")], "-1"),
    "a-negative-earliest": ("srchTimeEarliest", [("a", "-5")], "-1"),
    "no-earliest-at-all": ("srchTimeEarliest", [], "-1"),
    "last-by-name-is-byte-order": (
        "srchTimeEarliest", [("a_z", "4"), ("a-z", "1"), ("a.z", "2"), ("a1", "3")], "4"),
    "filters-are-sorted-by-their-text": (
        "srchFilter", [("a", "sourcetype=z"), ("b", "sourcetype=a")], "sourcetype=a OR sourcetype=z"),
    "equal-filters-once-and-empty-ones-not": (
        "srchFilter", [("a", "host=x"), ("b", "host=x"), ("c", "")], "host=x"),
    "a-filter-of-spaces-counts": ("srchFilter", [("a", "host=x"), ("b", "   ")], "    OR host=x"),
    # Sorted by code point. JavaScript's own string order would put the emoji first.
    "non-ascii-filters": (
        "srchFilter", [("a", 'host="\U0001f600"'), ("b", 'host="\uff01"')],
        'host="\uff01" OR host="\U0001f600"'),
    "no-filter": ("srchFilter", [("a", "")], ""),
    "providers-are-unioned-and-sorted": (
        ALLOWED, [("a", ["*"]), ("b", ["zeta", "alpha"]), ("c", ["alpha"])], ["*", "alpha", "zeta"]),
    "no-providers": (DEFAULT, [("a", []), ("b", [])], []),
}
