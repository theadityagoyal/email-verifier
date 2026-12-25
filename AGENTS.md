# Branch workflow

- Do all work on `development` first, including fixes and documentation.
- Run the relevant tests on `development` and resolve failures before pushing.
- Update `master` only by merging tested `development`. Never commit directly to `master`.
- After syncing, verify that the remote branches match and return to `development`.
