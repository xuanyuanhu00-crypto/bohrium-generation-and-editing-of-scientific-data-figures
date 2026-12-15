---
name: generation-and-editing-of-scientific-data-figures
description: Generate or edit scientific data figures from source values and retain verifiable row-to-mark mappings, editable SVG and plotting source, and publication-ready exports. Use for data-backed plots, journal styling, source-preserving figure revisions, and audits of values, series, labels, units, and error bars.
---

# Generation and Editing of Scientific Data Figures

Use the concrete work order as the figure specification and the actual materials as the scientific authority. In Harbor read `/input/case.json`, `task.md` and the referenced files. Preserve the original `case_id`, exact `output_contract` field names and types, and required artifact paths. Work under `/app/work` and write case deliverables, including `result.json`, under `/app/output`.

## Establish the source of every plotted value

- Inventory the inputs and requested panels or edits. Locate each source field, sheet or table, row key, unit, condition, and version. Verify the header and representative rows in the original input. Read spreadsheet cells with coordinates and check the supplied sheet. For PDF tables use the specific page and row, pair extracted text with the rendered page, and save a transcription only when it can be checked against the original. Say which values were transcribed and retain their locators. When a screen-only plot is all that was provided, carry forward its confirmed labels and report any values that cannot be recovered precisely. Use actual primary-source observations for any scientific relationship or entity label accompanying the numeric plot.
- Make the plotting grain explicit before styling: identify sample versus summary, replicate versus time point, included rows, series, ordering, and missing values. Record source value, any requested unit conversion, and plotted value. Preserve the source's named uncertainty convention and match error-bar columns or interval bounds to that convention. Add significance or sample size only from supplied evidence. Check ambiguous units, normalization, axis transforms and duplicated keys against the work order. Report unresolved fields and omit unsupported marks. Keep gaps when a measurement is missing.
- Define one ordered series map for data and legend. Binary comparisons and category orders often need explicit ordering. Preserve case-specific entity names, including case, punctuation and Greek letters. Use shape or line style with color when the series need a second visual cue.

## Generate or edit the figure

For table-backed line, scatter, grouped bar or heatmap panels, read [the plotting workbench](references/workbench.md) and run `scripts/chart.py` with a case-specific JSON spec. Its audit maps each plotted observation to a source hash, sheet or row, columns, original values, rendered coordinates and stable SVG IDs. Review excluded and missing rows. Compare sample marks and extrema against the original, and inspect any axis clipping. Use direct Matplotlib or the source application's editable format for specialized plot types. Preserve equivalent traceability and editable text, and include the plotting source or configuration where the output contract allows it.

For a styling revision, start from the provided editable source. For a supplied SVG and a color-only request, list the affected mark IDs and their matching legend entry in the [color edit recipe](references/workbench.md#edit-colors-in-an-existing-svg). The helper changes explicit fill and stroke colors while preserving their coordinates, labels and source mappings. For a script-backed figure, edit the configuration and compare mappings. For other changes, use the source editor and `scripts/figure_io.py diff ORIGINAL UPDATED --audit audit.json`. Render both versions on the same canvas before delivery.

## Validate and deliver

- Reopen the final editable SVG and actual rendered PNG and PDF. Use the case's requested physical dimensions and DPI. Inspect data marks against axes, interval endpoints, labels, legend order, panel spacing, small-size readability and font glyphs. Check PDF page size and actual font embedding. Record the observed color profile or color metadata when required, and report verification gaps. Use the target file names and publish the format requested by the work order in addition to inspection previews, where applicable.
- Write `result.json` using the actual case contract. Reference the editable source, export files, the mapping and change record, source versions, real export checks, and uncertainties. Distinguish missing materials, ambiguity about scientific meaning, and an execution failure. Save a supported partial early if needed, then improve it while budget remains. Confirm the files named in the result exist, open, and reflect the latest planned edit. Record checks that were performed and preserve the inputs needed for independent reruns.

## Prove the scope of a local edit

When the work order supplies original artwork, preserve it and identify the requested elements before editing. Use [the rendered edit check](references/workbench.md#rendered-edit-check) on a self-contained SVG for a label change or an independently edited copy. Inspect the actual previews and check the scientific content. Preserve the work order's filenames and original result fields. Record any limits of a reconstruction or unavailable export.
