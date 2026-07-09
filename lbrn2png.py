#!/usr/bin/env python3
"""
LightBurn (.lbrn2 ) to PNG converter.

Usage:
    python lbrn2png.py input.lbrn2 output.jpg
    python lbrn2png.py input.lbrn2 output.png --dpi 16
"""

import sys
import os
import re
import argparse
import math
import xml.etree.ElementTree as ET

from PIL import Image, ImageDraw, ImageChops

DEFAULT_PX_PER_MM = 12
MARGIN_MM = 4
SUPERSAMPLE = 2
BEZIER_STEPS = 18

FILL_COLOR = (40, 40, 200)
CUT_COLOR = (40, 40, 40)
BG_COLOR = (255, 255, 255)

NUM = r'(-?\d+\.?\d*(?:[eE][+-]?\d+)?)'


def parse_xform(text):
    try:
        p = list(map(float, text.strip().split()))
        if len(p) == 6:
            return p
    except Exception:
        pass
    return [1, 0, 0, 1, 0, 0]


def compose(parent, child):
    pa, pb, pc, pd, ptx, pty = parent
    ca, cb, cc, cd, ctx, cty = child
    return [
        pa*ca + pc*cb, pb*ca + pd*cb,
        pa*cc + pc*cd, pb*cc + pd*cd,
        pa*ctx + pc*cty + ptx, pb*ctx + pd*cty + pty,
    ]


def tpt(mat, x, y):
    a, b, c, d, tx, ty = mat
    return a*x + c*y + tx, b*x + d*y + ty


def mat_scale(mat):
    a, b, c, d = mat[0], mat[1], mat[2], mat[3]
    return math.sqrt(abs(a*d - b*c))


def parse_cut_settings(root):
    settings = {}
    for cs in root.findall('CutSetting'):
        cs_type = cs.get('type', 'Cut')
        idx_el = cs.find('index')
        idx = idx_el.get('Value') if idx_el is not None else '0'
        settings[idx] = {'type': cs_type}
    return settings


def layer_mode(cut_settings, cut_index):
    info = cut_settings.get(str(cut_index))
    if info and info.get('type') == 'Tool':
        return 'tool'   # T1/T2: counted in bounds, never drawn
    if info and info.get('type') == 'Scan':
        return 'fill'
    return 'cut'


def parse_vert_list(text):
    verts = []
    if not text:
        return verts
    for token in text.strip().split('V'):
        token = token.strip()
        if not token:
            continue
        main = re.split(r'c0x|c0y|c1x|c1y', token)[0].strip()
        coords = main.split()
        if len(coords) < 2:
            continue
        try:
            px, py = float(coords[0]), float(coords[1])
        except ValueError:
            continue

        c0x = re.search(r'c0x' + NUM, token)
        c0y = re.search(r'c0y' + NUM, token)
        c1x = re.search(r'c1x' + NUM, token)
        c1y = re.search(r'c1y' + NUM, token)

        c0 = (float(c0x.group(1)), float(c0y.group(1))) if (c0x and c0y) else (px, py)
        c1 = (float(c1x.group(1)), float(c1y.group(1))) if (c1x and c1y) else (px, py)

        verts.append({'pt': (px, py), 'c0': c0, 'c1': c1})
    return verts


def parse_prim_list(text):
    prims = []
    if not text:
        return prims
    for m in re.finditer(r'([BL])\s*(\d+)\s+(\d+)', text):
        prims.append((m.group(1), int(m.group(2)), int(m.group(3))))
    return prims


def cubic_bezier(p0, p1, p2, p3, steps=BEZIER_STEPS):
    pts = []
    for i in range(steps + 1):
        t = i / steps
        mt = 1 - t
        x = mt**3*p0[0] + 3*mt**2*t*p1[0] + 3*mt*t**2*p2[0] + t**3*p3[0]
        y = mt**3*p0[1] + 3*mt**2*t*p1[1] + 3*mt*t**2*p2[1] + t**3*p3[1]
        pts.append((x, y))
    return pts


def build_subpaths(verts, prims):
    subpaths = []
    if not prims:
        if len(verts) >= 2:
            poly = [verts[0]['pt']]
            n = len(verts)
            for i in range(n):
                v0 = verts[i]
                v1 = verts[(i + 1) % n]
                poly.extend(cubic_bezier(v0['pt'], v0['c0'], v1['c1'], v1['pt'])[1:])
            subpaths.append(poly)
        return subpaths

    current = []
    prev_end = None
    for kind, i, j in prims:
        if i >= len(verts) or j >= len(verts):
            continue
        v0, v1 = verts[i], verts[j]
        p0, p3 = v0['pt'], v1['pt']
        if prev_end != i:
            if len(current) >= 2:
                subpaths.append(current)
            current = [p0]
        if kind == 'B':
            current.extend(cubic_bezier(p0, v0['c0'], v1['c1'], p3)[1:])
        else:
            current.append(p3)
        prev_end = j
    if len(current) >= 2:
        subpaths.append(current)
    return subpaths


def add_path(element, world_mat, mode, shapes):
    vert_el = element.find('VertList')
    prim_el = element.find('PrimList')
    if vert_el is None or not vert_el.text:
        return
    verts = parse_vert_list(vert_el.text)
    prims = parse_prim_list(prim_el.text) if (prim_el is not None and prim_el.text) else []
    sps = [[tpt(world_mat, x, y) for x, y in sp] for sp in build_subpaths(verts, prims)]
    if sps:
        shapes.append({'kind': 'subpaths', 'subpaths': sps, 'mode': mode})


def collect(element, cut_settings, world_mat, shapes):
    xf = element.find('XForm')
    local = parse_xform(xf.text) if xf is not None else [1, 0, 0, 1, 0, 0]
    cur = compose(world_mat, local)
    stype = element.get('Type', '')
    cut_index = element.get('CutIndex', '0')
    mode = layer_mode(cut_settings, cut_index)

    if stype == 'Group':
        ch = element.find('Children')
        if ch is not None:
            for c in ch:
                collect(c, cut_settings, cur, shapes)

    elif stype == 'Ellipse':
        cx = float(element.get('Cx', element.get('cx', 0)))
        cy = float(element.get('Cy', element.get('cy', 0)))
        rx = float(element.get('Rx', element.get('rx', 1)))
        ry = float(element.get('Ry', element.get('ry', rx)))
        wcx, wcy = tpt(cur, cx, cy)
        s = mat_scale(cur)
        shapes.append({'kind': 'ellipse', 'cx': wcx, 'cy': wcy,
                        'rx': rx*s, 'ry': ry*s, 'mode': mode})

    elif stype == 'Path':
        add_path(element, cur, mode, shapes)

    elif stype == 'Text':
        backup = element.find('BackupPath')
        if backup is not None:
            bxf = backup.find('XForm')
            # BackupPath XForm is in the parent's coordinate space (mirrors the
            # Text's own XForm), so compose with the parent world matrix, not cur
            blocal = parse_xform(bxf.text) if bxf is not None else local
            bmode = layer_mode(cut_settings, backup.get('CutIndex', cut_index))
            add_path(backup, compose(world_mat, blocal), bmode, shapes)

    elif stype == 'Rect':
        w = float(element.get('W', element.get('w', 1)))
        h = float(element.get('H', element.get('h', 1)))
        # lbrn2 rects are centered on their XForm origin
        x = float(element.get('X', element.get('x', -w/2)))
        y = float(element.get('Y', element.get('y', -h/2)))
        corners = [(x, y), (x+w, y), (x+w, y+h), (x, y+h), (x, y)]
        shapes.append({'kind': 'subpaths',
                        'subpaths': [[tpt(cur, px, py) for px, py in corners]],
                        'mode': mode})

    elif stype == 'Line':
        x1 = float(element.get('x1', 0)); y1 = float(element.get('y1', 0))
        x2 = float(element.get('x2', 0)); y2 = float(element.get('y2', 0))
        shapes.append({'kind': 'subpaths',
                        'subpaths': [[tpt(cur, x1, y1), tpt(cur, x2, y2)]],
                        'mode': mode})


def parse_lbrn2(filepath):
    tree = ET.parse(filepath)
    root = tree.getroot()
    cut_settings = parse_cut_settings(root)
    shapes = []
    identity = [1, 0, 0, 1, 0, 0]
    for child in root:
        if child.get('Type') in ('Group', 'Path', 'Ellipse', 'Rect', 'Line', 'Text'):
            collect(child, cut_settings, identity, shapes)
    return shapes


def render(shapes, output_path, px_per_mm=DEFAULT_PX_PER_MM,
           margin_mm=MARGIN_MM, supersample=SUPERSAMPLE):
    xs, ys = [], []
    for s in shapes:
        if s['kind'] == 'subpaths':
            for sp in s['subpaths']:
                for x, y in sp:
                    xs.append(x); ys.append(y)
        elif s['kind'] == 'ellipse':
            xs += [s['cx']-s['rx'], s['cx']+s['rx']]
            ys += [s['cy']-s['ry'], s['cy']+s['ry']]
    if not xs:
        print("No data to render."); sys.exit(1)

    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)

    ss = max(1, int(supersample))
    W = max(int((max_x - min_x + 2*margin_mm) * px_per_mm), 50)
    H = max(int((max_y - min_y + 2*margin_mm) * px_per_mm), 50)
    Ws, Hs = W*ss, H*ss

    def X(x): return (x - min_x + margin_mm) * px_per_mm * ss
    def Y(y): return Hs - (y - min_y + margin_mm) * px_per_mm * ss

    fill_mask = Image.new('1', (Ws, Hs), 0)
    for s in shapes:
        if s['mode'] != 'fill' or s['kind'] != 'subpaths':
            continue
        for sp in s['subpaths']:
            if len(sp) < 3:
                continue
            pts = [(X(x), Y(y)) for x, y in sp]
            bx0 = int(min(p[0] for p in pts)); bx1 = int(max(p[0] for p in pts)) + 1
            by0 = int(min(p[1] for p in pts)); by1 = int(max(p[1] for p in pts)) + 1
            bx0 = max(0, bx0); by0 = max(0, by0)
            bx1 = min(Ws, bx1); by1 = min(Hs, by1)
            bw, bh = bx1 - bx0, by1 - by0
            if bw <= 0 or bh <= 0:
                continue
            cell = Image.new('1', (bw, bh), 0)
            ImageDraw.Draw(cell).polygon([(px-bx0, py-by0) for px, py in pts], fill=1)
            region = fill_mask.crop((bx0, by0, bx1, by1))
            region = ImageChops.logical_xor(region, cell)
            fill_mask.paste(region, (bx0, by0))

    img = Image.new('RGB', (Ws, Hs), BG_COLOR)
    fill_layer = Image.new('RGB', (Ws, Hs), FILL_COLOR)
    img.paste(fill_layer, (0, 0), fill_mask)

    draw = ImageDraw.Draw(img)
    lw = max(int(0.13 * px_per_mm * ss), 1)
    for s in shapes:
        if s['mode'] != 'cut':
            continue
        if s['kind'] == 'subpaths':
            for sp in s['subpaths']:
                if len(sp) >= 2:
                    draw.line([(X(x), Y(y)) for x, y in sp],
                              fill=CUT_COLOR, width=lw, joint='curve')
        elif s['kind'] == 'ellipse':
            cx, cy = X(s['cx']), Y(s['cy'])
            rx, ry = s['rx']*px_per_mm*ss, s['ry']*px_per_mm*ss
            draw.ellipse([cx-rx, cy-ry, cx+rx, cy+ry], outline=CUT_COLOR, width=lw)

    if ss > 1:
        img = img.resize((W, H), Image.LANCZOS)

    out_lower = output_path.lower()
    if out_lower.endswith('.png'):
        img.save(output_path, 'PNG')
    else:
        img.save(output_path, 'JPEG', quality=92)
    print(f"Saved: {output_path}  ({W}x{H} px)")


def main():
    ap = argparse.ArgumentParser(description='LightBurn .lbrn2 -> JPEG/PNG converter (engraving = fill)')
    ap.add_argument('input',  help='Input file (.lbrn2 / .lbrn)')
    ap.add_argument('output', nargs='?', default=None,
                    help='Output file (.jpg / .png); default: input file next to it with .png extension')
    ap.add_argument('--dpi', type=int, default=DEFAULT_PX_PER_MM,
                    help=f'Pixels per mm (default {DEFAULT_PX_PER_MM})')
    ap.add_argument('--margin', type=float, default=MARGIN_MM,
                    help=f'Margin in mm (default {MARGIN_MM})')
    ap.add_argument('--supersample', type=int, default=SUPERSAMPLE,
                    help=f'Supersampling 1-3 (default {SUPERSAMPLE}); '
                         f'1 = fastest, 2-3 = smoother edges')
    args = ap.parse_args()

    output = args.output
    if output is None:
        output = os.path.splitext(args.input)[0] + '.png'

    print(f"Loading: {args.input}")
    shapes = parse_lbrn2(args.input)
    print(f"Shapes found: {len(shapes)}")
    render(shapes, output, px_per_mm=args.dpi,
           margin_mm=args.margin, supersample=args.supersample)


if __name__ == '__main__':
    main()
