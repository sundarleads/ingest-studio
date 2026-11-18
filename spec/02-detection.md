# 02 Detection

Detection is the Python code that scans a landing folder and makes the list of datasets. Detection does not use AI.

## 1 Listing

1. The app lists all files below the landing folder with the Databricks Files API.
2. The app ignores files and folders whose names start with `.` or `_`, because Spark and Auto Loader do not read them. A partition folder (`name=value`) is not ignored.
3. A folder that contains a `_delta_log` folder is a Delta table folder. The app does not go into this folder.
4. A folder name in the form `name=value` is a partition folder. Its files belong to the dataset of the parent folder.
5. Auto Loader reads all sub-folders of a source folder. So, when a table folder has sub-folders that are not partition folders, the app does not load the data files of that folder. This rule also applies to a folder inside a partition folder. The message is "This folder has data files and sub-folders. Auto Loader also reads the sub-folders. Move these files into their own folder."
6. The app stops the scan when it finds more than 200,000 files or more than 200,000 folders. It also stops the scan when it finds more than 12 folder levels (also in partition folders) or more than 5,000 datasets. It shows the message "This folder is too large for one scan. Choose a smaller folder."
7. A folder name with `*`, `?`, `[`, `]`, `{` or `}` is not processed, because Auto Loader reads these characters in a source path as a pattern. The message is "The folder name has * ? [ ] { }. Auto Loader reads these as a pattern. Rename the folder."
8. One folder listing has at most 250,000 entries. A table folder listing counts files and folders.
9. The app stops the scan after 30 minutes. It shows the message "The scan did not finish in 30 minutes. Choose a smaller folder."

## 2 File kinds

The app reads the first bytes of each sampled file. It uses the bytes first and the file extension second.

| Kind | How the app knows it | Result |
|---|---|---|
| Parquet | Bytes `PAR1` at the start | Table, format `parquet` |
| Avro | Bytes `Obj` and `0x01` at the start | Table, format `avro` |
| ORC | Bytes `ORC` at the start | Not processed: "ORC is not supported in this version" |
| Excel (xlsx) | Zip bytes and the member `xl/workbook.xml` | Table, format `excel`, one dataset for each sheet |
| Excel (xls) | Bytes `D0 CF 11 E0` and extension `.xls` | Table, format `excel`, state Check: "Sheet names are not read. The first sheet loads." |
| Zip archive | Zip bytes, not Excel | Not processed: "Archives are not unpacked" |
| Tar, 7z, rar | Tar header at byte 257, or the 7z or rar signature, or `.tgz`, `.tar.gz`, `.tar.bz2` | Not processed: "Archives are not unpacked" |
| Gzip | Bytes `1F 8B` | The app reads the inner data. The file name must end with `.gz`. |
| Bzip2 | Bytes `BZh` | The app reads the inner data. The file name must end with `.bz2`. |
| PDF | Bytes `%PDF` | Not processed: "Not a table" |
| Image | PNG, JPEG, GIF, TIFF, BMP or WEBP signature | Not processed: "Not a table" |
| Empty file | Size 0 | Not used for detection. Counted in the inventory. |
| Text | Bytes decode as text | Refer to section 3 |
| Other binary | All other bytes | Not processed: "Unknown file type" |

1. Spark chooses the decompression from the file extension. A compressed file without the correct extension (for example `.gzip`) is not processed. The message is "Compressed file without a .gz or .bz2 name. Spark cannot read it. Rename the file."
2. The app samples up to 3 files of each dataset. All sampled files must have the same kind and the same compression. If they do not, the files are not processed. The message is "The sampled files of this table are not all of the same kind or compression. Check the files."

## 3 Text files

### 3.1 Encoding

1. A byte order mark gives the encoding: UTF-8, UTF-16 LE or UTF-16 BE.
2. If there is no byte order mark, the app tries UTF-8. If UTF-8 decodes the sample, the encoding is UTF-8.
3. If UTF-8 fails and the extra characters are Western European letters, the encoding is `windows-1252`. Otherwise the app uses the `charset-normalizer` library. The state is Check: "The encoding is not UTF-8. The app found <encoding>. Check the sample rows." When the library finds an encoding that is not in the list of item 8, the app uses `windows-1252`. Then the Check text is "The encoding is not UTF-8 and the app cannot find it. The app uses windows-1252. Check the sample rows, and select the correct encoding."
4. UTF-16 is always Check: "UTF-16 file. Check the sample rows."
   - For a delimited file in UTF-16, the app sets `multiLine` = `true`, because Spark must decode the file as a whole.
   - A JSON document in UTF-16 loads with `multiLine` = `true`.
   - JSON Lines in UTF-16 are not processed. Spark reads UTF-16 JSON only with `multiLine` = `true`, and then it reads only the first record. The message is "UTF-16 JSON Lines file. Spark cannot read it line by line. Convert the file to UTF-8."
5. JSON Lines in an encoding that is not UTF-8 get the reader option `lineSep` = `\n`, because Spark needs a line separator for these files.
6. A UTF-8 file with a byte order mark is Check: "UTF-8 file with a byte order mark. The first column name can start with a hidden character."
7. The app sets the reader option `encoding` for all encodings except UTF-8.
8. The user can select only the encodings in this list: UTF-8, UTF-16, UTF-16LE, UTF-16BE, ISO-8859-1, ISO-8859-15, windows-1250, windows-1251 and windows-1252. The list also has x-windows-874, GB18030, Big5, Big5-HKSCS, Shift_JIS, windows-31j, EUC-KR, x-windows-949 and EUC-JP.
9. The app refuses an encoding change that cannot load:
   - an encoding for the formats `text`, `parquet`, `avro` and `excel`
   - UTF-16 for XML
   - UTF-16 for JSON Lines

### 3.2 Structure

The app looks at the first lines of the decoded sample. It removes the last line if the sample stops in the middle of a line.

| Structure | Rule | Format and options |
|---|---|---|
| JSON Lines | Each non-empty line is a JSON object | `json` |
| JSON document | The sample starts with `[` or `{` and is not JSON Lines | `json`, `multiLine` = `true` |
| XML | The sample starts with `<?xml` or `<` | `xml`, `rowTag` = the most common element name at the second level. State Check: "Confirm the row element." |
| Delimited | One of `,` `|` tab `;` gives the same field count on at least 90% of the sample records. The last record does not count, because it can be a trailer. | `csv`, `sep` = the delimiter |
| Fixed width | No delimiter matches, and at least 90% of the lines have the same length | State Check: "Fixed width file. It loads as one text column." Format `text` after the user confirms. A fixed width file that is not UTF-8 is not processed, because the `text` format reads UTF-8 only. |
| Other text | All other text | Not processed: "The structure is not known" |

The app reads XML tags with a linear scan. Each tag can have at most 4,096 characters. The columns of an XML dataset are the attributes of the first row element, and then its child elements. The attribute columns are named `_<name>`, as Spark names them. Namespace declarations are not columns.

### 3.3 Delimited files

1. **Header.**
   - If no field of the first line is a number or a date, the first line is a header. It is certain when the fields are unique and not empty, and a later line has a number or a date. Otherwise the state is Check: "Confirm that the first line is a header."
   - If all fields of the first line are numbers or dates, the file has no header (`header` = `false`). The lane shows the note "No header row. The columns load as _c0, _c1 and so on."
   - If only some fields of the first line are numbers or dates, the state is Check.
2. **Column names.** The column names are the header fields as Spark reads them. The app does not remove spaces at the start or at the end.
3. **Quotes.** Spark uses `\` as the escape character by default. Most tools write a quote in a quoted field as `""`. So the app sets `escape` = `"`. If the sample has `\"`, the state is Check: "The files have \" in the text. The app reads "" as a quote in a quoted field. Check the sample rows."
4. **Quoted line breaks.** If a quoted field has a line break, the app sets `multiLine` = `true`.
5. **Trailer.** If the last line of the last file has a different field count, the state is Check. The Check text is "The last line has another number of fields (for example a trailer row). It loads as a bad row. To leave it out, set Bad rows to Drop." In Map, the user confirms it, and the row still loads. Or the user sets **Bad rows** to **Drop**. Then the row does not load, and the reason is confirmed.
6. **Different columns.** If the sampled files have different headers, the state is Check: "The files have different columns. New columns are added to the table."

### 3.4 Column mapping

Delta does not allow some characters in column names. So the app adds the table property `delta.columnMapping.mode` = `name` in these cases:

1. A column name, or a nested field name, has a space or one of the characters `,;{}()=`, a tab or a line break. The app looks at:
   - the header fields of delimited files and Excel sheets
   - the keys of JSON objects, also the keys of nested objects
   - the field names of Parquet and Avro files, also nested fields
2. The app cannot read all names, for example a large JSON document or a damaged Parquet footer.

The lane shows the note "Column mapping is on".

## 4 Datasets

1. The app groups the table files of one folder by file family and extension.
2. The file family is the file name without the extension and without one date or number at the end:
   - The date or number must follow a separator: `-`, `_`, `.` or a space. For example, `employees_20261022.csv` and `employees_20261023.csv` are in the family `employees`.
   - A date or number with 6 digits or more can also follow a letter directly. For example, `employees20261022.csv` is in the family `employees`.
   - A short number that follows a letter is part of the family. For example, `table1.csv` and `table2.csv` are two families.
   - Families are grouped without regard to case.
3. An extension starts with a letter. For example, in `orders.2024-01-15` the part `.2024-01-15` is not an extension.
4. Spark output files (`part-00000-...`) have no family. They belong to the folder.
5. A folder with partition folders is one dataset for each extension. Spark reads all its files.
6. Each Excel sheet is one dataset. The app sets `dataAddress` to the sheet name, `headerRows` to `1` and `cloudFiles.schemaEvolutionMode` to `none`.
   - A sheet name with only letters, digits and `_` is written as the name, for example `Periods`.
   - A sheet name can have spaces or special characters, or it can also be a cell (for example `Q1`, `FY24` or `R1C1`). Then the name is written as a range of the whole sheet: `'Name'!A1:XFD1048576`. A start cell alone is not a valid address. The state is Check: "The sheet name has spaces or special characters, or looks like a cell. Check the first load."
   - A sheet name with control characters or more than 100 characters does not load.
   - Chart sheets are not tables. The app does not list them.
   - Spark uses the first row as the column names. If the first row has numbers or dates, or if it is not certain that the first row is a header, the state is Check. The Check text is "Spark uses the first row as column names. Confirm that the first row is a header."
   - The app reads the sheet names of all sampled workbooks. If a sampled workbook does not have a sheet, the state of that sheet is Check: "Some workbooks do not have this sheet. The load can stop on them."
7. The app does not open an Excel file in full when:
   - an XML part of the zip has a document type or an entity definition, or
   - the file is larger than 50 MB, or
   - the zip has more than 10,000 members, or
   - all members together are larger than 200 MB, or
   - one member is larger than 25 MB, or
   - one member has a compression ratio above 100.

   Then the app reads only the sheet names. The state is Check: "The workbook is too large to read its columns here. Check the first load."
8. The app does not process a table with more than 5,000 columns, or with a column name longer than 1,024 characters. The message is "The table has more than 5,000 columns or a column name longer than 1,024 characters. The app does not load it."
9. The not-processed files of one folder and one kind make one inventory item. The app keeps the paths of these files (up to 50,000), so Monitor can find files that arrive later.
10. The id of a dataset comes from the folder, the family, the format, the sheet and the extension without the compression (for example `.csv` for `.csv.gz`). A new scan of the same folder gives the same id, so the table keeps its name, its options and its flow id. Two datasets of one folder never have the same id. If they do, the files are not processed.

## 5 File name filter

Every dataset gets the reader option `pathGlobFilter`. The filter matches all files of the dataset and no other file of the folder. Later files with the same form of name match the filter too. Later files of other families do not match.

1. The filter starts with the family, in the case of the file names. When file names have the family in different cases, the filter uses a class, for example `[Ee]mployees`.
2. After the family, the filter allows only the forms of date or number that the files have. Each digit is one `[0-9]`, because `[0-9]*` also matches `orders_2026_returns.csv`. For example, `employees_20261022.csv` gives `employees_[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9].csv`.
3. A number of up to 5 digits is a counter. Its filter also allows one more digit, so `orders_9.csv` gives `orders{_[0-9],_[0-9][0-9]}.csv` and `orders_10.csv` loads too.
4. When a family has a file without a number, the filter allows the family alone and the forms of the other files. It also allows the family with a separator and a date in the form `yyyymmdd` or `yyyy-mm-dd`. For example, `sales.csv` gives a filter that matches `sales.csv`, `sales_20261023.csv` and `sales_2026-10-23.csv`. It does not match `sales_returns.csv` or `sales_1_returns.csv`.
5. A file with another form of name (for example `orders_123456789.csv`, or `ORDERS_20261023.csv` when all earlier files were lower case) does not match. Monitor shows it in "Files that no table reads". A new scan adds it.
6. A folder without families (Spark output or partition folders) gets the filter `*<extension>`.
7. The app escapes the characters `\ { } [ ] * ? , ^ !` in names.
8. The app checks the filter against all files of the folder. When no filter separates the dataset from the other files, the files are not processed. The message is "The file names of this table also match other files in the folder. Put the files in their own folder."
9. The detection never makes a fixed list of file names as a filter. The only list of names comes from the user. The user can tick single files of a table in the folder picker (up to 20 files, in the table folder). Then the filter is a list of these names, for example `{a.csv,b.csv}`. The app escapes the glob characters in the names. A new scan keeps this filter. Later files do not match it. Refer to [03 Screens](03-screens.md), Source.
10. The Map screen shows the filter only under **Advanced**, in a short form: `[0-9][0-9][0-9][0-9]` shows as `<4 digits>`.
11. The app reads filters as Hadoop does. For example, `[!a]` means "not a". A filter has at most 1,024 characters, 3 `*`, 3 groups `{...}` without nesting, and 20 choices in a group.

## 6 Table names

1. When a folder has one family, the default table name is the folder name. When a folder has more than one family, the default table name is the family.
2. For an Excel sheet, the name is the base name and the sheet name. If the sheet name is the same as the base name, the name is the base name only.
3. The app changes the name to lower case. It changes all characters that are not `a` to `z`, `0` to `9` or `_` to `_`. It removes repeated `_`.
4. If the name starts with a number, the app adds `t_` at the start.
5. If two datasets have the same name, the app adds the parent folder name at the start. It does this again until all names are unique.

## 7 Reader options

All datasets get these options:

| Option | Value |
|---|---|
| `cloudFiles.format` | The format from the detection |
| `cloudFiles.rescuedDataColumn` | `_rescued_data` (not for `text`) |
| `pathGlobFilter` | The filter from section 5 |

Bad rows (CSV only, set in Map):

1. **Keep in bronze** (default): the options above. A row with another number of fields still loads.
2. **Drop**: the app sets `mode` = `DROPMALFORMED` and does not set `cloudFiles.rescuedDataColumn`. Rows with another number of fields do not load. Only CSV datasets accept this choice.
3. A change of this choice on a loaded table changes its reader options, so the load reloads the table in full ([03 Screens](03-screens.md), Map).

Column types:

1. The default for `csv`, `json`, `xml`, `text` and `excel` is "Keep values as text". The app does not set `cloudFiles.inferColumnTypes`. All columns load as strings.
2. The user can select "Infer column types" for one dataset. Then the app sets `cloudFiles.inferColumnTypes` = `true`, and it adds these checks:
   - **Leading zeros.** A column where the values are digits with a `0` at the start gets a schema hint `STRING`. A column name with a backtick does not go into the hint. The state is Check: "Leading zeros found in: <columns>."
   - **Dates.** If a column has dates in the form `dd/MM/yyyy`, the app sets `dateFormat` = `dd/MM/yyyy`. The state is Check.
3. Parquet and Avro keep the types of the files.

## 8 States

| State | Meaning | Colour |
|---|---|---|
| Ready | The app is sure of the format and the options. | Teal |
| Check | The app is not sure. The user must confirm each item before the load. | Amber |
| Not processed | The app does not load these files. It shows the reason. | Red for "not supported", grey for "skipped" |

## 9 Limits that protect the app

1. The app reads at most 256 KiB from the start of a file (2 MiB for bzip2) and 64 KiB from the end.
2. For Parquet and Excel, the app reads byte ranges. One file read stops at 64 MiB.
3. Parquet sample rows are read only from files and row groups up to 16 MiB.
4. Excel reads at most 6 rows and 200 columns of each sheet. Each sample value is cut to 1,000 characters.
5. A Parquet sample is read only when the sizes in the footer show that the first row group is small. An Avro header with a length that is not valid is not read.
6. JSON that is nested too deeply is read as a JSON document without columns. The scan continues.
7. The time limit of the scan also applies while the app reads the sampled files.
8. The app keeps at most 64 MiB of raw samples and 32 MiB of sample values for one scan. It releases the sampled bytes of each group of files when it has made its datasets.
9. At most 2 scans run at the same time, and 1 for each user. The app keeps a finished scan for 2 hours, and at most 20 finished scans.
10. The app keeps a draft plan for 8 hours after its last change, and at most 50 drafts.

## 10 Result of a scan

The scan result has:

- the landing folder, the number of files, the total size and the scan time
- the datasets, each with source folder, file name filter, format, options, columns, sample rows, table name, state and reasons
- the inventory of not-processed files, each with folder, kind, file count and reason

The sample rows stay in the memory of the app. The app does not send them to AI and does not save them.
