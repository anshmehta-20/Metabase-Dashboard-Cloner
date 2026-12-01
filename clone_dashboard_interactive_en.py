#!/usr/bin/env python3
"""
Interactive Metabase dashboard cloning across databases.

Features:
  1. Creates a new collection named after the new dashboard
  2. Clones the dashboard preserving tabs
  3. All cards and the dashboard land in the new collection
  4. After cloning, prompts to clone to another database
  5. Can clone one dashboard, a comma-separated list, or "all" dashboards
     that query SOURCE_DB_ID in one run

Connection settings are hardcoded in the script. Leave MB_PASSWORD empty to
be asked for it (hidden) when the script starts.
"""

import copy
import getpass
import re
import requests
import json
import sys
import io

# Fix Windows console encoding
if sys.platform == 'win32':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stderr.reconfigure(encoding='utf-8')
    except:
        pass

# ============================================================================
# CONNECTION SETTINGS — edit these before running
# ============================================================================

METABASE_URL = "http://10.20.10.128:3000/"   # Metabase base URL
MB_USERNAME = ""         # Login email (asked at startup if empty)
MB_PASSWORD = ""         # Password (asked at startup, hidden, if empty)

SOURCE_DB_ID = 2       # Source database ID
DASHBOARD_ID = 7         # Default answer for the "Dashboards to clone" prompt
NAME_SUFFIX = " (DB2)"     # Suffix appended to cloned card names

# ============================================================================
# Script code
# ============================================================================

def api_post(session, url, payload):
    """POST and return the JSON body; on an error, raise with Metabase's own message."""
    resp = session.post(url, json=payload)
    if resp.status_code >= 400:
        raise RuntimeError(f"POST {url.split('/api', 1)[-1]} "
                           f"({payload.get('name', '')!r}) -> HTTP {resp.status_code}: "
                           f"{resp.text[:500]}")
    return resp.json()


def remap(obj, table_map, field_map, target_db):
    """Recursively remap IDs for MBQL 0.58+."""
    if obj is None:
        return None
    if isinstance(obj, list):
        if len(obj) >= 2 and obj[0] == "field":
            new = list(obj)
            if len(obj) == 3 and isinstance(obj[1], dict) and isinstance(obj[2], int):
                new[2] = field_map.get(obj[2], obj[2])
            elif isinstance(obj[1], int):
                new[1] = field_map.get(obj[1], obj[1])
            for i in range(len(new)):
                if isinstance(new[i], (dict, list)):
                    new[i] = remap(new[i], table_map, field_map, target_db)
            return new
        if len(obj) >= 2 and obj[0] == "dimension":
            new = list(obj)
            new[1] = remap(new[1], table_map, field_map, target_db)
            if len(new) > 2 and isinstance(new[2], dict):
                new[2] = remap(new[2], table_map, field_map, target_db)
            return new
        return [remap(x, table_map, field_map, target_db) for x in obj]
    if isinstance(obj, dict):
        return {
            k: (target_db if k == "database" else
                table_map.get(v, v) if k == "source-table" and isinstance(v, int) else
                field_map.get(v, v) if k in ("source-field", "field_id", "field-id") and isinstance(v, int) else
                table_map.get(v, v) if k == "table_id" and isinstance(v, int) else
                remap(v, table_map, field_map, target_db))
            for k, v in obj.items()
        }
    return obj


def build_metadata_mapping(session, base_url, src_db, tgt_db):
    """Build table_id and field_id mapping between two databases."""
    src_meta = session.get(f"{base_url}/api/database/{src_db}/metadata?include_hidden=true").json()
    tgt_meta = session.get(f"{base_url}/api/database/{tgt_db}/metadata?include_hidden=true").json()

    tgt_tables = {}
    for t in tgt_meta["tables"]:
        key = (t.get("schema"), t["name"])
        tgt_tables[key] = t

    table_map = {}
    field_map = {}
    missing_tables = []

    for src_table in src_meta["tables"]:
        key = (src_table.get("schema"), src_table["name"])
        tgt_table = tgt_tables.get(key)
        if not tgt_table:
            missing_tables.append(f"{key[0]}.{key[1]}")
            continue

        table_map[src_table["id"]] = tgt_table["id"]
        tgt_fields = {f["name"]: f for f in tgt_table.get("fields", [])}
        for src_field in src_table.get("fields", []):
            tgt_field = tgt_fields.get(src_field["name"])
            if tgt_field:
                field_map[src_field["id"]] = tgt_field["id"]

    return table_map, field_map, missing_tables


def find_source_cards(dataset_query):
    """Find all source-card (model) references in a dataset_query."""
    cards = set()
    if not isinstance(dataset_query, dict):
        return cards
    native = dataset_query.get("native")
    for stage in dataset_query.get("stages", []) + ([native] if isinstance(native, dict) else []):
        sc = stage.get("source-card")
        if isinstance(sc, int):
            cards.add(sc)
        # Native SQL {{#12}} references to saved questions/models
        for tag in (stage.get("template-tags") or {}).values():
            if isinstance(tag, dict) and isinstance(tag.get("card-id"), int):
                cards.add(tag["card-id"])
    return cards


def clone_model_card(session, base_url, model_id, target_db, table_map, field_map,
                     target_collection_id, name_suffix, cloned_models):
    """Clone a model card, recursively cloning any nested models."""
    if model_id in cloned_models:
        return cloned_models[model_id]

    model = session.get(f"{base_url}/api/card/{model_id}").json()
    print(f"    Model [{model_id}] {model.get('name')} (type={model.get('type')})")

    source_cards = find_source_cards(model.get("dataset_query", {}))
    for sc in source_cards:
        clone_model_card(session, base_url, sc, target_db, table_map, field_map,
                        target_collection_id, name_suffix, cloned_models)

    new_model_data = {
        "name": model.get("name", f"model_{model_id}") + name_suffix,
        "display": model.get("display", "table"),
        "database_id": target_db,
        "dataset_query": remap_with_models(model["dataset_query"], table_map, field_map,
                                           target_db, {}, cloned_models),
        "visualization_settings": model.get("visualization_settings", {}),
        "type": model.get("type") or "model",
    }

    if model.get("parameters"):
        # The question's own filter settings (multi-select, defaults, value lists)
        new_model_data["parameters"] = remap_with_models(
            model["parameters"], table_map, field_map, target_db, {}, cloned_models)
    if model.get("result_metadata"):
        new_model_data["result_metadata"] = remap_with_models(
            model["result_metadata"], table_map, field_map, target_db, {}, cloned_models)
    if target_collection_id is not None or model.get("collection_id"):
        new_model_data["collection_id"] = target_collection_id or model.get("collection_id")

    new_model = api_post(session, f"{base_url}/api/card", new_model_data)
    new_id = new_model["id"]
    cloned_models[model_id] = new_id
    print(f"      -> [{new_id}]")
    return new_id


def _remap_native_card_tags(obj, cloned_models, card_id_map):
    """
    Native SQL can reference saved questions/models as {{#12-name}}. Metabase
    rebuilds template tags from the SQL text on save, so the tag name and the
    SQL text must point at the cloned card too, not just "card-id".
    """
    tags = obj.get("template-tags")
    if not isinstance(tags, dict):
        return obj
    new_tags = {}
    for name, tag in tags.items():
        m = re.match(r"#(\d+)(.*)$", name)
        new_id = None
        if m and isinstance(tag, dict) and tag.get("type") == "card":
            old_id = int(m.group(1))
            new_id = cloned_models.get(old_id, card_id_map.get(old_id))
        if not new_id:
            new_tags[name] = tag
            continue
        new_name = f"#{new_id}{m.group(2)}"
        tag = dict(tag, name=new_name, **{"card-id": new_id})
        if isinstance(tag.get("display-name"), str):
            tag["display-name"] = tag["display-name"].replace(name, new_name)
        new_tags[new_name] = tag
        pattern = r"\{\{\s*" + re.escape(name) + r"\s*\}\}"
        for key in ("native", "query"):
            if isinstance(obj.get(key), str):
                obj[key] = re.sub(pattern, "{{" + new_name + "}}", obj[key])
    obj["template-tags"] = new_tags
    return obj


def remap_with_models(obj, table_map, field_map, target_db, card_id_map, cloned_models):
    """Recursively remap IDs, handling model references (source-card)."""
    if obj is None:
        return None
    if isinstance(obj, list):
        if len(obj) >= 2 and obj[0] == "field":
            new = list(obj)
            if len(obj) == 3 and isinstance(obj[1], dict) and isinstance(obj[2], int):
                new[2] = field_map.get(obj[2], obj[2])
            elif isinstance(obj[1], int):
                new[1] = field_map.get(obj[1], obj[1])
            for i in range(len(new)):
                if isinstance(new[i], (dict, list)):
                    new[i] = remap_with_models(new[i], table_map, field_map, target_db,
                                               card_id_map, cloned_models)
            return new
        if len(obj) >= 2 and obj[0] == "dimension":
            new = list(obj)
            new[1] = remap_with_models(new[1], table_map, field_map, target_db,
                                       card_id_map, cloned_models)
            if len(new) > 2 and isinstance(new[2], dict):
                new[2] = remap_with_models(new[2], table_map, field_map, target_db,
                                           card_id_map, cloned_models)
            return new
        return [remap_with_models(x, table_map, field_map, target_db,
                                  card_id_map, cloned_models) for x in obj]
    if isinstance(obj, dict):
        new_obj = {}
        for k, v in obj.items():
            if k == "database":
                new_obj[k] = target_db
            elif k == "source-table" and isinstance(v, int):
                new_obj[k] = table_map.get(v, v)
            elif k in ("source-card", "card-id") and isinstance(v, int):
                new_id = cloned_models.get(v, card_id_map.get(v, v))
                new_obj[k] = new_id
            elif k in ("source-field", "field_id", "field-id") and isinstance(v, int):
                new_obj[k] = field_map.get(v, v)
            elif k == "table_id" and isinstance(v, int):
                new_obj[k] = table_map.get(v, v)
            else:
                new_obj[k] = remap_with_models(v, table_map, field_map, target_db,
                                               card_id_map, cloned_models)
        return _remap_native_card_tags(new_obj, cloned_models, card_id_map)
    return obj


def has_clone_suffix(card_name, name_suffix):
    """Only treat a card as already cloned when a non-empty suffix is configured."""
    if not name_suffix or not name_suffix.strip():
        return False
    return name_suffix in (card_name or "")


def collection_parent_id(coll):
    """Parent collection ID. Newer Metabase only returns it as `location` ("/1/5/")."""
    if coll.get("parent_id") is not None:
        return coll["parent_id"]
    parts = [p for p in (coll.get("location") or "/").split("/") if p]
    return int(parts[-1]) if parts else None


def copy_collection_permissions(session, base_url, src_coll_id, new_coll_id):
    """Give the new collection the same per-group access as the source collection."""
    graph = session.get(f"{base_url}/api/collection/graph").json()
    src_key = str(src_coll_id) if src_coll_id else "root"
    changes = {}
    for group_id, perms in graph.get("groups", {}).items():
        src_perm = perms.get(src_key)
        if src_perm is not None and perms.get(str(new_coll_id)) != src_perm:
            changes[group_id] = {str(new_coll_id): src_perm}
    if changes:
        r = session.put(f"{base_url}/api/collection/graph",
                        json={"revision": graph["revision"], "groups": changes})
        r.raise_for_status()
    return len(changes)


def clone_dashboard(session, base_url, dash_id, source_db, target_db,
                    table_map, field_map, new_dash_name, target_collection_id, name_suffix):
    """Clone a dashboard with cards, tabs, and parameters."""

    dash = session.get(f"{base_url}/api/dashboard/{dash_id}").json()
    print(f"  Source: [{dash_id}] {dash['name']}")
    print(f"  Cards: {len(dash.get('dashcards', []))}")

    # Tabs
    original_tabs = dash.get('tabs', [])
    print(f"  Tabs: {len(original_tabs)}")
    for t in original_tabs:
        print(f"    [{t.get('id')}] {t.get('name')}")

    # Filter out already-cloned cards (those with the suffix)
    original_dashcards = [
        dc for dc in dash.get('dashcards', [])
        if not has_clone_suffix((dc.get('card') or {}).get('name'), name_suffix)
    ]
    print(f"  Original dashcards: {len(original_dashcards)}")

    # Cards to clone: every dashcard's card plus combined-chart series cards
    card_ids = []
    for dc in original_dashcards:
        for cid in [dc.get("card_id")] + [s["id"] for s in dc.get("series") or []]:
            if cid and cid not in card_ids:
                card_ids.append(cid)

    # Tab mapping
    tab_id_map = {}
    new_tabs = []
    for idx, tab in enumerate(original_tabs):
        new_tab = {
            "id": -(idx + 100),
            "name": tab.get("name", ""),
            "position": tab.get("position", idx),
        }
        if "entity_id" in tab:
            new_tab["entity_id"] = None
        tab_id_map[tab["id"]] = new_tab["id"]
        new_tabs.append(new_tab)

    # 1. Create new dashboard
    new_dash_data = {
        "name": new_dash_name,
        "description": dash.get("description"),
    }
    if target_collection_id is not None:
        new_dash_data["collection_id"] = target_collection_id
    elif dash.get("collection_id"):
        new_dash_data["collection_id"] = dash["collection_id"]

    new_dash = api_post(session, f"{base_url}/api/dashboard", new_dash_data)
    new_dash_id = new_dash["id"]
    print(f"  Created dashboard: [{new_dash_id}] {new_dash_name}")

    # 2. Collect all models (source-card) from all cards
    all_models = set()
    for old_card_id in card_ids:
        card = session.get(f"{base_url}/api/card/{old_card_id}").json()
        model_ids = find_source_cards(card.get("dataset_query", {}))
        all_models.update(model_ids)

    # Clone models
    cloned_models = {}
    card_id_map = {}

    if all_models:
        print(f"\n  Models found: {all_models}")
        for model_id in sorted(all_models):
            clone_model_card(session, base_url, model_id, target_db, table_map, field_map,
                           target_collection_id, name_suffix, cloned_models)
        print(f"  Models cloned: {cloned_models}")

    # 3. Clone cards
    for old_card_id in card_ids:
        if old_card_id in cloned_models:  # already cloned as a source of another card
            card_id_map[old_card_id] = cloned_models[old_card_id]
            continue

        card = session.get(f"{base_url}/api/card/{old_card_id}").json()

        dataset_query = remap_with_models(
            card["dataset_query"], table_map, field_map, target_db,
            card_id_map, cloned_models
        )

        new_card_data = {
            "name": card["name"] + name_suffix,
            "type": card.get("type") or "question",
            "description": card.get("description"),
            "display": card.get("display", "table"),
            "database_id": target_db,
            "dataset_query": dataset_query,
            "visualization_settings": card.get("visualization_settings", {}),
        }

        if card.get("parameters"):
            # The question's own filter settings (multi-select, defaults, value lists)
            new_card_data["parameters"] = remap_with_models(
                card["parameters"], table_map, field_map, target_db, card_id_map, cloned_models)
        if card.get("result_metadata"):
            new_card_data["result_metadata"] = remap_with_models(
                card["result_metadata"], table_map, field_map, target_db,
                card_id_map, cloned_models
            )
        if target_collection_id is not None or dash.get("collection_id"):
            new_card_data["collection_id"] = target_collection_id or dash["collection_id"]

        new_card = api_post(session, f"{base_url}/api/card", new_card_data)
        card_id_map[old_card_id] = new_card["id"]

    # 4. Build dashcards with correct tab_id
    #    (text/heading/link boxes have no card_id and are kept as-is)
    new_dashcards = []

    for dc in original_dashcards:
        old_card_id = dc.get("card_id")
        if old_card_id and old_card_id not in card_id_map:
            continue

        new_dc = {
            "card_id": card_id_map[old_card_id] if old_card_id else None,
            "row": dc.get("row", 0),
            "col": dc.get("col", 0),
            "size_x": dc.get("size_x", 12),
            "size_y": dc.get("size_y", 6),
            "visualization_settings": dc.get("visualization_settings", {}),
            "series": [{"id": card_id_map.get(s["id"], s["id"])}
                       for s in dc.get("series") or []],
        }

        old_tab_id = dc.get("dashboard_tab_id")
        if old_tab_id is not None and old_tab_id in tab_id_map:
            new_dc["dashboard_tab_id"] = tab_id_map[old_tab_id]
        if dc.get("inline_parameters"):
            new_dc["inline_parameters"] = dc["inline_parameters"]

        if dc.get("parameter_mappings"):
            new_pm = []
            for pm in dc["parameter_mappings"]:
                p = copy.deepcopy(pm)
                if "card_id" in p:
                    p["card_id"] = card_id_map.get(p["card_id"], p["card_id"])
                if "target" in p:
                    p["target"] = remap_with_models(p["target"], table_map, field_map,
                                                    target_db, card_id_map, cloned_models)
                new_pm.append(p)
            new_dc["parameter_mappings"] = new_pm

        new_dashcards.append(new_dc)

    # 5. Add dashcards, tabs, filters and dashboard settings in one request
    for idx, dc in enumerate(new_dashcards):
        dc["id"] = -(idx + 1)

    payload = {
        "dashcards": new_dashcards,
        "tabs": new_tabs,
        "parameters": remap_with_models(dash.get("parameters", []), table_map, field_map,
                                        target_db, card_id_map, cloned_models),
    }
    for key in ("width", "auto_apply_filters"):
        if dash.get(key) is not None:
            payload[key] = dash[key]

    resp = session.put(f"{base_url}/api/dashboard/{new_dash_id}", json=payload)

    if resp.status_code == 200:
        result = resp.json()
        print(f"  Dashcards added: {len(result.get('dashcards', []))}")
        print(f"  Tabs created: {len(result.get('tabs', []))}")
        print(f"  Filters set: {len(result.get('parameters', []))}")

        print(f"\n  Link: {base_url}/dashboard/{new_dash_id}")
        return new_dash_id
    else:
        print(f"  [FAIL] Error: {resp.status_code}")
        print(f"  Response: {resp.text[:400]}")
        return None


def create_clone_collection(session, base_url, name, parent_id, perm_source_coll_id):
    """Create a collection and give it the permissions of `perm_source_coll_id`."""
    coll_data = {"name": name}
    if parent_id is not None:
        coll_data["parent_id"] = parent_id
    new_collection = api_post(session, f"{base_url}/api/collection", coll_data)
    coll_id = new_collection["id"]
    print(f"  Collection created: [{coll_id}] {name} "
          f"(parent: {parent_id if parent_id is not None else 'root'})")
    try:
        n = copy_collection_permissions(session, base_url, perm_source_coll_id, coll_id)
        print(f"  Collection permissions copied from source ({n} group(s) updated)")
    except Exception as e:
        print(f"  [WARN] Could not copy collection permissions: {e}")
    return coll_id


def dashboard_database_ids(dash):
    """Database IDs queried by the cards on a dashboard."""
    ids = set()
    for dc in dash.get("dashcards", []):
        card = dc.get("card") or {}
        db = card.get("database_id") or (card.get("dataset_query") or {}).get("database")
        if isinstance(db, int):
            ids.add(db)
    return ids


def select_dashboards(session, base_url):
    """Ask which dashboards to clone: one ID, a comma-separated list, or 'all'."""
    while True:
        answer = input(f"\nDashboards to clone - ID, comma-separated IDs, or 'all' "
                       f"[{DASHBOARD_ID}]: ").strip() or str(DASHBOARD_ID)
        if answer.lower() == "all":
            print(f"  Finding dashboards that query database {SOURCE_DB_ID}...")
            dashboards = []
            for d in session.get(f"{base_url}/api/dashboard", params={"f": "all"}).json():
                if d.get("archived"):
                    continue
                full = session.get(f"{base_url}/api/dashboard/{d['id']}").json()
                if SOURCE_DB_ID in dashboard_database_ids(full):
                    dashboards.append(full)
        else:
            try:
                ids = [int(x) for x in answer.replace(" ", "").split(",") if x]
            except ValueError:
                print("  Please enter numbers separated by commas, or 'all'")
                continue
            dashboards = []
            for i in ids:
                resp = session.get(f"{base_url}/api/dashboard/{i}")
                if resp.status_code != 200:
                    print(f"  [WARN] Dashboard {i} not found ({resp.status_code}), skipped")
                    continue
                dashboards.append(resp.json())

        if not dashboards:
            print("  No dashboards selected.")
            continue
        print(f"  Selected {len(dashboards)} dashboard(s):")
        for d in dashboards:
            print(f"    [{d['id']}] {d['name']}")
        if len(dashboards) == 1 or input("  Clone all of these? (y/n): ").strip().lower() == "y":
            return dashboards


def main():
    print("=" * 60)
    print("  Metabase Dashboard Cloner")
    print("=" * 60)

    base_url = METABASE_URL.rstrip('/')
    username = MB_USERNAME or input(f"Metabase email for {base_url}: ").strip()
    password = MB_PASSWORD or getpass.getpass("Metabase password (hidden): ")

    # Authenticate
    session = requests.Session()
    resp = session.post(f"{base_url}/api/session",
                        json={"username": username, "password": password})
    if resp.status_code != 200:
        print(f"[FAIL] Authentication error: {resp.status_code} {resp.text[:200]}")
        sys.exit(1)
    session.headers.update({"X-Metabase-Session": resp.json()["id"]})
    print("[OK] Authenticated")

    # Load source database metadata once
    src_meta = session.get(f"{base_url}/api/database/{SOURCE_DB_ID}/metadata?include_hidden=true").json()
    src_tables_count = len(src_meta.get("tables", []))
    print(f"[OK] Source DB {SOURCE_DB_ID}: {src_tables_count} tables")

    dashboards = select_dashboards(session, base_url)
    clone_count = 0
    failed = []

    while True:
        print(f"\n{'─' * 60}")
        print(f"  Clone run #{clone_count + 1}")
        print(f"{'─' * 60}")

        # Prompt for target database ID
        while True:
            try:
                target_db_str = input("\nTarget database ID: ").strip()
                if not target_db_str:
                    print("  Please enter a number")
                    continue
                target_db = int(target_db_str)
                break
            except ValueError:
                print("  Please enter a valid number")

        # Check if database exists
        db_resp = session.get(f"{base_url}/api/database/{target_db}")
        if db_resp.status_code == 200:
            print(f"  Found database: {db_resp.json().get('name')}")
        else:
            print(f"  [WARN] Database {target_db} not found, continuing anyway")

        # Build mapping (once per target database)
        print(f"\n  Mapping DB {SOURCE_DB_ID} -> DB {target_db}...")
        try:
            table_map, field_map, missing_tables = build_metadata_mapping(
                session, base_url, SOURCE_DB_ID, target_db
            )
            print(f"  Tables: {len(table_map)}")
            print(f"  Fields: {len(field_map)}")
            if missing_tables:
                print(f"  Missing tables: {len(missing_tables)}")
        except Exception as e:
            print(f"  [FAIL] Mapping error: {e}")
            retry = input("  Continue? (y/n): ").strip().lower()
            if retry != 'y':
                break
            continue

        if not table_map:
            print(f"  [FAIL] Mapping is empty.")
            retry = input("  Try another database? (y/n): ").strip().lower()
            if retry != 'y':
                break
            continue

        # Names and collections
        if len(dashboards) == 1:
            src_dash = dashboards[0]
            new_dash_name = input("New dashboard name: ").strip()
            if not new_dash_name:
                new_dash_name = f"{src_dash['name']} -> DB {target_db}"
                print(f"  Auto-generated name: {new_dash_name}")
            jobs = [(src_dash, new_dash_name)]
            batch_coll_id = None
        else:
            batch_name = input(f"Collection name for this batch "
                               f"[Cloned dashboards -> DB {target_db}]: ").strip() \
                or f"Cloned dashboards -> DB {target_db}"
            name_suffix = input(f"Suffix added to each dashboard name "
                                f"[ -> DB {target_db}]: ") or f" -> DB {target_db}"
            print(f"\n  Creating batch collection: {batch_name}")
            batch_coll_id = create_clone_collection(session, base_url, batch_name, None, None)
            jobs = [(d, d["name"] + name_suffix) for d in dashboards]

        for idx, (src_dash, new_dash_name) in enumerate(jobs, 1):
            print(f"\n  [{idx}/{len(jobs)}] {src_dash['name']} -> {new_dash_name}")
            try:
                src_collection_id = src_dash.get("collection_id")
                if batch_coll_id is not None:
                    parent_id = batch_coll_id
                else:
                    parent_id = None
                    if src_collection_id:
                        src_coll = session.get(
                            f"{base_url}/api/collection/{src_collection_id}").json()
                        parent_id = collection_parent_id(src_coll)
                target_collection_id = create_clone_collection(
                    session, base_url, new_dash_name, parent_id, src_collection_id)

                new_dash_id = clone_dashboard(
                    session=session,
                    base_url=base_url,
                    dash_id=src_dash["id"],
                    source_db=SOURCE_DB_ID,
                    target_db=target_db,
                    table_map=table_map,
                    field_map=field_map,
                    new_dash_name=new_dash_name,
                    target_collection_id=target_collection_id,
                    name_suffix=NAME_SUFFIX,
                )
            except Exception as e:
                print(f"  [FAIL] {src_dash['name']}: {e}")
                new_dash_id = None

            if new_dash_id:
                clone_count += 1
            else:
                failed.append(f"[{src_dash['id']}] {src_dash['name']} -> DB {target_db}")

        # Prompt for another clone
        print(f"\n{'─' * 60}")
        another = input("Clone to another database? (y/n): ").strip().lower()
        if another != 'y':
            break

    print(f"\n{'=' * 60}")
    print(f"  Done! Dashboards cloned: {clone_count}")
    if failed:
        print(f"  Failed: {len(failed)}")
        for f in failed:
            print(f"    {f}")
    print(f"{'=' * 60}")


if __name__ == "__main__":
    main()
