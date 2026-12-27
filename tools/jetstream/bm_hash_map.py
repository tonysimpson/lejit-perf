"""
A chained hash map (a translation of Java's HashMap from Apache Harmony), with its own hash
codes, equality, rehashing and iterators: put 90000 int keys, get each of them 5 times, then
iterate over the entries summing keys and values, and check the sums.

Python port of JetStream 3's hash-map (workloads/hash-map/hash-map.js), a manual translation
of Apache Harmony's java.util.HashMap to JavaScript; licence in licenses/hash_map.txt
"""
import pyperf

COUNT = 90000

DEFAULT_SIZE = 16


def calculateCapacity(x):
    """the least power of two >= x"""
    if x >= 1 << 30:
        return 1 << 30
    if x == 0:
        return 16
    x = x - 1
    x |= x >> 1
    x |= x >> 2
    x |= x >> 4
    x |= x >> 8
    x |= x >> 16
    return x + 1


def _int32(x):
    x &= 0xffffffff
    return x - 0x100000000 if x & 0x80000000 else x


def _number_string(key):
    """"" + key for the numbers we get here"""
    if isinstance(key, float) and key.is_integer():
        return str(int(key))
    return repr(key)


def computeHashCode(key):
    """JS typeof dispatch: undefined/null -> 0, objects their hashCode(), booleans 0 or 1,
    int32-valued numbers themselves, other numbers and strings Java's String.hashCode"""
    if key is None:
        return 0
    t = type(key)
    if t is bool:
        return int(key)
    if t is int or t is float:
        # (key | 0) == key: an int32 value
        if -0x80000000 <= key <= 0x7fffffff and (t is int or key.is_integer()):
            return int(key)
        key = _number_string(key)  # the string hash of the double; the best we can do
        t = str
    if t is str:
        h = 0
        for ch in key:
            h = _int32(_int32(31 * h) + ord(ch))
        return h
    return key.hashCode()


def _typeof(x):
    t = type(x)
    if t is bool:
        return 'boolean'
    if t is int or t is float:
        return 'number'
    if t is str:
        return 'string'
    return 'object'  # None is null


def equals(a, b):
    if _typeof(a) != _typeof(b):
        return False
    if _typeof(a) == 'object':
        if a is None:
            return b is None
        return a.equals(b)
    return a == b


class Entry:
    def __init__(self, key, hash, value):
        self._key = key
        self._value = value
        self._origKeyHash = hash
        self._next = None

    def clone(self):
        result = Entry(self._key, self._origKeyHash, self._value)
        if self._next:
            result._next = self._next.clone()
        return result

    def __str__(self):
        return '%s=%s' % (self._key, self._value)

    @property
    def key(self):
        return self._key

    @property
    def value(self):
        return self._value


class AbstractMapIterator:
    def __init__(self, map):
        self._associatedMap = map
        self._expectedModCount = map._modCount
        self._futureEntry = None
        self._currentEntry = None
        self._prevEntry = None
        self._position = 0

    def hasNext(self):
        if self._futureEntry:
            return True
        while self._position < len(self._associatedMap._elementData):
            if not self._associatedMap._elementData[self._position]:
                self._position += 1
            else:
                return True
        return False

    def _checkConcurrentMod(self):
        if self._expectedModCount != self._associatedMap._modCount:
            raise RuntimeError("Concurrent HashMap modification detected")

    def _makeNext(self):
        self._checkConcurrentMod()
        if not self.hasNext():
            raise StopIteration("No such element")
        if not self._futureEntry:
            self._currentEntry = self._associatedMap._elementData[self._position]
            self._position += 1
            self._futureEntry = self._currentEntry._next
            self._prevEntry = None
            return
        if self._currentEntry:
            self._prevEntry = self._currentEntry
        self._currentEntry = self._futureEntry
        self._futureEntry = self._futureEntry._next

    def remove(self):
        self._checkConcurrentMod()
        if not self._currentEntry:
            raise RuntimeError("Illegal state")
        if not self._prevEntry:
            index = self._currentEntry._origKeyHash & (len(self._associatedMap._elementData) - 1)
            self._associatedMap._elementData[index] = self._associatedMap._elementData[index]._next
        else:
            self._prevEntry._next = self._currentEntry._next
        self._currentEntry = None
        self._expectedModCount += 1
        self._associatedMap._modCount += 1
        self._associatedMap._elementCount -= 1


class EntryIterator(AbstractMapIterator):
    def next(self):
        self._makeNext()
        return self._currentEntry


class KeyIterator(AbstractMapIterator):
    def next(self):
        self._makeNext()  # the JS calls this.makeNext(), which doesn't exist; unused here
        return self._currentEntry._key


class ValueIterator(AbstractMapIterator):
    def next(self):
        self._makeNext()  # likewise
        return self._currentEntry._value


class EntrySet:
    def __init__(self, map):
        self._associatedMap = map

    def size(self):
        return self._associatedMap._elementCount

    def clear(self):
        self._associatedMap.clear()

    def remove(self, object):
        entry = self._associatedMap._getEntry(object.key)
        if not entry:
            return False
        if not equals(entry._value, object.value):
            return False
        self._associatedMap._removeEntry(entry)
        return True

    def contains(self, object):
        entry = self._associatedMap._getEntry(object.key)
        if not entry:
            return False
        return equals(entry._value, object.value)

    def iterator(self):
        return EntryIterator(self._associatedMap)


class KeySet:
    def __init__(self, map):
        self._associatedMap = map

    def contains(self, object):
        return self._associatedMap.containsKey(object)  # the JS's .contains doesn't exist

    def size(self):
        return self._associatedMap._elementCount

    def clear(self):
        self._associatedMap.clear()

    def remove(self, key):
        return self._associatedMap.remove(key) is not None

    def iterator(self):
        return KeyIterator(self._associatedMap)


class ValueCollection:
    def __init__(self, map):
        self._associatedMap = map

    def contains(self, object):
        return self._associatedMap.containsValue(object)

    def size(self):
        return self._associatedMap._elementCount

    def clear(self):
        self._associatedMap.clear()

    def iterator(self):
        return ValueIterator(self._associatedMap)


class HashMap:
    def __init__(self, capacity=None, loadFactor=None):
        if capacity is None:
            capacity = DEFAULT_SIZE
        if loadFactor is None:
            loadFactor = 0.75

        if capacity < 0:
            raise ValueError("Invalid argument to HashMap constructor: capacity is negative")
        if loadFactor <= 0:
            raise ValueError("Invalid argument to HashMap constructor: loadFactor is not positive")

        self._capacity = calculateCapacity(capacity)
        self._elementCount = 0
        # The JS says new Array(this.capacity), which is undefined, so the table starts with
        # one slot and grows from there; kept, as it sets how often the map rehashes
        self._elementData = [None]
        self._loadFactor = loadFactor
        self._modCount = 0
        self._computeThreshold()

    def _computeThreshold(self):
        self._threshold = int(len(self._elementData) * self._loadFactor)

    def clear(self):
        if not self._elementCount:
            return
        self._elementCount = 0
        for i in range(len(self._elementData) - 1, -1, -1):
            self._elementData[i] = None
        self._modCount += 1

    def clone(self):
        result = HashMap(len(self._elementData), self._loadFactor)
        result.putAll(self)
        return result

    def containsKey(self, key):
        return bool(self._getEntry(key))

    def containsValue(self, value):
        for i in range(len(self._elementData) - 1, -1, -1):
            entry = self._elementData[i]
            while entry:
                if equals(value, entry._value):
                    return True
                entry = entry._next
        return False

    def entrySet(self):
        return EntrySet(self)

    def get(self, key):
        entry = self._getEntry(key)
        if entry:
            return entry._value
        return None

    def _getEntry(self, key):
        hash = computeHashCode(key)
        index = hash & (len(self._elementData) - 1)
        return self._findKeyEntry(key, index, hash)

    def _findKeyEntry(self, key, index, keyHash):
        entry = self._elementData[index]
        while entry and (entry._origKeyHash != keyHash or not equals(key, entry._key)):
            entry = entry._next
        return entry

    def isEmpty(self):
        return not self._elementCount

    def keySet(self):
        return KeySet(self)

    def put(self, key, value):
        hash = computeHashCode(key)
        index = hash & (len(self._elementData) - 1)
        entry = self._findKeyEntry(key, index, hash)
        if not entry:
            self._modCount += 1
            entry = self._createHashedEntry(key, index, hash)
            self._elementCount += 1
            if self._elementCount > self._threshold:
                self._rehash()

        result = entry._value
        entry._value = value
        return result

    def _createHashedEntry(self, key, index, hash):
        entry = Entry(key, hash, None)
        entry._next = self._elementData[index]
        self._elementData[index] = entry
        return entry

    def putAll(self, map):
        if map.isEmpty():
            return
        iter = map.entrySet().iterator()
        while iter.hasNext():
            entry = iter.next()
            self.put(entry.key, entry.value)

    def _rehash(self, capacity=None):
        if capacity is None:
            capacity = len(self._elementData)

        length = calculateCapacity(1 if not capacity else capacity << 1)
        newData = [None] * length
        for i in range(len(self._elementData)):
            entry = self._elementData[i]
            self._elementData[i] = None
            while entry:
                index = entry._origKeyHash & (length - 1)
                next = entry._next
                entry._next = newData[index]
                newData[index] = entry
                entry = next
        self._elementData = newData
        self._computeThreshold()

    def remove(self, key):
        entry = self._removeEntryForKey(key)
        if not entry:
            return None
        return entry._value

    def _removeEntry(self, entry):
        index = entry._origKeyHash & (len(self._elementData) - 1)
        current = self._elementData[index]
        if current is entry:
            self._elementData[index] = entry._next
        else:
            while current._next is not entry:
                current = current._next
            current._next = entry._next
        self._modCount += 1
        self._elementCount -= 1

    def _removeEntryForKey(self, key):
        hash = computeHashCode(key)
        index = hash & (len(self._elementData) - 1)
        entry = self._elementData[index]
        last = None
        while entry is not None and not (entry._origKeyHash == hash and equals(key, entry._key)):
            last = entry
            entry = entry._next
        if not entry:
            return None
        if not last:
            self._elementData[index] = entry._next
        else:
            last._next = entry._next
        self._modCount += 1
        self._elementCount -= 1
        return entry

    def size(self):
        return self._elementCount

    def values(self):
        return ValueCollection(self)


def run():
    map = HashMap()

    for i in range(COUNT):
        map.put(i, 42)

    result = 0
    for j in range(5):
        for i in range(COUNT):
            result += map.get(i)

    keySum = 0
    valueSum = 0
    iterator = map.entrySet().iterator()
    while iterator.hasNext():
        entry = iterator.next()
        keySum += entry.key
        valueSum += entry.value

    assert result == 42 * COUNT * 5, "Error: result = %r" % result
    assert keySum == (COUNT * (COUNT + 1) // 2) - COUNT, "Error: keySum = %r" % keySum
    assert valueSum == 42 * COUNT, "Error: valueSum = %r" % valueSum


def bench(loops):
    t = pyperf.perf_counter()
    for _ in range(loops):
        run()  # checks its own result
    return pyperf.perf_counter() - t


if __name__ == "__main__":
    runner = pyperf.Runner()
    runner.metadata['description'] = "Apache Harmony's HashMap in Python (JetStream 3 hash-map)"
    runner.bench_time_func('hash_map', bench)
