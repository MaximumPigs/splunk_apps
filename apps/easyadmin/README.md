# MaximumPigs Easy Admin App

App ID `easyadmin`. An administration page for Splunk Enterprise and Splunk
Cloud Platform that makes bulk changes to settings quick and visible.

It has five pages:

- **Role management** shows every role's configuration in one place, split
  into tabs. Every tab lists the roles down the side. Change as many cells as
  you like, on as many tabs as you like (or set a setting on one role, or pick a
  role that already has it, and copy it to the roles you tick), then save them all
  at once. Roles can be created, cloned and deleted in the same way.
- **User management** shows every user against every role as checkboxes, and a
  table of their other settings (full name, email, time zone, default app),
  with an unlock and a require-a-new-password action for each user. Change
  any number of cells (or copy one user's setting to the users you tick), then save them all
  at once. See [User management](#user-management).
- **Index management** lists every index with its type, app, size, event count and
  event times, and lets you change six of its settings (retention, total, home and
  cold size limits, bucket size, hot buckets) in bulk: change any number of fields
  (or copy one index's setting to the indexes you tick), review them, then save them all at once. It also creates and clones indexes. See
  [Index management](#index-management).
- **App management** shows every app as a box holding its knowledge objects.
  Drag objects between apps, or select several and move, copy, re-permission,
  disable, enable or delete them, then apply all the changes at once; not every
  object allows every action. Create a new app, or clone one with copies of its
  objects, in the same way. An account with `admin_all_objects` can also export
  the objects it selects. A second tab,
  **Configuration precedence**, shows like btool which file every setting
  comes from and where apps set the same setting differently. See
  [App management](#app-management) and
  [Configuration precedence](#configuration-precedence).
- **Recent changes** lists what was changed through the other pages, newest
  first: who made each change, on which page, what it was and whether Splunk
  applied it. See [Recent changes](#recent-changes).

## The problem

Splunk's own role editor works one role at a time. Answering "which roles can
search this index?" or "who holds this capability?" means opening every role,
and granting a new index to ten roles means ten edit-and-save round trips.
Nothing shows the whole picture.

## The tabs

The app changes exactly what Splunk Web's own role editor (**Settings >
Roles**, then a role's name) can change, and nothing more. Its tabs follow
the editor's: each attribute below was matched to the editor's control on
Splunk Enterprise 10.6.1.

Column names on the checkbox tabs are drawn at an angle, rising to the right, so
each column stays one checkbox wide; hover a header for its full name. The grid
lines either side of a name lean at the same angle, so each name is written
between its own two lines.

| Tab | Columns | Role attributes | Editor tab and control |
| --- | --- | --- | --- |
| **Indexes** | every index, one checkbox each | `srchIndexesAllowed`, `srchIndexesDefault` | Indexes: *Included*, *Default* (and its wildcard box) |
| **Capabilities** | every capability Splunk defines, one checkbox each | `capabilities` | Capabilities |
| **Inheritance** | every role, one checkbox each | `imported_roles` | Inheritance |
| **Providers** | one field per setting | `srchFederatedProvidersAllowed`, `srchFederatedProvidersDefault` | Providers: *Included*, *Default* (and its wildcard box) |
| **Restrictions** | one field | `srchFilter` | Restrictions: *Search filter* |
| **Resources** | one field per setting | `defaultApp`, `cumulativeSrchJobsQuota`, `cumulativeRTSrchJobsQuota`, `srchJobsQuota`, `rtSrchJobsQuota`, `srchTimeWin`, `srchTimeEarliest`, `srchDiskQuota` | Resources: *Default app*, *Standard* and *Real-time role search limit*, *Standard* and *Real-time user search limit*, *Role search time window limit*, *earliest searchable event time*, *Disk space limit* |

Role attributes Splunk's REST API accepts but the editor does not offer are
neither shown nor accepted: `srchIndexesDisallowed`, `deleteIndexesAllowed`,
`grantable_roles`, `queuedSearchQuota`, `srchMinScheduleInterval`,
`srchAllowAdvancedCron`, `federatedProviders`, `fieldFilterExemption` and the
KV store deny lists. Each column header shows the attribute's name as well as
its label, so you can look it up in `authorize.conf`.

A tab with several attributes has a **Show** selector to switch between them.
A tab with unsaved changes shows how many on its label.

## Using the page

Open **Easy Admin > Role management**.

| Control | What it does |
| --- | --- |
| **The user count after a role's name** | How many users hold the role **directly**, as `0 users`, `1 user` or `12 users`; a user who has it only through an imported role is not counted. Hover a count to see who: the first 50 names, then `and N more`. A count above 0 is a link that opens **User management** on those users (see "User management"). `0 users` is plain text, because there would be nothing to open. It is on every tab. A role you have staged with **New role** or **Clone** has none until it is saved. The count needs `edit_user` (see "Permissions and security"): without it every row reads `users not shown`, with the reason on hover. If Splunk refuses to list the users, the page still loads, the rows read `users not shown` and one line says why. |
| **Filter roles** | Shows only the roles whose name contains the text, ignoring case, on every tab. Put a name in double quotes (`"power"`) to show only the role with exactly that name, ignoring case, as on User management; with no such role the page says `No role is called "power".` The review's `hidden by filter` tags, the export and the notes after staging a role follow the same rule. It is one filter for the whole page: the text and the narrowing stay as you move between tabs. It applies after a short pause in typing, and the field keeps focus and the cursor meanwhile. Pending changes on a hidden role are kept and still counted in **Save**, and the review lists them tagged `hidden by filter`. |
| **Filter columns** | On a checkbox tab, narrows the columns to names containing the text. Each tab keeps its own. Like **Filter roles** it applies after a short pause in typing, and the field keeps focus and the cursor meanwhile. When a filter leaves nothing, the page names the text: `No roles match "abc".`, `No columns match "abc".`, or both in one line. |
| **Hide rows with no ticks** | Unticked at first; not remembered between visits. On a checkbox tab, hides every role with no tick in the columns shown. A role with an unsaved change on the tab stays on show, so a row does not vanish while you untick its last box; a tick added and then removed again is no change, and the row hides at the next redraw. When the box hides something, a line beside the boxes says how many (`Hidden: 3 row(s) with no ticks.`). |
| **Hide columns with no ticks** | Unticked at first; not remembered between visits. On a checkbox tab, hides every column that none of the roles shown ticks. A column with an unsaved change, and a column added by name, stay on show. |
| **Hide internal indexes** | Ticked at first; not remembered between visits. Drawn only on a tab that has internal indexes (the Indexes tab). Hides the indexes Splunk marks as internal, those whose name starts with an underscore such as `_internal`; a wildcard such as `_*` is a grant, not an index, and stays. A column with an unsaved change stays on show. Untick it to tick or untick `_internal` and the others. |
| **Hide disabled indexes** | Unticked at first; not remembered between visits. Drawn only on a tab that has a disabled index (the Indexes tab). Hides the index columns tagged **disabled** (Splunk is not indexing into them), ticked or not. A column with an unsaved change stays on show, and one that is also internal is counted under **Hide internal indexes**. The line beside the boxes says how many (`Hidden: 1 disabled index column(s).`); when the boxes leave no column, the grid names the boxes to untick. |
| **The tick box in a column or row header** | On a checkbox tab, the box in a column's header ticks that column for every role shown, and the box in a role's name ticks every column shown for that role. If they are all ticked already, it unticks them. It is half-ticked when only some are ticked. It follows **Filter roles**, **Filter columns** and the hide boxes above, so roles and columns that are hidden are not touched, and the change is staged like any other until you save. On the Inheritance tab a role's own column is left out. It is disabled on a read-only page. |
| **The tick box beside a role** (Providers, Restrictions, Resources) | Selects the role for **Copy to N selected** (see [below](#copying-a-value-to-selected-roles)). The box in the header selects every role shown, except those staged for deletion. Not shown on a read-only page. |
| **Add a column by name** | On a checkbox tab, adds a column for a name no role holds yet, such as a wildcard (`web_*`) or an index that exists only on your indexers. Each added column shows an **x** before its name; see below. |
| **New role...** | Opens a small form to stage a new role. See "Creating and cloning roles". Not shown on a read-only page. |
| **Clone...** (beside a role's name) | Opens the same form to stage a role that starts from that role's own ticks and settings. Not shown on a read-only page. |
| **Delete...** (beside **Clone...**) | Opens a panel that says who holds the role, which roles import it and which objects name it in their permissions, and stages its deletion. Only a role defined here (not one Splunk ships) has it. When Splunk would be left with a user who has no role, or the deletion could lock you out, it is shown but disabled, with the reason as its hover text: see "Deleting roles". Not shown on a read-only page. |
| **will be deleted** and its **x** (after a staged role's name) | A role staged for deletion has its name struck through and this text badge. The **x** undoes the staging. Its row and, on the Inheritance tab, its column cannot be ticked. |
| **Save N change(s)** | Opens **Review changes**, a list of every pending change on every tab. Nothing is sent until you press **Apply** there, which submits them all in one request. A staged new role, and a staged deletion, count as one change each. See "Reviewing changes before saving". |
| **Show inheritance in CSV** | Whether the CSV marks what a role gets from an imported role or a wildcard. On by default; kept while the page is open. |
| **Export CSV** | Downloads the open tab as a CSV file with one row per role. Reads **Export filtered CSV** while a filter is in use or one of the hide boxes has hidden something (so at first, on the Indexes tab). See "Exporting a tab to CSV". |
| **Discard changes** | Drops all pending changes, on every tab, any added columns, every staged new role and every staged deletion. |
| **x** on a staged new role's name | Drops that role, every change staged for it and every staged tick that makes another role import it (after a confirmation when there are any). |
| **x** beside a changed settings field | Discards that one change and puts back the value the page loaded; the other changes stay. |
| **x** before the name of an added column | Removes that added column and every unsaved tick in it, under every attribute of the tab (on the Indexes tab, both Included and Default); the other changes and columns stay. A line says how many ticks went with it. |
| A changed tick box | Click the box again: a box put back to its saved state is no longer a change. |
| **Reload** | Fetches the current state again. Pending changes are kept; the ticks beside roles on the settings tabs are cleared. If the page cannot load at all, it shows Splunk's reason and a **Try again** button in place of the toolbar. If the roles cannot be read again after a save, the message keeps what the save did and adds that the table may show values from before it. |

The app follows the theme set in your Splunk account preferences: **Light**,
**Dark** or **Default System Theme**. With **Default System Theme**, which is
also what an account that has never chosen a theme has, the app takes the light
or dark setting of your operating system or browser, as Splunk's own pages do
(observed on Splunk 10.6.1.1). Classic dashboards do not pick any of this up on
their own, so when Splunk draws the page in the other theme, the page reloads
itself once with `?theme=light` or `?theme=dark` in the address. It checks your
preference first and reloads *before* it loads any data, so the data is fetched
once, in that theme. If the operating system's setting changes while a page is
open, the page keeps its theme, so that nothing you have not saved is lost, and
takes the new one when it is next loaded.

The links between the app's own pages carry the same `?theme=` as well: the
five pages in Splunk's app bar, the app title and, on Role management, a
role's "N users" link to User management. Moving between pages therefore opens
each one in your theme straight away, with no reload (the first page you move to
after the operating system's setting has changed reloads once). A link is
updated as the page loads and again when you point at it, focus it or click it,
because Splunk redraws its app bar. Links to other apps and to Splunk's own
pages are left alone, and so are all links when the app cannot tell which theme
you want: your preference cannot be read or holds some other value, or the
browser does not say which setting to follow.

The first page you open from outside the app (the Apps menu, the launcher or a
bookmark without `?theme=`) can still show Splunk's own loading screen in the
other theme for about a second and a half before it switches. Splunk draws
that screen before any of the app's files are loaded, so the app cannot hide
it (observed on Splunk 10.6.1.1). A bookmark whose address has `?theme=` naming
your theme opens straight in it.

If a script the page needs does not load (an interrupted download, say), the
page does not stay on "Loading...". Role, User, Index and App management each
show a red alert, "... management could not start", naming the script and asking
you to reload. The alert is dark on a dark page and light on a light one, as Splunk
drew it, even though the script that would switch the page to your theme is the
one that failed.

The review warns you when the save changes a role you hold yourself,
since removing capabilities from your own roles can lock you out of the page.

### Reviewing changes before saving

**Save N change(s)** on Role management and User management opens a **Review
changes** panel over the right of the page, on a dimmed backdrop, instead of a
browser confirmation box. Nothing is sent until you press **Apply N change(s)**
in it.

- The panel opens with the question the old confirmation asked, such as `Apply 14
  change(s) to 6 role(s)?`, then its notes: the warning when you change a role
  (or, on User management, your own account) you hold yourself, in the error
  colours; a setting that cannot be saved as typed and is left out; and, on Role
  management, a New role or Clone form that is still open and so is not staged.
  On Role management a change to saved roles also says who it reaches, in one note: `Takes
  effect immediately for the users holding these roles directly: "power" (12 users), "user" (0
  users).` The numbers are the counts beside the role names, so only direct holders; a second
  note, `Roles that import these roles pass the change on to their own users too: "admin".`, names
  the roles that import a changed role, directly or through another, without a number (a role
  deleted in the same save is not named: it passes nothing on). A new
  role, which nobody holds yet, and a staged deletion, whose line already says who holds the
  role, are not counted. When your account cannot list users the note says so and gives the
  reason instead of a number. These are notes, not lines, so they have no **x**.
  A deletion reads in the question too: `Create 1 new role(s), apply 4 change(s) to 2
  role(s) and delete 1 role(s)?`.
- Below that is one line for every pending change, grouped under the role (or
  user) it belongs to, roles in name order and each role's lines in tab order. A
  line says where (`Indexes / Included`), the item, and old then new: `unticked ->
  ticked` for a box, the saved value then the new one for a setting (`(empty)` for
  no value; an empty **Default app** reads `(not set)` on Role management and
  `(role default)` on User management). A
  staged new role reads `Create role`, or `Create role, copy of power`. On User
  management **Unlock** and **Require a new password** are lines with no old and
  new value. No password is ever shown: the page never handles one.
- A change on a role, user or column that **Filter roles**, **Filter columns** or
  **Filter users** hides carries a `hidden by filter` tag. Its hover text says it is
  still saved. This is how you see what a filter is keeping out of sight.
- A value over 60 characters is cut with an ellipsis. Hovering it, or tabbing to
  it, shows all of it, wrapped, in a box that scrolls, so a 4,096-character value
  cannot push the rest of the list away.
- The **x** at the end of a line undoes that one change as unticking the box or
  the **x** in the grid would: the cell loses its outline, a setting shows its
  saved value again, and the tab counts, **Save** and **Apply** drop at once.
  Focus moves to the next line's **x**. Discarding the last line closes the panel,
  sends nothing and says `Nothing left to save: every change was discarded.`
  The **x** on a new role's line acts like the **x** on its row, including the
  question when other staged ticks make another role import it. On User
  management a user must keep one role, as in the grid: when you tick one role
  and untick the others, the **x** on the ticked role is disabled (its hover text
  says `A user must keep at least one role.`) and the line names the untick to
  discard first.
- **Keep editing**, **Escape**, or a click on the backdrop closes the panel and
  keeps everything staged; focus returns to **Save**. While it is open **Tab**
  and **Shift+Tab** stay inside it.
- **Apply** sends what is staged at that moment, so a line you discarded is not
  in it. A save over the 16 MB size limit is still refused when you press **Save**,
  before the panel opens.
- On User management, opening the review closes an open effective-access panel:
  both use the same place on the right.

### Exporting a tab to CSV

**Export CSV** saves the open tab as a CSV file with one row per role. It is
built in the page: nothing is sent to the server, and read-only users can use
it too. The file is named `easyadmin-roles-<tab>-<date>.csv`; on the Indexes tab
the name also holds the attribute chosen in **Show**, and only that attribute
is exported.

- **Checkbox tabs** (Indexes, Capabilities, Inheritance): one column per item.
  A cell says `X` where the box is ticked (the item is listed on the role).
  With **Show inheritance in CSV** on, a shaded cell says `I` (inherited).
  Anything else is blank. The file holds what Splunk has saved, while the
  page's shading follows unsaved changes: when an unsaved change (an import
  ticked on the Inheritance tab, say) shades exported cells differently, the
  message after the export says how many.
- **Settings tabs** (Providers, Restrictions, Resources): one column per
  attribute, holding the value set on the role itself. With **Show
  inheritance in CSV** on, each attribute is followed by an
  `<attribute> (imported)` column holding what the imported roles provide.
  For a role that, as saved, imports no role the cell is empty, so a `0` or
  `-1` in that column comes from an imported role. A list, such as several
  providers, is written as one cell with the values separated by commas. These
  columns hold the saved values too: when unsaved changes make an `imported`
  line differ from the file, or take a line away, the message after the export
  says how many. A role's first import counts even where its line shows `0` or
  `-1`, because the cell is still empty.
- Every tab has a `user count` column after `role`: how many users hold the role
  directly, or `not shown` when your account cannot list users.
- The file holds the **saved** state. Unsaved changes are left out and the page
  says how many.
- The export follows the filters: only the roles matching **Filter roles** (a
  name in double quotes is exactly that role, and the page says so), on
  every tab, and on checkbox tabs only the columns matching **Filter columns**.
  It also follows the hide boxes: what they hide is not in the file, and
  the page says how many roles or columns each left out (for example `7
  internal index column(s) were left out.`). The button then reads **Export
  filtered CSV**. Columns added by name are not exported.
- Values with commas or quotes are quoted as CSV requires. The file is UTF-8
  and starts with a byte order mark.

### Reading a checkbox

Above each grid a key shows a sample of every cell look that tab can have,
each with a short label ("Ticked: on the role", "Shaded: inherited",
"Outlined: unsaved", "Amber: added here"). The samples are drawn with the
grid's own styles, so they match the cells in both themes; they cannot be
ticked. Someone who cannot edit sees only the first two, because no unsaved
change can exist for them. The rest of the explanation is under **How this
page works**, a disclosure that is closed each time the page is opened. Once
opened it stays open while the page redraws (switching tabs, saving), and
closes again on the next visit. The text below says the same in full.

- **Ticked** means the item is listed on the role itself. This is the only
  thing a save changes.
- **Shaded** means the role already has the item without listing it. It comes
  from an imported role, at any depth of the inheritance chain, or from a
  wildcard (on the Indexes tab). Hover over the cell for the reason. A shaded
  box, and a locked one (see below), also has the cell's hover text as its
  accessible description, for screen readers. Unticking cannot remove inherited
  access: change the role it comes from, or what the role imports.
- **Which imported role the reason names.** On the Indexes and Capabilities
  tabs it names a role that lists the item itself, which is where to take it
  away:
  - `Inherited from imported role power`: the role imports `power`, which lists
    the item.
  - `Inherited from imported role can_delete (through admin)`: the role does not
    import `can_delete` itself; it gets it by importing `admin`.
  - `Inherited from imported role power and 2 others`: two more roles it
    reaches through its imports list the item too, so taking it from `power`
    alone leaves it. A role imported directly is named before one further up,
    and of the direct imports the first by name.
  - `Matched by wildcard web* inherited from imported role power`, with the same
    route and count. The count is of the roles that list `web*`; another
    wildcard may cover the index too, and is named once `web*` is gone.

  Roles your account cannot see are neither named nor counted.
- **Which role a shaded role box names.** On the Inheritance tab, and on the
  boxes of User management, the shaded item is a role, and the reason names the
  role that imports it, which is where to take it away. Say `lead` imports
  `analyst`, `analyst` imports `power` and `power` imports `user`:
  - On `lead`'s row of the Inheritance tab, the `power` box reads
    `Inherited from imported role analyst` and the `user` box
    `Inherited from imported role power (through analyst)`.
  - On User management, for a user who holds `lead`, the `analyst` box reads
    `Inherited from role lead` (the user holds `lead`, so it is not called
    imported) and the `user` box
    `Inherited from imported role power (through lead)`.

  `and 1 other` and `and N others` count the further roles reached that import
  the shaded role too. As above, a role imported (or held by the user) directly
  is named before one further up, and of those the first by name.
- **The reason on screen.** A line above each checkbox grid gives a shaded or
  locked cell's reason as `role / column: reason`, in the words of its hover
  text, for the box the keyboard is on and for a cell you click or tap. On a page
  you can edit, a click on a box still ticks or unticks it, so to read without
  changing anything click in the cell beside the box. The line is empty for a
  cell with nothing to say and when focus leaves the grid. It keeps its height,
  so the grid does not move; a long name or reason is cut with an ellipsis (the
  hover text has it in full), and in a window 900 px wide or less the cell's name
  and the reason take a row each.
- **Shading follows unsaved changes.** It shows what the role will have after
  Save, not what is saved. Untick an entry a role lists itself and also gets
  through an imported role, and the box stays shaded and outlined: the role
  keeps it. Tick or untick an import, a capability or an index on a role, and
  every row that imports it (through any number of roles) is shaded again at
  once; stage a role's deletion, and the rows that imported it stop shading
  what came through it. The reason changes with it: it names the role that will
  give the item after Save. A ticked box is never shaded. A role the account cannot see adds nothing to the shading,
  as on the Inheritance tab and in User management.
- **Outlined** means an unsaved change.
- **Shaded cells in a bulk tick.** A header box ticks shaded cells like any other, which lists them on the role itself
  (except capabilities, see below).
- **Highlighted column** (amber, with an `added here` badge) is a column you
  added by name that no role has yet. It stays highlighted, across **Reload**
  and across a save that does not give it to a role, until a save ticks it for
  a role (then it is an ordinary column), its **x** removes it, or **Discard changes** removes every added column.

Splunk lists a capability a role also gets from an imported role only under
the imported role, so such a capability shows as shaded rather than ticked,
even if it was set on the role too. The same goes along a chain of imports: the
reason names the role Splunk lists the capability under, not one in between that
had it set as well. Two things follow, both seen on Splunk 10.6.1:

- A role that held the capability before it imported the named role still has it
  set, out of sight. Take it away from the named role, and after the save Splunk
  lists it on the role that held it before: check that role too.
- Ticking a capability the role already inherits has no lasting effect: Splunk
  does not store it, and the cell is shaded again after the save.

**The column under the pointer.** On a checkbox tab, pointing at a box lights
its whole column as well as its row, so a box far down a long grid can be
traced back to its angled name without following the diagonal by eye. The
column takes the same tint as the row, and its header (the slanted strip and
the tick-all box) takes it too, with the name underlined, which is the cue that
still shows where a browser drops background colours. In the light theme the tint is
a cool grey, dark enough to see on the white grid; it is not blue, which is the
shaded cells' colour. Shaded cells and an added
column's amber cells keep their own look (each has a hover shade of its own, as under
the row tint), and an outlined cell keeps its outline. Moving to a box with the
keyboard lights its column in the same way. While a box has focus and the
pointer is over another column, the pointer's column is shown, and the focused
box's column comes back when the pointer leaves the grid. Pointing at a role's
name, at the corner or outside the grid lights no column, and the settings tabs
(Providers, Restrictions, Resources) are not affected. The same applies to the
Roles tab of User management.

**Moving with the keyboard.** Each checkbox tab is one stop in the Tab order:
**Tab** goes into the grid on one box (the first role's first box the first time,
and afterwards the one you last held), and the next **Tab** leaves it for the
next control on the page; **Shift+Tab** comes back to the same box. Inside the
grid the **arrow keys** move to the next box in that direction, and they stop at
the edges rather than wrapping. **Home** and **End** go to the first and last
control of the row, and **Ctrl+Home** and **Ctrl+End** to the first role's first
box and the last role's last box. **Space** ticks or unticks the box as a click
does. The row's own controls and the column header's are on the arrow keys too,
in the order they are drawn: the row's tick-all box, then **Clone...** (or the
**x** on a role staged as new), then the boxes; and in the header row an added
column's **x** and then its tick-all box. Up from the first role reaches the
column's tick-all box. A box that is locked on a page you can edit (by a staged
role deletion, or because it is a user's last role) is dimmed and
`aria-disabled`: the arrow keys still reach it, Space or a click changes nothing, and the line above
the grid says why. The arrow keys skip a box that is disabled, as every box is on
a read-only page or in the row of a user you cannot change. When the grid
is drawn again (a filter, **Reload**, switching to another tab and back)
the Tab stop stays on the same role and column if they are still shown, and
otherwise goes back to the first box; each tab and attribute remembers its own
place. The table is a labelled grid ("Capabilities for each role"), and each box
is labelled "role / column". The settings tabs
(Providers, Restrictions, Resources) keep the normal Tab order, because the
arrow keys already work inside their fields. The same applies to the Roles tab of
User management, where the user's name is the button in the row.

### Columns that are not known items

A role can hold entries that are not indexes, capabilities or roles on this
search head. They are shown as columns so that every entry on every role can
be seen and removed:

| Badge | Meaning |
| --- | --- |
| `wildcard` | A pattern such as `*` or `_*`. As in Splunk itself, a pattern only matches internal indexes when it starts with an underscore. |
| `not known here` | A name this instance has no index, capability or role for. Common when indexes are defined only on the indexers, or after something is deleted. |
| `added here` | A column you added with **Add a column by name**, highlighted until it is saved. Saving a tick in it makes it an ordinary column; its **x** or **Discard changes** removes it; **Reload** keeps it; refreshing the browser page loses it. |

### Settings tabs

Each field holds the value set on the role itself. Beneath it, **imported**
shows what the role's imported roles provide, where there is something (see
"Imported values" below). List settings are edited comma-separated. The two time fields accept negative
numbers, since Splunk uses `-1` for "unset" (a stock `user` role has
`srchTimeWin = -1`). The four search job limits and the disk space limit take
`0` or more: splunkd refuses a negative one, `-0` included, and refuses that
role's whole update with it. The editor shows the time window and earliest event
time as drop-down lists; here they are typed as a number of seconds. As the
editor says, a search job limit of `0` means no limit.

A field you have changed is outlined and shows a small **x** beside it (**How
this page works** says so). On these tabs the key shows an `imported` sample and
an outlined sample, and the tab's value note (the search job limit note on
Resources, "Lists are comma-separated." where a field takes a list) stays in
view beside it rather than behind the disclosure. Pressing the **x** puts that field back to the value the
page loaded and leaves every other change, on this tab and the others, as it
was; the **Save** count and the tab counts drop by one. Tick boxes on the
checkbox tabs have no **x**: untick the box to undo it. The change is
registered when you leave the field (Tab or a click elsewhere), so the **x**
appears then, not on each keystroke.

**Imported values.** Only a role that imports a role has `imported` lines. With
nothing unsaved, each line and its hover text are exactly what Splunk reports for
the role. For a role that imports no role Splunk still reports `0` for the
search and disk limits and `-1` for the two times, but those get no line: beside
the note that a search job limit of `0` means no limit, one would read as if the
role inherited unlimited searches. A `0` or `-1` under a role that does import
one comes from the import. The lines follow unsaved changes: ticking or
unticking an import (on this role or on one it imports), staging a deletion,
**New role** or **Clone**, and typing a value on an imported role all change them
at once to what Splunk will report after **Save**, and hovering a changed line
also gives the value of the saved line, if there was one. Unticking a role's last
import, or staging the deletion of the only role it imports, takes its lines
away. A role staged for deletion shows none, and a new role shows none until it
imports a role.

What Splunk reports, over every role reached through imports at any depth and
never the role itself (seen on Splunk 10.6.1):

| Setting | The `imported` value |
| --- | --- |
| User and real-time user search limits, disk space limit | The highest value; `0` when any of them is `0`. |
| Role search time window limit | The highest value above `0`; `-1` when any of them is `0` or none is above it. |
| Earliest searchable event time | The value of the imported role that comes **last by name**, not the highest; `-1` when that is `0` or negative. It repeats Splunk's report: the limit a user is held to differs (see "A user's effective access"). |
| Search filter | The different filters that are not empty, sorted and joined with ` OR `. |
| Federated providers | Every provider any of them lists, sorted. |
| Default app, standard and real-time role search limits | Splunk reports none, so there is no line. |

Where unsaved changes affect a value that cannot be worked out, the page says so
instead of guessing:
`imported (may change on Save): 3`, where `3` is the saved value, or
`imported: not known until you save` when there is no saved line. That happens
when the role imports a new role whose limits or providers Splunk will choose
(its filter is known: it has none) or a role your account cannot see. Before
using a rule the page also checks it against what Splunk reports for your saved
roles; on a Splunk that combines that setting otherwise it says the same.

**Default app.** On the Resources tab a role's **Default app** is a list, not free text:
`(not set)`, then the apps your account can see, sorted ignoring case, disabled and hidden apps
included (splunkd accepted both as a role's default app). Pick one to stage it; pick the saved
one again, or press the **x**, to undo it. A saved value that is not in the
list (an app since removed, or one whose permissions hide it from your account, which the list
leaves out) shows as `<name> (not found)` with a note saying so. It is kept as it is and
changes only if you pick another app; the not-found choice stays in the list so you can pick it
back. A clone does not copy a default app that is not in your list, and says so when you stage
it. The endpoint refuses any other name with HTTP 400 for the whole save, before anything is
written (`Change 2: default app "x" for role r is not an app your account can see.`); the match
is exact, so `Search` is refused as splunkd refuses it. Before this, splunkd refused such a name
(`Cannot set default app to 'x': app does not exist`) for that role alone, so its other changes
were lost while other roles were written. A default app equal to the value the page loaded is
not checked, since it writes nothing, and an empty one is always accepted. A save with no
default app change does not list the apps. If Splunk does not list the apps when the page loads,
the page says so, offers only each role's saved value and calls none of them not found; reload
to choose another.

A role's default app is kept in Splunk's user preferences (the `user-prefs` app), and only some
accounts can write it. On the instance this was observed on (Splunk Enterprise 10.6.1) an
account that holds `edit_roles` but not `admin` is refused with HTTP 403 (`cannot write:
/nobody/user-prefs/user-prefs/role_<name>`), while `admin`, and an account that holds
`admin_all_objects` or imports `admin`, can write it. The page asks Splunk for each role's
answer (`can_write` of its user-prefs object, for your own session) and, where Splunk says you
cannot, shows the **Default app** list **disabled**, with the saved app still selected and a
note under it: *Only roles that can write user preferences (admin) can change a role's default
app.* The role names come from Splunk's own permissions for the object, so the page follows
what Splunk reports, not a fixed role (Splunk Cloud's `sc_admin` was not observed). The role's
other settings stay editable. A role with no default app has no such object, so its list stays
enabled; if a save is then refused, the result says why (below). If Splunk cannot list the
objects when the page loads, nothing is locked, the page says nothing and the reason shows when
a save is refused. A clone does not copy a default app you cannot change, and says so when you
stage it (`Its default app, "<name>", is not copied: only roles that can write user preferences
(admin) can change a role's default app.`). A default app you staged that a reload then finds
locked is dropped, with a line saying so.

**A refused default app does not lose the role's other changes.** Splunk was observed to write
the other attributes of a request and then answer 403 for the default app, so the page used to
report the whole role as not saved while its other changes were in fact saved. The default app
is now written in a request of its own, after the rest. When it is refused the role's result
reads `<role>: Saved, except its default app: only roles that can write user preferences
(admin) can change a role's default app.`, or `Not saved: ...` when the default app was all
that was staged; where Splunk's permissions for the object cannot be read it keeps Splunk's
reason (`Splunk refused it for your account (...)`). The role's other changes are applied, the
default app stays staged unless the reload finds it locked, and other roles in the save are
written as before.

**Values that cannot be saved.** Easy Admin saves at most 4,096 characters in one setting
value, and at most 1,000 values in a list. A whole number must also be digits
(with a leading minus sign where the field may be negative; spaces around it
and leading zeros are fine), must not be negative in a limit field, and must
lie between -9,007,199,254,740,991 and 9,007,199,254,740,991: above 9,007,199,254,740,992
splunkd did not read a value back as written (9,007,199,254,740,993 came back
as 9,007,199,254,740,992), and that is also the largest number a browser holds
exactly. Each is marked as you type, with a note that says what is wrong
(`Cannot be negative. Enter 0 or more.`, `Not a whole number. ...`, `Too large
to save. ...`). An empty field, or a lone minus sign, is not marked while you
type, since `-1` starts that way; it is judged when you leave the field. Text
put back to the value the page loaded is neither marked nor held back. A text or whole-number value over
4,096 characters (counted as characters, so 4,096 emoji fit; spaces around the
text do not count) is marked as you type or paste it, with a note under the
field that says how long it is and what the limit is. A list is checked as it
would be saved: repeats and empty entries are dropped first, then it is marked
when it has more than 1,000 values, or when one value is over 4,096 characters
(the note then gives that value's length). The text stays in the field,
including across a tab change, **Reload** and a save of other changes, but it
is not counted in **Save** or the tab counts, and the review says
`1 setting cannot be saved as typed and is not included:` and names each
value left out. The **x** beside it puts the saved value back, as does
**Discard changes**; shortening the text stages it like any other edit. This is
Easy Admin's limit, not Splunk's: in a test, splunkd stored a 4,097-character
search filter. The endpoint refuses a longer value with HTTP 400, for the whole
save, before anything is written. The same goes for a whole number that is not
digits, a negative limit and a number outside the range above (`Change 2:
srchJobsQuota must be 0 or more.`, `... must be at most 9007199254740991.`,
`... must be at least -9007199254740991.`): HTTP 400, nothing written, also not
the other changes in the request. Before this, a negative limit reached
splunkd, which refused that role's whole update after other roles were already
written. The endpoint refuses a name or value holding half of a character that
needs two parts, such as a cut-off emoji, the same way, the value the page
loaded included (`Change 5: srchFilter for role power contains a character that
is not valid text.`). In a search filter or a list the page does not mark it as
you type, so you first see that message after **Save**.

### Copying a value to selected roles

To give several roles the same setting on **Providers**, **Restrictions** or **Resources**, copy it from
one role. Tick the box at the left of each role that should get it (the box in the header ticks every
role shown; it is half-ticked when only some are ticked, and ticking it when every one is ticked clears
them). The three tabs share one selection, because their rows are the same roles. **Indexes**,
**Capabilities** and **Inheritance** have no such boxes.

Then pick what to copy. Either way a button reading **Copy to N selected** shows under the field, where N
is the number of ticked roles shown that the copy can reach, not counting the role it is under:

- **A new value:** set it on one role and leave the field. The button stays under it.
- **A value a role already has:** click into that field, or Tab to it. The button shows while the field or
  the button has focus and goes when you move on. Tab from the field reaches it, and Enter presses it.
  When it goes because you clicked something else, its row keeps its height until the pointer leaves
  what you clicked, so nothing moves under it.

Press it and the same value is staged for each of the ticked roles. Each is an ordinary unsaved change: its cell is outlined with its own x, **Save** counts it and
the review lists it. Nothing is sent until you press **Apply**.

- The button appears only under a value you have staged and the page accepts, or under the saved value of
  the field that has focus. A field showing refused text and a **Default app** that is not an app your
  account can see have none, and there is none when no other ticked role can get the value.
- A field you have not changed offers nothing when there is no saved value to give (an empty field,
  **(not set)**, a value shown only on the `imported` line, or the values a role staged with **Clone...**
  starts with), when Easy Admin would refuse its value on another role (too long, or a number outside
  the range it saves), when it is a **Default app** and Splunk did not list the apps, or when you cannot
  edit it.
- Only the value set on the role itself is copied, never what its `imported` line shows.
- A role staged for deletion has a disabled box (hover it for why) and loses its tick; undoing the
  deletion does not bring the tick back. A role staged with **New role** or **Clone** can be ticked and
  can receive a copy, and a value you type on it can be copied.
- Two kinds of ticked role are left out of N, and the message after the copy says so: for
  **Default app**, a role whose default app your account cannot change; and for an empty list of
  providers, a new role that is not a clone, because Splunk gives a new role every provider (`*`) and
  an empty field on it is not sent.
- To clear a setting on several roles, empty the **Search filter** or choose **(not set)** for **Default
  app** on one of them and copy that: once staged, it is a value like any other.
- The message says what was done, for example "Copied Standard user search limit 5 to 2 selected roles."
  A role that already holds that value gets nothing staged, and the line says so ("1 already holds it, so
  nothing was staged for it."). A ticked role that **Filter roles** hides is not counted and not changed;
  the line says how many. The line goes as soon as you change what is staged. A value longer than 60
  characters is cut with an ellipsis in it.
- If a ticked role already had a different staged value or refused text in that field, the copied value
  replaces it.
- The ticks last until you press **Reload** or leave the page, and are never stored. **Discard changes**,
  a save and a change of tab keep them for the roles still listed.

### Creating and cloning roles

**New role...** and **Clone...** stage a role like every other change: nothing reaches Splunk
until **Save**. A staged role is a row in the grid on every tab, with a dashed outline and a
`new` badge (`new, copy of analyst` for a clone), so it is not told by colour alone.

- **The name** is checked as you type, and **Stage role** stays disabled until it is
  usable. A name is lower-case letters, digits, `_`, `-` and `.`, starting with a letter or
  digit, at most 100 characters. The page says which rule a name breaks, and refuses a name
  that already exists (ignoring case) or is already staged. Splunk itself accepts more
  (observed on 10.6.1: spaces, commas, slashes, accents and names of thousands of
  characters, and it quietly saves capitals as lower case), but such names break lists and
  paths, and `Analyst` turning into `analyst` is a surprise, so this page takes the plain
  subset. Splunk still refuses `:` and `;` itself.
- **A new role** gets what Splunk gives every new role: on 10.6.1 the capabilities
  `edit_own_objects`, `list_all_objects`, `run_collect`, `run_mcollect` and
  `schedule_rtsearch`, and its usual limits. What you tick and type before saving is added
  to those. Splunk gives the page no defaults before the role exists, so the setting
  fields of a new role start empty with the hint `Splunk default`; an empty field is not
  sent. The one exception is the default app: when Splunk gives a new role a default app that a
  deleted role of the same name left in user preferences and you staged none, Easy Admin clears it
  after the create (see "Deleting roles"), so a role made with **Default app** `(not set)` has
  none.
- **A clone** starts with the ticks and settings set on the source role itself, on every
  tab, shown as unsaved changes you can edit before saving. Inherited values are not
  copied: the clone imports the same roles, and its row shades what they give, with the
  same reason on hover as its source's row, so you can see everything the clone will have
  before you save. The shading follows what is staged for the clone: untick one of its
  imports and what came through that import stops being shaded in the clone's row, while the
  source's row keeps it. A clone does not import a role that is staged for deletion. A
  role staged with **New role** has no shaded cells until you tick an import for it; its row
  then shades what that import gives. Unsaved changes to the source are not copied
  either, and the form says how many there are. Every setting the clone shows is written, so
  an emptied list means none. The five capabilities Splunk adds to every new role are
  removed again when the source does not hold them (the stock `power` and `admin` roles do
  not), so a clone is not more permissive than its source. If that second step fails the role exists
  with the five defaults still on it, and the result says so (`Created, but not everything was
  saved: ...`): check it on **Settings > Roles**.
- **Attributes the page does not show** are copied unchanged where the source sets them:
  `srchIndexesDisallowed`, `deleteIndexesAllowed`, `grantable_roles`, `queuedSearchQuota`,
  `srchMinScheduleInterval`, `srchAllowAdvancedCron`, the three KV store
  `kvstore_*.deny_list` lists, `federatedProviders` and `fieldFilterExemption`. The server
  reads them from the source at the moment you save; the browser never sends them. If
  Splunk refuses one for your account, the whole clone is refused rather than made more
  permissive: a user who holds only `edit_roles_grantable` was refused the clone of a role
  with `srchIndexesDisallowed=_audit` with Splunk's `[HTTP 403] Client is not authorized to
  perform requested action`, and no role was created.
  The message lists the copied attributes that can be the cause first (there,
  `srchIndexesDisallowed=_audit`), then, under "which every new role already has", the copied
  values Splunk gives every new role (`queuedSearchQuota=0`, `srchMinScheduleInterval=0`,
  `srchAllowAdvancedCron=1`), so you know which attribute to ask about. If every copied value is
  one of those, they are all listed together as the attributes.
- **A staged role can be imported** by an existing role, or import another staged role, in
  the same save: it appears as a column on the Inheritance tab, marked `new role`.
  On the settings tabs the `imported` lines of both sides follow (see "Settings tabs").
- **Export CSV** never contains a staged role, and its message says how many unsaved
  changes were left out. **Hide rows with no ticks** never hides a staged role.
- Create and clone use your own session, so Splunk's own checks decide: a user with
  `edit_roles_grantable` can create what its grantable roles allow and no more.

### Deleting roles

**Delete...** beside **Clone...** stages the deletion of a role. Like every other change it
reaches Splunk only when you **Save** and **Apply**, and it is applied last, after creates and
edits. Splunk was observed on 10.6.1 to give no way back (see "What Splunk does" below), so the
page asks first, looks at what the role touches, and refuses what would lock someone out.

- **Which roles.** A role that is defined here: a custom role, or a clone made on this page.
  A built-in role, one that has a `[role_<name>]` stanza in `etc/system/default/authorize.conf` or
  in any app's `default/authorize.conf` (`admin`, `power`, `user`, `can_delete`,
  `splunk-system-role`, the `data_management_*` roles and so on), has no **Delete...** button.
  Splunk reports `removable: false` for every role, built-in or not, and the stanza's own
  `removable` flag is readable only with the `admin` role (all observed on 10.6.1), so the app
  reads the default `authorize.conf` files, read-only, to tell them apart. It sends the page only
  a yes or no for each role you already see. If it cannot read
  `etc/system/default/authorize.conf` the page still loads, but every **Delete...** is disabled
  with `Easy Admin could not read Splunk's default authorize.conf, so it cannot tell built-in
  roles from your own.` What Splunk does when it is asked to delete a role from a default file was
  **not tried** (it was not safe to try on a real built-in role), so nothing here says. The page
  never sends one.
- **The panel**, titled `Delete role <name>?`, opens where the New role form does and takes
  focus. It lists, each list cut at 20 names and then `and N more`:
  - `Users who hold it directly (N):` and their names (they lose the role at Save and keep their
    other roles), or `No user holds it directly.`
  - `Roles that import it (N):` and their names (they stop inheriting from it at Save), or
    `No role imports it.`
  - `Objects and apps whose permissions name it:`, each as `Search macro "m" in "search" (read,
    write)` or `App "search" (read)`, or `No object or app you can see names it in its
    permissions.`, or `Could not check the objects' permissions: <Splunk's reason>.` It reads
    them from App management's own list with your session once each time the panel opens, so only
    objects your account can see are listed, and a name only counts when it is the role's exact name
    in a read or write list, not `*`. A line says that Splunk does not remove the name from
    their permissions.
  - When the role has unsaved changes, or unsaved ticks make another role import it, a line says
    how many staging discards, and after **Stage deletion** the message says how many of each were
    discarded.

  **Stage deletion** stages it; **Cancel** and **Escape** close the panel and stage nothing, and
  focus goes back to the role's **Delete...**.
- **A staged deletion** keeps its row in place, with its name struck through, a `will be deleted`
  badge and an **x** (`Undo the deletion of <name>`). Its setting fields are disabled. Its tick boxes,
  and its column on the Inheritance tab, are locked: dimmed, still reached by the arrow keys, and the
  line above the grid (or the hover text) says why they cannot be changed.
  **Discard changes** drops it. **Review changes** has a `Delete role` line under the role, with
  what the panel said (`Held by 3 users directly; imported by 1 role; named in the permissions
  of 4 objects.`), and an **x** that undoes it.
- **Renaming** is a clone and a delete in one save: the clone reads its source before the
  deletion. Whatever imported the old role still has `importRoles` on it (see below), so it
  is not carried over.
- **When Delete is refused.** The button stays on the page, dimmed and `aria-disabled` (the arrow
  keys still reach it); activating it, or hovering it, says why:
  - `You hold <name> yourself. Deleting it could lock you out.` For a role you hold, or
    `You hold <name> through <role>. ...` when you hold it through an imported role.
  - `<N> user(s) hold only <name> (<names>). Splunk deletes a user whose last role is deleted,
    and creating the role again does not bring them back. Give them another role on User
    management first.`
  - `Deleting a role needs the edit_user capability, so the page can check that no user is left
    without a role.` (your account cannot list users).
  - `Your account cannot delete roles: it needs the edit_roles or edit_roles_grantable
    capability.` Only a hand-made request can meet this one: the page shows no **Delete...** to
    such an account.
  - `<name> is not one of the roles you may grant.` For an account that holds
    `edit_roles_grantable` but not `edit_roles`: it may delete only the roles in the
    `grantable_roles` of a role it holds, directly or through imports. Splunk itself was observed
    to delete a role outside that list for such an account, so the page is stricter than Splunk.
- **The server checks again at Save**, with fresh reads, and never trusts the page. A request made
  by hand that deletes a built-in role, a role you hold, a user's only role, a role without
  `edit_user`, or (for a limited admin) one outside its grantable roles gets `<name>: Not
  deleted: <reason>`, Splunk is not asked, and the role and its users are unchanged. A role
  that is deleted elsewhere in the meantime reads `Not deleted: Splunk has no role named
  <name>; it may have been deleted elsewhere.` When two roles are deleted together and that would
  leave a user with none, the second is refused. There is no transaction in Splunk, so a user given
  that last role between the check and the delete cannot be protected.
- **The role's default app goes with it.** Splunk keeps a role's default app in its user
  preferences (the `user-prefs` app), where deleting the role leaves it, and gives it to a role
  later created with the same name (see "What Splunk does" below). After deleting a role the page
  removes that role's preferences entry, with your own session, and the result says how it went:
  - Removed: the success message gains one line, `Also removed the default app saved for 1
    deleted role.` (or `for 2 deleted roles.`, and so on), which counts the roles and names none.
    A role that had no default app reads as before. The whole `[role_<name>]` entry goes, so
    anything else set there for that role goes with it.
  - Your account cannot write user preferences: the role **is** still deleted and counted as
    deleted. The message turns from a success into an information box, with `<role>: Deleted,
    but its default app ("<app>") is still in Splunk's user preferences: only roles that can
    write user preferences (admin) can remove it. A new role named "<role>" would start with it,
    so check its default app if you create one.` This is about a role created elsewhere (in Settings
    or through REST), or here by an account that cannot clear it (see below).
  - Splunk refuses to remove it: the same, with `Splunk did not remove it (<Splunk's reason>)`
    as the reason.
  - The entry cannot be read: `<role>: Deleted, but Easy Admin could not check whether Splunk
    still keeps its default app (<Splunk's reason>). If it does, a new role named "<role>" would
    start with it, so check its default app if you create one.`

  If another role in the same save fails, these lines follow the failures in the error box.
  Only the roles deleted by this save are cleaned up: preferences left by roles deleted earlier
  or elsewhere stay, because your account may not see every role that exists. The role's one
  `deleted` line in the app's log also says what happened to the default app.
- **A role created here under such a name does not start with the old default app.** After the
  create, Easy Admin reads the role back. When it has a default app and you staged none (or staged
  `(not set)`), it is cleared with a write of its own, for a clone as well as a new role: the role
  then has none, and the users who hold it get Splunk's system default. The result is the usual
  `created`, with no extra line; the app's log has one `role=<role> updated {"defaultApp": ""}` line
  that ends `(default app "<app>" kept in user preferences from an earlier role of this name,
  cleared)`, which Recent changes shows as an applied role edit. A default app you staged is
  written as chosen, with no clearing first. When your account cannot write user preferences, the
  role is still created and the result is an error: `<role>: Created, but it starts with the default
  app "<app>", which Splunk's user preferences kept from an earlier role named "<role>", and it
  could not be cleared: only roles that can write user preferences (admin) can change a role's
  default app.` (another refusal gives Splunk's own reason there). Ask someone who can write them
  to change it. The app's log then has a `role=<role> default app not saved: ...` line that ends
  `(default app "<app>" kept in user preferences from an earlier role of this name, not cleared)`. If finishing the role fails first, the message ends `It also starts with the
  default app "<app>", ...; it was not cleared.` and no default app is written. The app's name is
  cut to 80 characters in these messages.
- **When Splunk answers an error to the delete.** Splunk was observed to answer HTTP 400
  (`got request for grantable roles of non-existing role=<name>`) to a user who deleted their
  own last role, and the role *was* deleted (and, as below, the user with it). So after any error
  the page's server reads the role again: if it is gone, it counts as deleted, and Splunk's message
  goes to the log; if it is still there, the role stays staged and the result lists Splunk's reason.
- **On the next load**, a staged deletion of a role that no longer exists, or that can no longer
  be deleted (one of the refusals above now applies), is dropped with a line that says why.

#### What Splunk does (observed on 10.6.1)

- A role deleted with users, importers, a `grantable_roles` entry and a macro's permissions that
  name it answers 200. Afterwards the role is 404 (a second delete answers 404 `Could not
  delete role that does not exist: <name>`).
- **A user who held it and another role** keeps the other role. Creating the role again does not
  give it back.
- **A user whose only role is deleted is deleted too**: their account is 404, and signing in fails
  (HTTP 401). Creating the role again does not bring the account back. This is why the page
  refuses a role that is a user's only role.
- **A role that imports it** stops importing it: its `imported_roles` no longer lists it, though its
  `authorize.conf` stanza still has `importRoles = <name>`. After the role was created again the
  importing role's `imported_roles` stayed empty (read straight away; not checked after a restart).
- **Its default app stays in user preferences.** The `[role_<name>]` object of the `user-prefs`
  app is still there after the role is deleted, and a role created again with that name, with no
  default app given, has the old one. An account that holds `edit_roles` and `edit_user` but not
  `admin_all_objects` can delete the role and read the object, and is refused with HTTP 403 when
  it deletes it. The page removes the object where it can (above). Writing an empty default app to
  the role created again clears it: the role then reads `defaultApp` empty, the object keeps no
  `default_namespace`, and a user who holds the role has `defaultAppSourceRole = system`. An
  account that cannot write user preferences is refused that write with HTTP 403.
- **`grantable_roles` of other roles, and the read and write permissions of objects, keep
  the name.** Nothing is edited for you: apart from the role's own default app, Easy Admin
  deletes the role and nothing else. On App
  management, the **Edit permissions** panel of an object that still names a deleted role lists it
  as an ordinary row at the end of the role list, with its **Read** and **Write** boxes ticked and
  nothing to say that the role no longer exists.
- Tried on 10.6.1 only, not on 9.3 or on Splunk Cloud (where `sc_admin` holds
  `edit_roles_grantable` and so is limited to its grantable roles).

## How a save is applied

- **Checkbox changes are deltas.** Each role is re-read immediately before it
  is written and only the items you changed are altered, so an item someone
  else added since you loaded the page is kept.
- **Settings changes are checked first.** A setting is written only if the
  role still has the value the page loaded. If someone changed it in the
  meantime, nothing on that role is written and the page says which setting
  changed; reload and decide again.
- **New roles are created first**, one request each, then finished, then the existing
  roles are changed. A role created with `capabilities` set still gets Splunk's five defaults,
  so a clone's capability list is then set to exactly what was staged. Existing roles can
  import a new role, and a new role can import another, in the same save.
- **A role that cannot be created gets none of its staged changes.** If Splunk refuses the
  create (for example HTTP 409 `Role 'x' already exists. Keeping original role`, when a
  role you cannot see holds the name), nothing staged for that name is written to the role that
  has it, and an existing role that would import it is not written either. The result lists
  `x: Not created: <Splunk's reason>`; the other roles are still attempted. A refused
  create leaves no role behind, with one exception that is why a **default app** is never sent
  in the create: Splunk was observed to answer a create that carried a default app with HTTP 403
  (for an account that cannot write user preferences) and still make the role. The default app
  is written afterwards, and a refusal of it is reported as `Created, but its default app was
  not saved: ...` (the role exists and nothing is sent again). A new role has no object to read
  the permission from, so its list is always enabled; if finishing the role fails first, its
  default app is not attempted. The same refusal can come on the clear of a default app left by a
  deleted role of the same name, and is reported as `Created, but it starts with the default app
  ...` (see "Deleting roles"). When Splunk answers a **clone** with HTTP 403 (a user who holds only
  `edit_roles_grantable` cannot set a hidden attribute such as `srchIndexesDisallowed=_audit`), the
  message names the attributes the clone copied from its source with their values (long ones
  shortened), says the clone is not created without them because it would be more permissive than
  its source, suggests asking someone with `edit_roles` or creating a new role and granting what you
  can, and ends with `Splunk said:` and Splunk's own text. Nothing is sent again. A 403 on a plain
  new role, or on reading the source, keeps Splunk's text alone. A role that was created but not fully saved is listed as
  `Created, but not everything was saved: ...`.
- **Deletions come last**, one role at a time, after the creates and edits, and every check of
  "Deleting roles" is made again first. A refusal does not stop the others. Each deleted role's
  saved default app is then removed (see "Deleting roles"). A role deleted
  here can be cloned in the same save (the clone reads it first).
- **One write per role**, however many tabs the changes were on, plus a second request for a
  changed **default app**, written last (see Default app).
- **Size limits.** One save can send at most 16 MB, and one list setting (the
  Providers tab) takes at most 1000 values. The page refuses a larger save at
  the click on **Save changes**, before the review opens: it says "Nothing
  was saved" with the size, keeps your edits as unsaved, and the refusal goes as
  soon as you change what is staged. The endpoint refuses a larger body with HTTP
  413 and writes nothing.
- **Not atomic across roles.** Splunk has no transaction spanning roles. Every
  role is attempted; any that Splunk refuses are listed with Splunk's reason
  and stay marked as unsaved, while the others are applied.
- **Effective immediately**, as with any role edit, for every user holding the
  role. The count after the role's name says how many that is.
- A malformed request, or one naming an attribute the app does not edit, is
  rejected whole and changes nothing.

## User management

Open **Easy Admin > User management**. It has two tabs, and changes on both are
saved together with one **Save** (the same controls as Role management:
filters, **Reload**, **Discard changes**, the Save count, and the page follows
your Splunk theme). **Export CSV** saves the open tab as a file: see
[Exporting a tab to CSV](#exporting-a-users-tab-to-csv).

On both tabs the **User** column has a minimum width: a table too wide for the
page scrolls sideways inside its box instead of squeezing the names. A name too
long for the column wraps inside it, and hovering over the name shows it in full.

- **Roles** has the users down the side and every role across the top, one
  checkbox per cell. The role names are drawn at an angle, rising to the right,
  between grid lines that lean at the same angle. Pointing at a box, or moving to
  it with the keyboard, tints its column (header included, with the name
  underlined) as well as its row, as on Role management. The grid is one Tab stop
  and the arrow keys, Home, End, Ctrl+Home, Ctrl+End and Space work as described under
  "Moving with the keyboard" under [Reading a checkbox](#reading-a-checkbox) on Role management; the
  user's name button is in the row, before the row's boxes.
  A tick means the user holds the role directly. A shaded
  cell means the user has the role through another of their roles
  (hover for the reason, which is also the box's accessible description, for
  screen readers, and shows in the line above the grid). The reason names the
  role that imports it, so you know which role to change (see "Which role a
  shaded role box names" under [Reading a checkbox](#reading-a-checkbox)). The
  shading follows unsaved changes, as on Role management: it shows what the
  user will have after Save. Tick or untick a role and that user's row is
  shaded again at once, and the reason names the role that will give it. A
  role you untick that another of the user's roles brings is shaded and
  outlined. A ticked box is never shaded. A user's last ticked
  role cannot be unticked, because Splunk refuses a user with no role: its box is
  locked, the arrow keys still reach it, and the line says
  `A user must keep at least one role.` The key above the grid shows a sample of
  ticked, shaded and outlined cells, and a `read-only` sample when at least one
  listed user is read-only; "Click a user's name to see what they can search and
  do" and the rest of the wording are under **How this page works**, closed at
  first.
  The box in a role's column header ticks that role for every user shown, and
  the box beside a user's name ticks every role shown for that user; if they
  are all ticked already, it unticks them. Both follow the filters, and a user
  that cannot be edited is left alone. Unticking a column keeps each user's
  last role, and the page says how many users kept it (`1 user(s) kept <role>:
  a user must keep at least one role.`). Unticking a row keeps one role: the
  first, in column order, that the user held when the page loaded (`<user>
  keeps <role>: a user must keep at least one role.`). A tick box is staged
  like any other change until you save.
  Three boxes above the grid, all unticked at first and not remembered between
  visits, narrow it: **Hide rows with no ticks** hides users who hold none of
  the roles listed, **Hide columns with no ticks** hides roles that none of the
  users shown holds (for example after filtering to one user), and **Hide
  read-only users** hides the users tagged read-only (see "Users that sign in
  elsewhere"). A user or role with an unsaved change stays on show, and a line
  beside the boxes says how many were hidden. Only **Hide read-only users** is
  drawn on the Settings tab.
  **Filter roles** (next to **Filter users**, on this tab only) shows only the
  role columns whose name contains the text, ignoring case, as on Role
  management; the users listed do not change. Put a name in double quotes
  (`"power"`) to show only the role with exactly that name, ignoring case.
  Opening the page with `?role=<name>` in the address (the link from the count
  on Role management) fills **Filter roles** with the name in double quotes, ticks
  **Hide rows with no ticks** and opens the Roles tab, so the rows are the users
  the count counted; both stay editable, and an empty or malformed `role` is
  ignored. A name no role has says `No role is called "<name>".` It applies after a short pause
  in typing, its text is kept when you move to Settings and back, and with no
  match the grid says `No roles match "<text>".` The header tick boxes and the
  two hide boxes work on the columns it leaves, so filtering to one role and
  ticking **Hide rows with no ticks** lists the users who hold that role
  directly. An unsaved change on a role it hides is kept and still counted in
  **Save**, and listed in the review tagged `hidden by filter` (see "Reviewing
  changes before saving"), and a role it hides still counts towards "a user keeps
  at least one role".
- **Settings** has one row per user: **Full name**, **Email**, **Time zone**,
  **Default app** (a list of the installed apps; the first choice, "role
  default", leaves the choice to the user's roles and names the app they give:
  `(role default: launcher)`. For a user with an app of their own, Splunk reports
  that app as the default, so the page works the app out from the user's saved
  roles, as the access panel does, and names `launcher` when none of them sets
  one. The choice reads `(role default: not known)`, naming no app, when the page
  cannot tell it: for a user with an app of their own, if one of the user's own
  roles is not in the role list the page was given or the previous version of the
  app's endpoint is still running; and for a user Splunk reports an empty default
  app for), **Last sign-in**, **Locked
  out** and **Next sign-in**. **Last sign-in** is read-only: the date the user
  last signed in successfully, in your browser's time zone (`2026-12-14`), with the
  time and how long ago it was in its hover text. A native Splunk user who has
  not signed in successfully says `never`. `not reported` means Splunk gave no
  time for that user: it is shown for a user who does not sign in natively (SAML,
  LDAP) and has none, for a value that is not a time, and for every user when
  Splunk reports no sign-in time for anyone. Splunk's attribute is
  `last_successful_login`; the page never writes it.

**A time zone or default app your account is not told reads `not reported`.** An account whose role
imports `user` and adds `edit_user`, without `admin_all_objects`, was not given another user's time
zone or default app at all, and Splunk refused its changes to them. An account holding every
capability but `admin_all_objects` was treated the same (Splunk 10.6.1). For such a user both
**Settings** cells hold the words `not reported`, with no box, list, x or copy button. The hover text
says that Splunk does not report the setting to your account and, for a user you could otherwise
change, that changing it needs `admin_all_objects` too. Their **Full name** and **Email** can still be
changed. A value Splunk reports as empty is different, and looks like any other: an empty **Time
zone** box, and the "role default" choice. If Splunk stops reporting a setting between loading the
page and saving, nothing is saved for that user and the message says why; the page then drops your
change to that setting, naming it, and keeps your other changes.

**Not signed in for [ ] days**, next to **Filter users** on both tabs, keeps only the users
who have gone at least that many days without signing in; users who never have are
included. Leave it blank to show everyone. Type a whole number from 1 to 36,500; anything
else (`abc`, `0`, `1.5`) is not applied, and a note under the box says so
(`Not applied: enter a whole number of days from 1 to 36,500, such as 90.`). It applies after
the same short pause as **Filter users**, both must match, and its text is kept when you move
between tabs. The days are counted on the Splunk server's clock. Users whose last sign-in
Splunk does not report are left out and counted in the `Hidden:` line
(`Hidden: 1 user(s) whose last sign-in Splunk does not report.`), which is also shown on the
Settings tab. When Splunk reports no sign-in time for anyone, the box is disabled with a note
saying so. An unsaved change on a user the filter hides is kept, still counted in **Save**
and tagged `hidden by filter` in the review, as with **Filter users**.

Every staged change can be undone on its own where it is shown. A changed
settings field is outlined and has an **x** beside it, which puts the loaded
value back (the "role default" choice for a default app that was not set) and
leaves every other change as it was; the **x** appears when you leave the field,
and pressing it while you are still typing in that field works too. A staged
role tick is undone by clicking the box again, and **Unlock** or **Require a
new password** by unticking it.

What the page can change, and what it deliberately cannot:

| Control | What it writes | Notes |
| --- | --- | --- |
| *(tick box on Settings)* | Nothing by itself | Selects the user for **Copy to N selected** (see [below](#copying-a-setting-to-selected-users)). The box in the header selects every user shown that you can change. Only with `edit_user`: without it the column is not drawn. |
| Role checkboxes | `roles` | The whole list is written, built from the user's roles read again just before the write, so a role granted elsewhere in the meantime is kept. |
| Full name, Email, Time zone, Default app | `realname`, `email`, `tz`, `defaultApp` | Written only if the user still has the value the page loaded. Time zone and Default app cannot be changed where they read `not reported` (see above). An email must look like `name@host`, and a time zone must be a name such as `Europe/London`, capitals included (Splunk accepts anything in both, so the app checks them: see [Time zone and email](#time-zone-and-email)). |
| **Unlock** (shown only on a locked-out user) | `locked-out=0` | Splunk cannot be told to lock an account, so only unlocking is offered. |
| **Require a new password** | `force-change-pass=1` | A REST sign-in as the user is then refused with Splunk's message that a password change has been requested (Splunk Web's own change-password screen was not looked at). Splunk does not report that this is pending, so the box is clear again after a save. |

Creating and deleting users, and setting passwords, are not on the page: no
password is ever typed into it. Use **Settings > Users** for those.

### Time zone and email

The page checks both fields when you leave them, not while you first type. A value the app would
refuse is marked, with a note under the field: `Not a time zone name. Enter one such as
Europe/London, capitals included.` or `Not an email address. Enter one such as name@example.com.` It
is not staged or counted in **Save** or the tab counts, has no **Copy to N selected** button, and a
value you had staged earlier in that cell is dropped. When you save other changes, the review says
`1 setting cannot be saved as typed and is not included:` and names each value left out. Once a value
has been marked, the note follows your typing and goes as soon as the value is right. The text stays
in the field across a tab change, **Reload** and a save of other changes (after a **Reload** it is
checked again against what Splunk then holds). The **x** beside it puts the saved value back, as does
**Discard changes**.

An empty value is accepted (it clears the setting), and a badly formed value that Splunk already
holds is not marked while you leave it as it is. The endpoint checks both again on **Apply**, and one
bad value there refuses the whole save.

**Your own account.** You may change your own roles. The review before
a save then says "This changes the roles of your own account (name). Removing
roles can lock you out of this page and of Splunk administration." It is a
warning, not a block, as on Role management.

**Users that sign in elsewhere.** Only users Splunk reports with the type
`Splunk` can be edited. Any other user is listed read-only, with a "read-only"
badge and a second badge showing the type Splunk reports for the user (such as
`SAML`); hovering either gives the reason, and the app refuses a write to them
even if asked directly. This is meant for users whose roles come from group mappings (LDAP or
SAML), which must be changed there. The `type` values Splunk reports for such
users have not been observed (there is no LDAP or SAML on the instance this
app was tested on), so the app treats every type other than `Splunk` as
read-only rather than recognising them by name.

**Hide read-only users** sits with the other boxes above the grid, on both tabs, and is drawn only
when your account holds `edit_user` (without it every user is read-only, so the box would only
empty the page; the notice at the top already says so). It is unticked at first and not remembered
between visits, and it is one setting for the two tabs: tick it on Roles and it is ticked on
Settings. It hides the users tagged read-only, except a user with an unsaved change (this can
only happen after **Reload** shows a user as read-only that you had already edited). A line beside the
boxes counts them (`Hidden: 2 read-only user(s).`, after the counts of the other boxes). When it
leaves nobody to show, the grid says `Every user is read-only. Untick "Hide read-only users" to see
them.` (`Every user that matches is read-only.` while a filter is on). The CSV export follows
the box: the button reads **Export filtered CSV** and the page adds `2 read-only user(s) were
left out.`

The badges (these two, and "you" on your own account) sit on a line under the
user's name, so a long name does not push them out of the column.

### Copying a setting to selected users

To give several users the same **Full name**, **Email**, **Time zone** or **Default app**, copy it from one
user on the **Settings** tab. Tick the box at the left of each user who should get it (the box
in the header ticks every user shown that you can change; it is half-ticked when only some are ticked,
and ticking it when every one is ticked clears them).

Then either set the value on one user and leave the field, or, to copy a value a user already has, click
into that field (or Tab to it). A button reading **Copy to N selected** shows under the field, where N is
the number of ticked users who are shown and that you can change, not counting the user it is under and,
for **Time zone** and **Default app**, those whose setting reads `not reported`. Under
a value you have staged it stays; under a saved one it shows only while the field or the button has focus,
and when it goes because you clicked something else, its row keeps its height until the pointer leaves
what you clicked. Tab from the field reaches the button, and Enter presses it. Press it and the same value
is staged for each of the ticked users. Each is an ordinary unsaved change: its cell is outlined with its own x, **Save** counts it and
the review lists it. Nothing is sent until you press **Apply**.

- The box of a user you cannot change is disabled, and hovering it shows why. Without `edit_user` there
  are no boxes at all. The **Roles** tab has none: the box beside a name there ticks that user's roles.
- A field showing refused text has no button, and there is none when nothing else is ticked, or when
  the setting reads `not reported` for every other ticked user.
- A field you have not changed offers nothing when it is empty or **(role default)**, when you cannot
  change that user, when its value would be refused on another user (too long, a time zone or email
  address that is not well formed, or a control character), or when its **Default app** is not in the
  page's list of apps.
- To clear a setting on several users, empty **Full name**, **Email** or **Time zone**, or choose the "role
  default" of **Default app**, on one of them and copy that: once staged, it is a value like any other.
- Pressing the button says what it did, for example "Copied Time zone Europe/London to 2 selected
  users." A user who already holds that saved value gets nothing staged, and the line says so ("1 already
  holds it, so nothing was staged for it."). A ticked user that the filters hide is not counted and not
  changed; the line says how many. So is one whose setting reads `not reported` ("1 selected user was
  not changed: Splunk does not report this setting to your account."). The line goes as soon as you change what
  is staged. A value longer than 60 characters is cut with an ellipsis in that line.
- If a ticked user already had a different staged value or refused text in that field, the copied value
  replaces it.
- A badly formed time zone or email address is marked when you leave the field and has no button (see
  [Time zone and email](#time-zone-and-email)), so correct it before you copy it.
- The ticks last until you press **Reload** or leave the page, and are never stored. **Discard changes**,
  a save and a change of tab keep them for the users still listed and editable.

### A user's effective access

Click a user's name, on either tab, to open a read-only panel, **Effective access of
<user>**, with what the user ends up with through all their roles and the role each value comes
from (`from "analyst"`, or `from "user" (through "analyst")` for a role reached through an import).
These labels put role names in quotes; the entries of the lists themselves (roles, indexes,
capabilities) have none. It is the question behind most role edits, "what can this user actually
search?", answered for the user instead of one role at a time. **Close** or Escape closes it and
puts the focus back on the name; the name is a button, so Enter or Space opens it from the
keyboard. The toolbar makes room for the panel (seen in a window 1280 pixels wide).

The sections are:

- **Roles**: the roles the user holds (`held directly`), then the ones reached through imports
  (`through "<role>"`).
- **Searchable indexes** and **Default indexes**: the entries as the roles write them (`*`, `_*`,
  `main`), not expanded into every index that exists. `*` does not cover indexes that start with an
  underscore; `_*` does. **Not searchable** lists the disallowed entries, and an allowed or
  default entry a disallowed one covers is marked `not searchable: disallowed by "<role>"`.
- **Capabilities**, with a count in the heading.
- **Search filter**: with none on any role, the user's searches are not restricted by one.
  Otherwise the filters are listed with their role.
- **Limits**: **Standard user search limit**, **Real-time user search limit**, **Role search time
  window limit (seconds)** and **Earliest searchable event time (seconds)**, each as one value
  with the role it comes from, `No limit (0 on "<role>")` or `Unset`. Under **Per role**, **Disk
  space limit (MB)**, **Standard role search limit** and **Real-time role search limit** are
  listed one line per role, because how Splunk combines them across roles was not checked.
- **Default app**.

The panel follows the roles you have ticked but not saved. With the panel open, tick or untick a
role for that user (a cell or a header box) and it updates at once: it says `Includes unsaved role
changes: adds "<role>", "<role>"; removes "<role>".`, marks each value that only the change brings in
`(unsaved)`, strikes through what it takes away and says so in words, and shows `was` beside a
limit that changes. Undoing the tick, **Discard changes** or a save returns it
to the saved state.

It follows a **Default app** chosen on the Settings tab and not yet saved in the same way: the
**Default app** line reads `<app>, set on the user (overrides the roles) (unsaved; was <saved
line>)`, and the note adds `Includes an unsaved default app change: sets it to "<app>".` Choosing
the first choice (the role default) for a user who has an app of their own shows what their roles
give instead and says `Includes an unsaved default app change: clears the user's own, so their
roles decide.` With both a role and an app change the note carries both sentences, the role one
first. A change to the default app marks nothing in the role, index, capability or limit
sections. The field's **x**, choosing the saved value again, **Discard changes** or a save returns
the line to the saved state. If a reload no longer lists the user, the panel closes and the page says so.
Nothing is saved from the panel.

How Splunk combines a user's roles was observed on Splunk 10.6.1 with throwaway users who really
searched (the live tests repeat it), and the panel applies only these rules:

| What | How the roles combine |
| --- | --- |
| Search filter | Every filter on the user's roles and the roles they import is OR-ed. A role with no filter adds nothing: it does not lift the other roles' filters. With none anywhere the user is unfiltered. |
| Allowed and default indexes, capabilities | The union over the roles and the roles they import. |
| Disallowed indexes | An index a role disallows is removed even when another role allows it, wildcards included. |
| User and real-time search limits | The highest value; 0 means no limit and wins. A 0 on an imported role counted too (seen for the user search limit). |
| Time window and earliest event time | The highest set value; -1 (unset) is ignored, 0 means no limit and wins. Imported roles count. |
| Default app | Not inherited through imports. The user's own value wins, otherwise the first of the user's own roles, in name order, that sets one, otherwise `launcher`. |

The time limits are worked out from each role's own values over the whole import chain, not from
the `imported_` fields Splunk reports: Splunk's `imported_srchTimeEarliest` is the value of the
imported role that comes last by name, so a role that imports one role at 3600 and one at -1
reports -1 when the second sorts last, yet a user holding it was held to 3600 seconds.
With no unsaved role or default app change the default app shown is the one Splunk reports for the user.

The line reads `Not known: your account cannot see all that decides it`, naming no app, when the
page cannot tell which one the user gets: when Splunk reports no default app for the user (they may
have one of their own), and after a change of roles or a cleared default app when one of the roles
the user would hold is not in the role list the page was given. A default app set on the user, saved
where Splunk reports it or chosen on the Settings tab, is still named.

### Exporting a users tab to CSV

**Export CSV** saves the open tab as a CSV file with one row per user, named
`easyadmin-users-<tab>-<date>.csv`. It is built in the page: nothing is sent to
the server, and read-only users can use it too.

- **Roles**: one column per role. A cell says `X` where the user holds the role
  directly. With **Show inheritance in CSV** on (the default, kept while the
  page is open), a role the user gets through another of their saved roles
  says `I` (inherited): the cells shaded when the user has no unsaved change.
  Anything else is blank.
- **Settings**: one column each for `realname`, `email`, `tz` and `defaultApp`
  (the value set on the user itself, blank when the user takes their roles'
  default; both read `not reported` for a user whose time zone and default app Splunk does not
  report to your account), `last_successful_login` (the time of the last successful sign-in as ISO 8601
  UTC to the second, such as `2026-12-14T10:26:21Z`, or `never`, or `not reported`) and
  `locked_out` (`Yes` or `No`). With **Show inheritance in CSV**
  on, `defaultApp (from roles)` follows `defaultApp` and holds the app the user's
  saved roles give, also for a user who has set one of their own. So the app a user
  gets is `defaultApp` where that is filled in, and this column when it is blank. For a user
  with an app of their own, Splunk reports that app as the default, so the page works
  this column out from the roles, naming `launcher` when none of them sets one. It is
  left blank when one of that user's roles is not in the role list the page was given,
  or while the previous version of the app's endpoint is still running, because the
  roles' app cannot be worked out then. Where `defaultApp` reads `not reported`, the app the user
  gets is not known, and this column is blank. Before version 1.61.0, `tz` and `defaultApp` were
  blank for such users, so a script that reads either column must now expect the words
  `not reported`. Before version 1.54.1 the column
  held the user's own app for such users, so a script that reads it as the app a user
  gets should now read `defaultApp` first. **Next sign-in** is not exported: Splunk
  does not report it.
- The file holds the **saved** state. Unsaved changes are left out and the page
  says how many. The shading on the Roles tab follows unsaved changes, so with
  **Show inheritance in CSV** on the message also says how many cells of the
  file are shaded differently on the page because of them (the boxes you ticked
  or unticked are in the first count, not this one).
- The export follows **Filter users** and **Not signed in for N days**: only the users
  matching them are exported, and the button then reads **Export filtered CSV**. With
  the days filter on, the page adds `Only users who have gone 30 days or more without signing
  in were exported.` and how many users with no reported sign-in were left out. On the Roles tab it also
  follows **Filter roles** (only the role columns matching it are exported, and
  the page says so), **Hide rows with no ticks** and **Hide columns with no ticks**, and
  the page says how many users or role columns they left out. **Hide read-only users**
  is followed on both tabs, with `2 read-only user(s) were left out.` It is disabled
  when no user is shown.
- Values with commas or quotes are quoted as CSV requires, and a cell that a
  spreadsheet would run as a formula (starting with `=`, `+`, `-` or `@`) is
  written with a leading apostrophe. The file is UTF-8 and starts with a byte
  order mark.

### How a user save is applied

- **One write per user**, however many cells and actions were staged for them.
- **Roles are checked twice.** A role name Splunk does not know is silently
  dropped by Splunk, which answers success. The app therefore refuses a role
  that is not in the role list, and reads the user's roles back after the
  write and reports any role Splunk did not apply.
- **When the check cannot be made.** If Splunk takes the write but cannot then
  be asked for the roles (for example it answers HTTP 503), the user counts as
  updated and is no longer marked as unsaved. The page says so for each such
  user, under the counts and in an information box instead of the green one:
  `<user>: Saved, but Splunk could not be asked for the user's roles to check
  them (<reason>). Reload to see what Splunk holds.` When other users failed, the
  notes follow the failures. An answer that the user was not found is still an
  error.
- **Not atomic across users.** Every user is attempted; any that Splunk refuses
  are listed with Splunk's reason and stay marked as unsaved.
- **Size limit.** One save can send at most 16 MB. The page refuses a larger
  save before the review opens or anything is sent, says "Nothing was
  saved" with the size, and keeps your edits as unsaved; the refusal goes as
  soon as you change what is staged. The endpoint refuses a larger body with HTTP
  413 and writes nothing.
- **Value length.** Splunk stores at most 1,023 characters in **Full name**,
  **Email** or **Time zone** (counted as characters, so 1,023 emoji fit; on
  Splunk 10.6.1 it refuses 1,024 although its message calls 1,024 the maximum).
  On the Settings tab the page marks a longer value as you type or paste it,
  and says how long it is and what the limit is. The text stays in the field,
  including across a tab change, **Reload** and a save of other changes, but it
  is not counted in **Save**; the review names each value left out. The
  **x** beside it puts the saved value back, as does **Discard changes**;
  shortening the text to 1,023 characters or fewer stages it like any other
  edit. The endpoint refuses a longer value with HTTP 400, for the whole save,
  before anything is written. It refuses text holding half of a character that
  needs two parts, such as a cut-off emoji, the same way (`Change 2: full name
  for user bob contains a character that is not valid text.`).
- A request that is malformed, or names something the app does not edit (a
  password, a theme, any other field), is rejected whole and changes nothing.

## Index management

**Index management** is a single table with a row per index the signed-in account can see,
sorted by name. It sits between User management and App management in the app's menu. The six
settings you can change come straight after the name, and what Splunk reports about the index
follows them. Like the
other pages it changes nothing until you have reviewed it: type a new value, then **Save** opens
the review, and **Apply** sends it. In the light theme the row under the pointer turns a cool grey
(the same one Role management and User management use), dark enough to see on the white table.

| Column | Holds | Editable |
| --- | --- | --- |
| *(tick box)* | Selects the index for **Copy to N selected** (see [below](#copying-a-value-to-selected-indexes)). The box in the header selects every index shown that you can change. Only with `indexes_edit`: without it the column is not drawn. | No |
| **Index** | The name, with a **Disabled** badge for an index Splunk is not indexing into, and a **read-only** badge for one your account may not change. | No |
| **Retention (seconds)** | `frozenTimePeriodInSecs`, with "about N days" under the field. | Yes: a whole number, 1 or more |
| **Max total size (MB)** | `maxTotalDataSizeMB`. | Yes: a whole number, 1 or more |
| **Max home size (MB)**, **Max cold size (MB)** | `homePath.maxDataSizeMB` and `coldPath.maxDataSizeMB`. 0 means no limit. | Yes: a whole number, 0 or more |
| **Max bucket size** | `maxDataSize`. | Yes: `auto`, `auto_high_volume`, or 1 to 1,048,576 (MB) |
| **Max hot buckets** | `maxHotBuckets`. | Yes: `auto`, or a whole number, 1 or more |
| **Type** | **Events** or **Metrics**. | No |
| **App** | The app that defines the index. A change is saved in that app (see below). | No |
| **Size (MB)**, **Events** | `currentDBSizeMB` and `totalEventCount`, as Splunk reports them. | No |
| **Earliest event**, **Latest event** | Your local time, or **No events** for an empty index. | No |
| **Home path**, **Cold path** | `homePath` and `coldPath`, as Splunk reports them. | No |

**What Splunk does with them** (observed on 10.6.1 with the live tests, on an index made for
them): each of the six settings is applied at once. The write is answered, the next read shows the new
value, and Splunk does not ask for a restart. The page keeps to what Splunk itself accepts:
`maxDataSize` takes `auto`, `auto_high_volume` or a number up to 1,048,576, and `maxHotBuckets`
takes `auto` or a number above 0 (Splunk's own messages). It refuses 0 for **Retention** and
**Max total size** even though it was not tried on Splunk, and a negative number, a decimal or text
for any field. A leading zero is dropped (`007` is saved as `7`). Each refusal is shown under the field as you
type and **Save** stays disabled until it is fixed; the server checks every value again and refuses the
whole request, naming the index and the setting, if one is wrong.

**Where a change is saved.** Splunk refuses a write to an index through any app but the one that
defines it (HTTP 404, "The sourceApp=... doesn't equal callerApp=..." when tried), so the page saves
into that app: the **App** column. The app is read from Splunk at the moment of the save and is never
taken from the page.

**Lowering a limit can delete data.** When a change lowers **Retention**, **Max total size** or
**Max cold size** (setting a cold limit where there was none counts as lowering), its line in the review says: "Lower
than now: Splunk may freeze older data at its next check, and freezing deletes it unless the index has a
frozen archive." The save is not blocked; the note is there so the cost is seen before **Apply**.

### Copying a value to selected indexes

To give several indexes the same setting, copy it from one index. Tick the box at the left of each
index that should get it (the box in the header ticks every index shown that you can change; it is
half-ticked when only some are ticked, and ticking it when every one is ticked clears them).

Then either type the value into one index's field and leave it, or, to copy a value an index already has,
click into that field (or Tab to it). A button reading **Copy to N selected** shows under the field, where N
is the number of ticked indexes that are shown and that you can change, not counting the index it is under.
Under a value you have staged it stays; under a saved one it shows only while the field or the button has
focus, and when it goes because you clicked something else, its row keeps its height until the pointer
leaves what you clicked. Tab from the field reaches the button, and Enter presses it. Press it and the same
value is staged in the same setting of each ticked index. Each is an ordinary unsaved change: on a saved
index its cell is outlined with its own x, and **Save** counts it and the review lists it, with the "Lower than now" note
where a copied value lowers **Retention**, **Max total size** or **Max cold size**. Nothing is sent
until you press **Apply**.

- The box of an index you cannot change is disabled, and hovering it shows why (for example
  "Splunk does not let your account change this index."). Without `indexes_edit` there are no boxes at all.
- A field showing refused text has no button, and the button goes when the count would be 0 (nothing
  else is ticked).
- A field you have not changed offers nothing when you cannot change that index, or when its saved value
  is empty or one Easy Admin would refuse to save (outside the range in the table above, for example).
- Pressing the button says what it did, for example "Copied Max hot buckets 5 to 2 selected indexes."
  An index that already holds that saved value gets nothing staged, and the line says so ("1 already holds
  it, so nothing was staged for it."; when every one of them does, "Nothing was staged: 2 selected indexes
  already hold Max hot buckets 5."). A ticked index that the filter or a **Hide** box hides is not
  counted and not changed; the line says how many ("1 selected index is hidden by the filters and was
  not changed."). The line goes as soon as you change what is staged.
- If a target field already held a different staged value or refused text, the copied value replaces it.
- An index staged with **New index...** or **Clone...** can be ticked too, and its non-empty fields offer
  the button. Copying into a staged index fills that field, and it is sent when the index is created.
- The ticks last until you press **Reload** or leave the page, and are never stored. **Discard changes**
  and a save keep them for the indexes still listed, so you can apply another setting to the same set.

### Creating and cloning indexes

**New index...** (in the toolbar) and **Clone...** (under a saved index's name) stage a new index the
way New role and Clone stage a role on [Role management](#creating-and-cloning-roles): nothing reaches
Splunk until **Save**, **Apply** and the review. Both open a form above the table:

- **Index name**, checked on every keystroke. **Stage index** (**Stage clone**) stays disabled, and its
  tooltip says why, until the name will do. **Enter** stages and **Escape** cancels.
- **Type**: **Events** or **Metrics**, chosen when the index is created. A clone has the type of the
  index it copies (the form says so).
- **App**: the app the index is defined in. It lists the enabled apps your account can write to,
  **Search & Reporting (search)**-style, and starts on `search`, as Splunk's own New Index dialog does. A
  clone starts in its source's app; when that is not one you can write to (the built-in indexes such as
  `main` are defined in `system`, which is not an app you can pick), the form starts on `search` (or the
  first app you can write to) and says why.

**The name.** Lower-case letters, digits, `_` and `-`, starting with a letter or a digit, at most 100
characters, not already an index (compared without regard to case), not already staged, and not
`default` or `kvstore`. Splunk was tried with these names on 10.6.1: it refuses a name that starts with
`_` or `-`, one with a capital (it compares names without regard to case, so `MAIN` answered "already
exists"), a dot, a space, `/`, `:`, `$` or an accented letter, and `kvstore` as reserved. It took 255
characters and refused 256, so the page's 100 is its own, shorter limit. **`default` is refused here on
purpose**: Splunk accepts it, and then writes a `[default]` stanza that becomes the defaults of every index in
that app, after which creating other indexes failed with a path collision. A name that is the default
folder of another index (`defaultdb` is the main index's) is refused by Splunk too, so the form says
which index uses it. The note under the field says which rule a name breaks, in words. The server checks
all of it again, and refuses a malformed name with HTTP 400 and creates nothing; a name that exists by
the time of the save (made elsewhere, after the page loaded) is refused for that index only, and the
others in the save are still created.

**What the new index gets.** A new index's six settings start **empty** with the hint *Splunk default*, and
an empty one is not sent, so Splunk's own default applies (which a `[default]` stanza can change per
install). Type values in to set them; they are checked as on a saved row. A **clone** starts with the
source's type and its six settings (shown as unsaved values you can edit first), but not its paths, its
data or its disabled state. Home, cold and thawed paths are always Splunk's defaults for the new name
(shown as *Splunk default*), so creating needs no restart: a create was seen to take effect at
once on 10.6.1, with no restart message, and every setting sent with it was applied. A source value that
Splunk would refuse for a new index (a retention of 0, say) is left empty and the message says so.

**On the page.** A staged index is a row at the **top** of the table, with a dashed outline and a **new**
(or **new, copy of &lt;index&gt;**) badge, so it is not told by colour alone, and an **x** that discards
it. It follows **Filter indexes** (the staging message says when the filter hides it) and is never hidden
by the hide boxes. Its Type and App are filled in; size, events and times are empty. The review lists
each one ("Create index", or "Create index, copy of &lt;index&gt;", with its type, app and the settings it
sets), with its own **x**, and the summary counts it: "Create 2 new index(es) and apply 3 change(s) to 1
index(es)?". **Discard changes**, **Reload** and leaving the page treat a staged index as an unsaved
change. **Export CSV** never includes one and says how many it left out. At most 100 new indexes can be
staged at once.

**Apply.** The new indexes are created first, then the edits are written. Each create succeeds or fails on
its own: a refused one stays staged with Splunk's reason under its name ("Not created: ...") and in the
message, and the rest go through. After the save the new rows are ordinary saved rows. A name that
exists after the reload (made elsewhere) is dropped from the staged ones with a line naming it.

**Where, and who.** The new index is created in the app you chose, as you (a call made with your own
session). It needs `indexes_edit`, and the page offers only enabled apps your account can write to,
which is stricter than Splunk: a role with `indexes_edit` was seen to create indexes in `search`,
`easyadmin` and `launcher` without write access to them. An account that can edit indexes but write to
no app sees **New index...** disabled, with the reason as its tooltip. If Splunk does not list the apps,
the same button says so and the rest of the page works.

**What the page does not do.** It does not delete or disable an index, and it does not edit the paths or
the type of an existing index; use **Settings > Indexes** for those. A new index cannot be removed from
here once it is created, because deleting an index destroys its data.

**Filtering.** **Filter indexes** keeps the indexes whose name contains the text (put a name in double
quotes to show only that one), after a short pause in typing. **Hide internal indexes** is ticked
when the page opens, and hides indexes whose name starts with an underscore or that Splunk marks as
internal. **Hide disabled indexes**, beside it, is unticked when the page opens and hides the indexes
tagged **Disabled** (Splunk is not indexing into them). **Hide read-only indexes**, the third, is
unticked when the page opens and hides the indexes tagged **read-only** (Splunk does not let your
account change them). It is drawn only when your account holds `indexes_edit`: without it every index
is read-only and the box would only empty the page. None of the three is remembered between visits, and
an index with an unsaved change stays on show whichever are ticked. Each box that hid something has its
own sentence in the line under the boxes (`1 internal index is hidden. Untick "Hide internal indexes"
to show it. 2 disabled indexes are hidden. Untick "Hide disabled indexes" to show them.`); an index
that several boxes would hide is counted once, under the first of internal, disabled and read-only, so
the counts add up to the rows hidden. **Export CSV** (**Export filtered CSV** while a filter or a box hides
rows) saves the saved values of the rows shown, one column for every column above, as
`easyadmin-indexes-<date>.csv`. Times in the file are UTC.

**Who can change what.** Saving needs `indexes_edit`, which Splunk checks on every write; without it
the page lists the indexes read-only and says why ("You can see indexes but not change them: your roles
do not have the `indexes_edit` capability."). The page also asks Splunk, as you, whether you may write each
index and checks again when you save. A value someone else changed since the page loaded is refused for
that index ("Changed elsewhere since the page loaded") and the other indexes still save. A save is one
line per index in `easyadmin.log`, and appears in [Recent changes](#recent-changes) as **Edit index** on
**Index management**, with the old and new value of each setting. A created index is logged the same way,
as **Create index**, with its type, the index it copies (or `null`) and the settings it set.

The page changes the indexes of the Splunk instance it runs on. It was not tried on an indexer
cluster's peers or on Splunk Cloud Platform, where Splunk may refuse an index edit or a create (Splunk
Cloud Platform creates indexes through its Admin Config Service, which Easy Admin does not call); the
page then shows Splunk's reason.

## Role management and User management side by side

The two pages share their controls and behave alike: the filters (**Filter roles** on both,
**Filter users** and **Filter columns**), each applying after a short pause in typing; the hide
boxes; the tick boxes in the headers; the tick boxes beside rows and **Copy to N selected** on the
settings tabs, under a staged value or the saved value of the field that has focus; the x beside a staged change; **Export CSV**; **Reload**;
**Discard changes**; the **Save** count; and your Splunk theme. If either page cannot load, it shows
Splunk's reason and a **Try again** button, and its messages are announced to a screen reader. The
filters carry a hover text saying what they match.

What differs, on purpose:

- **Add a column by name** is only on Role management. A user can only hold a role that exists, and
  Splunk silently drops an unknown role name, so User management has nothing to add.
- **Hide internal indexes**, **Hide disabled indexes** and **Show** appear only where a Role management
  tab has them.
- The last-role guard, **Unlock**, **Require a new password** and the sign-in badges are only on
  User management, because roles have no such things.
- **Copy to N selected** on Role management serves three settings tabs with one selection (see
  [Copying a value to selected roles](#copying-a-value-to-selected-roles)); User management has one
  **Settings** tab (see [Copying a setting to selected users](#copying-a-setting-to-selected-users)).
- The per-user view is on User management: click a user's name for what they get through all their
  roles (see [A user's effective access](#a-users-effective-access)). Role management shows the
  same question one role at a time, with the shaded cells and their reasons.

## App management

Open **Easy Admin > App management**. Every app is a box, in alphabetical
order of the name in its title. Each box lists the app's knowledge objects,
staged rows first (see below), then the rest grouped by type, each with an icon
for its type. The legend above the boxes
names every icon, shows the sharing colours, and gives a sample of the lock
("Locked: ships in default") and of a staged change ("Staged: not applied
yet"); the longer wording is under **How this page works**, closed at first. An object shows its sharing, colour-coded and in words:
**Private** (purple), **This app** (blue), **All apps** (green), or **System**
for objects in `etc/system`. It also shows whether it is disabled.
In the light theme the object row under the pointer turns a cool grey (the same one Role management
and User management use), dark enough to see on the white box.

Objects of these types are listed: reports and alerts, dashboards, navigation
menus, prebuilt panels, search macros, event types, tags, field extractions,
field aliases, calculated fields, automatic lookups, source type renaming,
field transformations, lookup definitions, lookup table files, workflow
actions, time ranges, data models, KV store collections and alert actions.
Private objects are listed under their app, for every user whose objects your
account can see. Objects in `$SPLUNK_HOME/etc/system` appear in a
**System (etc/system)** box, which cannot take objects.

Splunk's own apps (Home, the Monitoring Console and the like) are hidden
until you tick **Show Splunk's built-in apps**. Search & Reporting and
Enterprise Security (`SplunkEnterpriseSecuritySuite`) are always shown with
the installed apps, since that is where users keep their objects.
Ticking or unticking the box makes a screen reader announce the new count, as the filters do.
While you drag an object, a **Built-in apps** area lists the built-in apps
that are hidden, as the **Hidden apps** area does for the others (see below).

At first the page shows the types users create day to day: reports and
alerts, dashboards, search macros, event types, tags, field extractions,
field aliases, calculated fields, automatic lookups, lookup definitions,
lookup table files, workflow actions and data models. The administrator's
types (navigation menus, prebuilt panels, source type renaming, field
transformations, time ranges, KV store collections and alert actions) are
added from the **Types** menu.

| Control | What it does |
| --- | --- |
| **Filter objects by name** and **Types** | Narrow the objects in every box. **Types** is a drop-down of every type, with shortcuts for the common types, all and none. Apps with no matching object are hidden (see the next row). The list narrows once you pause typing for about a quarter of a second, and the field keeps focus and the cursor meanwhile. When the name filter changes what is listed, or a **Types** control does (a type's tick box, **Common types**, **All** or **None**; opening or closing the menu changes nothing and says nothing), a screen reader announces the new count (for example "Showing 3 apps and 12 objects (13 of 20 types).") without moving focus. An object you have ticked stays listed whatever this or any other filter says, so the count line adds how many of the listed objects are there only for that: "Showing 2 apps and 3 objects (13 of 20 types). 2 objects are listed only because they are selected." (one reads "1 object is listed only because it is selected."), and the announcement carries that sentence. "No objects match the filter ..." still shows when no object passes the filter, even though ticked ones are listed, and a box that lists only ticked objects counts "0 matches, plus 1 selected". Untick an object and its row stays where it is until the list is next redrawn (a keystroke in a filter, a sort, a menu), so rows do not jump under the pointer. |
| **Owner** and **Sharing** | Two more menus beside **Types**, each a single choice that starts on **Any owner** and **Any sharing**. **Owner** lists the owners of the objects Splunk lists for you (case ignored, `nobody` included), and **Sharing** lists Private, This app and All apps, and System only when some object has it. They combine with the name filter, **Types**, **Filter apps by name** and the other switches, in Boxes and in Table. The count line and the announced count name them ("Showing 1 app and 2 objects (all types, owner alice, sharing Private)."), and when nothing matches the page says which filters are on. They match each object's *saved* owner and sharing: an object whose owner you have only staged to change with **Edit permissions** stays on show under its old owner until you Apply, so it does not vanish mid-task. A staged clone follows the owner and sharing of the object it copies. After Apply or Reload the menus keep their choice, even when that owner no longer owns anything (the page then says nothing matches, so you can see the re-owning worked). The **Owner** menu is at most 200px wide, so a long owner name is cut short with an ellipsis (the open list shows every name in full); hovering over the menu shows the chosen owner's whole name before its explanation ("Owner: <name>. ..."), and choosing **Any owner** or **Owner no longer exists** takes it away again. |
| **State** | A third menu after **Sharing**, a single choice that starts on **Any state**: **Disabled** lists only the objects whose `disabled` setting is on (the grey `disabled` badge), so you can review what was parked and re-enable it, and **Enabled** lists the rest. It combines with the other filters in Boxes and in Table, and the count line says it ("Showing 1 app and 3 objects (all types, state Disabled)."). It tests each object's *saved* state, as **Owner** and **Sharing** test theirs: an object you have only staged to enable stays on the **Disabled** list until you Apply, so it does not vanish mid-task, and a staged disable or enable that the menu keeps out of view (on an object that is not ticked) is counted in the box's "hidden by the filters" line. A staged clone follows the state of the object it copies. Field extractions, field aliases, calculated fields and automatic lookups have no disabled setting in Splunk, so they are always on the **Enabled** list. After Apply or Reload the menu keeps its choice. To re-enable what you find: choose **Disabled**, tick the objects (select all in a box ticks what is shown), **Enable**, then Apply. |
| **Owner no longer exists** | An entry at the top of the **Owner** menu that finds objects owned by someone who is not among the users Splunk lists, for example a shared report whose author has left (an owner who is gone also reads "name (no longer exists)" in the list, so you can pick one person). `nobody` and `splunk-system-user` are never counted. The entry is offered only to a caller who holds both `edit_user` and `admin_all_objects` and whose users list loaded: Splunk lists only the caller's own user without `edit_user`, and only the users the caller may grant with `edit_user` alone, so for anyone else every other owner would wrongly read as gone. Without it the menu's tooltip says which capabilities are needed. To re-own what you find: choose **Owner no longer exists**, tick the objects (select all in a box ticks what is shown), **Edit permissions**, set **Owner**, then Apply. **Limit:** Splunk stops listing the *private* objects of a deleted user altogether (on 10.6 they came back when the same account was created again), so this page cannot find them. Find a leaver's private objects first (Owner = them, Sharing = Private), re-own or share them, and only then delete the account. Objects shared with an app or all apps stay listed after their owner is deleted. |
| **Hide apps with no matching objects** | Ticked at first; not remembered between visits. Hides the box of every app that would list no object, with or without a filter applied, and the summary line says how many are hidden. That includes an empty or newly created app: drag onto the **Hidden apps** area (see below) to reach it, or untick the box. An app with staged changes, a new or clone box, and an app that holds a ticked object, always stay on show. Ticking or unticking it makes a screen reader announce the new count, as the filters do, also when the count comes out the same. |
| **View: Boxes \| Table** | Boxes (the default) draws one box per app, for moving objects between apps. **Table** draws the same filtered objects as one sortable table. Not remembered between visits: the page always opens in Boxes. Every filter, and the staged changes, apply to both. See [The table view](#the-table-view). |
| **Filter apps by name** | Shows only the apps whose name or label contains the text. An app with staged changes stays on show, and so does an app that holds a ticked object: when it is on show only for that (the filter or the built-in apps box would hide it), its box lists just the ticked objects and counts them as "2 selected", so one tick in a large built-in app does not list the whole app. An app the filter hides can still take a drop: it is listed in the **Hidden apps** area while you drag (in **Built-in apps** for a built-in app that **Show Splunk's built-in apps** hides). Like the object filter, it applies after a short pause in typing, and a screen reader then announces the new count in the same way. |
| The tick box in an app's title | Selects every object shown in that app, the ticked ones a filter would hide included (it acts on every row drawn). It is half-ticked when only some are selected. In the Table view, the box in the header does the same for every row shown (at most 1000). |
| **Show selected only** | Drawn in the selection bar, beside the count, only while something is selected; unticked at first and not remembered between visits. Ticked, it lists only the selected objects, whatever the filters say, in only the apps that hold one (Boxes and Table). The name, **Types**, **Owner**, **Sharing**, **State**, **Filter apps by name**, **Show Splunk's built-in apps** and **Hide apps with no matching objects** controls are disabled with their values kept (their hover text says to turn the switch off), and the count line reads "Showing only the selected objects: 3 objects in 2 apps. Turn off "Show selected only" to use the filters again." Unticked again, the filtered list is back as it was. Staged changes to objects that are not selected are not drawn: one line says how many ("1 staged deletion is not listed: only the selected objects are shown."), the toolbar still counts them, and staged new apps and staged app permissions show only when the app holds a selected object. Apps that are not drawn can still take a drop through the **Hidden apps** and **Built-in apps** areas while you drag. The switch turns itself off when nothing is selected any more (**Clear selection**, unticking the last object by its box, an app's select-all, the Table header or a Shift range, or an **Apply** or **Reload** that removes the selected objects), and the filters are usable again. After a tick that ends it, focus stays on the box if its row is still drawn, else it moves to **Filter objects by name**, as it does after **Clear selection**. It works from the keyboard (Tab to it, Space), and a screen reader hears the new count line each time it is ticked or unticked, and when it turns itself off: "Nothing selected." and the count line of the filtered list, after what an Apply or Reload says, if anything (a Shift range says "3 objects unticked; nothing selected." before the count line instead). |
| Drag an object onto another app's box | Stages a move, or a copy for an object that ships in a default folder (which cannot be moved). Hold Ctrl (Cmd on a Mac) while dropping to copy instead. Dragging a ticked object takes every ticked object. While you drag, and only if **Filter apps by name** or **Hide apps with no matching objects** has hidden an app that can take objects, a **Hidden apps** area appears at the bottom centre of the window. Hold the dragged objects over it and it lists the hidden apps; drop on one as on its box (the app's box then shows, with the staged change). Likewise, while **Show Splunk's built-in apps** is unticked, a **Built-in apps** area beside it lists the hidden built-in apps that can take objects, including those the name filter hides, with its own list opening on hover. Hovering an area opens its list above the row, as a panel of columns as wide as the window allows; only one list is open at a time, so entering the other area closes it. When the list does not fit, a **▲ N more apps** strip shows at its top and a **▼ N more apps** strip at its bottom while there is more that way: hold the dragged objects over a strip and the list scrolls, with no wheel needed. While a details panel is open, the areas and their list stay to the left of it. Both areas go when the drag ends. They are for the pointer: with the keyboard, **To app...** and the details panel list every app. |
| Tick objects, then **To app...** and **Move** or **Copy** | Stages a move or a copy without dragging. **Move** copies the objects that cannot be moved, as a drop does, and says so. |
| **Edit permissions** | Opens a panel to set sharing, owner, and read and write roles on every ticked object. Fields left unchanged keep each object's own value. |
| **Disable** and **Enable** | Stage the ticked objects to be disabled or enabled, written at **Apply**: see [Disabling and enabling objects](#disabling-and-enabling-objects). An object already in that state, one that cannot be toggled and one staged for deletion are left alone, and the message says how many and why. |
| **Delete** | Stages the ticked objects for deletion. |
| **Export...** in an app's title | Opens a panel to download the app as a package (`<app>-<version>.spl` or `.tgz`): see [Exporting an app](#exporting-an-app). Shown only to accounts with `admin_all_objects`, and not on the system box or a staged new app. |
| **Permissions...** in an app's title | Opens a panel with the app's own permissions, as in **Apps > Manage Apps > Permissions**: **Sharing for config-file-only objects** (**This app only** or **All apps (system)**) and a table of read and write roles, **Everyone (\*)** first. A role the app lists that the Splunk instance does not have (for example `sc_admin`) stays in the table, so a change keeps it. Every tick is staged at once: the box gets a `permissions changed` badge with a × that undoes it, and **Undo staged changes** in the panel does the same. Shown only when splunkd says your account may change that app's permissions (`can_change_perms`), and not on the system box or a staged new app. A built-in app has the button once **Show Splunk's built-in apps** is ticked. See [Changing an app's permissions](#changing-an-apps-permissions). |
| **New app...**, and **Clone...** in an app's title | Opens a form to stage a new app, or a clone of that app with copies of its objects: see [Creating and cloning apps](#creating-and-cloning-apps). Shown only to accounts that can create apps. |
| A **new app** or **clone of** box, outlined with dashes | An app that exists only as a staged change. It takes objects like any other app, and its × drops the app and every change staged into it, after asking. Its header counts the objects it holds and the copies staged into it, for example "0 objects, 60 staged". |
| **Clone in this app**, in an object's panel | Stages a second object in the same app at once, asking for nothing: `<name>_clone1`, or `_clone2`, `_clone3`... when that name is taken. For a macro with arguments the number goes before the count (`m(1)` becomes `m_clone1(1)`). It shows as a dashed `clone of <name>` row with a ×: see [Cloning an object](#cloning-an-object). |
| Click an object's name | Opens a panel with its app, sharing, owner, read and write roles (all editable), **Copy to app**, **Clone in this app**, and its settings, which can be filtered, copied and edited: see [Settings in the panel](#settings-in-the-panel). The panel has three sections, each a heading you click (or press Enter or Space on): **App, copy and clone**, open at first, then **Permissions** and **Settings**, collapsed at first. A collapsed heading says what it holds (for example `This app only, owner admin` or `1 setting`) and shows a `changed` mark when a change is staged inside it, and `typing not staged` on Settings when an edit or a new setting has been typed but not staged. Which sections are open is kept, for every object's panel, until the page is reloaded. The title, the `Staged:` notes and the buttons that disable, enable or delete the object and undo its staged changes are always in view. |
| A panel is open (an object's details, **Edit permissions**, **New app...**, **Clone...**) | In a window 700px or wider the page's buttons are given room beside it, and all four fit from about 1150px wide; between 700 and 1150px the right-hand ones (**Discard changes**, **Apply changes**) can still sit under the panel. In a window narrower than 700px the panel covers the buttons, so close it first (**Close** or **Escape**). Pressing **New app...**, **Reload**, **Discard changes** or **Apply changes** closes the panel first, then the button acts. If the panel holds typing that is not staged (a setting being edited or added, permission choices, a new app or clone form you changed) the page asks whether to discard it, naming what would be lost (for example `Discard your edit to the setting "definition" of search macro "x" and continue?`, or `Discard what you typed in the New app form and continue?`), and does nothing if you decline. **Close**, **Escape** and **Cancel** close a panel without asking. Switching to the **Configuration precedence** tab hides the panel without asking and keeps what you typed in it; **Apps** shows it again as you left it. **Escape** on the precedence tab leaves the hidden panel alone. |
| **Apply changes to N objects** | Applies every staged change, after a confirmation that says how many apps are created and how many objects are moved, copied, re-permissioned, disabled, enabled and deleted, and names each app whose own permissions change. When a staged change leaves an app with no read role, the confirmation adds `No role will have read access to <app>.` New apps are created first and app permissions last. |
| The × on a staged-change badge | Drops that one change (a move, a copy, a permission change, edited settings, a disable or enable, or a deletion) and keeps the object's other staged changes. A staged copy's dashed row in the other app has one too, so has a staged clone's, and so has the struck-through row of a staged move in the app it leaves. |
| **Discard changes** | Drops every staged change, after asking. If an open panel also holds typing that is not staged, the same single question names it too (`Discard the staged changes to 1 object and your edit to the setting "definition" of search macro "x"?`), and declining keeps both. |

A staged change is outlined and labelled on the object (`moving from search`,
`copying to launcher`, `permissions changed`, `will be disabled`, `will be enabled`, `will be deleted`). A moved
object shows in the box it is moving to, labelled `moving from search`, and
stays in the box it is leaving until **Apply**, struck through like a deletion
and labelled `moving to launcher`; that row cannot be ticked or dragged, and
its × drops the move. The object is counted once, in the box it is going to,
while the box it leaves counts the struck row as "1 staged". A staged copy
shows in its target as a dashed `copy from` row, and the original stays where
it is. A staged clone shows in the object's own app as a dashed `clone of` row.

Staged rows sit at the top of their box, so staged work is not lost in a long
list: objects with a staged change, the struck row of a staged move, the dashed
rows of staged copies and clones. They keep the box's usual order among
themselves, and the rest follow. An object's row moves to the top when a change
is staged on it, and back to its place when the change is discarded.

The filters narrow what a box lists, but a clone copies every type. Staged
copies, moves, clones and deletions that the **Types** menu, **Owner**, **Sharing**, **State** or the name filter keep out
of a box are counted in a line at its foot ("1 staged copy and 1 staged move
are hidden by the filters."): a copy or move in the box it is going to, a move
away ("1 staged move away") and a deletion in the box the object is in. A change staged on a ticked
object is not counted there, because the object is listed. A box
that has such changes stays on show whatever the app filter says. With **Show selected only** on, the
changes of objects that are not selected are summed in one line under the boxes instead ("1 staged
deletion is not listed: only the selected objects are shown."), since the filters hid nothing.

### The table view

**Table** answers questions that cut across apps ("everything owned by bob", "every
private object", "all disabled reports") without scrolling through the boxes. It lists
the objects the boxes would list under the same filters (the name filter, **Types**,
**Owner**, **Sharing**, **State**, **Filter apps by name**, the built-in apps box and **Hide apps with no matching
objects**) and the objects you have ticked, whatever those filters say, one row each, with the same summary line above it.

| Column | Shows |
| --- | --- |
| (tick box) | A tick box that selects the object (see below). Staged clones have none. The column has no sort button and no heading text; its header holds the box that selects every row shown. |
| **Name** | The object's name, a button that opens the same details panel as in Boxes. |
| **Type** | The type's icon and name. |
| **App** | The app's label, and its folder name under it when that differs. |
| **Owner** | The owner, as it will be after **Apply**. |
| **Sharing** | `Private`, `This app`, `All apps` or `System`, in the same colours as the boxes. |
| **State** | `default` when nothing applies; otherwise `disabled` and a badge for each staged change (`will be deleted`, `moving from search`, `copying to launcher`, `permissions changed`, `will be disabled`, `will be enabled`, `settings changed (n)`), each with the same **x** that discards it. |

Click a column's name to sort by it, ascending; click it again for descending. The
sorted column shows an arrow, and a screen reader is told ("Sorted by Owner,
descending."), followed by the selection bar's sentence when some selected objects are not shown in the table (past its 1000 rows).
Names, types, apps and owners sort character by character, ignoring case (so `a10` sorts before `a2`);
**Sharing** sorts Private, This app, All apps, System; **State** puts rows with a staged
change first, then disabled ones, then the rest. A staged clone's owner and sharing are not known yet, so it
sorts after every known owner and sharing. Rows that tie sort by name, then app.
The table starts sorted by name. The sort is kept while you filter or switch between
Boxes and Table, and not between visits. The rows scroll inside the table's own box, at most
70% of the window's height, under a header row that stays in view; a new sort starts
at the first row, and opening or closing an object's details keeps the place.

A staged move shows as one row, in the app the object is going to, with its `moving from`
badge (the struck-through row of the box is not repeated). A staged clone is a row of its
own, in italics, with `clone of <name>`; its owner and sharing show a dash, because
Splunk sets them when the clone is made. A staged deletion's name is struck through. Staged
changes that the filters hide (or **Show selected only**, see above) are counted in a line under the table.

The table draws at most 1000 rows. Beyond that it says `Showing the first 1000 of N
objects; narrow them with the filters.` above the table and draws the first 1000 in the
chosen order; when some of the rows it leaves out have a staged change, the message says how many and to sort by State. With **Show selected only** on the filters are disabled, so the message reads `Showing the first 1000 of N selected objects; sort by another column, or the other way, to see the rest.` and does not mention them. When nothing matches, the page says so instead of drawing an empty table.

**Selecting in the table.** Each row has a tick box, labelled with the object's type and name
(`Select search macro <name>`), and the box in the header ticks every row shown. The table uses the
same selection as Boxes: tick in one view, switch to the other, and the same objects are ticked
(an app's select-all box there follows). The selection bar above the table is the one the boxes
have: **To app...** with **Move** or **Copy**, **Edit permissions**, **Disable**, **Enable**, **Export...**,
**Delete** and **Clear selection**, so you can sort by Owner and then re-permission everything a
person owns. With nothing ticked it says `Tick objects to move, copy, re-permission, disable or
delete several at once, or click an object's name to see and change it. Shift-click a second box to
tick every row between.`

- **Shift-click** a row's box (or press **Shift+Space** on a focused box) to tick every row drawn
  between it and the last box you clicked without Shift, both rows included. The rows take the state
  of the box you clicked, so a Shift-click on a ticked box unticks the range. The range follows the
  rows as they are drawn now (the current sort and filters, at most the first 1000) and skips a staged
  clone, which has no box. A Shift-click leaves the anchor where it was, and Clear selection does not
  reset it. With no earlier click, or when that row is no longer drawn (a filter hides it), a
  Shift-click ticks only its own row, which becomes the new anchor. A range of two or more rows is
  announced to screen readers, for example `4 objects ticked; 4 objects selected.`. Boxes keeps single
  clicks, and the header box does not set the anchor.
- The header box acts on the rows drawn: after every filter, and at most the first 1000 (its label
  then reads `Select all 1000 objects shown`). It is half-ticked when only some of them are ticked.
  Unticking it unticks those rows only.
- An object you ticked that a filter later would hide stays selected **and listed**, in Boxes and in the
  Table (its app too, see **Filter apps by name**). The count line says how many rows are there only for
  that ("2 objects are listed only because they are selected."), and unticking one leaves its row in place
  until the list is next redrawn. The select-all boxes act on every row drawn, so they include these rows,
  and unticking them clears these too.
- A ticked object can sort past the 1000 rows drawn, for example when you tick every row shown
  and then sort the other way. The bar says how many, for example `1000 objects selected (3 not shown
  in the table)`, because its buttons act on those too. **Show selected only** brings them into view, up
  to 1000 at a time. Boxes has no such limit, so it has no such note. The bar never says objects are
  hidden by the filters: a ticked object is always listed.
- A screen reader hears the new count line, with its "listed only because they are selected" sentence,
  after **Filter objects by name**, **Filter apps by name**, **Owner**, **Sharing**, **State**, a **Types** control
  (a type's tick box, **Common types**, **All** or **None**), **Show Splunk's built-in apps** or
  **Hide apps with no matching objects** changes what is listed, followed by the bar's note when some selected objects are past the table's cap. After
  "Sorted by ..." it hears the cap note only. The announcement after a Shift-click range is the range
  and the count of selected objects, for example `4 objects ticked; 4 objects selected.`
- A staged clone is not an object yet, so its row has an empty cell instead of a tick box.
- Nothing can be dragged from the table; use **To app...**.

### Large installations

The page lists every object of 20 types, so it is as slow as the slowest
`list` that splunkd answers. The app asks for the types in parallel (up to
four at once) rather than one after another, and the reply carries
`server_ms`, how long the app took to build it. Measured on a dev instance
(Splunk 10.6.1) with 5,035 objects, the lists took 1.02 s one after another
and 0.70 s with four at once (from the opt-in probe test
`test_load_perf_probe`, run with `EASYADMIN_PERF_PROBE=1`; no verify stage runs
it). Saved searches cost splunkd about 0.3 ms each,
dashboards about 0.2 ms and macros about 0.04 ms; the app cannot lower that.

Dragging with many hidden apps: with 300 stubbed apps hidden (plus the 35 on the dev instance) in a 1440 x 900 window, the **Hidden apps** list shows 70 of the 335 at once in five columns, where before 1.10.2 it was a single narrow column capped at half the window height (`max-height: 50vh`; the old count was not measured); the rest are reached by holding over the **more apps** strip (observed in headless Chromium with synthetic mouse input, not a real operating-system drag).

On a page of 3,000 rows or more the browser skips drawing the boxes that are
off screen until they are scrolled to, which is what made a stubbed page of
300 apps and 20,000 objects paint after 5.1 s instead of 3.1 s (headless
Chromium; the apps were stubbed and the objects copied from real ones). Smaller
pages draw every box at once. On a large page, an off-screen box has no
rendered text until it is scrolled to, so tools that read the page's drawn text
(a full-page screenshot, for one) show those boxes empty. How screen readers
and in-page search treat those boxes was not observed. The height of a box that
has not been drawn yet is estimated (380 px), so the scrollbar length and
position can shift as boxes are drawn.

Ticking an object, or an app's select-all box (or the Table's header box), updates only the selection bar, that select-all box and, if it is open, the **Edit permissions** panel; before 1.10.3 each tick drew the whole page again. Measured in headless Chromium with the apps stubbed (300 apps; the objects copied from real ones, so 4,034 and 19,034 rows were on the page), from the click to the next painted frame (opt-in probe `test_tick_perf_probe`, run with `EASYADMIN_PERF_PROBE=1`):

| Rows on the page | A tick before 1.10.3 | A tick from 1.10.3 | One app's select-all before | and from 1.10.3 |
| --- | --- | --- | --- | --- |
| 4,034 (5,000 objects asked for) | 0.34 to 0.92 s | 0.02 s | 0.29 s | 0.02 s |
| 19,034 (20,000 objects asked for) | 1.0 to 3.0 s | 0.03 to 0.27 s (the first tick 0.27 s, the next three 0.03 to 0.09 s) | 0.96 s | 0.03 s |

### Creating and cloning apps

**New app...** opens a form with these fields:

| Field | Rule |
| --- | --- |
| App ID | Required. The directory name: letters, digits, `_`, `-` and `.`, starting with a letter, digit or `_`, at most 100 characters. It must not be taken, ignoring case (on Windows and macOS `Search` and `search` are one directory), and `system` is reserved. |
| Label | Required. 5 to 80 characters, not starting with "Splunk for" (Splunk's own rule for app labels). |
| Visible | Ticked by default: the app is listed in the app menu. |
| Description, Author | Optional. The author is pre-filled with your user name. |
| Version | `1.0.0` unless you change it. |

The app is made from Splunk's `barebones` template; the form offers no other.
The page checks each field as you type, with the reason beside it, and the
server checks them again.

**Clone...** in an app's title opens the same form, pre-filled with
`<id>_copy` (or the next free name), the label `<label> (copy)`, and the
source's description and author. Staging it adds the new app **and** a
staged copy of every object in the source that can be copied: private
objects too, each with its owner, sharing and read and write roles, as for
[any copy](#copying-objects). It ignores the filters on the page. The message
after staging lists what was left out, by type: alert actions and tags shared
with all apps cannot be copied, so a clone can be partial. The source's navigation
menu called `default` is not copied either: the new app has the barebones
template's own, and a copy never overwrites a menu.
Objects that already had a staged move, copy or deletion are not copied, and
the message says so. Each copy shows as a dashed row in the new app's box and
can be discarded on its own before **Apply**. A clone of more than 2000
objects is refused (the limit of one apply).

The staged changes as a whole are limited too: one Apply can send at most 16 MB.
A change that would take the staged total over that is not staged, and the
page says why (the setting editor, the new setting form and the permissions
and new app panels stay open with what you typed). Apply what is staged
first, then stage the rest.

An export of the selected objects has the same limit, and the page checks it
before it sends anything. When the export would be over it, the panel stays
open with your choices and your selection as they were, and says, for example,
"Nothing was exported. This export is 17.2 MB, and one export can send at most
16 MB. Export fewer objects at a time." Nothing is uploaded, so you do not wait
for a large request to be refused by the server. The message goes as soon as you
change the selection, since the size it gives is then out of date.

The server checks the same limit before it reads the request, so a client that
skips the page gets the same message, and `easyadmin.log` records it as
`action=export`.

Nothing is created until **Apply**. The new app's own permissions are
splunkd's defaults for a new app (everyone may read it; `admin` and `power`
may write). It needs the `admin_all_objects` or `edit_local_apps` capability;
without one the buttons are not shown and the endpoint answers 403.

The page never restarts Splunk. On Splunk Enterprise 10.6.1 creating an app,
and creating objects in it, asked for no restart (observed); splunkd does ask
for one when an app is deleted. If splunkd does ask after an apply, the page
shows a notice (hideable) that tells you to restart from **Settings > Server
controls** when it suits your users. That notice has not been seen in a
browser, because creating an app does not trigger it on the test instance.

Apps are created before the objects. If an app cannot be created, it stays
staged with its copies, the changes aimed at it are reported as not
attempted, and everything else is applied. An app that was created is never
removed again by the page, even if copying into it partly failed: the failed
copies stay staged and can be applied again.

### Exporting an app

**Export...** in an app's title opens a panel with three choices (**Local
settings**, **Contents** and **Format**) and a **Download** button. It saves the
app's files as one package named `<app>-<version>.spl` (for example
`easyadmin-1.9.2.spl`), a gzipped tar with the app's folder at its top. The
version is the one in the app's `app.conf` (`[launcher] version`, else
`[id] version`), local settings included; an app that sets neither, such as
`launcher` on Splunk 10.6.1, is saved as `<app>.spl`.

The download is the archive itself, sent by the endpoint with
`Content-Disposition: attachment`, a `Content-Type` of `application/gzip` and
`Cache-Control: no-store`, and the page saves it as it arrives. Nothing is
decoded in the page, so a browser or proxy that inspects downloads sees an
ordinary archive. The export of selected objects below is sent the same way,
as a `.zip`. A refusal (HTTP 403, 404, 413 and so on) is still a JSON message,
shown in the panel.

**Format** is `.spl` (the first choice) or `.tgz`. A `.spl` is already a
gzipped tar, so the `.tgz` is the same package byte for byte, with only the
extension changed (`<app>-<version>.tgz`, or `<app>.tgz`). The name does not
change with **Contents**.

**Contents** is **Everything (the app folder)**, the first choice, or
**Configuration only**. The second holds only the files inside the app's
top-level `default`, `local`, `metadata` and `lookups` folders: the `.conf` and
`.meta` files, dashboards and navigation XML, and lookup files (every file in
`lookups`, so a `.kmz` or other non-CSV file comes too). It leaves out `bin`
(scripts), `appserver`, `lib`, `static`, any other folder, and the files at the
app's top level (`README`, `LICENSE`, `app.manifest`). It is for getting an app
where a proxy blocks binary downloads. A dashboard that relies on the app's own
scripts or stylesheets will not work until those are installed. **Local
settings** works the same in both. The panel's message after a download says
when it was configuration only.

This is separate from moving knowledge objects: the package holds the app's
files, to install it as an app somewhere else. To move objects into an
existing app, stage a copy.

**Local settings** decides what happens to the app's `local` folder:

| Choice | What the package holds |
| --- | --- |
| **Merge into default (how Splunk packages an app)**, the first choice | Each `local/<name>.conf` is merged into `default/<name>.conf`, key by key with the local value winning and stanzas only `local` has added at the end. Except in `app.conf`: the `[install]` settings Splunk keeps about this instance (`state`, `is_configured`, `install_source_checksum`, `install_source_local_checksum`) are not taken from `local`, so the package installs as the app shipped and passes AppInspect. A value the app's own `default/app.conf` sets is kept. Also, `metadata/local.meta` is merged into `metadata/default.meta`. A file that exists only under `local` is moved to `default`, and a local view replaces the default one. Files with no local counterpart are copied byte for byte, comments included. The package has no `local` folder. A merged `.conf` is rewritten from its settings, so its comments are not kept. |
| **Keep local as its own folder (the app folder as it is on disk)** | Every file in the app's folder as it is, `local` and `local.meta` included. |

Both choices leave out:

- `passwords.conf` in any folder. Stored credentials are encrypted with the
  `splunk.secret` of the instance they were made on, so they cannot be used
  anywhere else, and a download would only leak them. The panel's message
  after the download names what was left out (compiled Python files are
  counted, not listed).
- Compiled Python (`__pycache__` folders and `.pyc` files), and symbolic
  links.

Objects private to a user live under `etc/users`, not in the app, so they are
never in a package. Lookup files in the app's `lookups` folder are included.

Exporting needs `admin_all_objects`, because the files are read from disk
without Splunk's per-object permissions; an account without it gets HTTP 403
and no button. A package is limited to 64 MB of files and 20,000 files; over
that, the endpoint answers 413 and the panel says so.

### Exporting knowledge objects

Tick objects, then **Export...** in the selection bar opens a panel with two
choices (**Settings** and **Files**), a **Include permissions (metadata)** tick
box and **Download**. It saves the objects as one `.zip`, with a folder per app
laid out as Splunk lays out an app, even when it holds one file:
`search/local/savedsearches.conf`, `search/local/data/ui/views/<name>.xml`,
`search/lookups/<file>.csv`. It is named `<app>-knowledge-objects.zip` when
every object is in one app (`launcher-knowledge-objects.zip`), else
`knowledge-objects.zip`. The layout is an app folder's, so the files can be
unpacked into one. The button is shown only to accounts with `admin_all_objects`,
because the files are read from disk without Splunk's per-object permissions
(HTTP 403 otherwise). This is separate from exporting a whole app.

**Settings** decides which layer is read:

| Choice | What each object exports |
| --- | --- |
| **Local only**, the first choice | The object's own stanza from the layer the page writes edits to: the app's `local` folder, or the owner's `etc/users/<owner>/<app>/local` for a private object, and `etc/system/local` for an object of the system. It is written under `local/` (`launcher/local/macros.conf`). An object with nothing in that layer has its `default` settings exported instead, under `default/`, and the panel shows a warning naming it: "No local settings were found for 1 object, so their default settings were exported". |
| **Merged with default** | The object's own stanza from `default` with `local` on top (and the owner's folder for a private object), the higher layer winning, written under `default/` (`launcher/default/macros.conf`). Nothing is inherited from a `[default]` stanza or Splunk's own defaults, so these are the settings the details panel lists without "Show all". |

**Files** is **One .conf file per file**, the first choice (objects from the
same `.conf` file together, such as two macros in `macros.conf`), or **One .conf
file per object** (`macros_<name>.conf`, the name with any character outside
letters, digits, `.`, `_` and `-` replaced by `_`, cut to 100 characters, and
`_2`, `_3`... added when two names would clash, compared without regard to
case). Dashboards, navigation menus, prebuilt panels, data model definitions
and lookup files are one file per object either way.

What each kind of object becomes:

- A saved search, macro, event type, tag, field transformation, lookup
  definition, workflow action, time range, KV store collection or alert action
  is its `[stanza]` from its `.conf` file. A tag is found under the name
  `tags.conf` stores (`eventtype=cim%3Aaudit_account` for the tag Splunk's REST
  names `eventtype=cim:audit_account`) and written as stored. An alert action
  is its `alert_actions.conf` stanza only: its script is not exported.
- A field extraction, field alias, calculated field or automatic lookup is its
  stanza header from `props.conf` and **that one line only**, because the stanza is shared with
  other objects. Two extractions of one stanza go into one stanza holding both
  lines when bundled, and into one file each otherwise. A source type
  renaming is its `rename` line; none was on the test instance, so that one
  is covered by a unit test only.
- A dashboard or navigation menu is its XML file under
  `<layer>/data/ui/views/` or `<layer>/data/ui/nav/` (a prebuilt panel
  `data/ui/panels/`, covered by a unit test only: the test instance had none).
  A dashboard created in `launcher` exported as the same text splunkd reports.
- A data model is its `datamodels.conf` stanza and its definition
  `<layer>/data/models/<name>.json`. A model that ships without a stanza in that
  app's `datamodels.conf` (`internal_audit_logs` in `search`) comes as its JSON only.
- A lookup table file is `<app>/lookups/<file>` as it is (`users/<owner>/<app>/lookups/` when private).
  It does not follow **Settings**: there is one file.
- A private object is always under `users/<owner>/<app>/local/`, whatever
  **Settings** says: a user's folder has no default.

**Include permissions (metadata)**, off by default, adds the object's entries
from the app's `metadata` files: `metadata/local.meta` for **Local only** (else
`default.meta`, when only that has an entry), and `metadata/default.meta` for **Merged
with default** (`local.meta` over `default.meta`). A private object's entry comes
from the owner's `metadata/local.meta` under `users/`. Each file holds only the
entries of the exported objects, once per app, whatever **Files** says, and
the app-wide `[]` entry is never exported. Splunk percent-encodes names in
these files: a saved search `easyadmin live oexp 1` is the entry
`[savedsearches/easyadmin%20live%20oexp%201]`, which is written back as found.
An object with no entry adds nothing.

Not exported: staged changes that are not applied yet (the files as saved are
read), alert action scripts, KV store data and stored passwords (`passwords.conf` is not read). Values are exported
as stored, passwords and keys in a stanza included, as in an app export:
the file is meant to be usable elsewhere, so treat the download as sensitive.
An object that Splunk does not list for you, or that is in none of the files, is
named in the panel with the reason instead, and the rest is still downloaded; if
nothing can be exported the request is refused (400). One export holds at
most 2,000 objects and 64 MB.

The page checks the 2,000 before it sends anything. With more than 2,000 objects ticked, the
panel says "One export can hold at most 2000 objects: 2001 are selected. Export fewer objects at
a time." and **Download** is off until the selection is down to 2,000. The panel follows the
ticks as you make them, so unticking one object brings the selection back under the limit and
**Download** works again without reopening the panel.

### Settings in the panel

The **Settings** section starts collapsed: click its heading to open it. It
opens by itself when its settings could not be read, so the error is not
hidden, and when the page moves focus into it (after staging, discarding or
cancelling an edit). Collapsing it keeps whatever you have typed and not
staged.

The panel lists the settings set in the object itself: those in its
`[<name>]` stanza in its app's `default` and `local` files, or in the owner's
folder for a private object, each marked `default`, `local` or `private`.
Settings it only inherits, from `[default]` stanzas and `etc/system/default`,
are left out; **Show all N settings, including inherited defaults** lists
everything splunkd reports for it.

Like the precedence tab, this reads the configuration files, so it needs the
`admin_all_objects` capability; without it the panel lists every setting, as
splunkd reports them, and nothing can be edited. It applies to objects kept
as a stanza: reports and alerts, search macros, event types, tags, field
transformations, lookup definitions, workflow actions, time ranges, data
models, KV store collections and alert actions. A props-based object (field
extraction, field alias, calculated field, automatic lookup, source type
renaming) is a single line of a stanza that other objects share, so it shows
and edits that one line only. Dashboards, navigation menus and prebuilt
panels are XML files whose settings are all their own, and are better edited
in Splunk's own editors; lookup table files are not settings at all.

**Show in Configuration precedence**, under that note, closes the panel (asking
first only if typing in it would be lost) and opens the
[Configuration precedence](#configuration-precedence) tab on the object's file,
with **Filter stanzas** set to its name, **Any app** chosen and **Include
stanzas without conflicts** ticked. The object's own stanza is listed first,
expanded, with the settings it sets in one place only shown too; stanzas whose
names merely contain the name follow it. Staged changes on the Apps tab are
kept. It is not offered for private objects, whose files the tab does not read,
nor for props-based objects. If the file is not found in any app the tab says so
instead of showing another file, and if the file has no stanza of that name any
more it says that above the list.

**Filter settings** searches the names and values of the settings. With text
in it, every matching setting is listed, including settings the object only
inherits, each labelled `inherited`. Each value is in a code block with a
**Copy** button, drawn when the block is hovered or has keyboard focus (and
read out as "Copied"). There is no Copy for a masked secret or a value that is
shown shortened (values over 4000 characters are cut).

A setting set in more than one place (default and local, or local and the
owner's private folder) has **Show default value**, which lists the value it
hides.

#### Editing settings

**Edit** on one of the object's own settings, or **Add a setting**, stages the
change like any other: the setting is outlined, with the old value (struck
through) and the new one, and nothing is written until **Apply**. The × on the
object's `settings changed (N)` badge, or **Discard this change**, drops it.

- The change is written to the object's own local configuration: the
  `local` folder of its app (created when the app had no such file), the
  owner's private folder for a private object, or `etc/system/local` for an
  object in `etc/system`. Settings in `default` are never touched; an edit of
  one writes a local setting that overrides it, and that local setting then
  stays when the default changes. The object keeps its sharing, owner and
  roles (observed on 10.6.1 for every kind below).
- The write goes to splunkd's `configs/conf-<file>/<stanza>` endpoint, which
  writes just the keys posted. The object kind's own endpoint was not used:
  on 10.6.1 it refuses a partial edit (a macro needs its `definition` and
  `args` again, a transformation its `REGEX`), and one of them dropped a
  field alias that was not posted.
- Add a setting from the names splunkd reports for that kind of object (an
  `Add a setting` box with the list, plus the patterns it reports, such as
  `dispatch.*` for reports). A name outside them is refused. Splunkd lists no
  settings for tags and alert actions (it reports other keys than the file's),
  so for those the name is free text. A props-based object adds nothing: it
  is the one line.
- Needs `admin_all_objects` and write access to the object. Secrets (names
  such as `password` or `token`) are masked on the page and cannot be edited
  here.
- A value may run over several lines (searches and macros do). A value with
  a line that looks like `[stanza]` or `key = value` did not create a second
  stanza or key on 10.6.1: splunkd stored it as one value, which read back
  unchanged. Control characters other than newline and tab are refused.
- If a setting changed in the file after the page loaded it, the edit is
  refused ("changed since the page loaded") and nothing is written.
- Splunkd can answer success and write nothing (seen for props and tags
  when copying), so after each write the file is read back, and a setting that
  did not arrive is reported as an error. If that file cannot be read (for example
  the app's folder is a symbolic link to a place outside `etc/`), the object counts
  as applied, and its message, shown like the one for an unchecked
  [disable](#disabling-and-enabling-objects), says `Saved, but not checked (<file>
  could not be read: <reason>). Reload to see what Splunk holds.`
- Settings are written first; if a move or a permission change on the same
  object then fails, the page says that the settings were changed.

#### Why local settings cannot be deleted

No REST call removes one setting from a file while keeping the default
(observed on 10.6.1, with the settings read back from the files):

- `DELETE .../properties/<file>/<stanza>/<key>` answers HTTP 400 "Key deletion
  is not supported", for an object that ships a default and for a local-only one;
- `DELETE .../configs/conf-<file>/<stanza>` removes the whole local-only
  object, and for an object that ships in `default` is refused ("cannot be
  deleted in config");
- posting an empty value writes `key =` into local, an empty override, and
  posting the default value back keeps the key in local, so neither is a
  delete.

The same holds for the whole local layer of an object that ships in `default`
(a saved search, observed on 10.6.1; the local file was read back after each
call and was unchanged every time):

- `DELETE .../saved/searches/<name>` and `DELETE .../configs/conf-savedsearches/<name>`
  answer HTTP 400 "cannot be deleted";
- `DELETE .../properties/savedsearches/<name>` answers HTTP 200 "Successfully
  modified 1 key(s)" and changes nothing;
- the `-` namespace, the `admin` namespace and the `admin/savedsearch` and
  `admin/conf-savedsearches` endpoints are refused as well.

So the page does not offer to revert such an object either.

Writing files directly is not possible on Splunk Cloud, so the page has no
delete for a setting. To remove a local setting, edit the `local` file, or use
Splunk's own editor where it offers one. The settings added or changed here
are the ones that remain.

### Copying objects

A copy is a second object with the same name, settings, owner, sharing and
read and write roles, in another app. The original is not changed. A copy is
refused when the other app already has an object of that type and name (one
that lives in that app, not one shared with it from elsewhere).

Every type can be copied except two kinds, and nothing is written until
**Apply**. Leaving the page with staged changes asks first. How each is made
(all observed on Splunk Enterprise 10.6.1, copying from `search` to `launcher`):

- **Most types** (reports, dashboards, macros, event types, field
  transformations, lookup definitions and so on) are created again through
  splunkd with the original's settings.
- **Field extractions, field aliases, calculated fields, automatic lookups and
  source type renaming** are created through their own endpoints with the
  arguments those endpoints take, and each lands as one line in the target
  app's `local/props.conf`. An extraction copies as `EXTRACT` or `REPORT`,
  as the original was. If splunkd does not report a part the create needs, that
  one object is refused and nothing is written.
- **Tags** copy their enabled tags only: splunkd does not report a disabled
  tag. A copy is refused for a tag shared with all apps: it is visible from
  every app, and splunkd then answers a create in another app with success
  without writing anything. Share it with its app only first, or move it. The
  panel says so, and the object is not offered as a copy.
- **Lookup table files** are copied to splunkd's staging folder, and uploaded
  from there as Splunk Web does, into the target app's `lookups` folder. The
  file is read through its path as splunkd reports it, with your own account, and
  only a file in an app's or a user's `lookups` folder is accepted. The copy
  streams, with no size limit of its own, and holds a temporary full-size copy in the staging folder while it uploads.
- **Navigation menus** copy as they are, under the usual rule: a copy is
  refused when the target app already has a menu of that name, and nothing is
  overwritten. Most apps have one called `default`, so most `default` menus
  cannot be copied; a menu with another name can.
- **Alert actions** cannot be copied. An alert action is a settings stanza plus
  a script in its app's `bin` folder, which this app cannot copy, and splunkd
  merges alert actions by name across apps. Move one instead.

### Cloning an object

**Clone in this app** in an object's panel stages a second object in the same
app, at once and without asking for a name. It has the original's settings,
owner, sharing and read and write roles; the original is not changed. Reports,
dashboards, prebuilt panels, macros, event types, field transformations, lookup
definitions, workflow actions, time ranges, data models and KV store collections
can be cloned, and no other type. The button is disabled, with the reason, for the
others, which can still be [copied](#copying-objects) to another app: a clone's
name (`<name>_clone1`) would change a tag's value, a props object's name or a
lookup file's extension.

- **Name.** `<name>_clone1`; if the app already has an object of that type with
  that name, or one is staged, `_clone2`, then
  `_clone3`, and so on: the lowest number not taken. Clicking again stages the
  next one. The panel says which name it will use.
- **Macros with arguments.** The count stays last: `m(1)` is cloned as
  `m_clone1(1)`. Splunk refuses `m(1)_clone1`.
- **Order.** In one **Apply** the clones are made first, from the object as it
  was before the same Apply moves, edits or deletes it, so staging a clone and
  then deleting the original keeps the clone.
- **Data models.** The clone's name is the new one, but its display name is the
  original's, so rename it in Splunk to tell the two apart in the data model
  list.
- A private object is cloned privately, for the same owner.
- The row's × drops the clone.

### Objects in an app's default folder

An object that ships in an app's `default/` folder shows a lock and the
`default` badge. Splunk cannot move or delete such an object, so the page
cannot either. (Splunk still lists move and delete actions for a report in
a default folder, then refuses them; the page goes by Splunk's `removable`
flag instead. Should Splunk refuse a move anyway, the page stages a copy in
its place and asks you to apply again.) It can be copied to another app (dragging it there stages a
copy), and its permissions can still be changed. Where Splunk offers it, it can also be disabled and
enabled: see [Disabling and enabling objects](#disabling-and-enabling-objects). Whether an object is locked comes from Splunk itself
for each object, not from a list kept by this app.

Lookup table files are not split into default and local folders, and Splunk
lets them be moved and deleted.

#### An object that also has local changes

When an object that ships in `default/` also has a stanza in the app's
`local/` file (a setting changed on top of the shipped one), its lock and its
disabled **Delete object** button say so: "It has local changes, which only an
edit of `etc/apps/<app>/local/<conf>.conf` can remove." (`etc/system/local/<conf>.conf`
for the `system` app.) **How this page works** says the same in plain text. No delete is
offered, because Splunk refuses it and no REST call removes only the local
layer (see [Why local settings cannot be deleted](#why-local-settings-cannot-be-deleted)).
To go back to the shipped settings, edit that local file.

The file is named only for accounts with `admin_all_objects` (the page reads
the file to find out, as the settings list does), and only for objects that
are a stanza of a configuration file: reports, macros, event types, search
time transforms and lookup definitions, workflow actions, time ranges, data
models, KV store collections and alert actions. Field extractions, aliases,
calculated fields, automatic lookups, source type renaming, tags, dashboards,
navigation and panels are not covered (their details panel shows the `local`
layer badges).

### Disabling and enabling objects

**Disable** and **Enable** in the selection bar, and **Disable object** or **Enable object** in an
object's panel, stage a disable or an enable like any other change: the object shows `will be
disabled` or `will be enabled` with a ×, and **Apply** writes it after the confirmation counts it
(`Apply changes to 2 objects: disable 2 objects?`). Disabling stops an object without deleting it
(a report stops running, a macro stops expanding) and **Enable** undoes it. Nothing is written
until **Apply**.

- **A mixed selection works.** An object already in the state asked for is not staged, and the
  message counts it (`1 was already disabled.`). One that cannot be toggled is left alone with the
  reason, and one staged for deletion is named as left alone. Nothing is refused as a whole.
- **Why an object cannot be toggled** is decided for each object, and each reason has its own
  sentence, in the message and beside the panel's disabled button: its type cannot be (Splunk
  cannot disable or enable it through its REST API), Splunk does not offer the action for this
  object, or your account cannot change it.
- **Types.** Reports and alerts, dashboards, macros, event types, tags, field transformations,
  lookup definitions, workflow actions, time ranges and KV store collections. Not offered: field
  extractions, field aliases, calculated fields, automatic lookups, source type renaming, lookup
  table files, alert actions, data models, navigation menus and prebuilt panels. Splunk lists a
  disable action for a data model and then refuses it (`This handler does not support the
  enable/disable action`), so the page goes by type and never trusts the link alone. Navigation menus
  and prebuilt panels have not been tried on a local object, so they are not offered. A dashboard that
  ships in an app's default folder lists no action, so it is not offered either; one created through
  the REST API is.
- **An account that cannot write the object** (a `user`-role account looking at an administrator's
  shared macro, observed on 10.6.1) is told so: the object is not offered, with `Your account cannot
  change this object.`, and a request sent anyway is refused for that object with nothing changed.
- **Owner and sharing are kept.** Disabling or enabling changes only the object's `disabled`
  setting: the owner, sharing, roles and app stay as they were, and a private object stays private.
- **Objects in a default folder.** A report that ships in an app's default folder can be enabled and
  disabled (Splunk writes it as a local override). Its lock stays and **Delete** stays refused.
- **With other changes.** A disable or enable can go with a move, a permission change and edited
  settings, and is written last, in the app and namespace the object ends up in, then read back
  from Splunk. It cannot go with a copy or a deletion. Staging a copy replaces a staged disable or
  enable, and the reverse, and the page says so (`Replaced the staged copy with a disable`). Staging
  a deletion drops it, and an object staged for deletion is left alone by **Disable** and **Enable**
  (its panel button stays unavailable until **Keep this object**).
- **When the check cannot be made.** If Splunk takes the disable or enable but the object cannot then
  be read back (for example Splunk answers HTTP 503), the object counts as applied and is no longer
  staged. Its message says what was done and then `Saved, but Splunk could not be asked for its new
  state to check it (<reason>). Reload to see what Splunk holds.` Every such message is shown, however
  many objects were changed, in an information box instead of the green one (after the failures when
  there are any). An answer that the object is not found is still an error.
- **Already in that state at Apply.** If someone else changed it meanwhile, the object is skipped
  (`... was already disabled; nothing was changed.`), which counts as neither applied nor failed.
- **Refused.** Splunk's reason is shown for that object and the change stays staged. If a move or a
  permission change was written and the disable then failed, the message says which part was done
  and only the disable stays staged, on the object where it now is.
- Each write is logged as `action=disable` or `action=enable` (see [Recent changes](#recent-changes)),
  also when it could not be checked, which adds a warning to the log saying so.

Disable and enable use only Splunk's own `<object>/disable` and `<object>/enable` actions. Writing
`disabled=` to the object itself is never used: on a lookup definition Splunk answered 404 and
rewrote the stanza with only `disabled = 1`, which destroyed the definition (observed on 10.6.1).

### Changing an app's permissions

**Permissions...** in an app's title changes the app itself, not its objects:
the roles that may read and write it, and **Sharing for config-file-only
objects** (the same two settings and wording as Splunk's own **Apps > Manage
Apps > Permissions** page). The owner and the app's **Visible** setting are not
changed here, and **New app...** and **Clone...** still leave a new app with
splunkd's defaults.

- It stages like every other change: the box is outlined, shows a
  `permissions changed` badge with a ×, and **Apply changes to the permissions
  of 1 app** writes it after the confirmation. A refused app is named with
  splunkd's reason and the others still apply.
- An app with a staged permission change stays on show whatever the filters,
  **Hide apps with no matching objects** and the built-in tick box say.
- Choosing no read role is allowed. The panel says `No role will be able to
  read this app.` and the confirmation names the app; declining it writes
  nothing.
- The app's current owner is kept: the page sends none.
- A power user (the `power` role) sees the app but not the button; splunkd
  reports it as not changeable for that account, and a request sent anyway is
  refused for that app (`You are not allowed to change the permissions of the
  app ...`) with nothing written. (Observed on Splunk Enterprise 10.6.1.)
- Each change is logged as `action=app_acl` with the app and the sharing, read
  and write values.

### How changes are applied

- Each object is re-read just before it is changed. If it is no longer where
  the page saw it (someone moved, renamed or deleted it meanwhile), it is not
  touched, the page says so, and a reload shows where it is now.
- A name or value in an Apply holding half of a character that needs two parts,
  such as a cut-off emoji, refuses the whole Apply before anything is written, new apps
  and app permissions included (`Change 1: the value of "definition" contains a
  character that is not valid text.`).
- A move keeps the object's owner and sharing. A private object stays private
  to its owner.
- When one object is moved and re-permissioned, the move happens first and
  the permissions are set in the new app. If the move works but the
  permissions are refused, the page says so and keeps the permission change
  staged to retry.
- Settings are written first, then the move, then the permissions, and a disable or enable last,
  in the namespace and app where the object ends up (a private object shared with an app lives under
  `nobody` afterwards; an action sent to its old namespace made a second, private copy).
- Not atomic across objects. Every object is attempted; any that Splunk
  refuses are listed with its reason and stay staged, while the others are
  applied.

## Configuration precedence

The **Configuration precedence** tab of the App management page (or
`app_management#precedence`) answers "which app's setting wins?". Pick a
configuration file, such as `props.conf`. The tab lists each stanza that has a
setting with different values in different places, and for each such setting
every place it is set, highest priority first. For a file that is not read
at search time, the first is marked **in effect** and the others are marked
**overridden** and struck through.

Like `splunk btool <conf> list --debug`, it reads the `.conf` files of every
app's `default` and `local` folders and of `etc/system`. It does not use the
REST API, because splunkd returns only the merged result there and cannot say
which app or folder set a value. The order is Splunk's global one:

1. `etc/system/local`
2. each app's `local` folder, apps in ASCII order of their directory names
   (uppercase before lowercase)
3. each app's `default` folder, in the same order
4. `etc/system/default`

Settings used at search time (field extractions, lookups, event types and the
like) are resolved per app instead: the app a search runs in, and each
object's sharing, decide which value applies. The tab shows the global order
only. For files read at search time (`props`, `transforms`, `macros`,
`eventtypes`, `tags`, `savedsearches` and others) it says so above the list,
and labels the values **first in global order** and **later in global
order**, with none struck through, rather than claiming one is in effect
everywhere. The explanation of the order is under **How the order works**.

| Control | What it does |
| --- | --- |
| Configuration file | Which `.conf` file to show. `passwords.conf` is never read. |
| **Filter stanzas** | Shows only stanzas whose name contains the text. |
| App list | Shows only stanzas that app sets something in. The list is at most 200px wide, so a long app name is cut short with an ellipsis (the open list shows every name in full), and hovering over the chosen name shows all of it. The toolbar, **Reload** included, stays on one row at 1440px wide with `props.conf` chosen. |
| **Include stanzas without conflicts** | Lists every stanza, not just those with conflicting values. |
| **Show N more settings set in one place only** | In a stanza, also lists the settings only one file sets. |

A setting set to the same value in two places is marked **same value**: it is
overridden, but nothing changes. Passwords, keys and tokens (`pass4SymmKey`,
`sslPassword` and the like) are marked **secret, hidden**: the tab shows where
they are set, never their values. Secrets are recognised by the setting's
name (ending in `password`, `pass4SymmKey`, `secret`, `token`, `_key` and
similar), so a secret inside an ordinary-looking value, such as a webhook URL,
is shown to the administrator viewing the tab.

The tab is read-only. It needs the `admin_all_objects` capability (which
`admin` and `sc_admin` hold), because reading the files bypasses Splunk's
per-object permissions.

## Recent changes

**Recent changes** is a read-only list of the changes made through Easy Admin,
newest first. It reads `easyadmin.log` (see
[Permissions and security](#permissions-and-security)) from the `_internal`
index, with the search permissions of the person who opened it. It does not
elevate: a user sees only what their own roles may search.

Each row is one change:

| Column | Holds |
| --- | --- |
| **Time** | When the change was logged, to the second. |
| **User** | Who made it. |
| **Page** | **Role management**, **User management**, **Index management** or **App management**. A refused **Save (too large)** names the page it came from: Role management, User management or Index management. Refusals logged before version 1.41.0 did not record the page, so they still read **Role or User management**; they are not hidden. |
| **Action** | What was done: Edit role, Create role, Delete role, Edit user, Edit index, Create index, Move object, Copy object, Clone object, Change object permissions, Change object settings, Delete object, Disable object, Enable object, Create app, Change app permissions, Export app, Export objects. Three more are refusals of a request over the size limit: Save (too large), Apply (too large) and Export (too large). **Change object (refused)** is a change to an object that Splunk refused. |
| **Changed** | The role, the user or the app. For an object, its type, its name and its app, and the app it went to for a move or a copy (`macro "name" in search to launcher`). For an object export, how many objects. A request refused for its size has no single target and reads **The whole request**. |
| **Result** | **Applied** when Splunk accepted the change. **Not applied** when Splunk refused it, or when it did not fully take effect (for example a settings edit that did not reach its file). |
| **Details** | What was written, as the log records it: the attributes of a role edit, the names (never the values) of the settings changed, the permissions set, or Splunk's reason for a refusal. Cut at 300 characters, with `...`. |

Three filters sit above the list: **Time range** (last 7 days to start), **User**
(everyone who made a change in that range) and **Action**. The list shows 50 rows a
page and says how many changes the range holds. When no change matches, the page
says so and what to do (widen the range, or choose All users and All actions)
instead of showing only an empty table.

What it leaves out: a read of the **Configuration precedence** tab, which changes
nothing, and the log's diagnostic lines. A save, settings edit, disable or enable that Splunk took
but could not then be asked to check reads **Applied**; the warning that it was not
checked is one of those diagnostic lines.

A copy or a clone is logged once its permissions are set, so one that Splunk refuses
the permissions of (and that is removed again) appears only as **Not applied**, not
also as **Applied**. Before version 1.42.0 the **Applied** line was written first;
rows logged then stay as they were.

**Who sees it.** The page uses the same access as the rest of the app (`admin` and
`sc_admin`). A user who can open it but whose roles cannot search `_internal`
sees an explanation of what is missing and who can grant it (an administrator adds
`_internal` to the searchable indexes of one of their roles) in place of the list,
never an empty table. While that check runs the page says so, and if Splunk refuses to
run it the page says that it could not check and what to do, instead of staying blank.

**How far back it goes** is as far as `_internal` keeps its events. On the
test instance, 10.6.1, that is 30 days (`frozenTimePeriodInSecs = 2592000`); yours
depends on the index's retention. On that instance the list for the last 7 days
(about 10,800 rows) came back in about a second and 30 days (about 30,000 rows) in
about two.

**For your own searches.** `default/props.conf` gives every `easyadmin.log` event
four fields at search time: `user`, `action`, `object` and `result` (`Applied` or
`Not applied`), the same ones the page shows. They are exported to every app, so
they appear in the Search app too:

```
index=_internal source=*easyadmin.log action=move result="Not applied"
```

They are calculated from the start of each line, not read from `key=value` pairs
in it, because a role edit logs the values that were written: with automatic
extraction a search filter of `user=x action=delete` made a role edit read
`action=delete` (observed on 10.6.1). The fields change nothing that is indexed,
so they apply to events already in `_internal` and need no restart. The stanza is
for the file (`source`), not a source type, because Splunk learns a source type
for a file in `var/log/splunk` itself and it varies (observed on 10.6.1:
`easyadmin-2`, `easyadmin-133`, `easyadmin-too_small`).

The page searches through two macros, which are private to the app:
`` `easyadmin_audit_index` `` (`index=_internal`) and `` `easyadmin_audit` ``
(that index and `source=*easyadmin.log`). If your administrator sends the log
to another index, change the first.

## Permissions and security

The app never elevates. Every read and write is made to splunkd with the
session of the user who is logged in, so Splunk applies that user's own
capabilities:

- Saving needs `edit_roles` or `edit_roles_grantable` (what `sc_admin` holds on
  Splunk Cloud). Without either, the page is read-only.
- Deleting a role is made with your own session as well, so Splunk's `edit_roles` check
  applies. The page is stricter than Splunk in three places, each checked again by the
  server: it needs `edit_user` (to know that no user is left without a role), it never deletes
  a role you hold, and an account with only `edit_roles_grantable` may delete only its
  grantable roles. To tell a built-in role from your own, the handler reads
  `etc/system/default/authorize.conf` and each app's `default/authorize.conf`, read-only, with
  the same size and link checks as Configuration precedence; no setting from them leaves the
  server, only which of the roles you already list is built-in.
- After deleting a role, the page deletes that role's `[role_<name>]` object in Splunk's user
  preferences (its default app, and anything else set there for that role), with your own
  session, so Splunk's permissions decide. It does this only for a role it has just deleted.
- Role management lists the apps (`/services/apps/local`, as User management does) with
  your own session, for the Default app choice and to check a name; Splunk leaves out apps
  your account cannot read.
- A role's default app is written to Splunk's user preferences (`user-prefs`), which on the instance
  observed only `admin` (and accounts holding `admin_all_objects`) could write. The page reads each role's object with your own session (it is
  readable by everyone, observed) and locks the field only where Splunk reports `can_write`
  false; the lock is a courtesy, never a check: the endpoint sends every write with your session
  and Splunk's own permissions decide, so a hand-made request is refused the same way and is
  reported accurately. Only `role_*` objects are read, and only the answer and the role names
  Splunk lists as writers reach the page.
- With `edit_roles_grantable`, Splunk limits which roles and values the user
  may grant, exactly as it does in Settings. Refusals are reported per role.
- Saving on User management needs `edit_user`. Without it the page is
  read-only. Splunk also limits what an editor may see and grant: a user with
  `edit_user` and no more sees only the roles and users it may grant, and
  asking to grant a role it may not is refused. A user without `edit_user` sees
  only their own row. (Both observed on Splunk Enterprise 10.6.1.)
- The user count on Role management needs `edit_user` too, because without it
  Splunk lists only your own user and a count made from that would be wrong. The
  page makes no request for users then, and shows `users not shown`. An editor
  whose list Splunk narrows sees counts of the users that account can see, which
  is the list the link opens.
- Saving on Index management needs `indexes_edit`, and Splunk checks it, and your permission on each
  index, on every write: the endpoint has no capability line of its own and adds no privilege (a plain
  user's save was refused in the live test and changed nothing). Index names are checked against the
  list Splunk gave you, setting names against the six the page edits, and values before anything is
  written. Creating an index also needs `indexes_edit` and an enabled app you can write to (checked
  against Splunk's own list at the moment of the save, never taken from the page); a new index's name is
  matched against an allow-list, `default` and `kvstore` are refused, and no path is accepted, so an index
  cannot be pointed at another index's folder. The page talks only to the local Splunk.
- The app is visible to `admin` and `sc_admin` by default. To open it to
  another role, change the app's read permission with **Permissions...** on the
  App management page, or in **Apps > Manage Apps**.

On the App management page, what you can move, re-permission or delete is
what Splunk lets your account do in **Settings > Knowledge**. Anything it
refuses is listed with Splunk's reason. Creating or cloning an app needs the
`admin_all_objects` or `edit_local_apps` capability (the two Splunk names when
it refuses a create); an account with neither gets HTTP 403 and no buttons. The
page sends only the app's ID, label, visibility, description, author and
version, with the `barebones` template. It never sends the settings with which
Splunk installs an app from a file or a URL, and the endpoint refuses a request
that carries them.

User edits are logged with the user who made them, the user changed, the
roles written and the names (never the values) of the other fields. No password
is handled.

Exporting an app needs `admin_all_objects` as well, because the files are
read from disk; a package never holds `passwords.conf`.

Index edits (the index, its app and the old and new value of each setting, which are not personal data), role edits, object moves, copies, permission changes, settings edits (the
names of the settings, never their values), disabling, enabling and deletions, app creations,
changes to an app's own permissions and
app exports (user, app, merged or not, contents, format, file count and size, never content)
are logged to
`$SPLUNK_HOME/var/log/splunk/easyadmin.log`, with the user, the role or
object, and what was written. The [Recent changes](#recent-changes) page reads
this log; to search it yourself:

```
index=_internal source=*easyadmin.log
```

## REST endpoints

Each page is backed by one endpoint, which can also be scripted.

A save in which a name or value holds half of a character that needs two parts (in JSON, `"\ud800"`
with no second half) is refused with HTTP 400 and writes nothing, the `previous` values included.
What an endpoint ignores is not checked: an unknown key in a change, or the `read` and `write` lists
of a private object.

An answer from splunkd that the app cannot read (an entry without a name or without its content, for
example) counts as a failed request. The message is `splunkd returned an unexpected answer for
<path>; see easyadmin.log on the search head`, where `<path>` is the splunkd path that was asked
for, and the log says what was wrong with the answer without quoting it. The endpoint answers
HTTP 502, or carries on where it already does when a list fails (for example Role management's user
counts and app choice, or App management's list of one object type). A save does not change a role,
user, index or object it could not read: it reports that one as failed and goes on with the rest.
When the unreadable answer is to the check after a write, the write has already been made: an index
save, a user save and a disable or enable then count as saved, with a note that they were not checked.

### Role management

```
GET  /services/easyadmin/roles
POST /services/easyadmin/roles
```

`GET` returns `roles`, `can_edit`, `user_roles`, `users_shown`, `users_note` and `tabs`. Each
entry of `roles` has `users`: `{"count": n, "names": [...]}` with the exact count and at most
50 names, or `null` when the counts are not shown (`users_shown` is then false, and
`users_note` holds the reason when Splunk refused to list the users). A checkbox tab
(`"type": "matrix"`) has `fields`, `columns` and, per role and attribute,
`explicit` entries and an `effective` map of other items to the reason. On the
index and capability attributes the reason is `Inherited from imported role
<name>` or `Matched by wildcard <entry> inherited from imported role <name>`,
where `<name>` may be followed by `(through <direct import>)`, `and <n>
other(s)` or both (see [Reading a checkbox](#reading-a-checkbox)); where Splunk
reports an entry as inherited and no role in the answer lists it, both end `from
an imported role` instead. A wildcard entry on the role itself gives `Matched by
wildcard <entry> on this role`. On `imported_roles` the reason is `Inherited from
imported role <name>`, where `<name>` is a role that imports the shaded one, with
the same `(through ...)` and `and <n> other(s)`. A
settings tab (`"type": "settings"`) has `fields` (with a `kind` of `int`,
`text` or `list`; an `int` field also has the `minimum` and `maximum` the
endpoint accepts: 0 for the five limits, -9007199254740991 for the two time
fields, 9007199254740991 for all) and, per role and attribute, `value` and `imported`.

`GET` also returns `clone_copies`, the attributes a clone copies from its source besides the
fields the tabs show. Each entry of `roles` has `delete`: `null` for a role with no Delete (a
built-in role, or a page that cannot edit), else `{"allowed": true, "reason": null}` or
`{"allowed": false, "reason": "..."}`; and its `users` also has `sole`, how many users hold only this
role, and `sole_names`, the first 50 of them.

`POST` takes a JSON body (or a form field `changes` holding the same list):

```json
{"changes": [
  {"role": "analyst", "field": "srchIndexesAllowed", "item": "web", "grant": true},
  {"role": "analyst", "field": "capabilities", "item": "schedule_search", "grant": false},
  {"role": "analyst", "field": "srchJobsQuota", "value": "6", "previous": "3"}
]}
```

`previous` is the value the change was based on. The response has one result
per role with `status` of `created`, `updated`, `unchanged` or `error`, plus `created`,
`updated`, `unchanged` and `failed` counts.

To create roles, add `new_roles` (a JSON body, or a form field holding the list): each is
`{"name": "analyst_web", "clone_of": "analyst"}`, where `clone_of` is an existing role or
`null`. A change may name a new role, to grant it something or to set a setting; `changes` may
then be empty or absent. A new role is not revoked from (HTTP 400), and `clone_of` cannot name
another new role of the same request. The result of a role that was created has `status`
`created`; one created but not fully saved has `status` `error` and `"created": true`. A name
must be lower-case letters, digits, `_`, `-` and `.`, starting with a letter or digit, at most
100 characters, each named once; at most 100 new roles per request. A malformed `new_roles`, or
a hidden attribute in `changes`, is refused with HTTP 400 and nothing is written.

To delete roles, add `delete_roles`, a list of role names (a JSON body, or a form field holding
the list); `changes` may then be empty or absent. A result has `status` `deleted` or `error`
(`Not deleted: <reason>`), and the response has a `deleted` count besides the others. A
`delete_roles` that is not a list, holds more than 100 names, a name that is not a non-empty string
without surrounding spaces, `.` or `..`, or a control character, names a role twice, names a role
that is also in `new_roles`, named by a change, or granted as an import by a change of the same request,
is refused with HTTP 400 and nothing is written, the creates and edits sent with it included. A
refusal of one role (built-in, held by you, a user's only role, no `edit_user`, outside your
grantable roles) is an `error` result for that role and Splunk is not asked. At most 5000 changes per request, at most
1000 values in one list setting, at most 4096 characters in one value and a
whole number within its `minimum` and `maximum` (HTTP 400 otherwise) and at most 16 MB of
request body; a larger body is refused with HTTP 413 before it is read, and
nothing is written.

### User management

```
GET  /services/easyadmin/users
POST /services/easyadmin/users
```

`GET` returns `can_edit` (the caller holds `edit_user`), `user_name` (the
caller), `roles` (every role the caller may see, with its `imported_roles`),
`apps`, `fields` (the settings table's columns) and `users`. The `tz` and `email` fields carry
`pattern`, a JavaScript regular expression for the shape `POST` requires, and `tz` also `names`, the
time zone names the search head's Python knows (absent when it knows none, and then only the shape is
required). The page checks a typed value against these, and a saved one before offering to copy it;
`POST` checks it again. Each user has
`name`, `type`, `editable`, `reason` (why not, or null), `roles`, `inherited`
(other roles reached through them, each with the reason: `Inherited from role
<name>` when a role the user holds imports it, else `Inherited from imported role
<name> (through <held role>)`, and `and <n> other(s)` when more roles reached
import it), `realname`, `email`, `tz`,
`defaultApp` (the user's own choice, empty when inherited),
`defaultAppEffective`, `defaultAppSource` (`tz` and `defaultApp` are both null, and these two empty,
when Splunk did not report the user's time zone and default app to the caller; before version 1.61.0
they were all empty then), `locked_out`, `last_login` (epoch seconds of the
last successful sign-in, or null), `last_login_status` (`signed_in`, `never` or
`not_reported`) and `last_login_days` (whole days before `server_time`, or null). The top
level also has `last_login_reported` (whether Splunk gave a sign-in time for any listed
user) and `server_time` (the server's clock, epoch seconds).

Each entry of `roles` also carries `access`, the role's own values (never Splunk's `imported_`
ones) that the page merges for the panel: the lists `srchIndexesAllowed`, `srchIndexesDefault`,
`srchIndexesDisallowed` and `capabilities`, the text `srchFilter` and `defaultApp`, and the whole
numbers `srchJobsQuota`, `rtSrchJobsQuota`, `srchTimeWin`, `srchTimeEarliest`, `srchDiskQuota`,
`cumulativeSrchJobsQuota` and `cumulativeRTSrchJobsQuota` (null when absent). `limits` lists those
seven with their label and whether the page combines them across roles (`combined`).

`POST` takes a JSON body (or a form field `changes` holding the same list):

```json
{"changes": [
  {"user": "alice", "field": "roles", "item": "power", "grant": true},
  {"user": "alice", "field": "email", "value": "alice@example.com", "previous": ""},
  {"user": "bob", "action": "unlock"},
  {"user": "bob", "action": "force_password_change"}
]}
```

`field` is `roles` (with `item` and `grant`) or one of `realname`, `email`,
`tz` and `defaultApp` (with `value` and the `previous` value the change was
based on). `previous` is null for a `tz` or `defaultApp` the model gave as null: such a change is
refused if Splunk now reports the setting, and is otherwise sent to Splunk, whose answer is that
user's result. A change based on a value that Splunk no longer reports is refused, and nothing is
written for that user. An `action` is `unlock` or `force_password_change`. The response has
one result per user with `status` of `updated`, `unchanged` or `error`, plus
`updated`, `unchanged` and `failed` counts. The `message` of an `updated` result
is empty unless Splunk took the write but could not then be asked for the user's roles. At most 5000 changes per request, at most
1023 characters in a `realname`, `email` or `tz` value (HTTP 400 otherwise; the
model's `fields` give it as `max_length`) and at most 16 MB of request body; a
larger body is refused with HTTP 413 before it is read, and nothing is written.

### Index management

```
GET  /services/easyadmin/indexes
POST /services/easyadmin/indexes
```

`GET` returns `can_edit` (the caller holds `indexes_edit`), `user_name`, `server_time`, `fields` (the
six editable settings, each with `name`, `label`, `kind`, `minimum`, `maximum` and `words`), `apps`
(`[{name, label}]`: the enabled apps the caller can write to, sorted by label; empty without
`indexes_edit`), `default_app` (`search` when offered, else the first, else null), `apps_error` (why
`apps` is empty when Splunk would not list the apps, else empty), `max_new` (100) and `name_max` (100),
and `indexes`. Each index has `name`, `app`, `datatype` (`event` or `metric`), `internal`, `disabled`,
`editable`, `reason` (why not, or null), `size_mb`, `events`, `earliest` and `latest` (epoch seconds, or
null), `home_path`, `cold_path` and `values` (each editable setting as text).

`POST` takes `{"changes": [{"index", "field", "value", "previous"}, ...], "new_indexes": [{"name",
"datatype", "app", "clone_of", "values"}, ...]}` (or form fields `changes` and `new_indexes` holding
those lists as JSON; `changes` may be empty when `new_indexes` is not). `previous` is the value the page
loaded: an index whose value differs is refused. A new index's `datatype` is `event` or `metric`, or null
for a clone (`clone_of` names the index it copies; the server reads that index again and takes its type);
`app` must be one of the `apps` offered; `values` holds only the six settings, each a non-empty string
(leave a setting out for Splunk's default). Paths cannot be sent. One bad value, a malformed or reserved
name, an unknown or unwritable app, an unknown `clone_of`, a name sent twice, more than 100 new indexes
refuses the whole request with HTTP 400 and writes nothing. Otherwise the answer is
`{results: [{index, status, message}], created, updated, unchanged, failed}`, `status` being `created`,
`updated`, `unchanged` or `error` with Splunk's reason. A result of a create also carries `created`:
`false` for a refused one ("Not created: ..."; a name already in use is one), `true` for an index that
exists even when `status` is `error` ("Created, but Splunk did not apply ... as written."). The creates are
done first, then the edits. An `updated` result carries a message only when Splunk took the write but
could not be asked for the new value afterwards; the page shows it and a Reload shows what Splunk holds. A body over 16 MB is refused with HTTP 413 before it is read.

### Configuration precedence

```
GET /services/easyadmin/conf
GET /services/easyadmin/conf?conf=props
GET /services/easyadmin/conf?conf=props&all=1
```

Needs `admin_all_objects`. Without `conf` it returns `confs`, the names of
the `.conf` files found. With `conf` it returns `order` (the folders that
have that file, highest priority first) and `stanzas`: each with its
`conflicts` count, the `apps` that set something in it, and `settings`, plus
`search_time` when the file is read per app at search time. Each
setting has `conflict`, `overridden`, `secret` and `sources` (`app`, `layer`,
`value`, `effective`), highest priority first. Only stanzas with a conflict
are returned unless `all=1`.

### App management

```
GET  /services/easyadmin/apps
GET  /services/easyadmin/apps?type=macro&ns=nobody&app=search&name=my_macro
GET  /services/easyadmin/apps?export=my_app&merge=1&contents=config&format=tgz
POST /services/easyadmin/apps
```

`GET` with `export` returns one app's package instead of the model (see
[Exporting an app](#exporting-an-app)): `filename`, `bytes`, `files`, `merged`,
`contents`, `format`, `excluded` (the paths left out) and `data`, the package as
base64. `merge` is `1` (the default) or `0`; `contents` is `all` (the default)
or `config`; `format` is `spl` (the default) or `tgz`. It needs `admin_all_objects` (403 otherwise); a name
that is not an installed app is 404, a malformed name or a `merge`, `contents` or `format` value is 400,
and an app over the size limits is 413. The model has `can_export`, true for
callers who may export.

The model has `users` (the user names Splunk lists for the caller) and
`users_complete`, true only when the caller holds both `edit_user` and
`admin_all_objects` and the users list loaded without error. The page offers
"Owner no longer exists" only then, because splunkd lists only the caller
without `edit_user`, and only the users the caller may grant with `edit_user`
alone.

`POST` with `export_objects` instead of `changes` returns an export of the
selected objects and changes nothing (see
[Exporting knowledge objects](#exporting-knowledge-objects)):
`{"export_objects": [{"type": "macro", "ns": "nobody", "app": "search", "name": "m"}],
"mode": "local", "files": "bundle", "permissions": false}`. `mode` is `local` (the default) or
`merged`, `files` is `bundle` (the default) or `each`, `permissions` is a boolean. The answer has
`filename`, `bytes`, `files`, `objects`, `mode`, `file_mode`, `permissions`, `from_default` (the
objects whose default settings were exported because nothing was local), `not_exported` (each
with a `reason`) and `data`, the `.zip` as base64. It needs `admin_all_objects` (403 otherwise); a
malformed selection or option, more than 2,000 objects, or nothing exportable is 400, and a
selection over 64 MB is 413. A request body over 16 MB is 413 too, refused before it is read with
"Nothing was exported. This export is 17.2 MB, and one export can send at most 16 MB. Export fewer
objects at a time."

`GET` returns `server_ms` (how long the app took to build the model, in
milliseconds), `types`, `apps` (with `label`, `builtin` and `target`, whether
objects can be moved into it), `objects`, `roles`, `users` and `warnings`
(object types your account cannot list). Each object has `type`, `name`,
`app`, `ns` (the namespace it lives in: its owner for a private object,
`nobody` otherwise), `owner`, `sharing`, `read`, `write`, `movable`,
`copyable`, `copy_reason` (`null`, `alertaction` or `global_tag`: why it cannot be
copied), `cloneable`, `disabled`, `toggleable` (whether it can be disabled or enabled) and `toggle_reason`
(`null`, `type`, `not_offered` or `no_write`: why not), `removable`, `can_change_perms` and `local_file` (the path of the local file that
holds a stanza of a locked object, or `null`; only filled in for callers with
`admin_all_objects`, see [An object that also has local changes](#an-object-that-also-has-local-changes)). With `type`, `ns`, `app` and `name`, it
returns that one object with its `settings` (all, as splunkd reports them) and,
for callers with `admin_all_objects`, `explicit`: the settings set in its own
files, each with `name`, `value`, `layer` (`default`, `local` or `user`),
`truncated`, `secret` and `overrides` (the values it hides, lowest layer
first). It also has `editable`, `edit_layer` (`local` or `user`, where an edit
lands) and `edit_note` (why it is not editable: `kind`, `capability` or
`write`), `addable` (setting names splunkd lists that the object does not
set), `addable_patterns` (the patterns it reports) and `free_text`.

`GET` also returns `can_create_apps` (whether your account holds
`admin_all_objects` or `edit_local_apps`), and each app has `description`
and `author`.

`POST` takes one entry per object, addressed where the page saw it:

```json
{"changes": [
  {"type": "macro", "ns": "nobody", "app": "search", "name": "my_macro", "move_to": "my_app"},
  {"type": "savedsearch", "ns": "nobody", "app": "search", "name": "Errors",
   "acl": {"sharing": "global", "owner": "nobody", "read": ["*"], "write": ["admin"]}},
  {"type": "view", "ns": "alice", "app": "search", "name": "old_dashboard", "delete": true}
]}
```

`copy_to` (an app name) creates a copy there instead of moving; it cannot be
combined with `move_to` or `delete`. `clone_as` (a new name) creates a second
object of that name in the same app and namespace, with the original's settings,
owner, sharing and roles. It stands alone in its entry (no `move_to`, `copy_to`,
`acl`, `settings` or `delete`), must differ from `name` and have no leading or
trailing spaces, and is refused for the types that cannot be cloned (see [Cloning an object](#cloning-an-object)). An object
can have several clone entries. The result's `key` is the new object's key, not
the original's. Clones run before the other changes in the request, and one
whose name already exists is reported as an error and not overwritten. `settings` is a list (at most 200) of
`{"name", "value", "previous"}`, where `previous` is the value the caller read
(`null` for a setting the object did not set) and an edit is refused when the
file has another; it can go with `move_to`, `copy_to` and `acl`, not with
`delete`, and its names and values are validated (no `=`, `[`, `#`, `eai:` or
secret names, values up to 65536 characters, control characters other than
newline and tab refused; half of a character that needs two parts is refused in both). Each result
also has `settings_applied`. `acl` always carries `sharing` and `owner`; `read` and `write` are ignored for
`"sharing": "user"`. An empty `write` list leaves no write roles. `disabled` is `true` to disable and
`false` to enable (a real boolean: `1` and `"true"` are refused). It can go with `move_to`, `acl` and
`settings`; it is refused with `delete`, `copy_to` and `clone_as`, and for a type that cannot be
toggled (HTTP 400, nothing written). The object is re-read first, and refused when Splunk lists no
such action for it or the caller cannot write it. The response
has one result per object with `status` of `applied`, `skipped` (already in the state asked for) or
`error`, its `message`, `unchecked` (true when Splunk took a disable, an enable or a settings edit but the
object or its file could not then be read back; `status` is `applied` and the message says so), `moved_to` when it was moved,
`acl_applied` when its permissions were written
and `now_key` when the object is now somewhere else than its `key`, plus `applied` and `failed`
counts (`skipped` is in neither). At most 2000 objects per request, and at most 16 MB of request body
(measured in bytes, before the change list is read): a larger request is refused
with HTTP 413 and nothing is written.

To create apps, add an `apps` list (at most 20) beside `changes`; `changes`
may then be empty:

```json
{"apps": [{"name": "my_app", "label": "My App", "visible": true,
           "description": "Optional", "author": "Optional", "version": "1.0.0"}],
 "changes": [{"type": "macro", "ns": "nobody", "app": "search", "name": "m", "copy_to": "my_app"}]}
```

Only those six keys are accepted (`version` defaults to `1.0.0`, `visible` to
`true`); anything else, such as `template` or `filename`, is refused with HTTP
400, as are an ID or label that breaks the rules above and an ID that exists
(ignoring case). A caller without the capabilities gets 403. Apps are created
first. The response gains `apps` (one `name`, `status` and `message` per app,
counted in `applied` and `failed`) and `restart_required`, read from splunkd
once everything has run. A change whose `move_to` or `copy_to` names an app that
was not created is not attempted and is reported as an error.

To change an app's own permissions, add an `app_acls` list (at most 500, one
entry per app, each app named once); `changes` and `apps` may then be empty:

```json
{"app_acls": [{"app": "my_app", "sharing": "global", "read": ["admin", "power"], "write": ["admin"]}]}
```

Only `app`, `sharing` (`app` or `global`; `user` is refused, an app cannot be
private), `read` and `write` (lists of role names, none containing a comma) are
accepted; the owner is never taken from the request but read from the app. The
app is read first: one that is gone is reported as no longer installed, and one
splunkd says the caller may not change, or may not share at that level, is
refused without a write. They are applied last, after the objects. The response
gains `app_acls` (one `app`, `status` and `message` per app, counted in
`applied` and `failed`). A bad entry refuses the whole request with HTTP 400
before anything is written. `GET` gives each app `sharing`, `owner`, `read`,
`write`, `can_change_perms`, `can_share_app` and `can_share_global`.

## Limitations

- Only what the role editor can change (see [The tabs](#the-tabs)). For
  the other attributes, such as `srchIndexesDisallowed` or the KV store deny
  lists, edit `authorize.conf`.
- The Providers tab takes provider names as text; it does not list the
  federated providers defined on the instance or check that a name is a
  transparent-mode provider, as the editor does.
- The index list is what the search head knows. In a distributed deployment
  whose indexes are defined only on indexers, add columns by name.
- Built-in roles (any role in a default `authorize.conf`) cannot be deleted here; use
  **Settings > Roles**. Deleting a local role was tried on Splunk 10.6.1 only, not on 9.3 or
  Splunk Cloud, where `sc_admin` holds `edit_roles_grantable` and so is limited to its
  grantable roles.
- Deleting a role leaves its name behind in the `grantable_roles` of other roles, the
  `importRoles` line of the roles that imported it and the read and write permissions of
  objects and apps (see "What Splunk does"): apart from the role's own default app, Easy Admin
  deletes the role and nothing else.
- Users cannot be created or deleted on User management, and passwords cannot
  be set; use **Settings > Users**. Locking an account is not offered (Splunk
  ignores it), and whether a new password has been required cannot be shown
  (Splunk does not report it).
- **Last sign-in** was observed on Splunk Enterprise 10.6.1 for native users only: the
  value is missing for a user who has never signed in, `0` after only a failed sign-in (both
  read `never`), and the time after a successful one, a sign-in through the REST API
  included. It was not observed for SAML or LDAP users, on Splunk 9.3 or on Splunk Cloud
  Platform; there the page says `not reported` wherever Splunk gives no time.
- That Splunk keeps another user's time zone and default app from an account without
  `admin_all_objects`, and refuses its changes to them, was observed on Splunk Enterprise 10.6.1
  only. Wherever Splunk reports none of a user's time zone, default app and its override flag, the
  page offers no change of them, even if that version of Splunk would accept one.
- Users whose type is not `Splunk` are read-only. The `type` values Splunk
  reports for LDAP and SAML users were not observed, so that is a guess made
  safe by refusing everything else.
- User management has been tried on Splunk Enterprise 10.6.1 only: not on
  Splunk Cloud Platform (including the system users it holds, and what
  `sc_admin` may edit), nor on 9.3. Time zone names are checked by the app
  against the names the search head's Python knows, not by Splunk. Where that
  Python has no time zone data, only the shape of the name is checked, on the
  page and by the endpoint alike.
- Field extractions, field aliases, calculated fields, automatic lookups, source type renaming,
  lookup table files, alert actions, data models, navigation menus and prebuilt panels cannot be
  disabled or enabled here, nor can a dashboard that ships in an app's default folder (see
  [Disabling and enabling objects](#disabling-and-enabling-objects)). Disable and enable were tried on
  Splunk Enterprise 10.6.1 only, not on 9.3 or Splunk Cloud Platform.
- App management lists the knowledge object types above. Inputs, indexes and
  search commands are not listed.
- Objects in an app's `default/` folder cannot be moved or deleted (see
  [Objects in an app's default folder](#objects-in-an-apps-default-folder));
  copy them instead.
- Alert actions, and tags shared with all apps, cannot be copied (see
  [Copying objects](#copying-objects)). Tags, props-based objects, navigation
  menus, lookup table files and alert actions cannot be cloned in their own app.
- Copying props-based objects, tags, navigation menus and lookup table files was
  tried on Splunk Enterprise 10.6.1 only, not on 9.3 or Splunk Cloud Platform.
- A local setting cannot be deleted (see
  [Why local settings cannot be deleted](#why-local-settings-cannot-be-deleted)),
  and dashboards, navigation menus, prebuilt panels and lookup table files
  are not edited setting by setting.
- That no REST call removes only the local layer of a shipped object was
  probed on Splunk Enterprise 10.6.1, with a saved search only. It has not
  been probed on 9.3 or Splunk Cloud Platform, nor for other object types.
- Editing settings has been tried on Splunk Enterprise 10.6.1 only. It uses
  splunkd's `configs` REST endpoint and never writes files itself, but it has
  not been tried on Splunk Cloud Platform, nor on 9.3.
- The configuration precedence tab shows Splunk's global order. It does not
  model the per-app order used at search time, or settings in `etc/users`.
- A clone of an app is partial: alert actions, tags shared with all apps and the
  source's `default` navigation menu are left out (see
  [Creating and cloning apps](#creating-and-cloning-apps)). Apps cannot be
  deleted here: splunkd needs a restart to finish a delete, and this page
  never restarts Splunk.
- Creating and cloning apps use Splunk's `apps/local` endpoint. Splunk's REST
  reference says its application endpoints are not available on Splunk Cloud
  Platform, where apps are installed through **Manage Apps** or the Admin
  Config Service, so expect Splunk to refuse there (the page reports its
  reason for each app). This has not been tried on Cloud, nor on Splunk 9.3;
  it was observed on Splunk Enterprise 10.6.1 only.
- Exporting an app packs the folder itself. Splunk's own `package` endpoint
  was probed on Splunk Enterprise 10.6.1 and not used: it is deprecated, writes
  the file under `share/splunk/app_packages` rather than anywhere a page can
  download from, and Splunk Web does not serve it. Export has been tried on
  10.6.1 only, not on 9.3 or Splunk Cloud Platform. On 10.6.1 the `search` app
  (1273 files) exports as a 4.0 MB package in under a second; the 64 MB and
  20,000-file limits are covered by unit tests, and no real app was large
  enough to reach them. Whether Splunk's AppInspect API accepts an app that
  reads other apps' files has not been confirmed.
- Exporting knowledge objects was tried on Splunk Enterprise 10.6.1 only, not on 9.3 or
  Splunk Cloud Platform. Source type renamings and prebuilt panels were not on the test instance, so
  they are covered by unit tests only, and so is the server's refusal of the 2,000-object and
  64 MB limits (the page's own check of the 2,000 was seen in a UI test whose app list was
  stubbed with 2,001 objects, so nothing on the instance was exported). It reads
  the files as saved: staged changes, alert action scripts and KV store data are not included.
- JSON export and import are not in this version yet.

## App icon

The app ships its own icon in `static/`: a ticked checkbox with the MaximumPigs pig,
from the MaximumPigs brand set, instead of Splunk's grey "App" placeholder. The
four files carry Splunk's required names and sizes: `appIcon.png` and
`appIconAlt.png` at 36x36, `appIcon_2x.png` and `appIconAlt_2x.png` at 72x72.
Each is an opaque tile, not a transparent mark.

- `appIcon` (a dark mark on a light tile) is drawn in the sidebar of every easyadmin
  page and beside the app in the home page's app list, in both themes.
- `appIconAlt` (a light mark on a dark tile) is drawn in the Apps menu of the Splunk
  bar, in both themes. That menu is white in the light theme, so the dark tile is
  what keeps the icon readable there; in the dark theme it sits on the near-black menu.

They are copied unchanged from the brand set, so to change the icon, replace
them with the brand set's files of the same names. The app has no
`appLogo.png`: the square mark does not fit its 160x40 banner, so Splunk shows
the app's name as text.

## Compatibility

- Splunk Enterprise 9.3 or later, including 10.x, and Splunk Cloud Platform.
  9.3 is the floor because it is where Python 3.9 became the default
  interpreter. Tested on Splunk Enterprise 10.6.1 only. The tabs match the
  10.6.1 role editor; older versions' editors may offer fewer attributes.
- Runs on Python 3.9 and Python 3.13. `restmap.conf` declares both
  `python.version = python3` and `python.required = 3.9, 3.13`.
- Search head only. Uses the Python modules Splunk ships (`splunk.rest`,
  `splunk.persistconn`); nothing is vendored.
- Opens no outbound network connections and collects no data.

## Installation

Install the `.spl` through **Apps > Manage Apps > Install app from file** on
the search head. On a search head cluster, deploy it with the deployer. If a
page reports that its endpoint was not found, restart Splunk once. Upgrading
to 1.2.0, 1.3.0 or 1.9.0 adds an endpoint, which also needs one restart.

## Author

[MaximumPigs](https://github.com/maximumpigs)

Licensed under Apache 2.0. See [LICENSE](LICENSE).
