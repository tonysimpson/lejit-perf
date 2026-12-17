"""
Voxel Space terrain rendering, the Comanche (1992) algorithm as Sebastian Macke describes it
(https://s-macke.github.io/VoxelSpace/): for each distance from near to far, a line across the
height map is projected onto the screen, and each screen column draws the part of its vertical
span not already hidden by nearer terrain (a y-buffer).

The maps are ours: a 256x256 height map made by midpoint displacement (diamond-square) from a
fixed seed, and a colour map from its height and slope, as packed 0xRRGGBB ints. A camera flies
a fixed path over them, following the ground, and one iteration renders its frames at 320x200.

- lists: the maps are lists of lists of floats and ints, and the frame a list of rows;
- numpy: the maps and the frame are numpy arrays; each distance step works on every column at
  once, and draws its spans with a mask over the whole frame.
"""

import math
import random

import pyperf

SIZE = 256  # the maps' width and height: a power of two, as they wrap
MASK = SIZE - 1
W, H = 320, 200
SKY = 0x87CEEB
FRAMES = 24
RELIEF = 0.3  # heights as rendered, per unit of the height map's 0..255
DISTANCE = 600.0
SCALE = 120.0  # screen pixels per unit of height at distance 1


def height_map(seed=1992):
    """diamond-square over a SIZE x SIZE torus, heights 0..255"""
    rnd = random.Random(seed)
    h = [[0.0] * SIZE for _ in range(SIZE)]
    step, spread = SIZE, 128.0
    while step > 1:
        half = step // 2
        for y in range(0, SIZE, step):  # squares: their centres
            for x in range(0, SIZE, step):
                a = h[y][x] + h[y][(x + step) & MASK] + h[(y + step) & MASK][x] + \
                    h[(y + step) & MASK][(x + step) & MASK]
                h[y + half][x + half] = a / 4 + rnd.uniform(-spread, spread)
        for y in range(0, SIZE, half):  # diamonds: the edges' midpoints
            for x in range((y + half) % step, SIZE, step):
                a = h[(y - half) & MASK][x] + h[(y + half) & MASK][x] + \
                    h[y][(x - half) & MASK] + h[y][(x + half) & MASK]
                h[y][x] = a / 4 + rnd.uniform(-spread, spread)
        step, spread = half, spread * 0.55
    lo = min(min(r) for r in h)
    hi = max(max(r) for r in h)
    return [[(v - lo) * 255.0 / (hi - lo) for v in r] for r in h]


PALETTE = [(0, (30, 60, 140)), (60, (50, 100, 170)), (70, (200, 190, 140)),
           (100, (70, 140, 50)), (170, (40, 100, 30)), (210, (110, 100, 90)),
           (240, (240, 240, 245)), (256, (255, 255, 255))]


def colour_map(h):
    """a colour per cell: the palette by height, darker on slopes facing away from the sun"""
    out = []
    for y in range(SIZE):
        row = []
        for x in range(SIZE):
            v = h[y][x]
            i = 0
            while PALETTE[i + 1][0] <= v:
                i += 1
            (h0, c0), (h1, c1) = PALETTE[i], PALETTE[i + 1]
            t = (v - h0) / (h1 - h0)
            slope = h[y][(x + 1) & MASK] - h[(y + 1) & MASK][x]
            shade = min(1.2, max(0.5, 1.0 + slope / 40.0))
            r, g, b = [min(255, int((a + (b_ - a) * t) * shade)) for a, b_ in zip(c0, c1)]
            row.append(r << 16 | g << 8 | b)
        out.append(row)
    return out


def terrain(h):
    """the heights as rendered"""
    return [[v * RELIEF for v in r] for r in h]


def path(t):
    """the camera for each frame over the terrain t: (x, y, heading, altitude, horizon)"""
    cams = []
    for f in range(FRAMES):
        x, y = 40.0 + 2.5 * f, 200.0 - 1.75 * f
        heading = 0.3 + 0.03 * f
        ground = t[int(y) & MASK][int(x) & MASK]
        cams.append((x, y, heading, ground + 30.0, 60.0 + f))
    return cams


def render_lists(cam, hmap, cmap):
    x, y, phi, alt, horizon = cam
    frame = [[SKY] * W for _ in range(H)]
    ybuffer = [H] * W
    sinphi, cosphi = math.sin(phi), math.cos(phi)
    z, dz = 1.0, 1.0
    while z < DISTANCE:
        # the line at distance z across the view, from its left end to its right
        plx = -cosphi * z - sinphi * z + x
        ply = sinphi * z - cosphi * z + y
        prx = cosphi * z - sinphi * z + x
        pry = -sinphi * z - cosphi * z + y
        dx = (prx - plx) / W
        dy = (pry - ply) / W
        inv = SCALE / z
        for i in range(W):
            mx = int(plx) & MASK
            my = int(ply) & MASK
            top = int((alt - hmap[my][mx]) * inv + horizon)
            if top < 0:
                top = 0
            if top < ybuffer[i]:
                c = cmap[my][mx]
                for row in range(top, ybuffer[i]):
                    frame[row][i] = c
                ybuffer[i] = top
            plx += dx
            ply += dy
        z += dz
        dz += 0.2
    return frame


def render_numpy(cam, hmap, cmap, np):
    x, y, phi, alt, horizon = cam
    frame = np.full((H, W), SKY, dtype=np.uint32)
    ybuffer = np.full(W, H, dtype=np.int64)
    rows = np.arange(H)[:, None]
    cols = np.arange(W)
    sinphi, cosphi = math.sin(phi), math.cos(phi)
    z, dz = 1.0, 1.0
    while z < DISTANCE:
        plx = -cosphi * z - sinphi * z + x
        ply = sinphi * z - cosphi * z + y
        prx = cosphi * z - sinphi * z + x
        pry = -sinphi * z - cosphi * z + y
        mx = (plx + (prx - plx) / W * cols).astype(np.int64) & MASK
        my = (ply + (pry - ply) / W * cols).astype(np.int64) & MASK
        top = ((alt - hmap[my, mx]) * (SCALE / z) + horizon).astype(np.int64)
        np.maximum(top, 0, out=top)
        new = np.minimum(top, ybuffer)
        span = (rows >= new) & (rows < ybuffer)
        if span.any():
            np.copyto(frame, np.broadcast_to(cmap[my, mx], (H, W)), where=span)
        ybuffer = new
        z += dz
        dz += 0.2
    return frame


def checksum(rows):
    s = 0
    for r in rows:
        s = (s * 31 + sum(r)) % 1000000007
    return s


def bench_lists(loops, cams, hmap, cmap):
    t = pyperf.perf_counter()
    for _ in range(loops):
        sums = [checksum(render_lists(c, hmap, cmap)) for c in cams]
    dt = pyperf.perf_counter() - t
    assert sums == [checksum(render_lists(c, hmap, cmap)) for c in cams]
    return dt


def bench_numpy(loops, cams, hmap, cmap, np):
    t = pyperf.perf_counter()
    for _ in range(loops):
        frames = [render_numpy(c, hmap, cmap, np) for c in cams]
    dt = pyperf.perf_counter() - t
    sums = [checksum(f.tolist()) for f in frames]
    assert sums == [checksum(render_numpy(c, hmap, cmap, np).tolist()) for c in cams]
    return dt


if __name__ == "__main__":
    runner = pyperf.Runner()
    runner.argparser.add_argument('what', choices=['lists', 'numpy'])
    options = runner.parse_args()
    runner.metadata['description'] = 'Voxel Space terrain rendering: ' + options.what
    hmap = height_map()
    cmap = colour_map(hmap)
    hmap = terrain(hmap)
    cams = path(hmap)
    if options.what == 'lists':
        runner.bench_time_func('voxelspace_lists', bench_lists, cams, hmap, cmap)
    else:
        import numpy
        runner.bench_time_func('voxelspace_numpy', bench_numpy, cams, numpy.array(hmap),
                               numpy.array(cmap, dtype=numpy.uint32), numpy)
