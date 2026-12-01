# Metabase Dashboard Cloner — Setup & Run Guide

Step-by-step guide to install dependencies, configure credentials, and run every Metabase cloning script in this directory.

---

## 1. Available Scripts

| Script | Purpose | Config Location |
|---|---|---|
| `clone_dashboard_interactive_en.py` | Clone dashboard(s) to another database on the **same Metabase server** | Top of `clone_dashboard_interactive_en.py` |
| `clone_view_simple_en.py` | Clone a dashboard within the **same database**, swapping the source table/view | Top of `clone_view_simple_en.py` |
| `cross_metabase/clone_cross_metabase_en.py` | Clone dashboard(s) from **one Metabase server to another** | `cross_metabase/config_cross.json` |
| `clone_permissions/clone_permissions_en.py` | Copy **groups, memberships, DB permissions, and collection permissions** between servers | `clone_permissions/config_permissions.json` |

---

## 2. Prerequisites & Environment Setup

- **Python 3.8+**
- **Metabase 0.50+** (cross-server cloning tested on Metabase 0.58)
- **Admin account** or an **API key** with admin/write permissions on both source and target Metabase instances

Install dependencies inside a virtual environment:

```bash
cd Metabase-Dashboard-Cloner
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

(`requirements.txt` installs `requests>=2.28` and `certifi`.)

---

## 3. Finding Dashboard & Database IDs

- **Dashboard ID:** Open the dashboard in Metabase and check the URL:
  `https://metabase.example.com/dashboard/73` $\rightarrow$ Dashboard ID is `73`.
- **Database ID:** Go to **Admin settings $\rightarrow$ Databases $\rightarrow$ select your database** and check the URL:
  `https://metabase.example.com/admin/databases/9` $\rightarrow$ Database ID is `9`.

> **Important:** Before cross-database or cross-server cloning, open **Admin settings $\rightarrow$ Databases $\rightarrow$ Target DB $\rightarrow$ Sync database schema now** on the target Metabase server so all target tables and fields exist in Metabase metadata.

---

## 4. Configuring & Running Each Script

> **Security:** Never commit real passwords, `api_key` values, or session tokens. Restore placeholder values before running `git add` / `git commit`.

### A. Same-Server Cross-Database (`clone_dashboard_interactive_en.py`)

1. Edit the `CONNECTION SETTINGS` block at the top of `clone_dashboard_interactive_en.py`:
   - `METABASE_URL` — Metabase base URL
   - `MB_USERNAME`, `MB_PASSWORD` — Admin email and password (leave empty `""` to be prompted interactively at startup with hidden password input)
   - `SOURCE_DB_ID` — Source database ID
   - `DASHBOARD_ID` — Default dashboard ID shown at the prompt
   - `NAME_SUFFIX` — Optional suffix appended to cloned card/model names (e.g., `" (DB2)"`)
2. Run:
   ```bash
   python3 clone_dashboard_interactive_en.py
   ```
3. Interactive prompts:
   - Enter email/password (if blank in script)
   - Dashboards to clone: enter a single ID (`7`), comma-separated IDs (`12, 15, 18`), `all` (every non-archived dashboard querying `SOURCE_DB_ID`), or press `Enter` for default
   - Target database ID and new dashboard name (or batch collection name + suffix if cloning multiple)
   - Option to repeat cloning to another target database

---

### B. Same-Database View/Table Swap (`clone_view_simple_en.py`)

1. Edit the `SETTINGS` block at the top of `clone_view_simple_en.py`:
   - `METABASE_URL`, `MB_USERNAME`, `MB_PASSWORD`
   - `DATABASE_ID` — Database containing both source and target views
   - `DASHBOARD_ID` — Source dashboard ID
   - `SOURCE_VIEW_SCHEMA`, `SOURCE_VIEW_NAME` — Schema and table/view name used by the source dashboard
   - `NAME_SUFFIX` — Suffix for cloned cards/models (e.g., `" (v2)"`)
2. Run:
   ```bash
   python3 clone_view_simple_en.py
   ```
3. Enter the target view name and new dashboard name when prompted.

---

### C. Cross-Server Cloning (`cross_metabase/clone_cross_metabase_en.py`)

1. Edit `cross_metabase/config_cross.json`:
   ```json
   {
       "source": {
           "metabase_url": "https://source-metabase.example.com/",
           "api_key": "",
           "username": "",
           "password": "",
           "ssl_verify": true,
           "database_id": 5,
           "dashboard_id": 4
       },
       "target": {
           "metabase_url": "https://target-metabase.example.com/",
           "api_key": "",
           "username": "",
           "password": "",
           "ssl_verify": true
       },
       "name_suffix": " "
   }
   ```
   - Provide **either** `api_key` **or** `username`/`password` for each server. Leaving `username`/`password` blank prompts you interactively at startup.
   - Set `"ssl_verify": false` only for trusted internal/self-signed HTTPS endpoints.
2. Run from `Metabase-Dashboard-Cloner/`:
   ```bash
   python3 cross_metabase/clone_cross_metabase_en.py
   ```
3. Choose single ID, comma-separated IDs, or `all`, confirm the target database ID on the target server, and provide the new dashboard name (or batch collection name + suffix).

---

### D. Permissions Migration (`clone_permissions/clone_permissions_en.py`)

1. Edit `clone_permissions/config_permissions.json`:
   ```json
   {
       "source": {
           "metabase_url": "https://source-metabase.example.com/",
           "api_key": "",
           "username": "",
           "password": "",
           "ssl_verify": true
       },
       "target": {
           "metabase_url": "https://target-metabase.example.com/",
           "api_key": "",
           "username": "",
           "password": "",
           "ssl_verify": true
       },
       "dry_run": true,
       "create_missing_users": true,
       "include_admin_group": false,
       "sync_database_permissions": false,
       "sync_collection_permissions": false,
       "skip_groups": []
   }
   ```
2. Run first in preview mode (`"dry_run": true`):
   ```bash
   python3 clone_permissions/clone_permissions_en.py
   ```
3. Review the planned changes, then toggle `"sync_database_permissions"` / `"sync_collection_permissions"` as needed, set `"dry_run": false`, and run again to apply.
   - `"All Users"` is always skipped; `"Administrators"` is skipped unless `"include_admin_group": true"`.
   - Existing unrelated permissions on the target server are preserved (merged non-destructively).

---

## 5. Recommended End-to-End Workflow

1. **Sync target DB metadata** in target Metabase (**Admin $\rightarrow$ Databases $\rightarrow$ Sync database schema now**).
2. **Clone dashboards** with `cross_metabase/clone_cross_metabase_en.py` (or the same-server script).
3. **Verify the printed dashboard URL** (cards, tabs, filters, and drill-through click behaviors).
4. **Migrate permissions** using `clone_permissions/clone_permissions_en.py` (`"dry_run": true` first, then `"dry_run": false`).

---

## 6. Troubleshooting

- **0 tables mapped / missing fields:** Run **Sync database schema now** on the target DB in Metabase Admin and wait for sync to finish.
- **HTTP 401 / 403:** Verify the account is an **Admin** or the API key has full permissions, and check `metabase_url` has the right scheme (`http://` vs `https://`).
- **SSL verification failure on internal hosts:** Set `"ssl_verify": false` in the JSON config (or ensure `certifi` is installed).
- **Clean up a test clone:** In Metabase, open the created collection and choose **$\cdots$ $\rightarrow$ Move to trash** (moves the dashboard and all cloned cards inside it).
