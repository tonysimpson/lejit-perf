import time

time.time()


class Vec3:
    def __init__(self, x, y, z):
        self.x = x
        self.y = y
        self.z = z

    def __add__(self, o):
        return Vec3(self.x + o.x, self.y + o.y, self.z + o.z)

    def __sub__(self, o):
        return Vec3(self.x - o.x, self.y - o.y, self.z - o.z)

    def __mul__(self, k):
        return Vec3(self.x * k, self.y * k, self.z * k)

    def __eq__(self, o):
        return self.x == o.x and self.y == o.y and self.z == o.z

    def __hash__(self):
        return hash((self.x, self.y, self.z))

    def __bool__(self):
        return bool(self.x or self.y or self.z)

    def __iter__(self):
        yield self.x
        yield self.y
        yield self.z

    def __len__(self):
        return 3

    def __repr__(self):
        return f'Vec3({self.x}, {self.y}, {self.z})'


STEPS = [Vec3(1, 0, 0), Vec3(-1, 0, 0), Vec3(0, 1, 0), Vec3(0, -1, 0),
         Vec3(0, 0, 1), Vec3(0, 0, -1), Vec3(0, 0, 0)]


def walk(n, seed):
    # A lattice walk: where it goes, how far it strays and where it revisits.
    pos = Vec3(0, 0, 0)
    visited = {pos}
    revisits = 0
    furthest = 0
    for i in range(n):
        seed = (seed * 75 + 74) % 65537
        step = STEPS[seed % 7]
        if not step:
            continue
        pos = pos + step * (1 + seed % 2)
        if pos in visited:
            revisits += 1
        else:
            visited.add(pos)
        x, y, z = pos
        d = abs(x) + abs(y) + abs(z)
        if d > furthest:
            furthest = d
    return pos, len(visited), revisits, furthest


def run(n, walks):
    check = 0
    last = None
    for w in range(walks):
        pos, count, revisits, furthest = walk(n, w + 1)
        check += count + revisits + furthest + sum(pos) + len(pos)
        last = pos
    return check, last


if __name__ == "__main__":
    t1 = time.time()
    check, last = run(20000, 120)
    print('check %d last %r' % (check, last))
    print(time.time() - t1)
