#!/usr/bin/env bash
# Version selection for update.sh: where the checkout moves (the tip of its upstream branch, a release tag, or the version it was on
# before the last update) and how. Plain functions, no side effects until release_apply, so tests can drive them in a scratch repository.
#
#   release_describe                       the version of this checkout: a tag name, or tag-N-gHASH after it, or the short hash
#   release_branch                         prints the branch it follows; a checkout at a tag is put on the main branch first
#   release_target <upstream> <tag> <rollback> <previous-file> [allowed-signers]
#                                          prints the commit to move to; returns 1 with a reason on stderr
#   release_before <previous file> <finished file>   prints the version to go back to when this one does not run, or nothing
#   release_dead <pid folder> <names>      after a start: prints the programs of this list (with commas) that do not live, within a minute
#   release_apply <commit>                 fast-forwards, or moves back to an older commit (refused if this checkout holds commits that
#                                          exist on no remote); returns 1 with a reason on stderr. The program in transformer/ moves too; when it
#                                          cannot be fetched, the checkout goes back to where it was
#   release_modules                        puts the linked version of transformer/ in place (a fresh clone, or after a git pull by hand)
#   release_remember <old-commit> <file>   records where we came from, for --rollback
#
# Tags are checked with `git verify-tag` against a signers file (SSH signatures: git config gpg.format ssh, allowed signers file). Without a
# signers file a tag is REFUSED, with no way around it (a check that can be switched off is the same as no check). Moving to the branch tip is not a tag.

# Git writes tags and links without waiting for the disk: after a power cut they had 0 bytes, and no fetch worked again. Ansible gives settings this way too.
_n="${GIT_CONFIG_COUNT:-0}"
export "GIT_CONFIG_KEY_$_n=core.fsync" "GIT_CONFIG_VALUE_$_n=all" "GIT_CONFIG_COUNT=$((_n + 1))"

release_describe() {
    git describe --tags --always 2>/dev/null || git rev-parse --short HEAD
}

# The branch this checkout follows. One that was installed at a tag is on none: it gets the main branch, at the same commit.
release_branch() {
    local main own
    git symbolic-ref --quiet --short HEAD && return 0
    main="$(git symbolic-ref --quiet --short refs/remotes/origin/HEAD || echo origin/main)"
    own="${main#origin/}"
    if ! git merge-base --is-ancestor HEAD "$main" 2>/dev/null || [ -n "$(git rev-list "$own" --not --remotes 2>/dev/null)" ]; then
        echo "this checkout is on no branch, and it or its branch $own has commits that exist on no remote" >&2
        return 1
    fi
    git checkout -q -B "$own" && git branch -q -u "$main" && echo "$own"
}

release_target() {
    local upstream="$1" tag="$2" rollback="$3" previous_file="$4" signers="${5:-}" commit
    if [ "$rollback" = 1 ]; then
        commit="$(cat "$previous_file" 2>/dev/null || true)"
        if [ -z "$commit" ] || ! git cat-file -e "${commit}^{commit}" 2>/dev/null; then
            echo "no earlier version is recorded (or it is no longer in this checkout)" >&2
            return 1
        fi
        printf '%s\n' "$commit"
    elif [ -n "$tag" ]; then
        commit="$(git rev-parse -q --verify "refs/tags/${tag}^{commit}")" || { echo "no tag '$tag' (git fetch --tags first)" >&2; return 1; }
        if [ -n "$signers" ]; then
            git -c "gpg.ssh.allowedSignersFile=$signers" verify-tag "$tag" >/dev/null 2>&1 \
                || { echo "tag '$tag' is not signed by an allowed signer ($signers)" >&2; return 1; }
            # The signature covers the name inside the tag, not the name the server lists it under: an old signed version could be offered as a new one.
            [ "$(git cat-file tag "$tag" | sed -n '1,/^$/s/^tag //p')" = "$tag" ] \
                || { echo "tag '$tag' was signed under another name" >&2; return 1; }
        else
            echo "no signers file, so tag '$tag' cannot be verified: put the allowed signers file at \${POD_STATE_DIR}/allowed_signers (or set EFDI_ALLOWED_SIGNERS)" >&2
            return 1
        fi
        printf '%s\n' "$commit"
    else
        git rev-parse "$upstream^{commit}"
    fi
}

# The program shared with other repositories is a git submodule, transformer/. Git moves the link, not the files: this puts the linked version there.
release_modules() {
    local dir=transformer
    [ -f .gitmodules ] || return 0
    if [ -d "$dir" ] && [ ! -e "$dir/.git" ]; then      # what is left of the plain folder older versions had: caches go, anything else is kept aside
        find "$dir" -type d \( -name '__pycache__' -o -name '.*_cache' -o -path "$dir/generated" \) -prune -exec rm -r {} +
        find "$dir" -depth -type d -empty -delete
        [ ! -d "$dir" ] || mv "$dir" "$dir.old-$(date +%s)"
        mkdir "$dir"
    fi
    if ! { git submodule --quiet sync && git submodule --quiet update --init --force; }; then
        echo "transformer/ could not be fetched from $(git config -f .gitmodules submodule.transformer.url). Services started before keep running." >&2
        echo "Run scripts/update.sh again when that address answers, or scripts/update.sh --rollback now." >&2
        return 1
    fi
}

release_apply() {
    local target="$1" old
    old="$(git rev-parse HEAD)"
    if ! git merge-base --is-ancestor HEAD "$target"; then
        if ! git merge-base --is-ancestor "$target" HEAD; then
            echo "the target is not on the same line of history as this checkout" >&2
            return 1
        elif [ -z "$(git branch -r --contains HEAD 2>/dev/null)" ]; then
            echo "this checkout has commits that exist on no remote; not moving back (they would be lost)" >&2
            return 1
        fi
        # A version with the plain folder cannot be written over a submodule in use.
        [ ! -f .gitmodules ] || git cat-file -e "$target:.gitmodules" 2>/dev/null || git submodule --quiet deinit --force --all
        git reset --hard -q "$target" || return 1
    else
        git merge --ff-only "$target" >/dev/null || return 1
    fi
    release_modules && { sync; return 0; }      # git does not wait for the disk: a power cut now would leave empty files
    [ "$old" = "$(git rev-parse HEAD)" ] || { git reset --hard -q "$old" && release_modules; }
    return 1
}

release_remember() {
    printf '%s\n' "$1" >"$2"
}

# The version to go back to when this one does not run: the one that ran before it, else the last that finished an update here. Nothing for a
# version that finished here once: it met a passing fault, such as a busy Docker.
release_before() {
    local now good
    now="$(git rev-parse HEAD)"
    [ "$(cat "$2" 2>/dev/null)" != "$now" ] || return 0
    good="$(cat "$1" "$2" 2>/dev/null | grep -vm1 "^$now$" || true)"      # one of the files can be missing
    ! git cat-file -e "$good^{commit}" 2>/dev/null || echo "$good"
}

# A program lives when it is the same process at two looks in a row: the supervisor starts one that died again, and it can die again.
release_dead() {
    local name pid all dead="" before=""
    for _ in {1..12}; do
        sleep "${EFDI_LOOK_S:-5}"
        all="" dead=""
        for name in ${2//,/ }; do
            [ -f "$1/$name.pid" ] || continue       # the new version does not have it
            pid="$(cat "$1/$name.pid")"
            all="$all $name:$pid"
            { kill -0 "$pid" 2>/dev/null && [[ " $before " == *" $name:$pid "* ]]; } || dead="${dead:+$dead }$name"
        done
        [ -n "$dead" ] || return 0
        before="$all"
    done
    echo "$dead"
}

# Append-only record of an update run (one row when it starts, one when it ends), next to previous-version: what moved from what to what, and how it ended.
# No secret is ever written. Usage: release_ledger <file> <state> <from> <to> <mode> [rc]
release_ledger() {
    printf '{"at":"%s","state":"%s","from":"%s","to":"%s","mode":"%s","rc":%s}\n' \
        "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$2" "$3" "$4" "$5" "${6:-null}" >>"$1" 2>/dev/null || true
}
