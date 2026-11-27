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

## Additions

- **`clone_permissions/` (`clone_permissions_en.py`, `config_permissions.json`):** Added a permissions migration utility to transfer permission groups, group memberships (matched by email), database permissions (matched by database name), and collection permissions (matched by full collection path), with `dry_run` preview and non-destructive graph merging.
- **`cross_metabase/config_cross.json`:** Cleared placeholder credentials and updated default configuration fields.
- **Documentation:** Added `README_updated.md` and `clone_permissions_README.md`.
