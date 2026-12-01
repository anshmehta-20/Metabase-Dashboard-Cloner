#!/usr/bin/env python3
"""
Clone a Metabase dashboard from one Metabase server to another.

Features:
  1. Authenticates to both source and target Metabase instances
  2. Builds table/field mapping between source and target databases
  3. Clones the dashboard with cards, models, tabs, and parameters
  4. Full visualization settings transfer (card refs, column names, sanitization)
  5. Creates a new collection on the target server
  6. Loops to allow cloning multiple dashboards

Settings are loaded from config_cross.json.
"""

import copy
import getpass
import re
import requests
import json
import sys
import io
import os
import warnings


def normalize_name_suffix(value):
    """Treat null/empty/whitespace-only suffix config as no suffix."""
    if value is None:
        return ""
    if not isinstance(value, str):
        return str(value)
    if value.strip() == "":
        return ""
    return value


try:
    import certifi
    _CERTIFI_PATH = certifi.where()
except ImportError:
    _CERTIFI_PATH = None

# Fix Windows console encoding
if sys.platform == 'win32':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stderr.reconfigure(encoding='utf-8')
    except:
        pass

# ============================================================================
# Load settings from config_cross.json
# ============================================================================

CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config_cross.json")
if not os.path.exists(CONFIG_FILE):
    print(f"[FAIL] Config file not found: {CONFIG_FILE}")
    sys.exit(1)

with open(CONFIG_FILE, "r", encoding="utf-8") as f:
    CFG = json.load(f)

SRC_METABASE_URL = CFG["source"]["metabase_url"]
SRC_API_KEY = CFG["source"].get("api_key", "")
SRC_USERNAME = CFG["source"].get("username", "")
SRC_PASSWORD = CFG["source"].get("password", "")
SRC_SSL_VERIFY = CFG["source"].get("ssl_verify", True)
SRC_DB_ID = CFG["source"]["database_id"]
SRC_DASHBOARD_ID = CFG["source"]["dashboard_id"]

TGT_METABASE_URL = CFG["target"]["metabase_url"]
TGT_API_KEY = CFG["target"].get("api_key", "")
TGT_USERNAME = CFG["target"].get("username", "")
TGT_PASSWORD = CFG["target"].get("password", "")
TGT_SSL_VERIFY = CFG["target"].get("ssl_verify", True)

NAME_SUFFIX = normalize_name_suffix(CFG.get("name_suffix", " (cloned)"))

# ============================================================================
# Script code
# ============================================================================

def _resolve_ssl(ssl_verify):
    """
    Resolve ssl_verify value for requests:
      True  -> use certifi bundle if available, otherwise requests default
      False -> disable verification (suppress warning)
      str   -> path to a custom CA bundle
    """
    if ssl_verify is False:
        warnings.filterwarnings("ignore", message="Unverified HTTPS request")
        try:
            from urllib3.exceptions import InsecureRequestWarning
            warnings.simplefilter("ignore", InsecureRequestWarning)
        except ImportError:
            pass
        return False
    if isinstance(ssl_verify, str):
        return ssl_verify
    # True — use certifi if installed
    return _CERTIFI_PATH if _CERTIFI_PATH else True


class MetabaseSession:
    """Thin wrapper around a requests session with Metabase auth.

    Authentication priority:
      1. API key (api_key)  — sets X-API-KEY header, no session call needed
      2. Username + password — calls /api/session, sets X-Metabase-Session

    SSL:
      ssl_verify=True   — use certifi CA bundle if available
      ssl_verify=False  — disable certificate verification
      ssl_verify="path" — use custom CA bundle file
    """

    def __init__(self, base_url, api_key="", username="", password="", ssl_verify=True):
        self.base_url = base_url.rstrip('/')
        self.verify = _resolve_ssl(ssl_verify)
        self.session = requests.Session()

        if api_key:
            self.session.headers.update({"X-API-KEY": api_key})
        else:
            resp = self.session.post(
                f"{self.base_url}/api/session",
                json={"username": username, "password": password},
                verify=self.verify,
            )
            if resp.status_code != 200:
                raise RuntimeError(f"Auth failed: {resp.status_code} {resp.text[:200]}")
            token = resp.json()["id"]
            self.session.headers.update({"X-Metabase-Session": token})

    def _check(self, resp, method, path):
        """Raise with Metabase's own error message, not just the status code."""
        if resp.status_code >= 400:
            raise RuntimeError(f"{method} {path} -> HTTP {resp.status_code}: {resp.text[:500]}")
        return resp.json()

    def get(self, path):
        resp = self.session.get(f"{self.base_url}/api{path}", verify=self.verify)
        return self._check(resp, "GET", path)

    def post(self, path, data):
        resp = self.session.post(f"{self.base_url}/api{path}", json=data, verify=self.verify)
        return self._check(resp, "POST", path)

    def put(self, path, data):
        resp = self.session.put(f"{self.base_url}/api{path}", json=data, verify=self.verify)
        return self._check(resp, "PUT", path)


# ============================================================================
# Visualization helpers (from clone_view_final)
# ============================================================================

CARD_CLICK_LINK_TYPES = {
    "card",
    "model",
    "question",
    "saved-question",
    "saved_question",
}
DASHBOARD_CLICK_LINK_TYPES = {"dashboard"}


def _clone_json(obj):
    return json.loads(json.dumps(obj))


def _normalized_link_type(value):
    if not isinstance(value, str):
        return ""
    return value.strip().lower()


def _combined_card_map(card_id_map, cloned_models=None):
    combined = {}
    if cloned_models:
        combined.update(cloned_models)
    if card_id_map:
        combined.update(card_id_map)
    return combined


def _as_int(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


def _map_card_ref_string(value, card_map):
    if not isinstance(value, str) or not value.startswith("card:"):
        return value

    old_id = value[5:]
    if not old_id.isdigit():
        return value

    new_id = card_map.get(int(old_id))
    if not new_id:
        return value
    return f"card:{new_id}"


def fix_card_references(viz_json, card_id_map, cloned_models=None):
    """
    Replace saved-question references inside visualization_settings.

    Metabase stores refs like 'sourceId': 'card:752'. Click behavior can also
    keep card IDs as card_id/cardId fields. Remap all known cloned card/model
    references, not just the current dashcard's own ID.
    """
    if not viz_json:
        return {}

    card_map = _combined_card_map(card_id_map, cloned_models)

    def remap(obj):
        if isinstance(obj, str):
            return _map_card_ref_string(obj, card_map)
        if isinstance(obj, list):
            return [remap(x) for x in obj]
        if isinstance(obj, dict):
            new_obj = {}
            for k, v in obj.items():
                if k in ("card_id", "cardId", "card-id") and isinstance(v, int):
                    new_obj[k] = card_map.get(v, v)
                else:
                    new_obj[k] = remap(v)
            return new_obj
        return obj

    return remap(viz_json)


def map_viz_names(viz, old_meta, new_meta):
    """Remap old column names to new ones in visualization settings."""
    if not viz or not old_meta or not new_meta:
        return viz

    name_map = {}
    for i in range(min(len(old_meta), len(new_meta))):
        old_n = old_meta[i].get("name")
        new_n = new_meta[i].get("name")
        if old_n and new_n:
            name_map[old_n] = new_n

    if not name_map:
        return viz

    def repl(val):
        if isinstance(val, str):
            return name_map.get(val, val)
        return val

    def repl_deep(val):
        if isinstance(val, str):
            return repl(val)
        if isinstance(val, list):
            return [repl_deep(x) for x in val]
        if isinstance(val, dict):
            return {k: repl_deep(v) for k, v in val.items()}
        return val

    def repl_column_settings_key(key):
        if not isinstance(key, str):
            return key
        try:
            parsed = json.loads(key)
        except (TypeError, json.JSONDecodeError):
            return repl(key)
        return json.dumps(repl_deep(parsed), separators=(",", ":"))

    new_viz = _clone_json(viz)

    for k in ["graph.dimensions", "graph.metrics", "graph.tooltip_columns"]:
        if k in new_viz and isinstance(new_viz[k], list):
            new_viz[k] = [repl(v) for v in new_viz[k]]

    for k in ["table.pivot_column", "table.cell_column"]:
        if k in new_viz:
            new_viz[k] = repl(new_viz[k])

    if isinstance(new_viz.get("column_settings"), dict):
        new_viz["column_settings"] = {
            repl_column_settings_key(k): v
            for k, v in new_viz["column_settings"].items()
        }

    return new_viz


def sanitize_viz(viz, valid_names):
    """Remove references to columns that don't exist in the new metadata."""
    if not viz:
        return {}
    new_viz = _clone_json(viz)

    def is_valid(val):
        if isinstance(val, str):
            return val in valid_names
        return True

    def clean_list(lst):
        return [v for v in lst if is_valid(v)]

    for k in ["graph.dimensions", "graph.metrics", "graph.tooltip_columns"]:
        if k in new_viz and isinstance(new_viz[k], list):
            new_viz[k] = clean_list(new_viz[k])
            if not new_viz[k]:
                del new_viz[k]

    for k in ["table.pivot_column", "table.cell_column"]:
        if k in new_viz and not is_valid(new_viz[k]):
            del new_viz[k]

    if isinstance(new_viz.get("column_settings"), dict):
        # Metabase may key column settings by JSON refs such as
        # ["ref",["field",123,null]]. Preserve those because click_behavior is
        # often nested below them.
        def keep_column_setting(key):
            if not isinstance(key, str):
                return True
            stripped = key.strip()
            if stripped.startswith("[") or stripped.startswith("{"):
                return True
            return is_valid(key)

        new_viz["column_settings"] = {
            k: v for k, v in new_viz["column_settings"].items()
            if keep_column_setting(k)
        }

    return new_viz


# ============================================================================
# Core logic
# ============================================================================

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
    """Recursively remap IDs for MBQL 0.58+, handling models (source-card)."""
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


def remap_column_setting_keys(viz, table_map, field_map, target_db,
                              card_id_map, cloned_models):
    """Remap field/card refs stored inside JSON-encoded column_settings keys."""
    if not viz or not isinstance(viz.get("column_settings"), dict):
        return viz

    new_viz = _clone_json(viz)
    remapped_settings = {}

    for key, value in new_viz.get("column_settings", {}).items():
        new_key = key
        if isinstance(key, str):
            try:
                parsed_key = json.loads(key)
            except (TypeError, json.JSONDecodeError):
                parsed_key = None

            if parsed_key is not None:
                parsed_key = remap_with_models(
                    parsed_key, table_map, field_map, target_db,
                    card_id_map, cloned_models)
                parsed_key = fix_card_references(
                    parsed_key, card_id_map, cloned_models)
                new_key = json.dumps(parsed_key, separators=(",", ":"))

        remapped_settings[new_key] = value

    new_viz["column_settings"] = remapped_settings
    return new_viz


def find_click_behavior_card_targets(viz):
    """Return source card/question IDs referenced by Metabase click behaviors."""
    targets = set()

    def walk(obj):
        if isinstance(obj, list):
            for item in obj:
                walk(item)
            return

        if not isinstance(obj, dict):
            return

        link_type = _normalized_link_type(obj.get("linkType") or obj.get("link_type"))
        target_id = _as_int(obj.get("targetId", obj.get("target_id")))
        if link_type in CARD_CLICK_LINK_TYPES and target_id is not None:
            targets.add(target_id)

        for value in obj.values():
            walk(value)

    walk(viz)
    return targets


def find_click_behavior_dashboard_targets(viz):
    """Return dashboard IDs referenced by Metabase click behaviors."""
    targets = set()

    def walk(obj):
        if isinstance(obj, list):
            for item in obj:
                walk(item)
            return

        if not isinstance(obj, dict):
            return

        link_type = _normalized_link_type(obj.get("linkType") or obj.get("link_type"))
        target_id = _as_int(obj.get("targetId", obj.get("target_id")))
        if link_type in DASHBOARD_CLICK_LINK_TYPES and target_id is not None:
            targets.add(target_id)

        for value in obj.values():
            walk(value)

    walk(viz)
    return targets


def remap_click_behavior_references(viz, card_id_map, dashboard_id_map,
                                    cloned_models=None, tab_id_map=None):
    """Remap click behavior destinations after cards and dashboard are cloned."""
    if not viz:
        return {}

    card_map = _combined_card_map(card_id_map, cloned_models)
    tab_id_map = tab_id_map or {}

    def remap_target_id(obj, key, mapping):
        value = _as_int(obj.get(key))
        if value is not None:
            obj[key] = mapping.get(value, obj.get(key))

    def walk(obj):
        if isinstance(obj, list):
            return [walk(item) for item in obj]

        if not isinstance(obj, dict):
            return obj

        new_obj = {k: walk(v) for k, v in obj.items()}
        link_type = _normalized_link_type(
            new_obj.get("linkType") or new_obj.get("link_type"))

        if link_type in CARD_CLICK_LINK_TYPES:
            remap_target_id(new_obj, "targetId", card_map)
            remap_target_id(new_obj, "target_id", card_map)
        elif link_type in DASHBOARD_CLICK_LINK_TYPES:
            remap_target_id(new_obj, "targetId", dashboard_id_map)
            remap_target_id(new_obj, "target_id", dashboard_id_map)
            for key in ("tabId", "tab_id", "targetTabId", "target_tab_id"):
                remap_target_id(new_obj, key, tab_id_map)

        return new_obj

    return walk(viz)


def remap_visualization_settings(viz, table_map, field_map, target_db,
                                 card_id_map, cloned_models, old_meta=None,
                                 new_meta=None, dashboard_id_map=None,
                                 tab_id_map=None):
    """Apply all known visualization remaps, including click behavior."""
    if not viz:
        return {}

    old_meta = old_meta or []
    new_meta = new_meta or []
    dashboard_id_map = dashboard_id_map or {}

    new_viz = fix_card_references(viz, card_id_map, cloned_models)
    new_viz = map_viz_names(new_viz, old_meta, new_meta)
    new_viz = remap_column_setting_keys(new_viz, table_map, field_map, target_db,
                                        card_id_map, cloned_models)
    new_viz = remap_with_models(new_viz, table_map, field_map, target_db,
                                card_id_map, cloned_models)
    new_viz = remap_click_behavior_references(
        new_viz, card_id_map, dashboard_id_map, cloned_models, tab_id_map)

    # Only prune references when the target's column names differ from the
    # source's. With matching tables the names are identical, and pruning would
    # delete valid settings whose column isn't in the saved result_metadata.
    renamed = any(o.get("name") != n.get("name") for o, n in zip(old_meta, new_meta))
    valid_names = {col.get("name") for col in new_meta if col.get("name")}
    if renamed and valid_names:
        new_viz = sanitize_viz(new_viz, valid_names)

    return new_viz


def has_clone_suffix(card_name, name_suffix):
    """Only treat a card as already cloned when a real suffix is configured."""
    if not name_suffix:
        return False
    return name_suffix in (card_name or "")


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


def build_metadata_mapping(src: MetabaseSession, tgt: MetabaseSession,
                           src_db_id: int, tgt_db_id: int):
    """Build table_id and field_id mapping between two databases on different servers."""
    src_meta = src.get(f"/database/{src_db_id}/metadata?include_hidden=true")
    tgt_meta = tgt.get(f"/database/{tgt_db_id}/metadata?include_hidden=true")

    # Index target tables by (schema, name)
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


def clone_model_card(src: MetabaseSession, tgt: MetabaseSession,
                     model_id: int, target_db: int, table_map: dict, field_map: dict,
                     target_collection_id, name_suffix: str, cloned_models: dict):
    """Clone a model card from source to target, recursively cloning nested models."""
    name_suffix = normalize_name_suffix(name_suffix)
    if model_id in cloned_models:
        return cloned_models[model_id]

    model = src.get(f"/card/{model_id}")
    print(f"    Model [{model_id}] {model.get('name')} (type={model.get('type')})")

    # Recursively clone nested models first
    source_cards = find_source_cards(model.get("dataset_query", {}))
    for sc in source_cards:
        clone_model_card(src, tgt, sc, target_db, table_map, field_map,
                        target_collection_id, name_suffix, cloned_models)

    new_model = {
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
        new_model["parameters"] = remap_with_models(
            model["parameters"], table_map, field_map, target_db, {}, cloned_models)
    if model.get("result_metadata"):
        new_model["result_metadata"] = remap_with_models(
            model["result_metadata"], table_map, field_map, target_db, {}, cloned_models)
    if target_collection_id is not None:
        new_model["collection_id"] = target_collection_id

    r = tgt.post("/card", new_model)
    cloned_models[model_id] = r["id"]
    print(f"      -> [{r['id']}]")
    return r["id"]


def create_click_behavior_collection(tgt: MetabaseSession, dashboard_name: str,
                                     parent_collection_id):
    """Create a separate collection for drill-down/click target questions."""
    collection_name = "Click behavior queries"
    if parent_collection_id is None:
        collection_name = f"{dashboard_name} - click behavior queries"
    data = {"name": collection_name}
    if parent_collection_id is not None:
        data["parent_id"] = parent_collection_id

    try:
        coll = tgt.post("/collection", data)
    except Exception as e:
        print("  [WARN] Could not create click behavior query collection: "
              f"{e}. Using dashboard collection instead.")
        return parent_collection_id

    coll_id = coll.get("id")
    print(f"  Click behavior query collection: [{coll_id}] {collection_name}")
    return coll_id


def create_dashboard_query_collection(tgt: MetabaseSession, dashboard_name: str,
                                      parent_collection_id):
    """Create a separate collection for saved questions used by dashboard cards."""
    collection_name = "Dashboard queries"
    if parent_collection_id is None:
        collection_name = f"{dashboard_name} - dashboard queries"
    data = {"name": collection_name}
    if parent_collection_id is not None:
        data["parent_id"] = parent_collection_id

    try:
        coll = tgt.post("/collection", data)
    except Exception as e:
        print("  [WARN] Could not create dashboard query collection: "
              f"{e}. Using dashboard collection instead.")
        return parent_collection_id

    coll_id = coll.get("id")
    print(f"  Dashboard query collection: [{coll_id}] {collection_name}")
    return coll_id


def clone_dashboard(src: MetabaseSession, tgt: MetabaseSession,
                    dash_id: int, src_db_id: int, tgt_db_id: int,
                    table_map: dict, field_map: dict,
                    new_dash_name: str, target_collection_id, name_suffix: str):
    """Clone a dashboard from source to target Metabase."""
    name_suffix = normalize_name_suffix(name_suffix)

    dash = src.get(f"/dashboard/{dash_id}")
    print(f"  Source: [{dash_id}] {dash['name']}")
    print(f"  Cards: {len(dash.get('dashcards', []))}, Tabs: {len(dash.get('tabs', []))}")

    # Filter out already-cloned cards
    original_dashcards = [
        dc for dc in dash.get('dashcards', [])
        if not has_clone_suffix(dc.get('card', {}).get('name', ''), name_suffix)
    ]
    original_tabs = dash.get('tabs', [])

    # Tab mapping
    tab_id_map = {}
    new_tabs = []
    for idx, tab in enumerate(original_tabs):
        new_tab = {"id": -(idx + 100), "name": tab.get("name", ""), "position": tab.get("position", idx)}
        if "entity_id" in tab:
            new_tab["entity_id"] = None
        tab_id_map[tab["id"]] = new_tab["id"]
        new_tabs.append(new_tab)

    # Create dashboard on target with parameters
    dash_params = dash.get("parameters", [])
    new_params = remap_with_models(dash_params, table_map, field_map, tgt_db_id,
                                   {}, {}) if dash_params else []

    new_dash_data = {
        "name": new_dash_name,
        "description": dash.get("description"),
        "parameters": new_params,
    }
    if target_collection_id is not None:
        new_dash_data["collection_id"] = target_collection_id

    new_dash = tgt.post("/dashboard", new_dash_data)
    new_dash_id = new_dash["id"]
    dashboard_collection_id = new_dash.get("collection_id", target_collection_id)
    print(f"  Created dashboard: [{new_dash_id}] {new_dash_name}")

    # Fetch visible dashcard cards and any saved questions used as click targets.
    dashcard_card_ids = []
    seen_dashcard_card_ids = set()
    card_sources = {}
    click_target_card_ids = set()
    click_target_dashboard_ids = set()

    for dc in original_dashcards:
        cid = dc.get("card_id")
        if not cid:
            continue

        # The dashcard's own card plus any combined-chart series cards
        for series_cid in [cid] + [sc["id"] for sc in dc.get("series") or []]:
            if series_cid not in seen_dashcard_card_ids:
                dashcard_card_ids.append(series_cid)
                seen_dashcard_card_ids.add(series_cid)
            if series_cid not in card_sources:
                card_sources[series_cid] = src.get(f"/card/{series_cid}")

        card = card_sources[cid]

        dc_viz = dc.get("visualization_settings", {})
        card_viz = card.get("visualization_settings", {})
        click_target_card_ids.update(find_click_behavior_card_targets(dc_viz))
        click_target_card_ids.update(find_click_behavior_card_targets(card_viz))
        click_target_dashboard_ids.update(find_click_behavior_dashboard_targets(dc_viz))
        click_target_dashboard_ids.update(find_click_behavior_dashboard_targets(card_viz))

    cloned_models = {}
    card_id_map = {}
    card_meta_map = {}  # old_card_id -> (old_meta, new_meta)

    pending_click_targets = sorted(click_target_card_ids - set(card_sources))
    missing_click_targets = set()
    while pending_click_targets:
        target_card_id = pending_click_targets.pop(0)
        if target_card_id in card_sources:
            continue
        try:
            linked_card = src.get(f"/card/{target_card_id}")
        except Exception as e:
            missing_click_targets.add(target_card_id)
            print(f"  [WARN] Could not fetch click target card {target_card_id}: {e}")
            continue

        card_sources[target_card_id] = linked_card
        linked_viz = linked_card.get("visualization_settings", {})
        nested_targets = find_click_behavior_card_targets(linked_viz)
        click_target_card_ids.update(nested_targets)
        click_target_dashboard_ids.update(find_click_behavior_dashboard_targets(linked_viz))
        for nested_target in sorted(nested_targets):
            if nested_target not in card_sources and nested_target not in pending_click_targets:
                pending_click_targets.append(nested_target)

    linked_only_card_ids = sorted(set(card_sources) - set(dashcard_card_ids))
    dashboard_query_collection_id = dashboard_collection_id
    if dashcard_card_ids:
        dashboard_query_collection_id = create_dashboard_query_collection(
            tgt, new_dash_name, dashboard_collection_id)

    if linked_only_card_ids:
        print(f"  Click behavior linked questions: {linked_only_card_ids}")
    click_behavior_collection_id = None
    if linked_only_card_ids:
        click_behavior_collection_id = create_click_behavior_collection(
            tgt, new_dash_name, dashboard_collection_id)

    external_dashboard_targets = sorted(click_target_dashboard_ids - {dash_id})
    if external_dashboard_targets:
        print("  [WARN] Click behavior links to other dashboard IDs "
              f"not cloned here: {external_dashboard_targets}")

    if missing_click_targets:
        print("  [WARN] These click target cards could not be cloned, so their "
              f"targetId values will remain unchanged: {sorted(missing_click_targets)}")

    # Collect and clone models used by visible and linked cards.
    all_models = set()
    for card in card_sources.values():
        all_models.update(find_source_cards(card.get("dataset_query", {})))

    if all_models:
        print(f"  Models found: {sorted(all_models)}")
        for mid in sorted(all_models):
            clone_model_card(src, tgt, mid, tgt_db_id, table_map, field_map,
                           dashboard_query_collection_id, name_suffix, cloned_models)

    # Clone cards
    print(f"\n  Cloning cards...")
    clone_card_ids = dashcard_card_ids + [
        cid for cid in sorted(card_sources) if cid not in seen_dashcard_card_ids
    ]

    for cid in clone_card_ids:
        card = card_sources[cid]
        if cid in cloned_models:      # already cloned as a source of another card
            card_id_map[cid] = cloned_models[cid]
            print(f"    [{cid}] -> [{cloned_models[cid]}] (already cloned as a source)")
            continue

        dq = remap_with_models(card["dataset_query"], table_map, field_map, tgt_db_id,
                               card_id_map, cloned_models)

        new_card = {
            "name": card["name"] + name_suffix,
            "type": card.get("type") or "question",
            "description": card.get("description"),
            "display": card.get("display", "table"),
            "database_id": tgt_db_id,
            "dataset_query": dq,
            "visualization_settings": card.get("visualization_settings", {}),
        }

        if card.get("parameters"):
            # The question's own filter settings (multi-select, defaults, value lists)
            new_card["parameters"] = remap_with_models(
                card["parameters"], table_map, field_map, tgt_db_id, card_id_map, cloned_models)
        if card.get("result_metadata"):
            old_meta = card["result_metadata"]
            new_meta = remap_with_models(old_meta, table_map, field_map, tgt_db_id,
                                         card_id_map, cloned_models)
            new_card["result_metadata"] = new_meta
            card_meta_map[cid] = (old_meta, new_meta)

        card_collection_id = dashboard_query_collection_id
        if cid not in seen_dashcard_card_ids and click_behavior_collection_id is not None:
            card_collection_id = click_behavior_collection_id
        if card_collection_id is not None:
            new_card["collection_id"] = card_collection_id

        r = tgt.post("/card", new_card)
        card_id_map[cid] = r["id"]
        marker = " linked" if cid not in seen_dashcard_card_ids else ""
        print(f"    [{cid}] -> [{r['id']}]{marker}")

    if not card_id_map:
        print("\n  [WARN] No cards were cloned!")

    dashboard_id_map = {dash_id: new_dash_id}

    # Card-level visualization settings can also contain column click behavior.
    for cid in clone_card_ids:
        card = card_sources[cid]
        old_meta, new_meta = card_meta_map.get(cid, ([], []))
        new_card_viz = remap_visualization_settings(
            card.get("visualization_settings", {}),
            table_map, field_map, tgt_db_id,
            card_id_map, cloned_models,
            old_meta, new_meta,
            dashboard_id_map, tab_id_map)
        if new_card_viz != card.get("visualization_settings", {}):
            try:
                tgt.put(f"/card/{card_id_map[cid]}",
                        {"visualization_settings": new_card_viz})
            except Exception as e:
                print(f"    [WARN] Could not update card [{card_id_map[cid]}] viz settings: {e}")

    # Build dashcards with full visualization transfer
    new_dashcards = []
    for dc in original_dashcards:
        cid = dc.get("card_id")
        if cid and cid not in card_id_map:
            continue

        # Text/heading/link boxes have no card_id and are kept as-is
        new_card_id = card_id_map[cid] if cid else None
        src_viz = dc.get("visualization_settings", {})
        old_meta, new_meta = card_meta_map.get(cid, ([], []))
        new_viz = remap_visualization_settings(
            src_viz,
            table_map, field_map, tgt_db_id,
            card_id_map, cloned_models,
            old_meta, new_meta,
            dashboard_id_map, tab_id_map)

        new_dc = {
            "card_id": new_card_id,
            "row": dc.get("row", 0), "col": dc.get("col", 0),
            "size_x": dc.get("size_x", 12), "size_y": dc.get("size_y", 6),
            "visualization_settings": new_viz,
            "series": [{"id": card_id_map.get(sc["id"], sc["id"])}
                       for sc in dc.get("series") or []],
        }

        old_tab = dc.get("dashboard_tab_id")
        if old_tab is not None and old_tab in tab_id_map:
            new_dc["dashboard_tab_id"] = tab_id_map[old_tab]
        if dc.get("inline_parameters"):
            new_dc["inline_parameters"] = dc["inline_parameters"]

        if dc.get("parameter_mappings"):
            new_pm = []
            for pm in dc["parameter_mappings"]:
                p = copy.deepcopy(pm)
                if "card_id" in p:
                    p["card_id"] = card_id_map.get(p["card_id"], p["card_id"])
                if "target" in p:
                    p["target"] = remap_with_models(
                        p["target"], table_map, field_map, tgt_db_id,
                        card_id_map, cloned_models)
                new_pm.append(p)
            new_dc["parameter_mappings"] = new_pm

        new_dashcards.append(new_dc)

    for idx, dc in enumerate(new_dashcards):
        dc["id"] = -(idx + 1)

    # Add dashcards, tabs, final filters and dashboard settings in one request
    print(f"\n  Adding {len(new_dashcards)} dashcards to dashboard (with viz fix)...")
    payload = {"dashcards": new_dashcards, "tabs": new_tabs}
    if dash_params:
        # Remapped again now that the final card_id mapping is known
        payload["parameters"] = remap_with_models(dash_params, table_map, field_map,
                                                  tgt_db_id, card_id_map, cloned_models)
    for key in ("width", "auto_apply_filters"):
        if dash.get(key) is not None:
            payload[key] = dash[key]
    resp = tgt.put(f"/dashboard/{new_dash_id}", payload)

    if resp.get("dashcards") is not None:
        print(f"  Dashcards added: {len(resp.get('dashcards', []))}, "
              f"Tabs: {len(resp.get('tabs', []))}, Filters: {len(resp.get('parameters', []))}")
        print(f"\n  -> {tgt.base_url}/dashboard/{new_dash_id}")
        return new_dash_id
    else:
        print(f"  [FAIL] {resp}")
        return None


def dashboard_database_ids(dash):
    """Database IDs queried by the cards on a dashboard."""
    ids = set()
    for dc in dash.get("dashcards", []):
        card = dc.get("card") or {}
        db = card.get("database_id") or (card.get("dataset_query") or {}).get("database")
        if isinstance(db, int):
            ids.add(db)
    return ids


def select_dashboards(src: MetabaseSession):
    """Ask which source dashboards to clone: one ID, a comma-separated list, or 'all'."""
    while True:
        answer = input(f"\nDashboards to clone - ID, comma-separated IDs, or 'all' "
                       f"[{SRC_DASHBOARD_ID}]: ").strip() or str(SRC_DASHBOARD_ID)
        dashboards = []
        if answer.lower() == "all":
            print(f"  Finding dashboards that query source database {SRC_DB_ID}...")
            for d in src.get("/dashboard?f=all"):
                if d.get("archived"):
                    continue
                full = src.get(f"/dashboard/{d['id']}")
                if SRC_DB_ID in dashboard_database_ids(full):
                    dashboards.append(full)
        else:
            try:
                ids = [int(x) for x in answer.replace(" ", "").split(",") if x]
            except ValueError:
                print("  Please enter numbers separated by commas, or 'all'")
                continue
            for i in ids:
                try:
                    dashboards.append(src.get(f"/dashboard/{i}"))
                except Exception as e:
                    print(f"  [WARN] Dashboard {i} skipped: {e}")

        if not dashboards:
            print("  No dashboards selected.")
            continue
        print(f"  Selected {len(dashboards)} dashboard(s):")
        for d in dashboards:
            print(f"    [{d['id']}] {d['name']}")
        if len(dashboards) == 1 or input("  Clone all of these? (y/n): ").strip().lower() == "y":
            return dashboards


def ask_login(label, url, api_key, username, password):
    """Ask for any login detail missing from config_cross.json (password hidden)."""
    if api_key:
        return username, password
    if not username:
        username = input(f"{label} Metabase email ({url}): ").strip()
    if not password:
        password = getpass.getpass(f"{label} Metabase password (hidden): ")
    return username, password


def main():
    global SRC_USERNAME, SRC_PASSWORD, TGT_USERNAME, TGT_PASSWORD
    print("=" * 60)
    print("  Cross-Metabase Dashboard Cloner")
    print("=" * 60)

    # Connect to source
    print(f"\n[1/2] Connecting to source: {SRC_METABASE_URL}")
    SRC_USERNAME, SRC_PASSWORD = ask_login("Source", SRC_METABASE_URL, SRC_API_KEY,
                                           SRC_USERNAME, SRC_PASSWORD)
    try:
        src = MetabaseSession(SRC_METABASE_URL, SRC_API_KEY, SRC_USERNAME, SRC_PASSWORD, SRC_SSL_VERIFY)
    except Exception as e:
        print(f"[FAIL] Source auth: {e}")
        sys.exit(1)
    print("  [OK] Source connected")

    # Connect to target
    print(f"\n[2/2] Connecting to target: {TGT_METABASE_URL}")
    TGT_USERNAME, TGT_PASSWORD = ask_login("Target", TGT_METABASE_URL, TGT_API_KEY,
                                           TGT_USERNAME, TGT_PASSWORD)
    try:
        tgt = MetabaseSession(TGT_METABASE_URL, TGT_API_KEY, TGT_USERNAME, TGT_PASSWORD, TGT_SSL_VERIFY)
    except Exception as e:
        print(f"[FAIL] Target auth: {e}")
        sys.exit(1)
    print("  [OK] Target connected")

    dashboards = select_dashboards(src)
    clone_count = 0
    failed = []

    while True:
        print(f"\n{'─' * 60}")
        print(f"  Clone run #{clone_count + 1}")
        print(f"{'─' * 60}")

        # Prompt for target database ID
        while True:
            try:
                tgt_db_str = input("\nTarget database ID (on target Metabase): ").strip()
                if not tgt_db_str:
                    print("  Please enter a number")
                    continue
                tgt_db_id = int(tgt_db_str)
                break
            except ValueError:
                print("  Please enter a valid number")

        # Verify target DB exists
        try:
            db_info = tgt.get(f"/database/{tgt_db_id}")
            print(f"  Found database: {db_info.get('name')}")
        except Exception:
            print(f"  [WARN] Database {tgt_db_id} not found on target, continuing anyway")

        # Build mapping (once per target database)
        print(f"\n  Mapping DB {SRC_DB_ID} (source) -> DB {tgt_db_id} (target)...")
        try:
            table_map, field_map, missing = build_metadata_mapping(
                src, tgt, SRC_DB_ID, tgt_db_id)
            print(f"  Tables: {len(table_map)}, Fields: {len(field_map)}")
            if missing:
                print(f"  Missing tables: {len(missing)}")
                tgt_tables = tgt.get(f"/database/{tgt_db_id}/metadata?include_hidden=true")["tables"]
                print(f"  Target database {tgt_db_id} has {len(tgt_tables)} table(s) in Metabase.")
                if not tgt_tables:
                    print("  -> Metabase has not scanned it yet. Wait for the sync to finish "
                          "(or Admin > Databases > Sync database schema now) and retry.")
                print("  Examples (schema.table) - source missing on target / present on target:")
                for name in missing[:5]:
                    print(f"    source: {name}")
                for t in tgt_tables[:5]:
                    print(f"    target: {t.get('schema')}.{t['name']}")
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
            new_dash_name = input("New dashboard name: ").strip()
            if not new_dash_name:
                new_dash_name = f"{dashboards[0].get('name')} (cross-clone)"
                print(f"  Auto name: {new_dash_name}")
            jobs = [(dashboards[0], new_dash_name)]
            batch_coll_id = None
        else:
            batch_name = input("Collection name for this batch on the target "
                               "[Cross-cloned dashboards]: ").strip() or "Cross-cloned dashboards"
            name_suffix = input("Suffix added to each dashboard name [ (cross-clone)]: ") \
                or " (cross-clone)"
            try:
                batch_coll_id = tgt.post("/collection", {"name": batch_name})["id"]
                print(f"  Batch collection created: [{batch_coll_id}] {batch_name}")
            except Exception as e:
                print(f"  [WARN] Batch collection error: {e}")
                batch_coll_id = None
            jobs = [(d, d["name"] + name_suffix) for d in dashboards]

        for idx, (src_dash, new_dash_name) in enumerate(jobs, 1):
            print(f"\n  [{idx}/{len(jobs)}] [{src_dash['id']}] {src_dash['name']} -> {new_dash_name}")

            # Create collection on target
            coll_data = {"name": new_dash_name}
            if batch_coll_id is not None:
                coll_data["parent_id"] = batch_coll_id
            try:
                coll_id = tgt.post("/collection", coll_data).get("id")
                print(f"  Collection created: [{coll_id}]")
            except Exception as e:
                print(f"  [WARN] Collection error: {e}")
                coll_id = batch_coll_id

            print(f"\n  Cloning...")
            try:
                new_id = clone_dashboard(src, tgt, src_dash["id"], SRC_DB_ID, tgt_db_id,
                                         table_map, field_map, new_dash_name, coll_id, NAME_SUFFIX)
            except Exception as e:
                print(f"  [FAIL] {src_dash['name']}: {e}")
                new_id = None

            if new_id:
                clone_count += 1
                print(f"\n  Done!")
            else:
                failed.append(f"[{src_dash['id']}] {src_dash['name']} -> DB {tgt_db_id}")

        print(f"\n{'─' * 60}")
        another = input("Clone to another database? (y/n): ").strip().lower()
        if another != 'y':
            break

    print(f"\n{'=' * 60}")
    print(f"  Finished! Dashboards cloned: {clone_count}")
    if failed:
        print(f"  Failed: {len(failed)}")
        for f in failed:
            print(f"    {f}")
    print(f"{'=' * 60}")


if __name__ == "__main__":
    main()
