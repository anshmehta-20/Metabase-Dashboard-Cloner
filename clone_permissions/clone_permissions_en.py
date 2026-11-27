#!/usr/bin/env python3
"""
Transfer Metabase permission groups, group memberships, and permissions
(database graph + collection graph) from one Metabase server to another.

Settings are loaded from config_permissions.json (same folder as this script).

SAFETY
------
- Defaults to DRY RUN (dry_run: true in config). Nothing is created or changed
  on the target until you explicitly set "dry_run": false.
- Never deletes or overwrites unrelated target permissions. Database/collection
  permission entries are merged key-by-key into the target's existing graph;
  anything on the target that the script can't map from the source is left
  untouched.
- "All Users" is always skipped (its membership is automatic in Metabase and
  can't be managed via this kind of sync).
- "Administrators" is skipped unless you set "include_admin_group": true,
  since replicating admin access automatically is a meaningful security
  decision that should be opted into deliberately.
"""

import copy
import json
import os
import sys
import warnings

import requests

try:
    import certifi
    _CERTIFI_PATH = certifi.where()
except ImportError:
    _CERTIFI_PATH = None

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

# ============================================================================
# Load settings
# ============================================================================

CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config_permissions.json")
if not os.path.exists(CONFIG_FILE):
    print(f"[FAIL] Config file not found: {CONFIG_FILE}")
    sys.exit(1)

with open(CONFIG_FILE, "r", encoding="utf-8") as f:
    CFG = json.load(f)

SRC = CFG["source"]
TGT = CFG["target"]

DRY_RUN = CFG.get("dry_run", True)
CREATE_MISSING_USERS = CFG.get("create_missing_users", False)
SYNC_DB_PERMISSIONS = CFG.get("sync_database_permissions", True)
SYNC_COLLECTION_PERMISSIONS = CFG.get("sync_collection_permissions", True)
INCLUDE_ADMIN_GROUP = CFG.get("include_admin_group", False)
EXTRA_SKIP_GROUPS = set(CFG.get("skip_groups", []))

ALWAYS_SKIP_GROUPS = {"All Users"}
if not INCLUDE_ADMIN_GROUP:
    ALWAYS_SKIP_GROUPS = ALWAYS_SKIP_GROUPS | {"Administrators"}
SKIP_GROUPS = ALWAYS_SKIP_GROUPS | EXTRA_SKIP_GROUPS


def _resolve_ssl(ssl_verify):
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
    return _CERTIFI_PATH if _CERTIFI_PATH else True


class MetabaseSession:
    """Thin wrapper around a requests session with Metabase auth."""

    def __init__(self, base_url, api_key="", username="", password="", ssl_verify=True):
        self.base_url = base_url.rstrip("/")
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

    def get(self, path):
        resp = self.session.get(f"{self.base_url}/api{path}", verify=self.verify)
        resp.raise_for_status()
        return resp.json()

    def post(self, path, data):
        resp = self.session.post(f"{self.base_url}/api{path}", json=data, verify=self.verify)
        if not resp.ok:
            raise RuntimeError(f"POST {path} -> {resp.status_code}: {resp.text[:300]}")
        return resp.json() if resp.text else {}

    def put(self, path, data):
        resp = self.session.put(f"{self.base_url}/api{path}", json=data, verify=self.verify)
        if not resp.ok:
            raise RuntimeError(f"PUT {path} -> {resp.status_code}: {resp.text[:300]}")
        return resp.json() if resp.text else {}


def connect(cfg, label):
    print(f"\nConnecting to {label}: {cfg['metabase_url']}")
    sess = MetabaseSession(
        cfg["metabase_url"],
        cfg.get("api_key", ""),
        cfg.get("username", ""),
        cfg.get("password", ""),
        cfg.get("ssl_verify", True),
    )
    print(f"  [OK] {label} connected")
    return sess


# ============================================================================
# Groups
# ============================================================================

def fetch_groups(session):
    """Returns {group_id(int): name(str)}."""
    data = session.get("/permissions/group")
    return {g["id"]: g["name"] for g in data}


def build_group_id_map(src_groups, tgt_groups, tgt_session, dry_run):
    """
    Match source groups to target groups by name; create missing ones on the
    target (unless dry_run). Returns {str(src_id): str(tgt_id)}.
    """
    tgt_by_name = {name: gid for gid, name in tgt_groups.items()}
    group_id_map = {}

    print("\n--- Groups ---")
    for src_id, name in src_groups.items():
        if name in SKIP_GROUPS:
            print(f"  [SKIP] '{name}' (built-in / excluded)")
            continue

        if name in tgt_by_name:
            tgt_id = tgt_by_name[name]
            group_id_map[str(src_id)] = str(tgt_id)
            print(f"  [OK] '{name}' matched -> target group {tgt_id}")
            continue

        if dry_run:
            group_id_map[str(src_id)] = f"NEW:{name}"
            print(f"  [DRY-RUN] would create group '{name}' on target "
                  f"(previewing its membership/permissions using a placeholder)")
            continue

        try:
            created = tgt_session.post("/permissions/group", {"name": name})
        except Exception as e:
            print(f"  [WARN] could not create group '{name}' on target: {e}")
            continue
        tgt_id = created["id"]
        group_id_map[str(src_id)] = str(tgt_id)
        print(f"  [OK] created '{name}' -> target group {tgt_id}")

    return group_id_map


# ============================================================================
# Users & membership
# ============================================================================

def fetch_users(session):
    """Returns {user_id(int): email(str)} for active users."""
    data = session.get("/user?status=all&limit=2000")
    rows = data["data"] if isinstance(data, dict) and "data" in data else data
    return {u["id"]: u.get("email", "") for u in rows}


def fetch_membership_by_group(session):
    """Returns {group_id(int): set(user_id)} from /permissions/membership."""
    data = session.get("/permissions/membership")
    by_group = {}
    for _user_id, memberships in data.items():
        for m in memberships:
            gid = m["group_id"]
            by_group.setdefault(gid, set()).add(m["user_id"])
    return by_group


def sync_memberships(src, tgt, group_id_map, src_users, tgt_users, dry_run):
    print("\n--- Group membership ---")
    src_membership = fetch_membership_by_group(src)
    tgt_membership = {} if dry_run else fetch_membership_by_group(tgt)
    tgt_email_to_id = {email.lower(): uid for uid, email in tgt_users.items() if email}

    for src_group_id_str, tgt_group_id_str in group_id_map.items():
        src_group_id = int(src_group_id_str)
        is_new_group = tgt_group_id_str.startswith("NEW:")
        member_ids = src_membership.get(src_group_id, set())
        existing_tgt_members = set() if (dry_run or is_new_group) else tgt_membership.get(int(tgt_group_id_str), set())
        group_label = tgt_group_id_str[4:] + " (not yet created)" if is_new_group else tgt_group_id_str

        for uid in member_ids:
            email = src_users.get(uid, "")
            if not email:
                print(f"  [WARN] source user {uid} has no email, skipping")
                continue

            tgt_uid = tgt_email_to_id.get(email.lower())

            if tgt_uid is None:
                if not CREATE_MISSING_USERS:
                    print(f"  [WARN] '{email}' not found on target, skipping (set create_missing_users to add)")
                    continue
                if dry_run:
                    print(f"  [DRY-RUN] would create user '{email}' on target")
                else:
                    try:
                        new_user = tgt.post("/user", {
                            "email": email,
                            "first_name": email.split("@")[0],
                        })
                        tgt_uid = new_user["id"]
                        tgt_email_to_id[email.lower()] = tgt_uid
                        tgt_users[tgt_uid] = email
                        print(f"  [OK] created user '{email}' on target (invite email sent by Metabase)")
                    except Exception as e:
                        print(f"  [WARN] could not create user '{email}' on target: {e}")
                        continue

            if dry_run:
                print(f"  [DRY-RUN] would add '{email}' to group {group_label}")
                continue

            if tgt_uid in existing_tgt_members:
                continue

            try:
                tgt.post("/permissions/membership", {"group_id": int(tgt_group_id_str), "user_id": tgt_uid})
                print(f"  [OK] added '{email}' to group {tgt_group_id_str}")
            except Exception as e:
                print(f"  [WARN] could not add '{email}' to group {tgt_group_id_str}: {e}")


# ============================================================================
# Databases (for permission graph remapping)
# ============================================================================

def referenced_permission_keys(groups_graph, group_id_map):
    """
    Returns the set of str(db_id) / str(collection_id) keys that any of the
    relevant source groups actually have a permission entry for. Used to tell
    apart 'this missing database has permissions that will be lost' from
    'this missing database was never referenced, nothing to skip'.
    """
    referenced = set()
    for src_group_id in group_id_map:
        perms = groups_graph.get(src_group_id, {})
        referenced.update(str(k) for k in perms)
    return referenced


def fetch_databases(session):
    data = session.get("/database")
    rows = data["data"] if isinstance(data, dict) and "data" in data else data
    return {d["id"]: d["name"] for d in rows}


def build_db_id_map(src_dbs, tgt_dbs, referenced_ids):
    tgt_by_name = {name: did for did, name in tgt_dbs.items()}
    db_id_map = {}
    print("\n--- Databases ---")
    for src_id, name in src_dbs.items():
        if name in tgt_by_name:
            db_id_map[str(src_id)] = str(tgt_by_name[name])
            print(f"  [OK] '{name}' matched -> target db {tgt_by_name[name]}")
        elif str(src_id) in referenced_ids:
            print(f"  [WARN] '{name}' not found on target — permissions set on this database will be skipped")
        else:
            print(f"  [INFO] '{name}' not found on target (no permissions reference it)")
    return db_id_map


# ============================================================================
# Collections (for permission graph remapping)
# ============================================================================

def fetch_collections(session):
    data = session.get("/collection?archived=false")
    rows = data["data"] if isinstance(data, dict) and "data" in data else data
    # Personal collections (one per user) are always excluded — they belong
    # to a single person and shouldn't be permission-managed like shared
    # team collections.
    rows = [c for c in rows if not c.get("personal_owner_id")]
    return rows


def build_collection_path_map(collections):
    """Returns {path_tuple: collection_id} where path is the chain of names."""
    id_to_name = {c["id"]: c["name"] for c in collections}
    path_map = {}
    for c in collections:
        loc = (c.get("location") or "/").strip("/")
        ancestor_ids = [int(x) for x in loc.split("/") if x]
        names = tuple(id_to_name.get(i, f"#{i}") for i in ancestor_ids) + (c["name"],)
        path_map[names] = c["id"]
    return path_map


def build_collection_id_map(src_collections, tgt_collections, referenced_ids):
    src_paths = build_collection_path_map(src_collections)
    tgt_paths = build_collection_path_map(tgt_collections)

    collection_id_map = {"root": "root"}
    print("\n--- Collections ---")
    for path, src_id in src_paths.items():
        label = " / ".join(path)
        if path in tgt_paths:
            tgt_id = tgt_paths[path]
            collection_id_map[str(src_id)] = str(tgt_id)
            print(f"  [OK] '{label}' matched -> target collection {tgt_id}")
        elif str(src_id) in referenced_ids:
            print(f"  [WARN] '{label}' not found on target — permissions set on this collection will be skipped")
        else:
            print(f"  [INFO] '{label}' not found on target (no permissions reference it)")
    return collection_id_map


# ============================================================================
# Permission graph merging (database graph + collection graph share this shape)
# ============================================================================

def merge_graph_groups(tgt_groups_graph, src_groups_graph, group_id_map, key_id_map):
    """
    Merge source group permission entries into a copy of the target's current
    groups graph. Only touches groups present in group_id_map and keys
    (db/collection ids) present in key_id_map. Everything else on the target
    is left as-is. Permission values themselves are copied verbatim (they are
    treated as opaque, since their internal shape varies by Metabase version).
    """
    merged = copy.deepcopy(tgt_groups_graph)
    applied, skipped = 0, 0

    for src_group_id, src_perms in src_groups_graph.items():
        tgt_group_id = group_id_map.get(str(src_group_id))
        if not tgt_group_id:
            continue

        merged.setdefault(tgt_group_id, {})
        for src_key, perm_value in src_perms.items():
            tgt_key = key_id_map.get(str(src_key)) if src_key != "root" else "root"
            if not tgt_key:
                skipped += 1
                continue
            merged[tgt_group_id][str(tgt_key)] = copy.deepcopy(perm_value)
            applied += 1

    return merged, applied, skipped


def sync_database_permissions(src, tgt, group_id_map, dry_run):
    print("\n--- Database permissions ---")
    src_dbs = fetch_databases(src)
    tgt_dbs = fetch_databases(tgt)

    src_graph = src.get("/permissions/graph")
    tgt_graph = tgt.get("/permissions/graph")

    referenced_ids = referenced_permission_keys(src_graph.get("groups", {}), group_id_map)
    db_id_map = build_db_id_map(src_dbs, tgt_dbs, referenced_ids)

    merged_groups, applied, skipped = merge_graph_groups(
        tgt_graph.get("groups", {}), src_graph.get("groups", {}), group_id_map, db_id_map)

    print(f"  {applied} database-permission entries would be applied, {skipped} skipped (unmapped)")

    if dry_run:
        print("  [DRY-RUN] not writing changes")
        return

    tgt.put("/permissions/graph", {"revision": tgt_graph["revision"], "groups": merged_groups})
    print("  [OK] target database permissions updated")


def sync_collection_permissions(src, tgt, group_id_map, dry_run):
    print("\n--- Collection permissions ---")
    src_collections = fetch_collections(src)
    tgt_collections = fetch_collections(tgt)

    src_graph = src.get("/collection/graph")
    tgt_graph = tgt.get("/collection/graph")

    referenced_ids = referenced_permission_keys(src_graph.get("groups", {}), group_id_map)
    collection_id_map = build_collection_id_map(src_collections, tgt_collections, referenced_ids)

    merged_groups, applied, skipped = merge_graph_groups(
        tgt_graph.get("groups", {}), src_graph.get("groups", {}), group_id_map, collection_id_map)

    print(f"  {applied} collection-permission entries would be applied, {skipped} skipped (unmapped)")

    if dry_run:
        print("  [DRY-RUN] not writing changes")
        return

    tgt.put("/collection/graph", {"revision": tgt_graph["revision"], "groups": merged_groups})
    print("  [OK] target collection permissions updated")


# ============================================================================
# Main
# ============================================================================

def main():
    print("=" * 60)
    print("  Metabase Permissions Transfer")
    print(f"  Mode: {'DRY RUN (no changes will be made)' if DRY_RUN else 'LIVE (changes will be applied)'}")
    print("=" * 60)

    src = connect(SRC, "source")
    tgt = connect(TGT, "target")

    src_groups = fetch_groups(src)
    tgt_groups = fetch_groups(tgt)
    group_id_map = build_group_id_map(src_groups, tgt_groups, tgt, DRY_RUN)

    if not group_id_map:
        print("\n[WARN] No groups matched or created — nothing to do for membership/permissions.")
    else:
        src_users = fetch_users(src)
        tgt_users = fetch_users(tgt)
        sync_memberships(src, tgt, group_id_map, src_users, tgt_users, DRY_RUN)

        if SYNC_DB_PERMISSIONS:
            sync_database_permissions(src, tgt, group_id_map, DRY_RUN)

        if SYNC_COLLECTION_PERMISSIONS:
            sync_collection_permissions(src, tgt, group_id_map, DRY_RUN)

    print(f"\n{'=' * 60}")
    if DRY_RUN:
        print("  Dry run complete. Set \"dry_run\": false in config_permissions.json to apply.")
    else:
        print("  Done.")
    print(f"{'=' * 60}")


if __name__ == "__main__":
    main()