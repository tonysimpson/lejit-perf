"""
A* path finding on a generated map, as a game's unit pathing does it: a grid of terrain costs
(1 for road up to 8 for swamp) with lakes and walls you can't cross, and paths between fixed
pairs of points with 8-way moves (no cutting corners past a blocked cell), an octile distance
heuristic and a binary heap (heapq). The map comes from a fixed seed: value noise for the
terrain, then lakes, walls with gaps, and two roads.
"""

import heapq
import math
import random

import pyperf

SIZE = 192
QUERIES = 6
BLOCKED = 0
SQRT2 = math.sqrt(2.0)


class Grid:
    def __init__(self, width, height, cost):
        self.width, self.height = width, height
        self.cost = cost  # rows of terrain costs; BLOCKED is impassable

    def passable(self, x, y):
        return 0 <= x < self.width and 0 <= y < self.height and self.cost[y][x] != BLOCKED

    def neighbours(self, x, y):
        """(x, y, step cost) of each cell a unit at (x, y) can move to"""
        cost = self.cost
        here = cost[y][x]
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nx, ny = x + dx, y + dy
            if self.passable(nx, ny):
                yield nx, ny, (here + cost[ny][nx]) * 0.5
        for dx, dy in ((1, 1), (1, -1), (-1, 1), (-1, -1)):
            nx, ny = x + dx, y + dy
            if self.passable(nx, ny) and self.passable(x + dx, y) and self.passable(x, y + dy):
                yield nx, ny, (here + cost[ny][nx]) * 0.5 * SQRT2


def octile(ax, ay, bx, by):
    dx, dy = abs(ax - bx), abs(ay - by)
    return (dx + dy) + (SQRT2 - 2.0) * min(dx, dy)


def astar(grid, start, goal):
    """(cost, path) of a cheapest path from start to goal, or None; and how many cells it
    expanded"""
    gx, gy = goal
    best = {start: 0.0}
    came = {start: None}
    heap = [(octile(start[0], start[1], gx, gy), 0, start)]
    tie = 1  # FIFO among equal f, so the result never depends on comparing cells
    closed = set()
    while heap:
        f, _, cell = heapq.heappop(heap)
        if cell in closed:
            continue
        if cell == goal:
            path = []
            while cell is not None:
                path.append(cell)
                cell = came[cell]
            path.reverse()
            return best[goal], path, len(closed)
        closed.add(cell)
        g = best[cell]
        for nx, ny, step in grid.neighbours(cell[0], cell[1]):
            nxt = (nx, ny)
            ng = g + step
            if nxt not in closed and ng < best.get(nxt, math.inf):
                best[nxt] = ng
                came[nxt] = cell
                heapq.heappush(heap, (ng + octile(nx, ny, gx, gy), tie, nxt))
                tie += 1
    return None, None, len(closed)


def make_grid(seed=7):
    rnd = random.Random(seed)
    # value noise: a coarse random lattice, smoothly interpolated, two octaves
    def lattice(n):
        return [[rnd.random() for _ in range(n + 1)] for _ in range(n + 1)]

    def sample(lat, n, x, y):
        fx, fy = x * n / SIZE, y * n / SIZE
        ix, iy = int(fx), int(fy)
        tx, ty = fx - ix, fy - iy
        tx, ty = tx * tx * (3 - 2 * tx), ty * ty * (3 - 2 * ty)
        a = lat[iy][ix] + (lat[iy][ix + 1] - lat[iy][ix]) * tx
        b = lat[iy + 1][ix] + (lat[iy + 1][ix + 1] - lat[iy + 1][ix]) * tx
        return a + (b - a) * ty
    coarse, fine = lattice(6), lattice(24)
    cost = []
    for y in range(SIZE):
        row = []
        for x in range(SIZE):
            v = 0.7 * sample(coarse, 6, x, y) + 0.3 * sample(fine, 24, x, y)
            if v < 0.25:
                row.append(BLOCKED)  # a lake
            else:
                row.append(1 + int((v - 0.25) / 0.75 * 7.99))
        cost.append(row)
    # walls with gaps
    for _ in range(14):
        horizontal = rnd.random() < 0.5
        at, start = rnd.randrange(8, SIZE - 8), rnd.randrange(0, SIZE // 2)
        length = rnd.randrange(SIZE // 4, SIZE // 2)
        for i in range(start, min(SIZE, start + length)):
            if i % 23 not in (0, 1, 2):
                if horizontal:
                    cost[at][i] = BLOCKED
                else:
                    cost[i][at] = BLOCKED
    # roads: cheap, and they bridge lakes and walls
    for i in range(SIZE):
        cost[SIZE // 3][i] = 1
        cost[i][2 * SIZE // 3] = 1
    return Grid(SIZE, SIZE, cost)


def queries(grid, seed=11):
    rnd = random.Random(seed)
    out = []
    while len(out) < QUERIES:
        a = (rnd.randrange(SIZE), rnd.randrange(SIZE))
        b = (rnd.randrange(SIZE), rnd.randrange(SIZE))
        if grid.passable(*a) and grid.passable(*b) and octile(a[0], a[1], b[0], b[1]) > SIZE / 2:
            out.append((a, b))
    return out


def run(grid, pairs):
    out = []
    for a, b in pairs:
        cost, path, expanded = astar(grid, a, b)
        out.append((round(cost, 6) if cost is not None else None,
                    len(path) if path else 0, expanded))
    return out


def bench(loops, grid, pairs):
    want = run(grid, pairs)
    t = pyperf.perf_counter()
    for _ in range(loops):
        got = run(grid, pairs)
    dt = pyperf.perf_counter() - t
    assert got == want
    return dt


if __name__ == "__main__":
    runner = pyperf.Runner()
    runner.metadata['description'] = 'A* paths across a weighted grid'
    grid = make_grid()
    runner.bench_time_func('astar', bench, grid, queries(grid))
