# easyadmin - Splunkbase listing

Copy each section below into the matching field on the Splunkbase upload form.
See ../README.md for the field mapping and why this lives outside apps/.

## Rules for editing this file

**ASCII only.** No characters above U+007F. Use "-" not an em dash, and
straight quotes. This text is pasted into a third-party web form, so it
survives at least one encoding round-trip outside our control.

**Mind the character limits.** The submission form caps SUMMARY at 3000
characters and SHORT DESCRIPTION at 380.

**Markdown in the long fields only.** APP NAME is a short plain-text field;
markup there would appear literally. DETAILS, INSTALLATION and TROUBLESHOOTING
take Markdown. SUMMARY and SHORT DESCRIPTION are kept to plain prose.

Keep angle brackets inside fenced code blocks, where they are literal. Tag
search examples as ```spl; leave anything else untagged.

Last reviewed against app version 1.0.0.


===============================================================================
APP NAME  (plain text)
===============================================================================

MaximumPigs Easy Admin App

This exact string must also appear as [ui] label in default/app.conf and as
info.title in app.manifest. Splunkbase requires the listing name to correspond
to the label shown in the Splunk user interface.

It follows the required Splunkbase pattern:

    (Company | Brand | Author) [solution name] (App | Add-on | Connector)

"App" rather than "Add-on" because this ships views.

This is the display name, not the app ID. The ID and directory stay
"easyadmin".


===============================================================================
SUMMARY  (plain text, max 3000 characters)
===============================================================================

Form guidance: "Explain the purpose of the app and clearly indicate the problem
or situation the app addresses. Splunkbase displays this content as the Summary
tab in your app listing."

-------------------------------------------------------------------------------

Easy Admin is an administration page for Splunk Enterprise and Splunk Cloud
Platform that makes bulk changes to settings quick and visible. Its Role
management page shows the configuration of every role in one place, split into
tabs, and lets you change any number of settings in a single save.

The situation it addresses is a familiar one for anyone who administers roles.
Splunk's role editor works one role at a time. Finding out which roles can
search a given index, or which roles hold a given capability, means opening
each role in turn, and granting a new index to ten roles means ten separate
edit-and-save round trips. Nothing shows the whole picture, so access tends to
be granted by copying whatever a similar role has, and reviewed rarely.

Role management lays the whole picture out as grids, with the roles down the
side. Its tabs match Splunk's own role editor, and it changes exactly what
that editor can change, nothing more. The Indexes tab has a checkbox for every
index, covering the indexes a role can search and searches by default. The
Capabilities tab has a checkbox for every capability Splunk defines. The
Inheritance tab shows which roles each role imports. The Providers,
Restrictions and Resources tabs hold the federated providers, the search
filter, the default app, search job limits, time windows and disk quota as
editable fields. Change as many cells as you need, on as many tabs as you
need, and submit them together. A tick box on each row and column header ticks or
unticks the whole row or column shown. A role can be created, or cloned from
an existing one, or deleted, in the same way: it is staged with the other
changes and created or deleted when you save. Deleting says first who holds the
role, which roles import it and which objects name it in their permissions, and
is refused where it would lock you out or leave a user without a role.

The grids are honest about what they show. A tick means the item is listed on
the role itself. Where a role has an item some other way - through a role it
imports, through a chain of imported roles, or through an index wildcard such
as * - the cell is shaded and says why, so an empty checkbox is never mistaken
for no access. Entries that do not match a known index, capability or role
appear as their own columns, so every entry on every role can be seen and
removed.

Saving is careful. Each role is read again immediately before it is written.
Checkbox changes alter only the items you changed, so an item a colleague added
since you opened the page is kept, and a setting is written only if it still
has the value you started from. Every role is reported individually, and any
that Splunk refuses stay marked as unsaved with the reason.

The app adds no privileges of its own. Every read and write is made as the user
who is logged in, so Splunk enforces that user's own capabilities exactly as it
does in Settings, and a user who cannot edit roles sees the page read-only.
Each change is written to a log on the search head, with the user, the role and
the settings written.

User management does the same for users. It has one grid of users against
roles, and a table of each user's full name, email, time zone and default app,
with an action to unlock a locked-out account and one to require a new password
at the next sign-in. It shows each user's last sign-in, and a filter keeps the users who have
not signed in for a number of days. Everything staged is saved at once. Users whose roles come
from LDAP or SAML are listed read-only. Passwords are never typed into the page.

Index management lists every index with its type, app, size, event count and event times, and edits six
settings of each in bulk: retention, the total, home and cold size limits, bucket size and hot buckets. A
review lists every change first and warns when one lowers a limit, because lowering a limit can freeze
and delete older data. A new index can be created, or cloned from an existing one. Tick boxes hide
internal, disabled and read-only indexes. It needs the `indexes_edit` capability to save, and cannot
delete or disable an index.

It runs on the search head only, collects no data, and needs no configuration.


===============================================================================
SHORT DESCRIPTION  (plain text, max 380 characters)
===============================================================================

Form guidance: "Provide a short overview of your app to display near the title
of the app listing and on the app card. If left empty, Splunkbase displays your
Summary instead." Must stand alone beside the title.

-------------------------------------------------------------------------------

Manage every Splunk role from one page. Tabs show all roles against every
index, capability and inherited role as checkboxes, and the role editor's
other settings as editable fields. Change as many as you need and save them all at
once. Runs with the logged-in user's own permissions.


===============================================================================
DETAILS  (Markdown)
===============================================================================

**Easy Admin** is an administration page for Splunk. Its **Role management**
page shows every role's configuration in one place, split into tabs, and lets
you change any number of settings in one save. A **Recent changes** page lists
what was changed through the app, newest first, with who made each change and
whether Splunk applied it.

### The tabs

Every tab lists the roles down the side. The tabs match Splunk Web's own
role editor (Settings > Roles), and the app changes only what that editor can.

| Tab | Shows |
| --- | --- |
| **Indexes** | A checkbox per index for `srchIndexesAllowed` and `srchIndexesDefault`. |
| **Capabilities** | A checkbox per capability Splunk defines. |
| **Inheritance** | A checkbox per role for `imported_roles`. |
| **Providers** | Fields for `srchFederatedProvidersAllowed` and `srchFederatedProvidersDefault`. |
| **Restrictions** | A field for the search filter, `srchFilter`. |
| **Resources** | Fields for `defaultApp`, the role and user search job limits, `srchTimeWin`, `srchTimeEarliest` and `srchDiskQuota`. |

Each column shows the `authorize.conf` attribute name beside its label. A tab
with unsaved changes shows how many on its label.

### Using the page

Open **Easy Admin > Role management**.

| Control | What it does |
| --- | --- |
| **Show** | On a tab with several attributes, switches between them. Unsaved changes on all of them are kept. |
| **Filter roles** | Shows only the roles whose name contains the text, ignoring case, on every tab. It is one filter for the whole page: the text and the narrowing stay as you move between tabs. It applies after a short pause in typing, and the field keeps focus and the cursor meanwhile. Pending changes on a hidden role are kept and still counted in **Save**. |
| **Filter columns** | On a checkbox tab, narrows the columns to names containing the text. Each tab keeps its own. |
| **Add a column by name** | Adds a column for a name no role holds yet, such as an index wildcard or an index that exists only on your indexers. |
| **Save N change(s)** | Opens a list of every pending change, on every tab, each with its own x. Apply there submits them all in one request. |
| **Show inheritance in CSV** | Whether the CSV marks what a role gets from an imported role or a wildcard. On by default; kept while the page is open. |
| **Export CSV** | Downloads the open tab as a CSV file with one row per role. Reads **Export filtered CSV** while a filter is in use. See "Exporting a tab to CSV". |
| **Discard changes** | Drops all pending changes. |
| **x** beside a changed settings field | Discards that one change and keeps the others. |
| **Reload** | Fetches the current state again. Pending changes are kept. |

The app follows the light or dark theme chosen in your Splunk account
preferences.

The review warns you when a save changes a role you hold yourself.

### Index management

Open **Easy Admin > Index management**. One row per index, with its type, app, size, events and event
times, and six editable settings: **Retention (seconds)**, **Max total size (MB)**, **Max home size
(MB)**, **Max cold size (MB)**, **Max bucket size** and **Max hot buckets**. Splunk applies them without
a restart. **Hide internal indexes** is ticked at first. A value Splunk would refuse is marked as you type
and blocks **Save**. A change that lowers a limit carries a warning in the review. Saving needs
`indexes_edit`; without it the page is read-only. **Export CSV** saves the rows shown.

### User management

Open **Easy Admin > User management**. The **Roles** tab has a checkbox for
every user and role. The **Settings** tab has each user's full name, email,
time zone and default app, an **Unlock** box on locked-out users and a
**Require a new password** box. It needs the `edit_user` capability to save,
cannot create or delete users or set passwords, and lists any user that is not a
native Splunk user read-only.

Click a user's name to see what they can search and do through all their roles, including
unsaved role changes.

**Export CSV** on either tab saves it as `easyadmin-users-` followed by the tab
name and the date, with one row per user. It is built in the page, holds the
saved state only (unsaved changes are left out and counted), follows **Filter
users**, and is open to read-only users.

- **Roles**: one column per role. `X` means the user holds the role directly,
  and with **Show inheritance in CSV** on, `I` means it is inherited.
- **Settings**: `realname`, `email`, `tz`, `defaultApp`, `last_successful_login`
  (a UTC time, `never` or `not reported`) and `locked_out`. With
  **Show inheritance in CSV** on, `defaultApp (from roles)` holds the app the
  user's saved roles give, also for a user with an app of their own (blank if one
  of that user's roles is not in the page's role list). Before 1.54.1 it held the
  user's own app for such users: a script that wants the app a user gets should
  read `defaultApp` first, and this column when `defaultApp` is blank.

### Exporting a tab to CSV

**Export CSV** saves the open tab as a CSV file with one row per role. It is
built in the page: nothing is sent to the server, and read-only users can use
it too. The file is named `easyadmin-roles-` followed by the tab name and the date; on the Indexes tab
the name also holds the attribute chosen in **Show**, and only that attribute
is exported.

- **Checkbox tabs** (Indexes, Capabilities, Inheritance): one column per item.
  A cell says `X` where the box is ticked (the item is listed on the role).
  With **Show inheritance in CSV** on, a shaded cell says `I` (inherited).
  Anything else is blank.
- **Settings tabs** (Providers, Restrictions, Resources): one column per
  attribute, holding the value set on the role itself. With **Show
  inheritance in CSV** on, each attribute is followed by an
  `(imported)` column holding what the imported roles provide.
  A list, such as several providers, is written as one cell with the values
  separated by commas.
- The file holds the **saved** state. Unsaved changes are left out and the page
  says how many.
- The export follows the filters: only the roles matching **Filter roles**, on
  every tab, and on checkbox tabs only the columns matching **Filter columns**.
  The button then reads **Export filtered CSV**. Columns added by name are not
  exported.
- Values with commas or quotes are quoted as CSV requires. The file is UTF-8
  and starts with a byte order mark.

### Reading a checkbox

- **Ticked** - the item is listed on the role itself. This is the only thing a
  save changes.
- **Shaded** - the role already has the item without listing it, through an
  imported role, a chain of imported roles, or an index wildcard. Hover for the
  reason. Unticking cannot remove inherited access; change the role it comes
  from.
- **Outlined** - an unsaved change.

### Columns that are not known items

| Badge | Meaning |
| --- | --- |
| `wildcard` | An index pattern such as `*` or `_*`. As in Splunk itself, a pattern only matches internal indexes when it starts with an underscore. |
| `not known here` | A name with no matching index, capability or role on this instance. Common when indexes are defined only on the indexers, or after something is deleted. |
| `added here` | A column you added yourself; it disappears on reload unless you save a tick in it. |

### How a save is applied

- **Checkbox changes are deltas.** Each role is re-read immediately before it
  is written and only the items you changed are altered.
- **Settings are checked first.** A setting is written only if the role still
  has the value the page loaded; otherwise nothing on that role is written and
  the page says which setting changed.
- **One write per role**, however many tabs the changes were on.
- **Not atomic across roles.** Every role is attempted; any that Splunk refuses
  are listed with its reason and stay marked as unsaved.
- **Effective immediately**, as with any role edit.
- A malformed request is rejected whole and changes nothing.

### Permissions and security

The app never elevates. Every read and write is made with the session of the
user who is logged in, so Splunk applies that user's own capabilities.

- Saving needs `edit_roles` or `edit_roles_grantable` (what `sc_admin` holds on
  Splunk Cloud Platform). Without either, the page is read-only.
- The app is visible to `admin` and `sc_admin` by default.
- Every role edit is logged with the user, the role and the settings written:

```spl
index=_internal source=*easyadmin.log
```

### Limitations

- The index list is what the search head knows. Where indexes are defined only
  on indexers, add columns by name.
- Roles Splunk ships (any role in a default authorize.conf) cannot be deleted
  here; deletion was tried on Splunk Enterprise 10.6.1 only.
- Role attributes the role editor does not offer, such as
  `srchIndexesDisallowed` or the KV store deny lists, are not edited here.

### Compatibility

- Splunk Enterprise 9.3 or later, including 10.x, and Splunk Cloud Platform.
  Tested on Splunk Enterprise 10.6.1, whose role editor the tabs match.
- Runs on Python 3.9 and Python 3.13.
- Search head only. No indexer or forwarder installation.
- Collects no data and opens no outbound network connections.


===============================================================================
INSTALLATION  (Markdown)
===============================================================================

Install the app on your search heads, using whichever method you normally use.
No indexer or forwarder installation is needed, and there is nothing to
configure afterwards.

### Verifying the install

Log in as an administrator and open **Easy Admin > Role management**. Each tab
should list your roles down the side.

If the page reports that its endpoint was not found, restart Splunk once.

### Upgrading

Install the new version over the old one. There are no saved searches, lookups
or configuration to migrate.


===============================================================================
TROUBLESHOOTING  (Markdown)
===============================================================================

**The app is not in the Apps menu**

It is visible to the `admin` and `sc_admin` roles by default. To open it to
another role, change the app's read permission under Apps > Manage Apps.

**"The Easy Admin endpoint was not found"**

The app's REST endpoint is not registered yet. Restart Splunk once. On a search
head cluster, confirm the bundle reached every member.

**"Read-only: your account does not hold the edit_roles or
edit_roles_grantable capability"**

The page can be viewed but not saved. Ask an administrator for a role that can
edit roles.

**A role is listed as not updated after saving**

Splunk refused that role, and the message beside it is Splunk's own reason. The
usual cause is `edit_roles_grantable`, which limits a user to granting what
their own roles hold. The other roles in the same save were still applied.

**"Changed elsewhere since the page loaded"**

Someone changed that setting on the role after you opened the page. Nothing on
that role was written. Reload, check the new value, and make your change again.

**A cell is unticked but the role still has the item**

The cell is shaded: the item comes from an imported role or an index wildcard,
not from an entry on the role itself. Hover over the cell to see which.

**A capability shows as shaded rather than ticked**

Splunk reports a capability a role also gets from an imported role under the
imported role only. The role has the capability either way.

**An index is missing from the list**

The list is what the search head knows. If your indexes are defined only on the
indexers, type the name into "Add a column by name" to add its column.

**Getting more detail**

Errors and every role edit are written to
`$SPLUNK_HOME/var/log/splunk/easyadmin.log`, which is indexed into `_internal`.
