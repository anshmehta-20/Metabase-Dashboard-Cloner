# Fixes and Enhancements

Summary of bugs fixed and additions made on top of `slavashaz/Metabase-Dashboard-Cloner`.

## Errors Fixed in `cross_metabase/clone_cross_metabase_en.py`

### 1. Empty or whitespace `name_suffix` skipped all dashboard cards
- **Problem:** When `name_suffix` was set to `""` or whitespace in `config_cross.json`, the filter `name_suffix not in dc.get('card', {}).get('name', '')` evaluated to `False` for every card (since `""` is a substring of every string). As a result, all dashcards were filtered out and no cards were cloned.
- **Fix:** Added `normalize_name_suffix()` and `has_clone_suffix()` so `None`, `""`, and whitespace-only values are normalized to `""`, and cards are only treated as already cloned when a non-empty suffix is actually configured.

### 2. `fix_card_references()` only replaced a single card ID via raw string replacement
- **Problem:** `fix_card_references(viz_json, old_card_id, new_card_id)` previously used `json.dumps()` + string `.replace()` for only the current dashcard's own `"card:<old_card_id>"` reference. References to other cloned cards/models and integer keys (`card_id`, `cardId`, `card-id`) were left pointing to source IDs.
- **Fix:** Rewrote `fix_card_references(viz_json, card_id_map, cloned_models)` to recursively traverse `visualization_settings` and remap all known card and model IDs across both `"card:<id>"` string references and `card_id` / `cardId` / `card-id` integer fields.

### 3. JSON-encoded `column_settings` keys were deleted or left unmapped
- **Problem:**
  - `sanitize_viz()` checked every key in `column_settings` against plain column names, which dropped Metabase's JSON-encoded keys (such as `["ref",["field",123,null]]`) and stripped nested settings like `click_behavior`.
  - `map_viz_names()` and `remap_with_models()` did not parse or remap column names, field IDs, or card IDs inside JSON-encoded `column_settings` keys.
- **Fix:**
  - Updated `sanitize_viz()` to preserve JSON-encoded keys starting with `[` or `{`.
  - Updated `map_viz_names()` to parse JSON-encoded `column_settings` keys and remap column names inside them.
  - Added `remap_column_setting_keys()` to parse JSON-encoded `column_settings` keys and remap embedded field, table, and card IDs.

### 4. Broken drill-through and click behavior targets
- **Problem:**
  - Saved questions/models referenced only through `click_behavior` (not placed directly on the dashboard) were never fetched or cloned, leaving drill-through links broken.
  - Dashboard and tab click targets (`linkType: "dashboard"`, `targetId`, `tabId` / `tab_id` / `targetTabId` / `target_tab_id`) were not remapped to the newly created dashboard/tabs.
  - Card-level `visualization_settings` (in addition to dashcard-level settings) were never updated after card cloning.
- **Fix:**
  - Added `find_click_behavior_card_targets()` and `find_click_behavior_dashboard_targets()` to recursively discover linked and nested click-target cards and dashboards.
  - Cloned all discovered click-target cards (and their referenced models) and organized saved queries into dedicated sub-collections (`create_dashboard_query_collection()` and `create_click_behavior_collection()`).
  - Added `remap_click_behavior_references()` and unified `remap_visualization_settings()` to remap card, dashboard, and tab targets on both card-level (`PUT /card/{id}`) and dashcard-level `visualization_settings`.

## Errors Fixed in the Dashboard Cloners (all three scripts unless noted)

### 5. Text, heading and link boxes were dropped
- **Problem:** Dashcards without a `card_id` (text/heading/link boxes) were skipped while building the new dashboard.
- **Fix:** They are now copied with their layout, tab and `visualization_settings`.

### 6. Combined-chart series were lost
- **Problem:** Every dashcard was written with `"series": []`, so charts combining several questions showed only the first.
- **Fix:** Series cards are cloned and the dashcard's `series` points at the clones.

### 7. Dashboard settings not copied
- **Problem:** Only name and description were copied.
- **Fix:** `width` and `auto_apply_filters` are copied as well, in the same request as dashcards, tabs and filters.

### 8. Deprecated `PUT /api/dashboard/:id/cards`
- **Problem:** The scripts wrote dashcards through an endpoint deprecated in Metabase 0.47.
- **Fix:** They now use `PUT /api/dashboard/:id` with `dashcards`, `tabs` and `parameters` in one call.

### 9. Card type changed on clone
- **Problem:** Dashboard cards were always created as questions, and every card used as a source was forced to `type: "model"`.
- **Fix:** The source card's `type` (question / model / metric) and description are kept.

### 10. Native SQL references to saved questions/models were not remapped
- **Problem:** `{{#12}}` tags kept pointing at the source card, and referenced cards that were not on the dashboard were not cloned.
- **Fix:** Referenced cards are cloned, and `card-id`, the tag name and the SQL text are all rewritten to the clone's ID.

### 11. A card on the dashboard that was also a source of another card was cloned twice (same-server scripts)
- **Fix:** An already-cloned card is reused.

### 12. Nested models kept pointing at the source model (`clone_dashboard_interactive_en.py`)
- **Problem:** `clone_model_card()` used `remap()`, which ignores `source-card`.
- **Fix:** It uses `remap_with_models()` like the other scripts.

### 13. Empty `NAME_SUFFIX` skipped every card (same-server scripts)
- **Problem:** Same as fix 1, but never ported to the same-server scripts.
- **Fix:** Added `has_clone_suffix()`.

### 14. New collection placement and permissions (same-server scripts)
- **Problem:** The parent collection was read from `parent_id`, which recent Metabase versions don't return (only `location`). The clone's collection therefore landed at the top level and got that level's permissions.
- **Fix:** The parent is taken from `location`, and the source collection's per-group permissions are copied to the new collection through `/api/collection/graph`.

### 15. Questions' own filter settings were not copied
- **Problem:** A question's `parameters` (filter widget type, multi-select, defaults, value lists) were dropped, so the clone fell back to defaults.
- **Fix:** All three scripts copy `parameters`, remapped like the query.

### 16. Valid display settings removed (`cross_metabase/clone_cross_metabase_en.py`)
- **Problem:** `sanitize_viz()` removed settings such as `table.pivot_column` whose column was missing from the saved `result_metadata`, even when the source and target columns are identical.
- **Fix:** Settings are only pruned when column names actually differ between source and target.

A server-to-local clone of a 19-card, 3-tab dashboard was compared item by item with the original (dashboard settings, filters, dashcards and click behaviour, every question): all 47 items identical.

All fixes were checked against an in-memory mock of the Metabase API covering tabs, a text box, a combined chart, nested models, a native SQL card referencing a model, filters and filter wiring, and collection permissions.

## Additions

- **`clone_permissions/` (`clone_permissions_en.py`, `config_permissions.json`):** Added a permissions migration utility to transfer permission groups, group memberships (matched by email), database permissions (matched by database name), and collection permissions (matched by full collection path), with `dry_run` preview and non-destructive graph merging.
- **`cross_metabase/config_cross.json`:** Cleared placeholder credentials and updated default configuration fields.
- **Documentation:** Added `README_updated.md` and `clone_permissions_README.md`. README now has a Setup guide and a "What gets cloned" table.
- **`requirements.txt`**.
- **Batch cloning** (`clone_dashboard_interactive_en.py`, `cross_metabase/clone_cross_metabase_en.py`): clone one dashboard, a comma-separated list, or `all` dashboards on the source database in one run. Each goes into its own sub-collection of a batch collection, with a failure summary at the end.
- **Clear API errors**: create calls now print Metabase's own error message instead of `KeyError: 'id'`. The cross-server script explains a 0-table mapping (target not synced) and lists example table names.
- **Hidden password prompt** (`clone_dashboard_interactive_en.py`, and per server in `cross_metabase/clone_cross_metabase_en.py`): leave `MB_USERNAME` / `MB_PASSWORD` empty to be asked at startup.
