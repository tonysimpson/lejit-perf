import time

time.time()


class Vec:
    def __init__(self, x, y):
        self.x = x
        self.y = y

    def __add__(self, o):
        return Vec(self.x + o.x, self.y + o.y)

    def __sub__(self, o):
        return Vec(self.x - o.x, self.y - o.y)

    def __mul__(self, k):
        return Vec(self.x * k, self.y * k)

    def __repr__(self):
        return f'Vec({self.x:.6f}, {self.y:.6f})'


class Particle:
    def __init__(self, pos, vel):
        self.pos = pos
        self.vel = vel


def make_particles(n):
    # A fixed pseudo-random start, so every run gives the same answer.
    seed = 12345
    ps = []
    for i in range(n):
        seed = (seed * 1103515245 + 12345) % 2147483648
        x = seed / 2147483648.0
        seed = (seed * 1103515245 + 12345) % 2147483648
        y = seed / 2147483648.0
        ps.append(Particle(Vec(x, y), Vec(0.0, 0.0)))
    return ps


def close_pairs(ps, r2):
    n = len(ps)
    for i in range(n):
        a = ps[i]
        for j in range(i + 1, n):
            b = ps[j]
            d = b.pos - a.pos
            if d.x * d.x + d.y * d.y < r2:
                yield a, b, d


def step(ps, dt):
    for a, b, d in close_pairs(ps, 0.01):
        a.vel = a.vel - d * dt
        b.vel = b.vel + d * dt
    for p in ps:
        p.pos = p.pos + p.vel * dt
        # Bounce off the walls of the unit box.
        if p.pos.x < 0.0 or p.pos.x > 1.0:
            p.vel = Vec(-p.vel.x, p.vel.y)
        if p.pos.y < 0.0 or p.pos.y > 1.0:
            p.vel = Vec(p.vel.x, -p.vel.y)


def energy(ps):
    e = 0.0
    for p in ps:
        e += p.vel.x * p.vel.x + p.vel.y * p.vel.y
    return e


def run(n, steps):
    ps = make_particles(n)
    for s in range(steps):
        step(ps, 0.01)
    return ps


t1 = time.time()
ps = run(500, 200)
print('energy', energy(ps))
print('first', ps[0].pos)
print(time.time() - t1)
