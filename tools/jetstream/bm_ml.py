"""
Feedforward neural networks trained by backpropagation on small boolean data sets (XOR, AND, OR,
a three-class problem and a 16-point two-class one), several networks each, using ml.js's dense
Matrix class (rows are lists; generic get/set, apply with callbacks, transposed views). One
iteration is benchmark.js's five tests with 4 networks each where JetStream's has 14 (NETWORKS).

Python port of JetStream 3's ML (workloads/ARES-6/ML), originally from ml.js (ml-matrix and
feedforward-neural-networks, Copyright (c) 2015 ml.js) packaged for ARES-6 by Apple; licence in
licenses/ml.txt. Math.random is JetStream's seeded one (Robert Jenkins' hash), reset per
iteration, so the weights and predictions are the same every time.
"""

import json
import math

import pyperf


class SeededRandom:
    """JetStream's deterministic Math.random (Robert Jenkins' 32 bit integer hash)"""
    INITIAL_SEED = 49734321

    def __init__(self):
        self.seed = self.INITIAL_SEED

    def reset(self):
        self.seed = self.INITIAL_SEED

    def __call__(self):
        s = self.seed
        s = ((s + 0x7ed55d16) + (s << 12)) & 0xffffffff
        s = ((s ^ 0xc761c23c) ^ (s >> 19)) & 0xffffffff
        s = ((s + 0x165667b1) + (s << 5)) & 0xffffffff
        s = ((s + 0xd3a2646c) ^ (s << 9)) & 0xffffffff
        s = ((s + 0xfd7046c5) + (s << 3)) & 0xffffffff
        s = ((s ^ 0xb55a4f09) ^ (s >> 16)) & 0xffffffff
        self.seed = s
        return s / 4294967296.0


random = SeededRandom()


# ml-matrix: the part of AbstractMatrix the networks use

class AbstractMatrix:
    klass = 'Matrix'

    @staticmethod
    def species():
        return Matrix

    @classmethod
    def empty(cls, rows, columns):
        return cls(rows, columns)

    @classmethod
    def zeros(cls, rows, columns):
        return cls.empty(rows, columns).fill(0)

    @classmethod
    def rand(cls, rows, columns, rng=None):
        if rng is None:
            rng = random
        matrix = cls.empty(rows, columns)
        for i in range(rows):
            for j in range(columns):
                matrix.set(i, j, rng())
        return matrix

    @classmethod
    def checkMatrix(cls, value):
        return value if Matrix.isMatrix(value) else cls(value)

    @staticmethod
    def isMatrix(value):
        return value is not None and getattr(value, 'klass', None) == 'Matrix'

    @property
    def size(self):
        return self.rows * self.columns

    def apply(self, callback):
        ii = self.rows
        jj = self.columns
        for i in range(ii):
            for j in range(jj):
                callback(self, i, j)
        return self

    def to1DArray(self):
        array = [None] * self.size
        for i in range(self.rows):
            for j in range(self.columns):
                array[i * self.columns + j] = self.get(i, j)
        return array

    def fill(self, value):
        for i in range(self.rows):
            for j in range(self.columns):
                self.set(i, j, value)
        return self

    def addRowVector(self, vector):
        vector = checkRowVector(self, vector)
        for i in range(self.rows):
            for j in range(self.columns):
                self.set(i, j, self.get(i, j) + vector[j])
        return self

    def divColumnVector(self, vector):
        vector = checkColumnVector(self, vector)
        for i in range(self.rows):
            for j in range(self.columns):
                self.set(i, j, self.get(i, j) / vector[i])
        return self

    def maxRowIndex(self, row):
        checkRowIndex(self, row)
        v = self.get(row, 0)
        idx = [row, 0]
        for i in range(1, self.columns):
            if self.get(row, i) > v:
                v = self.get(row, i)
                idx[1] = i
        return idx

    def mmul(self, other):
        other = self.species().checkMatrix(other)
        m = self.rows
        n = self.columns
        p = other.columns
        result = self.species()(m, p)
        Bcolj = [None] * n
        for j in range(p):
            for k in range(n):
                Bcolj[k] = other.get(k, j)
            for i in range(m):
                s = 0
                for k in range(n):
                    s += self.get(i, k) * Bcolj[k]
                result.set(i, j, s)
        return result

    def transposeView(self):
        return MatrixTransposeView(self)

    # the generated operators: add/mul with a scalar (S) or a matrix (M)
    def add(self, value):
        if isinstance(value, (int, float)):
            return self.addS(value)
        return self.addM(value)

    def addS(self, value):
        for i in range(self.rows):
            for j in range(self.columns):
                self.set(i, j, self.get(i, j) + value)
        return self

    def addM(self, matrix):
        matrix = self.species().checkMatrix(matrix)
        checkDimensions(self, matrix)
        for i in range(self.rows):
            for j in range(self.columns):
                self.set(i, j, self.get(i, j) + matrix.get(i, j))
        return self

    def mul(self, value):
        if isinstance(value, (int, float)):
            return self.mulS(value)
        return self.mulM(value)

    def mulS(self, value):
        for i in range(self.rows):
            for j in range(self.columns):
                self.set(i, j, self.get(i, j) * value)
        return self

    def mulM(self, matrix):
        matrix = self.species().checkMatrix(matrix)
        checkDimensions(self, matrix)
        for i in range(self.rows):
            for j in range(self.columns):
                self.set(i, j, self.get(i, j) * matrix.get(i, j))
        return self


def checkDimensions(matrix, otherMatrix):
    if matrix.rows != otherMatrix.rows or matrix.columns != otherMatrix.columns:
        raise ValueError('Matrices dimensions must be equal')


def checkRowIndex(matrix, index, outer=False):
    maximum = matrix.rows if outer else matrix.rows - 1
    if index < 0 or index > maximum:
        raise IndexError('Row index out of range')


def checkRowVector(matrix, vector):
    if hasattr(vector, 'to1DArray'):
        vector = vector.to1DArray()
    if len(vector) != matrix.columns:
        raise ValueError('vector size must be the same as the number of columns')
    return vector


def checkColumnVector(matrix, vector):
    if hasattr(vector, 'to1DArray'):
        vector = vector.to1DArray()
    if len(vector) != matrix.rows:
        raise ValueError('vector size must be the same as the number of rows')
    return vector


class Matrix(AbstractMatrix, list):
    """rows are lists, as ml-matrix's Matrix is an Array of Arrays"""

    def __init__(self, nRows, nColumns=None):
        if isinstance(nRows, AbstractMatrix):
            nRows = [[nRows.get(i, j) for j in range(nRows.columns)] for i in range(nRows.rows)]
        if isinstance(nRows, int) and nRows > 0:
            if not (isinstance(nColumns, int) and nColumns > 0):
                raise TypeError('nColumns must be a positive integer')
            list.__init__(self, [[None] * nColumns for _ in range(nRows)])
        elif isinstance(nRows, list):
            matrix = nRows
            nRows = len(matrix)
            nColumns = len(matrix[0])
            if nColumns == 0:
                raise TypeError('Data must be a 2D array with at least one element')
            list.__init__(self)
            for row in matrix:
                if len(row) != nColumns:
                    raise ValueError('Inconsistent array dimensions')
                self.append(list(row))
        else:
            raise TypeError('First argument must be a positive number or an array')
        self.rows = nRows
        self.columns = nColumns

    def set(self, rowIndex, columnIndex, value):
        self[rowIndex][columnIndex] = value
        return self

    def get(self, rowIndex, columnIndex):
        return self[rowIndex][columnIndex]

    def clone(self):
        newMatrix = self.species()(self.rows, self.columns)
        for row in range(self.rows):
            for column in range(self.columns):
                newMatrix.set(row, column, self.get(row, column))
        return newMatrix


class BaseView(AbstractMatrix):
    def __init__(self, matrix, rows, columns):
        self.matrix = matrix
        self.rows = rows
        self.columns = columns


class MatrixTransposeView(BaseView):
    def __init__(self, matrix):
        BaseView.__init__(self, matrix, matrix.columns, matrix.rows)

    def set(self, rowIndex, columnIndex, value):
        self.matrix.set(columnIndex, rowIndex, value)
        return self

    def get(self, rowIndex, columnIndex):
        return self.matrix.get(columnIndex, rowIndex)


# feedforward-neural-networks utils.js

def sumRow(matrix):
    total = Matrix.zeros(matrix.rows, 1)
    for i in range(matrix.rows):
        for j in range(matrix.columns):
            total[i][0] += matrix[i][j]
    return total


def sumCol(matrix):
    total = Matrix.zeros(1, matrix.columns)
    for i in range(matrix.rows):
        for j in range(matrix.columns):
            total[0][j] += matrix[i][j]
    return total


def labelKey(label):
    """the property name JS makes of a label (lists of numbers become 'a,b')"""
    return tuple(label) if isinstance(label, list) else label


def dictOutputs(array):
    inputs, outputs, index = {}, {}, 0
    for label in array:
        key = labelKey(label)
        if key not in inputs:
            inputs[key] = index
            outputs[index] = label
            index += 1
    return {'inputs': inputs, 'outputs': outputs}


# feedforward-neural-networks activationFunctions.js

def logistic(val):
    return 1 / (1 + math.exp(-val))


def expELU(val, param):
    return param * (math.exp(val) - 1) if val < 0 else val


def softExponential(val, param):
    if param < 0:
        return -math.log(1 - param * (val + param)) / param
    if param > 0:
        return ((math.exp(param * val) - 1) / param) + param
    return val


def softExponentialPrime(val, param):
    if param < 0:
        return 1 / (1 - param * (param + val))
    return math.exp(param * val)


# (activation, derivate, number of parameters the activation takes)
ACTIVATION_FUNCTIONS = {
    'tanh': (math.tanh, lambda val: 1 - (val * val), 1),
    'identity': (lambda val: val, lambda val: 1, 1),
    'logistic': (logistic, lambda val: logistic(val) * (1 - logistic(val)), 1),
    'arctan': (math.atan, lambda val: 1 / (val * val + 1), 1),
    'softsign': (lambda val: val / (1 + abs(val)),
                 lambda val: 1 / ((1 + abs(val)) * (1 + abs(val))), 1),
    'relu': (lambda val: 0 if val < 0 else val, lambda val: 0 if val < 0 else 1, 1),
    'softplus': (lambda val: math.log(1 + math.exp(val)), lambda val: 1 / (1 + math.exp(-val)), 1),
    'bent': (lambda val: ((math.sqrt(val * val + 1) - 1) / 2) + val,
             lambda val: (val / (2 * math.sqrt(val * val + 1))) + 1, 1),
    'sinusoid': (math.sin, math.cos, 1),
    'sinc': (lambda val: 1 if val == 0 else math.sin(val) / val,
             lambda val: 0 if val == 0 else (math.cos(val) / val) - (math.sin(val) / (val * val)),
             1),
    'gaussian': (lambda val: math.exp(-(val * val)),
                 lambda val: -2 * val * math.exp(-(val * val)), 1),
    'parametric-relu': (lambda val, param: param * val if val < 0 else val,
                        lambda val, param: param if val < 0 else 1, 2),
    'exponential-elu': (expELU, lambda val, param: expELU(val, param) + param if val < 0 else 1, 2),
    'soft-exponential': (softExponential, softExponentialPrime, 2),
}


# feedforward-neural-networks Layer.js, OutputLayer.js

class Layer:
    def __init__(self, options):
        self.inputSize = options.get('inputSize')
        self.outputSize = options.get('outputSize')
        self.regularization = options.get('regularization')
        self.epsilon = options.get('epsilon')
        self.activation = options.get('activation')
        self.activationParam = options.get('activationParam')

        activation, derivate, params = ACTIVATION_FUNCTIONS[options['activation']]
        if params > 1:
            param = options.get('activationParam')
            actFunction = lambda val: activation(val, param)
            derFunction = lambda val: derivate(val, param)
        else:
            actFunction, derFunction = activation, derivate

        def activationFunction(m, i, j):
            m[i][j] = actFunction(m[i][j])

        def derivateFunction(m, i, j):
            m[i][j] = derFunction(m[i][j])

        self.activationFunction = activationFunction
        self.derivate = derivateFunction

        if options.get('model'):
            # load model
            self.W = Matrix.checkMatrix(options['W'])
            self.b = Matrix.checkMatrix(options['b'])
        else:
            self.W = Matrix.rand(self.inputSize, self.outputSize)
            self.b = Matrix.zeros(1, self.outputSize)
            root = math.sqrt(options['inputSize'])

            def scale(m, i, j):
                m[i][j] /= root
            self.W.apply(scale)

    def forward(self, X):
        z = X.mmul(self.W).addRowVector(self.b)
        z.apply(self.activationFunction)
        self.a = z.clone()
        return z

    def backpropagation(self, delta, a):
        self.dW = a.transposeView().mmul(delta)
        self.db = sumCol(delta)
        aCopy = a.clone()
        return delta.mmul(self.W.transposeView()).mul(aCopy.apply(self.derivate))

    def update(self):
        self.dW.add(self.W.clone().mul(self.regularization))
        self.W.add(self.dW.mul(-self.epsilon))
        self.b.add(self.db.mul(-self.epsilon))

    def toJSON(self):
        return {
            'model': 'Layer', 'inputSize': self.inputSize, 'outputSize': self.outputSize,
            'regularization': self.regularization, 'epsilon': self.epsilon,
            'activation': self.activation, 'W': self.W, 'b': self.b,
        }

    @staticmethod
    def load(model):
        if model['model'] != 'Layer':
            raise ValueError('the current model is not a Layer model')
        return Layer(model)


class OutputLayer(Layer):
    def __init__(self, options):
        Layer.__init__(self, options)

        def activationFunction(m, i, j):
            m[i][j] = math.exp(m[i][j])
        self.activationFunction = activationFunction

    @staticmethod
    def load(model):
        if model['model'] != 'Layer':
            raise ValueError('the current model is not a Layer model')
        return OutputLayer(model)


# feedforward-neural-networks FeedForwardNeuralNetwork.js

class FeedForwardNeuralNetwork:
    def __init__(self, options=None):
        options = options or {}
        if options.get('model'):
            # load network
            self.hiddenLayers = options['hiddenLayers']
            self.iterations = options['iterations']
            self.learningRate = options['learningRate']
            self.regularization = options['regularization']
            self.dicts = options['dicts']
            self.activation = options['activation']
            self.activationParam = options['activationParam']
            layers = options['layers']
            self.model = [Layer.load(layer) for layer in layers[:-1]]
            self.model.append(OutputLayer.load(layers[-1]))
        else:
            self.hiddenLayers = options.get('hiddenLayers', [10])
            self.iterations = options.get('iterations', 50)
            self.learningRate = options.get('learningRate', 0.01)
            self.regularization = options.get('regularization', 0.01)
            self.activation = options.get('activation', 'tanh')
            self.activationParam = options.get('activationParam', 1)
            # The JS tests `activation in Object.keys(ACTIVATION_FUNCTIONS)`, which asks whether
            # the name is an index of that array: never, so every network uses tanh.
            if self.activation not in [str(i) for i in range(len(ACTIVATION_FUNCTIONS))]:
                self.activation = 'tanh'

    def buildNetwork(self, inputSize, outputSize):
        size = 2 + (len(self.hiddenLayers) - 1)
        common = {'activation': self.activation, 'activationParam': self.activationParam,
                  'regularization': self.regularization, 'epsilon': self.learningRate}
        self.model = [None] * size
        self.model[0] = Layer(dict(common, inputSize=inputSize, outputSize=self.hiddenLayers[0]))
        for i in range(1, len(self.hiddenLayers)):
            self.model[i] = Layer(dict(common, inputSize=self.hiddenLayers[i - 1],
                                       outputSize=self.hiddenLayers[i]))
        self.model[size - 1] = OutputLayer(dict(common, inputSize=self.hiddenLayers[-1],
                                                outputSize=outputSize))

    def train(self, features, labels):
        features = Matrix.checkMatrix(features)
        self.dicts = dictOutputs(labels)
        inputSize = features.columns
        outputSize = len(self.dicts['inputs'])
        self.buildNetwork(inputSize, outputSize)
        for _ in range(self.iterations):
            probabilities = self.propagate(features)
            self.backpropagation(features, labels, probabilities)

    def propagate(self, X):
        inp = X
        for layer in self.model:
            inp = layer.forward(inp)
        # get probabilities
        return inp.divColumnVector(sumRow(inp))

    def backpropagation(self, features, labels, probabilities):
        inputs = self.dicts['inputs']
        for i in range(len(probabilities)):
            probabilities[i][inputs[labelKey(labels[i])]] -= 1
        # remember, the last delta doesn't matter
        delta = probabilities
        for i in range(len(self.model) - 1, -1, -1):
            a = self.model[i - 1].a if i > 0 else features
            delta = self.model[i].backpropagation(delta, a)
        for layer in self.model:
            layer.update()

    def predict(self, features):
        features = Matrix.checkMatrix(features)
        outputs = [None] * features.rows
        probabilities = self.propagate(features)
        for i in range(features.rows):
            outputs[i] = self.dicts['outputs'][probabilities.maxRowIndex(i)[1]]
        return outputs

    def toJSON(self):
        return {
            'model': 'FNN', 'hiddenLayers': self.hiddenLayers, 'iterations': self.iterations,
            'learningRate': self.learningRate, 'regularization': self.regularization,
            'activation': self.activation, 'activationParam': self.activationParam,
            'dicts': self.dicts, 'layers': [layer.toJSON() for layer in self.model],
        }

    @staticmethod
    def load(model):
        if model['model'] != 'FNN':
            raise ValueError('the current model is not a feed forward network')
        return FeedForwardNeuralNetwork(model)


def toJSONString(network):
    """JSON.stringify(network): dict keys become strings, as JS property names are"""
    def plain(value):
        if hasattr(value, 'toJSON'):
            value = value.toJSON()
        if isinstance(value, dict):
            return {(','.join(map(str, k)) if isinstance(k, tuple) else
                     ('true' if k is True else 'false' if k is False else str(k))): plain(v)
                    for k, v in value.items()}
        if isinstance(value, list):
            return [plain(v) for v in value]
        return value
    return json.dumps(plain(network))


def fromJSONString(text):
    """JSON.parse, giving back the label keys and output indices the network looks up"""
    model = json.loads(text)
    outputs = {int(k): v for k, v in model['dicts']['outputs'].items()}
    model['dicts'] = {'inputs': {labelKey(v): int(k) for k, v in outputs.items()},
                      'outputs': outputs}
    return model


# JetStream trains a network per activation function name, 14 a test (all tanh, as above);
# that is ~1.2 s on CPython 3.10, so this trains the first NETWORKS of them.
NETWORKS = 4
FUNCTIONS = list(ACTIVATION_FUNCTIONS)[:NETWORKS]


def run_one_iteration(record):
    """benchmark.js's five tests; record gets each prediction and the network that made it"""
    random.reset()

    def done(nn, results):
        record.append((results, nn))

    # Training the neural network with XOR operator
    trainingSet = Matrix([[0, 0], [0, 1], [1, 0], [1, 1]])
    predictions = [False, True, True, False]
    for name in FUNCTIONS:
        xorNN = FeedForwardNeuralNetwork({'hiddenLayers': [4], 'iterations': 40,
                                          'learningRate': 0.3, 'activation': name})
        xorNN.train(trainingSet, predictions)
        done(xorNN, xorNN.predict(trainingSet))

    # Training the neural network with AND operator
    trainingSet = [[0, 0], [0, 1], [1, 0], [1, 1]]
    predictions = [[1, 0], [1, 0], [1, 0], [0, 1]]
    for name in FUNCTIONS:
        andNN = FeedForwardNeuralNetwork({'hiddenLayers': [3], 'iterations': 75,
                                          'learningRate': 0.3, 'activation': name})
        andNN.train(trainingSet, predictions)
        done(andNN, andNN.predict(trainingSet))

    # Export and import
    trainingSet = [[0, 0], [0, 1], [1, 0], [1, 1]]
    predictions = [0, 1, 1, 1]
    for name in FUNCTIONS:
        orNN = FeedForwardNeuralNetwork({'hiddenLayers': [4], 'iterations': 40,
                                         'learningRate': 0.3, 'activation': name})
        orNN.train(trainingSet, predictions)
        model = fromJSONString(toJSONString(orNN))
        networkNN = FeedForwardNeuralNetwork.load(model)
        done(networkNN, networkNN.predict(trainingSet))

    # Multiclass clasification
    trainingSet = [[0, 0], [0, 1], [1, 0], [1, 1]]
    predictions = [2, 0, 1, 0]
    for name in FUNCTIONS:
        nn = FeedForwardNeuralNetwork({'hiddenLayers': [4], 'iterations': 40,
                                       'learningRate': 0.5, 'activation': name})
        nn.train(trainingSet, predictions)
        done(nn, nn.predict(trainingSet))

    # Big case
    trainingSet = [[1, 1], [1, 2], [2, 1], [2, 2], [3, 1], [1, 3], [1, 4], [4, 1],
                   [6, 1], [6, 2], [6, 3], [6, 4], [6, 5], [5, 5], [4, 5], [3, 5]]
    predictions = [[1, 0]] * 8 + [[0, 1]] * 8
    for name in FUNCTIONS:
        nn = FeedForwardNeuralNetwork({'hiddenLayers': [20], 'iterations': 60,
                                       'learningRate': 0.01, 'activation': name})
        nn.train(trainingSet, predictions)
        result = nn.predict([[5, 4]])
        assert result[0][0] < result[0][1]
        done(nn, result)


# What node gives for the same run (ml.js's own check is only the Big case's assert): the
# predictions of all the networks, and the sum of the final weights and biases of each test's.
# Those sums are bit-exact with V8's fdlibm exp and tanh in place of math's; with the platform's
# libm they differ in the last few bits, hence the tolerance.
EXPECTED_PREDICTIONS = (
    [[False, True, True, True], [False, True, True, False], [False, True, True, True],
     [False, True, True, True]],
    [[[1, 0], [1, 0], [1, 0], [0, 1]]] * NETWORKS,
    [[0, 1, 1, 1]] * NETWORKS, [[2, 0, 1, 0]] * NETWORKS, [[[0, 1]]] * NETWORKS)
EXPECTED_WEIGHT_SUMS = (31.026239467463398, 14.30963282048512, 31.21634691434674,
                        29.02487551210526, 67.82512409622419)


def weight_sum(nn):
    return math.fsum(v for layer in nn.model for m in (layer.W, layer.b) for row in m for v in row)


def check(record):
    assert len(record) == 5 * NETWORKS
    for t in range(5):
        tests = record[t * NETWORKS:(t + 1) * NETWORKS]
        assert [r for r, _ in tests] == EXPECTED_PREDICTIONS[t], t
        total = math.fsum(weight_sum(nn) for _, nn in tests)
        assert abs(total - EXPECTED_WEIGHT_SUMS[t]) < 1e-12 * EXPECTED_WEIGHT_SUMS[t], (t, total)


def bench(loops):
    t = pyperf.perf_counter()
    for _ in range(loops):
        record = []
        run_one_iteration(record)
        check(record)
    return pyperf.perf_counter() - t


if __name__ == "__main__":
    runner = pyperf.Runner()
    runner.metadata['description'] = ("JetStream 3's ML: feedforward neural networks "
                                      "(ml.js) trained by backpropagation")
    runner.bench_time_func('ml', bench)
