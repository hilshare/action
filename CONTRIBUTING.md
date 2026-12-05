# Contribute to HILShare

Pull requests are welcome on `hilshare/action`, `hilshare/template-rust`, `hilshare/template-cpp`
and `hilshare/examples`. For anything big, open an issue first so we can talk it over.

## Before you open a pull request

- In `hilshare/action`, run `python3 -m unittest discover -s test`.
- In a template or in `hilshare/examples`, build the TAB. A pull request from a fork gets its
  build right away, and its board run happens after the merge.
- Please don't change an input name, an output name or an exit code of the action in a `v1`
  release. Other people's workflows depend on them.
