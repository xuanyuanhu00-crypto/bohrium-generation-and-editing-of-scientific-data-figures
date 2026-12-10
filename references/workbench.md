# Chart workbench

## Runtime

The chart helper is version 1.2.0. It uses Python 3.10+ and Matplotlib 3.7+ (tested locally with 3.10.8). CSV and TSV loading use the standard library. XLSX also requires openpyxl 3.1+ (tested with 3.1.5). Use scientific Python provided by the task, or install with `python3 -m pip install matplotlib openpyxl` in an environment where you can install packages. Use the figure helper with `inkscape` 1.x, `rsvg-convert` 2.x, or CairoSVG 2.7+ for PDF/PNG exports of externally edited SVGs. Poppler (`pdfinfo`, `pdffonts`, `pdftotext` and `pdftoppm`) can check and render the resulting PDFs. The plot helper chooses a local font with all required static glyphs, and keeps text live in SVG and embedded in PDF. Install or select a suitable available font, such as Noto Sans CJK SC for simplified Chinese, if the fallback search cannot cover the labels. Observe license and font-embedding requirements specified by the case.

```sh
python3 /skills/weekly-skill/scripts/chart.py /app/work/plot.json --out /app/output --stem figure
python3 /skills/weekly-skill/scripts/chart.py /app/work/plot-v2.json --out /app/output --stem figure-v2
python3 /skills/weekly-skill/scripts/chart.py compare /app/output/figure.mapping.json /app/output/figure-v2.mapping.json --style-only
python3 /skills/weekly-skill/scripts/chart.py verify /app/work/plot-v2.json /app/output/figure-v2.mapping.json
```

The first two calls each produce SVG, PDF, PNG and a mapping JSON using the chosen stem. Paths to source files in the spec are relative to the spec path unless absolute. `--stem` is a filename prefix. Retain the spec with the chart when the work order asks for reproducibility. If supplying the source separately within the output contract, preserve its resolution via a relative path or exact original input path. Map these names to the case's concrete `output_contract` in `result.json`.

## Spec fields

At the top level set `width_mm`, `height_mm`, `dpi`, optional `font`, `font_size`, `background` or `transparent`, `title`, `columns`, and a nonempty `panels` list. `font` is a local path or installed family. A missing requested font is reported instead of silently substituted. Choose figure size for the target's final use, then check the output at that size. The default canvas is 160 × 100 mm at 300 DPI, with black text on white and 10-point body text.

Each panel has `id`, `type` (`line`, `scatter`, `bar`, `heatmap`), `source`, `x` and `y` field names, and suitable `xlabel`, `ylabel`, `title` or `display_label`. The `source` holds `path`, optional one-based `header_row`, `delimiter`, `encoding` or for XLSX a `sheet` name. Column names match actual headers. `key` optionally names the stable source key column. `where` filters by exact value or list of values and matching rows remain in the audit. `x_type` defaults to numeric for line/scatter and categorical for bar and heatmap. `categories` gives an explicit complete order for observed `x` categories. `group` is a column name, and `series` optionally supplies an ordered list with each `key`, `label`, `color`, `marker`, and `linestyle`. Series colors and markers directly drive the legend. Set `legend` to false only when the work order supplies equivalent direct labels or requires its omission. `xscale`/`yscale` accept `linear` and `log` for numeric axes. `xlim`/`ylim` constrain numeric limits. `y_scale_factor` and `y_offset` represent one openly recorded requested affine unit transform. Adjust the y label accordingly. Bars use a zero baseline unless explicitly specified. Pairs outside supplied numeric limits are flagged. Line series are sorted by numeric x or the selected category order and break across explicitly missing y values. Missing tokens can be specified as `missing` (defaults to empty text, `NA`, `N/A`, `NaN`). Empty filtered panels, unknown headers and ambiguous duplicate keys surface an error. Fix the spec or report what is missing before rerunning.

For symmetric error spans set `error` to `{"span":"sd","label":"SD"}`. For explicit endpoints set `error` to `{"lower":"ci_low","upper":"ci_high","label":"95% CI"}`. The `label` explains the interval in the rendered figure and audit. Supply y values, intervals and units from the case. Use the spec's `caption` for case-supplied n, significance notes, normalization or source clarifications when their placement is permitted. For heatmaps, `x` and `y` describe category fields and `value` gives the actual matrix values. Set `colorbar_label`, optional `map`, `vmin`, `vmax`, `annotate` and `value_format`. A heatmap uses the same normalization for cells and the colorbar. An omitted cell stays blank. Choose a different figure program for boxplots, custom glyphs, faceted tables with incompatible constraints, or data larger than practical for individually editable points.

Each `mapping.json` records original source fingerprints, selected rows, field names and raw values, measurement and category encodings, error intervals, source and SVG IDs, resolved font, and export metadata. `key` can be a list of column names when an observation needs a compound identifier. Use stable source keys when comparing revisions. The `compare` subcommand reports each added, removed or modified mark, alongside separate source and panel mapping changes. Check visual layout and text separately. Use `figure_io.py diff` to inspect IDs in an edited SVG, and `figure_io.py export` to render its previews. A SHA-256 match establishes file identity, while the exact sheet, header and row establish the field meaning.

`axis_visibility` measures data coordinates against actual axis limits. `fully_visible` means the data center and supplied range are within the viewport, `range_truncated` means an interval endpoint or bar baseline exceeds the viewport, and `center_hidden` means the data center is outside it. Missing observations are `not_applicable`. With clipping, rendered previews and editable objects remain available, the figure carries an on-figure notice, and the wrapper returns `status: partial`. Examine mark strokes, labels and layout separately in the final preview.

The strict `compare --style-only` check fails with exit code 1 for data, scientific encoding, legend-binding, or axis visibility differences. It reports style changes (series colors, markers and line styles) separately. Re-render older mappings with this version before making a strict visibility claim. Exit code 2 describes an invalid input or failed operation. Review titles, captions, and physical rendering alongside the report.

`verify SPEC MAPPING` checks the spec and source fingerprints, rederives the selected rows and legend from the actual source tables, checks all three sibling files against the recorded SHA-256 values, and checks that clipping agrees with the reported render status. It also works after relocating an unchanged source and its matching spec together. Exit code 1 means a mismatch and the JSON identifies its type and affected panel, row or artifact. Exit code 0 confirms the files belong to the recorded revision. Check `render_status` separately for whether the figure has only partial axis visibility. Use the same spec and current sources that were used for rendering. Continue to check scientific interpretation, glyphs and rendered placement externally, especially for native SVG edits made outside the chart helper.

## Minimal synthetic example

This invented instrument example illustrates the interface. Write both files into the same directory. It is an example and contains no official test inputs.

`table.csv`

```csv
run,hour,channel,reading,sd
a0,0,A,1.30,0.10
a6,6,A,1.72,0.12
b0,0,B,0.90,0.05
b6,6,B,1.21,0.08
```

`plot.json`

```json
{"width_mm":130,"height_mm":90,"dpi":300,"panels":[{"id":"a","type":"line","source":{"path":"table.csv"},"key":"run","x":"hour","y":"reading","xlabel":"Time (h)","ylabel":"Response (mV)","group":"channel","series":[{"key":"A","color":"#136B63","marker":"o"},{"key":"B","color":"#9A472B","marker":"s"}],"error":{"span":"sd","label":"SD"}}]}
```

Run `python3 scripts/chart.py plot.json --out demo --stem response` from a directory where that scripts path resolves. The editable example SVG has two line series and four point objects. The example record for `a6` cites physical CSV row 3, with plotted `x=6`, `y=1.72`, and SD `0.12`. The PNG and PDF can be inspected separately. A style-only series-color edit should add no data changes when the two mapping JSON files are compared.
