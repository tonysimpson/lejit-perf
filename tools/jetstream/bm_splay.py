"""
Splay tree churn: a tree of 8000 nodes keyed by random floats, each holding a depth-5 payload
tree of dicts and lists; an iteration replaces 4000 nodes (insert a new unique key, then remove
the greatest key below it), which is allocation and pointer-rewiring heavy.

Python port of JetStream 3's splay (workloads/Octane/splay.js), originally from the V8
project's Octane suite (V8 authors, Apple); licence in licenses/splay.txt
"""
import sys

import pyperf

# Configuration.
kSplayTreeSize = 8000
kSplayTreeModifications = 80
kSplayTreePayloadDepth = 5

M32 = 0xffffffff
INITIAL_SEED = 49734321


class DeterministicRandom:
    """JetStream's Math.random for deterministicRandom benchmarks (Robert Jenkins' 32 bit
    integer hash), reset to the same seed before each iteration"""

    def __init__(self):
        self.seed = INITIAL_SEED

    def reset(self):
        self.seed = INITIAL_SEED

    def random(self):
        # JS works in int32, but only the low 32 bits ever matter, so uint32 here
        seed = self.seed
        seed = (seed + 0x7ed55d16 + (seed << 12)) & M32
        seed = (seed ^ 0xc761c23c) ^ (seed >> 19)
        seed = ((seed + 0x165667b1) + (seed << 5)) & M32
        seed = ((seed + 0xd3a2646c) ^ (seed << 9)) & M32
        seed = ((seed + 0xfd7046c5) + (seed << 3)) & M32
        seed = (seed ^ 0xb55a4f09) ^ (seed >> 16)
        self.seed = seed
        return seed / 4294967296.0


rng = DeterministicRandom()
splayTree = None
splaySampleTimeStart = 0.0
splaySamples = []


def now():
    return pyperf.perf_counter() * 1000.0


def GeneratePayloadTree(depth, tag):
    if depth == 0:
        return {
            'array': [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
            'string': 'String for key ' + tag + ' in leaf node',
        }
    else:
        return {
            'left': GeneratePayloadTree(depth - 1, tag),
            'right': GeneratePayloadTree(depth - 1, tag),
        }


def GenerateKey():
    return rng.random()


def SplayUpdateStats(time):
    global splaySampleTimeStart
    pause = time - splaySampleTimeStart
    splaySampleTimeStart = time
    splaySamples.append(pause)


def InsertNewNode():
    # Insert new node with a unique key.
    key = GenerateKey()
    while splayTree.find(key) is not None:
        key = GenerateKey()
    payload = GeneratePayloadTree(kSplayTreePayloadDepth, repr(key))
    splayTree.insert(key, payload)
    return key


def SplaySetup():
    global splayTree, splaySampleTimeStart
    splayTree = SplayTree()
    splaySampleTimeStart = now()
    for i in range(kSplayTreeSize):
        InsertNewNode()
        if (i + 1) % 20 == 19:
            SplayUpdateStats(now())


def SplayCheck():
    """SplayTearDown's checks, without tearing down: right size, sorted unique keys"""
    keys = splayTree.exportKeys()
    assert len(keys) == kSplayTreeSize, "Splay tree has wrong size"
    for i in range(len(keys) - 1):
        assert keys[i] < keys[i + 1], "Splay tree not sorted"
    return keys


def SplayRun():
    # Replace a few nodes in the splay tree.
    for i in range(kSplayTreeModifications):
        key = InsertNewNode()
        greatest = splayTree.findGreatestLessThan(key)
        if greatest is None:
            splayTree.remove(key)
        else:
            splayTree.remove(greatest.key)
    SplayUpdateStats(now())


class Node:
    __slots__ = ('key', 'value', 'left', 'right')

    def __init__(self, key, value):
        self.key = key
        self.value = value
        self.left = None
        self.right = None

    def traverse_(self, f):
        """in-order traversal of the subtree starting here"""
        current = self
        while current:
            left = current.left
            if left:
                left.traverse_(f)
            f(current)
            current = current.right


class SplayTree:
    """A self-balancing binary search tree where recently accessed elements are quick to
    access again; top-down splaying as in Sleator and Tarjan's "Self-adjusting Binary Search
    Trees"."""

    def __init__(self):
        self.root_ = None

    def isEmpty(self):
        return not self.root_

    def insert(self, key, value):
        """insert key -> value unless key is present; it becomes the root"""
        if self.isEmpty():
            self.root_ = Node(key, value)
            return
        self.splay_(key)
        if self.root_.key == key:
            return
        node = Node(key, value)
        if key > self.root_.key:
            node.left = self.root_
            node.right = self.root_.right
            self.root_.right = None
        else:
            node.right = self.root_
            node.left = self.root_.left
            self.root_.left = None
        self.root_ = node

    def remove(self, key):
        """remove and return key's node; raise if it's missing"""
        if self.isEmpty():
            raise KeyError('Key not found: %r' % key)
        self.splay_(key)
        if self.root_.key != key:
            raise KeyError('Key not found: %r' % key)
        removed = self.root_
        if not self.root_.left:
            self.root_ = self.root_.right
        else:
            right = self.root_.right
            self.root_ = self.root_.left
            # Splay to make sure that the new root has an empty right child.
            self.splay_(key)
            self.root_.right = right
        return removed

    def find(self, key):
        if self.isEmpty():
            return None
        self.splay_(key)
        return self.root_ if self.root_.key == key else None

    def findMax(self, opt_startNode=None):
        if self.isEmpty():
            return None
        current = opt_startNode or self.root_
        while current.right:
            current = current.right
        return current

    def findGreatestLessThan(self, key):
        """the node with the greatest key less than key, or None"""
        if self.isEmpty():
            return None
        self.splay_(key)
        if self.root_.key < key:
            return self.root_
        elif self.root_.left:
            return self.findMax(self.root_.left)
        else:
            return None

    def exportKeys(self):
        result = []
        if not self.isEmpty():
            self.root_.traverse_(lambda node: result.append(node.key))
        return result

    def splay_(self, key):
        """move key's node, or the last node on its search path, to the root"""
        if self.isEmpty():
            return
        # The dummy's right child holds the L tree, its left child the R tree, so left and
        # right are always nodes.
        dummy = left = right = Node(None, None)
        current = self.root_
        while True:
            if key < current.key:
                if not current.left:
                    break
                if key < current.left.key:
                    # Rotate right.
                    tmp = current.left
                    current.left = tmp.right
                    tmp.right = current
                    current = tmp
                    if not current.left:
                        break
                # Link right.
                right.left = current
                right = current
                current = current.left
            elif key > current.key:
                if not current.right:
                    break
                if key > current.right.key:
                    # Rotate left.
                    tmp = current.right
                    current.right = tmp.left
                    tmp.left = current
                    current = tmp
                    if not current.right:
                        break
                # Link left.
                left.right = current
                left = current
                current = current.right
            else:
                break
        # Assemble.
        left.right = current.left
        right.left = current.right
        current.left = dummy.right
        current.right = dummy.left
        self.root_ = current


def run_one_iteration():
    rng.reset()
    for i in range(50):
        SplayRun()


def bench(loops):
    t = pyperf.perf_counter()
    for _ in range(loops):
        run_one_iteration()
    dt = pyperf.perf_counter() - t
    SplayCheck()
    return dt


if __name__ == "__main__":
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 20000))  # traverse_ in a deep tree
    runner = pyperf.Runner()
    runner.metadata['description'] = 'Splay tree inserts and removes (JetStream 3 splay)'
    SplaySetup()  # once, as when JetStream loads the script; iterations churn the same tree
    runner.bench_time_func('splay', bench)
