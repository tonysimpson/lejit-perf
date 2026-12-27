"""
A BASIC interpreter (loosely ECMA-55, with multi-character names) running five programs: hello
world, a counting loop, random numbers from the seeded RND until one is 100, and a sieve of
Eratosthenes up to 2000. A regex lexer as a generator, a recursive descent parser to an AST of
nodes whose evaluate/process are bound functions, and statements run as generators (so PRINT
and INPUT can yield to the caller). One iteration is three JetStream iterations: each program
lexed, parsed and run, and its output checked against basic_data/tests.json (benchmark.js's
programs and expected outputs).

Python port of JetStream 3's Basic (workloads/ARES-6/Basic), originally by Apple for ARES-6
(its RNG from Octane's, by the V8 authors); licence in licenses/basic.txt.
"""

import json
import math
import os
import random
import re
import types

import pyperf


def js_number_to_string(value):
    """Number.prototype.toString: what PRINT shows for a number"""
    if value != value:
        return 'NaN'
    if value in (math.inf, -math.inf):
        return 'Infinity' if value > 0 else '-Infinity'
    if value == 0:
        return '0'
    sign = '-' if value < 0 else ''
    # the shortest digits that round-trip, as both languages pick them; value = 0.digits * 10**n
    mantissa, _, exponent = repr(abs(float(value))).partition('e')
    whole, _, frac = mantissa.partition('.')
    digits = whole + frac
    n = len(whole) + int(exponent or 0)
    lead = len(digits) - len(digits.lstrip('0'))
    digits = digits[lead:].rstrip('0')
    n -= lead
    k = len(digits)
    if k <= n <= 21:
        return sign + digits + '0' * (n - k)
    if 0 < n <= 21:
        return sign + digits[:n] + '.' + digits[n:]
    if -6 < n <= 0:
        return sign + '0.' + '0' * -n + digits
    e = n - 1
    mantissa = digits if k == 1 else digits[0] + '.' + digits[1:]
    return sign + mantissa + 'e' + ('+' if e >= 0 else '-') + str(abs(e))


def js_sign(x):
    if x > 0:
        return 1.0
    if x < 0:
        return -1.0
    return x


# random.js: Octane's RNG

def createRNG(seed):
    def rng():
        nonlocal seed
        seed = ((seed + 0x7ed55d16) + (seed << 12)) & 0xffffffff
        seed = ((seed ^ 0xc761c23c) ^ (seed >> 19)) & 0xffffffff
        seed = ((seed + 0x165667b1) + (seed << 5)) & 0xffffffff
        seed = ((seed + 0xd3a2646c) ^ (seed << 9)) & 0xffffffff
        seed = ((seed + 0xfd7046c5) + (seed << 3)) & 0xffffffff
        seed = ((seed ^ 0xb55a4f09) ^ (seed >> 16)) & 0xffffffff
        return (seed & 0xfffffff) / 0x10000000
    return rng


def createRNGWithFixedSeed():
    # This uses Octane's initial seed.
    return createRNG(49734321)


def createRNGWithRandomSeed():
    return createRNG(int(random.random() * 4294967296) & 0xffffffff)


# caseless_map.js

class CaselessMap:
    def __init__(self, otherMap=None):
        if otherMap is None:
            self._map = {}
        else:
            self._map = dict(otherMap._map)

    def set(self, key, value):
        self._map[key.lower()] = value

    def has(self, key):
        return key.lower() in self._map

    def get(self, key):
        return self._map.get(key.lower())

    def __iter__(self):
        return iter(self._map.items())


# number.js

class NumberValue:
    def __init__(self, value=0.0):
        self._value = value

    @property
    def value(self):
        return self._value

    def apply(self, state, parameters):
        state.validate(len(parameters) == 0, "Should not pass arguments to simple numeric variables")
        return self._value

    def leftApply(self, state, parameters):
        state.validate(len(parameters) == 0, "Should not pass arguments to simple numeric variables")
        return self

    def assign(self, value):
        self._value = value


class NumberArray:
    def __init__(self, dim=None):
        if dim is None:
            dim = [11]

        def allocateDim(index):
            count = int(dim[index])
            result = [None] * count
            if index + 1 < len(dim):
                for i in range(count):
                    result[i] = allocateDim(index + 1)
            else:
                for i in range(count):
                    result[i] = NumberValue()
            return result

        self._array = allocateDim(0)
        self._dim = dim

    def apply(self, state, parameters):
        return self.leftApply(state, parameters).apply(state, [])

    def leftApply(self, state, parameters):
        if len(self._dim) != len(parameters):
            state.abort("Expected %d arguments but %d were passed." % (len(self._dim), len(parameters)))
        result = self._array
        for i in range(len(parameters)):
            index = math.floor(parameters[i])
            if not (index >= state.program.base) or not (index < len(result)):
                state.abort("Index out of bounds: " + js_number_to_string(index))
            result = result[index]
        return result


class NumberFunction:
    def __init__(self, parameters, code):
        self._parameters = parameters
        self._code = code

    def apply(self, state, parameters):
        if len(self._parameters) != len(parameters):
            state.abort("Expected %d arguments but %d were passed" % (len(self._parameters), len(parameters)))
        oldValues = state.values
        state.values = CaselessMap(oldValues)
        for i in range(len(parameters)):
            state.values.set(self._parameters[i], parameters[i])
        result = self.code.evaluate(state)  # sic: the JS reads this.code too
        state.values = oldValues
        return result

    def leftApply(self, state, parameters):
        state.abort("Cannot use a function as an lvalue")


class NativeFunction:
    def __init__(self, callback):
        self._callback = callback
        self._length = callback.__code__.co_argcount

    def apply(self, state, parameters):
        if self._length != len(parameters):
            state.abort("Expected %d arguments but %d were passed" % (self._length, len(parameters)))
        return self._callback(*parameters)

    def leftApply(self, state, parameters):
        state.abort("Cannot use a native function as an lvalue")


# state.js

class State:
    def __init__(self, program):
        self.values = CaselessMap()
        self.stringValues = CaselessMap()
        self.sideState = {}
        self.statement = None
        self.nextLineNumber = 0
        self.subStack = []
        self.dataIndex = 0
        self.program = program
        self.rng = createRNGWithFixedSeed()

        def addNative(name, callback):
            self.values.set(name, NativeFunction(callback))

        addNative("abs", lambda x: abs(x))
        addNative("atn", lambda x: math.atan(x))
        addNative("cos", lambda x: math.cos(x))
        addNative("exp", lambda x: math.exp(x))
        addNative("int", lambda x: float(math.floor(x)))
        addNative("log", lambda x: math.log(x))
        addNative("rnd", lambda: self.rng())
        addNative("sgn", lambda x: js_sign(x))
        addNative("sin", lambda x: math.sin(x))
        addNative("sqr", lambda x: math.sqrt(x))
        addNative("tan", lambda x: math.tan(x))

    def getValue(self, name, numParameters):
        if self.values.has(name):
            return self.values.get(name)
        if numParameters == 0:
            result = NumberValue()
        else:
            result = NumberArray([11] * numParameters)
        self.values.set(name, result)
        return result

    def getSideState(self, key):
        if key not in self.sideState:
            result = SideState()
            self.sideState[key] = result
            return result
        return self.sideState[key]

    def abort(self, text):
        if not self.statement:
            raise RuntimeError("At beginning of execution: " + text)
        raise RuntimeError("At %d: %s" % (self.statement.sourceLineNumber, text))

    def validate(self, predicate, text):
        if not predicate:
            self.abort(text)


class SideState:
    pass


# ast.js: each function is a node's evaluate, or a statement's process (a generator), called
# with the node as self, as the JS calls them with the node as this.

def NumberApply(self, state):
    parameters = [value.evaluate(state) for value in self.parameters]
    return state.getValue(self.name, len(parameters)).apply(state, parameters)


def Variable(self, state):
    parameters = [value.evaluate(state) for value in self.parameters]
    return state.getValue(self.name, len(parameters)).leftApply(state, parameters)


def Const(self, state):
    return self.value


def NumberPow(self, state):
    return math.pow(self.left.evaluate(state), self.right.evaluate(state))


def NumberMul(self, state):
    return self.left.evaluate(state) * self.right.evaluate(state)


def NumberDiv(self, state):
    return self.left.evaluate(state) / self.right.evaluate(state)


def NumberNeg(self, state):
    return -self.term.evaluate(state)


def NumberAdd(self, state):
    return self.left.evaluate(state) + self.right.evaluate(state)


def NumberSub(self, state):
    return self.left.evaluate(state) - self.right.evaluate(state)


def StringVar(self, state):
    value = state.stringValues.get(self.name)
    if value is None:
        state.abort("Could not find string variable " + self.name)
    return value


def Equals(self, state):
    return self.left.evaluate(state) == self.right.evaluate(state)


def NotEquals(self, state):
    return self.left.evaluate(state) != self.right.evaluate(state)


def LessThan(self, state):
    return self.left.evaluate(state) < self.right.evaluate(state)


def GreaterThan(self, state):
    return self.left.evaluate(state) > self.right.evaluate(state)


def LessEqual(self, state):
    return self.left.evaluate(state) <= self.right.evaluate(state)


def GreaterEqual(self, state):
    return self.left.evaluate(state) >= self.right.evaluate(state)


def GoTo(self, state):
    state.nextLineNumber = self.target
    return
    yield


def GoSub(self, state):
    state.subStack.append(state.nextLineNumber)
    state.nextLineNumber = self.target
    return
    yield


def Def(self, state):
    state.validate(not state.values.has(self.name), "Cannot redefine function")
    state.values.set(self.name, NumberFunction(self.parameters, self.expression))
    return
    yield


def Let(self, state):
    self.variable.evaluate(state).assign(self.expression.evaluate(state))
    return
    yield


def If(self, state):
    if self.condition.evaluate(state):
        state.nextLineNumber = self.target
    return
    yield


def Return(self, state):
    # sic: the JS uses the statement (this) where it means state
    self.validate(len(state.subStack), "Not in a subroutine")
    self.nextLineNumber = state.subStack.pop()
    return
    yield


def Stop(self, state):
    state.nextLineNumber = None
    return
    yield


def On(self, state):
    index = self.expression.evaluate(state)
    if not (index >= 1) or not (index <= len(self.targets)):
        state.abort("Index out of bounds: " + js_number_to_string(index))
    self.nextLineNumber = self.targets[math.floor(index)]  # sic: this, not state
    return
    yield


def For(self, state):
    sideState = state.getSideState(self)
    sideState.variable = state.getValue(self.variable, 0).leftApply(state, [])
    sideState.initialValue = self.initial.evaluate(state)
    sideState.limitValue = self.limit.evaluate(state)
    sideState.stepValue = self.step.evaluate(state)
    sideState.variable.assign(sideState.initialValue)

    def shouldStop():
        return (sideState.variable.value - sideState.limitValue) * js_sign(sideState.stepValue) > 0
    sideState.shouldStop = shouldStop
    if sideState.shouldStop():
        self.nextLineNumber = self.target.lineNumber + 1  # sic: this, not state
    return
    yield


def Next(self, state):
    sideState = state.getSideState(self.target)
    sideState.variable.assign(sideState.variable.value + sideState.stepValue)
    if sideState.shouldStop():
        return
    state.nextLineNumber = self.target.lineNumber + 1
    return
    yield


Next.isBlockEnd = True


def Print(self, state):
    string = ""
    for item in self.items:
        kind = item.kind
        if kind == "comma":
            while len(string) % 14:
                string += " "
        elif kind == "tab":
            value = item.value.evaluate(state)
            value = max(math.floor(value + 0.5), 1)
            while len(string) % value:
                string += " "
        elif kind == "string":
            string += item.value.evaluate(state)
        elif kind == "number":
            string += js_number_to_string(item.value.evaluate(state))
        else:
            raise RuntimeError("Bad item kind: " + kind)
    yield Output("output", string)


def Input(self, state):
    results = yield Output("input", numItems=len(self.items))
    state.validate(results is not None and len(results) == len(self.items),
                   "Input did not get the right number of items")
    for i in range(len(results)):
        self.items[i].evaluate(state).assign(results[i])


def Read(self, state):
    for item in self.items:
        state.validate(state.dataIndex < len(state.program.data), "Attempting to read past the end of data")
        item.assign(state.program.data[state.dataIndex])
        state.dataIndex += 1
    return
    yield


def Restore(self, state):
    state.dataIndex = 0
    return
    yield


def Dim(self, state):
    for item in self.items:
        state.validate(not state.values.has(item.name), "Variable " + item.name + " already exists")
        state.validate(len(item.bounds), "Dim statement is for arrays")
        state.values.set(item.name, NumberArray([bound + 1 for bound in item.bounds]))
    return
    yield


def Randomize(self, state):
    state.rng = createRNGWithRandomSeed()
    return
    yield


def End(self, state):
    state.nextLineNumber = None
    return
    yield


End.isBlockEnd = True


def Program(self, state):
    state.validate(state.program is self, "State must match program")
    maxLineNumber = max(self.statements)
    while state.nextLineNumber is not None:
        state.validate(state.nextLineNumber <= maxLineNumber, "Went out of bounds of the program")
        statement = self.statements.get(state.nextLineNumber)
        state.nextLineNumber += 1
        if statement is None or statement.process is None:
            continue
        state.statement = statement
        yield from statement.process(state)


class Output:
    def __init__(self, kind, string=None, numItems=None):
        self.kind, self.string, self.numItems = kind, string, numItems


class Node:
    """an AST node or statement: a JS object literal; evaluate and process are bound to it"""
    process = None

    def __init__(self, evaluate=None, **fields):
        if evaluate is not None:
            self.evaluate = types.MethodType(evaluate, self)
        self.__dict__.update(fields)

    def setProcess(self, process):
        self.process = types.MethodType(process, self)

    def processIs(self, process):
        return self.process is not None and self.process.__func__ is process


class Token:
    def __init__(self, kind, string, sourceLineNumber=None, userLineNumber=None):
        self.kind, self.string = kind, string
        self.sourceLineNumber, self.userLineNumber = sourceLineNumber, userLineNumber
        self.value = None


# lexer.js: the JS reads RegExp.lastMatch and rightContext after each test; here test keeps
# the last match.

isIdentifier = re.compile(r'[a-z_]([a-z0-9_]*)', re.I)
isNumber = re.compile(r'(([0-9]+(\.([0-9]*))?)|(\.[0-9]+)(e([+-]?)([0-9]+))?)', re.I)
isString = re.compile(r'"([^"]|(""))*"')
isKeyword = re.compile(r'((base)|(data)|(def)|(dim)|(end)|(for)|(go)|(gosub)|(goto)|(if)|(input)'
                       r'|(let)|(next)|(on)|(option)|(print)|(randomize)|(read)|(restore)'
                       r'|(return)|(step)|(stop)|(sub)|(then)|(to))', re.I)
isOperator = re.compile(r'(-|\+|\*|/|\^|\(|\)|(<[>=]?)|(>=?)|=|,|\$|;)')
isRem = re.compile(r'rem\s.*')
isWhitespace = re.compile(r'\s+')
isLineNumber = re.compile(r'[0-9]+')


def lex(string):
    sourceLineNumber = 0
    for line in string.split("\n"):
        sourceLineNumber += 1
        lastMatch = None
        userLineNumber = None

        def test(regex):
            nonlocal lastMatch
            m = regex.match(line)
            if m is None:
                return False
            lastMatch = m
            return True

        def consumeWhitespace():
            nonlocal line
            if test(isWhitespace):
                line = line[lastMatch.end():]

        def consume(kind):
            nonlocal line
            line = line[lastMatch.end():]
            return Token(kind, lastMatch.group(0), sourceLineNumber, userLineNumber)

        consumeWhitespace()

        if not test(isLineNumber):
            raise SyntaxError("At line %d: Expect line number: %s" % (sourceLineNumber, line))
        userLineNumber = int(lastMatch.group(0))
        line = line[lastMatch.end():]
        yield Token("userLineNumber", lastMatch.group(0), sourceLineNumber, userLineNumber)

        consumeWhitespace()

        while len(line):
            if test(isKeyword):
                yield consume("keyword")
            elif test(isIdentifier):
                yield consume("identifier")
            elif test(isNumber):
                token = consume("number")
                token.value = float(token.string)
                yield token
            elif test(isString):
                token = consume("string")
                token.value = ""
                i = 1
                while i < len(token.string) - 1:
                    char = token.string[i]
                    if char == "\"":
                        i += 1
                    token.value += char
                    i += 1
                yield token
            elif test(isOperator):
                yield consume("operator")
            elif test(isRem):
                yield consume("remark")
            else:
                raise SyntaxError("At line %d: Cannot lex token: %s" % (sourceLineNumber, line))
            consumeWhitespace()

        # Note: this is necessary for the parser, which may look-ahead without checking if we're
        # done. Fortunately, it won't look-ahead past a newLine.
        yield Token("newLine", "\n", sourceLineNumber, userLineNumber)


# parser.js

isDigits = re.compile(r'[0-9]+$')


class ProgramNode(Node):
    """parser.js's program object: {process: Basic.Program, statements, data, base}"""

    def __init__(self):
        Node.__init__(self, statements={}, data=[], base=0)
        self.setProcess(Program)


def parse(tokenizer):
    program = None
    pushBackBuffer = []

    def nextToken():
        if pushBackBuffer:
            return pushBackBuffer.pop()
        for result in tokenizer:
            return result
        return Token("endOfFile", "<end of file>")

    def pushToken(token):
        pushBackBuffer.append(token)

    def peekToken():
        result = nextToken()
        pushToken(result)
        return result

    def consumeKind(kind):
        token = nextToken()
        if token.kind != kind:
            raise SyntaxError("At %s: expected %s but got: %s" % (token.sourceLineNumber, kind, token.string))
        return token

    def consumeToken(string):
        token = nextToken()
        if token.string.lower() != string.lower():
            raise SyntaxError("At %s: expected %s but got: %s" % (token.sourceLineNumber, string, token.string))
        return token

    def parseVariable():
        name = consumeKind("identifier").string
        result = Node(Variable, name=name, parameters=[])
        if peekToken().string == "(":
            while True:
                nextToken()
                result.parameters.append(parseNumericExpression())
                if peekToken().string != ",":
                    break
            consumeToken(")")
        return result

    def parseNumericExpression():
        def parsePrimary():
            token = nextToken()
            kind = token.kind
            if kind == "identifier":
                result = Node(NumberApply, name=token.string, parameters=[])
                if peekToken().string == "(":
                    while True:
                        nextToken()
                        result.parameters.append(parseNumericExpression())
                        if peekToken().string != ",":
                            break
                    consumeToken(")")
                return result
            if kind == "number":
                return Node(Const, value=token.value)
            if kind == "operator":
                if token.string == "(":
                    result = parseNumericExpression()
                    consumeToken(")")
                    return result
            raise SyntaxError("At %s: expected identifier, number, or (, but got: %s"
                              % (token.sourceLineNumber, token.string))

        def parseFactor():
            primary = parsePrimary()
            ok = True
            while ok:
                if peekToken().string == "^":
                    nextToken()
                    primary = Node(NumberPow, left=primary, right=parsePrimary())
                else:
                    ok = False
            return primary

        def parseTerm():
            factor = parseFactor()
            ok = True
            while ok:
                s = peekToken().string
                if s == "*":
                    nextToken()
                    factor = Node(NumberMul, left=factor, right=parseFactor())
                elif s == "/":
                    nextToken()
                    factor = Node(NumberDiv, left=factor, right=parseFactor())
                else:
                    ok = False
            return factor

        # Only the leading term in Basic can have a sign.
        negate = False
        s = peekToken().string
        if s == "+":
            nextToken()
        elif s == "-":
            negate = True
            nextToken()

        term = parseTerm()
        if negate:
            term = Node(NumberNeg, term=term)

        ok = True
        while ok:
            s = peekToken().string
            if s == "+":
                nextToken()
                term = Node(NumberAdd, left=term, right=parseTerm())
            elif s == "-":
                nextToken()
                term = Node(NumberSub, left=term, right=parseTerm())
            else:
                ok = False
        return term

    def parseConstant():
        s = peekToken().string
        if s == "+":
            nextToken()
            return consumeKind("number").value
        if s == "-":
            nextToken()
            return -consumeKind("number").value
        if isStringExpression():
            return consumeKind("string").value
        return consumeKind("number").value

    def parseStringExpression():
        token = nextToken()
        if token.kind == "string":
            return Node(Const, value=token.value)
        if token.kind == "identifier":
            consumeToken("$")
            return Node(StringVar, name=token.string)
        raise SyntaxError("At %s: expected string expression but got %s" % (token.sourceLineNumber, token.string))

    def isStringExpression():
        # A string expression must start with a string variable or a string constant.
        token = nextToken()
        if token.kind == "string":
            pushToken(token)
            return True
        if token.kind == "identifier":
            result = peekToken().string == "$"
            pushToken(token)
            return result
        pushToken(token)
        return False

    def parseRelationalExpression():
        if isStringExpression():
            left = parseStringExpression()
            operator = nextToken()
            evaluate = {"=": Equals, "<>": NotEquals}.get(operator.string)
            if evaluate is None:
                raise SyntaxError("At %s: expected a string comparison operator but got: %s"
                                  % (operator.sourceLineNumber, operator.string))
            return Node(evaluate, left=left, right=parseStringExpression())

        left = parseNumericExpression()
        operator = nextToken()
        evaluate = {"=": Equals, "<>": NotEquals, "<": LessThan, ">": GreaterThan,
                    "<=": LessEqual, ">=": GreaterEqual}.get(operator.string)
        if evaluate is None:
            raise SyntaxError("At %s: expected a numeric comparison operator but got: %s"
                              % (operator.sourceLineNumber, operator.string))
        return Node(evaluate, left=left, right=parseNumericExpression())

    def parseNonNegativeInteger():
        token = nextToken()
        if not isDigits.match(token.string):
            raise SyntaxError("At %s: expected a line number but got: %s" % (token.sourceLineNumber, token.string))
        return token.value

    def parseGoToStatement(statement):
        statement.setProcess(GoTo)
        statement.target = parseNonNegativeInteger()

    def parseGoSubStatement(statement):
        statement.setProcess(GoSub)
        statement.target = parseNonNegativeInteger()

    def parseStatement():
        statement = Node()
        statement.lineNumber = consumeKind("userLineNumber").userLineNumber
        program.statements[statement.lineNumber] = statement

        command = nextToken()
        statement.sourceLineNumber = command.sourceLineNumber
        if command.kind == "keyword":
            word = command.string.lower()
            if word == "def":
                statement.setProcess(Def)
                statement.name = consumeKind("identifier")
                statement.parameters = []
                if peekToken().string == "(":
                    while True:
                        nextToken()
                        statement.parameters.append(consumeKind("identifier"))
                        if peekToken().string != ",":
                            break
                statement.expression = parseNumericExpression()
            elif word == "let":
                statement.setProcess(Let)
                statement.variable = parseVariable()
                consumeToken("=")
                if statement.processIs(Let):
                    statement.expression = parseNumericExpression()
                else:
                    statement.expression = parseStringExpression()
            elif word == "go":
                nxt = nextToken()
                if nxt.string == "to":
                    parseGoToStatement(statement)
                elif nxt.string == "sub":
                    parseGoSubStatement(statement)
                else:
                    raise SyntaxError("At %s: expected to or sub but got: %s" % (nxt.sourceLineNumber, nxt.string))
            elif word == "goto":
                parseGoToStatement(statement)
            elif word == "gosub":
                parseGoSubStatement(statement)
            elif word == "if":
                statement.setProcess(If)
                statement.condition = parseRelationalExpression()
                consumeToken("then")
                statement.target = parseNonNegativeInteger()
            elif word == "return":
                statement.setProcess(Return)
            elif word == "stop":
                statement.setProcess(Stop)
            elif word == "on":
                statement.setProcess(On)
                statement.expression = parseNumericExpression()
                if peekToken().string == "go":
                    consumeToken("go")
                    consumeToken("to")
                else:
                    consumeToken("goto")
                statement.targets = []
                while True:
                    statement.targets.append(parseNonNegativeInteger())
                    if peekToken().string != ",":
                        break
                    nextToken()
            elif word == "for":
                statement.setProcess(For)
                statement.variable = consumeKind("identifier").string
                consumeToken("=")
                statement.initial = parseNumericExpression()
                consumeToken("to")
                statement.limit = parseNumericExpression()
                if peekToken().string == "step":
                    nextToken()
                    statement.step = parseNumericExpression()
                else:
                    statement.step = Node(Const, value=1.0)
                consumeKind("newLine")
                lastStatement = parseStatements()
                if not lastStatement.processIs(Next):
                    raise SyntaxError("At %s: expected next statement" % lastStatement.sourceLineNumber)
                if lastStatement.variable != statement.variable:
                    raise SyntaxError("At %s: expected next for %s but got %s"
                                      % (lastStatement.sourceLineNumber, statement.variable, lastStatement.variable))
                lastStatement.target = statement
                statement.target = lastStatement
                return statement
            elif word == "next":
                statement.setProcess(Next)
                statement.variable = consumeKind("identifier").string
            elif word == "print":
                statement.setProcess(Print)
                statement.items = []
                ok = True
                while ok:
                    s = peekToken().string
                    if s == ",":
                        nextToken()
                        statement.items.append(Node(kind="comma"))
                    elif s == ";":
                        nextToken()
                    elif s == "tab":
                        nextToken()
                        consumeToken("(")
                        statement.items.append(Node(kind="tab", value=parseNumericExpression()))
                    elif s == "\n":
                        ok = False
                    elif isStringExpression():
                        statement.items.append(Node(kind="string", value=parseStringExpression()))
                    else:
                        statement.items.append(Node(kind="number", value=parseNumericExpression()))
            elif word == "input":
                statement.setProcess(Input)
                statement.items = []
                while True:
                    stament.items.append(parseVariable())  # noqa: F821 (sic: a typo in the JS)
                    if peekToken().string != ",":
                        break
                    nextToken()
            elif word == "read":
                statement.setProcess(Read)
                statement.items = []
                while True:
                    stament.items.append(parseVariable())  # noqa: F821 (sic)
                    if peekToken().string != ",":
                        break
                    nextToken()
            elif word == "restore":
                statement.setProcess(Restore)
            elif word == "data":
                while True:
                    program.data.append(parseConstant())
                    if peekToken().string != ",":
                        break
                    nextToken()
            elif word == "dim":
                statement.setProcess(Dim)
                statement.items = []
                while True:
                    name = consumeKind("identifier").string
                    consumeToken("(")
                    bounds = [parseNonNegativeInteger()]
                    if peekToken().string == ",":
                        nextToken()
                        bounds.append(parseNonNegativeInteger())
                    consumeToken(")")
                    statement.items.append(Node(name=name, bounds=bounds))
                    if peekToken().string != ",":
                        break
                    consumeToken(",")
            elif word == "option":
                consumeToken("base")
                base = parseNonNegativeInteger()
                if base != 0 and base != 1:
                    raise SyntaxError("At %s: unexpected base: %s" % (command.sourceLineNumber, base))
                program.base = base
            elif word == "randomize":
                statement.setProcess(Randomize)
            elif word == "end":
                statement.setProcess(End)
            else:
                raise SyntaxError("At %s: unexpected command but got: %s" % (command.sourceLineNumber, command.string))
        elif command.kind == "remark":
            pass  # Just ignore it.
        else:
            raise SyntaxError("At %s: expected command but got: %s (of kind %s)"
                              % (command.sourceLineNumber, command.string, command.kind))

        consumeKind("newLine")
        return statement

    def parseStatements():
        while True:
            statement = parseStatement()
            if statement.process is not None and getattr(statement.process, 'isBlockEnd', False):
                return statement

    class Parser:
        def program(self):
            nonlocal program
            program = ProgramNode()
            lastStatement = parseStatements()
            if not lastStatement.processIs(End):
                raise SyntaxError("At %s: expected end" % lastStatement.sourceLineNumber)
            return program

        def statement(self, program_):
            nonlocal program
            program = program_
            return parseStatement()

    return Parser()


# basic.js

def prepare(string):
    program = parse(lex(string)).program()
    return program.process(State(program))


def simulate(program, inputs=None):
    inputs = [] if inputs is None else inputs
    result = ""
    args = None
    while True:
        try:
            nxt = program.send(args)
        except StopIteration:
            break
        args = None
        if nxt.kind == "output":
            result += nxt.string + "\n"
            continue
        if nxt.kind == "input":
            args = inputs[:nxt.numItems]
            del inputs[:nxt.numItems]
            continue
    return result


DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'basic_data', 'tests.json')


def load_tests():
    """benchmark.js's (program, expected output) pairs"""
    with open(DATA) as f:
        return [(t['program'], t['expected']) for t in json.load(f)]


# A JetStream iteration (the five programs once) is ~40 ms on CPython 3.10, so this runs them
# REPEAT times.
REPEAT = 3


def run_one_iteration(tests):
    return [simulate(prepare(program)) for _ in range(REPEAT) for program, _ in tests]


def check(tests, results):
    assert len(results) == REPEAT * len(tests)
    for (program, expected), result in zip(tests * REPEAT, results):
        assert result == expected, (program, result)


def bench(loops, tests):
    t = pyperf.perf_counter()
    for _ in range(loops):
        check(tests, run_one_iteration(tests))
    return pyperf.perf_counter() - t


if __name__ == "__main__":
    runner = pyperf.Runner()
    runner.metadata['description'] = "JetStream 3's Basic: a BASIC interpreter running five programs"
    runner.bench_time_func('basic', bench, load_tests())
