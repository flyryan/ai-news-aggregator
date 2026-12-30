#!/bin/bash
# What publish_hero.sh and publish_rerun.sh share. Sourced, not run.
#
# Needs FOLDER, the draft or re-run being published, and REPO_DIR. Sets TMP.
#
# The commit is built without touching the working tree, because the public
# site is served from it: something unpushed must not appear there, and a failed
# push leaves nothing to undo.
#
# Exit: 4 refused | 5 signing | 6 git

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

# Writes published.json, the answer to the panel.
# finish <outcome> <reason> [commit]
finish() {
    python3 -I - "$FOLDER" "$TMP" "$@" <<'PY'
import json, os, sys, tempfile
folder, tmp, outcome, reason, *commit = sys.argv[1:]
def read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}
result = {"job": read(f"{folder}/publish.json").get("job"), "outcome": outcome, "reason": reason}
if commit:
    result.update(commit=commit[0], **read(f"{tmp}/new.json"))
handle, name = tempfile.mkstemp(dir=folder, prefix=".published.")
with os.fdopen(handle, "w", encoding="utf-8") as f:
    json.dump(result, f)
os.chmod(name, 0o664)
os.replace(name, f"{folder}/published.json")
PY
}

fail() {
    echo "$2" >&2
    finish failed "$2"
    exit "$1"
}

# Bring the checkout to the verified tip of main. Sets BASE.
sync_to_main() {
    "$HERE/verified_sync.sh" \
        || fail 6 "The site's copy could not be brought up to date with a commit that has a trusted signature."
    BASE="$(git rev-parse HEAD)"
}

# put <file> <path in the repository>, into the index that GIT_INDEX_FILE names
put() {
    local blob
    blob="$(git hash-object -w --no-filters "$1")"
    git update-index --add --cacheinfo "100644,$blob,$2"
}

# publish <tree> <message file> <what is live, for a failed push>
publish() {
    local commit
    # Checked before the push: a tip that the deploy does not trust freezes the site.
    commit="$(git commit-tree -S -p "$BASE" -F "$2" "$1")" \
        || fail 5 "The commit could not be signed on the host. Nothing was published."
    git verify-commit "$commit" \
        || fail 5 "The host's signing key is not one the deploy trusts. Nothing was published."

    if ! git push origin "$commit:refs/heads/main"; then
        # A dropped connection can hide a push that arrived.
        git fetch origin || true
        git merge-base --is-ancestor "$commit" "$(git rev-parse origin/main)" \
            || fail 6 "The push to GitHub failed. The live $3 has not changed."
    fi
    finish published "" "$commit"
    echo "published $ID as $commit"

    # The push also starts the deploy, which does this again and updates the mirror.
    git reset --hard "$commit" || echo "the deploy will update the checkout" >&2
}
