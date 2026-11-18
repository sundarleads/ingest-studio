#!/usr/bin/env bash
# Deploy Ingest Studio to the Databricks workspace (spec/06-deploy-security.md).
#
# The script does these steps:
#   1. Reads config/deploy.conf and checks the values.
#   2. Checks the CLI login and the SQL warehouse.
#   3. Makes the app when it is missing, and reads its service principal.
#   4. Makes the catalog, the schemas and the volumes when they are missing.
#   5. Downloads all Python packages and checks their SHA-256 hashes. Puts the app packages in the
#      packages volume. The workspace needs no PyPI access.
#   6. Gives the app service principal only the privileges that it needs. Turns on user authorization
#      and adds the packages volume to the app as a resource.
#   7. Gives the catalog, its schemas and its volumes to ADMIN_GROUP when it is set.
#   8. Copies src/ and the job packages to a build folder and writes app.yaml.
#   9. Uploads the build folder and deploys the app.
#
# Run it from any folder:
#   bash scripts/deploy.sh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=/dev/null
source "$ROOT/config/deploy.conf"
LANDING_VOLUMES="${LANDING_VOLUMES:-}"
APP_ADMINS="${APP_ADMINS:-}"
AI_ENDPOINT="${AI_ENDPOINT:-}"
ADMIN_GROUP="${ADMIN_GROUP:-}"
BRONZE_READERS="${BRONZE_READERS:-}"

# The job packages go with the app code. The app checks their hashes again (ingest_studio/platform/packages.py)
# and puts them in its own workspace folder. Keep these constants the same as in that file.
# The sdp-meta release that the onboarding job and the pipeline install, with its SHA-256 hash from PyPI.
SDP_META_VERSION="0.1.0"
SDP_META_WHEEL="databricks_labs_sdp_meta-${SDP_META_VERSION}-py3-none-any.whl"
SDP_META_SHA256="0a931e08033a795bcd7137333cea9582ffc7d4a26989b35f64b3fc662867780c"
# sdp-meta needs setuptools. Serverless compute does not always have it, so the onboarding job installs this wheel.
# sdp-meta also needs databricks-sdk and PyYAML. All serverless and classic compute has them.
SETUPTOOLS_VERSION="80.9.0"
SETUPTOOLS_WHEEL="setuptools-${SETUPTOOLS_VERSION}-py3-none-any.whl"
SETUPTOOLS_SHA256="062d34222ad13e0cc312a4c02d73f059e86a4acbfbdea8f8f76b28c99f306922"
# Python version of the Databricks Apps runtime. The app packages are for Linux and this version.
APP_PYTHON="3.11"
# PACKAGES_DIR can name a folder with the packages that you downloaded before (no PyPI access on this computer).
# The script checks their hashes too.
PACKAGES_DIR="${PACKAGES_DIR:-}"
# The script keeps the packages of earlier deploys in .build/package-cache and gets only what is missing.
# It uploads only the app packages that the volume does not have yet. FORCE_UPLOAD=1 uploads all of them again.
FORCE_UPLOAD="${FORCE_UPLOAD:-}"

for tool in databricks python3; do
    command -v "$tool" >/dev/null || { echo "Error: $tool is not installed." >&2; exit 1; }
done
python3 -m pip --version >/dev/null 2>&1 || { echo "Error: pip for python3 is not installed." >&2; exit 1; }
if [[ -n "$PACKAGES_DIR" && ! -d "$PACKAGES_DIR" ]]; then
    echo "Error: PACKAGES_DIR is not a folder: $PACKAGES_DIR" >&2; exit 1
fi

json_field() {
    # Print one top-level field from the JSON on stdin. Print nothing when it is missing.
    python3 -c 'import json,sys; d=json.load(sys.stdin); v=d.get(sys.argv[1]); print(v if v is not None else "")' "$1"
}

run_sql() {
    # Run one SQL statement on WAREHOUSE_ID and wait until it ends.
    local body result state id
    body="$(python3 -c 'import json,sys; print(json.dumps({"warehouse_id": sys.argv[1], "statement": sys.argv[2], "wait_timeout": "30s"}))' "$WAREHOUSE_ID" "$1")"
    result="$(databricks api post /api/2.0/sql/statements -p "$PROFILE" --json "$body")"
    for _ in $(seq 1 60); do
        state="$(echo "$result" | python3 -c 'import json,sys; print(json.load(sys.stdin)["status"]["state"])')"
        case "$state" in
            SUCCEEDED) return 0 ;;
            FAILED|CANCELED|CLOSED)
                echo "Error: SQL failed: $1" >&2
                echo "$result" | python3 -c 'import json,sys; print(json.load(sys.stdin)["status"].get("error", {}).get("message", ""))' >&2
                return 1 ;;
        esac
        sleep 5
        id="$(echo "$result" | json_field statement_id)"
        result="$(databricks api get "/api/2.0/sql/statements/$id" -p "$PROFILE")"
    done
    echo "Error: SQL did not finish in time: $1" >&2
    return 1
}

is_identifier() { [[ "$1" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]]; }

# 1. Check the values -------------------------------------------------------
is_identifier "$CATALOG" || { echo "Error: CATALOG must use only letters, numbers and _." >&2; exit 1; }
[[ "$APP_NAME" =~ ^[a-z0-9][a-z0-9-]{1,29}$ ]] || { echo "Error: APP_NAME must use lowercase letters, numbers and -." >&2; exit 1; }
[[ "$WAREHOUSE_ID" =~ ^[a-f0-9]{16}$ ]] || { echo "Error: WAREHOUSE_ID is not a warehouse ID. Run: databricks warehouses list -p $PROFILE" >&2; exit 1; }
for volume in $LANDING_VOLUMES; do
    [[ "$volume" =~ ^[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*$ ]] || {
        echo "Error: LANDING_VOLUMES needs catalog.schema.volume names. Not valid: $volume" >&2; exit 1; }
done
if [[ -n "$APP_ADMINS" && ! "$APP_ADMINS" =~ ^[A-Za-z0-9._%+@-]+(,[A-Za-z0-9._%+@-]+)*$ ]]; then
    echo "Error: APP_ADMINS must be e-mail addresses separated by commas, with no spaces." >&2; exit 1
fi
if [[ -n "$ADMIN_GROUP" && ! "$ADMIN_GROUP" =~ ^[A-Za-z0-9_.@\ -]+$ ]]; then
    echo "Error: ADMIN_GROUP has characters that are not allowed." >&2; exit 1
fi
if [[ -n "$BRONZE_READERS" && ! "$BRONZE_READERS" =~ ^[A-Za-z0-9_.@\ -]+$ ]]; then
    echo "Error: BRONZE_READERS has characters that are not allowed." >&2; exit 1
fi
if [[ -n "$AI_ENDPOINT" && ! "$AI_ENDPOINT" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$ ]]; then
    echo "Error: AI_ENDPOINT is not a valid endpoint name." >&2; exit 1
fi
echo ">> Profile: $PROFILE   App: $APP_NAME   Catalog: $CATALOG"

# 2. Login and warehouse ----------------------------------------------------
USER_NAME="$(databricks current-user me -p "$PROFILE" -o json | json_field userName)"
[[ -n "$USER_NAME" ]] || { echo "Error: cannot read the current user. Run: databricks auth login -p $PROFILE" >&2; exit 1; }
[[ "$USER_NAME" =~ ^[A-Za-z0-9._%+@-]+$ ]] || { echo "Error: unexpected user name: $USER_NAME" >&2; exit 1; }
# The deploying user is an app admin when APP_ADMINS is empty.
APP_ADMINS="${APP_ADMINS:-$USER_NAME}"
databricks warehouses get "$WAREHOUSE_ID" -p "$PROFILE" >/dev/null 2>&1 || { echo "Error: SQL warehouse $WAREHOUSE_ID is not found." >&2; exit 1; }
echo ">> User: $USER_NAME   SQL warehouse: $WAREHOUSE_ID"

# 3. App --------------------------------------------------------------------
APP_DESCRIPTION="Ingest Studio: from landing folder to bronze tables"
if databricks apps get "$APP_NAME" -p "$PROFILE" >/dev/null 2>&1; then
    echo ">> App $APP_NAME exists."
else
    echo ">> Making app $APP_NAME (this can take some minutes) ..."
    databricks apps create "$APP_NAME" --description "$APP_DESCRIPTION" -p "$PROFILE" >/dev/null
fi
APP_JSON="$(databricks apps get "$APP_NAME" -p "$PROFILE" -o json)"
APP_SP="$(echo "$APP_JSON" | json_field service_principal_client_id)"
[[ "$APP_SP" =~ ^[a-f0-9-]{36}$ ]] || { echo "Error: the app has no service principal yet. Run the script again in one minute." >&2; exit 1; }
COMPUTE_STATE="$(echo "$APP_JSON" | python3 -c 'import json,sys; print((json.load(sys.stdin).get("compute_status") or {}).get("state", ""))')"
if [[ "$COMPUTE_STATE" == "STOPPED" ]]; then
    echo ">> Starting the app compute ..."
    databricks apps start "$APP_NAME" -p "$PROFILE" >/dev/null
fi
echo ">> App service principal: $APP_SP"

# 4. Catalog, schemas and volumes ---------------------------------------------
echo ">> Making the catalog, schemas and volumes when they are missing ..."
run_sql "CREATE CATALOG IF NOT EXISTS \`$CATALOG\` COMMENT 'Ingest Studio: app state, specs and bronze tables'"
for schema in app specs bronze landing; do
    run_sql "CREATE SCHEMA IF NOT EXISTS \`$CATALOG\`.\`$schema\`"
done
run_sql "CREATE VOLUME IF NOT EXISTS \`$CATALOG\`.\`app\`.\`state\` COMMENT 'Ingest Studio app state'"
run_sql "CREATE VOLUME IF NOT EXISTS \`$CATALOG\`.\`app\`.\`packages\` COMMENT 'Checked packages that the jobs install. The app can only read it.'"
run_sql "CREATE VOLUME IF NOT EXISTS \`$CATALOG\`.\`landing\`.\`files\` COMMENT 'Sample landing folder'"

# 5. Packages ---------------------------------------------------------------------
# The workspace can have no access to PyPI. This computer gets each package and checks its SHA-256 hash.
# The app installs its packages from the packages volume only. The job packages go with the app code.
PKG_BUILD="$ROOT/.build/packages"
PKG_CACHE="$ROOT/.build/package-cache"
PACKAGES_VOLUME="/Volumes/$CATALOG/app/packages"
rm -rf "$PKG_BUILD"
mkdir -p "$PKG_BUILD/app" "$PKG_BUILD/jobs" "$PKG_CACHE/app" "$PKG_CACHE/jobs"
packages() { python3 "$ROOT/scripts/packages.py" "$@"; }

echo ">> Getting the job packages and checking their SHA-256 hashes ..."
packages get-wheel databricks-labs-sdp-meta "$SDP_META_VERSION" "$SDP_META_WHEEL" "$SDP_META_SHA256" \
    "$PKG_BUILD/jobs/$SDP_META_WHEEL" "$PACKAGES_DIR" "$PKG_CACHE/jobs"
packages get-wheel setuptools "$SETUPTOOLS_VERSION" "$SETUPTOOLS_WHEEL" "$SETUPTOOLS_SHA256" \
    "$PKG_BUILD/jobs/$SETUPTOOLS_WHEEL" "$PACKAGES_DIR" "$PKG_CACHE/jobs"

echo ">> Getting the app packages (Linux, Python $APP_PYTHON) and checking their SHA-256 hashes ..."
pip_download() {
    # Arguments: the target folder, then extra pip options.
    local target="$1"
    shift
    # Ubuntu 22.04 has glibc 2.35, so all manylinux tags from 2.17 to 2.35 are correct.
    # --no-cache-dir: the script has its own checked cache, and the pip cache of another pip version only
    # gives warnings.
    python3 -m pip download --quiet --disable-pip-version-check --no-cache-dir --no-deps --only-binary=:all: \
        --implementation cp --python-version "$APP_PYTHON" --abi "cp${APP_PYTHON/./}" \
        --platform manylinux2014_x86_64 --platform manylinux_2_17_x86_64 --platform manylinux_2_24_x86_64 \
        --platform manylinux_2_26_x86_64 --platform manylinux_2_27_x86_64 --platform manylinux_2_28_x86_64 \
        --platform manylinux_2_31_x86_64 --platform manylinux_2_34_x86_64 --platform manylinux_2_35_x86_64 \
        --require-hashes -r "$ROOT/src/requirements.txt" -d "$target" "$@"
}
if [[ -n "$PACKAGES_DIR" ]]; then
    pip_download "$PKG_BUILD/app" --no-index --find-links "$PACKAGES_DIR"
elif pip_download "$PKG_BUILD/app" --no-index --find-links "$PKG_CACHE/app" 2>/dev/null; then
    echo "   All app packages are in the cache. Nothing to download."
else
    # Get only what is missing: in the cache folder, pip keeps each wheel that has the correct hash and
    # downloads the others. Then take the checked wheels from the cache, with no index.
    pip_download "$PKG_CACHE/app"
    rm -rf "$PKG_BUILD/app" && mkdir -p "$PKG_BUILD/app"
    pip_download "$PKG_BUILD/app" --no-index --find-links "$PKG_CACHE/app"
fi
# Check each app package against src/requirements.txt again, and write the requirements.txt of the app.
# It names the wheels in the packages volume, one path on each line. "--no-index" stops all access to PyPI.
# Databricks Apps reads each volume line as one file path, so the lines cannot have "--hash" options.
# The hashes are checked here. Only catalog admins can change the volume (the app can only read it).
packages app-requirements "$ROOT/src/requirements.txt" "$PKG_BUILD/app" "$PACKAGES_VOLUME/app" \
    "$PKG_BUILD/requirements.txt"

echo ">> Putting the app packages in $PACKAGES_VOLUME/app (only the new ones) ..."
# The folder "app" is missing at the first deploy, and "fs cp" does not make it.
databricks fs mkdir "dbfs:$PACKAGES_VOLUME/app" -p "$PROFILE" >/dev/null
# Skip a wheel that the volume has with the same name and size. FORCE_UPLOAD=1 uploads all wheels again.
LISTING='{}'
if [[ -z "$FORCE_UPLOAD" ]]; then
    LISTING="$(databricks api get "/api/2.0/fs/directories$PACKAGES_VOLUME/app" -p "$PROFILE" 2>/dev/null)" || LISTING='{}'
fi
UPLOADS="$(echo "$LISTING" | packages to-upload "$PKG_BUILD/app")" || UPLOADS="$(cd "$PKG_BUILD/app" && printf '%s\n' *.whl)"
UPLOADED=0
while read -r name; do
    [[ -n "$name" ]] || continue
    databricks fs cp "$PKG_BUILD/app/$name" "dbfs:$PACKAGES_VOLUME/app/$name" --overwrite -p "$PROFILE" >/dev/null </dev/null
    UPLOADED=$((UPLOADED + 1))
done <<< "$UPLOADS"
echo "   Uploaded $UPLOADED app packages."
# After the deploy, the script removes wheels of earlier deploys (refer to step 9).
remove_stale_wheels() {
    local folder="$1" keep="$2" listing name
    listing="$(databricks api get "/api/2.0/fs/directories$folder" -p "$PROFILE" 2>/dev/null)" || return 0
    # Best effort: an old file that stays in the volume does no harm, because the app names exact files with hashes.
    echo "$listing" | packages stale-wheels "$keep" | while read -r name; do
        [[ -n "$name" ]] || continue
        databricks api delete "/api/2.0/fs/files$folder/$name" -p "$PROFILE" >/dev/null </dev/null \
            || echo "Warning: could not remove the old package $folder/$name" >&2
    done || echo "Warning: could not check the old packages in $folder" >&2
}
for wheel in "$PKG_BUILD"/app/*.whl; do basename "$wheel"; done > "$PKG_BUILD/app-wheels.txt"

# 6. Privileges of the app service principal (least privilege) ------------------
echo ">> Giving the app service principal its privileges ..."
SP="\`$APP_SP\`"
# Remove catalog-wide privileges from an earlier version of the app, if they exist.
run_sql "REVOKE USE SCHEMA, READ VOLUME ON CATALOG \`$CATALOG\` FROM $SP"
# CREATE SCHEMA on the app catalog only: Setup can make a new bronze schema, and the app then owns it.
run_sql "GRANT USE CATALOG, CREATE SCHEMA ON CATALOG \`$CATALOG\` TO $SP"
run_sql "GRANT USE SCHEMA, CREATE TABLE ON SCHEMA \`$CATALOG\`.\`app\` TO $SP"
run_sql "GRANT READ VOLUME, WRITE VOLUME ON VOLUME \`$CATALOG\`.\`app\`.\`state\` TO $SP"
# The app can read the checked app packages, but it cannot change them.
run_sql "REVOKE WRITE VOLUME ON VOLUME \`$CATALOG\`.\`app\`.\`packages\` FROM $SP"
run_sql "GRANT READ VOLUME ON VOLUME \`$CATALOG\`.\`app\`.\`packages\` TO $SP"
run_sql "GRANT USE SCHEMA, CREATE TABLE ON SCHEMA \`$CATALOG\`.\`specs\` TO $SP"
run_sql "GRANT USE SCHEMA, CREATE TABLE ON SCHEMA \`$CATALOG\`.\`bronze\` TO $SP"
run_sql "GRANT USE SCHEMA, READ VOLUME ON SCHEMA \`$CATALOG\`.\`landing\` TO $SP"
for volume in $LANDING_VOLUMES; do
    IFS=. read -r v_catalog v_schema v_volume <<< "$volume"
    echo ">> Read access to landing volume $volume ..."
    run_sql "GRANT USE CATALOG ON CATALOG \`$v_catalog\` TO $SP"
    run_sql "GRANT USE SCHEMA ON SCHEMA \`$v_catalog\`.\`$v_schema\` TO $SP"
    run_sql "GRANT READ VOLUME ON VOLUME \`$v_catalog\`.\`$v_schema\`.\`$v_volume\` TO $SP"
done
# The script does not take back grants of earlier deploys. Tell the admin how to do it.
echo ">> Note: this script does not revoke grants of earlier deploys. When you remove a volume from"
echo "   LANDING_VOLUMES, or change BRONZE_READERS, revoke the old grant by hand, for example:"
echo "   REVOKE READ VOLUME ON VOLUME <catalog>.<schema>.<volume> FROM \`$APP_SP\`"
# The app update API with an update mask changes only description, user_api_scopes and resources.
# All other app settings (for example the compute size) stay as they are.
# User authorization: the app checks each user's own READ VOLUME with the user's token (scope "files").
# The app installs its packages from the packages volume when it deploys, so the volume is an app resource.
echo ">> Turning on user authorization (scope: files) and adding the packages volume to the app ..."
APP_UPDATE="$(databricks apps get "$APP_NAME" -p "$PROFILE" -o json \
    | packages app-update "$APP_DESCRIPTION" "$CATALOG.app.packages")" \
    || { echo "Error: cannot read the settings of app $APP_NAME." >&2; exit 1; }
app_update_failed() {
    echo "Error: cannot update the app settings: $1" >&2
    echo "       In the workspace, open Compute > Apps > $APP_NAME > Edit. Add the scope 'files' under" >&2
    echo "       User authorization and the volume $CATALOG.app.packages (Can read) under App resources." >&2
    echo "       Then run this script again." >&2
    exit 1
}
databricks api post "/api/2.0/apps/$APP_NAME/update" -p "$PROFILE" --json "$APP_UPDATE" >/dev/null \
    || app_update_failed "the update API refused the request."
UPDATE_STATE="IN_PROGRESS"
for _ in $(seq 1 60); do
    UPDATE_STATE="$(databricks api get "/api/2.0/apps/$APP_NAME/update" -p "$PROFILE" | packages update-state)" \
        || UPDATE_STATE="UNKNOWN"
    case "$UPDATE_STATE" in
        SUCCEEDED*|NOT_UPDATED*) break ;;
        FAILED*) app_update_failed "${UPDATE_STATE#FAILED }" ;;
    esac
    sleep 5
done
case "$UPDATE_STATE" in
    SUCCEEDED*|NOT_UPDATED*) ;;
    *) app_update_failed "the update did not end in 5 minutes (state: $UPDATE_STATE)." ;;
esac

echo ">> Giving CAN USE on SQL warehouse $WAREHOUSE_ID ..."
databricks warehouses update-permissions "$WAREHOUSE_ID" -p "$PROFILE" --json "{
  \"access_control_list\": [{\"service_principal_name\": \"$APP_SP\", \"permission_level\": \"CAN_USE\"}]
}" >/dev/null

if [[ -n "$AI_ENDPOINT" ]]; then
    ENDPOINT_ID="$(databricks serving-endpoints get "$AI_ENDPOINT" -p "$PROFILE" -o json | json_field id)"
    [[ -n "$ENDPOINT_ID" ]] || { echo "Error: serving endpoint $AI_ENDPOINT is not found." >&2; exit 1; }
    echo ">> Giving CAN QUERY on serving endpoint $AI_ENDPOINT ..."
    databricks serving-endpoints update-permissions "$ENDPOINT_ID" -p "$PROFILE" --json "{
  \"access_control_list\": [{\"service_principal_name\": \"$APP_SP\", \"permission_level\": \"CAN_QUERY\"}]
}" >/dev/null
fi

# Readers of the bronze tables (optional): the bronze schema only, not the app state or the event logs.
if [[ -n "$BRONZE_READERS" ]]; then
    echo ">> Giving $BRONZE_READERS read access to the bronze tables ..."
    run_sql "GRANT USE CATALOG ON CATALOG \`$CATALOG\` TO \`$BRONZE_READERS\`"
    run_sql "GRANT USE SCHEMA, SELECT ON SCHEMA \`$CATALOG\`.\`bronze\` TO \`$BRONZE_READERS\`"
fi

# 7. Owner (after the grants, because the new owner controls the grants) --------
# The owner group has all privileges on the catalog, so it needs no other grant.
if [[ -n "$ADMIN_GROUP" ]]; then
    echo ">> Giving the catalog to $ADMIN_GROUP ..."
    for schema in app specs bronze landing; do
        run_sql "ALTER SCHEMA \`$CATALOG\`.\`$schema\` OWNER TO \`$ADMIN_GROUP\`"
    done
    run_sql "ALTER VOLUME \`$CATALOG\`.\`app\`.\`state\` OWNER TO \`$ADMIN_GROUP\`"
    run_sql "ALTER VOLUME \`$CATALOG\`.\`app\`.\`packages\` OWNER TO \`$ADMIN_GROUP\`"
    run_sql "ALTER VOLUME \`$CATALOG\`.\`landing\`.\`files\` OWNER TO \`$ADMIN_GROUP\`"
    run_sql "ALTER CATALOG \`$CATALOG\` OWNER TO \`$ADMIN_GROUP\`"
fi

# 8. Build folder ---------------------------------------------------------------
# The build folder is outside the project, so the git ignore rules of the project (".build/") cannot make
# "databricks sync" skip files.
BUILD_PARENT="$(mktemp -d "${TMPDIR:-/tmp}/ingest-studio-build.XXXXXX")"
trap 'rm -rf "$BUILD_PARENT"' EXIT
BUILD="$BUILD_PARENT/app"
mkdir -p "$BUILD"
cp -R "$ROOT/src/." "$BUILD/"
find "$BUILD" -name '__pycache__' -type d -prune -exec rm -rf {} +
find "$BUILD" -name '*.pyc' -type f -exec rm -f {} +
rm -f "$BUILD/app.yaml.template"
sed -e "s/__CATALOG__/$CATALOG/" -e "s/__WAREHOUSE_ID__/$WAREHOUSE_ID/" -e "s/__ADMINS__/$APP_ADMINS/" \
    "$ROOT/src/app.yaml.template" > "$BUILD/app.yaml"
rm -f "$BUILD/requirements.in"
# The app installs the checked wheels from the packages volume, not from PyPI.
cp "$PKG_BUILD/requirements.txt" "$BUILD/requirements.txt"
# The job packages go with the app code. The app checks their hashes before it uses them.
mkdir -p "$BUILD/wheels"
cp "$PKG_BUILD/jobs/$SDP_META_WHEEL" "$PKG_BUILD/jobs/$SETUPTOOLS_WHEEL" "$BUILD/wheels/"

# 9. Upload and deploy --------------------------------------------------------------
# The shared admin folder for app code (Bricksight also deploys under /Workspace/Admins), not a user folder.
# Only this script uses the sub-folder of this app, so the delete below cannot remove other work.
WORKSPACE_PATH="/Workspace/Admins/$APP_NAME"
echo ">> Uploading the app code to $WORKSPACE_PATH ..."
# Make /Workspace/Admins when it is missing (for example in a new workspace). Only a workspace admin can make
# a folder at the top of /Workspace.
databricks workspace mkdirs "/Workspace/Admins" -p "$PROFILE" >/dev/null || {
    echo "Error: cannot make the folder /Workspace/Admins. A workspace admin must run this script," >&2
    echo "       or make the folder and give you CAN MANAGE on it." >&2
    exit 1
}
# Remove the app code of the earlier deploy first, so that no old file goes into this deploy.
# The running app keeps its own copy of the code until the new deploy is active.
if STATUS_ERROR="$(databricks workspace get-status "$WORKSPACE_PATH" -p "$PROFILE" 2>&1 >/dev/null)"; then
    databricks workspace delete "$WORKSPACE_PATH" --recursive -p "$PROFILE" >/dev/null \
        || { echo "Error: cannot remove the old app code in $WORKSPACE_PATH." >&2; exit 1; }
elif ! echo "$STATUS_ERROR" | grep -qiE "RESOURCE_DOES_NOT_EXIST|does not exist|doesn't exist"; then
    # Another error (for example a short outage): stop, so that no old file goes into the deploy.
    echo "Error: cannot check the old app code in $WORKSPACE_PATH: $STATUS_ERROR" >&2
    exit 1
fi
databricks sync "$BUILD" "$WORKSPACE_PATH" --full -p "$PROFILE" >/dev/null
echo ">> Deploying the app (this can take some minutes) ..."
databricks apps deploy "$APP_NAME" --source-code-path "$WORKSPACE_PATH" -p "$PROFILE" >/dev/null || {
    echo "Error: the app deploy failed. Open Compute > Apps > $APP_NAME > Logs." >&2
    echo "       If the log shows a package file that is missing or damaged, run: FORCE_UPLOAD=1 ./scripts/deploy.sh" >&2
    exit 1
}
# Only now, after a deploy that worked, remove the app wheels of earlier deploys. The running app does not need them.
# The script keeps old job wheels at the top of the volume: a pipeline of an earlier version can use them until
# the app writes its runner notebook again.
echo ">> Removing old app packages from $PACKAGES_VOLUME/app ..."
remove_stale_wheels "$PACKAGES_VOLUME/app" "$PKG_BUILD/app-wheels.txt"
URL="$(databricks apps get "$APP_NAME" -p "$PROFILE" -o json | json_field url)"
echo
echo ">> Done. Open Ingest Studio: $URL"
