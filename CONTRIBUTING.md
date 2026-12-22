# Contributing

## Rules

- Commit no secrets: no tokens, certificates or private keys. `compose/.env` and `compose/certs/` are git-ignored.
- Commit no real host names, addresses or namespaces. Use `example.org`, `192.0.2.x`, `xx/org`.
- Put a value that differs between sites in `compose/.env` and `compose/.env.example`, not in code.
- `transformer/` is a git submodule ([transformer](https://github.com/lk-risb/transformer)): change it in that repository. The files in the gateway's `tools/shared-files.txt` must stay identical in the sibling repositories.
- Update the English and Lithuanian docs with the code.

## Checks

Write the test first. Before a pull request:

```bash
PYTHONPATH=transformer:transformer/control:compose/generated:compose/generated/protocols:compose:compose/control python -m pytest -q tests transformer/tests
shellcheck <changed scripts>
```

After a change to a requirements file, run `tools/relock.sh` (needs `uv`) and commit `compose/requirements.lock`.

Open a pull request against `main`. Contributions are under the EUPL-1.2.

## Releases

`tools/release.sh [major|minor|patch]` makes a signed version tag and pushes it. Run it on your own machine, on a clean `main`.
It first runs the whole test suite, with the end-to-end tests (`EFDI_E2E=1`, Docker). A failed or skipped test refuses the tag.
`--dry-run` checks and tags nothing. For the signing key (once), see the top of `tools/release.sh`.
