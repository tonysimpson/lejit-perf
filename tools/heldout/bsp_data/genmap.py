"""
Writes level.map for bm_bsp.py: a Quake-format .map of rooms on a grid,
joined by corridors (some with ramps), with pillars, wedges and angled walls
as non-axial brushes, and light entities. Deterministic: random.Random(SEED)
and nothing else.

    python genmap.py > level.map
"""

import random
import sys

SEED = 1996
NX, NY = 5, 4           # rooms on the grid
CELL = 512              # grid spacing
T = 16                  # wall, floor and ceiling thickness
DOOR_H = 112


def sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def prism(poly, axis, lo, hi):
    """faces (three points each) of a convex 2D polygon, in the plane of the
    other two axes, extruded along axis from lo to hi"""
    a, b = [(1, 2), (2, 0), (0, 1)][axis]

    def pt(u, v, w):
        p = [0, 0, 0]
        p[a], p[b], p[axis] = u, v, w
        return tuple(p)
    n = len(poly)
    faces = [[pt(u, v, lo) for u, v in poly[:3]], [pt(u, v, hi) for u, v in poly[:3]]]
    for i in range(n):
        (u0, v0), (u1, v1) = poly[i], poly[(i + 1) % n]
        faces.append([pt(u0, v0, lo), pt(u1, v1, lo), pt(u1, v1, hi)])
    # face each plane outward: qbsp's normal is (p0 - p1) x (p2 - p1)
    corners = [pt(u, v, w) for u, v in poly for w in (lo, hi)]
    cen = tuple(sum(c[k] for c in corners) / (2.0 * n) for k in range(3))
    out = []
    for p0, p1, p2 in faces:
        if dot(cross(sub(p0, p1), sub(p2, p1)), sub(cen, p1)) > 0:
            p0, p2 = p2, p0
        out.append((p0, p1, p2))
    return out


class Level:
    def __init__(self, rng):
        self.rng = rng
        self.brushes = []       # [(faces, texture)]
        self.lights = []        # [(x, y, z, light)]

    def brush(self, faces, tex):
        self.brushes.append((faces, tex))

    def box(self, x0, y0, z0, x1, y1, z1, tex):
        if x1 > x0 and y1 > y0 and z1 > z0:
            self.brush(prism([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], 2, z0, z1), tex)

    def write(self, out):
        out.write('// held-out level for bm_bsp.py, made by genmap.py (seed %d)\n' % SEED)
        out.write('{\n"classname" "worldspawn"\n"message" "rooms and corridors"\n')
        for i, (faces, tex) in enumerate(self.brushes):
            out.write('// brush %d\n{\n' % i)
            for f in faces:
                out.write(' '.join('( %d %d %d )' % p for p in f) + ' %s 0 0 0 1 1\n' % tex)
            out.write('}\n')
        out.write('}\n')
        for x, y, z, light in self.lights:
            out.write('{\n"classname" "light"\n"origin" "%d %d %d"\n"light" "%d"\n}\n'
                      % (x, y, z, light))


class Room:
    def __init__(self, rng, i, j):
        cx, cy = i * CELL + CELL // 2, j * CELL + CELL // 2
        w = rng.choice(range(256, 385, 32))
        d = rng.choice(range(256, 385, 32))
        # every room covers its cell's middle 160 units, where the doors go
        self.x0 = cx - 80 - rng.choice(range(0, w - 160 + 1, 16))
        self.y0 = cy - 80 - rng.choice(range(0, d - 160 + 1, 16))
        self.x1, self.y1 = self.x0 + w, self.y0 + d
        self.z0 = rng.choice([0, 0, 32, 64])
        self.z1 = self.z0 + rng.choice([176, 192, 224, 256])
        self.cx, self.cy = cx, cy
        self.doors = {}         # side -> (lo, hi) along the wall
        self.floor_tex = rng.choice(['floor_1', 'floor_2', 'floor_tile'])
        self.wall_tex = rng.choice(['wall_brick', 'wall_metal', 'wall_panel'])


def wall(level, room, side):
    """the wall on one side (xlo, xhi, ylo, yhi in names), with a doorway if
    there's a door"""
    r = room
    if side in ('w', 'e'):
        x0, x1 = (r.x0 - T, r.x0) if side == 'w' else (r.x1, r.x1 + T)
        lo, hi = r.y0 - T, r.y1 + T

        def piece(a, b, z0, z1):
            level.box(x0, a, z0, x1, b, z1, r.wall_tex)
    else:
        y0, y1 = (r.y0 - T, r.y0) if side == 's' else (r.y1, r.y1 + T)
        lo, hi = r.x0, r.x1

        def piece(a, b, z0, z1):
            level.box(a, y0, z0, b, y1, z1, r.wall_tex)
    if side not in r.doors:
        piece(lo, hi, r.z0, r.z1)
        return
    d0, d1 = r.doors[side]
    piece(lo, d0, r.z0, r.z1)
    piece(d1, hi, r.z0, r.z1)
    piece(d0, d1, r.z0 + DOOR_H, r.z1)


def room_brushes(level, r):
    rng = level.rng
    level.box(r.x0 - T, r.y0 - T, r.z0 - T, r.x1 + T, r.y1 + T, r.z0, r.floor_tex)
    level.box(r.x0 - T, r.y0 - T, r.z1, r.x1 + T, r.y1 + T, r.z1 + T, 'ceil_1')
    for side in 'wens':
        wall(level, r, side)
    w, d = r.x1 - r.x0, r.y1 - r.y0
    # octagonal pillars at some of the quarter points
    for qx, qy in [(1, 1), (3, 1), (1, 3), (3, 3)]:
        if rng.random() < 0.35:
            px, py = r.x0 + w * qx // 4, r.y0 + d * qy // 4
            s, l = rng.choice([(8, 20), (10, 24), (12, 28)])
            oct_ = [(px + l, py - s), (px + l, py + s), (px + s, py + l), (px - s, py + l),
                    (px - l, py + s), (px - l, py - s), (px - s, py - l), (px + s, py - l)]
            level.brush(prism(oct_, 2, r.z0, r.z1), 'pillar_stone')
    # angled walls across some corners
    for cx, cy, sx, sy in [(r.x0, r.y0, 1, 1), (r.x1, r.y0, -1, 1),
                           (r.x0, r.y1, 1, -1), (r.x1, r.y1, -1, -1)]:
        if rng.random() < 0.3:
            a = rng.choice([48, 64, 80])
            tri = [(cx, cy), (cx + sx * a, cy), (cx, cy + sy * a)]
            level.brush(prism(tri, 2, r.z0, r.z1), 'trim_1')
    # a diamond pillar in the middle of big rooms, or a platform with a ramp
    roll = rng.random()
    if roll < 0.3 and w >= 320 and d >= 320:
        mx, my, a = r.x0 + w // 2, r.y0 + d // 2 + 48, 20
        level.brush(prism([(mx + a, my), (mx, my + a), (mx - a, my), (mx, my - a)], 2,
                          r.z0, r.z1), 'pillar_stone')
    elif roll < 0.6:
        h = rng.choice([16, 24, 32])
        x0, x1 = r.x0 + w // 2 - 48, r.x0 + w // 2 + 48
        y0 = r.y0 + 32
        level.box(x0, y0, r.z0, x1, y0 + 48, r.z0 + h, 'floor_tile')
        # ramp up to the platform's front edge, rising along +y
        ramp = [(y0 + 48, r.z0), (y0 + 48 + 4 * h, r.z0), (y0 + 48, r.z0 + h)]
        level.brush(prism(ramp, 0, x0, x1), 'ramp_grate')
    # lights under the ceiling: one per 256 units along the long side
    lz = r.z1 - 24
    if w >= d:
        n = max(1, w // 192)
        for k in range(n):
            level.lights.append((r.x0 + w * (2 * k + 1) // (2 * n), r.y0 + d // 2, lz,
                                 rng.choice([250, 300, 300, 350])))
    else:
        n = max(1, d // 192)
        for k in range(n):
            level.lights.append((r.x0 + w // 2, r.y0 + d * (2 * k + 1) // (2 * n), lz,
                                 rng.choice([250, 300, 300, 350])))


def corridor(level, a, b, along_x):
    """a corridor from room a to room b, its east or north neighbour"""
    rng = level.rng
    width = rng.choice([64, 80, 96])
    mid = (a.cy if along_x else a.cx) + rng.choice(range(-32, 33, 16))
    d0, d1 = mid - width // 2, mid + width // 2
    if along_x:
        a.doors['e'] = b.doors['w'] = (d0, d1)
        s0, s1 = a.x1 + T, b.x0 - T
    else:
        a.doors['n'] = b.doors['s'] = (d0, d1)
        s0, s1 = a.y1 + T, b.y0 - T
    zlo, zhi = min(a.z0, b.z0), max(a.z0, b.z0)
    top = zhi + DOOR_H

    def box(u0, v0, z0, u1, v1, z1, tex):
        # u runs along the corridor, v across it
        if along_x:
            level.box(u0, v0, z0, u1, v1, z1, tex)
        else:
            level.box(v0, u0, z0, v1, u1, z1, tex)
    box(s0 - T, d0 - T, zlo - T, s1 + T, d1 + T, zlo, 'floor_2')
    box(s0 - T, d0 - T, top, s1 + T, d1 + T, top + T, 'ceil_1')
    box(s0, d0 - T, zlo, s1, d0, top, 'wall_panel')
    box(s0, d1, zlo, s1, d1 + T, top, 'wall_panel')
    if zhi > zlo:
        # a ramp up to the higher door, and a step through the high wall
        if a.z0 < b.z0:
            tri = [(s0, zlo), (s1, zlo), (s1, zhi)]
            step = (s1, s1 + T)
        else:
            tri = [(s0, zlo), (s1, zlo), (s0, zhi)]
            step = (s0 - T, s0)
        if along_x:
            # prism() takes the plane across y as (z, x)
            level.brush(prism([(z, x) for x, z in tri], 1, d0, d1), 'ramp_grate')
        else:
            level.brush(prism(tri, 0, d0, d1), 'ramp_grate')
        box(step[0], d0, zlo, step[1], d1, zhi, 'trim_1')
    u, v = (s0 + s1) // 2, mid
    level.lights.append((u, v, top - 16, 200) if along_x else (v, u, top - 16, 200))


def generate():
    rng = random.Random(SEED)
    level = Level(rng)
    rooms = [[Room(rng, i, j) for j in range(NY)] for i in range(NX)]
    # a spanning tree by random depth-first search, then a few loops
    edges = []
    seen = {(0, 0)}
    stack = [(0, 0)]
    while stack:
        i, j = stack[-1]
        nbrs = [(i + di, j + dj) for di, dj in [(1, 0), (-1, 0), (0, 1), (0, -1)]
                if 0 <= i + di < NX and 0 <= j + dj < NY and (i + di, j + dj) not in seen]
        if not nbrs:
            stack.pop()
            continue
        n = rng.choice(nbrs)
        seen.add(n)
        stack.append(n)
        edges.append(tuple(sorted([(i, j), n])))
    for _ in range(NX * NY // 4):
        i, j = rng.randrange(NX - 1), rng.randrange(NY)
        e = ((i, j), (i + 1, j))
        if e not in edges:
            edges.append(e)
    for (i0, j0), (i1, j1) in edges:
        corridor(level, rooms[i0][j0], rooms[i1][j1], i1 > i0)
    for col in rooms:
        for r in col:
            room_brushes(level, r)
    return level


if __name__ == '__main__':
    generate().write(sys.stdout)
