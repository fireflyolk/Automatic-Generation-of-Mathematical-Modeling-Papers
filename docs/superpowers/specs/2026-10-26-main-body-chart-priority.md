# Main body chart priority and wide-table policy

## User-approved behavior

- Prefer evidence-backed distribution, trend, and comparison figures in the manuscript body.
- Do not place result tables wider than six columns in the manuscript body.
- Keep complete result CSVs in the run artifacts; do not append large raw tables to the paper.
- Never fabricate data or create a chart when the available validated values do not support it.
- Keep compact, relevant tables available when they improve the explanation.

## Current behavior and cause

The calculation stage already requests publication figures for quantitative tables and the paper stage requires validated calculation figures. However, the paper contract does not limit table width, and the DOCX writer accepts up to 128 columns while preserving the template's grid. As a result, a wide numeric result table can still be inserted into a narrow portrait page, wrapping numeric values into unreadable fragments even when a chart exists.

## Design

1. Classify paper-eligible result tables from their validated CSV headers before drafting. Tables with more than six columns are ineligible for the Word manuscript, while their evidence and full CSV remain available as project run artifacts.
2. Tell the paper agent which tables are ineligible and give it only eligible table anchors for the built-in template. Validate eligibility again when normalizing the response so stale or non-compliant responses cannot place a wide table in the paper.
3. Record the omission in paper audit/review metadata, never in manuscript prose.
4. Require a standalone figure for wide result tables when the declared output has enough rows and the table has quantitative columns; keep the figure tied to the actual calculation output. Existing validated calculation figures remain mandatory in the results section.
5. Align the bounded calculation output count across the workflow and Windows Sandbox so the planned input plots, result CSVs, and derived result plots can run together. Keep the existing aggregate output-size limit.
6. Preserve compact tables and reject any over-width table at the DOCX writer boundary, including cached or direct writer inputs.

## Safety and compatibility

- The full source CSV is never deleted or modified by paper drafting.
- The rule affects Word presentation only; evidence IDs, computation artifacts, and run integrity checks stay intact.
- Cached paper batches must be revalidated against the current width policy before Word writing.
- No change may relax evidence validation or claim mathematical correctness.

## Acceptance criteria

1. A numeric result table with more than six columns cannot appear in a generated DOCX, including when a cached/provider response requests it.
2. The paper drafting contract identifies the omitted table and its reason without adding workflow text to manuscript prose.
3. The corresponding CSV remains present in the run artifacts.
4. A chartable wide quantitative table requires at least one separately declared chart, and that chart is retained as validated figure evidence and inserted in the paper.
5. The calculation plan and Windows Sandbox accept the same bounded maximum of 36 expected output files while the 256 MiB aggregate cap remains active.
6. Tables of six or fewer columns remain eligible; the DOCX writer rejects tables above six columns.
7. Focused tests cover width boundaries, cached/provider response filtering, chart requirements, and preservation of compact tables.
