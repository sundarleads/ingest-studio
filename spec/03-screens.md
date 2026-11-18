# 03 Screens

The app has a dark menu on the left and the work area on the right.

Menu:

1. The top part has the work items in this order: New ingestion, Specs, Monitor.
2. The bottom part has Setup and the user button. Users do Setup one time only, so it is not at the top.
3. When the app cannot reach the workspace, a box above Setup shows the problem. When all is well, there is no box.
4. The user button shows the initials and the name of the user. A click opens the user panel:
   - The name, the e-mail address and the role (App admin or User)
   - Colours: Teal (default), Ocean, Plum, Forest, Graphite. The layout stays the same. Only the colours of the menu, the buttons and the links change.
   - Text size: Normal or Large
   - The link **Open Setup**
   A click outside the panel or the Escape key closes it.
5. The pin button next to the app name collapses the menu to a narrow bar with icons only. When the mouse is on the bar, or the keyboard focus is in it, the bar opens over the work area. A click on the pin again keeps the menu open.
6. The browser keeps the colours, the text size and the menu state for the user. When the browser cannot keep them, they stay for the open page only.
7. Links that open a workspace page open in a new tab. Links and buttons have no arrows.

Messages:

1. A message that the user must wait for (for example "A load of this ingestion is running.") shows in amber. The API gives HTTP 409 for these messages.
2. Only a real error shows in red. The API gives HTTP 400 for errors that the user can fix.
3. A short message (for example "Storage is saved.") shows at the bottom right for a few seconds.

Long content:

1. The menu stays fixed on the left. The work area scrolls with a normal scroll bar.
2. In Monitor, the ingestion list on the left has its own scroll bar when it is taller than the screen.
3. The Runs panel shows the 10 newest runs. The button **Show older runs** adds 10 more each time.
4. The run details show up to 10 tables. When a run has more tables, the details have their own scroll bar.
5. The Discover and Map screens scroll as one page. The headings of the lane groups stay at the top while their lanes scroll.

Screenshots of the screens are in `docs/images/screens/`.

## 1 Setup

Setup is done one time for the workspace. The screen shows a list of steps on the left and the open step on the right. Only one step is open at a time. Only app admins can save or test a step. Other users see the values and the note "Only app admins can change the setup. You can see the values."

| Step | Required | Fields | Test |
|---|---|---|---|
| 1 Storage | Yes | Bronze schema: a combo box. The user selects a schema of the app catalog from the list, or types a new name. The schemas `app`, `specs` and `landing` are not allowed. | The app service principal can use the catalog, the specs schema and the state volume. A new schema: **Test** shows "The schema <catalog>.<schema> does not exist yet. Save and continue makes it." and makes nothing. **Save and continue** makes the schema. A schema that another principal owns gives a note: the app may not be able to make tables in it. |
| 2 Compute | Yes | Serverless or Classic. Serverless: environment version 2 to 6 (default 4). Classic: Databricks Runtime version (15.4 or later), node type, number of workers. | The values are valid. |
| 3 Warehouse and time zone | Yes | SQL warehouse (list of warehouses that the app service principal can use, for app admins only). Source time zone (default `Asia/Singapore`). | The app runs `SELECT 1` on the warehouse. The time zone is a valid IANA time zone. |
| 4 AI assistance | No | On or off. Serving endpoint name (Unity AI Gateway). | The app sends a short test prompt and gets an answer. |

1. Each step has the buttons **Test** and **Save and continue**.
2. A step shows "Done" when its saved values pass the test.
3. The box "Ready to ingest" shows the number of required steps that are done.
4. The button **Start the first ingestion** is active only when the three required steps are done.
5. Each step has one link to the matching workspace page. It opens in a new tab. Storage: the schema in Catalog Explorer. Compute: Compute. Warehouse: the SQL warehouse. AI assistance: the serving endpoint, or Serving when no endpoint is set. When the app does not know the workspace URL, there is no link.
6. A message shows only in the step that it belongs to. It goes away when the user opens another step.
7. Saved values apply to new runs. They do not change pipelines that exist, except the time zone and compute, which the app applies at the next **Load to bronze**.

## 2 New ingestion

A progress track at the top shows five stages: Source, Discover, Map, Review, Run. The current stage is dark. Done stages have a tick.

### 2.1 Source

1. The user selects a catalog, a schema and a volume. The catalog and schema lists show the objects that the app service principal can use. The volume list shows only the volumes that the user can read. The `app` and `specs` schemas of the app catalog are not in the list.
2. The folder picker shows the volume in columns, like the file browser of Databricks:
   - The first column shows the volume. A click on a folder opens it in the next column. Up to 5 columns show. The line above the columns shows the path of the last open folder.
   - Each folder and file has a tick box. A tick on a folder takes everything below it. The user can then untick a sub-folder or a file. A folder with some items ticked shows a dash.
   - The line "Selected" below the columns shows the ticked items (up to 12, then "and <n> more").
   - A column shows up to 500 items. When a folder has more, the note "The first 500 items show. Tick the folder to read all of it." shows.
   - The app lists a folder only when the user has READ VOLUME on the volume.
3. The scan button tells what the scan reads, for example **Scan 2 folders** or **Scan 1 folder and 3 files**.
   - The landing folder of the ingestion is the lowest folder that holds all ticked items.
   - The scan reads the whole landing folder. A table is included when its folder, or a folder above it, is ticked. A ticked sub-folder of a table folder that is not a partition folder is another table: it does not include the table above it. The other tables stay in the plan, not included, so the user can include them in Map. A loaded table always stays.
   - A table with only ticked files (up to 20 files, in its own folder) reads only these files. Map shows the note "Only the files that you selected load: <names>." Other tables read all their files. With more files, files in partition folders, or ticked partition folders (for example `year=2024/`), Map shows the note "You selected some files or partition folders. The table reads all its files."
   - When the page shows only the first 500 items of a ticked folder, the user cannot untick items in it. The reason is that the scan would lose the items that do not show. A click on the dash of a partly ticked box ticks all of it.
   - When the selection has more than 200 items, a note asks the user to tick a folder in place of its items.
   - A selection has up to 200 items. Paths with `..`, `//` or a leading `.` are refused.
4. A new scan of an ingestion that exists reads its whole folder. The picker is not shown, and the note is "A new scan of an ingestion reads its whole folder."
5. The user types the ingestion name. The name has 3 to 40 characters: `a` to `z`, `0` to `9` and `_`. It must start with a letter. It must be unique.
6. If the folder is the same as, or inside, or above the folder of an ingestion that exists, the user cannot continue. The app shows: "This folder is used by the ingestion <name>."
7. When the first load of an ingestion name ended with an unknown result, a new scan with that name must use the same folder. The reason is that its tables can hold data.
8. If another user prepares an ingestion with the same name, the app shows: "Another user is preparing an ingestion with the name <name>. Use another name." This also applies to a name whose first load did not end.
9. A user can have one running scan.
10. The menu link **New ingestion** always starts a new ingestion, also after **Edit tables** or **Scan again**. An address with a name that does not follow the name rules shows a message.

### 2.2 Discover

1. While the scan runs, the screen shows the number of files listed.
2. The title is "We found <n> tables in your folder". The line below shows the folder path, the number of files, the total size, the scan time and "No AI was used".
3. A bar shows the counts: ready to load, need your check, not processed.
4. The lanes are in three groups: "Ready to load", "Need your check" and "Not processed".
5. Each lane shows the source folder with file count and size, and the detected format chips on a line. It also shows the bronze table with column count, and the state badge. The lane does not show the file name filter.
6. The buttons are **Scan again** and **Continue to Map**. For a new ingestion, **Scan again** scans the same ticked folders and files. For an ingestion that exists, it reads the whole folder.

### 2.3 Map

1. The title is "Name your tables". The line below shows the number of tables and the target schema.
2. Each lane has the table name in an edit field.
3. A click on a lane opens it in the list. The open lane shows:
   - Include in this ingestion (on or off)
   - Description
   - Column types: Keep values as text, or Infer column types
   - Encoding (for text formats)
   - Delimiter and header (for delimited files)
   - Bad rows (for CSV): **Keep in bronze** (default) or **Drop**. Keep: rows with another number of fields still load (with the rescued data column `_rescued_data`). Drop: the reader option `mode` is `DROPMALFORMED` and there is no rescued data column, so these rows do not load. Drop also confirms the Check reason of a trailer row.
   - Row element (for XML), with the help "The XML tag that holds one row. Example: station in <stations><station>...</station></stations>."
   - For XML: sample rows read with the row element (each attribute shows as `_<name>`), and "First lines of the file". With these lines, the user can see the tags. The sample reader refuses files with a document type or entities.
   - Advanced (closed by default): the files that the table reads, in a short form (for example `budget_<4 digits>.json`)
   - Clustering: None, Automatic, or up to 4 columns
   - Sample rows (up to 5), read with the current options
   - One confirm box for each Check reason
4. A loaded table keeps its name and stays in the ingestion. A loaded table that has no committed file and no rows (for example a table whose load always fails) can leave the ingestion. Review and the load check this again, because data can arrive later. Its name field and its Include field are not active. The note is "This table is loaded. It stays in the ingestion and keeps its name."
5. When a new scan does not find the files of a loaded table, the table stays. Its Check reason is "The scan did not find the files of this loaded table. The table stays and keeps its data. New files with the same names load when they arrive."
6. The reader options of a loaded table can change (not only its file name filter). Then the table gets the Check reason "The reader options of this loaded table changed. The load reloads the table in full: Auto Loader reads all its files again."
7. The lane badge shows "<n> to confirm" until all boxes are confirmed. Then it shows "Ready".
8. When **Continue to Review** is not active because tables are not confirmed, the reason "<n> tables to confirm" shows next to it. A click on the reason opens the first of these tables.
9. If AI is on, the Assistant panel is on the right. Refer to [05 AI assistance](05-ai.md).
10. The buttons are **Back** and **Continue to Review**. **Continue to Review** is active only when all included lanes are Ready and all names are valid and unique.

### 2.4 Review

1. The title is a sentence: "Load <n> tables from <m> folders into <catalog>.<schema>".
2. The checks list shows each check with Passed or Failed:
   - Table names are valid and unique
   - No other ingestion writes to these tables
   - No other ingestion uses this folder
   - The app can read the landing folder
   - All items to check are confirmed
   - At least one table is included
   - No column has the name of an audit column ([04 Load to bronze](04-load.md), section 4a)
   - Table folders have no other sub-folders (Auto Loader also reads sub-folders)
   - No file goes to two tables (the sheets of one workbook are the only exception)
   - The plan can be saved (it passes the checks of a stored plan)
   - Tables that reload still have all their loaded files
   - Tables that leave the ingestion hold no data (this check fails while a run is going, or when the app cannot check it)
   A load that starts also counts: two loads cannot use the same folder or the same table names.
3. When loaded tables reload in full, a note shows their names: "Reload in full. The options of these loaded tables changed, so the load reloads them: <tables>."
4. Schedule: None, or every day at a time (in the source time zone). The time field shows only when Runs is "Every day".
5. The user can open the onboarding file.
6. The button **Load to bronze** is active only when all checks pass. After a click it shows "Starting..." and does not accept more clicks. A second request while the load starts gets the amber message.
7. The current plan of the ingestion does not change until the onboarding job ends with success.

### 2.5 Run

1. The title is "Loading <n> tables into bronze". The line below shows the pipeline name and the start time, and "You can close this page. The run continues."
2. The panel "What ran before the load" shows: onboarding file written, specs loaded, pipeline created or updated, run started. Each step that has a workspace page has a link. The links are **Open the job run** (specs loaded), **Open the pipeline** (pipeline created) and **Open the pipeline update** (run started).
   The app gives CAN VIEW on the onboarding job and the pipeline to the owner of the ingestion and to the app admins. Then the links open for them. When the app cannot give CAN VIEW, the load continues.
3. The Tables panel shows one line for each table: table name, progress bar, rows or the current activity, and a state badge. The badges are Waiting, Loading, Loaded, Done, Failed and Stopped. When the run reloads some tables only, the other tables show "Not in this run". "Done" means that the run completed, but the event log has no line for the table yet.
4. Only the owner of the ingestion and app admins can see the Run screen. An error that is not a message of the app shows a reference for the app admin.
5. The buttons are **Open pipeline** (opens the pipeline in the workspace) and **Stop**.

## 3 Specs

1. The screen lists the ingestions.
2. For the selected ingestion it shows the onboarding file, the DataflowSpec table name, the onboarding job and the pipeline. It has the links **Open onboarding job** and **Open pipeline**.
3. The button **Download** saves the onboarding file.
4. The button **Edit tables** opens Map with the saved plan.

## 4 Monitor

1. The line below the title is: "One ingestion is one landing folder and one pipeline. Each run loads only the files that are new since the last run."
2. The left list shows each ingestion with its name, folder and state badge. The badges are: Up to date, Running, Sub-folder found, Reload waiting, Last run failed. Other badges are: <n> changed files, New files to load, Files no table reads, Files not checked, No runs yet.
3. The right side shows the selected ingestion:
   - Name, landing folder, pipeline name and schedule
   - The totals, each with a short help line. These are Files loaded ("In all runs of this ingestion") and Rows in bronze ("In the bronze tables now"). They also include New files to load ("In the folder, not loaded yet. The next run loads them."). When the app cannot read the file state, Files loaded and New files to load show "Not known".
   - The buttons **Run now** and **Reload all files**
4. The Runs panel shows one line for each run, newest first: run number, start time, new files, rows added and state. The states are Loaded, Nothing new, Failed, Running and Stopped. The run details have the link **Open this run in the pipeline**.
5. A click on a run opens the run details below the line. The details show one line for each table of the run:

   | Column | Value |
   |---|---|
   | Table | The bronze table name |
   | Type | "New table" when this run is the first load of the table. "New rows" when the table had data before. "Reloaded" after Reload table or Reload all files. "No new data" when the run added no rows. |
   | New files | The number of files of this table that the run committed. "Not known" when the app cannot read the file state. |
   | Rows added | The rows that the run added to the table |

   The details also show the totals: new tables, tables with new rows, and rows added. A file that feeds two tables (for example one Excel file with two sheets) counts one time in the run line and in Files loaded. A second click on the run closes the details.
6. A run with state Failed has the button **Explain**. Without AI, Explain shows the error lines from the pipeline event log. With AI, it also shows the explanation and a fix. Refer to [05 AI assistance](05-ai.md).
7. The Tables panel shows each bronze table with loaded files, new files, changed files and rows, and the button **Reload table**.
8. If the folder has changed files, a warning shows: "<n> changed files are not loaded. Bronze only adds new files. Use Reload table to read all files of the table again."
9. If a table folder has a sub-folder that is not a partition folder, an alert shows: "The folder of <table> has sub-folders. Auto Loader also reads files in sub-folders, so their files can load two times. Move these folders out of the landing folder. Run now is blocked until then. A schedule still runs." **Run now** and **Reload table** are refused until the sub-folders are gone.
10. If the app cannot read the event log, the file state or a folder, a warning shows the problem. The app does not guess the values. If a table folder is missing, the warning names the table. The other tables continue.
11. If the folder has new folders with table files, a note shows: "New folders found." with the button **Scan again**.
12. A table folder can have files that no table reads and that the last scan did not list. Then a note shows "<n> files in the table folders are not read by any table" with the button **Scan again**.
13. If a table waits for a full reload, an alert shows: "A full reload is waiting. The options of <tables> changed. Use Reload table for each of them. Run now and the schedule wait until then." The **Reload table** button of these tables is green.
14. **Reload all files** and **Reload table** show a confirmation: "This empties the table and reads all its files again." A second confirmation can follow. This happens when loaded files are no longer in the landing folder, or when the app cannot check this. The second confirmation shows the tables and the number of files, and "A reload empties the table, so the rows of missing files are lost."
15. Monitor keeps its values for 60 seconds. **Run now**, **Reload table**, **Stop** and a load clear the kept values. When another request reads the same ingestion, Monitor shows the kept values.
