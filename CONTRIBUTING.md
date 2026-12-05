# Contribute to HILShare

A pull request is welcome on `hilshare/action`, `hilshare/template-rust`, `hilshare/template-cpp`
and `hilshare/examples`. Open an issue first for a large change.

## Before you open a pull request

- In `hilshare/action`, run `python3 -m unittest discover -s test`.
- In a template or in `hilshare/examples`, build the TAB. A pull request from a fork gets its
  build, and its board run comes after the merge.
- Do not change an input name, an output name or an exit code of the action in a `v1` release.
