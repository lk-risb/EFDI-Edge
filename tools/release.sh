#!/usr/bin/env bash
# Make a signed release tag and push it. Run on YOUR machine: the signing key stays here (never in CI, never on the git server).
#
#   tools/release.sh [major|minor|patch] [--yes] [--dry-run]
#
# Checks first: clean tree, on main, up to date with the remote, a signing key is configured, the tests pass, tools/check-shared.sh passes when
# it exists. The tests are this repo's own tools/release-test.sh when that is executable, else the default below (pytest); RELEASE_TEST_CMD
# overrides both. Then: next version from the last v* tag (patch by default; v0.1.0 when there is none),
# a signed tag (git tag -s), the tag verified against the allowed-signers line made from your public key, and one push of main plus the tag
# (RELEASE_REMOTE, else git's remote.pushDefault, else origin). Where transformer/ is a submodule, its newest version signed with the same key is taken along: the checks run
# with it, and the link moves only when they pass and you agree. On GitHub it also makes the release page (needs gh, logged in). It prints the allowed_signers line every gateway and edge needs once.
#
# One-time setup (SSH signing):  ssh-keygen -t ed25519 -f ~/.ssh/efdi_release -C you@example
#                                git config --global gpg.format ssh; git config --global user.signingkey ~/.ssh/efdi_release.pub
set -euo pipefail

bump="patch"
yes=0
dry=0
for arg in "$@"; do
    case "$arg" in
        major|minor|patch) bump="$arg" ;;
        --yes) yes=1 ;;
        --dry-run) dry=1 ;;
        *) echo "usage: tools/release.sh [major|minor|patch] [--yes] [--dry-run]" >&2; exit 2 ;;
    esac
done
cd "$(git rev-parse --show-toplevel)"
remote="${RELEASE_REMOTE:-$(git config remote.pushDefault || echo origin)}"

die() { echo "release: $*" >&2; exit 1; }

[ "$(git rev-parse --abbrev-ref HEAD)" = main ] || die "not on main"
[ -z "$(git status --porcelain --untracked-files=no)" ] || die "the working tree has uncommitted changes"
git fetch -q "$remote" main --tags || die "cannot fetch $remote"
[ "$(git rev-parse HEAD)" = "$(git rev-parse "$remote/main")" ] || {
    git merge-base --is-ancestor "$remote/main" HEAD || die "main is behind or has diverged from $remote/main"
    echo "release: main is ahead of $remote/main; it will be pushed together with the tag" >&2
}

key="$(git config user.signingkey || true)"
if [ "$(git config gpg.format || true)" != ssh ] || [ -z "$key" ]; then die "no SSH signing key: git config gpg.format ssh; git config user.signingkey <path to .pub>"; fi
pub="$key"; [ -f "$pub" ] || die "signing key file not found: $pub"
case "$pub" in
  *.pub) ;;
  *) if [ -f "$pub.pub" ]; then pub="$pub.pub"; else die "give user.signingkey as the .pub file"; fi ;;
esac

line="$(git config user.email || echo release@efdi) namespaces=\"git\" $(cut -d' ' -f1,2 "$pub")"
signers="$(mktemp)" pg="" linked=""
printf '%s\n' "$line" > "$signers"
signed() { git -C "$1" -c "gpg.ssh.allowedSignersFile=$signers" verify-tag "$2" >/dev/null 2>&1; }
cleanup() {
    rm -f "$signers"
    [ -z "$pg" ] || docker rm -f "$pg" >/dev/null 2>&1 || true
    [ -z "$linked" ] || { git reset -q -- transformer && git -C transformer checkout -q "$linked"; }      # the link was moved, but no release came of it
}
trap cleanup EXIT

newest=""
if [ "$(git config -f .gitmodules submodule.transformer.path 2>/dev/null || true)" = transformer ]; then
    { git submodule update -q --init transformer && git -C transformer fetch -q --tags origin; } || die "cannot fetch the transformer"
    newest="$(git -C transformer tag --list --sort=-v:refname | grep -xE 'v[0-9]+\.[0-9]+\.[0-9]+' | head -n 1 || true)"
    [ -n "$newest" ] || die "the transformer has no version: release the transformer first"
    signed transformer "$newest" || die "transformer $newest is not signed with your release key"
    git -C transformer merge-base --is-ancestor HEAD "$newest" || die "transformer/ is newer than its last version $newest: release the transformer first"
    if [ "$(git -C transformer rev-parse HEAD)" = "$(git -C transformer rev-parse "$newest^{commit}")" ]; then
        newest=""
    else
        linked="$(git -C transformer rev-parse HEAD)"
        git -C transformer checkout -q "$newest"
        git add transformer
        echo "release: transformer/ -> $newest, if the checks pass with it"
    fi
fi

echo "release: running the checks..."
out="$(mktemp)"
if [ -n "${RELEASE_TEST_CMD:-}" ]; then
    bash -c "$RELEASE_TEST_CMD" >"$out" 2>&1 || { tail -n 25 "$out" >&2; rm -f "$out"; die "tests failed"; }
elif [ -x tools/release-test.sh ]; then
    # A repo's own checks. Any "skipped" refuses the tag here too: they run tools other than pytest, so the word alone is enough.
    tools/release-test.sh >"$out" 2>&1 || { tail -n 25 "$out" >&2; rm -f "$out"; die "tests failed (last lines above)"; }
    if grep -qiw skipped "$out"; then { grep -iw skipped "$out" || true; } | head -n 15 >&2; rm -f "$out"; die "checks were skipped: a skipped test is not a pass (reasons above)"; fi
else
    py=python3; for venv in .venv compose/zenoh-admin/.venv; do [ ! -x "$venv/bin/python" ] || py="$venv/bin/python"; done
    test_dirs=(tests); [ -d transformer/tests ] && test_dirs+=(transformer/tests)      # transformer/: the program shared with partners, with its own tests
    [ ! -f tools/check-shared.sh ] || bash tools/check-shared.sh >&2 || die "a file that several repositories share is not the same in all of them (above)"
    # a test that does not find these is skipped, and that refuses the tag: say it now, not after all the tests
    needs() { grep -rqs --include='*.py' "$1" "${test_dirs[@]}"; }
    ! needs NVG_XSD || [ -f "${NVG_XSD:-}" ] || die "NVG_XSD must name the file nvg.2.0.xsd (now: ${NVG_XSD:-not set})"
    ! needs ANSIBLE_PLAYBOOK || [ -f "${ANSIBLE_PLAYBOOK:-$(command -v ansible-playbook || true)}" ] || die "ANSIBLE_PLAYBOOK must name the program ansible-playbook (now: ${ANSIBLE_PLAYBOOK:-not set})"
    # The opt-in end-to-end tests (real routers in docker) run for a release; a skipped test is not a pass, so any skip refuses the tag (no switch).
    # The admin-database test needs a disposable PostgreSQL: start one in docker for the run (port and credentials are throwaway) and remove it after.
    if [ -f tests/test_admin_db.py ] && command -v docker >/dev/null 2>&1; then
        pg="efdi-release-pg-$$"
        if docker run -d --rm --name "$pg" -e POSTGRES_USER=test -e POSTGRES_PASSWORD=test -e POSTGRES_DB=admin -p 127.0.0.1:15434:5432 postgres:18@sha256:4ef4dbc939d61acea57712655ddb4b4ab27419c913f94cca0cd57cb3ea3c2280 >/dev/null 2>&1; then
            for _ in $(seq 1 30); do docker exec "$pg" pg_isready -U test -d admin >/dev/null 2>&1 && break; sleep 1; done
            export EFDI_TEST_POSTGRES=1 ZENOH_ADMIN_DB_USER=test ZENOH_ADMIN_DB_PASSWORD=test ZENOH_ADMIN_DB_ADDRESS=127.0.0.1:15434
        else pg=""; fi
    fi
    # --color=no: a host that forces colour (PY_COLORS/FORCE_COLOR) put codes before SKIPPED, the grep below found nothing, and with
    # pipefail the script ended right there with no message (seen on the gateway, 2026-11-30). The `|| true` keeps the listing from
    # deciding the exit in any case.
    EFDI_E2E=1 "$py" -m pytest "${test_dirs[@]}" -q -rfEs --color=no -p no:cacheprovider >"$out" 2>&1 || { grep -E '^(FAILED|ERROR) ' "$out" >&2 || tail -n 25 "$out" >&2; die "tests failed (all of it: $out )"; }
    if grep -qE '[0-9]+ skipped' "$out"; then { grep -E 'SKIPPED' "$out" || true; } | head -n 15 >&2; rm -f "$out"; die "tests were skipped: a skipped test is not a pass (reasons above)"; fi
fi
rm -f "$out"
[ ! -x tools/check-shared.sh ] || [ -n "${RELEASE_TEST_CMD:-}" ] || tools/check-shared.sh >/dev/null || die "tools/check-shared.sh found differences"

last="$(git describe --tags --abbrev=0 --match 'v[0-9]*' 2>/dev/null || true)"
if [ -z "$last" ]; then
    next="v0.1.0"
else
    IFS=. read -r major minor patch <<< "${last#v}"
    case "$bump" in major) next="v$((major + 1)).0.0" ;; minor) next="v${major}.$((minor + 1)).0" ;; *) next="v${major}.${minor}.$((patch + 1))" ;; esac
fi
git rev-parse -q --verify "refs/tags/$next" >/dev/null && die "tag $next already exists"

echo "release: $(git rev-parse --short HEAD) -> $next (last: ${last:-none})${newest:+, with transformer $newest}"
[ "$dry" = 1 ] && { echo "release: dry run, nothing tagged or pushed"; exit 0; }
if [ "$yes" != 1 ]; then
    read -r -p "Sign $next and push main and the tag to $remote? [y/N] " answer
    [ "$answer" = y ] || die "cancelled"
fi

if [ -n "$newest" ]; then
    git commit -q -m "Transformer $newest" -- transformer
    linked=""
fi
git tag -s "$next" -m "$next"
signed . "$next" || { git tag -d "$next" >/dev/null; die "the new tag does not verify against your key; tag removed"; }
git push "$remote" main "$next"
echo "release: $next signed and pushed."

# The release page on GitHub. A tag alone is not listed under Releases. Where a workflow makes the page, this stays out of its way.
github="$(git config "remote.$remote.url" | sed -nE 's#^(https://|ssh://git@|git@)github\.com[:/]([^/]+/[^/]+)$#\2#p')"
github="${github%.git}"
if [ -n "$github" ] && [ ! -f .github/workflows/release.yml ]; then
    gh release create "$next" --repo "$github" --verify-tag --title "$next" --notes "$(git log --format='- %s' "${last:+$last..}$next")" ||
        echo "release: no release page was made. The tag is fine. Run: gh release create $next --repo $github --verify-tag --generate-notes" >&2
fi
[ ! -x tools/schema-baseline.py ] || echo "next: run tools/schema-baseline.py and commit tests/fixtures/schema-baseline.json (the schema the next upgrade starts from)."
echo "allowed_signers line (enter it once on a gateway's Edge routers page, Setup, Release signers; the edge routers get it from there):"
echo "$line"
