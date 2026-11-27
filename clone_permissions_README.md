# Metabase Permissions Cloner

The `clone_permissions_en.py` script transfers **Metabase groups, group
memberships, database permissions, and collection permissions** from one
Metabase server to another.

It is designed for situations where dashboards and collections have
already been cloned, but the **permission structure also needs to be
reproduced** on the target Metabase instance.

## Folder Structure

``` text
clone_permissions/
├── clone_permissions_en.py
├── config_permissions.json
└── README.md
```

## What the Script Clones

The script can transfer:

-   Permission groups
-   Group memberships
-   Database permissions
-   Collection permissions
-   Missing users referenced by source groups
-   Missing groups referenced by the source

The script matches users by **email address**, databases by **database
name**, and collections by their **full collection path**.

### Dry Run

The recommended first step is to run with:

``` json
"dry_run": true
```

In dry-run mode, the script does not create users/groups or write
permission changes. It shows what would happen.

After reviewing the output, change it to:

``` json
"dry_run": false
```

and run again to apply the changes.

### Existing Target Permissions Are Preserved

The script does not replace the target permission graph completely.

Instead, source permissions are merged into the existing target graph.
Existing target permissions that are unrelated to the source remain
untouched.

### Built-in Groups

`All Users` is always skipped.

`Administrators` is skipped by default because automatically
transferring administrator access can be a security risk.

To include the Administrators group, explicitly enable:

``` json
"include_admin_group": true
```

## Requirements

-   Python 3.8+
-   `requests`
-   `certifi` --- optional but recommended for SSL certificate handling
-   Administrator-level Metabase access or an API key with sufficient
    permissions
-   Source and target Metabase instances must be reachable from the
    machine running the script

Install dependencies:

``` bash
pip install requests certifi
```

## Configuration

Edit `config_permissions.json`.

Example:

``` json
{
    "source": {
        "metabase_url": "https://source-metabase.example.com/",
        "api_key": "",
        "username": "admin@example.com",
        "password": "your-password",
        "ssl_verify": true
    },
    "target": {
        "metabase_url": "https://target-metabase.example.com/",
        "api_key": "",
        "username": "admin@example.com",
        "password": "your-password",
        "ssl_verify": true
    },
    "dry_run": true,
    "create_missing_users": true,
    "include_admin_group": false,
    "sync_database_permissions": true,
    "sync_collection_permissions": true,
    "skip_groups": []
}
```

### Configuration Options

  -----------------------------------------------------------------------
  Option                              Description
  ----------------------------------- -----------------------------------
  `source.metabase_url`               URL of the source Metabase server

  `source.api_key`                    Source API key. If provided,
                                      username/password are ignored

  `source.username`                   Source Metabase username

  `source.password`                   Source Metabase password

  `source.ssl_verify`                 SSL verification setting

  `target.metabase_url`               URL of the target Metabase server

  `target.api_key`                    Target API key

  `target.username`                   Target Metabase username

  `target.password`                   Target Metabase password

  `target.ssl_verify`                 Target SSL verification setting

  `dry_run`                           Preview changes without writing
                                      them

  `create_missing_users`              Create target users when a source
                                      group member is missing

  `include_admin_group`               Include the Administrators group

  `sync_database_permissions`         Transfer database permissions

  `sync_collection_permissions`       Transfer collection permissions

  `skip_groups`                       Additional group names that should
                                      not be transferred
  -----------------------------------------------------------------------

## Authentication

The script supports two authentication methods.

### Username + Password

``` json
"api_key": "",
"username": "admin@example.com",
"password": "your-password"
```

### API Key

API keys are preferable when available:

``` json
"api_key": "mb_XXXXXXXXXXXXXXXX",
"username": "",
"password": ""
```

When an API key is supplied, username/password authentication is not
used.

## SSL Configuration

### Normal HTTPS

``` json
"ssl_verify": true
```

### Disable SSL Verification

Useful for internal servers with self-signed certificates:

``` json
"ssl_verify": false
```

This should generally be avoided for production systems.

### Custom CA Certificate

``` json
"ssl_verify": "C:/path/to/ca-bundle.crt"
```

If `certifi` is installed, the script can use its CA bundle
automatically.

## How Group Mapping Works

Source groups are matched to target groups by **group name**.

Example:

``` text
Source                          Target
────────────────────────────────────────────────
Faculty                         Faculty
IQAC                            IQAC
Research                        Research
```

If a group exists on the source but not on the target:

-   In dry-run mode, the script reports that it would create the group.
-   In live mode, the group is created on the target.

The source group's permissions and memberships are then mapped to the
newly created target group.

## How User Mapping Works

Users are matched by their email address.

Example:

``` text
Source user:
john@example.com

Target user:
john@example.com
```

The target user's internal Metabase ID does not need to be the same.

If the source user does not exist on the target:

``` json
"create_missing_users": true
```

allows the script to create the user.

Metabase may send an invitation email to the newly created user.

If:

``` json
"create_missing_users": false
```

the user is skipped and a warning is printed.

## How Database Permissions Are Mapped

Database permissions contain Metabase-specific database IDs, which can
differ between servers.

The script therefore maps databases by **database name**.

Example:

``` text
Source:
Analytics DB → ID 5

Target:
Analytics DB → ID 12
```

The permission entry referencing source database `5` is changed to
reference target database `12`.

If a source database cannot be found on the target, permissions
referencing that database are skipped and a warning is displayed.

The script does not create databases.

## How Collection Permissions Are Mapped

Collections are matched using their **full hierarchy/path**, not just
their numeric ID.

Example:

``` text
Source:
Analytics
└── IQAC
    └── Research

Target:
Analytics
└── IQAC
    └── Research
```

The script maps:

``` text
Analytics / IQAC / Research
```

to the corresponding target collection ID.

This is important because collection IDs are normally different between
Metabase instances.

### Personal Collections

Personal collections are excluded automatically.

They are not treated as shared team collections and therefore are not
transferred through the collection permission graph.

## What Happens to Existing Target Permissions?

Existing target permissions are preserved.

The script:

1.  Reads the target permission graph.
2.  Reads the source permission graph.
3.  Maps source groups to target groups.
4.  Maps source database/collection IDs to target IDs.
5.  Merges the mapped source permissions into the target graph.
6.  Leaves unrelated target entries untouched.

This makes the script suitable for synchronizing permissions without
intentionally wiping permissions that already exist on the target.

## Running the Script

Open a terminal in the `clone_permissions` directory:

``` bash
cd clone_permissions
```

Run:

``` bash
python clone_permissions_en.py
```

The script connects to both Metabase instances and prints its progress.

## Recommended Workflow

### Step 1 --- Configure the Source

Set the source Metabase URL and authentication details.

### Step 2 --- Configure the Target

Set the target Metabase URL and authentication details.

### Step 3 --- Enable Dry Run

Use:

``` json
"dry_run": true
```

### Step 4 --- Decide What to Synchronize

For example:

``` json
"sync_database_permissions": true,
"sync_collection_permissions": true
```

### Step 5 --- Run the Script

``` bash
python clone_permissions_en.py
```

Review:

-   Groups matched/created
-   Users matched/created
-   Group memberships
-   Database mappings
-   Collection mappings
-   Permissions that will be skipped

### Step 6 --- Apply the Changes

After verifying the dry-run output:

``` json
"dry_run": false
```

Run the script again:

``` bash
python clone_permissions_en.py
```

## Example Output

A successful run may look like:

``` text
============================================================
  Metabase Permissions Transfer
  Mode: LIVE (changes will be applied)
============================================================

Connecting to source: http://localhost:3000/
  [OK] source connected

Connecting to target: http://10.20.10.128:3000/
  [OK] target connected

--- Groups ---
  [OK] 'Faculty' matched -> target group 4
  [OK] 'Research' matched -> target group 5
  [SKIP] 'All Users' (built-in / excluded)

--- Group membership ---
  [OK] added 'faculty@example.com' to group 4

--- Database permissions ---
  [OK] 'Analytics DB' matched -> target db 12
  8 database-permission entries would be applied, 0 skipped
  [OK] target database permissions updated

--- Collection permissions ---
  [OK] 'Analytics / IQAC' matched -> target collection 18
  5 collection-permission entries would be applied, 0 skipped
  [OK] target collection permissions updated

============================================================
  Done.
============================================================
```

## Common Scenarios

### Clone Permissions After Cloning a Dashboard

A typical workflow is:

``` text
1. Clone database/dashboard
2. Create or verify target collections
3. Run permissions cloner in dry-run mode
4. Verify group/database/collection mappings
5. Run permissions cloner in live mode
6. Verify permissions in Metabase Admin
```

### Source and Target Have Different IDs

This is expected.

For example:

``` text
Source database ID:     7
Target database ID:    14

Source collection ID: 21
Target collection ID: 37

Source group ID:        5
Target group ID:        8
```

The script maps these automatically using names and collection paths.

### Some Databases Are Missing

The script does not create missing databases.

It reports the database as unmapped and skips permission entries
associated with it.

Create/configure the required database on the target first, then run the
permissions cloner again.

### Some Collections Are Missing

The script does not create missing collections.

Create the corresponding collection hierarchy on the target first, then
run the permissions cloner again.

## Security Recommendations

-   Use an administrator account or appropriately privileged API key.
-   Use `dry_run: true` before every first-time synchronization.
-   Keep `include_admin_group: false` unless administrator permissions
    are intentionally being transferred.
-   Avoid storing real passwords in a shared repository.
-   Prefer API keys where supported.
-   Do not commit `config_permissions.json` containing real credentials.
-   Use HTTPS for production Metabase instances.
-   Review newly created users before granting access.

## Important Limitations

-   Databases are matched by **name**.
-   Collections are matched by **full collection path**.
-   Users are matched by **email address**.
-   Missing databases are not created.
-   Missing collections are not created.
-   `All Users` is always excluded.
-   `Administrators` is excluded by default.
-   Personal collections are excluded from collection permission
    mapping.
-   Permission values are copied as provided by the source Metabase
    instance and are not semantically rewritten.
-   Metabase API behavior can vary between Metabase versions.

## Troubleshooting

### Authentication Failed

Check:

``` text
- Metabase URL
- username
- password
- API key
- user privileges
```

### SSL Certificate Error

Try installing:

``` bash
pip install certifi
```

For an internal/self-signed server, you can temporarily use:

``` json
"ssl_verify": false
```

### User Not Found

If users should be created automatically:

``` json
"create_missing_users": true
```

Otherwise, create the user on the target Metabase instance manually.

### Permission Entries Skipped

Check whether the corresponding:

-   Database exists on the target with the same name.
-   Collection exists on the target with the same full path.

### Administrator Permissions Were Not Copied

This is intentional by default.

Set:

``` json
"include_admin_group": true
```

only when administrator access should actually be transferred.

## Final Checklist

Before live execution:

-   [ ] Source Metabase URL is correct
-   [ ] Target Metabase URL is correct
-   [ ] Authentication works on both servers
-   [ ] Required target databases exist
-   [ ] Required target collections exist
-   [ ] `dry_run` is set to `true`
-   [ ] Dry-run output has been reviewed
-   [ ] Administrator group handling has been reviewed
-   [ ] Missing-user behavior has been reviewed

After verification:

-   [ ] Set `dry_run` to `false`
-   [ ] Run the script again
-   [ ] Verify groups
-   [ ] Verify group memberships
-   [ ] Verify database permissions
-   [ ] Verify collection permissions
-   [ ] Test access using a representative target user
