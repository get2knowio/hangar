## Summary

$summary

Opened by a coding agent with Hangar's fix workflow (`hangar-fix`). Hangar wrote no file in this
repository and opened nothing itself; a maintainer reviews and merges.

## Checks addressed in this PR

| Check | Hangar's evidence | Files | Validation |
|---|---|---|---|
$fixed_rows

## Validation (the project's own tooling)

$validation

$draft_note

## Not in this PR

| Check | Class | Reason | Next action |
|---|---|---|---|
$deferred_rows

## After merge

Local validation is not compliance. Once merged, verify against the merged default branch:

```
hangar-fix verify --pr <this PR's URL> $verify_args
```

Only a `verified_pass` from Hangar's fresh read at the merged revision counts.

<!-- hangar-fix $marker -->
