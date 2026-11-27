# Metabase Dashboard Cloner

A collection of Python utilities for cloning Metabase dashboards between
databases and/or Metabase servers while preserving dashboard structure,
queries, filters, models, visualizations, tabs, and card relationships.

## Scripts

  ---------------------------------------------------------------------------------
  File                                          Use case
  --------------------------------------------- -----------------------------------
  `clone_dashboard_interactive_en.py`           Clone a dashboard to a different
                                                database on the **same Metabase
                                                server**

  `clone_view_simple_en.py`                     Clone a dashboard within the **same
                                                database**, replacing the source
                                                view/table

  `cross_metabase/clone_cross_metabase_en.py`   Clone a dashboard from one
                                                **Metabase server to another**

  `clone_permissions/clone_permissions_en.py`   Transfer **groups, memberships,
                                                database permissions, and
                                                collection permissions** between
                                                Metabase servers
  ---------------------------------------------------------------------------------

## Requirements

-   Python 3.8+
-   `requests`
-   `certifi` --- optional/recommended for SSL certificate handling
-   Metabase 0.50+; cross-server cloning has been tested with Metabase
    0.58
-   Admin access, or an API key with sufficient privileges

Install:

``` bash
pip install requests certifi
```

------------------------------------------------------------------------

# 1. Dashboard IDs and Database IDs

## Dashboard ID

Open the dashboard and read the number from the URL:

``` text
https://metabase.example.com/dashboard/73
                                      ^^
                                  Dashboard ID
```

## Database ID

Go to:

**Admin settings → Databases → select database**

The URL normally contains the database ID:

``` text
https://metabase.example.com/admin/databases/9
                                             ^
                                         Database ID
```

------------------------------------------------------------------------

# 2. How Database/Table/Field Mapping Works

The most important part of cross-database and cross-server cloning is
the metadata mapping.

The scripts do **not** assume that IDs are identical between databases.

For GUI/MBQL questions, the mapping is built as:

``` text
Source database
      │
      ├── schema + table name ──→ Target table ID
      │
      └── field name ───────────→ Target field ID
```

### Table mapping

Tables are matched using:

``` text
(schema, table_name)
```

Example:

``` text
Source                         Target
------------------------------------------------
public.faculty       ID 17 →   public.faculty       ID 42
public.staff         ID 21 →   public.staff         ID 45
```

Therefore a query referencing:

``` text
"source-table": 17
```

is changed to:

``` text
"source-table": 42
```

### Field mapping

Fields are matched by **field/column name within the matched table**.

Example:

``` text
Source field                    Target field
------------------------------------------------
faculty.auris_id       ID 101 → faculty.auris_id       ID 501
faculty.school_id      ID 102 → faculty.school_id      ID 502
faculty.gender         ID 103 → faculty.gender         ID 503
```

The cloner remaps field references such as:

-   `field`
-   `source-field`
-   `field_id`
-   `field-id`
-   `table_id`
-   `source-table`
-   `database`

The database reference is changed to the target database ID.

### Missing tables/fields

If a table or field cannot be matched, the original ID may remain in the
cloned object and the script reports the mapping problem.

For GUI questions, source and target schemas should therefore have
matching table and column names.

------------------------------------------------------------------------

# 3. How Dashboard Filters Are Mapped

Dashboard filters are stored by Metabase as **dashboard parameters**.

The cloner does not simply copy the filter's numeric IDs. It recursively
remaps the filter's field/table/database references using the same
metadata mapping described above.

The relevant source data is:

``` text
dashboard.parameters
```

Each parameter is passed through the ID-remapping function before being
written to the new dashboard.

Conceptually:

``` text
Source dashboard filter
        │
        ├── filter parameter
        │
        ├── field/table references
        │
        └── target mappings
                ↓
       New dashboard filter
```

### Example

Suppose the source dashboard has:

``` text
Filter: School
Source field ID: 102
Source database ID: 7
```

and the target database mapping is:

``` text
Source DB 7  → Target DB 14
Source field 102 → Target field 502
```

The cloned dashboard receives the equivalent filter pointing to:

``` text
Target DB 14
Target field 502
```

The filter itself remains a dashboard parameter; only its underlying
references are remapped.

------------------------------------------------------------------------

# 4. How Card-Level Filter Mappings Work

Dashboard filters are connected to individual cards through:

``` text
dashcard.parameter_mappings
```

The cloner preserves these mappings.

For every mapping it:

1.  Copies the parameter mapping.
2.  Changes `card_id` from the source card ID to the cloned card ID.
3.  Recursively remaps the mapping's `target`.
4.  Remaps database/table/field references inside the target.

Example:

``` text
Source dashboard
  Filter: Academic Year
       ↓
  Card ID 81
       ↓
  Field ID 205

After cloning:

  Filter: Academic Year
       ↓
  Card ID 134
       ↓
  Field ID 611
```

This is what keeps a dashboard filter connected to the correct cloned
cards.

------------------------------------------------------------------------

# 5. Dashboard Parameters Are Written Twice in Cross-Metabase Cloning

For cross-server cloning, dashboard parameters are initially created
using the metadata mapping.

After all cards have been cloned and the final `card_id` mapping is
known, the parameters are remapped again and written to the new
dashboard.

This is important because dashboard parameter mappings can contain
references to cards that do not yet have their final target IDs when the
dashboard is first created.

The final process is:

``` text
Source parameters
      ↓
Map DB/table/field references
      ↓
Create target dashboard
      ↓
Clone cards and obtain new card IDs
      ↓
Map parameter → cloned card IDs
      ↓
Write final parameters
```

------------------------------------------------------------------------

# 6. How Card IDs Are Mapped

Card IDs are different between Metabase instances.

Example:

``` text
Source card 81 → Target card 134
Source card 82 → Target card 135
Source card 83 → Target card 136
```

The cloner maintains an internal mapping:

``` text
card_id_map = {
    81: 134,
    82: 135,
    83: 136
}
```

This mapping is used for:

-   Dashboard cards
-   Parameter mappings
-   Model references
-   Visualization settings
-   Saved-question/card references
-   Click behavior destinations
-   Linked cards

------------------------------------------------------------------------

# 7. How Models Are Mapped

Metabase models are cards of type:

``` text
model
```

A model can be referenced from another card using:

``` text
source-card
```

The cloner detects these references and clones models recursively.

Example:

``` text
Dashboard card
      ↓
Model A
      ↓
Model B
      ↓
Model C
```

The cloner creates:

``` text
Target card
      ↓
Target Model A
      ↓
Target Model B
      ↓
Target Model C
```

All `source-card` references are then changed to the new target IDs.

This also handles nested models.

------------------------------------------------------------------------

# 8. Native SQL Queries

Native SQL cards are cloned, but the SQL text itself is **not
rewritten**.

For example:

``` sql
SELECT * FROM faculty;
```

remains:

``` sql
SELECT * FROM faculty;
```

The cloner can change the card's:

-   database ID
-   metadata
-   visualization settings
-   dashboard placement
-   filter bindings
-   card references

But it does not automatically replace table names or column names inside
arbitrary SQL text.

### Important

If the target database has different table/column names, manually update
the SQL after cloning.

------------------------------------------------------------------------

# 9. Visualization Settings Mapping

Visualization settings are transferred in addition to the query.

The cross-server cloner handles several types of references.

## Graph dimensions

These are mapped using result metadata column names:

``` text
graph.dimensions
```

## Graph metrics

``` text
graph.metrics
```

## Tooltip columns

``` text
graph.tooltip_columns
```

## Table columns

``` text
table.pivot_column
table.cell_column
```

## Column settings

Metabase can store column settings using JSON-encoded keys, for example
references to fields.

These keys are parsed and recursively remapped.

This prevents visualization settings from continuing to point to source
field IDs.

------------------------------------------------------------------------

# 10. Visualization Column Name Mapping

When source and target result metadata have different column names, the
cross-server cloner builds a name mapping from the old and new metadata.

Example:

``` text
Source result metadata       Target result metadata
---------------------------------------------------
school_name           →      school_short_title
faculty_count         →      faculty_total
```

Known visualization settings using these names are updated.

The mapping is applied to:

-   `graph.dimensions`
-   `graph.metrics`
-   `graph.tooltip_columns`
-   `table.pivot_column`
-   `table.cell_column`
-   column-settings references

The mapping is based on the corresponding result-metadata positions.

------------------------------------------------------------------------

# 11. Visualization Sanitization

After column-name mapping, the cross-server cloner checks visualization
references against the target result metadata.

References to columns that do not exist in the target can be removed
from:

-   graph dimensions
-   graph metrics
-   tooltip columns
-   table pivot column
-   table cell column
-   simple column settings

JSON-encoded Metabase field references are preserved because they may
contain valid nested references such as click behavior definitions.

------------------------------------------------------------------------

# 12. Click Behavior and Linked Cards

Metabase visualization settings can contain references to another card
or dashboard.

Examples include:

``` text
"sourceId": "card:752"
```

or numeric references such as:

``` text
card_id
cardId
card-id
```

The cross-server cloner changes these references using the final card
mapping.

Example:

``` text
Source:
Card 752 → Card 91

Target:
Card 752 reference → Card 91
```

Dashboard click behavior targets are also remapped.

Dashboard references are changed using:

``` text
dashboard_id_map
```

Tab references are changed using:

``` text
tab_id_map
```

This keeps drill-through and click actions pointing to the cloned
objects rather than the source objects.

------------------------------------------------------------------------

# 13. Tabs

Dashboard tabs are preserved.

Example:

``` text
Source
├── Overview
├── Faculty
└── Research
```

becomes:

``` text
Target
├── Overview
├── Faculty
└── Research
```

Tab IDs are regenerated because IDs cannot safely be reused across
dashboards.

The cloner maintains:

``` text
source_tab_id → target_tab_id
```

Card `dashboard_tab_id` values are then changed using this mapping.

------------------------------------------------------------------------

# 14. Card Layout

The following dashboard card layout properties are preserved:

``` text
row
col
size_x
size_y
```

Therefore cards retain their approximate position and size on the cloned
dashboard.

------------------------------------------------------------------------

# 15. Collections

The cloners create/use a target collection for the cloned dashboard and
cards.

For cross-server cloning, the new collection is created on the target
server.

The collection is named after the new dashboard.

------------------------------------------------------------------------

# 16. Cross-Metabase Cloning

Use:

``` text
cross_metabase/clone_cross_metabase_en.py
```

Edit:

``` text
cross_metabase/config_cross.json
```

Example:

``` json
{
    "source": {
        "metabase_url": "https://source.example.com/",
        "api_key": "",
        "username": "admin@example.com",
        "password": "password",
        "ssl_verify": true,
        "database_id": 11,
        "dashboard_id": 87
    },
    "target": {
        "metabase_url": "http://localhost:5001/",
        "api_key": "",
        "username": "admin@example.com",
        "password": "password",
        "ssl_verify": true
    },
    "name_suffix": " (cloned)"
}
```

Run:

``` bash
cd cross_metabase
python clone_cross_metabase_en.py
```

The script asks for the target database ID and dashboard name.

------------------------------------------------------------------------

# 17. Same-Server Different-Database Cloning

Use:

``` text
clone_dashboard_interactive_en.py
```

Edit the source settings at the top of the script.

Run:

``` bash
python clone_dashboard_interactive_en.py
```

The script asks for:

-   Target database ID
-   New dashboard name

The process can then be repeated for additional target databases.

------------------------------------------------------------------------

# 18. Same-Database View Swapping

Use:

``` text
clone_view_simple_en.py
```

This is intended for cases where the dashboard structure is the same but
the source view/table should be changed.

The script asks for:

-   Target view/table
-   New dashboard name

------------------------------------------------------------------------

# 19. Permissions Cloner

Use:

``` text
clone_permissions/clone_permissions_en.py
```

This is separate from dashboard cloning.

It transfers:

-   Groups
-   Group memberships
-   Database permissions
-   Collection permissions

Read:

``` text
clone_permissions/README.md
```

for the complete permissions workflow.

------------------------------------------------------------------------

# 20. Permissions Mapping

The permissions cloner maps groups by **group name**:

``` text
Source group "Faculty" → Target group "Faculty"
```

Users are mapped by **email address**:

``` text
user@example.com → user@example.com
```

Databases are mapped by **database name**.

Collections are mapped by their **full collection path**:

``` text
Analytics / IQAC / Research
```

rather than by collection ID.

This is necessary because source and target Metabase IDs are normally
different.

------------------------------------------------------------------------

# 21. Supported Query Types

### GUI / MBQL Questions

Supported.

The cloner remaps:

-   Database IDs
-   Table IDs
-   Field IDs
-   Model/source-card IDs
-   Dashboard filter references
-   Card-level parameter mappings

### Models

Supported.

Models are recursively cloned and all nested `source-card` references
are updated.

### Native SQL

Supported for cloning, but SQL text itself is copied without automatic
table/column rewriting.

------------------------------------------------------------------------

# 22. Complete Mapping Flow

For a cross-server clone, the overall process is:

``` text
SOURCE METABASE
      │
      ├── Dashboard
      │     ├── Parameters / Filters
      │     ├── Tabs
      │     └── Dashcards
      │            ├── Query
      │            ├── Visualization
      │            └── Parameter mappings
      │
      ├── Database metadata
      │     ├── Tables
      │     └── Fields
      │
      └── Models / linked cards
                │
                ▼
       BUILD ID MAPPINGS
                │
                ├── DB ID mapping
                ├── Table ID mapping
                ├── Field ID mapping
                ├── Model/Card ID mapping
                ├── Tab ID mapping
                └── Dashboard ID mapping
                │
                ▼
TARGET METABASE
      │
      ├── Create collection
      ├── Clone models
      ├── Clone cards
      ├── Remap visualization settings
      ├── Create tabs
      ├── Create dashcards
      ├── Remap parameter mappings
      └── Write final dashboard parameters
```

------------------------------------------------------------------------

# 23. What Is Automatically Mapped?

  -----------------------------------------------------------------------
  Object                              Mapping method
  ----------------------------------- -----------------------------------
  Database                            Database name

  Table                               Schema + table name

  Field                               Field/column name within matched
                                      table

  Dashboard                           New target dashboard ID

  Card                                Source card ID → cloned card ID

  Model                               Source model/card ID → cloned model
                                      ID

  Tab                                 Source tab ID → generated target
                                      tab ID

  Dashboard filter                    Parameter recursively remapped

  Card filter binding                 `parameter_mappings` + target
                                      field/card mapping

  Collection                          Collection path

  User                                Email address

  Permission group                    Group name

  Visualization column names          Source/target result metadata

  Click behavior card                 Card ID mapping

  Click behavior dashboard            Dashboard ID mapping
  -----------------------------------------------------------------------

------------------------------------------------------------------------

# 24. What Is NOT Automatically Rewritten?

The following should be checked manually:

-   Table names inside native SQL
-   Column names inside native SQL
-   SQL aliases whose meaning changes between databases
-   Database objects that do not exist on the target
-   Collections that do not exist when permission synchronization is
    performed
-   Databases that do not exist when permission synchronization is
    performed

------------------------------------------------------------------------

# 25. Recommended Cloning Workflow

For a complete Metabase migration:

``` text
1. Prepare target database
2. Ensure target schema/table/column names match
3. Create required target collections
4. Clone dashboard
5. Verify cards and models
6. Verify dashboard filters
7. Verify card-level filter mappings
8. Verify visualization settings
9. Verify click/drill-through behavior
10. Run permissions cloner in DRY RUN mode
11. Review group/database/collection mappings
12. Run permissions cloner in LIVE mode
13. Test with a representative target user
```

------------------------------------------------------------------------

# 26. Important Limitations

### GUI questions

Require compatible source and target schemas for reliable automatic
mapping.

### Native SQL

SQL text is not rewritten.

### Missing tables/fields

The script reports mappings that cannot be resolved.

### Missing target databases

The dashboard cloner does not create databases.

### Missing target collections

The dashboard cloner may create the dashboard's new collection, but
arbitrary collection hierarchies required by permission synchronization
must already exist.

### Metabase versions

Metabase API response formats can vary between versions. The scripts are
designed around modern Metabase APIs and have been tested against
Metabase 0.58.

------------------------------------------------------------------------

# 27. Troubleshooting

## Filter appears but does not filter a card

Check:

1.  The target field exists.
2.  The target field ID was mapped correctly.
3.  The dashboard parameter exists.
4.  The card has a `parameter_mappings` entry.
5.  The mapping's `target` points to the target field.
6.  The cloned card ID is used instead of the source card ID.

## Chart is missing a dimension

Check whether the target result metadata contains the expected column
name. The cross-server cloner sanitizes visualization references that
cannot be resolved.

## Drill-through opens the source card

Check the cloned card's visualization settings and click behavior.
Cross-server cloning remaps known `card:*`, `card_id`, `cardId`, and
`card-id` references.

## GUI question shows an invalid field

Check the table/field mapping. The source and target must have matching
schema/table and column names.

## SQL question fails

The SQL itself was copied as-is. Update table/column names manually if
the target database differs.

------------------------------------------------------------------------

# 28. Security Notes

-   Do not commit passwords or API keys to Git.
-   Prefer API keys where available.
-   Use `ssl_verify: true` in production.
-   Use `dry_run: true` for the permissions cloner before applying
    changes.
-   Review administrator permissions carefully.
-   Test cloned dashboards with a normal target user before production
    use.

## License

MIT
