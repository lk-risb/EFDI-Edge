# shellcheck shell=bash
# pip_dep_args <root> <requirements file…>  sets the array PIP_DEP_ARGS for `pip install`:
# the hash-checked <root>/compose/requirements.lock when it exists (exact versions; the install fails if a package changed upstream),
# otherwise the listed requirements files. After editing a requirements file run tools/relock.sh; tools/check-lock.py catches a forgotten one.
pip_dep_args() {
    local root="$1" f; shift
    PIP_DEP_ARGS=()
    if [[ -f "$root/compose/requirements.lock" ]]; then
        PIP_DEP_ARGS=(--require-hashes -r "$root/compose/requirements.lock")
    else
        for f in "$@"; do PIP_DEP_ARGS+=(-r "$f"); done
    fi
}
