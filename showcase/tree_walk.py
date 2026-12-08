import time

time.time()


class Tree:
    def __init__(self, left, value, right):
        self.left = left
        self.value = value
        self.right = right

    def __iter__(self):
        if self.left:
            yield from self.left
        yield self.value
        if self.right:
            yield from self.right


def build(values):
    n = len(values)
    if n == 0:
        return None
    i = n // 2
    return Tree(build(values[:i]), values[i], build(values[i + 1:]))


def scores(n, seed):
    # A fixed pseudo-random set of scores, so every run gives the same answer.
    out = []
    for i in range(n):
        seed = (seed * 75 + 74) % 65537
        out.append(seed % 1000)
    return out


def run(n, trees, passes):
    check = 0
    for t in range(trees):
        tree = build(scores(n, t + 1))
        for p in range(passes):
            check += sum(tree)
            check += max(tree) - min(tree)
            check += sorted(tree, reverse=True)[p % n]
            check += sum(1 for i, v in enumerate(tree) if v > i)
            check += sum(a * b for a, b in zip(tree, tree)) % 1000
            check += (p * 7) in tree
    return check


if __name__ == "__main__":
    t1 = time.time()
    print('check %d' % run(2000, 20, 40))
    print(time.time() - t1)
