#!/usr/bin/env python3
"""Render and inspect scientific SVG exports, or compare editable SVG revisions."""

import argparse
from contextlib import ExitStack
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET
import zlib


PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'
LAYER = '{http://www.inkscape.org/namespaces/inkscape}groupmode'
UNIT_INCH = {'': 1 / 96, 'px': 1 / 96, 'pt': 1 / 72, 'pc': 1 / 6,
             'in': 1, 'mm': 1 / 25.4, 'cm': 1 / 2.54, 'Q': 1 / 101.6}


def digest(path):
    sha = hashlib.sha256()
    with path.open('rb') as file:
        for data in iter(lambda: file.read(1024 * 1024), b''):
            sha.update(data)
    return sha.hexdigest()


def tag(node):
    return node.tag.split('}')[-1]


def read_svg(path):
    root = ET.parse(path).getroot()
    if tag(root) != 'svg':
        raise ValueError(f'{path} has no SVG root')
    return root


def inches(value):
    match = re.fullmatch(r'\s*([+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)\s*([a-zA-Z]*)\s*', value)
    if match and match[2] in UNIT_INCH:
        length = float(match[1]) * UNIT_INCH[match[2]]
        if math.isfinite(length) and length > 0:
            return length
    return None


def canvas_size(root):
    width = inches(root.get('width', ''))
    height = inches(root.get('height', ''))
    if width and height:
        return width, height
    viewbox = root.get('viewBox', '')
    try:
        _, _, aspect_w, aspect_h = map(float, re.split(r'[\s,]+', viewbox.strip()))
        if not all(math.isfinite(value) and value > 0 for value in (aspect_w, aspect_h)):
            raise ValueError
    except ValueError:
        raise ValueError('set positive SVG width/height or viewBox before exporting') from None
    if width:
        return width, width * aspect_h / aspect_w
    if height:
        return height * aspect_w / aspect_h, height
    return aspect_w / 96, aspect_h / 96


def png_metadata(path):
    summary = {}
    with path.open('rb') as file:
        if file.read(8) != PNG_SIGNATURE:
            raise ValueError('renderer output is not PNG')
        while True:
            header = file.read(8)
            if len(header) != 8:
                raise ValueError('missing PNG IEND')
            length, kind = struct.unpack('>I4s', header)
            if kind in (b'IHDR', b'pHYs', b'sRGB', b'iCCP'):
                data = file.read(length)
            else:
                file.seek(length, 1)
            if len(file.read(4)) != 4:
                raise ValueError('truncated PNG chunk')
            if kind == b'IHDR':
                w, h, bit_depth, color_type, _, _, _ = struct.unpack('>IIBBBBB', data)
                model = {0: 'grayscale', 2: 'RGB', 3: 'indexed RGB', 4: 'grayscale + alpha', 6: 'RGBA'}
                summary.update(width_px=w, height_px=h, bit_depth=bit_depth, color_type=model.get(color_type))
            if kind == b'pHYs':
                res_x, res_y, unit = struct.unpack('>IIB', data)
                summary['dpi'] = [round(v * 0.0254, 4) for v in (res_x, res_y)] if unit == 1 else None
            if kind == b'sRGB':
                summary['color_profile'] = 'sRGB chunk'
            if kind == b'iCCP':
                summary['color_profile'] = 'ICC: ' + data.split(b'\0', 1)[0].decode('latin-1')
            if kind == b'IEND':
                break
    if 'width_px' not in summary:
        raise ValueError('missing PNG IHDR')
    return summary


def set_png_resolution(path, dpi):
    """Store pHYs if the renderer omitted it or reported a different resolution."""
    if all(abs(value - dpi) < 0.03 for value in (png_metadata(path).get('dpi') or [-1])):
        return False
    before = path.read_bytes()
    parts = [PNG_SIGNATURE]
    position = len(PNG_SIGNATURE)
    per_metre = round(dpi / 0.0254)
    chunk = b'pHYs' + struct.pack('>IIB', per_metre, per_metre, 1)
    resolution = struct.pack('>I', 9) + chunk + struct.pack('>I', zlib.crc32(chunk))
    while position < len(before):
        length, kind = struct.unpack_from('>I4s', before, position)
        end = position + 12 + length
        if kind != b'pHYs':
            parts.append(before[position:end])
        if kind == b'IHDR':
            parts.append(resolution)
        position = end
    path.write_bytes(b''.join(parts))
    return True


def read_tool(name, *args):
    command = shutil.which(name)
    if not command:
        return None
    result = subprocess.run([command, *map(str, args)], text=True, encoding='utf-8', errors='replace',
                            capture_output=True, timeout=30, check=False)
    return result.stdout.strip() if result.returncode == 0 else None


def pdf_metadata(path):
    with path.open('rb') as file:
        if file.read(5) != b'%PDF-':
            raise ValueError('renderer output is not PDF')
    if not path.stat().st_size:
        raise ValueError('empty PDF export')
    report = {}
    info = read_tool('pdfinfo', path)
    if info:
        size = re.search(r'^Page size:\s*([.\d]+) x ([.\d]+) pts', info, re.M)
        pages = re.search(r'^Pages:\s*(\d+)', info, re.M)
        if size:
            report['page_size_pt'] = [float(size[1]), float(size[2])]
        if pages:
            report['page_count'] = int(pages[1])
    fonts = read_tool('pdffonts', path)
    if fonts is not None:
        rows = [line.rsplit(maxsplit=5) for line in fonts.splitlines()[2:]]
        report['fonts'] = [{'description': row[0], 'embedded': row[1] == 'yes', 'unicode': row[3] == 'yes'}
                           for row in rows if len(row) == 6 and row[1] in ('yes', 'no')]
    extracted = read_tool('pdftotext', path, '-')
    if extracted is not None:
        report['extractable_text_chars'] = len(extracted)
    if 'page_size_pt' not in report and importlib.util.find_spec('fitz'):
        import fitz
        with fitz.open(path) as doc:
            report['page_count'] = len(doc)
            if len(doc):
                report['page_size_pt'] = [doc[0].rect.width, doc[0].rect.height]
                report.setdefault('extractable_text_chars', len(''.join(page.get_text() for page in doc).strip()))
    return report


def run(command):
    result = subprocess.run([str(arg) for arg in command], capture_output=True, text=True,
                            encoding='utf-8', errors='replace', timeout=80, check=False)
    if result.returncode:
        raise ValueError(f'{Path(command[0]).name} exited {result.returncode}: {result.stderr.strip()[-1600:]}')
    return result.stderr.strip()[-1600:]


def render(engine, source, png, pdf, dpi, pixels):
    w, h = pixels
    if engine == 'inkscape':
        ink = shutil.which(engine)
        return [run([ink, source, '--export-area-page', f'--export-filename={png}', f'--export-dpi={dpi}']),
                run([ink, source, '--export-area-page', f'--export-filename={pdf}'])]
    if engine == 'rsvg-convert':
        rsvg = shutil.which(engine)
        return [run([rsvg, '-w', w, '-h', h, '-f', 'png', '-o', png, source]),
                run([rsvg, '-f', 'pdf', '-o', pdf, source])]
    code = ('import sys, cairosvg; s,p,f,w,h=sys.argv[1:]; '
            'cairosvg.svg2png(url=s, write_to=p, output_width=int(w), output_height=int(h)); '
            'cairosvg.svg2pdf(url=s, write_to=f, dpi=96)')
    return [run([sys.executable, '-c', code, source, png, pdf, w, h])]


def export(source, png, pdf, dpi, preferred):
    if len({source.resolve(), png.resolve(), pdf.resolve()}) != 3:
        raise ValueError('SVG, PNG and PDF must have distinct paths')
    if not math.isfinite(dpi) or not 0 < dpi <= 3000:
        raise ValueError('set DPI to a positive value up to 3000')
    root = read_svg(source)
    width, height = canvas_size(root)
    notes = []
    if not all(inches(root.get(key, '')) for key in ('width', 'height')):
        notes.append('verify the intended physical canvas; at least one dimension was inferred from the viewBox')
    pixels = max(1, round(width * dpi)), max(1, round(height * dpi))
    if math.prod(pixels) > 100_000_000:
        raise ValueError('raster exceeds 100 million pixels; inspect the requested size and DPI')
    available = {'inkscape': shutil.which('inkscape'), 'rsvg-convert': shutil.which('rsvg-convert'),
                 'cairosvg': importlib.util.find_spec('cairosvg')}
    engines = [k for k, value in available.items() if value and preferred in ('auto', k)]
    if not engines:
        raise ValueError('no selected SVG renderer available; install Inkscape, librsvg or CairoSVG')
    png.parent.mkdir(parents=True, exist_ok=True)
    pdf.parent.mkdir(parents=True, exist_ok=True)
    failures = {}
    with ExitStack() as stack:
        for engine in engines:
            png_temp = Path(stack.enter_context(TemporaryDirectory(dir=png.parent))) / 'figure.png'
            pdf_temp = Path(stack.enter_context(TemporaryDirectory(dir=pdf.parent))) / 'figure.pdf'
            try:
                diagnostics = render(engine, source.resolve(), png_temp, pdf_temp, dpi, pixels)
                png_info = png_metadata(png_temp)
                if any(abs(png_info[k] - dimension) > 1 for k, dimension in zip(('width_px', 'height_px'), pixels)):
                    raise ValueError(f'raster dimensions do not match the expected {pixels}')
                written_dpi = set_png_resolution(png_temp, dpi)
                png_info = png_metadata(png_temp)
                pdf_info = pdf_metadata(pdf_temp)
                if pdf_info.get('page_count', 1) != 1:
                    raise ValueError('expected a single PDF page from this SVG canvas')
                if 'page_size_pt' in pdf_info and any(abs(a - b * 72) > 0.6 for a, b in zip(pdf_info['page_size_pt'], (width, height))):
                    raise ValueError(f'PDF page {pdf_info["page_size_pt"]} does not match SVG physical size')
            except (OSError, ValueError, subprocess.TimeoutExpired) as error:
                failures[engine] = str(error)
                continue
            png_temp.replace(png)
            pdf_temp.replace(pdf)
            break
        else:
            raise ValueError('all selected SVG renderers failed: ' + json.dumps(failures, ensure_ascii=False))
    text_count = sum(tag(node) == 'text' for node in root.iter())
    layers = sum(node.get(LAYER) == 'layer' for node in root.iter())
    if text_count and not pdf_info.get('extractable_text_chars'):
        notes.append('PDF text extraction was unavailable or empty; verify label glyphs and export settings')
    if not pdf_info.get('fonts'):
        notes.append('PDF font embedding was not verified')
    elif not all(font['embedded'] for font in pdf_info['fonts']):
        notes.append('PDF has one or more unembedded fonts')
    if 'page_size_pt' not in pdf_info:
        notes.append('PDF page size has not been independently measured; install pdfinfo or PyMuPDF')
    return {'status': 'rendered', 'renderer': engine, 'renderer_diagnostics': list(filter(None, diagnostics)),
            'failed_renderers': failures, 'svg': {'path': str(source), 'sha256': digest(source),
            'size_mm': [round(value * 25.4, 5) for value in (width, height)], 'text_elements': text_count,
            'inkscape_layers': layers}, 'png': {'path': str(png), 'sha256': digest(png),
            'ppi_metadata_written': written_dpi, **png_info}, 'pdf': {'path': str(pdf), 'sha256': digest(pdf),
            **pdf_info}, 'notes': notes}


def index_svg(root):
    entries = {}

    def serialize(node, parent):
        key = node.get('id')
        if key:
            if key in entries:
                raise ValueError(f'duplicate SVG object ID {key!r}')
            entries[key] = None
        preserve = tag(node) in ('text', 'tspan', 'textPath', 'style') or bool((node.text or '').strip())
        children = [(serialize(child, key or parent), child.tail if preserve else (child.tail or '').strip())
                    for child in node]
        value = [node.tag, sorted(node.attrib.items()), node.text if preserve else (node.text or '').strip(), children]
        if key:
            entries[key] = (parent, value)
            return {'ref': key}
        return value

    shell = serialize(root, None)
    return shell, entries


def keep_common_refs(value, common):
    """Keep unaddressed content but remove added/deleted ID references from comparisons."""
    if isinstance(value, list):
        return [keep_common_refs(child, common) for child in value
                if not (isinstance(child, tuple) and isinstance(child[0], dict) and child[0].get('ref') not in common)]
    if isinstance(value, tuple):
        return tuple(keep_common_refs(child, common) for child in value)
    return value


def diff(original, edited):
    old_shell, old = index_svg(read_svg(original))
    new_shell, new = index_svg(read_svg(edited))
    common = old.keys() & new.keys()
    skipped = {k for k in common if old[k][0] != new[k][0]}
    matched = common - skipped
    changed = sorted(k for k in common if keep_common_refs(old[k][1], matched) != keep_common_refs(new[k][1], matched))
    return {'original': {'path': str(original), 'sha256': digest(original)},
            'edited': {'path': str(edited), 'sha256': digest(edited)},
            'added': sorted(new.keys() - old.keys()), 'removed': sorted(old.keys() - new.keys()),
            'modified': changed, 'reparented': sorted(skipped),
            'unaddressed_structure_changed': keep_common_refs(old_shell, matched) != keep_common_refs(new_shell, matched),
            'unchanged_id_count': len(common - set(changed) - skipped),
            'visual_equivalence_checked': False}


PAINT = re.compile(r'#[0-9a-fA-F]{3}(?:[0-9a-fA-F]{3})?\Z')
INLINE_PAINT = re.compile(
    r'(?P<label>(?:^|;)\s*(?P<property>fill|stroke)\s*:\s*)'
    r'(?P<value>#[0-9a-f]{3}(?:[0-9a-f]{3})?)(?=\s*(?:!\s*important\s*)?(?:;|$))', re.I)
VISIBLE_PAINT_ELEMENTS = {'g', 'path', 'line', 'rect', 'circle', 'ellipse', 'polyline', 'polygon', 'use', 'text', 'tspan'}


def rgb(value):
    if not isinstance(value, str) or not PAINT.fullmatch(value):
        raise ValueError('paint values must be #RGB or #RRGGBB colors')
    value = value.lower()
    return '#' + ''.join(part * 2 for part in value[1:]) if len(value) == 4 else value


def recolor_svg(original, output, recipe):
    """Change exact colors under named editable groups without altering data coordinates."""
    if len({path.resolve() for path in (original, output, recipe)}) != 3:
        raise ValueError('source SVG, recipe and edited SVG must use different paths')
    root = read_svg(original)
    index_svg(root)
    edits = json.loads(recipe.read_text(encoding='utf-8-sig'))
    if not isinstance(edits, list) or not edits:
        raise ValueError('provide a nonempty list of color edits')
    by_id = {node.get('id'): node for node in root.iter() if node.get('id')}
    parents = {child: parent for parent in root.iter() for child in parent}
    target_set = set()
    report = []
    for edit in edits:
        name = edit['id']
        candidate = by_id.get(name)
        props = edit.get('properties', ['fill', 'stroke'])
        if candidate is None or tag(candidate) not in VISIBLE_PAINT_ELEMENTS:
            raise ValueError(f'{name}: target a named visible plot object or group')
        if not isinstance(props, list) or not props or len(set(props)) != len(props) or set(props) - {'fill', 'stroke'}:
            raise ValueError(f'{name}: properties must list fill, stroke, or both')
        before, after = rgb(edit['from']), rgb(edit['to'])
        if before == after:
            raise ValueError(f'{name}: supply two different colors')
        ancestors = []
        node = candidate
        while node in parents:
            node = parents[node]
            ancestors.append(node)
        if any(tag(node) in ('defs', 'clipPath', 'mask', 'pattern', 'marker', 'symbol') for node in ancestors):
            raise ValueError(f'{name}: shared definitions and clipping shapes are not editable here')
        # Walk only paint-bearing descendants. Shared definitions and references stay intact.
        editable = [candidate]
        for node in editable:
            editable.extend(child for child in node if tag(child) in VISIBLE_PAINT_ELEMENTS)
        keys = {(node, prop) for node in editable for prop in props}
        if target_set & keys:
            raise ValueError(f'{name}: the requested target overlaps an earlier color edit')
        target_set.update(keys)
        changes = []
        for node in editable:
            for prop in props:
                value = node.get(prop, '').strip()
                if PAINT.fullmatch(value) and rgb(value) == before:
                    node.set(prop, after)
                    changes.append((node, prop))

            def replace(match):
                prop, value = match['property'].lower(), match['value']
                if prop in props and rgb(value) == before:
                    changes.append((node, 'style:' + prop))
                    return match['label'] + after
                return match[0]

            if 'style' in node.attrib:
                node.set('style', INLINE_PAINT.sub(replace, node.get('style')))
        if not changes:
            raise ValueError(f'{name}: the original color was not declared on this object or its children')
        expected = edit.get('expected_matches', len(changes))
        if type(expected) is not int or expected != len(changes):
            raise ValueError(f'{name}: expected {expected} matching declarations, found {len(changes)}')
        report.append({'id': name, 'from': before, 'to': after,
                       'declarations': [property_name for _, property_name in changes]})
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as directory:
        staged = Path(directory) / 'edited.svg'
        ET.ElementTree(root).write(staged, encoding='utf-8', xml_declaration=True)
        audit = diff(original, staged)
        if audit['added'] or audit['removed'] or audit['reparented'] or audit['unaddressed_structure_changed']:
            raise ValueError('the intended color edit would change unrelated SVG structure')
        staged.replace(output)
    audit['edited']['path'] = str(output)
    audit['color_edits'] = report
    return audit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    exporter = commands.add_parser('export')
    exporter.add_argument('svg', type=Path)
    exporter.add_argument('--png', type=Path, required=True)
    exporter.add_argument('--pdf', type=Path, required=True)
    exporter.add_argument('--dpi', type=float, required=True)
    exporter.add_argument('--renderer', choices=('auto', 'inkscape', 'rsvg-convert', 'cairosvg'), default='auto')
    comparison = commands.add_parser('diff')
    comparison.add_argument('original', type=Path)
    comparison.add_argument('edited', type=Path)
    edit = commands.add_parser('recolor')
    edit.add_argument('original', type=Path)
    edit.add_argument('recipe', type=Path)
    edit.add_argument('--svg', type=Path, required=True)
    for command in (exporter, comparison, edit):
        command.add_argument('--audit', type=Path)
    args = parser.parse_args()
    try:
        if args.action == 'export':
            report = export(args.svg, args.png, args.pdf, args.dpi, args.renderer)
        elif args.action == 'recolor':
            if args.audit and args.audit.resolve() in {path.resolve() for path in (args.original, args.recipe, args.svg)}:
                raise ValueError('write the audit to its own file')
            report = recolor_svg(args.original, args.svg, args.recipe)
        else:
            report = diff(args.original, args.edited)
        result = json.dumps(report, ensure_ascii=False, indent=2) + '\n'
        if args.audit:
            args.audit.parent.mkdir(parents=True, exist_ok=True)
            args.audit.write_text(result, encoding='utf-8')
        print(json.dumps(report, ensure_ascii=True))
    except (KeyError, TypeError, OSError, ValueError, ET.ParseError, struct.error, subprocess.TimeoutExpired) as error:
        parser.exit(2, f'figure_io: {error}\n')


if __name__ == '__main__':
    main()
