#!/bin/bash
# Publish one re-run that was reviewed in the admin panel.
#
#   publish_rerun.sh 2026-12-29-001
#
# Runs as ubuntu in aatf-publish-rerun@<re-run>.service, under the lock that
# deploys take. The panel's own user cannot write the checkout and holds no
# signing key, so everything it wrote is checked again: scripts/rerun_report.py
# unpacks the archive anew, after GitHub confirmed which run made it.
#
# Reads from the re-run's folder:
#   report.zip    what the run uploaded
#   edited.webp   its hero, if it was edited in the review
#   publish.json  the job, the run, and which new and which live report were on
#                 the screen when Publish was pressed
# Writes published.json there: the outcome, always.
#
# The commit replaces that date's report on main as it is now. The date list,
# the feeds and the search data are built again from there, so whatever was
# published for other days in the meantime stays.
#
# Exit: 0 published | 3 bad id | 4 refused | 5 signing | 6 git
set -euo pipefail

ID="${1:-}"
export REPO_DIR="${REPO_DIR:-/home/ubuntu/ai-news-aggregator}"
RERUNS_ROOT="${RERUNS_ROOT:-/var/lib/aatf-admin/reruns}"
# The generators need the pipeline's own packages.
PIPELINE_PYTHON="${PIPELINE_PYTHON:-$REPO_DIR/venv/bin/python3}"
HERE="$(cd "$(dirname "$0")" && pwd)"

if ! [[ "$ID" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9]{3}$ ]]; then
    echo "invalid re-run id: expected YYYY-MM-DD-NNN" >&2
    exit 3
fi
DATE="${ID%-*}"
FOLDER="$RERUNS_ROOT/$ID"
DAY="web/data/$DATE"
if [ ! -d "$FOLDER" ]; then
    echo "no such re-run: $ID" >&2
    exit 3
fi
. "$HERE/publish_common.sh"

cd "$REPO_DIR"
sync_to_main

mkdir "$TMP/live"
for name in summary.json hero.webp; do
    if git cat-file -e "$BASE:$DAY/$name" 2>/dev/null; then
        git cat-file blob "$BASE:$DAY/$name" > "$TMP/live/$name"
    fi
done

# Prints JSON: what to name in the commit and which commit the run used, or why not.
answer() {
    python3 -I -c 'import json, sys; print(json.loads(sys.argv[1]).get(sys.argv[2], ""))' "$1" "$2" 2>/dev/null
}
if ! ANSWER="$(python3 -I "$HERE/rerun_report.py" prepare "$FOLDER" "$TMP" "$ID")"; then
    REASON="$(answer "$ANSWER" reason || true)"
    fail 4 "${REASON:-The new report could not be read.}"
fi
NAMED="$(answer "$ANSWER" named)"
HEAD_SHA="$(answer "$ANSWER" head_sha)"

# The feeds and the search data go by the date in New York, as in the pipeline.
export TZ=America/New_York PYTHONDONTWRITEBYTECODE=1
for part in index feeds search; do
    "$PIPELINE_PYTHON" "$HERE/rebuild_site_data.py" "$part" "$REPO_DIR" "$TMP" "$DATE" \
        || fail 4 "The date list, the feeds and the search data could not be built. Nothing was published."
done
if [ -f "$TMP/report/model_releases.yaml" ]; then
    git cat-file blob "$HEAD_SHA:config/model_releases.yaml" > "$TMP/base_releases.yaml" \
        && "$PIPELINE_PYTHON" "$HERE/rebuild_site_data.py" releases \
            "$REPO_DIR" "$TMP" "$DATE" "$TMP/base_releases.yaml" \
        || fail 4 "The model releases that the re-run found could not be added. Nothing was published."
fi

export GIT_INDEX_FILE="$TMP/index"
git read-tree "$BASE"
# A file that the new report does not have must not stay from the old one.
while read -r name; do
    git update-index --force-remove "$DAY/$name"
done < <(python3 -I "$HERE/rerun_report.py" names)
while read -r name; do
    [ ! -f "$TMP/report/$name" ] || put "$TMP/report/$name" "$DAY/$name"
done < <(python3 -I "$HERE/rerun_report.py" names)
for name in index.json search-corpus.json; do
    put "$TMP/web/data/$name" "web/data/$name"
done
for feed in "$TMP"/web/data/feeds/*.xml; do
    [ ! -f "$feed" ] || put "$feed" "web/data/feeds/$(basename "$feed")"
done
if [ -f "$TMP/config/model_releases.yaml" ]; then
    put "$TMP/config/model_releases.yaml" config/model_releases.yaml
fi
TREE="$(git write-tree)"
unset GIT_INDEX_FILE

# The subject is the pipeline's, because this is its report for the date.
printf 'data: Auto-update %s\n\nPublished from the admin panel (%s).\n' "$DATE" "$NAMED" > "$TMP/message"
publish "$TREE" "$TMP/message" report
