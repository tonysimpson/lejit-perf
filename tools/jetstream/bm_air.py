"""
Air::allocateStack, the stack-slot allocation phase of WebKit's B3 JIT backend, on the Air IR of
four real functions (from Octane's gbemu and typescript, Kraken's imaging-gaussian-blur, and
Air.js itself). Each run builds the IR, hashes it, assigns escaped (locked) slots first-fit, runs
a liveness analysis over stack slots (maps of blocks to sets, to a fixed point), builds the spill
slots' interference graph while killing dead stores, assigns them first-fit, sizes the frame
and rewrites stack and call-arg operands to frame-pointer addresses, then hashes it again.
Instructions visit their operands through callbacks that may replace them (forEachArg), driven
by the opcode table. One iteration is five JetStream iterations: all four payloads, five times.

Python port of JetStream 3's Air (workloads/ARES-6/Air), originally Air.js by Apple for ARES-6, a
port of WebKit's C++ Air; licence in licenses/air.txt. The payload-*.js files (generated code
that builds each IR) and opcode.js's generated switches were translated mechanically into
air_data/*.json; build_payload() replays a payload's statements through the same API calls.
"""

import json
import math
import os

import pyperf

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'air_data')


class Symbol:
    """a JS Symbol: compared by identity, with a description"""
    __slots__ = ('description',)

    def __init__(self, description):
        self.description = description

    def __str__(self):
        return 'Symbol(%s)' % self.description


def toInt32(x):
    """x | 0"""
    x &= 0xffffffff
    return x - 0x100000000 if x & 0x80000000 else x


def toUint32(x):
    """x >>> 0"""
    return x & 0xffffffff


def js_str(value):
    """String(value) for the integers and objects the dumps print"""
    if value is None:
        return 'undefined'
    if value is True:
        return 'true'
    if value is False:
        return 'false'
    if isinstance(value, float) and value == int(value):
        return str(int(value))
    return str(value)


# symbols.js

# B3 types
Void = Symbol("Void")
Int32 = Symbol("Int32")
Int64 = Symbol("Int64")
Float = Symbol("Float")
Double = Symbol("Double")

# Arg type
GP = Symbol("GP")
FP = Symbol("FP")

# Stack slot kind
Locked = Symbol("Locked")
Spill = Symbol("Spill")

# Frequency class
Normal = Symbol("Normal")
Rare = Symbol("Rare")

# Relational conditions
Equal = Symbol("Equal")
NotEqual = Symbol("NotEqual")
Above = Symbol("Above")
AboveOrEqual = Symbol("AboveOrEqual")
Below = Symbol("Below")
BelowOrEqual = Symbol("BelowOrEqual")
GreaterThan = Symbol("GreaterThan")
GreaterThanOrEqual = Symbol("GreaterThanOrEqual")
LessThan = Symbol("LessThan")
LessThanOrEqual = Symbol("LessThanOrEqual")


def relCondCode(cond):
    if cond is Equal:
        return 4
    if cond is NotEqual:
        return 5
    if cond is Above:
        return 7
    if cond is AboveOrEqual:
        return 3
    if cond is Below:
        return 2
    if cond is BelowOrEqual:
        return 6
    if cond is GreaterThan:
        return 15
    if cond is GreaterThanOrEqual:
        return 13
    if cond is LessThan:
        return 12
    if cond is LessThanOrEqual:
        return 14
    raise ValueError("Bad rel cond")


# Result conditions
Overflow = Symbol("Overflow")
Signed = Symbol("Signed")
PositiveOrZero = Symbol("PositiveOrZero")
Zero = Symbol("Zero")
NonZero = Symbol("NonZero")


def resCondCode(cond):
    if cond is Overflow:
        return 0
    if cond is Signed:
        return 8
    if cond is PositiveOrZero:
        return 9
    if cond is Zero:
        return 4
    if cond is NonZero:
        return 5
    raise ValueError("Bad res cond: " + str(cond))


# Double conditions
DoubleEqual = Symbol("DoubleEqual")
DoubleNotEqual = Symbol("DoubleNotEqual")
DoubleGreaterThan = Symbol("DoubleGreaterThan")
DoubleGreaterThanOrEqual = Symbol("DoubleGreaterThanOrEqual")
DoubleLessThan = Symbol("DoubleLessThan")
DoubleLessThanOrEqual = Symbol("DoubleLessThanOrEqual")
DoubleEqualOrUnordered = Symbol("DoubleEqualOrUnordered")
DoubleNotEqualOrUnordered = Symbol("DoubleNotEqualOrUnordered")
DoubleGreaterThanOrUnordered = Symbol("DoubleGreaterThanOrUnordered")
DoubleGreaterThanOrEqualOrUnordered = Symbol("DoubleGreaterThanOrEqualOrUnordered")
DoubleLessThanOrUnordered = Symbol("DoubleLessThanOrUnordered")
DoubleLessThanOrEqualOrUnordered = Symbol("DoubleLessThanOrEqualOrUnordered")


def doubleCondCode(cond):
    bitInvert = 0x10
    bitSpecial = 0x20
    if cond is DoubleEqual:
        return 4 | bitSpecial
    if cond is DoubleNotEqual:
        return 5
    if cond is DoubleGreaterThan:
        return 7
    if cond is DoubleGreaterThanOrEqual:
        return 3
    if cond is DoubleLessThan:
        return 7 | bitInvert
    if cond is DoubleLessThanOrEqual:
        return 3 | bitInvert
    if cond is DoubleEqualOrUnordered:
        return 4
    if cond is DoubleNotEqualOrUnordered:
        return 5 | bitSpecial
    if cond is DoubleGreaterThanOrUnordered:
        return 2 | bitInvert
    if cond is DoubleGreaterThanOrEqualOrUnordered:
        return 6 | bitInvert
    if cond is DoubleLessThanOrUnordered:
        return 2
    if cond is DoubleLessThanOrEqualOrUnordered:
        return 6
    raise ValueError("Bad cond")


# Define pointerType()
Ptr = 64

CONDITIONS = {s.description: s for s in (
    Equal, NotEqual, Above, AboveOrEqual, Below, BelowOrEqual, GreaterThan, GreaterThanOrEqual,
    LessThan, LessThanOrEqual, Overflow, Signed, PositiveOrZero, Zero, NonZero, DoubleEqual,
    DoubleNotEqual, DoubleGreaterThan, DoubleGreaterThanOrEqual, DoubleLessThan,
    DoubleLessThanOrEqual, DoubleEqualOrUnordered, DoubleNotEqualOrUnordered,
    DoubleGreaterThanOrUnordered, DoubleGreaterThanOrEqualOrUnordered, DoubleLessThanOrUnordered,
    DoubleLessThanOrEqualOrUnordered)}


# util.js

def isRepresentableAsInt32(value):
    return isinstance(value, int) and toInt32(value) == value


def addIndexed(lst, cons, *args):
    result = cons(len(lst), *args)
    lst.append(result)
    return result


stackAlignmentBytes = 16


def roundUpToMultipleOf(amount, value):
    return math.ceil(value / amount) * amount


def symbolName(symbol):
    fullString = str(symbol)
    return fullString[len("Symbol("):len(fullString) - len(")")]


def lowerSymbolName(symbol):
    return symbolName(symbol).lower()


def setToString(s):
    result = ""
    for value in s:
        if result:
            result += ", "
        result += str(value)
    return result


class JSSet(dict):
    """a JS Set: iterates in insertion order (as a dict's keys do), which the allocation
    depends on"""

    def add(self, value):
        self[value] = None

    def has(self, value):
        return value in self

    def delete(self, value):
        if value in self:
            del self[value]
            return True
        return False


def mergeIntoSet(target, source):
    didAdd = False
    for value in source:
        if value in target:
            continue
        target[value] = None
        didAdd = True
    return didAdd


def nonEmptyRangesOverlap(leftMin, leftMax, rightMin, rightMax):
    if leftMin >= leftMax:
        raise ValueError("Bad left range")
    if rightMin >= rightMax:
        raise ValueError("Bad right range")
    if leftMin <= rightMin and leftMax > rightMin:
        return True
    if rightMin <= leftMin and rightMax > leftMin:
        return True
    return False


def rangesOverlap(leftMin, leftMax, rightMin, rightMax):
    if leftMin > leftMax:
        raise ValueError("Bad left range")
    if rightMin > rightMax:
        raise ValueError("Bad right range")
    if leftMin == leftMax:
        return False
    if rightMin == rightMax:
        return False
    return nonEmptyRangesOverlap(leftMin, leftMax, rightMin, rightMax)


def removeAllMatching(array, func):
    srcIndex = 0
    dstIndex = 0
    while srcIndex < len(array):
        value = array[srcIndex]
        srcIndex += 1
        if not func(value):
            array[dstIndex] = value
            dstIndex += 1
    del array[dstIndex:]


def bubbleSort(array, lessThan):
    def swap(i, j):
        tmp = array[i]
        array[i] = array[j]
        array[j] = tmp

    begin = 0
    end = len(array)
    while True:
        changed = False

        def bubble(i, j):
            nonlocal changed
            if lessThan(array[i], array[j]):
                swap(i, j)
                changed = True

        if end < begin:
            raise ValueError("Begin and end are messed up")

        limit = end - begin
        for i in range(limit - 1, 0, -1):
            bubble(begin + i, begin + i - 1)
        if not changed:
            return

        # After one run, the first element in the list is guaranteed to be the smallest.
        begin += 1

        # Now go in the other direction. This eliminates most sorting pathologies.
        changed = False

        if end < begin:
            raise ValueError("Begin and end are messed up")

        limit = end - begin
        for i in range(1, limit):
            bubble(begin + i, begin + i - 1)
        if not changed:
            return

        # Now the last element is guaranteed to be the largest.
        end -= 1


# tmp_base.js

class TmpBase:
    @property
    def isGP(self):
        return self.type is GP

    @property
    def isFP(self):
        return self.type is FP

    @property
    def isGPR(self):
        return self.isReg and self.isGP

    @property
    def isFPR(self):
        return self.isReg and self.isFP

    @property
    def reg(self):
        if not self.isReg:
            raise ValueError("Called .reg on non-Reg")
        return self

    @property
    def gpr(self):
        if not self.isGPR:
            raise ValueError("Called .gpr on non-GPR")
        return self

    @property
    def fpr(self):
        if not self.isFPR:
            raise ValueError("Called .fpr on non-FPR")
        return self


# arg.js

class Arg:
    def __init__(self):
        self._kind = Arg.Invalid

    @staticmethod
    def isAnyUse(role):
        if role in (Arg.Use, Arg.ColdUse, Arg.UseDef, Arg.UseZDef, Arg.LateUse, Arg.LateColdUse,
                    Arg.Scratch):
            return True
        if role in (Arg.Def, Arg.ZDef, Arg.UseAddr, Arg.EarlyDef):
            return False
        raise ValueError("Bad role")

    @staticmethod
    def isColdUse(role):
        if role in (Arg.ColdUse, Arg.LateColdUse):
            return True
        if role in (Arg.Use, Arg.UseDef, Arg.UseZDef, Arg.LateUse, Arg.Def, Arg.ZDef,
                    Arg.UseAddr, Arg.Scratch, Arg.EarlyDef):
            return False
        raise ValueError("Bad role")

    @staticmethod
    def isWarmUse(role):
        return Arg.isAnyUse(role) and not Arg.isColdUse(role)

    @staticmethod
    def cooled(role):
        if role in (Arg.ColdUse, Arg.LateColdUse, Arg.UseDef, Arg.UseZDef, Arg.Def, Arg.ZDef,
                    Arg.UseAddr, Arg.Scratch, Arg.EarlyDef):
            return role
        if role is Arg.Use:
            return Arg.ColdUse
        if role is Arg.LateUse:
            return Arg.LateColdUse
        raise ValueError("Bad role")

    @staticmethod
    def isEarlyUse(role):
        if role in (Arg.Use, Arg.ColdUse, Arg.UseDef, Arg.UseZDef):
            return True
        if role in (Arg.Def, Arg.ZDef, Arg.UseAddr, Arg.LateUse, Arg.LateColdUse, Arg.Scratch,
                    Arg.EarlyDef):
            return False
        raise ValueError("Bad role")

    @staticmethod
    def isLateUse(role):
        if role in (Arg.LateUse, Arg.LateColdUse, Arg.Scratch):
            return True
        if role in (Arg.ColdUse, Arg.Use, Arg.UseDef, Arg.UseZDef, Arg.Def, Arg.ZDef,
                    Arg.UseAddr, Arg.EarlyDef):
            return False
        raise ValueError("Bad role")

    @staticmethod
    def isAnyDef(role):
        if role in (Arg.Use, Arg.ColdUse, Arg.UseAddr, Arg.LateUse, Arg.LateColdUse):
            return False
        if role in (Arg.Def, Arg.UseDef, Arg.ZDef, Arg.UseZDef, Arg.EarlyDef, Arg.Scratch):
            return True
        raise ValueError("Bad role")

    @staticmethod
    def isEarlyDef(role):
        if role in (Arg.Use, Arg.ColdUse, Arg.UseAddr, Arg.LateUse, Arg.Def, Arg.UseDef,
                    Arg.ZDef, Arg.UseZDef, Arg.LateColdUse):
            return False
        if role in (Arg.EarlyDef, Arg.Scratch):
            return True
        raise ValueError("Bad role")

    @staticmethod
    def isLateDef(role):
        if role in (Arg.Use, Arg.ColdUse, Arg.UseAddr, Arg.LateUse, Arg.EarlyDef, Arg.Scratch,
                    Arg.LateColdUse):
            return False
        if role in (Arg.Def, Arg.UseDef, Arg.ZDef, Arg.UseZDef):
            return True
        raise ValueError("Bad role")

    @staticmethod
    def isZDef(role):
        if role in (Arg.Use, Arg.ColdUse, Arg.UseAddr, Arg.LateUse, Arg.Def, Arg.UseDef,
                    Arg.EarlyDef, Arg.Scratch, Arg.LateColdUse):
            return False
        if role in (Arg.ZDef, Arg.UseZDef):
            return True
        raise ValueError("Bad role")

    @staticmethod
    def typeForB3Type(type):
        if type in (Int32, Int64):
            return GP
        if type in (Float, Double):
            return FP
        raise ValueError("Bad B3 type")

    @staticmethod
    def widthForB3Type(type):
        if type in (Int32, Float):
            return 32
        if type in (Int64, Double):
            return 64
        raise ValueError("Bad B3 type")

    @staticmethod
    def conservativeWidth(type):
        return Ptr if type is GP else 64

    @staticmethod
    def minimumWidth(type):
        return 8 if type is GP else 32

    @staticmethod
    def bytes(width):
        return width / 8

    @staticmethod
    def widthForBytes(bytes):
        if bytes in (0, 1):
            return 8
        if bytes == 2:
            return 16
        if bytes in (3, 4):
            return 32
        if bytes > 8:
            raise ValueError("Bad number of bytes")
        return 64

    @staticmethod
    def createTmp(tmp):
        result = Arg()
        result._kind = Arg.Tmp
        result._tmp = tmp
        return result

    @staticmethod
    def fromReg(reg):
        return Arg.createTmp(reg)

    @staticmethod
    def createImm(value):
        result = Arg()
        result._kind = Arg.Imm
        result._value = value
        return result

    @staticmethod
    def createBigImm(lowValue, highValue=0):
        result = Arg()
        result._kind = Arg.BigImm
        result._lowValue = lowValue
        result._highValue = highValue
        return result

    @staticmethod
    def createBitImm(value):
        result = Arg()
        result._kind = Arg.BitImm
        result._value = value
        return result

    @staticmethod
    def createBitImm64(lowValue, highValue=0):
        result = Arg()
        result._kind = Arg.BitImm64
        result._lowValue = lowValue
        result._highValue = highValue
        return result

    @staticmethod
    def createAddr(base, offset=0):
        result = Arg()
        result._kind = Arg.Addr
        result._base = base
        result._offset = offset
        return result

    @staticmethod
    def createStack(slot, offset=0):
        result = Arg()
        result._kind = Arg.Stack
        result._slot = slot
        result._offset = offset
        return result

    @staticmethod
    def createCallArg(offset):
        result = Arg()
        result._kind = Arg.CallArg
        result._offset = offset
        return result

    @staticmethod
    def createStackAddr(offsetFromFP, frameSize, width):
        result = Arg.createAddr(Reg.callFrameRegister, offsetFromFP)
        if not result.isValidForm(width):
            result = Arg.createAddr(Reg.stackPointerRegister, offsetFromFP + frameSize)
        return result

    @staticmethod
    def isValidScale(scale, width=None):
        return scale in (1, 2, 4, 8)

    @staticmethod
    def logScale_(scale):
        if scale == 1:
            return 0
        if scale == 2:
            return 1
        if scale == 4:
            return 2
        if scale == 8:
            return 3
        raise ValueError("Bad scale")

    @staticmethod
    def createIndex(base, index, scale=1, offset=0):
        result = Arg()
        result._kind = Arg.Index
        result._base = base
        result._index = index
        result._scale = scale
        result._offset = offset
        return result

    @staticmethod
    def createRelCond(condition):
        result = Arg()
        result._kind = Arg.RelCond
        result._condition = condition
        return result

    @staticmethod
    def createResCond(condition):
        result = Arg()
        result._kind = Arg.ResCond
        result._condition = condition
        return result

    @staticmethod
    def createDoubleCond(condition):
        result = Arg()
        result._kind = Arg.DoubleCond
        result._condition = condition
        return result

    @staticmethod
    def createWidth(width):
        result = Arg()
        result._kind = Arg.Width
        result._width = width
        return result

    @staticmethod
    def createSpecial():
        result = Arg()
        result._kind = Arg.Special
        return result

    @property
    def kind(self):
        return self._kind

    @property
    def isTmp(self):
        return self._kind is Arg.Tmp

    @property
    def isImm(self):
        return self._kind is Arg.Imm

    @property
    def isBigImm(self):
        return self._kind is Arg.BigImm

    @property
    def isBitImm(self):
        return self._kind is Arg.BitImm

    @property
    def isBitImm64(self):
        return self._kind is Arg.BitImm64

    @property
    def isSomeImm(self):
        return self._kind in (Arg.Imm, Arg.BitImm)

    @property
    def isSomeBigImm(self):
        return self._kind in (Arg.BigImm, Arg.BitImm64)

    @property
    def isAddr(self):
        return self._kind is Arg.Addr

    @property
    def isStack(self):
        return self._kind is Arg.Stack

    @property
    def isCallArg(self):
        return self._kind is Arg.CallArg

    @property
    def isIndex(self):
        return self._kind is Arg.Index

    @property
    def isMemory(self):
        return self._kind in (Arg.Addr, Arg.Stack, Arg.CallArg, Arg.Index)

    @property
    def isStackMemory(self):
        kind = self._kind
        if kind is Arg.Addr:
            return self._base is Reg.callFrameRegister or self._base is Reg.stackPointerRegister
        if kind in (Arg.Stack, Arg.CallArg):
            return True
        return False

    @property
    def isRelCond(self):
        return self._kind is Arg.RelCond

    @property
    def isResCond(self):
        return self._kind is Arg.ResCond

    @property
    def isDoubleCond(self):
        return self._kind is Arg.DoubleCond

    @property
    def isCondition(self):
        return self._kind in (Arg.RelCond, Arg.ResCond, Arg.DoubleCond)

    @property
    def isWidth(self):
        return self._kind is Arg.Width

    @property
    def isSpecial(self):
        return self._kind is Arg.Special

    @property
    def isAlive(self):
        return self.isTmp or self.isStack

    @property
    def tmp(self):
        if self._kind is not Arg.Tmp:
            raise ValueError("Called .tmp for non-tmp")
        return self._tmp

    @property
    def value(self):
        if not self.isSomeImm:
            raise ValueError("Called .value for non-imm")
        return self._value

    @property
    def lowValue(self):
        if not self.isSomeBigImm:
            raise ValueError("Called .lowValue for non-big-imm")
        return self._lowValue

    @property
    def highValue(self):
        if not self.isSomeBigImm:
            raise ValueError("Called .highValue for non-big-imm")
        return self._highValue

    @property
    def base(self):
        if self._kind in (Arg.Addr, Arg.Index):
            return self._base
        raise ValueError("Called .base for non-address")

    @property
    def hasOffset(self):
        return self.isMemory

    @property
    def offset(self):
        if self._kind in (Arg.Addr, Arg.Index, Arg.Stack, Arg.CallArg):
            return self._offset
        raise ValueError("Called .offset for non-address")

    @property
    def stackSlot(self):
        if self._kind is not Arg.Stack:
            raise ValueError("Called .stackSlot for non-address")
        return self._slot

    @property
    def index(self):
        if self._kind is not Arg.Index:
            raise ValueError("Called .index for non-Index")
        return self._index

    @property
    def scale(self):
        if self._kind is not Arg.Index:
            raise ValueError("Called .scale for non-Index")
        return self._scale

    @property
    def logScale(self):
        return Arg.logScale_(self.scale)

    @property
    def width(self):
        if self._kind is not Arg.Width:
            raise ValueError("Called .width for non-Width")
        return self._width

    @property
    def isGPTmp(self):
        return self.isTmp and self.tmp.isGP

    @property
    def isFPTmp(self):
        return self.isTmp and self.tmp.isFP

    @property
    def isGP(self):
        kind = self._kind
        if kind in (Arg.Imm, Arg.BigImm, Arg.BitImm, Arg.BitImm64, Arg.Addr, Arg.Index,
                    Arg.Stack, Arg.CallArg, Arg.RelCond, Arg.ResCond, Arg.DoubleCond,
                    Arg.Width, Arg.Special):
            return True
        if kind is Arg.Tmp:
            return self.isGPTmp
        if kind is Arg.Invalid:
            return False
        raise ValueError("Bad kind")

    @property
    def isFP(self):
        kind = self._kind
        if kind in (Arg.Imm, Arg.BitImm, Arg.BitImm64, Arg.RelCond, Arg.ResCond,
                    Arg.DoubleCond, Arg.Width, Arg.Special, Arg.Invalid):
            return False
        if kind in (Arg.Addr, Arg.Index, Arg.Stack, Arg.CallArg, Arg.BigImm):
            return True
        if kind is Arg.Tmp:
            return self.isFPTmp
        raise ValueError("Bad kind")

    @property
    def hasType(self):
        return self._kind in (Arg.Imm, Arg.BitImm, Arg.BitImm64, Arg.Tmp)

    @property
    def type(self):
        return GP if self.isGP else FP

    def isType(self, type):
        # sic: the JS compares against Arg.GP and Arg.FP, which are undefined
        if type is getattr(Arg, 'GP', None):
            return self.isGP
        if type is getattr(Arg, 'FP', None):
            return self.isFP
        raise ValueError("Bad type")

    def isCompatibleType(self, other):
        if self.hasType:
            return other.isType(self.type)
        if other.hasType:
            return self.isType(other.type)
        return True

    @property
    def isGPR(self):
        return self.isTmp and self.tmp.isGPR

    @property
    def gpr(self):
        return self.tmp.gpr

    @property
    def isFPR(self):
        return self.isTmp and self.tmp.isFPR

    @property
    def fpr(self):
        return self.tmp.fpr

    @property
    def isReg(self):
        return self.isTmp and self.tmp.isReg

    @property
    def reg(self):
        return self.tmp.reg

    @staticmethod
    def isValidImmForm(value):
        return isRepresentableAsInt32(value)

    @staticmethod
    def isValidBitImmForm(value):
        return isRepresentableAsInt32(value)

    @staticmethod
    def isValidBitImm64Form(value):
        return isRepresentableAsInt32(value)

    @staticmethod
    def isValidAddrForm(offset, width):
        return True

    @staticmethod
    def isValidIndexForm(scale, offset, width):
        if not isValidScale(scale, width):  # noqa: F821 (sic: the JS calls a missing global)
            return False
        return True

    def isValidForm(self, width):
        kind = self._kind
        if kind is Arg.Invalid:
            return False
        if kind is Arg.Tmp:
            return True
        if kind is Arg.Imm:
            return Arg.isValidImmForm(self.value)
        if kind is Arg.BigImm:
            return True
        if kind is Arg.BitImm:
            return Arg.isValidBitImmForm(self.value)
        if kind is Arg.BitImm64:
            return Arg.isValidBitImm64Form(self.value)
        if kind in (Arg.Addr, Arg.Stack, Arg.CallArg):
            return Arg.isValidAddrForm(self.offset, width)
        if kind is Arg.Index:
            return Arg.isValidIndexForm(self.scale, self.offset, width)
        if kind in (Arg.RelCond, Arg.ResCond, Arg.DoubleCond, Arg.Width, Arg.Special):
            return True
        raise ValueError("Bad kind")

    def forEachTmpFast(self, func):
        kind = self._kind
        if kind is Arg.Tmp:
            replacement = func(self._tmp)
            if replacement:
                return Arg.createTmp(replacement)
        elif kind is Arg.Addr:
            replacement = func(self._base)
            if replacement:
                return Arg.createAddr(replacement, self._offset)
        elif kind is Arg.Index:
            baseReplacement = func(self._base)
            indexReplacement = func(self._index)
            if baseReplacement or indexReplacement:
                return Arg.createIndex(
                    baseReplacement if baseReplacement else self._base,
                    indexReplacement if indexReplacement else self._index,
                    self._scale, self._offset)
        return None

    def usesTmp(self, expectedTmp):
        usesTmp = False

        def check(tmp):
            nonlocal usesTmp
            usesTmp |= tmp is expectedTmp
        self.forEachTmpFast(check)
        return usesTmp

    def forEachTmp(self, role, type, width, func):
        kind = self._kind
        if kind is Arg.Tmp:
            replacement = func(self._tmp, role, type, width)
            if replacement:
                return Arg.createTmp(replacement)
        elif kind is Arg.Addr:
            replacement = func(self._base, Arg.Use, GP, width if role is Arg.UseAddr else Ptr)
            if replacement:
                return Arg.createAddr(replacement, self._offset)
        elif kind is Arg.Index:
            baseReplacement = func(self._base, Arg.Use, GP, width if role is Arg.UseAddr else Ptr)
            indexReplacement = func(self._index, Arg.Use, GP, width if role is Arg.UseAddr else Ptr)
            if baseReplacement or indexReplacement:
                return Arg.createIndex(
                    baseReplacement if baseReplacement else self._base,
                    indexReplacement if indexReplacement else self._index,
                    self._scale, self._offset)
        return None

    def is_(self, thing):
        return bool(thing.extract(self))

    def as_(self, thing):
        return thing.extract(self)

    # This lets you say things like:
    # arg.forEach(Tmp | Reg | Arg | StackSlot, ...)
    #
    # It's used for abstract liveness analysis. (The JS's Arg also has static forEach and
    # forEachFast, for Arg itself as the thing; Python can't have both under one name, and
    # nothing here passes Arg as the thing.)
    def forEachFast(self, thing, func):
        return thing.forEachFast(self, func)

    def forEach(self, thing, role, type, width, func):
        return thing.forEach(self, role, type, width, func)

    @staticmethod
    def extract(arg):
        return arg

    @property
    def condition(self):
        if self._kind in (Arg.RelCond, Arg.ResCond, Arg.DoubleCond):
            return self._condition
        raise ValueError("Called .condition for non-condition")

    @property
    def isInvertible(self):
        kind = self._kind
        if kind is Arg.RelCond or kind is getattr(Arg, 'DoubleCold', None):  # sic
            return True
        if kind is Arg.ResCond:
            return self._condition in (Zero, NonZero, Signed, PositiveOrZero)
        return False

    @staticmethod
    def kindCode(kind):
        # sic: the JS has case Arg.WidthArg (undefined), so a Width is a bad kind here
        code = KIND_CODES.get(kind)
        if code is None:
            raise ValueError("Bad kind")
        return code

    def hash(self):
        result = Arg.kindCode(self._kind)
        kind = self._kind
        if kind is Arg.Invalid or kind is Arg.Special:
            pass
        elif kind is Arg.Tmp:
            result = toInt32(result + self._tmp.hash())
        elif kind is Arg.Imm or kind is Arg.BitImm:
            result = toInt32(result + self._value)
        elif kind is Arg.BigImm or kind is Arg.BitImm64:
            result = toInt32(result + self._lowValue)
            result = toInt32(result + self._highValue)
        elif kind is Arg.CallArg:
            result = toInt32(result + self._offset)
        elif kind is Arg.RelCond:
            result = toInt32(result + relCondCode(self._condition))
        elif kind is Arg.ResCond:
            result = toInt32(result + resCondCode(self._condition))
        elif kind is Arg.DoubleCond:
            result = toInt32(result + doubleCondCode(self._condition))
        elif kind is Arg.Addr:
            result = toInt32(result + self._offset)
            result = toInt32(result + self._base.hash())
        elif kind is Arg.Index:
            result = toInt32(result + self._offset)
            result = toInt32(result + self._scale)
            result = toInt32(result + self._base.hash())
            result = toInt32(result + self._index.hash())
        elif kind is Arg.Stack:
            result = toInt32(result + self._offset)
            result = toInt32(result + self.stackSlot.index)
        return toUint32(result)

    def __str__(self):
        kind = self._kind
        if kind is Arg.Invalid:
            return "<invalid>"
        if kind is Arg.Tmp:
            return str(self._tmp)
        if kind is Arg.Imm:
            return "$" + js_str(self._value)
        if kind is Arg.BigImm or kind is Arg.BitImm64:
            return "$0x" + js_hex(self._highValue) + ":" + js_hex(self._lowValue)
        if kind is Arg.Addr:
            return (js_str(self._offset) if self._offset else "") + "(" + str(self._base) + ")"
        if kind is Arg.Index:
            return ((js_str(self._offset) if self._offset else "") + "(" + str(self._base) + "," +
                    str(self._index) + ("" if self._scale == 1 else "," + js_str(self._scale)) + ")")
        if kind is Arg.Stack:
            return (js_str(self._offset) if self._offset else "") + "(" + str(self._slot) + ")"
        if kind is Arg.CallArg:
            return (js_str(self._offset) if self._offset else "") + "(callArg)"
        if kind in (Arg.RelCond, Arg.ResCond, Arg.DoubleCond):
            return symbolName(self._condition)
        if kind is Arg.Special:
            return "special"
        if kind is Arg.Width:
            return js_str(getattr(self, '_value', None))  # sic: the JS prints _value
        raise ValueError("Bad kind")


def js_hex(value):
    """value.toString(16)"""
    return ('-' if value < 0 else '') + format(abs(value), 'x')


# Arg kinds
Arg.Invalid = Symbol("Invalid")
Arg.Tmp = Symbol("Tmp")
Arg.Imm = Symbol("Imm")
Arg.BigImm = Symbol("BigImm")
Arg.BitImm = Symbol("BitImm")
Arg.BitImm64 = Symbol("BitImm64")
Arg.Addr = Symbol("Addr")
Arg.Stack = Symbol("Stack")
Arg.CallArg = Symbol("CallArg")
Arg.Index = Symbol("Index")
Arg.RelCond = Symbol("RelCond")
Arg.ResCond = Symbol("ResCond")
Arg.DoubleCond = Symbol("DoubleCond")
Arg.Special = Symbol("Special")
Arg.Width = Symbol("Width")

# Arg roles
Arg.Use = Symbol("Use")
Arg.ColdUse = Symbol("ColdUse")
Arg.LateUse = Symbol("LateUse")
Arg.LateColdUse = Symbol("LateColdUse")
Arg.Def = Symbol("Def")
Arg.ZDef = Symbol("ZDef")
Arg.UseDef = Symbol("UseDef")
Arg.UseZDef = Symbol("UseZDef")
Arg.EarlyDef = Symbol("EarlyDef")
Arg.Scratch = Symbol("Scratch")
Arg.UseAddr = Symbol("UseAddr")

KIND_CODES = {Arg.Invalid: 0, Arg.Tmp: 1, Arg.Imm: 2, Arg.BigImm: 3, Arg.BitImm: 4,
              Arg.BitImm64: 5, Arg.Addr: 6, Arg.Stack: 7, Arg.CallArg: 8, Arg.Index: 9,
              Arg.RelCond: 10, Arg.ResCond: 11, Arg.DoubleCond: 12, Arg.Special: 13}


# basic_block.js

class SuccessorBlocks:
    """the JS's Proxy over a block's successors: indexing gives (and sets) the blocks"""

    def __init__(self, successors):
        self._successors = successors

    def __getitem__(self, index):
        return self._successors[index].block

    def __setitem__(self, index, value):
        oldValue = self._successors[index] if index < len(self._successors) else None
        self._successors[index] = FrequentedBlock(value, oldValue.frequency if oldValue else Normal)

    def __len__(self):
        return len(self._successors)

    def __iter__(self):
        for i in range(len(self._successors)):
            yield self[i]


class BasicBlock:
    def __init__(self, index, frequency):
        self._index = index
        self._frequency = frequency
        self._insts = []
        self._successors = []
        self._predecessors = []

    @property
    def index(self):
        return self._index

    @property
    def size(self):
        return len(self._insts)

    def __iter__(self):
        return iter(self._insts)

    def at(self, index):
        if index >= len(self._insts):
            raise IndexError("Out of bounds access")
        return self._insts[index]

    def get(self, index):
        if index < 0 or index >= len(self._insts):
            return None
        return self._insts[index]

    @property
    def last(self):
        return self._insts[len(self._insts) - 1]

    @property
    def insts(self):
        return self._insts

    def append(self, inst):
        self._insts.append(inst)

    @property
    def numSuccessors(self):
        return len(self._successors)

    def successor(self, index):
        return self._successors[index]

    @property
    def successors(self):
        return self._successors

    def successorBlock(self, index):
        return self._successors[index].block

    @property
    def successorBlocks(self):
        return SuccessorBlocks(self._successors)

    @property
    def numPredecessors(self):
        return len(self._predecessors)

    def predecessor(self, index):
        return self._predecessors[index]

    @property
    def predecessors(self):
        return self._predecessors

    @property
    def frequency(self):
        return self._frequency

    def __str__(self):
        return "#" + str(self._index)

    @property
    def headerString(self):
        result = ""
        result += "BB%s: ; frequency = %s\n" % (self, js_str(self._frequency))
        if self._predecessors:
            result += "  Predecessors: " + ", ".join(map(str, self._predecessors)) + "\n"
        return result

    @property
    def footerString(self):
        result = ""
        if self._successors:
            result += "  Successors: " + ", ".join(map(str, self._successors)) + "\n"
        return result

    def toStringDeep(self):
        result = ""
        result += self.headerString
        for inst in self:
            result += "    %s\n" % inst
        result += self.footerString
        return result


# code.js

class Code:
    def __init__(self):
        self._blocks = []
        self._stackSlots = []
        self._gpTmps = []
        self._fpTmps = []
        self._callArgAreaSize = 0
        self._frameSize = 0

    def addBlock(self, frequency=1):
        return addIndexed(self._blocks, BasicBlock, frequency)

    def addStackSlot(self, byteSize, kind):
        return addIndexed(self._stackSlots, StackSlot, byteSize, kind)

    def newTmp(self, type):
        return addIndexed(getattr(self, "_%sTmps" % lowerSymbolName(type)), Tmp, type)

    @property
    def size(self):
        return len(self._blocks)

    def at(self, index):
        return self._blocks[index]

    def __iter__(self):
        return iter(self._blocks)

    @property
    def blocks(self):
        return self._blocks

    @property
    def stackSlots(self):
        return self._stackSlots

    def tmps(self, type):
        return getattr(self, "_%sTmps" % lowerSymbolName(type))

    @property
    def callArgAreaSize(self):
        return self._callArgAreaSize

    def requestCallArgAreaSize(self, size):
        self._callArgAreaSize = max(self._callArgAreaSize, roundUpToMultipleOf(stackAlignmentBytes, size))

    @property
    def frameSize(self):
        return self._frameSize

    def setFrameSize(self, frameSize):
        self._frameSize = frameSize

    def hash(self):
        result = 0
        for block in self:
            result = toInt32(result * 1000001)
            for inst in block:
                result = toInt32(result * 97)
                result = toInt32(result + inst.hash())
            for successor in block.successorBlocks:
                result = toInt32(result * 7)
                result = toInt32(result + successor.index)
        for slot in self.stackSlots:
            result = toInt32(result * 101)
            result = toInt32(result + slot.hash())
        return toUint32(result)

    def __str__(self):
        result = ""
        for block in self:
            result += block.toStringDeep()
        if self.stackSlots:
            result += "Stack slots:\n"
            for slot in self.stackSlots:
                result += "    %s\n" % slot
        if self._frameSize:
            result += "Frame size: %s\n" % js_str(self._frameSize)
        if self._callArgAreaSize:
            result += "Call arg area size: %s\n" % js_str(self._callArgAreaSize)
        return result


# frequented_block.js

class FrequentedBlock:
    def __init__(self, block, frequency):
        self.block = block
        self.frequency = frequency

    def __str__(self):
        return ("" if self.frequency is Normal else "Rare:") + str(self.block)


# inst.js

class Inst:
    def __init__(self, opcode, args=None):
        self._opcode = opcode
        self._args = [] if args is None else args

    def append(self, *args):
        self._args.extend(args)

    def clear(self):
        self._opcode = Nop
        self._args = []

    @property
    def opcode(self):
        return self._opcode

    @property
    def args(self):
        return self._args

    def visitArg(self, index, func, *args):
        replacement = func(self._args[index], *args)
        if replacement:
            self._args[index] = replacement

    def forEachTmpFast(self, func):
        for i in range(len(self._args)):
            replacement = self._args[i].forEachTmpFast(func)
            if replacement:
                self._args[i] = replacement

    def forEachArg(self, func):
        Inst_forEachArg(self, func)

    def forEachTmp(self, func):
        self.forEachArg(lambda arg, role, type, width: arg.forEachTmp(role, type, width, func))

    def forEach(self, thing, func):
        self.forEachArg(lambda arg, role, type, width: arg.forEach(thing, role, type, width, func))

    @staticmethod
    def forEachDef(thing, prevInst, nextInst, func):
        if prevInst:
            def lateDef(value, role, type, width):
                if Arg.isLateDef(role):
                    return func(value, role, type, width)
            prevInst.forEach(thing, lateDef)

        if nextInst:
            def earlyDef(value, role, type, width):
                if Arg.isEarlyDef(role):
                    return func(value, role, type, width)
            nextInst.forEach(thing, earlyDef)

    @staticmethod
    def forEachDefWithExtraClobberedRegs(thing, prevInst, nextInst, func):
        forEachDef(thing, prevInst, nextInst, func)  # noqa: F821 (sic: the JS calls a missing global)

        regDefRole = None

        def reportReg(reg):
            type = GP if reg.isGPR else FP
            func(thing.fromReg(reg), regDefRole, type, Arg.conservativeWidth(type))

        if prevInst and prevInst.opcode is Patch:
            regDefRole = Arg.Def
            for reg in prevInst.extraClobberedRegs:
                reportReg(reg)

        if nextInst and nextInst.opcode is Patch:
            regDefRole = Arg.EarlyDef
            for reg in nextInst.extraEarlyClobberedRegs:
                reportReg(reg)

    @property
    def hasNonArgEffects(self):
        return Inst_hasNonArgEffects(self)

    def hash(self):
        result = opcodeCode(self.opcode)
        for arg in self.args:
            result = toInt32(result + arg.hash())
        return toUint32(result)

    def __str__(self):
        return symbolName(self._opcode) + " " + ", ".join(map(str, self._args))


# opcode.js, from air_data/opcodes.json: the opcodes as symbols, which of them have non-arg
# effects, their codes, and the generated forEachArg switch as a table of the
# (role, type, width) each overload visits.

def load_opcodes():
    with open(os.path.join(DATA, 'opcodes.json')) as f:
        data = json.load(f)
    g = globals()
    for name in data['opcodes']:
        g[name] = Symbol(name)
    roles = {'Use': Arg.Use, 'ColdUse': Arg.ColdUse, 'LateUse': Arg.LateUse,
             'LateColdUse': Arg.LateColdUse, 'Def': Arg.Def, 'ZDef': Arg.ZDef,
             'UseDef': Arg.UseDef, 'UseZDef': Arg.UseZDef, 'EarlyDef': Arg.EarlyDef,
             'Scratch': Arg.Scratch, 'UseAddr': Arg.UseAddr}
    types = {'GP': GP, 'FP': FP}
    customs = {'Shuffle': ShuffleCustom, 'Patch': PatchCustom, 'CCall': CCallCustom,
               'ColdCCall': ColdCCallCustom}
    for name, entry in data['forEachArg'].items():
        if 'custom' in entry:
            OPCODE_ARGS[g[name]] = customs[entry['custom']].forEachArg
        else:
            OPCODE_ARGS[g[name]] = {
                (None if n == 'any' else int(n)): tuple(
                    (roles[role], types[type], Ptr if width == 'Ptr' else width)
                    for role, type, width in sig)
                for n, sig in entry['forms'].items()}
    for name in data['nonArgEffects']:
        OPCODE_EFFECTS[g[name]] = True
    for name in data['customEffects']:
        OPCODE_EFFECTS[g[name]] = customs[name].hasNonArgNonControlEffects
    for name, code in data['codes'].items():
        OPCODE_CODES[g[name]] = code


OPCODE_ARGS = {}     # opcode -> custom forEachArg, or {number of args (None: any): signature}
OPCODE_EFFECTS = {}  # opcode -> True, or a custom hasNonArgNonControlEffects
OPCODE_CODES = {}    # opcode -> opcodeCode


def Inst_forEachArg(inst, func):
    forms = OPCODE_ARGS.get(inst.opcode)
    if forms is None:
        raise ValueError("Bad opcode")
    if callable(forms):
        forms(inst, func)
        return
    signature = forms.get(None)
    if signature is None:
        signature = forms.get(len(inst.args))
        if signature is None:
            raise ValueError("Bad overload")
    for index in range(len(signature)):
        role, type, width = signature[index]
        inst.visitArg(index, func, role, type, width)


def Inst_hasNonArgEffects(inst):
    effects = OPCODE_EFFECTS.get(inst.opcode, False)
    if effects is True or effects is False:
        return effects
    return effects(inst)


def opcodeCode(opcode):
    code = OPCODE_CODES.get(opcode)
    if code is None:
        raise ValueError("bad opcode")
    return code


# reg.js

class Reg(TmpBase):
    def __init__(self, index, type, name, isCalleeSave=False):
        self._index = index
        self._type = type
        self._name = name
        self._isCalleeSave = bool(isCalleeSave)

    @staticmethod
    def fromReg(reg):
        return reg

    @property
    def index(self):
        return self._index

    @property
    def type(self):
        return self._type

    @property
    def name(self):
        return self._name

    @property
    def isCalleeSave(self):
        return self._isCalleeSave

    @property
    def isReg(self):
        return True

    def hash(self):
        if self.isGP:
            return 1 + self._index
        return -1 - self._index

    def __str__(self):
        return "%" + self._name

    @staticmethod
    def extract(arg):
        if arg.isReg:
            return arg.reg
        return None

    @staticmethod
    def forEachFast(arg, func):
        def onTmp(tmp):
            if not tmp.isReg:
                return None
            return func(tmp)
        return arg.forEachTmpFast(onTmp)

    @staticmethod
    def forEach(arg, argRole, argType, argWidth, func):
        def onTmp(tmp, role, type, width):
            if not tmp.isReg:
                return None
            return func(tmp, role, type, width)
        return arg.forEachTmp(argRole, argType, argWidth, onTmp)


def defineRegs():
    Reg.regs = []

    def newReg(*args):
        result = Reg(*args)
        Reg.regs.append(result)
        return result

    # Define X86_64 GPRs
    index = 0

    def newGPR(name, isCalleeSave=False):
        nonlocal index
        reg = newReg(index, GP, name, isCalleeSave)
        index += 1
        return reg

    Reg.rax = newGPR("rax")
    Reg.rcx = newGPR("rcx")
    Reg.rdx = newGPR("rdx")
    Reg.rbx = newGPR("rbx", True)
    Reg.rsp = newGPR("rsp")
    Reg.rbp = newGPR("rbp", True)
    Reg.rsi = newGPR("rsi")
    Reg.rdi = newGPR("rdi")
    for i in range(8, 16):
        setattr(Reg, "r%d" % i, newGPR("r%d" % i, i >= 12))

    # Define X86_64 FPRs.
    for i in range(16):
        setattr(Reg, "xmm%d" % i, newReg(i, FP, "xmm%d" % i))

    Reg.gprs = []
    Reg.fprs = []
    Reg.calleeSaveGPRs = []
    Reg.calleeSaveFPRs = []
    Reg.calleeSaves = []
    for reg in Reg.regs:
        if reg.isGP:
            Reg.gprs.append(reg)
            if reg.isCalleeSave:
                Reg.calleeSaveGPRs.append(reg)
        else:
            Reg.fprs.append(reg)
            if reg.isCalleeSave:
                Reg.calleeSaveFPRS.append(reg)
        if reg.isCalleeSave:
            Reg.calleeSaves.append(reg)

    Reg.callFrameRegister = Reg.rbp
    Reg.stackPointerRegister = Reg.rsp


defineRegs()


# stack_slot.js

class StackSlot:
    def __init__(self, index, byteSize, kind):
        self._index = index
        self._byteSize = byteSize
        self._kind = kind
        self._offsetFromFP = None

    @property
    def byteSize(self):
        return self._byteSize

    @property
    def kind(self):
        return self._kind

    @property
    def isLocked(self):
        return self._kind is Locked

    @property
    def isSpill(self):
        return self._kind is Spill

    @property
    def index(self):
        return self._index

    def ensureSize(self, size):
        if self._offsetFromFP:
            raise ValueError("Stack slot already allocated")
        self._byteSize = max(self._byteSize, size)

    @property
    def alignment(self):
        if self._byteSize <= 1:
            return 1
        if self._byteSize <= 2:
            return 2
        if self._byteSize <= 4:
            return 4
        return 8

    @property
    def offsetFromFP(self):
        return self._offsetFromFP

    def setOffsetFromFP(self, value):
        self._offsetFromFP = value

    def hash(self):
        return toUint32((1 if self._kind is Spill else 0) + self._byteSize * 3 +
                        (self._offsetFromFP * 7 if self._offsetFromFP else 0))

    def __str__(self):
        return (("spill" if self.isSpill else "stack") + str(self._index) + "<" + js_str(self._byteSize) +
                (", offset = " + js_str(self._offsetFromFP) if self._offsetFromFP else "") + ">")

    @staticmethod
    def extract(arg):
        if arg.isStack:
            return arg.stackSlot
        return None

    # (the JS passes this._offset, undefined on the class, so createStack's default)
    @staticmethod
    def forEachFast(arg, func):
        if not arg.isStack:
            return None
        replacement = func(arg.stackSlot)
        if replacement:
            return Arg.createStack(replacement)
        return None

    @staticmethod
    def forEach(arg, role, type, width, func):
        if not arg.isStack:
            return None
        replacement = func(arg.stackSlot, role, type, width)
        if replacement:
            return Arg.createStack(replacement)
        return None


# tmp.js

class Tmp(TmpBase):
    def __init__(self, index, type):
        self._index = index
        self._type = type

    @staticmethod
    def fromReg(reg):
        return reg

    @property
    def index(self):
        return self._index

    @property
    def type(self):
        return self._type

    @property
    def isReg(self):
        return False

    def hash(self):
        if isGP:  # noqa: F821 (sic: the JS reads a missing global; no payload hashes a Tmp)
            return Reg.gprs[len(Reg.gprs) - 1].hash() + 1 + self._index
        return Reg.fprs[len(Reg.fprs) - 1].hash() - 1 - self._index

    def __str__(self):
        return "%" + ("" if self.isGP else "f") + "tmp" + str(self._index)

    @staticmethod
    def extract(arg):
        if arg.isTmp:
            return arg.tmp
        return None

    @staticmethod
    def forEachFast(arg, func):
        return arg.forEachTmpFast(func)

    @staticmethod
    def forEach(arg, role, type, width, func):
        return arg.forEachTmp(role, type, width, func)


# custom.js

class ShuffleCustom:
    @staticmethod
    def forEachArg(inst, func):
        limit = (len(inst.args) // 3) * 3
        for i in range(0, limit, 3):
            src = inst.args[i + 0]
            dst = inst.args[i + 1]
            widthArg = inst.args[i + 2]
            width = widthArg.width
            type = GP if src.isGP and dst.isGP else FP
            inst.visitArg(i + 0, func, Arg.Use, type, width)
            inst.visitArg(i + 1, func, Arg.Def, type, width)
            inst.visitArg(i + 2, func, Arg.Use, GP, 8)

    @staticmethod
    def hasNonArgNonControlEffects(inst):
        return False


class PatchCustom:
    @staticmethod
    def forEachArg(inst, func):
        for i in range(len(inst.args)):
            data = inst.patchArgData[i]
            type, role, width = data['type'], data['role'], data['width']
            inst.visitArg(i, func, role, type, width)

    @staticmethod
    def hasNonArgNonControlEffects(inst):
        return inst.patchHasNonArgEffects


class CCallCustom:
    @staticmethod
    def forEachArg(inst, func):
        index = 0
        inst.visitArg(index, func, Arg.Use, GP, Ptr)  # callee
        index += 1
        if inst.cCallType is not Void:
            inst.visitArg(index, func, Arg.Def, Arg.typeForB3Type(inst.cCallType),
                          Arg.widthForB3Type(inst.cCallType))
            index += 1
        for type in inst.cCallArgTypes:
            inst.visitArg(index, func, Arg.Use, Arg.typeForB3Type(type), Arg.widthForB3Type(type))
            index += 1

    @staticmethod
    def hasNonArgNonControlEffects(inst):
        return True


class ColdCCallCustom:
    @staticmethod
    def forEachArg(inst, func):
        CCallCustom.forEachArg(
            inst, lambda arg, role, type, width: func(arg, Arg.cooled(role), type, width))

    @staticmethod
    def hasNonArgNonControlEffects(inst):
        return True


load_opcodes()


# liveness.js

class Liveness:
    def __init__(self, thing, code):
        self._thing = thing
        self._code = code

        self._liveAtHead = {}
        self._liveAtTail = {}

        for block in code:
            self._liveAtHead[block] = JSSet()

            liveAtTail = JSSet()
            self._liveAtTail[block] = liveAtTail

            def lateUse(value, role, type, width):
                if Arg.isLateUse(role):
                    liveAtTail.add(value)
            block.last.forEach(thing, lateUse)

        dirtyBlocks = JSSet.fromkeys(code)

        changed = True
        while changed:
            changed = False

            for blockIndex in range(code.size - 1, -1, -1):
                block = code.at(blockIndex)
                if not block:
                    continue

                if not dirtyBlocks.delete(block):
                    continue

                localCalc = self.localCalc(block)
                for instIndex in range(block.size - 1, -1, -1):
                    localCalc.execute(instIndex)

                # Handle the early def's of the first instruction.
                def earlyDef(value, role, type, width):
                    if Arg.isEarlyDef(role):
                        localCalc.liveSet.remove(value)  # sic: JS Sets have no remove
                block.at(0).forEach(thing, earlyDef)

                liveAtHead = self._liveAtHead[block]

                if not mergeIntoSet(liveAtHead, localCalc.liveSet):
                    continue

                for predecessor in block.predecessors:
                    if mergeIntoSet(self._liveAtTail[predecessor], liveAtHead):
                        dirtyBlocks.add(predecessor)
                        changed = True

    @property
    def thing(self):
        return self._thing

    @property
    def code(self):
        return self._code

    @property
    def liveAtHead(self):
        return self._liveAtHead

    @property
    def liveAtTail(self):
        return self._liveAtTail

    def localCalc(self, block):
        liveness = self

        class LocalCalc:
            def __init__(self):
                self._liveSet = JSSet.fromkeys(liveness.liveAtTail[block])

            @property
            def liveSet(self):
                return self._liveSet

            def execute(self, instIndex):
                inst = block.at(instIndex)

                # First handle the early defs of the next instruction.
                if instIndex + 1 < block.size:
                    def earlyDef(value, role, type, width):
                        if Arg.isEarlyDef(role):
                            self._liveSet.delete(value)
                    block.at(instIndex + 1).forEach(liveness.thing, earlyDef)

                # Then handle defs.
                def lateDef(value, role, type, width):
                    if Arg.isLateDef(role):
                        self._liveSet.delete(value)
                inst.forEach(liveness.thing, lateDef)

                # Then handle uses.
                def earlyUse(value, role, type, width):
                    if Arg.isEarlyUse(role):
                        self._liveSet.add(value)
                inst.forEach(liveness.thing, earlyUse)

                # Finally handle the late uses of the previous instruction.
                if instIndex - 1 >= 0:
                    def lateUse(value, role, type, width):
                        if Arg.isLateUse(role):
                            self._liveSet.add(value)
                    block.at(instIndex - 1).forEach(liveness.thing, lateUse)

        return LocalCalc()


# insertion_set.js

class Insertion:
    def __init__(self, index, element):
        self._index = index
        self._element = element

    @property
    def index(self):
        return self._index

    @property
    def element(self):
        return self._element

    def lessThan(self, other):
        return self._index < other._index


class InsertionSet:
    def __init__(self):
        self._insertions = []

    def appendInsertion(self, insertion):
        self._insertions.append(insertion)

    def append(self, index, element):
        self.appendInsertion(Insertion(index, element))

    def execute(self, target):
        # We bubble-sort because that's what the C++ code, and for the same reason as we do it:
        # the stdlib doesn't have a stable sort and mergesort is slower in the common case of the
        # array usually being sorted. This array is usually sorted.
        bubbleSort(self._insertions, lambda a, b: a.lessThan(b))

        numInsertions = len(self._insertions)
        if not numInsertions:
            return 0
        originalTargetSize = len(target)
        target.extend([None] * numInsertions)
        lastIndex = len(target)
        for indexInInsertions in range(numInsertions - 1, -1, -1):
            insertion = self._insertions[indexInInsertions]
            if indexInInsertions and insertion.index < self._insertions[indexInInsertions - 1].index:
                raise ValueError("Insertions out of order")
            if insertion.index > originalTargetSize:
                raise ValueError("Out-of-bounds insertion")
            firstIndex = insertion.index + indexInInsertions
            indexOffset = indexInInsertions + 1
            for i in range(lastIndex - 1, firstIndex, -1):
                target[i] = target[i - indexOffset]
            target[firstIndex] = insertion.element
            lastIndex = firstIndex
        self._insertions = []
        return numInsertions


# allocate_stack.js

def allocateStack(code):
    if code.frameSize:
        raise ValueError("Frame size already determined")

    def attemptAssignment(slot, offsetFromFP, otherSlots):
        if offsetFromFP > 0:
            raise ValueError("Expect negative offset")

        offsetFromFP = -roundUpToMultipleOf(slot.alignment, -offsetFromFP)

        for otherSlot in otherSlots:
            if not otherSlot.offsetFromFP:
                continue
            overlap = rangesOverlap(
                offsetFromFP,
                offsetFromFP + slot.byteSize,
                otherSlot.offsetFromFP,
                otherSlot.offsetFromFP + otherSlot.byteSize)
            if overlap:
                return False

        slot.setOffsetFromFP(offsetFromFP)
        return True

    def assign(slot, otherSlots):
        if attemptAssignment(slot, -slot.byteSize, otherSlots):
            return

        for otherSlot in otherSlots:
            if not otherSlot.offsetFromFP:
                continue
            if attemptAssignment(slot, otherSlot.offsetFromFP - slot.byteSize, otherSlots):
                return

        raise ValueError("Assignment failed")

    # Allocate all of the escaped slots in order. This is kind of a crazy algorithm to allow for
    # the possibility of stack slots being assigned frame offsets before we even get here.
    assignedEscapedStackSlots = []
    escapedStackSlotsWorklist = []
    for slot in code.stackSlots:
        if slot.isLocked:
            if slot.offsetFromFP:
                assignedEscapedStackSlots.append(slot)
            else:
                escapedStackSlotsWorklist.append(slot)
        else:
            if slot.offsetFromFP:
                raise ValueError("Offset already assigned")

    # This is a fairly espensive loop, but it's OK because we'll usually only have a handful of
    # escaped stack slots.
    while escapedStackSlotsWorklist:
        slot = escapedStackSlotsWorklist.pop()
        assign(slot, assignedEscapedStackSlots)
        assignedEscapedStackSlots.append(slot)

    # Now we handle the spill slots.
    liveness = Liveness(StackSlot, code)
    interference = {}
    for slot in code.stackSlots:
        interference[slot] = JSSet()
    slots = []

    for block in code:
        localCalc = liveness.localCalc(block)

        def interfere(instIndex):
            def onDef(slot, role, type, width):
                if not slot.isSpill:
                    return
                for otherSlot in localCalc.liveSet:
                    interference[slot].add(otherSlot)
                    interference[otherSlot].add(slot)
            Inst.forEachDef(StackSlot, block.get(instIndex), block.get(instIndex + 1), onDef)

        for instIndex in range(block.size - 1, -1, -1):
            # Kill dead stores. For simplicity we say that a store is killable if it has only late
            # defs and those late defs are to things that are dead right now. We only do that
            # because that's the only kind of dead stack store we will see here.
            inst = block.at(instIndex)
            if not inst.hasNonArgEffects:
                ok = True

                def onArg(arg, role, type, width):
                    nonlocal ok
                    if Arg.isEarlyDef(role):
                        ok = False
                        return
                    if not Arg.isLateDef(role):
                        return
                    if not arg.isStack:
                        ok = False
                        return

                    slot = arg.stackSlot
                    if not slot.isSpill:
                        ok = False
                        return

                    if localCalc.liveSet.has(slot):
                        ok = False
                        return
                inst.forEachArg(onArg)
                if ok:
                    inst.clear()

            interfere(instIndex)
            localCalc.execute(instIndex)
        interfere(-1)

        removeAllMatching(block.insts, lambda inst: inst.opcode is Nop)

    # Now we assign stack locations. At its heart this algorithm is just first-fit. For each
    # StackSlot we just want to find the offsetFromFP that is closest to zero while ensuring no
    # overlap with other StackSlots that this overlaps with.
    for slot in code.stackSlots:
        if slot.offsetFromFP:
            continue

        assign(slot, assignedEscapedStackSlots + list(interference[slot]))

    # Figure out how much stack we're using for stack slots.
    frameSizeForStackSlots = 0
    for slot in code.stackSlots:
        frameSizeForStackSlots = max(frameSizeForStackSlots, -slot.offsetFromFP)

    frameSizeForStackSlots = roundUpToMultipleOf(stackAlignmentBytes, frameSizeForStackSlots)

    # No we need to deduce how much argument area we need.
    for block in code:
        for inst in block:
            for arg in inst.args:
                if arg.isCallArg:
                    # For now, we assume that we use 8 bytes of the call arg. But that's not
                    # such an awesome assumption.
                    # FIXME: https://bugs.webkit.org/show_bug.cgi?id=150454
                    if arg.offset < 0:
                        raise ValueError("Did not expect negative offset for callArg")
                    code.requestCallArgAreaSize(arg.offset + 8)

    code.setFrameSize(frameSizeForStackSlots + code.callArgAreaSize)

    # Finally transform the code to use Addrs instead of StackSlots. This is a lossless
    # transformation since we can search the StackSlots array to figure out which StackSlot any
    # offset-from-FP refers to.

    # FIXME: This may produce addresses that aren't valid if we end up with a ginormous stack frame.
    # We would have to scavenge for temporaries if this happened. Fortunately, this case will be
    # extremely rare so we can do crazy things when it arises.
    # https://bugs.webkit.org/show_bug.cgi?id=152530

    insertionSet = InsertionSet()
    for block in code:
        for instIndex in range(block.size):
            inst = block.at(instIndex)

            def onArg(arg, role, type, width):
                def stackAddr(offset):
                    return Arg.createStackAddr(offset, code.frameSize, width)

                kind = arg.kind
                if kind is Arg.Stack:
                    slot = arg.stackSlot
                    if Arg.isZDef(role) and slot.isSpill and slot.byteSize > Arg.bytes(width):
                        # Currently we only handle this simple case because it's the only one
                        # that arises: ZDef's are only 32-bit right now. So, when we hit these
                        # assertions it means that we need to implement those other kinds of
                        # zero fills.
                        if slot.byteSize != 8:
                            raise ValueError("Bad spill slot size for ZDef: %s, width is %s"
                                             % (slot.byteSize, width))
                        if width != 32:
                            raise ValueError("Bad width for ZDef")

                        insertionSet.insert(  # sic: InsertionSet has no insert
                            instIndex + 1,
                            Inst(StoreZero32, [stackAddr(arg.offset + 4 + slot.offsetFromFP)]))
                    return stackAddr(arg.offset + slot.offsetFromFP)
                if kind is Arg.CallArg:
                    return stackAddr(arg.offset - code.frameSize)
                return None
            inst.forEachArg(onArg)
        insertionSet.execute(block.insts)


# The payloads: payload-*.js, generated by Air::dumpAsJS, are straight-line code that builds a
# Code; air_convert.py turned each statement into an op, and this replays them.

def load_payload(name):
    with open(os.path.join(DATA, name + '.json')) as f:
        return json.load(f)['ops']


def build_payload(ops):
    """what the payload's createPayload*() function does"""
    code = Code()
    blocks = []
    slots = []
    inst = None
    arg = None
    types = {'GP': GP, 'FP': FP}
    kinds = {'Locked': Locked, 'Spill': Spill}
    frequencies = {'Normal': Normal, 'Rare': Rare}
    roles = {'Use': Arg.Use, 'ColdUse': Arg.ColdUse, 'LateUse': Arg.LateUse,
             'LateColdUse': Arg.LateColdUse, 'Def': Arg.Def, 'ZDef': Arg.ZDef,
             'UseDef': Arg.UseDef, 'UseZDef': Arg.UseZDef, 'EarlyDef': Arg.EarlyDef,
             'Scratch': Arg.Scratch, 'UseAddr': Arg.UseAddr}
    g = globals()
    for op in ops:
        what = op[0]
        if what == 'push':
            inst.args.append(arg)
        elif what == 'Tmp':
            arg = Arg.createTmp(getattr(Reg, op[1]))
        elif what == 'inst':
            inst = Inst(g[op[1]])
        elif what == 'append':
            blocks[op[1]].append(inst)
        elif what == 'patchArg':
            inst.patchArgData.append({'role': roles[op[1]], 'type': types[op[2]], 'width': op[3]})
        elif what == 'tmp':
            code.newTmp(types[op[1]])
        elif what == 'late':
            inst.extraClobberedRegs.add(getattr(Reg, op[1]))
        elif what == 'pred':
            blocks[op[1]].predecessors.append(blocks[op[2]])
        elif what == 'succ':
            blocks[op[1]].successors.append(FrequentedBlock(blocks[op[2]], frequencies[op[3]]))
        elif what == 'patchEffects':
            inst.patchHasNonArgEffects = True
        elif what == 'earlySet':
            inst.extraEarlyClobberedRegs = JSSet()
        elif what == 'lateSet':
            inst.extraClobberedRegs = JSSet()
        elif what == 'patchData':
            inst.patchArgData = []
        elif what == 'Special':
            arg = Arg.createSpecial()
        elif what == 'Imm':
            arg = Arg.createImm(op[1])
        elif what == 'Addr':
            arg = Arg.createAddr(getattr(Reg, op[1]), op[2])
        elif what == 'block':
            blocks.append(code.addBlock())
        elif what == 'Stack':
            arg = Arg.createStack(slots[op[1]], op[2])
        elif what == 'RelCond':
            arg = Arg.createRelCond(CONDITIONS[op[1]])
        elif what == 'CallArg':
            arg = Arg.createCallArg(op[1])
        elif what == 'BigImm':
            arg = Arg.createBigImm(op[1], op[2])
        elif what == 'ResCond':
            arg = Arg.createResCond(CONDITIONS[op[1]])
        elif what == 'slot':
            slots.append(code.addStackSlot(op[1], kinds[op[2]]))
        elif what == 'early':
            inst.extraEarlyClobberedRegs.add(getattr(Reg, op[1]))
        elif what == 'DoubleCond':
            arg = Arg.createDoubleCond(CONDITIONS[op[1]])
        elif what == 'Index':
            arg = Arg.createIndex(getattr(Reg, op[1]), getattr(Reg, op[2]), op[3], op[4])
        elif what == 'offset':
            slots[op[1]].setOffsetFromFP(op[2])
        else:
            raise ValueError("Bad payload op " + what)
    return code


# benchmark.js: (payload, earlyHash, lateHash)
PAYLOADS = [
    ('gbemu-executeIteration', 632653144, 372715518),
    ('imaging-gaussian-blur-gaussianBlur', 3677819581, 1252116304),
    ('typescript-scanIdentifier', 1914852601, 837339551),
    ('airjs-ACLj8C', 1373599940, 3981283600),
]


def load_payloads():
    return [(name, load_payload(name), earlyHash, lateHash)
            for name, earlyHash, lateHash in PAYLOADS]


# A JetStream iteration (the four payloads once) is ~35 ms on CPython 3.10, so this does it
# REPEAT times.
REPEAT = 5


def run_one_iteration(payloads):
    """the early and late hash of each payload's code, as benchmark.js computes them"""
    hashes = []
    for name, ops, earlyHash, lateHash in payloads * REPEAT:
        # Sadly about 17% of our time is in generate. I don't think that's really avoidable,
        # and I don't mind testing VMs' ability to run such "data definition" code quickly. I
        # would not have expected it to be so slow from first principles!
        code = build_payload(ops)
        early = code.hash()
        allocateStack(code)
        hashes.append((name, early, code.hash()))
    return hashes


def check(payloads, hashes):
    """benchmark.js's check: both hashes of each payload"""
    assert len(hashes) == REPEAT * len(payloads)
    for (name, _, earlyHash, lateHash), (_, early, late) in zip(payloads * REPEAT, hashes):
        if early != earlyHash:
            raise AssertionError("Wrong early hash for %s: %d" % (name, early))
        if late != lateHash:
            raise AssertionError("Wrong late hash for %s: %d" % (name, late))


def bench(loops, payloads):
    t = pyperf.perf_counter()
    for _ in range(loops):
        check(payloads, run_one_iteration(payloads))
    return pyperf.perf_counter() - t


if __name__ == "__main__":
    runner = pyperf.Runner()
    runner.metadata['description'] = ("JetStream 3's Air: WebKit B3's Air::allocateStack on four "
                                      "functions' IR")
    runner.bench_time_func('air', bench, load_payloads())
