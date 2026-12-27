"""
Change-point segmentation of two performance-measurement time series (3700 and 2310 values),
as WebKit's perf dashboard does it: each series is cut into grids of 500 points, and each grid
into the segmentation that minimises the sum of the segments' n*log(variance) plus a Birge and
Massart penalty, by dynamic programming over a precomputed upper-triangular cost matrix (both
held in float32, as the JS's Float32Arrays are), for 1, 2, ... segments until the penalised cost
stops improving. One iteration segments the first grid of the first series; JetStream's
iteration does all 13 grids of both (see GRIDS).

Python port of JetStream 3's segmentation (workloads/segmentation), originally from WebKit's
perf dashboard (Statistics.js, Apple); licence in licenses/segmentation.txt. JetStream runs
each series' segmentation as a task in a Web Worker; here they run in turn, single-threaded.
"""

import json
import math
import os
from array import array

import pyperf


def js_sqrt(x):
    """Math.sqrt: NaN for a negative (a variance can come out just below 0 when rounded)"""
    return math.sqrt(x) if x >= 0 else math.nan


class Statistics:
    """the part of Statistics.js the segmentation uses"""

    @staticmethod
    def sampleStandardDeviation(numberOfSamples, sum, squareSum):
        # With sum and sum of squares, we can compute the sample standard deviation in O(1).
        if numberOfSamples < 2:
            return 0
        return js_sqrt(squareSum / (numberOfSamples - 1)
                       - sum * sum / (numberOfSamples - 1) / numberOfSamples)

    debuggingSegmentation = False

    @staticmethod
    def segmentTimeSeriesByMaximizingSchwarzCriterion(values, segmentCountWeight, gridSize,
                                                     grids=None):
        # Split the time series into grids since splitIntoSegmentsUntilGoodEnough is O(n^2).
        # (grids: how many of them to do; None for all, as in the JS)
        gridLength = gridSize or 500
        totalSegmentation = [0]
        gridCount = 0
        gridTotal = int(math.ceil(len(values) / gridLength))
        if grids is not None:
            gridTotal = min(gridTotal, grids)
        while gridCount < gridTotal:
            gridValues = values[gridCount * gridLength:(gridCount + 1) * gridLength]
            segmentation = splitIntoSegmentsUntilGoodEnough(gridValues, segmentCountWeight)
            for i in range(1, len(segmentation) - 1):
                totalSegmentation.append(gridCount * gridLength + segmentation[i])
            gridCount += 1
        totalSegmentation.append(len(values))
        return totalSegmentation


def splitIntoSegmentsUntilGoodEnough(values, BirgeAndMassartC):
    if len(values) < 2:
        return [0, len(values)]

    matrix = SampleVarianceUpperTriangularMatrix(values)

    SchwarzCriterionBeta = math.log1p(len(values) - 1) / len(values)

    BirgeAndMassartC = BirgeAndMassartC or 2.5  # Suggested by the authors.

    def BirgeAndMassartPenalization(segmentCount):
        return segmentCount * (1 + BirgeAndMassartC * math.log1p(len(values) / segmentCount - 1))

    segmentation = None
    minTotalCost = math.inf
    maxK = min(50, len(values))

    k = 1
    while k < maxK:
        result = findOptimalSegmentation(values, matrix, k)
        cost = result[1] / len(values)
        penalty = SchwarzCriterionBeta * BirgeAndMassartPenalization(k)
        if cost + penalty < minTotalCost:
            minTotalCost = cost + penalty
            segmentation = result[0]
        else:
            maxK = min(maxK, k + 3)
        k += 1

    return segmentation


def allocateCostUpperTriangularForSegmentation(values, segmentCount):
    # Dynamic programming. cost[i][k] = The cost to segmenting values up to i into k segments.
    cost = [None] * len(values)
    zeros = array('f', [0.0]) * (segmentCount + 1)
    for segmentEnd in range(len(values)):
        cost[segmentEnd] = array('f', zeros)
    return cost


def allocatePreviousNodeForSegmentation(values, segmentCount):
    # previousNode[i][k] = The start of the last segment in an optimal segmentation that ends at
    # i with k segments.
    previousNode = [None] * len(values)
    for i in range(len(values)):
        previousNode[i] = [None] * (segmentCount + 1)
    return previousNode


def findOptimalSegmentationInternal(cost, previousNode, values, costMatrix, segmentCount):
    cost[0] = array('f', [0.0])  # The cost of segmenting single value is always 0.
    previousNode[0] = [-1] + [None] * segmentCount  # the JS's [-1], read past its end
    for segmentStart in range(len(values)):
        costOfOptimalSegmentationThatEndAtCurrentStart = cost[segmentStart]
        for k in range(segmentCount):
            noSegmentationOfLenghtKEndsAtCurrentStart = previousNode[segmentStart][k] is None
            if noSegmentationOfLenghtKEndsAtCurrentStart:
                continue
            for segmentEnd in range(segmentStart + 1, len(values)):
                costOfOptimalSegmentationOfLengthK = costOfOptimalSegmentationThatEndAtCurrentStart[k]
                costOfCurrentSegment = costMatrix.costBetween(segmentStart, segmentEnd)
                totalCost = costOfOptimalSegmentationOfLengthK + costOfCurrentSegment
                if previousNode[segmentEnd][k + 1] is None or totalCost < cost[segmentEnd][k + 1]:
                    cost[segmentEnd][k + 1] = totalCost
                    previousNode[segmentEnd][k + 1] = segmentStart


def findOptimalSegmentation(values, costMatrix, segmentCount):
    """(segmentation, its cost)"""
    cost = allocateCostUpperTriangularForSegmentation(values, segmentCount)
    previousNode = allocatePreviousNodeForSegmentation(values, segmentCount)

    findOptimalSegmentationInternal(cost, previousNode, values, costMatrix, segmentCount)

    segmentEnd = len(values) - 1
    segmentation = [None] * (segmentCount + 1)
    segmentation[segmentCount] = len(values)
    for k in range(segmentCount, 0, -1):
        segmentEnd = previousNode[segmentEnd][k]
        segmentation[k - 1] = segmentEnd
    costOfOptimalSegmentation = cost[len(values) - 1][segmentCount]

    return segmentation, costOfOptimalSegmentation


class SampleVarianceUpperTriangularMatrix:
    def __init__(self, values):
        # The cost of segment (i, j].
        costMatrix = [None] * (len(values) - 1)
        for i in range(len(values) - 1):
            remainingValueCount = len(values) - i - 1
            costMatrix[i] = array('f', [0.0]) * remainingValueCount
            sum = values[i]
            squareSum = sum * sum
            costMatrix[i][0] = 0
            for j in range(i + 1, len(values)):
                currentValue = values[j]
                sum += currentValue
                squareSum += currentValue * currentValue
                sampleSize = j - i + 1
                stdev = Statistics.sampleStandardDeviation(sampleSize, sum, squareSum)
                costMatrix[i][j - i - 1] = sampleSize * math.log(stdev * stdev) if stdev > 0 else 0
        self.costMatrix = costMatrix

    def costBetween(self, frm, to):
        if frm >= len(self.costMatrix) or frm == to:
            return 0  # The cost of the segment that starts at the last data point is 0.
        return self.costMatrix[frm][to - frm - 1]


DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'segmentation_data', 'data.json')

# JetStream's iteration segments all 8 + 5 grids of the two series, 3.2 s on CPython 3.10, and
# each grid takes about as long; this does the first GRIDS grids of the first SERIES series.
# GRIDS = None and SERIES = 2 is JetStream's iteration.
GRIDS = 1
SERIES = 1
PARAMS = (2.5, 500)

# What node gives for the first grid of each, and (benchmark.js's) for all of them
EXPECTED = {
    1: [[0, 97, 174, 211, 301, 3700], [0, 175, 2310]],
    None: [[0, 97, 174, 211, 301, 1270, 1278, 2696, 3613, 3700], [0, 175, 1194, 1237, 2310]],
}


def load_series():
    with open(DATA) as f:
        data = json.load(f)
    return [data['d1'], data['d2']]


def run_one_iteration(series, grids=GRIDS):
    return [Statistics.segmentTimeSeriesByMaximizingSchwarzCriterion(d, PARAMS[0], PARAMS[1], grids)
            for d in series[:SERIES]]


def check(results, grids=GRIDS):
    assert results == EXPECTED[grids][:SERIES], results


def bench(loops, series):
    t = pyperf.perf_counter()
    for _ in range(loops):
        check(run_one_iteration(series))
    return pyperf.perf_counter() - t


if __name__ == "__main__":
    runner = pyperf.Runner()
    runner.metadata['description'] = ("JetStream 3's segmentation: change-point segmentation of "
                                      "time series by dynamic programming")
    runner.bench_time_func('segmentation', bench, load_series())
