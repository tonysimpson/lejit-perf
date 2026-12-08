import time

time.time()


class Cell:
    def __init__(self, x, y):
        self.x = x
        self.y = y

    def __eq__(self, other):
        return self.x == other.x and self.y == other.y

    def __hash__(self):
        return self.x * 1000 + self.y

    def neighbours(self, size):
        x = self.x
        y = self.y
        if x > 0:
            yield Cell(x - 1, y)
        if x < size - 1:
            yield Cell(x + 1, y)
        if y > 0:
            yield Cell(x, y - 1)
        if y < size - 1:
            yield Cell(x, y + 1)


def make_walls(size, seed):
    # A fixed pseudo-random maze, so every run gives the same answer.
    walls = set()
    for i in range(size * size // 4):
        seed = (seed * 75 + 74) % 65537
        x = seed % size
        seed = (seed * 75 + 74) % 65537
        y = seed % size
        walls.add(Cell(x, y))
    walls.discard(Cell(0, 0))
    return walls


def distances(size, walls, start):
    # Breadth-first search: how far each reachable cell is from start.
    seen = {start}
    frontier = [start]
    depth = 0
    total = 0
    while frontier:
        depth += 1
        following = []
        for cell in frontier:
            for n in cell.neighbours(size):
                if n not in walls and n not in seen:
                    seen.add(n)
                    following.append(n)
                    total += depth
        frontier = following
    return len(seen), total


def run(size, mazes, searches):
    check = 0
    for m in range(mazes):
        walls = make_walls(size, m + 1)
        for s in range(searches):
            start = Cell(s % 3, 0)
            if start in walls:
                start = Cell(0, 0)
            count, total = distances(size, walls, start)
            check += count + total
    return check


if __name__ == "__main__":
    t1 = time.time()
    print('check %d' % run(60, 10, 50))
    print(time.time() - t1)
