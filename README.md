# Generation and Editing of Scientific Data Figures

This Agentic Science Playground Skill builds editable scientific figures from source values. It records the source row and fields for each SVG mark and exports PNG and PDF from the same data and figure configuration.

- [Skill instructions](SKILL.md) describe the workflow from the work order to the final figure and audit.
- [Workbench](references/workbench.md) documents the plotting interface, dependencies, export checks and a minimal synthetic example.
- `scripts/chart.py` renders line, scatter, grouped bar and heatmap panels and compares changes in mapped values.
- `scripts/figure_io.py` renders edited SVGs and identifies changes to the original editable objects.

This is the public entry for challenge `challenge-1bd90d8a`.
