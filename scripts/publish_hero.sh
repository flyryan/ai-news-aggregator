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
# The commit is built without touching the working tree, because the public
# site is served from it: an unpushed hero must not appear there, and a failed
# push leaves nothing to undo. It changes hero.webp and three fields of
# summary.json as they are on main now, so nothing that was published since the
# draft was made is lost.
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
DRAFT="$HEROES_ROOT/$ID"
DAY="web/data/$DATE"
if [ ! -d "$DRAFT" ]; then
    echo "no such draft: $ID" >&2
    exit 3
fi

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

# finish <outcome> <reason> [commit]
finish() {
    python3 -I - "$DRAFT" "$TMP" "$@" <<'PY'
import json, os, sys, tempfile
draft, tmp, outcome, reason, *commit = sys.argv[1:]
def read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}
result = {"job": read(f"{draft}/publish.json").get("job"), "outcome": outcome, "reason": reason}
if commit:
    result.update(commit=commit[0], **read(f"{tmp}/new.json"))
handle, name = tempfile.mkstemp(dir=draft, prefix=".published.")
with os.fdopen(handle, "w", encoding="utf-8") as f:
    json.dump(result, f)
os.chmod(name, 0o664)
os.replace(name, f"{draft}/published.json")
PY
}

fail() {
    echo "$2" >&2
    finish failed "$2"
    exit "$1"
}

cd "$REPO_DIR"
"$HERE/verified_sync.sh" \
    || fail 6 "The site's copy could not be brought up to date with a commit that has a trusted signature."
BASE="$(git rev-parse HEAD)"

git cat-file blob "$BASE:$DAY/summary.json" > "$TMP/summary.json" 2>/dev/null \
    || fail 4 "There is no report for this date."
if git cat-file -e "$BASE:$DAY/hero.webp" 2>/dev/null; then
    git cat-file blob "$BASE:$DAY/hero.webp" > "$TMP/live.webp"
fi

# Prints the job and draft number for the commit message, or why not.
if ! NAMED="$(python3 -I - "$DRAFT" "$TMP" "$DATE" "$ID" <<'PY'
import hashlib, json, os, sys, time
draft, tmp, date, draft_id = sys.argv[1:]

def refuse(reason):
    print(reason)
    sys.exit(1)

def read(name):
    # Never through a symlink: the panel's user can create one here, and this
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
    BLOB="$(git hash-object -w --no-filters "$TMP/$name")"
    git update-index --add --cacheinfo "100644,$BLOB,$DAY/$name"
done
TREE="$(git write-tree)"
unset GIT_INDEX_FILE

printf 'Publish hero for %s\n\nPublished from the admin panel (%s).\n' "$DATE" "$NAMED" > "$TMP/message"
# Checked before the push: a tip that the deploy does not trust freezes the site.
COMMIT="$(git commit-tree -S -p "$BASE" -F "$TMP/message" "$TREE")" \
    || fail 5 "The commit could not be signed on the host. Nothing was published."
git verify-commit "$COMMIT" \
    || fail 5 "The host's signing key is not one the deploy trusts. Nothing was published."

if ! git push origin "$COMMIT:refs/heads/main"; then
    # A dropped connection can hide a push that arrived.
    git fetch origin || true
    git merge-base --is-ancestor "$COMMIT" "$(git rev-parse origin/main)" \
        || fail 6 "The push to GitHub failed. The live hero has not changed."
fi
finish published "" "$COMMIT"
echo "published $ID as $COMMIT"

# The push also starts the deploy, which does this again and updates the mirror.
git reset --hard "$COMMIT" || echo "the deploy will update the checkout" >&2
