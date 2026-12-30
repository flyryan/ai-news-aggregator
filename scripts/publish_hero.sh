#!/bin/bash
# Publish one hero draft that was reviewed in the admin panel.
#
#   publish_hero.sh 2026-12-30-001
#
# Runs as ubuntu in aatf-publish-hero@<draft>.service, under the lock that
# deploys take. The panel's own user cannot write the checkout and holds no
# signing key, so everything it wrote is checked again here.
#
# Reads from the draft folder:
#   hero.webp     the picture
#   result.json   its prompt and cost (scripts/hero_draft.py)
#   publish.json  the job, and the checksums of the draft and of the live hero
#                 that were on the screen when Publish was pressed
# Writes published.json there: the outcome, always.
#
# The commit changes hero.webp and three fields of summary.json as they are on
# main now, so nothing that was published since the draft was made is lost.
#
# Exit: 0 published | 3 bad draft id | 4 refused | 5 signing | 6 git
set -euo pipefail

ID="${1:-}"
export REPO_DIR="${REPO_DIR:-/home/ubuntu/ai-news-aggregator}"
HEROES_ROOT="${HEROES_ROOT:-/var/lib/aatf-admin/heroes}"
HERE="$(cd "$(dirname "$0")" && pwd)"

if ! [[ "$ID" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9]{3}$ ]]; then
    echo "invalid draft id: expected YYYY-MM-DD-NNN" >&2
    exit 3
fi
DATE="${ID%-*}"
FOLDER="$HEROES_ROOT/$ID"
DAY="web/data/$DATE"
if [ ! -d "$FOLDER" ]; then
    echo "no such draft: $ID" >&2
    exit 3
fi

. "$HERE/publish_common.sh"

cd "$REPO_DIR"
sync_to_main

git cat-file blob "$BASE:$DAY/summary.json" > "$TMP/summary.json" 2>/dev/null \
    || fail 4 "There is no report for this date."
if git cat-file -e "$BASE:$DAY/hero.webp" 2>/dev/null; then
    git cat-file blob "$BASE:$DAY/hero.webp" > "$TMP/live.webp"
fi

# Prints the job and draft number for the commit message, or why not.
if ! NAMED="$(python3 -I - "$FOLDER" "$TMP" "$DATE" "$ID" <<'PY'
import hashlib, json, os, sys, time
draft, tmp, date, draft_id = sys.argv[1:]

def refuse(reason):
    print(reason)
    sys.exit(1)

def read(name):
    # Never through a symlink: aatfadmin can create one here, and this
    # user can read files that it cannot.
    try:
        with os.fdopen(os.open(f"{draft}/{name}", os.O_RDONLY | os.O_NOFOLLOW), "rb") as f:
            return f.read()
    except OSError:
        refuse("The draft is incomplete.")

def sha(data):
    return hashlib.sha256(data).hexdigest()

try:
    asked, made = json.loads(read("publish.json")), json.loads(read("result.json"))
    job, reviewed, compared = int(asked["job"]), asked["draft_sha256"], asked["live_sha256"]
    prompt, usage = made["hero_image_prompt"], made["hero_image_usage"]
    if not isinstance(prompt, str) or not (usage is None or isinstance(usage, dict)):
        raise ValueError
except (KeyError, TypeError, ValueError):
    refuse("The draft is incomplete.")

picture = read("hero.webp")
if sha(picture) != reviewed:
    refuse("The draft is not the one you reviewed.")
if picture[:4] != b"RIFF" or picture[8:12] != b"WEBP":
    refuse("The draft is not a WebP picture.")
try:
    with open(f"{tmp}/live.webp", "rb") as f:
        live = sha(f.read())
except FileNotFoundError:
    live = None
if live == reviewed:
    refuse("The draft is already the live hero.")
if live != compared:
    refuse("The live hero changed after you compared it with this draft.")

with open(f"{tmp}/summary.json", encoding="utf-8") as f:
    summary = json.load(f)
# A new value makes browsers and Cloudflare fetch the new picture.
url = f"/data/{date}/hero.webp?v={int(time.time())}"
summary.update(hero_image_url=url, hero_image_prompt=prompt, hero_image_usage=usage)
with open(f"{tmp}/summary.json", "w", encoding="utf-8") as f:
    json.dump(summary, f, indent=2, ensure_ascii=False)
with open(f"{tmp}/hero.webp", "wb") as f:
    f.write(picture)
with open(f"{tmp}/new.json", "w", encoding="utf-8") as f:
    json.dump({"hero_image_url": url, "sha256": reviewed}, f)
print(f"job {job}, draft {int(draft_id[-3:])}")
PY
)"; then
    fail 4 "${NAMED:-The draft could not be read.}"
fi

export GIT_INDEX_FILE="$TMP/index"
git read-tree "$BASE"
for name in hero.webp summary.json; do
    put "$TMP/$name" "$DAY/$name"
done
TREE="$(git write-tree)"
unset GIT_INDEX_FILE

printf 'Publish hero for %s\n\nPublished from the admin panel (%s).\n' "$DATE" "$NAMED" > "$TMP/message"
publish "$TREE" "$TMP/message" hero
