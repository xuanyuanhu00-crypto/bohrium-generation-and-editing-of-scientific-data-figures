"""Check an SVG revision against an intended object list and rendered change regions."""
import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
from xml.dom import Node, minidom
from xml.parsers.expat import ExpatError

from figure_io import read_svg, tag, export, diff, digest


def portable(svg):
    root = read_svg(svg)
    for node in root.iter():
        data = [value for name, value in node.attrib.items() if name.split('}')[-1] in ('href', 'base')]
        if tag(node) in ('script','foreignObject'):
            raise ValueError('use a static working copy of the source')
        css = ' '.join(node.attrib.values()) + (' ' + (node.text or '') if tag(node)=='style' else '')
        data.extend(v.strip(' \t"\'') for v in re.findall(r'url\(([^)]+)\)', css, flags=re.I))
        if any(value and not value.startswith(('#','data:image/')) for value in data):
            raise ValueError('linked resource requires a self-contained working SVG')
    return root


def change(source, destination, owner, before, after):
    if not before.strip() or not after.strip() or before==after or '\n' in after:
        raise ValueError('supply a distinct nonempty single-line label revision')
    doc = minidom.parseString(source.read_bytes())
    hits = [n for n in doc.getElementsByTagName('*') if n.getAttribute('id') == owner]
    if len(hits)!=1:
        raise ValueError('use one unique SVG object ID')
    matches = []
    def visit(node):
        for c in node.childNodes:
            if c.nodeType==Node.ELEMENT_NODE and not c.hasAttribute('id'):
                visit(c)
            if (c.nodeType in (Node.TEXT_NODE,Node.CDATA_SECTION_NODE)
                    and node.localName in ('text','tspan','textPath') and before in c.data):
                matches.append(c)
    visit(hits[0])
    if len(matches)!=1 or matches[0].data.find(before)!=matches[0].data.rfind(before):
        raise ValueError('one exact occurrence in one live text run is required. Check nested IDs or use --candidate')
    text = matches[0]
    text.data = text.data.replace(before,after,1)
    destination.write_bytes(doc.toxml(encoding='utf-8'))


def raster(path):
    raw = subprocess.check_output(['pdftoppm','-singlefile','-scale-to','1400',str(path.resolve())],
                                  timeout=50,stderr=subprocess.PIPE)
    header = re.match(rb'P6\s+(\d+)\s+(\d+)\s+255\r?\n',raw)
    if not header:
        raise ValueError('unexpected RGB preview format')
    w,h = map(int,header.groups())
    image = raw[header.end():]
    if len(image) != w*h*3:
        raise ValueError('truncated RGB preview')
    return w,h,image


def rgb_png(path):
    """Fallback for non-interlaced eight-bit RGB/RGBA exports made by the SVG renderer."""
    import struct, zlib
    stream = path.read_bytes()
    if stream[:8] != b'\x89PNG\r\n\x1a\n':
        raise ValueError('invalid PNG preview')
    pos = 8
    blocks = []
    while pos + 12 <= len(stream):
        n, kind = struct.unpack_from('>I4s', stream, pos)
        data = stream[pos+8:pos+8+n]
        if kind == b'IHDR':
            w,h,bits,mode,compression,filters,interlace = struct.unpack('>IIBBBBB',data)
            if bits != 8 or mode not in (2,6) or interlace or w*h>12000000:
                raise ValueError('use Pillow for this PNG mode or image size')
            stride = 3 if mode==2 else 4
        if kind == b'IDAT':
            blocks.append(data)
        pos += 12+n
        if kind==b'IEND':
            break
    width = stride*w
    raw = zlib.decompress(b''.join(blocks))
    if len(raw)!=(width+1)*h:
        raise ValueError('truncated PNG scanline')
    up = bytearray(width)
    rgb=bytearray()
    for offset in range(0,len(raw),width+1):
        kind=raw[offset]
        row=bytearray(raw[offset+1:offset+width+1])
        if kind>4:
            raise ValueError('unsupported PNG scanline filter')
        if kind:
            for i,val in enumerate(row):
                a = row[i-stride] if i>=stride else 0
                b = up[i]
                if kind==1:
                    pred=a
                elif kind==2:
                    pred=b
                elif kind==3:
                    pred=(a+b)//2
                else:
                    c=up[i-stride] if i>=stride else 0
                    pa,pb,pc=abs(b-c),abs(a-c),abs(a+b-2*c)
                    pred=a if pa<=pb and pa<=pc else b if pb<=pc else c
                row[i]=(val+pred)&255
        up=row
        if stride==3:
            rgb.extend(row)
        else:
            for i in range(0,width,4):
                alpha=row[i+3]
                rgb.extend((v*alpha+255*(255-alpha)+127)//255 for v in row[i:i+3])
    return w,h,bytes(rgb)


def pixels(folder, regions):
    renderer = 'PDF via pdftoppm'
    try:
        a,b = [raster(folder/(version+'.pdf')) for version in ('original','edited')]
    except (OSError,ValueError,subprocess.SubprocessError):
        renderer='PNG, white background'
        def load(name):
            path=folder/(name+'.png')
            try:
                from PIL import Image
            except ImportError:
                return rgb_png(path)
            with Image.open(path) as im:
                rgba=im.convert('RGBA')
                white=Image.new('RGB',im.size,'white')
                white.paste(rgba,mask=rgba.getchannel('A'))
                return (*im.size,white.tobytes())
        try:
            a,b=load('original'),load('edited')
        except (OSError,ValueError) as error:
            return dict(status='unavailable',reason=str(error))
    if a[:2]!=b[:2]:
        return {'status':'different canvas sizes'}
    w,h,before=a
    after=b[2]
    bounds=[w,h,-1,-1]
    outside=changed=0
    for y in range(h):
        start=3*w*y
        end=start+3*w
        if before[start:end]==after[start:end]:
            continue
        for i in range(start,end,3):
            if before[i:i+3]==after[i:i+3]:
                continue
            x=(i-start)//3
            changed+=1
            if not any(l*w<=x+0.5<r*w and t*h<=y+0.5<d*h for l,t,r,d in regions):
                outside+=1
            bounds=[min(bounds[0],x),min(bounds[1],y),max(bounds[2],x+1),max(bounds[3],y+1)]
    return dict(status='checked' if changed and not outside else 'review',renderer=renderer,
                size_px=[w,h],changed_pixels=changed,outside_pixels=outside,bounds_px=bounds if changed else None)


def inspect(args):
    source=args.original.resolve()
    portable(source)
    if not args.evidence.strip() or any(not key.strip() for key in args.ids):
        raise ValueError('give the actual work-order locator and nonempty object IDs')
    if any(not(0<=l<r<=1 and 0<=t<b<=1) for l,t,r,b in args.region):
        raise ValueError('regions need top-left fractions left top right bottom')
    if args.candidate:
        portable(args.candidate)
        if args.candidate.resolve()==source:
            raise ValueError('keep the original separate')
    elif len(set(args.ids))!=1:
        raise ValueError('one ID for direct editing. Use --candidate for a multi-object revision')
    out=args.out.resolve()
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise ValueError('choose a fresh working directory for each revision')
    out.mkdir(parents=True,exist_ok=True)
    edited=out/'edited.svg'
    checksum=digest(source)
    if args.candidate:
        shutil.copyfile(args.candidate,edited)
    else:
        change(source,edited,args.ids[0],*args.replace)
    delta=diff(source,edited)
    problems=[]
    if (set(delta['modified'])!=set(args.ids) or delta['added'] or delta['removed']
            or delta['reparented'] or delta['unaddressed_structure_changed']):
        problems.append('changed IDs or drawing structure differ from the declared local edit')
    before=export(source,out/'original.png',out/'original.pdf',args.dpi,'auto')
    after=export(edited,out/'edited.png',out/'edited.pdf',args.dpi,before['renderer'])
    visual=pixels(out,args.region)
    if visual['status']!='checked':
        problems.append('no visible change, changes outside the allowed area, or raster comparison unavailable')
    if checksum!=digest(source) or after['svg']['sha256']!=digest(edited):
        raise ValueError('a source changed during rendering')
    if before['svg']['size_mm'] != after['svg']['size_mm']:
        problems.append('physical size changed')
    return dict(status='review' if problems else 'checked',scope=args.ids,allowed_regions=args.region,
                evidence=args.evidence,replacement=args.replace,difference=delta,rendered_change=visual,
                original_export=before,edited_export=after,problems=problems,
                manual_review=['Check legibility, new collisions inside the allowed area and scientific accuracy',
                               'Confirm any export notes and update the external content map'])


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('original',type=Path)
    p.add_argument('--id',dest='ids',action='append',required=True)
    mode=p.add_mutually_exclusive_group(required=True)
    mode.add_argument('--candidate',type=Path)
    mode.add_argument('--replace',nargs=2,metavar=('OLD','NEW'))
    p.add_argument('--region',nargs=4,type=float,action='append',required=True)
    p.add_argument('--evidence',required=True)
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--dpi',type=int,default=300)
    args=p.parse_args()
    try:
        report=inspect(args)
        (args.out/'revision.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        print(json.dumps(dict(status=report['status'],modified=report['difference']['modified'],
                              pixels=report['rendered_change'])))
        if report['status']!='checked':
            p.exit(2,'Keep this draft for review. Inspect revision.json before delivery.\n')
    except (OSError,ValueError,ExpatError,subprocess.SubprocessError,SyntaxError) as error:
        p.exit(2,f'edit_proof: {error}\n')


if __name__=='__main__':
    main()
