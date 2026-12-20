# Implementation plan: main body chart priority

## Scope

Implement the approved policy in the workflow and DOCX writer. Keep work inside the F: worktree and F: test temp directories. Preserve the existing dirty checkout and all run artifacts.

## Steps

1. **Add failing tests first.** Cover the six-column boundary, exclusion of wider tables from built-in and custom paper selection, omission of wide table entries from cached/provider responses, preservation of compact tables, mandatory chart output for chartable wide tables, and page-fit behavior for included tables.
2. **Apply the workflow policy.** Build a per-run eligibility map from validated table CSV headers; expose only eligible table anchors; filter any attempted wide-table insertion deterministically; keep figures and all evidence checks strict; record excluded table IDs in review metadata.
3. **Strengthen chart coverage.** Require a named standalone calculation figure for wide quantitative table outputs when the row count allows a meaningful chart, without merging incompatible units or adding invented values.
4. **Protect Word output.** Keep compact tables eligible and reject any table wider than six columns at the DOCX writer boundary; preserve the selected template and its table styling.
5. **Document and verify.** Update the release/acceptance note and run only the focused workflow, paper, and DOCX tests requested for this bug fix. Report source/test evidence separately from Word rendering and desktop EXE deployment.

## Risks and checks

- Some custom templates may not provide a table anchor for every eligible evidence table; retain current mapping errors for genuinely invalid anchors.
- Do not claim rendered-page acceptance unless the Word rendering gate actually runs.
- Do not replace the live C: desktop installation while it is running. A later package update requires the user to close the app first.
- The current task is a source fix. Do not overwrite or delete the existing C: installation, the desktop shortcut, user projects, or generated run artifacts.
