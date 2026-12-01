import time

time.time()


class Node:
    def __init__(self, key, weight):
        self.key = key
        self.weight = weight
        self.left = None
        self.right = None


def insert(root, key, weight):
    node = root
    while True:
        if key < node.key:
            if node.left is None:
                node.left = Node(key, weight)
                return
            node = node.left
        else:
            if node.right is None:
                node.right = Node(key, weight)
                return
            node = node.right


def build(n, seed):
    # A fixed pseudo-random tree, so every run gives the same answer.
    seed = (seed * 75 + 74) % 65537
    root = Node(seed % 50000, 0.5)
    for i in range(n - 1):
        seed = (seed * 75 + 74) % 65537
        key = seed % 50000
        seed = (seed * 75 + 74) % 65537
        insert(root, key, seed / 65537.0)
    return root


def stats(node):
    # (count, total weight, height) of the subtree at node
    if node is None:
        return 0, 0.0, 0
    left_count, left_weight, left_height = stats(node.left)
    right_count, right_weight, right_height = stats(node.right)
    return (left_count + right_count + 1,
            left_weight + right_weight + node.weight,
            max(left_height, right_height) + 1)


def weight_between(node, low, high):
    if node is None:
        return 0.0
    if node.key < low:
        return weight_between(node.right, low, high)
    if node.key >= high:
        return weight_between(node.left, low, high)
    return (node.weight + weight_between(node.left, low, high)
            + weight_between(node.right, low, high))


def run(n, trees, walks):
    check = 0.0
    for t in range(trees):
        root = build(n, t + 1)
        for w in range(walks):
            count, weight, height = stats(root)
            low = w * 1500
            check += count + weight + height + weight_between(root, low, low + 6000)
    return check


t1 = time.time()
print('check %.6f' % run(2000, 300, 30))
print(time.time() - t1)
