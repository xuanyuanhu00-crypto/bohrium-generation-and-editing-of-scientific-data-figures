#!/usr/bin/env python3
"""Render editable data figures and export a source-to-mark evidence ledger."""

import argparse
from collections import Counter
import csv
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
from shutil import copyfile
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

from figure_io import pdf_metadata, png_metadata


PALETTE = ['#176C76', '#9C492B', '#584881', '#527332', '#B93668', '#315896']
MARKERS = ['o', 's', '^', 'D', 'P', 'v']


def checksum(path):
    sha = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b''):
            sha.update(chunk)
    return sha.hexdigest()


def as_text(value):
    return '' if value is None else str(value).strip()


def finite(value, context):
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f'{context}: expected a number, got {value!r}') from None
    if not math.isfinite(number):
        raise ValueError(f'{context}: expected a finite number, got {value!r}')
    return number


def csv_records(data, path, source):
    delimiter = source.get('delimiter', '\t' if path.suffix.lower() == '.tsv' else ',')
    with io.TextIOWrapper(io.BytesIO(data), encoding=source.get('encoding', 'utf-8-sig'), newline='') as stream:
        reader = csv.reader(stream, delimiter=delimiter, strict=True)
        row_number = 1
        for row in reader:
            yield row_number, row
            row_number = reader.line_num + 1


def xlsx_records(data, path, source):
    try:
        from openpyxl import load_workbook
    except ImportError:
        raise ValueError('openpyxl is required for XLSX inputs') from None
    book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        if 'sheet' not in source:
            raise ValueError(f'{path.name}: specify one of the source sheets {book.sheetnames}')
        for row_number, row in enumerate(book[source['sheet']].values, 1):
            yield row_number, [as_text(value) for value in row]
    finally:
        book.close()


def source_bytes(source, spec_dir, snapshots):
    path = (spec_dir / source['path']).resolve()
    if path not in snapshots:
        data = path.read_bytes()
        snapshots[path] = data, hashlib.sha256(data).hexdigest()
    data, digest = snapshots[path]
    expected = source.get('sha256')
    if expected is not None and (not isinstance(expected, str) or expected.lower() != digest):
        raise ValueError(f'{path.name}: SHA-256 differs from the pinned source.sha256 revision')
    return path, data, digest


def read_table(source, spec_dir, snapshots=None):
    path, data, digest = source_bytes(source, spec_dir, {} if snapshots is None else snapshots)
    suffix = path.suffix.lower()
    if suffix in ('.csv', '.tsv'):
        records = csv_records(data, path, source)
    elif suffix == '.xlsx':
        records = xlsx_records(data, path, source)
    else:
        raise ValueError(f'{path.name}: use CSV, TSV or XLSX, or transcribe with original source locators')
    target = source.get('header_row', 1)
    if type(target) is not int or target < 1:
        raise ValueError('source.header_row must be a positive physical row number')
    headers = None
    rows = []
    for row_number, raw in records:
        row = [as_text(value) for value in raw]
        if row_number == target:
            while row and not row[-1]:
                row.pop()
            if not row or any(not value for value in row) or len(set(row)) != len(row):
                raise ValueError(f'{path.name}, row {target}: blank or duplicated headers')
            headers = row
        elif row_number > target and headers and any(row):
            if any(row[len(headers):]):
                raise ValueError(f'{path.name}, row {row_number}: unexpected values beyond the headers')
            padded = row + [''] * max(0, len(headers) - len(row))
            rows.append((row_number, dict(zip(headers, padded))))
    if not headers or not rows:
        raise ValueError(f'{path.name}: header or source rows missing')
    info = {'path': str(path), 'sha256': digest, 'header_row': target, 'sheet': source.get('sheet')}
    return rows, headers, info


def required_columns(panel):
    error = panel.get('error', {})
    if error:
        symmetric = 'span' in error and 'lower' not in error and 'upper' not in error
        bounded = 'span' not in error and 'lower' in error and 'upper' in error
        if not (symmetric or bounded) or not error.get('label'):
            raise ValueError(f'{panel["id"]}: specify an interval label and span or both endpoints')
    columns = {panel['x'], panel['y'], *panel.get('where', {})}
    columns.update(panel[key] for key in ('group', 'value') if key in panel)
    columns.update(key_columns(panel))
    columns.update(error[k] for k in ('span', 'lower', 'upper') if k in error)
    return sorted(columns)


def key_columns(panel):
    key = panel.get('key', [])
    return [key] if isinstance(key, str) else key


def order(values, explicit, context):
    actual = list(dict.fromkeys(values))
    if explicit is None:
        return actual
    provided = [as_text(value) for value in explicit]
    if len(provided) != len(set(provided)) or set(provided) != set(actual):
        raise ValueError(f'{context}: expected every observed category once. Observed: {actual}')
    return provided


def evidence_id(panel_id, series, identifier):
    fingerprint = json.dumps([series, identifier], ensure_ascii=False).encode('utf-8')
    return f'{panel_id}-mark-{hashlib.sha256(fingerprint).hexdigest()[:20]}'


def prepare(panel, spec_dir, snapshots=None):
    panel_id, kind = panel['id'], panel['type']
    if kind not in ('line', 'scatter', 'bar', 'heatmap', 'boxplot'):
        raise ValueError(f'{panel_id}: unsupported chart type {kind!r}')
    if kind == 'boxplot' and (panel.get('error') or 'baseline' in panel):
        raise ValueError(f'{panel_id}: a boxplot takes raw observations and a whisker convention')
    rows, headers, source = read_table(panel['source'], spec_dir, snapshots)
    fields = required_columns(panel)
    missing_columns = set(fields) - set(headers)
    if missing_columns:
        raise ValueError(f'{panel_id}: missing source columns {sorted(missing_columns)}')
    filters = {k: {as_text(x) for x in (v if isinstance(v, list) else [v])} for k, v in panel.get('where', {}).items()}
    selected = [(number, row) for number, row in rows if all(row[key] in values for key, values in filters.items())]
    if not selected:
        raise ValueError(f'{panel_id}: no source rows match the selection')
    x_type = panel.get('x_type', 'numeric' if kind in ('line', 'scatter') else 'category')
    if x_type not in ('numeric', 'category') or (kind in ('bar', 'heatmap', 'boxplot') and x_type != 'category'):
        raise ValueError(f'{panel_id}: incompatible x_type {x_type!r}')
    if kind == 'heatmap' and (panel.get('error') or panel.get('group') or panel.get('series')):
        raise ValueError(f'{panel_id}: heatmap needs one observed value per category pair')
    for dimension, categorical in (('x', x_type == 'category'), ('y', kind == 'heatmap')):
        scale = panel.get(f'{dimension}scale', 'linear')
        limit_key = f'{dimension}lim'
        if scale not in ('linear', 'log'):
            raise ValueError(f'{panel_id}: unsupported {dimension} scale {scale!r}')
        if categorical and (scale != 'linear' or limit_key in panel):
            raise ValueError(f'{panel_id}: categorical {dimension} axis needs category order, not a numeric scale or limits')
        if limit_key in panel:
            limits = panel[limit_key]
            if not isinstance(limits, list) or len(limits) != 2 or any(type(value) not in (int, float) for value in limits):
                raise ValueError(f'{panel_id}: {limit_key} must have two numeric endpoints')
            a, b = (finite(value, limit_key) for value in limits)
            if a == b or (scale == 'log' and min(a, b) <= 0):
                raise ValueError(f'{panel_id}: invalid endpoints {limits} for {limit_key} on a {scale} axis')
    if 'series' in panel and 'group' not in panel:
        raise ValueError(f'{panel_id}: specify a group column for the series map')
    missing = set(panel.get('missing', ['', 'NA', 'N/A', 'NaN']))
    factor = finite(panel.get('y_scale_factor', 1), 'y_scale_factor')
    offset = finite(panel.get('y_offset', 0), 'y_offset')
    if factor == 0:
        raise ValueError(f'{panel_id}: change-of-units scale cannot be zero')
    if kind == 'bar' and panel.get('yscale', 'linear') == 'log' and panel.get('baseline') is None:
        raise ValueError(f'{panel_id}: a log bar panel requires an explicit positive baseline')
    error = panel.get('error', {})
    items, seen = [], set()
    keys = key_columns(panel)
    for row_number, row in selected:
        context = f'{panel_id}, row {row_number}'
        key_parts = [row[column] for column in keys]
        identifier = (key_parts[0] if len(key_parts) == 1 else key_parts) if keys else str(row_number)
        group = row[panel['group']] if 'group' in panel else ''
        xraw, yraw = row[panel['x']], row[panel['y']]
        if any(part in missing for part in key_parts) or ('group' in panel and group in missing) or xraw in missing:
            raise ValueError(f'{context}: missing row key, group or x value')
        x = finite(xraw, f'{context} x') if x_type == 'numeric' else xraw
        if kind == 'heatmap':
            if yraw in missing:
                raise ValueError(f'{context}: missing heatmap y category')
            value_raw = row[panel['value']]
            value = None if value_raw in missing else finite(value_raw, context)
            y = yraw
            coordinate_key = (x, y)
        else:
            value = None if yraw in missing else finite(yraw, context)
            y = None if value is None else finite(value * factor + offset, context)
            coordinate_key = ((group, tuple(key_parts) if keys else identifier)
                              if kind in ('scatter', 'boxplot') else (group, x))
        if coordinate_key in seen:
            raise ValueError(f'{context}: duplicate plotted key {coordinate_key!r}; resolve the data grain')
        seen.add(coordinate_key)
        interval = None
        interval_status = 'unspecified' if not error else 'missing'
        if error and value is not None:
            if 'span' in error and row[error['span']] not in missing:
                span = finite(row[error['span']], f'{context} error span')
                if span < 0:
                    raise ValueError(f'{context}: negative error span')
                interval = (value - span, value + span)
            if 'lower' in error and all(row[error[k]] not in missing for k in ('lower', 'upper')):
                interval = tuple(finite(row[error[k]], f'{context} interval {k}') for k in ('lower', 'upper'))
                if not interval[0] <= value <= interval[1]:
                    raise ValueError(f'{context}: interval bounds do not enclose the observed value')
            if interval is not None:
                interval = sorted(finite(v * factor + offset, f'{context} interval') for v in interval)
                interval_status = 'present'
        item = {'id': evidence_id(panel_id, group, identifier),
                'source_row': row_number, 'source_key': identifier, 'series': group,
                'original_fields': {k: row[k] for k in fields}, 'raw_value': value, 'interval': interval,
                'interval_status': interval_status, 'x': x, 'y': y, 'status': 'missing' if value is None else 'plotted'}
        if kind == 'heatmap':
            item['color_value'] = None if value is None else finite(value * factor + offset, context)
        items.append(item)
    if len({item['id'] for item in items}) != len(items):
        raise ValueError(f'{panel_id}: duplicate mark IDs; specify unique stable row keys, using multiple columns if needed')
    if all(item['status'] == 'missing' for item in items):
        raise ValueError(f'{panel_id}: all selected values are missing')
    categories = order((item['x'] for item in items), panel.get('categories'), panel_id) if x_type == 'category' else []
    y_categories = order((item['y'] for item in items), panel.get('y_categories'), panel_id) if kind == 'heatmap' else []
    styles = {as_text(style['key']): style for style in panel.get('series', [])}
    if len(styles) != len(panel.get('series', [])):
        raise ValueError(f'{panel_id}: duplicated series keys')
    group_order = order((item['series'] for item in items), list(styles) if styles else None, panel_id)
    style_map = {}
    for index, group in enumerate(group_order):
        settings = styles.get(group, {})
        style_map[group] = {'label': settings.get('label', group), 'color': settings.get('color', PALETTE[index % len(PALETTE)]),
                            'marker': settings.get('marker', MARKERS[index % len(MARKERS)]),
                            'linestyle': settings.get('linestyle', '-'), 'index': index}
    if 'group' in panel and panel.get('legend', True):
        labels = {style['label'] for style in style_map.values()}
        if len(labels) != len(style_map) or '' in labels:
            raise ValueError(f'{panel_id}: legend series need distinct nonempty labels')
    return {'id': panel_id, 'type': kind, 'source': source, 'fields': fields, 'rows': items, 'filtered_out_rows': len(rows) - len(selected),
            'axes': {k: panel[k] for k in ('xlabel', 'ylabel', 'xscale', 'yscale', 'xlim', 'ylim', 'colorbar_label') if k in panel},
            'x_type': x_type, 'x_categories': categories, 'y_categories': y_categories,
            'series': style_map, 'legend_order': [style_map[g]['label'] for g in group_order if g and panel.get('legend', True)],
            'value_transform': {'factor': factor, 'offset': offset}, 'interval_definition': error}


def pick_font(spec, prepared, spec_dir):
    from matplotlib import font_manager
    from matplotlib.ft2font import FT2Font

    strings = [as_text(spec.get('title'))]
    for panel, data in zip(spec['panels'], prepared):
        strings.extend(as_text(panel.get(field)) for field in ('title', 'xlabel', 'ylabel', 'display_label', 'caption', 'colorbar_label'))
        strings.extend(data['x_categories'] + data['y_categories'] + data['legend_order'])
        strings.append(data['interval_definition'].get('label', ''))
    chars = {ord(char) for label in strings for char in label if not char.isspace()}
    requested = spec.get('font')
    families = [requested] if requested else ['DejaVu Sans', 'Noto Sans CJK SC', 'Noto Sans CJK JP', 'Microsoft YaHei', 'SimHei']
    best_missing = chars
    for family in families:
        candidate = spec_dir / family
        if candidate.is_file():
            filename = str(candidate.resolve())
            font_manager.fontManager.addfont(filename)
        else:
            try:
                filename = font_manager.findfont(font_manager.FontProperties(family=[family]), fallback_to_default=False)
            except ValueError:
                continue
        face = FT2Font(filename)
        missing = chars - face.get_charmap().keys()
        best_missing = min(best_missing, missing, key=len)
        if not missing:
            return face.family_name, filename
    codes = ' '.join(f'U+{code:04X}' for code in sorted(best_missing)[:12])
    raise ValueError(f'no selected installed font can render all figure labels; font={requested!r}, missing={codes}')


def heatmap(ax, panel, data):
    from matplotlib import colormaps
    from matplotlib.cm import ScalarMappable
    from matplotlib.colors import Normalize
    from matplotlib.patches import Rectangle

    figure_id = panel['id']
    values = [row['color_value'] for row in data['rows'] if row['status'] == 'plotted']
    lower = finite(panel.get('vmin', min(values)), 'vmin')
    upper = finite(panel.get('vmax', max(values)), 'vmax')
    if lower > min(values) or upper < max(values) or lower > upper:
        raise ValueError(f'{figure_id}: color scale must cover the observed values')
    if lower == upper:
        pad = max(abs(lower) * 0.05, 0.05)
        lower, upper = lower - pad, upper + pad
    scale = ScalarMappable(Normalize(lower, upper), colormaps[panel.get('map', 'viridis')])
    xc, yc = data['x_categories'], data['y_categories']
    x_positions, y_positions = ({value: index for index, value in enumerate(labels)} for labels in (xc, yc))
    for row in data['rows']:
        x, y = x_positions[row['x']], y_positions[row['y']]
        row['artist_x'], row['artist_y'] = x, y
        if row['status'] == 'missing':
            continue
        color = scale.to_rgba(row['color_value'])
        cell = Rectangle((x - 0.5, y - 0.5), 1, 1, facecolor=color, edgecolor='none', gid=row['id'])
        ax.add_patch(cell)
        if panel.get('annotate'):
            color_lightness = sum(c * k for c, k in zip(color, (0.2126, 0.7152, 0.0722)))
            ax.text(x, y, format(row['color_value'], panel.get('value_format', '.3g')), ha='center', va='center',
                    color='black' if color_lightness > 0.56 else 'white', gid=row['id'] + '-value')
    ax.set(xlim=(-0.5, len(xc) - 0.5), ylim=(len(yc) - 0.5, -0.5), aspect='equal')
    ax.set_xticks(range(len(xc)), xc)
    ax.set_yticks(range(len(yc)), yc)
    cbar = ax.figure.colorbar(scale, ax=ax, label=panel.get('colorbar_label', ''))
    cbar.ax.set_gid(figure_id + '-colorbar')
    data['color_mapping'] = {'map': scale.cmap.name, 'vmin': lower, 'vmax': upper,
                             'omitted_grid_cells': len(xc) * len(yc) - len(data['rows'])}


def draw_boxplots(ax, panel, data):
    from matplotlib.cbook import boxplot_stats
    from matplotlib.patches import Patch

    whisker_factor = finite(panel.get('whisker_iqr', 1.5), 'whisker_iqr')
    observation_display = panel.get('observations', 'outliers')
    if whisker_factor <= 0 or observation_display not in ('all', 'outliers'):
        raise ValueError(f'{data["id"]}: use a positive whisker_iqr and observations=all or outliers')
    categories = data['x_categories']
    series = data['series']
    width = 0.76 / len(series)
    groups = {}
    for row in data['rows']:
        groups.setdefault((row['x'], row['series']), []).append(row)
    summaries, warnings = [], []
    for category, series_key in groups:
        rows = groups[(category, series_key)]
        visible = [row for row in rows if row['status'] == 'plotted']
        if not visible:
            warnings.append(f'{category!r}, {series_key!r}: all observations missing; box omitted')
            continue
        values = [row['y'] for row in visible]
        if panel.get('yscale') == 'log' and min(values) <= 0:
            raise ValueError(f'{data["id"]}, {category!r}: non-positive observation on a log axis')
        if 'ylim' in panel and (min(values) < min(panel['ylim']) or max(values) > max(panel['ylim'])):
            warnings.append(f'{category!r}, {series_key!r}: y limit excludes source observations')
        stats = boxplot_stats(values, whis=whisker_factor)[0]
        style = series[series_key]
        position = categories.index(category) + (style['index'] - (len(series) - 1) / 2) * width
        box_id = evidence_id(data['id'] + '-box', series_key, category)
        artists = ax.bxp([stats], positions=[position], widths=width * 0.82, patch_artist=True,
                         manage_ticks=False, showfliers=False,
                         boxprops={'facecolor': style['color'], 'edgecolor': '#263848', 'alpha': 0.55},
                         medianprops={'color': '#172B3D', 'linewidth': 1.45},
                         whiskerprops={'color': '#263848'}, capprops={'color': '#263848'})
        artist_ids = []
        for kind in ('boxes', 'medians', 'whiskers', 'caps'):
            for member, artist in enumerate(artists[kind], 1):
                artist_id = f'{box_id}-{kind}-{member}'
                artist.set_gid(artist_id)
                artist_ids.append(artist_id)
        plotted = {}
        for row in visible:
            is_outlier = row['y'] < stats['whislo'] or row['y'] > stats['whishi']
            row.update(box_id=box_id, outlier=bool(is_outlier), visible_mark=False)
            if observation_display == 'all' or is_outlier:
                plotted.setdefault(row['y'], []).append(row)
        for value, tied_rows in plotted.items():
            spacing = min(width * 0.13, width * 0.50 / len(tied_rows))
            for rank, row in enumerate(sorted(tied_rows, key=lambda item: item['id'])):
                x = position + (rank - (len(tied_rows) - 1) / 2) * spacing
                outlier = row['outlier']
                ax.plot([x], [value], linestyle='none', marker='D' if outlier else style['marker'],
                        markersize=4 if outlier else 3, markerfacecolor='white' if outlier else style['color'],
                        markeredgecolor='#263848', markeredgewidth=0.55, gid=row['id'], zorder=3)
                row.update(artist_x=x, artist_y=value, visible_mark=True)
        summaries.append({'id': box_id, 'category': category, 'series': series_key,
                          'n': len(visible), 'missing_count': len(rows) - len(visible),
                          'observation_ids': [row['id'] for row in visible], 'artist_ids': artist_ids,
                          'statistics': {key: float(stats[key]) for key in ('q1', 'med', 'q3', 'whislo', 'whishi')}})
    ax.set_xticks(range(len(categories)), categories, rotation=panel.get('x_label_rotation', 0))
    ax.set_xlim(-0.5, len(categories) - 0.5)
    if data['legend_order']:
        handles = [Patch(facecolor=style['color'], label=style['label'], alpha=0.55) for style in series.values()]
        ax.legend(handles=handles, loc=panel.get('legend_loc', 'best'), frameon=False)
    convention = f'{whisker_factor:g}×IQR whiskers'
    ax.set_title(convention, loc='right', fontsize='small', color='#364A5E', pad=7)
    data['box_mapping'] = {'whisker_iqr': whisker_factor, 'quartiles': 'linear interpolation',
                           'observations': observation_display, 'groups': summaries}
    data['warnings'] = warnings


def draw_series(ax, panel, data):
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch

    kind = panel['type']
    categories = data['x_categories']
    category_positions = {value: index for index, value in enumerate(categories)}
    width = 0.76 / len(data['series'])
    log_x, log_y = (panel.get(f'{key}scale', 'linear') == 'log' for key in ('x', 'y'))
    if categories and log_x:
        raise ValueError(f'{data["id"]}: categorical x axis cannot be logarithmic')
    baseline = finite(panel.get('baseline', 0), 'baseline') if kind == 'bar' else None
    if kind == 'bar':
        data['bar_baseline'] = baseline
    handles = []
    warnings = []
    by_series = {key: [] for key in data['series']}
    for row in data['rows']:
        by_series[row['series']].append(row)
    for key, style in data['series'].items():
        rows = by_series[key]
        bar_shift = (style['index'] - (len(by_series) - 1) / 2) * width if kind == 'bar' else 0
        for row in rows:
            x = category_positions[row['x']] if categories else row['x']
            y = row['y']
            row['artist_x'] = x + bar_shift
            row['artist_y'] = y
            if row['status'] == 'missing':
                continue
            interval = row['interval'] or [y, y]
            if (log_x and x <= 0) or (log_y and (interval[0] <= 0 or (baseline is not None and baseline <= 0))):
                raise ValueError(f'{data["id"]}, row {row["source_row"]}: non-positive value or bound on a log axis')
            for axis, observed in [('x', [x]), ('y', interval + ([baseline] if baseline is not None else []))]:
                if f'{axis}lim' in panel:
                    limits = panel[f'{axis}lim']
                    if min(observed) < min(limits) or max(observed) > max(limits):
                        warnings.append(f'row {row["source_row"]}: {axis} limit excludes plotted evidence')
        rows = sorted(rows, key=lambda row: row['artist_x']) if kind == 'line' else rows
        if kind == 'line':
            ax.plot([row['artist_x'] for row in rows], [row['y'] if row['y'] is not None else math.nan for row in rows],
                    color=style['color'], linestyle=style['linestyle'], gid=f'{data["id"]}-series-{style["index"]}')
        for row in rows:
            if row['status'] == 'missing':
                continue
            x, y = row['artist_x'], row['y']
            if kind == 'bar':
                bar = ax.bar(x, y - baseline, width=width * 0.92, bottom=baseline, color=style['color'])[0]
                bar.set_gid(row['id'])
                if not math.isclose(bar.get_y() + bar.get_height(), y, abs_tol=1e-12):
                    raise ValueError(f'{data["id"]}: bar did not preserve the expected ordinate')
            else:
                ax.plot([x], [y], linestyle='none', marker=style['marker'], color=style['color'], gid=row['id'])
            if row['interval']:
                lower, upper = row['interval']
                errorbar = ax.errorbar(x, y, yerr=[[max(0, y - lower)], [max(0, upper - y)]], fmt='none',
                                       color='#263848', linewidth=0.85, capsize=2.5)
                for index, artist in enumerate((*errorbar.lines[1], *errorbar.lines[2])):
                    artist.set_gid(f'{row["id"]}-error-{index}')
        if kind == 'bar':
            handles.append(Patch(facecolor=style['color'], label=style['label']))
        else:
            handles.append(Line2D([], [], linestyle=style['linestyle'] if kind == 'line' else 'none', marker=style['marker'],
                                  color=style['color'], label=style['label']))
    if categories:
        ax.set_xticks(range(len(categories)), categories, rotation=panel.get('x_label_rotation', 0))
    if data['legend_order']:
        ax.legend(handles=handles, loc=panel.get('legend_loc', 'best'), frameon=False)
    if 'error' in panel:
        cap = f'Error bars: {panel["error"]["label"]}'
        if any(row['interval_status'] == 'missing' and row['status'] == 'plotted' for row in data['rows']):
            warnings.append('one or more visible values have no supplied interval')
        ax.set_title(cap, loc='right', fontsize='small', color='#364A5E', pad=7)
    data['warnings'] = warnings


def lock(spec_file, destination):
    """Pin the exact documents selected in the plotting spec."""
    spec_file, destination = spec_file.resolve(), destination.resolve()
    if destination == spec_file:
        raise ValueError('write the locked spec to a different file')
    spec = json.loads(spec_file.read_text(encoding='utf-8-sig'))
    snapshots = {}

    def new_path(path):
        try:
            return Path(os.path.relpath(path, destination.parent)).as_posix()
        except ValueError:
            return path.as_posix()

    for panel in spec['panels']:
        source = panel['source']
        path, _, digest = source_bytes(source, spec_file.parent, snapshots)
        source.update(path=new_path(path), sha256=digest)
    if destination in snapshots:
        raise ValueError('write the locked spec to a different file from its data sources')
    if spec.get('font'):
        candidate = (spec_file.parent / spec['font']).resolve()
        if candidate.is_file():
            if destination == candidate:
                raise ValueError('write the locked spec to a different file from its font')
            spec['font'] = new_path(candidate)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as staging:
        locked_spec = Path(staging) / destination.name
        locked_spec.write_text(json.dumps(spec, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')
        locked_spec.replace(destination)
    return {'status': 'locked', 'source_files': len(snapshots), 'spec': str(destination)}


def publish(files, output):
    """Keep existing delivery files usable if a replacement raises an I/O error."""
    backup_dir = files[0].parent / 'previous'
    backup_dir.mkdir()
    for path in files:
        destination = output / path.name
        if destination.is_file():
            copyfile(destination, backup_dir / path.name)
    installed = []
    try:
        for path in files:
            destination = output / path.name
            path.replace(destination)
            installed.append(destination)
    except OSError:
        for destination in reversed(installed):
            previous = backup_dir / destination.name
            if previous.is_file():
                previous.replace(destination)
            else:
                destination.unlink()
        raise


def export(spec_file, output, stem):
    import matplotlib as mpl
    mpl.use('Agg')
    from matplotlib import pyplot as plt

    spec_data = spec_file.read_bytes()
    spec = json.loads(spec_data.decode('utf-8-sig'))
    directory = spec_file.resolve().parent
    panels = spec['panels']
    ids = [panel['id'] for panel in panels]
    if not ids or len(ids) != len(set(ids)) or any(not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]*', key) for key in [stem, *ids]):
        raise ValueError('provide a valid stem and one or more uniquely named panels')
    snapshots = {}
    data = [prepare(panel, directory, snapshots) for panel in panels]
    family, font_path = pick_font(spec, data, directory)
    width, height = [finite(spec.get(k, default), k) for k, default in [('width_mm', 160), ('height_mm', 100)]]
    dpi = finite(spec.get('dpi', 300), 'dpi')
    if min(width, height, dpi) <= 0 or width * height * (dpi / 25.4) ** 2 > 100_000_000:
        raise ValueError('export dimensions and DPI must be positive and below 100 million raster pixels')
    columns = spec.get('columns', min(len(panels), 2))
    if type(columns) is not int or not 1 <= columns <= len(panels):
        raise ValueError('columns must be an integer between one and the number of panels')
    settings = {'font.family': [family], 'font.size': spec.get('font_size', 10), 'svg.fonttype': 'none',
                'svg.hashsalt': 'scientific-data-figures', 'pdf.fonttype': 42, 'axes.spines.top': False,
                'axes.spines.right': False, 'axes.linewidth': 0.75, 'figure.facecolor': spec.get('background', 'white'),
                'mathtext.default': 'regular', 'text.parse_math': False}
    with mpl.rc_context(settings):
        fig, axes = plt.subplots(math.ceil(len(panels) / columns), columns, squeeze=False,
                                 figsize=(width / 25.4, height / 25.4), layout='constrained')
        if spec.get('title'):
            fig.suptitle(spec['title'], fontweight='bold')
        for ax, panel, record in zip(axes.flat, panels, data):
            ax.set_gid(panel['id'] + '-panel')
            for dimension in ('x', 'y'):
                if f'{dimension}scale' in panel:
                    getattr(ax, f'set_{dimension}scale')(panel[f'{dimension}scale'])
                if f'{dimension}lim' in panel:
                    getattr(ax, f'set_{dimension}lim')(*panel[f'{dimension}lim'])
            if panel['type'] == 'heatmap':
                heatmap(ax, panel, record)
            elif panel['type'] == 'boxplot':
                draw_boxplots(ax, panel, record)
            else:
                draw_series(ax, panel, record)
            ax.set(xlabel=panel.get('xlabel', ''), ylabel=panel.get('ylabel', ''))
            left_title = '  '.join(part for part in (panel.get('display_label'), panel.get('title')) if part)
            if left_title:
                ax.set_title(left_title, loc='left', fontweight='bold', pad=8)
            if panel.get('caption'):
                ax.set_xlabel('\n'.join(filter(None, [panel.get('xlabel'), panel['caption']])))
        for ax in list(axes.flat)[len(panels):]:
            fig.delaxes(ax)
        # Resolve constrained layout once on the same canvas before any backend saves it.
        fig.canvas.draw()
        fig.set_layout_engine('none')
        output.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=output) as staging:
            temp = Path(staging)
            artifacts = {ext: temp / f'{stem}.{ext}' for ext in ('svg', 'png', 'pdf')}
            for ext, path in artifacts.items():
                metadata = {'Date': None} if ext == 'svg' else {'CreationDate': None, 'ModDate': None} if ext == 'pdf' else {}
                fig.savefig(path, dpi=dpi, transparent=spec.get('transparent', False), metadata=metadata)
            plt.close(fig)
            tree = ET.parse(artifacts['svg'])
            svg_ids = Counter(item.attrib['id'] for item in tree.iter() if 'id' in item.attrib)
            expected_ids = {row['id'] for panel in data for row in panel['rows']
                            if row['status'] == 'plotted' and row.get('visible_mark', True)}
            expected_ids.update(artist_id for panel in data for box in panel.get('box_mapping', {}).get('groups', [])
                                for artist_id in box['artist_ids'])
            if any(svg_ids[key] != 1 for key in expected_ids):
                raise ValueError('one or more data marks are missing or duplicated in the editable SVG')
            png = png_metadata(artifacts['png'])
            expected_pixels = [mm * dpi / 25.4 for mm in (width, height)]
            if any(abs(png[key] - pixels) > 1 for key, pixels in zip(('width_px', 'height_px'), expected_pixels)):
                raise ValueError('PNG physical dimensions and DPI do not match the chart spec')
            pdf = pdf_metadata(artifacts['pdf'])
            pdf['unverified'] = [check for field, check in [('page_size_pt', 'page size'), ('fonts', 'font embedding'),
                                 ('extractable_text_chars', 'text extraction')] if field not in pdf]
            audit = {'version': '1.4.0', 'spec_sha256': hashlib.sha256(spec_data).hexdigest(),
                     'matplotlib': mpl.__version__, 'status': 'rendered',
                     'size_mm': [width, height], 'requested_dpi': dpi, 'font': {
                         'family': family, 'file': font_path, 'sha256': checksum(Path(font_path))},
                     'generation': {'source_snapshots': len(snapshots), 'layout': 'frozen_once'},
                     'svg': {'text_elements': sum(node.tag.endswith('}text') for node in tree.iter()), 'verified_mark_ids': len(expected_ids)},
                     'png': png, 'pdf': pdf, 'panels': data,
                     'artifacts': {ext: {'filename': path.name, 'sha256': checksum(path)} for ext, path in artifacts.items()}}
            mapping = temp / f'{stem}.mapping.json'
            mapping.write_text(json.dumps(audit, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')
            publish([*artifacts.values(), mapping], output)
    return {'status': 'rendered', 'marks': len(expected_ids), 'mapping': str(output / mapping.name)}


def compare(before, after):
    def index(path):
        report = json.loads(path.read_text(encoding='utf-8'))
        rows, sources, panels = {}, {}, {}
        for panel in report['panels']:
            panel_id = panel['id']
            sources[panel_id] = panel['source']
            panels[panel_id] = {k: panel.get(k) for k in ('type', 'axes', 'x_categories', 'y_categories',
                                  'value_transform', 'interval_definition', 'color_mapping', 'bar_baseline', 'box_mapping')}
            panels[panel_id]['legend'] = [{key: item['label']} for key, item in panel['series'].items()
                                         if item['label'] in panel['legend_order']]
            for row in panel['rows']:
                rows[row['id']] = row
        return rows, sources, panels

    (a, sources_a, panels_a), (b, sources_b, panels_b) = index(before), index(after)
    return {'added': sorted(b.keys() - a.keys()), 'removed': sorted(a.keys() - b.keys()),
            'modified': sorted(key for key in a.keys() & b.keys() if a[key] != b[key]),
            'source_changes': sorted(key for key in sources_a.keys() | sources_b.keys() if sources_a.get(key) != sources_b.get(key)),
            'panel_mapping_changes': sorted(key for key in panels_a.keys() | panels_b.keys() if panels_a.get(key) != panels_b.get(key))}


def replay(spec_file, mapping_file):
    """Rebuild in a scratch directory and check the current delivered files."""
    def source_identity(report):
        fields = ('sha256', 'sheet', 'header_row')
        return {panel['id']: {key: panel['source'][key] for key in fields}
                for panel in report['panels']}

    receipt = json.loads(mapping_file.read_text(encoding='utf-8'))
    if 'generation' not in receipt:
        raise ValueError('replay requires a mapping from the source snapshot renderer')
    spec_sha = checksum(spec_file)
    if spec_sha != receipt['spec_sha256']:
        return {'status': 'different', 'findings': ['spec_sha256']}
    suffix = '.mapping.json'
    if not mapping_file.name.endswith(suffix):
        raise ValueError(f'use the original {suffix} name for the currently delivered figure')
    stem = mapping_file.name[:-len(suffix)]
    filenames = {ext: f'{stem}.{ext}' for ext in ('svg', 'png', 'pdf')}
    with TemporaryDirectory() as scratch:
        temp = Path(scratch)
        export(spec_file, temp, stem)
        rebuilt = json.loads((temp / mapping_file.name).read_text(encoding='utf-8'))
        differences = compare(mapping_file, temp / mapping_file.name)
        renderer_match = (receipt['matplotlib'] == rebuilt['matplotlib']
                          and receipt['font'].get('sha256') == rebuilt['font']['sha256'])
        files = {}
        for ext, filename in filenames.items():
            delivered = mapping_file.parent / filename
            actual = checksum(delivered) if delivered.is_file() else None
            expected = rebuilt['artifacts'][ext]['sha256']
            declared = receipt['artifacts'][ext]
            files[ext] = {'actual_sha256': actual, 'replayed_sha256': expected,
                          'matches': filename == declared['filename'] and actual == expected == declared['sha256']}
    # A relocated identical input still has the same bytes and source cell identity.
    differences['source_changes'] = source_identity(receipt) != source_identity(rebuilt)
    passed = renderer_match and not any(differences.values()) and all(item['matches'] for item in files.values())
    return {'status': 'verified' if passed else 'different', 'renderer_matches': renderer_match,
            'artifacts': files, 'mapping_differences': differences}


def main():
    import sys

    parser = argparse.ArgumentParser(description=__doc__)
    if len(sys.argv) > 1 and sys.argv[1] == 'compare':
        parser.add_argument('before', type=Path)
        parser.add_argument('after', type=Path)
        args = parser.parse_args(sys.argv[2:])
        action = lambda: compare(args.before, args.after)
    elif len(sys.argv) > 1 and sys.argv[1] == 'lock':
        parser.add_argument('spec', type=Path)
        parser.add_argument('--out', type=Path, required=True)
        args = parser.parse_args(sys.argv[2:])
        action = lambda: lock(args.spec, args.out)
    elif len(sys.argv) > 1 and sys.argv[1] == 'replay':
        parser.add_argument('spec', type=Path)
        parser.add_argument('mapping', type=Path)
        args = parser.parse_args(sys.argv[2:])
        action = lambda: replay(args.spec, args.mapping)
    else:
        parser.add_argument('spec', type=Path)
        parser.add_argument('--out', type=Path, required=True)
        parser.add_argument('--stem', default='figure')
        args = parser.parse_args()
        action = lambda: export(args.spec, args.out, args.stem)
    try:
        result = action()
        print(json.dumps(result, ensure_ascii=True))
        return 1 if result.get('status') == 'different' else 0
    except (ValueError, TypeError, KeyError, OSError, ImportError, csv.Error, ET.ParseError) as error:
        parser.exit(2, f'chart: {error}\n')


if __name__ == '__main__':
    raise SystemExit(main())
