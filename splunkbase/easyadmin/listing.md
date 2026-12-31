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

Last reviewed against app version 1.54.2.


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

Easy Admin is an administration app for Splunk Enterprise and Splunk Cloud
Platform that makes bulk changes to settings quick and visible.

The situation it addresses is a familiar one. Splunk's role editor works one
role at a time, so finding which roles can search an index means opening each
role in turn, and granting a new index to ten roles means ten edit-and-save
round trips. Nothing shows the whole picture, so access tends to be copied from
a similar role and reviewed rarely.

The app has five pages.

Role management shows every role in one place, split into tabs that follow
Splunk's own role editor and change only what it can. Indexes, capabilities and
inherited roles are grids of checkboxes, with a shaded box for what a role gets
through another role or an index wildcard. The other settings are editable
fields, and one role's value, newly typed or already saved, can be copied to
the roles you tick.
Change as much as you need and save it all at once. Roles can also be created,
cloned and deleted.

User management does the same for users: a grid of users against roles, and a
table of each user's full name, email, time zone, default app and last sign-in,
with actions to unlock an account and to require a new password.

Index management lists indexes with their type, app, size, event count and event
times, and edits six settings in bulk: retention, the total, home and cold size
limits, bucket size and hot buckets. The review warns when lowering a limit
could delete older data. Indexes can also be created and cloned.

App management shows apps as boxes holding their knowledge objects. Drag objects
between apps, or select several and move, copy, re-permission, disable, enable
or delete them, then apply the changes together. Apps can be created and cloned.
Its Configuration precedence tab shows which app and folder each setting comes
from, and where they set the same setting differently.

Recent changes lists what was changed through the app, newest first: who made
each change, on which page, what it was and whether Splunk applied it.

Changes are staged, and written only when you save or apply them. The app gives
nobody extra permissions: it writes as the signed-in user, so Splunk enforces
that user's own capabilities. It runs on the search head only, collects no data,
and needs no configuration.


===============================================================================
SHORT DESCRIPTION  (plain text, max 380 characters)
===============================================================================

Form guidance: "Provide a short overview of your app to display near the title
of the app listing and on the app card. If left empty, Splunkbase displays your
Summary instead." Must stand alone beside the title.

-------------------------------------------------------------------------------

Bulk changes to Splunk roles, users, indexes, apps and knowledge objects. See
roles and users as grids of checkboxes, drag knowledge objects between apps,
find where apps set the same setting differently, and review what was changed.
Runs with the signed-in user's own permissions.


===============================================================================
DETAILS  (Markdown)
===============================================================================

**Easy Admin** is an administration app for Splunk, with five pages:

- **Role management**: every role's configuration in one place, split into tabs.
- **User management**: every user against every role, and each user's settings.
- **Index management**: indexes and six of their settings, edited in bulk.
- **App management**: apps and their knowledge objects, with a **Configuration
  precedence** tab that shows where each setting comes from.
- **Recent changes**: what was changed through the other pages, who made each
  change and whether Splunk applied it.

## Role management

Open **Easy Admin > Role management**. Every tab lists the roles down the side.
The tabs match Splunk Web's own role editor (Settings > Roles), and the app
changes only what that editor can.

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

| Control | What it does |
| --- | --- |
| **Show** | On a tab with several attributes, switches between them. Unsaved changes on all of them are kept. |
| **Filter roles** | Shows only the roles whose name contains the text, ignoring case, on every tab. It is one filter for the whole page: the text and the narrowing stay as you move between tabs. It applies after a short pause in typing, and the field keeps focus and the cursor meanwhile. Pending changes on a hidden role are kept and still counted in **Save**. |
| **Filter columns** | On a checkbox tab, narrows the columns to names containing the text. Each tab keeps its own. |
| Hide boxes | Hide rows or columns with no ticks, internal indexes (ticked at first) and disabled indexes. A row or column with an unsaved change stays on show. |
| Tick box in a column or row header | Ticks or unticks the whole column or row shown, as a staged change. |
| Tick box beside a role, and **Copy to N selected** | On **Providers**, **Restrictions** and **Resources**, tick roles (one selection for the three tabs), then set a value on one, or click into one a role already has, and press the button under it: the value is staged for each of the others. An empty, inherited or unusable saved value offers no button. Only the value set on that role is copied, never an imported one. A role staged for deletion cannot be ticked. A role that **Filter roles** hides is not changed, nor is a default app your account cannot change, nor an empty provider list on a new role that is not a clone; the page says so. |
| **Add a column by name** | Adds a column for a name no role holds yet, such as an index wildcard or an index that exists only on your indexers. |
| User count after a role's name | How many users hold the role directly; hover to see who. A count above 0 opens **User management** on those users. Needs `edit_user`. |
| **New role...**, **Clone...**, **Delete...** | Create, clone or delete a role: see below. |
| **Save N change(s)** | Opens a list of every pending change, on every tab, each with its own x. Apply there submits them all in one request. |
| **Show inheritance in CSV** | Whether the CSV marks what a role gets from an imported role or a wildcard. On by default; kept while the page is open. |
| **Export CSV** | Downloads the open tab as a CSV file with one row per role. Reads **Export filtered CSV** while a filter is in use or a hide box has hidden something. See "Exporting a tab to CSV". |
| **Discard changes** | Drops all pending changes. |
| **x** beside a changed settings field | Discards that one change and keeps the others. |
| **Reload** | Fetches the current state again. Pending changes are kept; ticks beside roles are cleared. |

The app follows the light or dark theme chosen in your Splunk account
preferences. With Default System Theme, the choice an account that never picked
a theme has, it follows the light or dark setting of your operating system or
browser.

The review warns you when a save changes a role you hold yourself.

### Creating, cloning and deleting roles

A new, cloned or deleted role is staged like any other change, and nothing
reaches Splunk until you save. A clone starts with the ticks and settings set on
the source role itself.

**Delete...** first says who holds the role, which roles import it and which
objects and apps you can see name it in their permissions. Roles Splunk ships
have no **Delete...**. Deletion is refused for a role you hold, for a role that
is a user's only role (Splunk would delete that user too), to an account without
`edit_user`, and, for an account limited to its grantable roles, for any other
role. Splunk was observed to give no way back from a deleted role.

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
  For a role that, as saved, imports no role the cell is empty.
  A list, such as several providers, is written as one cell with the values
  separated by commas.
- Every tab has a `user count` column after `role`: how many users hold the role
  directly, or `not shown` when your account cannot list users.
- The file holds the **saved** state. Unsaved changes are left out and the page
  says how many.
- The export follows the filters and hide boxes: only the roles and, on checkbox
  tabs, the columns they leave are exported. The button then reads **Export
  filtered CSV**. Columns added by name are not exported.
- Values with commas or quotes are quoted as CSV requires. The file is UTF-8
  and starts with a byte order mark.

### Reading a checkbox

- **Ticked** - the item is listed on the role itself. This is the only thing a
  save changes.
- **Shaded** - the role already has the item without listing it, through an
  imported role, a chain of imported roles, or an index wildcard. Hover for the
  reason; a line above the grid also shows it for the box the keyboard is on, or
  for a cell you click or tap beside its box. On Indexes and Capabilities the
  reason names the imported role that lists the item, the direct import it
  comes through, and how many more list it, for example
  `Inherited from imported role can_delete (through admin) and 1 other`. On the
  Inheritance tab, where the shaded item is a role, it names the role that
  imports it, for example
  `Inherited from imported role power (through analyst)`.
  Unticking cannot remove inherited access; change the role it comes from.
- **Outlined** - an unsaved change.

### Columns that are not known items

| Badge | Meaning |
| --- | --- |
| `wildcard` | An index pattern such as `*` or `_*`. As in Splunk itself, a pattern only matches internal indexes when it starts with an underscore. |
| `not known here` | A name with no matching index, capability or role on this instance. Common when indexes are defined only on the indexers, or after something is deleted. |
| `added here` | A column you added yourself, highlighted until a saved tick gives it to a role. **Reload** keeps it; refreshing the browser page loses it. |

### How a save is applied

- **Checkbox changes are deltas.** Each role is re-read immediately before it
  is written and only the items you changed are altered.
- **Settings are checked first.** A setting is written only if the role still
  has the value the page loaded; otherwise nothing on that role is written and
  the page says which setting changed.
- **One write per role**, however many tabs the changes were on, plus a second
  one for a changed default app.
- New roles are created first and deletions are made last.
- **Not atomic across roles.** Every role is attempted; any that Splunk refuses
  are listed with its reason and stay marked as unsaved.
- **Effective immediately**, as with any role edit.
- A malformed request is rejected whole and changes nothing.

## User management

Open **Easy Admin > User management**. The **Roles** tab has a checkbox for
every user and role; a user's last role cannot be unticked. A shaded box is a
role the user gets through another one, and its reason names the role that
imports it. The shading follows unsaved ticks: it shows what each user will have
after Save. The **Settings** tab
has each user's full name, email, time zone, default app and last sign-in, an
**Unlock** box on locked-out users and a **Require a new password** box. A value
can be copied from one user, newly typed or already saved, to the users you
tick; a badly formed time
zone or email address is marked at the field and is not saved or copied. Where Splunk does not tell
your account a user's time zone and default app (seen for an account with `edit_user` but not
`admin_all_objects`, on 10.6.1), those two cells read `not reported` and cannot be changed. A filter keeps the
users who have not signed in for a number of days. Everything staged is saved at
once. It needs the `edit_user` capability to save, cannot create or delete users
or set passwords, and lists any user that is not a native Splunk user read-only.

Click a user's name to see what they can search and do through all their roles, including
unsaved role changes.

**Export CSV** on either tab saves it as `easyadmin-users-` followed by the tab
name and the date, with one row per user. It is built in the page, holds the
saved state only (unsaved changes are left out and counted), follows the page's
filters, and is open to read-only users.

- **Roles**: one column per role. `X` means the user holds the role directly,
  and with **Show inheritance in CSV** on, `I` means it is inherited through the
  saved roles. Where unsaved ticks make the page's shading differ from that, the
  message after the export says in how many cells.
- **Settings**: `realname`, `email`, `tz`, `defaultApp`, `last_successful_login`
  (a UTC time, `never` or `not reported`) and `locked_out`. With
  **Show inheritance in CSV** on, `defaultApp (from roles)` holds the app the
  user's saved roles give, also for a user with an app of their own (blank if one
  of that user's roles is not in the page's role list, or while Splunk still runs
  the previous version of the app's endpoint). Where Splunk does not report a
  user's time zone and default app to your account, `tz` and `defaultApp` read
  `not reported` (they were blank before 1.61.0) and
  `defaultApp (from roles)` is blank: the app they get is not known. Before 1.54.1, `defaultApp (from roles)` held the
  user's own app for users with one: a script that wants the app a user gets should
  read `defaultApp` first, and this column when `defaultApp` is blank.

## Index management

Open **Easy Admin > Index management**. One row per index your account can see,
with six editable settings: **Retention (seconds)**, **Max total size (MB)**,
**Max home size (MB)**, **Max cold size (MB)**, **Max bucket size** and **Max
hot buckets**, followed by the index's type, app, size, events, event times and
paths. Splunk applies the six settings without a restart.

- Change many fields, or copy one index's value, newly typed or already saved,
  to the indexes you tick,
  then review and apply. A value the page does not accept is marked as you type
  and blocks **Save**.
- A change that lowers retention, total size or cold size carries a warning in
  the review: Splunk may freeze older data, which deletes it unless the index has
  a frozen archive.
- **New index...** and **Clone...** stage a new index. A clone takes the source's
  type and six settings, not its paths or data.
- Boxes hide internal (ticked at first), disabled and read-only indexes, and
  **Export CSV** saves the rows shown.

Saving needs `indexes_edit`; without it the page is read-only. Creating an index
also needs an enabled app you can write to. The page does not delete or disable
an index.

## App management

Open **Easy Admin > App management**. Every app is a box that lists its knowledge
objects, among them reports and alerts, dashboards, macros, event types, tags,
field extractions, lookups and data models; the **Types** menu adds the
administrator's types. Splunk's built-in apps (Search & Reporting and Enterprise
Security aside) and apps with no matching object are hidden at first.

- **Find** objects by name, type, owner, sharing or enabled state, in boxes or
  in a sortable table of up to 1000 rows. Accounts with `edit_user` and
  `admin_all_objects` can list the objects whose owner no longer exists (Splunk
  does not list a deleted user's private objects).
- **Change** them: drag objects onto another app, or tick several and use
  **To app...** (move or copy), **Edit permissions**, **Disable**, **Enable** or
  **Delete**. An object's panel shows its settings and edits them for most kinds
  of object. **Clone in this app** there makes a second report, dashboard, macro
  or one of several other kinds beside the first.
- **Apps**: **New app...** and **Clone...** stage a new app (they need
  `admin_all_objects` or `edit_local_apps`), and **Permissions...** changes who
  may read and write an app, where Splunk lets your account.
- **Apply** writes the staged changes after a confirmation. Each object is
  re-read just before it is changed, and anything Splunk refuses is listed with
  its reason and stays staged.
- **Export...** downloads an app as a `.spl` or `.tgz` package, or selected
  objects as a `.zip` (needs `admin_all_objects`). `passwords.conf` is never
  included, but passwords and keys written in other settings are, so treat a
  download as sensitive.

The page never restarts Splunk.

### Configuration precedence

The **Configuration precedence** tab answers "which app's setting wins?". Pick a
configuration file, such as `props.conf`: each stanza with a setting that has
different values in different places is listed, with every place the setting is
set, highest priority first. Like `splunk btool`, it reads the `default` and
`local` folders of every app and `etc/system`.

The order shown is Splunk's global one. Settings used at search time (field
extractions, lookups, event types and the like) are resolved per app instead, and
for those files the tab says so rather than claiming that one value is in effect
everywhere. Passwords, keys and tokens are recognised by the setting's name and
their values are not shown; a secret inside an ordinary-looking value, such as a
webhook URL, is shown. The tab is read-only and needs `admin_all_objects`.

## Recent changes

Open **Easy Admin > Recent changes** for the changes made through the app, newest
first: time, user, page, action, what was changed, whether Splunk applied it and
the details. Filter by time range (the last 7 days at first), user and action.

The page reads the app's log from the `_internal` index with your own search
permissions, so it needs a role that can search `_internal`, and it goes back as
far as that index keeps its events.

## Permissions and security

The app never elevates. Every write is made with the session of the user who is
logged in, so Splunk applies that user's own capabilities.

- Saving roles needs `edit_roles` or `edit_roles_grantable` (what `sc_admin` holds on
  Splunk Cloud Platform), saving users `edit_user`, and saving indexes
  `indexes_edit`. Without it, that page is read-only.
- On App management, what you can move, re-permission or delete is what Splunk
  lets your account do in **Settings > Knowledge**.
- Configuration precedence, exports of apps and objects, and editing an object's
  settings need `admin_all_objects`, because the files are read from disk
  without Splunk's per-object permissions.
- The app is visible to `admin` and `sc_admin` by default.
- Changes made through the app, and exports of apps and objects, are logged on
  the search head with the user and what was changed or how much was exported:

```spl
index=_internal source=*easyadmin.log
```

## Limitations

- The index list is what the search head knows. Where indexes are defined only
  on indexers, add columns by name.
- Roles Splunk ships (any role in a default authorize.conf) cannot be deleted
  here; deletion was tried on Splunk Enterprise 10.6.1 only.
- Role attributes the role editor does not offer, such as
  `srchIndexesDisallowed` or the KV store deny lists, are not edited here.
- Users cannot be created or deleted here, and passwords cannot be set.
- Index management does not edit the paths or type of an existing index. It was
  not tried on an indexer cluster or on Splunk Cloud Platform, where Splunk may
  refuse an index edit or a create.
- Objects in an app's `default` folder cannot be moved or deleted; copy them
  instead. Alert actions, and tags shared with all apps, cannot be copied.
- Field extractions, field aliases, calculated fields, automatic lookups, source
  type renaming, lookup table files, alert actions, data models, navigation menus
  and prebuilt panels cannot be disabled or enabled here, nor can a dashboard in
  an app's `default` folder.
- A local setting cannot be deleted here.
- Apps cannot be deleted here. Creating and cloning apps use Splunk's `apps/local`
  endpoint, which Splunk's REST reference says is not available on Splunk Cloud
  Platform, so expect Splunk to refuse there.

## Compatibility

- Splunk Enterprise 9.3 or later, including 10.x, and Splunk Cloud Platform.
  Tested on Splunk Enterprise 10.6.1 only; the role tabs match its role editor.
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
or configuration to migrate. Some upgrades add an endpoint: if a page then
reports that its endpoint was not found, restart Splunk once.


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

**After saving, some roles "still show as unsaved"**

Those roles were not fully saved, and the message beside each says why: Splunk's own
reason, or a check the app made first (see the next entry). An account that holds
only `edit_roles_grantable`, for example, is limited by Splunk in which roles and
values it may grant. The other roles in the same save were still applied.

**"Changed elsewhere since the page loaded"**

Someone changed that setting on the role after you opened the page. Nothing on
that role was written. Reload, check the new value, and make your change again.

**A cell is unticked but the role still has the item**

The cell is shaded: the item comes from an imported role or an index wildcard,
not from an entry on the role itself. Hover over the cell, or click in it
beside the box, to see which role or wildcard.

**A capability shows as shaded rather than ticked**

Splunk reports a capability a role also gets from an imported role under the
imported role only. The role has the capability either way.

**An index is missing from the list**

The list is what the search head knows. If your indexes are defined only on the
indexers, type the name into "Add a column by name" to add its column.

**An app or object is missing on App management**

Splunk's built-in apps, apps with no matching object and the administrator's
object types are not shown at first. Tick "Show Splunk's built-in apps", untick
"Hide apps with no matching objects", or add the type from the Types menu.

**Recent changes explains what is missing instead of listing changes**

Your roles cannot search the `_internal` index. An administrator can add it to
the searchable indexes of one of your roles.

**Getting more detail**

Errors and changes made through the app are written to
`$SPLUNK_HOME/var/log/splunk/easyadmin.log`, which is indexed into `_internal`.
