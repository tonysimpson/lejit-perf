"""
Aircraft collision detection (CDx): 1000 aircraft fly for 18 frames; each frame the detector
keeps their positions in a red-black tree, rasterises each motion onto a 2D voxel grid (another
red-black tree, keyed by voxel), and tests pairs of motions sharing a voxel for coming within
the proximity radius; the iteration checks the total number of collisions.

Python port of JetStream 3's cdjs (workloads/cdjs/), originally CDx by Purdue University, ported
to JavaScript by Apple; licence in licenses/cdjs.txt
"""
import math

import pyperf


# constants.js
class Constants:
    MIN_X = 0
    MIN_Y = 0
    MAX_X = 1000
    MAX_Y = 1000
    MIN_Z = 0
    MAX_Z = 10
    PROXIMITY_RADIUS = 1
    GOOD_VOXEL_SIZE = PROXIMITY_RADIUS * 2


# util.js
def compareNumbers(a, b):
    if a == b:
        return 0
    if a < b:
        return -1
    if a > b:
        return 1

    # We say that NaN is smaller than non-NaN.
    if a == a:
        return 1
    return -1


def averageAbovePercentile(numbers, percentile):
    numbers = sorted(numbers)
    numbersWeWant = []
    originalLength = len(numbers)
    while len(numbers) / originalLength > percentile / 100:
        numbersWeWant.append(numbers.pop())
    result = sum(numbersWeWant) / len(numbersWeWant)
    if numbers and result < numbers[-1]:
        raise AssertionError("Sanity check fail: the worst case result is %r but we didn't take "
                             "into account %r" % (result, numbers))
    return result


def jsdiv0(a, b):
    """a / b for b == 0, as JS does it"""
    if a != a or a == 0:
        return math.nan
    return math.copysign(math.inf, a) * math.copysign(1.0, b)


# red_black_tree.js
def compare(a, b):
    return a.compareTo(b)


def treeMinimum(x):
    while x.left:
        x = x.left
    return x


def treeMaximum(x):
    while x.right:
        x = x.right
    return x


class Node:
    def __init__(self, key, value):
        self.key = key
        self.value = value
        self.left = None
        self.right = None
        self.parent = None
        self.color = "red"

    def successor(self):
        x = self
        if x.right:
            return treeMinimum(x.right)
        y = x.parent
        while y and x is y.right:
            x = y
            y = y.parent
        return y

    def predecessor(self):
        x = self
        if x.left:
            return treeMaximum(x.left)
        y = x.parent
        while y and x is y.left:
            x = y
            y = y.parent
        return y

    def __str__(self):
        return "%s=>%s (%s)" % (self.key, self.value, self.color)


class RedBlackTree:
    """a map ordered by its keys' compareTo; put returns the old value, or None if new"""

    def __init__(self):
        self._root = None

    def put(self, key, value):
        insertionResult = self._treeInsert(key, value)
        if not insertionResult['isNewEntry']:
            return insertionResult['oldValue']
        x = insertionResult['newNode']

        while x is not self._root and x.parent.color == "red":
            if x.parent is x.parent.parent.left:
                y = x.parent.parent.right
                if y and y.color == "red":
                    # Case 1
                    x.parent.color = "black"
                    y.color = "black"
                    x.parent.parent.color = "red"
                    x = x.parent.parent
                else:
                    if x is x.parent.right:
                        # Case 2
                        x = x.parent
                        self._leftRotate(x)
                    # Case 3
                    x.parent.color = "black"
                    x.parent.parent.color = "red"
                    self._rightRotate(x.parent.parent)
            else:
                # Same as "then" clause with "right" and "left" exchanged.
                y = x.parent.parent.left
                if y and y.color == "red":
                    # Case 1
                    x.parent.color = "black"
                    y.color = "black"
                    x.parent.parent.color = "red"
                    x = x.parent.parent
                else:
                    if x is x.parent.left:
                        # Case 2
                        x = x.parent
                        self._rightRotate(x)
                    # Case 3
                    x.parent.color = "black"
                    x.parent.parent.color = "red"
                    self._leftRotate(x.parent.parent)

        self._root.color = "black"
        return None

    def remove(self, key):
        z = self._findNode(key)
        if not z:
            return None

        # Y is the node to be unlinked from the tree.
        if not z.left or not z.right:
            y = z
        else:
            y = z.successor()

        # X is the child of y which might replace y in the tree; it might be None.
        if y.left:
            x = y.left
        else:
            x = y.right

        if x:
            x.parent = y.parent
            xParent = x.parent
        else:
            xParent = y.parent
        if not y.parent:
            self._root = x
        else:
            if y is y.parent.left:
                y.parent.left = x
            else:
                y.parent.right = x

        if y is not z:
            if y.color == "black":
                self._removeFixup(x, xParent)

            y.parent = z.parent
            y.color = z.color
            y.left = z.left
            y.right = z.right

            if z.left:
                z.left.parent = y
            if z.right:
                z.right.parent = y
            if z.parent:
                if z.parent.left is z:
                    z.parent.left = y
                else:
                    z.parent.right = y
            else:
                self._root = y
        elif y.color == "black":
            self._removeFixup(x, xParent)

        return z.value

    def get(self, key):
        node = self._findNode(key)
        if not node:
            return None
        return node.value

    def forEach(self, callback):
        if not self._root:
            return
        current = treeMinimum(self._root)
        while current:
            callback(current.key, current.value)
            current = current.successor()

    def asArray(self):
        result = []
        self.forEach(lambda key, value: result.append({'key': key, 'value': value}))
        return result

    def __str__(self):
        parts = []
        self.forEach(lambda key, value: parts.append("%s=>%s" % (key, value)))
        return "[" + ", ".join(parts) + "]"

    def _findNode(self, key):
        current = self._root
        while current:
            comparisonResult = compare(key, current.key)
            if not comparisonResult:
                return current
            if comparisonResult < 0:
                current = current.left
            else:
                current = current.right
        return None

    def _treeInsert(self, key, value):
        y = None
        x = self._root
        while x:
            y = x
            comparisonResult = key.compareTo(x.key)
            if comparisonResult < 0:
                x = x.left
            elif comparisonResult > 0:
                x = x.right
            else:
                oldValue = x.value
                x.value = value
                return {'isNewEntry': False, 'oldValue': oldValue}
        z = Node(key, value)
        z.parent = y
        if not y:
            self._root = z
        else:
            if key.compareTo(y.key) < 0:
                y.left = z
            else:
                y.right = z
        return {'isNewEntry': True, 'newNode': z}

    def _leftRotate(self, x):
        y = x.right

        # Turn y's left subtree into x's right subtree.
        x.right = y.left
        if y.left:
            y.left.parent = x

        # Link x's parent to y.
        y.parent = x.parent
        if not x.parent:
            self._root = y
        else:
            if x is x.parent.left:
                x.parent.left = y
            else:
                x.parent.right = y

        # Put x on y's left.
        y.left = x
        x.parent = y

        return y

    def _rightRotate(self, y):
        x = y.left

        # Turn x's right subtree into y's left subtree.
        y.left = x.right
        if x.right:
            x.right.parent = y

        # Link y's parent to x.
        x.parent = y.parent
        if not y.parent:
            self._root = x
        else:
            if y is y.parent.left:
                y.parent.left = x
            else:
                y.parent.right = x

        x.right = y
        y.parent = x

        return x

    def _removeFixup(self, x, xParent):
        while x is not self._root and (not x or x.color == "black"):
            if x is xParent.left:
                # w can't be None, from the red-black tree's properties
                w = xParent.right
                if w.color == "red":
                    # Case 1
                    w.color = "black"
                    xParent.color = "red"
                    self._leftRotate(xParent)
                    w = xParent.right
                if ((not w.left or w.left.color == "black")
                        and (not w.right or w.right.color == "black")):
                    # Case 2
                    w.color = "red"
                    x = xParent
                    xParent = x.parent
                else:
                    if not w.right or w.right.color == "black":
                        # Case 3
                        w.left.color = "black"
                        w.color = "red"
                        self._rightRotate(w)
                        w = xParent.right
                    # Case 4
                    w.color = xParent.color
                    xParent.color = "black"
                    if w.right:
                        w.right.color = "black"
                    self._leftRotate(xParent)
                    x = self._root
                    xParent = x.parent
            else:
                # Same as "then" clause with "right" and "left" exchanged.
                w = xParent.left
                if w.color == "red":
                    # Case 1
                    w.color = "black"
                    xParent.color = "red"
                    self._rightRotate(xParent)
                    w = xParent.left
                if ((not w.right or w.right.color == "black")
                        and (not w.left or w.left.color == "black")):
                    # Case 2
                    w.color = "red"
                    x = xParent
                    xParent = x.parent
                else:
                    if not w.left or w.left.color == "black":
                        # Case 3
                        w.right.color = "black"
                        w.color = "red"
                        self._leftRotate(w)
                        w = xParent.left
                    # Case 4
                    w.color = xParent.color
                    xParent.color = "black"
                    if w.left:
                        w.left.color = "black"
                    self._rightRotate(xParent)
                    x = self._root
                    xParent = x.parent
        if x:
            x.color = "black"


# call_sign.js
class CallSign:
    def __init__(self, value):
        self._value = value

    def compareTo(self, other):
        # JS localeCompare; for these "foo<digits>" names that's plain string order
        a, b = self._value, other._value
        return (a > b) - (a < b)

    def __str__(self):
        return self._value


# vector_2d.js
class Vector2D:
    def __init__(self, x=None, y=None):
        self.x = x
        self.y = y

    def plus(self, other):
        return Vector2D(self.x + other.x, self.y + other.y)

    def minus(self, other):
        return Vector2D(self.x - other.x, self.y - other.y)

    def __str__(self):
        return "[%s, %s]" % (self.x, self.y)

    def compareTo(self, other):
        result = compareNumbers(self.x, other.x)
        if result:
            return result
        return compareNumbers(self.y, other.y)


# vector_3d.js
class Vector3D:
    def __init__(self, x, y, z):
        self.x = x
        self.y = y
        self.z = z

    def plus(self, other):
        return Vector3D(self.x + other.x, self.y + other.y, self.z + other.z)

    def minus(self, other):
        return Vector3D(self.x - other.x, self.y - other.y, self.z - other.z)

    def dot(self, other):
        return self.x * other.x + self.y * other.y + self.z * other.z

    def squaredMagnitude(self):
        return self.dot(self)

    def magnitude(self):
        return math.sqrt(self.squaredMagnitude())

    def times(self, amount):
        return Vector3D(self.x * amount, self.y * amount, self.z * amount)

    def as2D(self):
        return Vector2D(self.x, self.y)

    def __str__(self):
        return "[%s, %s, %s]" % (self.x, self.y, self.z)


# motion.js
class Motion:
    def __init__(self, callsign, posOne, posTwo):
        self.callsign = callsign
        self.posOne = posOne
        self.posTwo = posTwo

    def __str__(self):
        return "Motion(%s from %s to %s)" % (self.callsign, self.posOne, self.posTwo)

    def delta(self):
        return self.posTwo.minus(self.posOne)

    def findIntersection(self, other):
        """where the two aircraft, each moving at constant speed over the frame, come within
        the proximity radius of each other (solving |P1(v) - P2(v)| = r for v), or None"""
        init1 = self.posOne
        init2 = other.posOne
        vec1 = self.delta()
        vec2 = other.delta()
        radius = Constants.PROXIMITY_RADIUS

        # a = (V2 - V1)^T * (V2 - V1)
        a = vec2.minus(vec1).squaredMagnitude()

        if a != 0:
            # 0 = c + bv + av^2
            # b = 2 * <I1-I2, V1-V2>
            b = 2 * init1.minus(init2).dot(vec1.minus(vec2))

            # c = -r^2 + (I2 - I1)^T * (I2 - I1)
            c = -radius * radius + init2.minus(init1).squaredMagnitude()

            discr = b * b - 4 * a * c
            if discr < 0:
                return None

            v1 = (-b - math.sqrt(discr)) / (2 * a)
            v2 = (-b + math.sqrt(discr)) / (2 * a)

            if v1 <= v2 and ((v1 <= 1 and 1 <= v2) or
                             (v1 <= 0 and 0 <= v2) or
                             (0 <= v1 and v2 <= 1)):
                # Report a collision that started before this frame at the frame's start,
                # else when it started.
                if v1 <= 0:
                    v = 0
                else:
                    v = v1

                result1 = init1.plus(vec1.times(v))
                result2 = init2.plus(vec2.times(v))

                result = result1.plus(result2).times(0.5)
                if (result.x >= Constants.MIN_X and
                        result.x <= Constants.MAX_X and
                        result.y >= Constants.MIN_Y and
                        result.y <= Constants.MAX_Y and
                        result.z >= Constants.MIN_Z and
                        result.z <= Constants.MAX_Z):
                    return result

            return None

        # Same speeds, moving in parallel (or not at all): the distance never changes.
        dist = init2.minus(init1).magnitude()
        if dist <= radius:
            return init1.plus(init2).times(0.5)

        return None


# reduce_collision_set.js
def _makeDrawMotionOnVoxelMap():
    voxelSize = Constants.GOOD_VOXEL_SIZE
    horizontal = Vector2D(voxelSize, 0)
    vertical = Vector2D(0, voxelSize)

    def voxelHash(position):
        xDiv = int(position.x / voxelSize)  # | 0
        yDiv = int(position.y / voxelSize)

        result = Vector2D()
        result.x = voxelSize * xDiv
        result.y = voxelSize * yDiv

        if position.x < 0:
            result.x -= voxelSize
        if position.y < 0:
            result.y -= voxelSize

        return result

    def drawMotionOnVoxelMap(voxelMap, motion):
        seen = RedBlackTree()

        def putIntoMap(voxel):
            array = voxelMap.get(voxel)
            if array is None:  # (a JS array is truthy even when empty)
                array = []
                voxelMap.put(voxel, array)
            array.append(motion)

        def isInVoxel(voxel, _motion=None):
            if (voxel.x > Constants.MAX_X or
                    voxel.x < Constants.MIN_X or
                    voxel.y > Constants.MAX_Y or
                    voxel.y < Constants.MIN_Y):
                return False

            init = motion.posOne
            fin = motion.posTwo

            v_s = voxelSize
            r = Constants.PROXIMITY_RADIUS / 2

            v_x = voxel.x
            x0 = init.x
            xv = fin.x - init.x

            v_y = voxel.y
            y0 = init.y
            yv = fin.y - init.y

            if xv:
                low_x = (v_x - r - x0) / xv
                high_x = (v_x + v_s + r - x0) / xv
            else:  # JS gives +-Infinity or NaN
                low_x = jsdiv0(v_x - r - x0, xv)
                high_x = jsdiv0(v_x + v_s + r - x0, xv)

            if xv < 0:
                low_x, high_x = high_x, low_x

            if yv:
                low_y = (v_y - r - y0) / yv
                high_y = (v_y + v_s + r - y0) / yv
            else:
                low_y = jsdiv0(v_y - r - y0, yv)
                high_y = jsdiv0(v_y + v_s + r - y0, yv)

            if yv < 0:
                low_y, high_y = high_y, low_y

            return ((((xv == 0 and v_x <= x0 + r and x0 - r <= v_x + v_s)  # no motion in x
                      or ((low_x <= 1 and 1 <= high_x) or (low_x <= 0 and 0 <= high_x) or
                          (0 <= low_x and high_x <= 1)))
                     and ((yv == 0 and v_y <= y0 + r and y0 - r <= v_y + v_s)  # no motion in y
                          or ((low_y <= 1 and 1 <= high_y) or (low_y <= 0 and 0 <= high_y) or
                              (0 <= low_y and high_y <= 1)))
                     and (xv == 0 or yv == 0  # no motion in x or y or both
                          or (low_y <= high_x and high_x <= high_y)
                          or (low_y <= low_x and low_x <= high_y)
                          or (low_x <= low_y and high_y <= high_x))))

        def recurse(nextVoxel):
            if not isInVoxel(nextVoxel, motion):
                return
            if seen.put(nextVoxel, True):
                return

            putIntoMap(nextVoxel)

            recurse(nextVoxel.minus(horizontal))
            recurse(nextVoxel.plus(horizontal))
            recurse(nextVoxel.minus(vertical))
            recurse(nextVoxel.plus(vertical))
            recurse(nextVoxel.minus(horizontal).minus(vertical))
            recurse(nextVoxel.minus(horizontal).plus(vertical))
            recurse(nextVoxel.plus(horizontal).minus(vertical))
            recurse(nextVoxel.plus(horizontal).plus(vertical))

        recurse(voxelHash(motion.posOne))

    return drawMotionOnVoxelMap


drawMotionOnVoxelMap = _makeDrawMotionOnVoxelMap()


def reduceCollisionSet(motions):
    """the lists of motions that share a voxel, for those with more than one"""
    voxelMap = RedBlackTree()
    for i in range(len(motions)):
        drawMotionOnVoxelMap(voxelMap, motions[i])

    result = []

    def keep(key, value):
        if len(value) > 1:
            result.append(value)
    voxelMap.forEach(keep)
    return result


# simulator.js
class Simulator:
    def __init__(self, numAircraft):
        self._aircraft = []
        for i in range(numAircraft):
            self._aircraft.append(CallSign("foo" + str(i)))

    def simulate(self, time):
        frame = []
        for i in range(0, len(self._aircraft), 2):
            frame.append({
                'callsign': self._aircraft[i],
                'position': Vector3D(time, math.cos(time) * 2 + i * 3, 10),
            })
            frame.append({
                'callsign': self._aircraft[i + 1],
                'position': Vector3D(time, math.sin(time) * 2 + i * 3, 10),
            })
        return frame


# collision.js
class Collision:
    def __init__(self, aircraft, position):
        self.aircraft = aircraft
        self.position = position

    def __str__(self):
        return "Collision(%s at %s)" % (",".join(map(str, self.aircraft)), self.position)


# collision_detector.js
class CollisionDetector:
    def __init__(self):
        self._state = RedBlackTree()

    def handleNewFrame(self, frame):
        motions = []
        seen = RedBlackTree()

        for i in range(len(frame)):
            aircraft = frame[i]

            oldPosition = self._state.put(aircraft['callsign'], aircraft['position'])
            newPosition = aircraft['position']
            seen.put(aircraft['callsign'], True)

            if not oldPosition:
                # Treat newly introduced aircraft as if they were stationary.
                oldPosition = newPosition

            motions.append(Motion(aircraft['callsign'], oldPosition, newPosition))

        # Remove aircraft that are no longer present.
        toRemove = []

        def gone(callsign, position):
            if not seen.get(callsign):
                toRemove.append(callsign)
        self._state.forEach(gone)
        for i in range(len(toRemove)):
            self._state.remove(toRemove[i])

        allReduced = reduceCollisionSet(motions)
        collisions = []
        for reductionIndex in range(len(allReduced)):
            reduced = allReduced[reductionIndex]
            for i in range(len(reduced)):
                motion1 = reduced[i]
                for j in range(i + 1, len(reduced)):
                    motion2 = reduced[j]
                    collision = motion1.findIntersection(motion2)
                    if collision:
                        collisions.append(Collision([motion1.callsign, motion2.callsign], collision))

        return collisions


# benchmark.js
def benchmarkImpl(configuration):
    verbosity = configuration['verbosity']
    numAircraft = configuration['numAircraft']
    numFrames = configuration['numFrames']
    expectedCollisions = configuration['expectedCollisions']
    exclude = configuration['exclude']

    simulator = Simulator(numAircraft)
    detector = CollisionDetector()
    lastTime = pyperf.perf_counter() * 1000.0
    results = []
    for i in range(numFrames):
        time = i / 10

        collisions = detector.handleNewFrame(simulator.simulate(time))

        before = lastTime
        after = pyperf.perf_counter() * 1000.0
        lastTime = after
        result = {
            'time': after - before,
            'numCollisions': len(collisions),
        }
        if verbosity >= 2:
            print("CDjs: %r" % result['time'])
        if verbosity >= 3:
            result['collisions'] = collisions
        results.append(result)

    del results[0:exclude]

    if verbosity >= 1:
        for i in range(len(results)):
            string = "Frame %d: %r ms." % (i, results[i]['time'])
            if results[i]['numCollisions']:
                string += " (%d collisions.)" % results[i]['numCollisions']
            print(string)

    # Check results.
    actualCollisions = 0
    for i in range(len(results)):
        actualCollisions += results[i]['numCollisions']
    assert actualCollisions == expectedCollisions, (
        "Bad number of collisions: %d (expected %d)" % (actualCollisions, expectedCollisions))


def benchmark():
    return benchmarkImpl({
        'verbosity': 0,
        'numAircraft': 1000,
        'numFrames': 18,
        'expectedCollisions': 1336,
        'exclude': 0,
    })


def bench(loops):
    t = pyperf.perf_counter()
    for _ in range(loops):
        benchmark()  # checks its own result
    return pyperf.perf_counter() - t


if __name__ == "__main__":
    runner = pyperf.Runner()
    runner.metadata['description'] = 'Aircraft collision detection with red-black trees (JetStream 3 cdjs)'
    runner.bench_time_func('cdjs', bench)
