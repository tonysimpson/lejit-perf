"""
A small Quake-style map compiler on a procedurally generated level
(bsp_data/level.map, made by bsp_data/genmap.py).

build: parse the .map text, make each brush's face polygons by clipping a
huge square on each plane by the brush's other planes, then build a polygon
BSP tree, choosing each splitter by a cost heuristic over a sample of
candidate planes.

light: lightmaps for the tree's faces on a 16-unit luxel grid, as Quake's
light tool does: distance falloff and N.L for each light, with a shadow ray
traced front to back through the BSP tree.
"""

import math
import os

import pyperf

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'bsp_data', 'level.map')

ON_EPSILON = 0.1        # points this close to a plane are on it
NORMAL_EPSILON = 0.00001
DIST_EPSILON = 0.01
BOGUS_RANGE = 16384.0   # size of the base winding
SAMPLE = 16             # splitter candidates tried at each node
LUXEL = 16.0            # lightmap grid spacing
LIGHT_EVERY = 4         # light every LIGHT_EVERY'th face of the tree

# what every iteration must give, the same on every Python version:
# (entities, brush faces, planes, nodes, leaves, splits, depth)
BUILD_STATS = (49, 2267, 459, 1718, 1719, 721, 20)
# (luxels, sum of the lightmaps)
LIGHT_SUM = (42390, 1435648.607)


class Vec3(object):
    __slots__ = ('x', 'y', 'z')

    def __init__(self, x, y, z):
        self.x = x
        self.y = y
        self.z = z

    def __add__(self, o):
        return Vec3(self.x + o.x, self.y + o.y, self.z + o.z)

    def __sub__(self, o):
        return Vec3(self.x - o.x, self.y - o.y, self.z - o.z)

    def __mul__(self, s):
        return Vec3(self.x * s, self.y * s, self.z * s)

    def __neg__(self):
        return Vec3(-self.x, -self.y, -self.z)

    def __getitem__(self, i):
        return (self.x, self.y, self.z)[i]

    def dot(self, o):
        return self.x * o.x + self.y * o.y + self.z * o.z

    def cross(self, o):
        return Vec3(self.y * o.z - self.z * o.y,
                    self.z * o.x - self.x * o.z,
                    self.x * o.y - self.y * o.x)

    def length(self):
        return math.sqrt(self.x * self.x + self.y * self.y + self.z * self.z)

    def normalized(self):
        l = self.length()
        return Vec3(self.x / l, self.y / l, self.z / l)

    def lerp(self, o, f):
        return Vec3(self.x + (o.x - self.x) * f, self.y + (o.y - self.y) * f,
                    self.z + (o.z - self.z) * f)

    def __repr__(self):
        return 'Vec3(%g, %g, %g)' % (self.x, self.y, self.z)


AXES = (Vec3(1.0, 0.0, 0.0), Vec3(0.0, 1.0, 0.0), Vec3(0.0, 0.0, 1.0))

FRONT, BACK, ON, CROSS = 0, 1, 2, 3


class Plane(object):
    __slots__ = ('normal', 'dist', 'type')

    def __init__(self, normal, dist):
        self.normal = normal
        self.dist = dist
        # 0, 1, 2: along that axis; 3: not axial
        self.type = 3
        for i in range(3):
            if normal[i] == 1.0 or normal[i] == -1.0:
                self.type = i

    def distance(self, p):
        return self.normal.dot(p) - self.dist

    @staticmethod
    def from_points(p0, p1, p2):
        normal = (p0 - p1).cross(p2 - p1).normalized()
        return Plane(normal, p0.dot(normal))


def snap_plane(normal, dist):
    """normals within an epsilon of an axis onto it; distances within an
    epsilon of an integer onto it"""
    for i in range(3):
        if abs(normal[i] - 1.0) < NORMAL_EPSILON:
            normal = AXES[i]
            break
        if abs(normal[i] + 1.0) < NORMAL_EPSILON:
            normal = -AXES[i]
            break
    r = float(round(dist))
    if abs(dist - r) < DIST_EPSILON:
        dist = r
    return normal, dist


class PlaneTable(object):
    """the map's distinct planes, each facing its major axis' positive side;
    faces refer to them by number and side"""

    def __init__(self):
        self.planes = []
        self.buckets = {}       # int(dist) -> plane numbers

    def find(self, normal, dist):
        normal, dist = snap_plane(normal, dist)
        # the major axis' component positive
        ax = 0
        for i in (1, 2):
            if abs(normal[i]) > abs(normal[ax]):
                ax = i
        side = 0
        if normal[ax] < 0:
            normal, dist, side = -normal, -dist, 1
        key = int(math.floor(dist))
        for k in (key - 1, key, key + 1):
            for num in self.buckets.get(k, ()):
                p = self.planes[num]
                if (abs(p.dist - dist) < DIST_EPSILON
                        and abs(p.normal.x - normal.x) < NORMAL_EPSILON
                        and abs(p.normal.y - normal.y) < NORMAL_EPSILON
                        and abs(p.normal.z - normal.z) < NORMAL_EPSILON):
                    return num, side
        num = len(self.planes)
        self.planes.append(Plane(normal, dist))
        self.buckets.setdefault(key, []).append(num)
        return num, side


class Winding(object):
    __slots__ = ('points',)

    def __init__(self, points):
        self.points = points

    @staticmethod
    def base_for_plane(plane):
        """a huge square on the plane"""
        n = plane.normal
        # up is the major axis' neighbour, projected onto the plane
        ax = 0
        for i in (1, 2):
            if abs(n[i]) > abs(n[ax]):
                ax = i
        up = AXES[0] if ax == 2 else AXES[2]
        up = (up - n * up.dot(n)).normalized()
        org = n * plane.dist
        right = up.cross(n)
        up = up * BOGUS_RANGE
        right = right * BOGUS_RANGE
        return Winding([org - right + up, org + right + up,
                        org + right - up, org - right - up])

    def classify(self, plane):
        front = back = False
        for p in self.points:
            d = plane.distance(p)
            if d > ON_EPSILON:
                front = True
            elif d < -ON_EPSILON:
                back = True
        if front:
            return CROSS if back else FRONT
        return BACK if back else ON

    def split(self, plane):
        """(front, back) pieces; either may be None"""
        pts = self.points
        dists = [plane.distance(p) for p in pts]
        sides = [FRONT if d > ON_EPSILON else BACK if d < -ON_EPSILON else ON for d in dists]
        if FRONT not in sides:
            return None, self
        if BACK not in sides:
            return self, None
        front, back = [], []
        n = len(pts)
        for i in range(n):
            p, s = pts[i], sides[i]
            if s == ON:
                front.append(p)
                back.append(p)
                continue
            if s == FRONT:
                front.append(p)
            else:
                back.append(p)
            j = (i + 1) % n
            if sides[j] == ON or sides[j] == s:
                continue
            mid = p.lerp(pts[j], dists[i] / (dists[i] - dists[j]))
            front.append(mid)
            back.append(mid)
        return (Winding(front) if len(front) >= 3 else None,
                Winding(back) if len(back) >= 3 else None)

    def clip(self, plane):
        """the part behind the plane"""
        return self.split(plane)[1]

    def area(self):
        pts = self.points
        total = 0.0
        for i in range(2, len(pts)):
            total += (pts[i - 1] - pts[0]).cross(pts[i] - pts[0]).length()
        return total * 0.5

    def bounds(self):
        xs = [p.x for p in self.points]
        ys = [p.y for p in self.points]
        zs = [p.z for p in self.points]
        return (min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs))


class Face(object):
    __slots__ = ('winding', 'planenum', 'side', 'texture', 'mins', 'maxs', 'edges')

    def __init__(self, winding, planenum, side, texture):
        self.winding = winding
        self.planenum = planenum
        self.side = side
        self.texture = texture
        self.mins, self.maxs = winding.bounds()
        self.edges = None

    def contains(self, p):
        """p, on the face's plane, inside its (convex) winding; needs edges
        from make_edges"""
        for normal, dist in self.edges:
            if normal.dot(p) > dist:
                return False
        return True

    def make_edges(self, normal):
        """outward edge planes, for contains"""
        pts = self.winding.points
        edges = []
        for i in range(len(pts)):
            a, b = pts[i], pts[(i + 1) % len(pts)]
            en = (b - a).cross(normal)
            l = en.length()
            if l < 0.001:
                continue
            en = en * (1.0 / l)
            edges.append((en, en.dot(a) + ON_EPSILON))
        # the winding may wind either way round
        c = self.winding.points[0].lerp(self.winding.points[len(pts) // 2], 0.5)
        if any(en.dot(c) > d for en, d in edges):
            edges = [(-en, -d + 2 * ON_EPSILON) for en, d in edges]
        self.edges = edges


class Node(object):
    __slots__ = ('planenum', 'plane', 'faces', 'front', 'back')

    def __init__(self, planenum, plane, faces):
        self.planenum = planenum
        self.plane = plane
        self.faces = faces
        self.front = None       # None is an (empty) leaf
        self.back = None


class Brush(object):
    __slots__ = ('planes', 'textures')

    def __init__(self):
        self.planes = []
        self.textures = []


class Entity(object):
    def __init__(self):
        self.keys = {}
        self.brushes = []

    def vector(self, key):
        x, y, z = self.keys[key].split()
        return Vec3(float(x), float(y), float(z))


# ---- parsing

def parse_map(text):
    entities = []
    ent = brush = None
    for lineno, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith('//'):
            continue
        if line == '{':
            if ent is None:
                ent = Entity()
            elif brush is None:
                brush = Brush()
            else:
                raise ValueError('line %d: nested brush' % lineno)
        elif line == '}':
            if brush is not None:
                ent.brushes.append(brush)
                brush = None
            elif ent is not None:
                entities.append(ent)
                ent = None
            else:
                raise ValueError('line %d: unmatched }' % lineno)
        elif line.startswith('"'):
            parts = line.split('"')
            if len(parts) != 5 or ent is None or brush is not None:
                raise ValueError('line %d: bad key' % lineno)
            ent.keys[parts[1]] = parts[3]
        elif line.startswith('('):
            if brush is None:
                raise ValueError('line %d: plane outside a brush' % lineno)
            tok = line.split()
            pts = []
            for k in range(3):
                group = tok[k * 5:k * 5 + 5]
                if group[0] != '(' or group[4] != ')':
                    raise ValueError('line %d: bad plane' % lineno)
                pts.append(Vec3(float(group[1]), float(group[2]), float(group[3])))
            # texture name, offsets, rotation and scales follow; only the
            # name is used
            if len(tok) != 21:
                raise ValueError('line %d: bad texture' % lineno)
            brush.planes.append(Plane.from_points(pts[0], pts[1], pts[2]))
            brush.textures.append(tok[15])
        else:
            raise ValueError('line %d: unexpected %r' % (lineno, line))
    return entities


def brush_faces(brush, table):
    """each plane's face: its base winding clipped by the other planes"""
    faces = []
    planes = brush.planes
    for i, plane in enumerate(planes):
        w = Winding.base_for_plane(plane)
        for j, other in enumerate(planes):
            if j == i:
                continue
            w = w.clip(other)
            if w is None:
                break
        if w is None or w.area() < 1.0:
            continue
        num, side = table.find(plane.normal, plane.dist)
        faces.append(Face(w, num, side, brush.textures[i]))
    return faces


# ---- the tree

def classify_face(face, plane):
    if plane.type < 3:
        # axial planes face +axis: the bounds will do
        t, d = plane.type, plane.dist
        front = face.maxs[t] - d > ON_EPSILON
        back = face.mins[t] - d < -ON_EPSILON
        if front:
            return CROSS if back else FRONT
        return BACK if back else ON
    return face.winding.classify(plane)


def choose_splitter(faces, planes):
    """the plane, of a sample of the faces' planes, with the fewest splits
    and the best balance; axial planes preferred"""
    step = max(1, len(faces) // SAMPLE)
    tried = set()
    best = None
    best_cost = None
    for f in faces[::step]:
        num = f.planenum
        if num in tried:
            continue
        tried.add(num)
        plane = planes[num]
        front = back = splits = 0
        for g in faces:
            if g.planenum == num:
                continue
            s = classify_face(g, plane)
            if s == FRONT:
                front += 1
            elif s == BACK:
                back += 1
            elif s == CROSS:
                splits += 1
        cost = 8 * splits + abs(front - back)
        if plane.type == 3:
            cost += 4
        if best is None or cost < best_cost:
            best, best_cost = num, cost
    return best


class TreeStats(object):
    def __init__(self):
        self.nodes = self.leaves = self.splits = self.depth = 0


def build_tree(faces, planes, stats, depth=1):
    if not faces:
        stats.leaves += 1
        return None
    stats.nodes += 1
    if depth > stats.depth:
        stats.depth = depth
    num = choose_splitter(faces, planes)
    plane = planes[num]
    on, front, back = [], [], []
    for f in faces:
        if f.planenum == num:
            on.append(f)
            continue
        s = classify_face(f, plane)
        if s == FRONT:
            front.append(f)
        elif s == BACK:
            back.append(f)
        elif s == ON:
            on.append(f)
        else:
            fw, bw = f.winding.split(plane)
            stats.splits += 1
            if fw is not None:
                front.append(Face(fw, f.planenum, f.side, f.texture))
            if bw is not None:
                back.append(Face(bw, f.planenum, f.side, f.texture))
    node = Node(num, plane, on)
    node.front = build_tree(front, planes, stats, depth + 1)
    node.back = build_tree(back, planes, stats, depth + 1)
    return node


def compile_map(text):
    """(entities, plane table, tree, stats) from the .map text"""
    entities = parse_map(text)
    table = PlaneTable()
    faces = []
    for ent in entities:
        if ent.keys.get('classname') == 'worldspawn':
            for brush in ent.brushes:
                faces.extend(brush_faces(brush, table))
    stats = TreeStats()
    stats.input_faces = len(faces)
    tree = build_tree(faces, table.planes, stats)
    stats.planes = len(table.planes)
    return entities, table, tree, stats


def tree_faces(node, out):
    """the tree's faces, in preorder"""
    while node is not None:
        out.extend(node.faces)
        tree_faces(node.front, out)
        node = node.back
    return out


# ---- lighting

class Light(object):
    __slots__ = ('origin', 'value')

    def __init__(self, origin, value):
        self.origin = origin
        self.value = value


# Quake's texture axes: (normal, s, t) for floor, ceiling and the four walls
BASE_AXES = [
    (Vec3(0, 0, 1), Vec3(1, 0, 0), Vec3(0, -1, 0)),
    (Vec3(0, 0, -1), Vec3(1, 0, 0), Vec3(0, -1, 0)),
    (Vec3(1, 0, 0), Vec3(0, 1, 0), Vec3(0, 0, -1)),
    (Vec3(-1, 0, 0), Vec3(0, 1, 0), Vec3(0, 0, -1)),
    (Vec3(0, 1, 0), Vec3(1, 0, 0), Vec3(0, 0, -1)),
    (Vec3(0, -1, 0), Vec3(1, 0, 0), Vec3(0, 0, -1)),
]


def texture_axes(normal):
    best, best_dot = 0, 0.0
    for i, (n, s, t) in enumerate(BASE_AXES):
        d = normal.dot(n)
        if d > best_dot:
            best, best_dot = i, d
    n, s, t = BASE_AXES[best]
    return s, t, n


def trace_blocked(node, p1, p2):
    """whether a face in the tree crosses the segment p1-p2: the near side
    first, then the faces on the node at the crossing, then the far side"""
    while node is not None:
        plane = node.plane
        d1 = plane.distance(p1)
        d2 = plane.distance(p2)
        if d1 > -ON_EPSILON and d2 > -ON_EPSILON:
            node = node.front
            continue
        if d1 < ON_EPSILON and d2 < ON_EPSILON:
            node = node.back
            continue
        mid = p1.lerp(p2, d1 / (d1 - d2))
        if d1 >= 0:
            near, far = node.front, node.back
        else:
            near, far = node.back, node.front
        if trace_blocked(near, p1, mid):
            return True
        for f in node.faces:
            if f.contains(mid):
                return True
        node, p1 = far, mid
    return False


class Lightmap(object):
    __slots__ = ('face', 'width', 'height', 'samples')

    def __init__(self, face, width, height, samples):
        self.face = face
        self.width = width
        self.height = height
        self.samples = samples


def face_lights(face, normal, dist, lights):
    """the lights in reach of the face's bounds and in front of it"""
    out = []
    mins, maxs = face.mins, face.maxs
    for light in lights:
        o = light.origin
        if normal.dot(o) - dist <= 0:
            continue
        # distance from the light to the face's box
        d2 = 0.0
        for i in range(3):
            c = o[i]
            if c < mins[i]:
                d2 += (mins[i] - c) * (mins[i] - c)
            elif c > maxs[i]:
                d2 += (c - maxs[i]) * (c - maxs[i])
        if d2 < light.value * light.value:
            out.append(light)
    return out


def light_face(face, planes, lights, root):
    plane = planes[face.planenum]
    normal, dist = plane.normal, plane.dist
    if face.side:
        normal, dist = -normal, -dist
    s_axis, t_axis, major = texture_axes(normal)
    # the luxel grid's extent, in texture space
    smin = tmin = 1e30
    smax = tmax = -1e30
    for p in face.winding.points:
        s, t = p.dot(s_axis), p.dot(t_axis)
        smin, smax = min(smin, s), max(smax, s)
        tmin, tmax = min(tmin, t), max(tmax, t)
    s0, s1 = int(math.floor(smin / LUXEL)), int(math.ceil(smax / LUXEL))
    t0, t1 = int(math.floor(tmin / LUXEL)), int(math.ceil(tmax / LUXEL))
    reach = face_lights(face, normal, dist, lights)
    inv = 1.0 / normal.dot(major)
    offset = normal * 1.0      # off the surface, to miss its own plane
    samples = []
    for ti in range(t0, t1 + 1):
        for si in range(s0, s1 + 1):
            # the texture-space point, then onto the face's plane along the
            # major axis
            p = s_axis * (si * LUXEL) + t_axis * (ti * LUXEL)
            p = p + major * ((dist - normal.dot(p)) * inv) + offset
            total = 0.0
            for light in reach:
                delta = light.origin - p
                d = delta.length()
                if d >= light.value or d < 0.001:
                    continue
                angle = normal.dot(delta) / d
                if angle <= 0:
                    continue
                if trace_blocked(root, p, light.origin):
                    continue
                total += (light.value - d) * (0.5 + 0.5 * angle)
            samples.append(min(total, 255.0))
    return Lightmap(face, s1 - s0 + 1, t1 - t0 + 1, samples)


def prepare_light(text):
    """the tree, its faces to light and the lights, once"""
    entities, table, root, stats = compile_map(text)
    lights = [Light(e.vector('origin'), float(e.keys.get('light', '300')))
              for e in entities if e.keys.get('classname') == 'light']
    faces = tree_faces(root, [])
    for f in faces:
        n = table.planes[f.planenum].normal
        f.make_edges(-n if f.side else n)
    return table.planes, root, faces[::LIGHT_EVERY], lights


def light_all(planes, root, faces, lights):
    maps = [light_face(f, planes, lights, root) for f in faces]
    luxels = sum(len(m.samples) for m in maps)
    checksum = round(sum(sum(m.samples) for m in maps), 3)
    return luxels, checksum


# ---- benchmarks

def build_result(text):
    entities, table, tree, stats = compile_map(text)
    return (len(entities), stats.input_faces, stats.planes, stats.nodes, stats.leaves,
            stats.splits, stats.depth)


def bench_build(loops, text):
    t = pyperf.perf_counter()
    for _ in range(loops):
        result = build_result(text)
        if result != BUILD_STATS:
            raise AssertionError('build: %r, expected %r' % (result, BUILD_STATS))
    return pyperf.perf_counter() - t


def bench_light(loops, planes, root, faces, lights):
    t = pyperf.perf_counter()
    for _ in range(loops):
        result = light_all(planes, root, faces, lights)
        if result != LIGHT_SUM:
            raise AssertionError('light: %r, expected %r' % (result, LIGHT_SUM))
    return pyperf.perf_counter() - t


if __name__ == "__main__":
    runner = pyperf.Runner()
    runner.argparser.add_argument('what', choices=['build', 'light'])
    options = runner.parse_args()
    with open(DATA) as f:
        text = f.read()
    if options.what == 'build':
        runner.metadata['description'] = 'Quake-style map compiler: parse, windings, BSP tree'
        runner.bench_time_func('bsp_build', bench_build, text)
    else:
        runner.metadata['description'] = 'Quake-style map compiler: lightmaps with BSP shadow rays'
        runner.bench_time_func('bsp_light', bench_light, *prepare_light(text))
