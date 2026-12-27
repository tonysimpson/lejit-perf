"""
2D fluid simulation (Jos Stam's stable fluids) on a 128x128 grid: an iteration is one frame,
which adds sources every few frames, then diffuses, advects and projects velocity and density
with 20 Gauss-Seidel sweeps per linear solve. Float-heavy loops over flat lists.

Python port of JetStream 3's navier-stokes (workloads/Octane/navier-stokes.js), originally
from Oliver Hunt's fluid simulation (nerget.com) as adapted for Octane by the V8 authors;
licence in licenses/navier_stokes.txt
"""
import math

import pyperf

# the density checksum (as checkResult computes it) after each of the first 120 frames,
# from the JS under node; JS itself checks frame 15 only
EXPECTED = [
    21, 23, 13, 15, 10, 10, 67, 46, 32, 37, 40, 73, 54, 72, 77, 63, 67, 63, 58, 52, 60, 113,
    94, 78, 75, 77, 63, 55, 51, 55, 87, 96, 57, 44, 46, 44, 74, 57, 47, 44, 75, 87, 70, 70, 83,
    76, 63, 67, 61, 57, 52, 88, 101, 74, 64, 71, 92, 72, 75, 79, 82, 97, 84, 113, 110, 122,
    113, 129, 154, 138, 158, 159, 135, 130, 136, 161, 196, 188, 157, 154, 156, 143, 165, 149,
    137, 143, 148, 146, 142, 149, 178, 196, 206, 158, 151, 151, 160, 176, 153, 161, 179, 192,
    193, 187, 172, 184, 200, 218, 194, 201, 209, 193, 189, 194, 218, 194, 177, 169, 167, 167,
]

solver = None
nsFrameCounter = 0


def runNavierStokes():
    global nsFrameCounter
    solver.update()
    nsFrameCounter += 1
    checkResult(solver.getDens(), nsFrameCounter)


def densChecksum(dens):
    result = 0
    for i in range(7000, 7100):
        result += int(dens[i] * 10)  # ~~ truncates toward zero
    return result


def checkResult(dens, frame):
    if frame <= len(EXPECTED):
        assert densChecksum(dens) == EXPECTED[frame - 1], "checksum failed"


def setupNavierStokes():
    global solver
    solver = FluidField(None)
    solver.setResolution(128, 128)
    solver.setIterations(20)
    solver.setDisplayFunction(lambda field: None)
    solver.setUICallback(prepareFrame)
    solver.reset()


def addPoints(field):
    n = 64
    for i in range(1, n + 1):
        field.setVelocity(i, i, float(n), float(n))
        field.setDensity(i, i, 5.0)
        field.setVelocity(i, n - i, float(-n), float(-n))
        field.setDensity(i, n - i, 20.0)
        field.setVelocity(128 - i, n + i, float(-n), float(-n))
        field.setDensity(128 - i, n + i, 30.0)


framesTillAddingPoints = 0
framesBetweenAddingPoints = 5


def prepareFrame(field):
    global framesTillAddingPoints, framesBetweenAddingPoints
    if framesTillAddingPoints == 0:
        addPoints(field)
        framesTillAddingPoints = framesBetweenAddingPoints
        framesBetweenAddingPoints += 1
    else:
        framesTillAddingPoints -= 1


class Field:
    """the fields as the UI and display callbacks see them"""

    def __init__(self, dens, u, v, width, height, rowSize):
        self.dens, self.u, self.v = dens, u, v
        self._width, self._height, self.rowSize = width, height, rowSize

    def setDensity(self, x, y, d):
        self.dens[(x + 1) + (y + 1) * self.rowSize] = d

    def getDensity(self, x, y):
        return self.dens[(x + 1) + (y + 1) * self.rowSize]

    def setVelocity(self, x, y, xv, yv):
        self.u[(x + 1) + (y + 1) * self.rowSize] = xv
        self.v[(x + 1) + (y + 1) * self.rowSize] = yv

    def getXVelocity(self, x, y):
        return self.u[(x + 1) + (y + 1) * self.rowSize]

    def getYVelocity(self, x, y):
        return self.v[(x + 1) + (y + 1) * self.rowSize]

    def width(self):
        return self._width

    def height(self):
        return self._height


class FluidField:
    """Oliver Hunt's solver; as in the JS, the steps are closures over the field's state"""

    def __init__(self, canvas):
        iterations = 10
        visc = 0.5
        dt = 0.1
        dens = dens_prev = u = u_prev = v = v_prev = None
        width = height = rowSize = size = None
        displayFunc = None
        uiCallback = lambda d, u, v: None

        def addFields(x, s, dt):
            for i in range(size):
                x[i] += dt * s[i]

        def set_bnd(b, x):
            if b == 1:
                for i in range(1, width + 1):
                    x[i] = x[i + rowSize]
                    x[i + (height + 1) * rowSize] = x[i + height * rowSize]
                for j in range(1, height + 1):
                    x[j * rowSize] = -x[1 + j * rowSize]
                    x[(width + 1) + j * rowSize] = -x[width + j * rowSize]
            elif b == 2:
                for i in range(1, width + 1):
                    x[i] = -x[i + rowSize]
                    x[i + (height + 1) * rowSize] = -x[i + height * rowSize]
                for j in range(1, height + 1):
                    x[j * rowSize] = x[1 + j * rowSize]
                    x[(width + 1) + j * rowSize] = x[width + j * rowSize]
            else:
                for i in range(1, width + 1):
                    x[i] = x[i + rowSize]
                    x[i + (height + 1) * rowSize] = x[i + height * rowSize]
                for j in range(1, height + 1):
                    x[j * rowSize] = x[1 + j * rowSize]
                    x[(width + 1) + j * rowSize] = x[width + j * rowSize]
            maxEdge = (height + 1) * rowSize
            x[0] = 0.5 * (x[1] + x[rowSize])
            x[maxEdge] = 0.5 * (x[1 + maxEdge] + x[height * rowSize])
            x[(width + 1)] = 0.5 * (x[width] + x[(width + 1) + rowSize])
            x[(width + 1) + maxEdge] = 0.5 * (x[width + maxEdge] + x[(width + 1) + height * rowSize])

        def lin_solve(b, x, x0, a, c):
            if a == 0 and c == 1:
                for j in range(1, height + 1):
                    currentRow = j * rowSize
                    currentRow += 1
                    for i in range(width):
                        x[currentRow] = x0[currentRow]
                        currentRow += 1
                set_bnd(b, x)
            else:
                invC = 1 / c
                for k in range(iterations):
                    for j in range(1, height + 1):
                        lastRow = (j - 1) * rowSize
                        currentRow = j * rowSize
                        nextRow = (j + 1) * rowSize
                        lastX = x[currentRow]
                        currentRow += 1
                        for i in range(1, width + 1):
                            # JS: ... x[++currentRow] + x[++lastRow] + x[++nextRow]
                            lastX = x[currentRow] = (
                                x0[currentRow] + a * (lastX + x[currentRow + 1] + x[lastRow + 1] + x[nextRow + 1])) * invC
                            currentRow += 1
                            lastRow += 1
                            nextRow += 1
                    set_bnd(b, x)

        def diffuse(b, x, x0, dt):
            a = 0
            lin_solve(b, x, x0, a, 1 + 4 * a)

        def lin_solve2(x, x0, y, y0, a, c):
            if a == 0 and c == 1:
                for j in range(1, height + 1):
                    currentRow = j * rowSize
                    currentRow += 1
                    for i in range(width):
                        x[currentRow] = x0[currentRow]
                        y[currentRow] = y0[currentRow]
                        currentRow += 1
                set_bnd(1, x)
                set_bnd(2, y)
            else:
                invC = 1 / c
                for k in range(iterations):
                    for j in range(1, height + 1):
                        lastRow = (j - 1) * rowSize
                        currentRow = j * rowSize
                        nextRow = (j + 1) * rowSize
                        lastX = x[currentRow]
                        lastY = y[currentRow]
                        currentRow += 1
                        for i in range(1, width + 1):
                            lastX = x[currentRow] = (x0[currentRow] + a * (lastX + x[currentRow] + x[lastRow] + x[nextRow])) * invC
                            lastY = y[currentRow] = (y0[currentRow] + a * (lastY + y[currentRow + 1] + y[lastRow + 1] + y[nextRow + 1])) * invC
                            currentRow += 1
                            lastRow += 1
                            nextRow += 1
                    set_bnd(1, x)
                    set_bnd(2, y)

        def diffuse2(x, x0, y, y0, dt):
            a = 0
            lin_solve2(x, x0, y, y0, a, 1 + 4 * a)

        def advect(b, d, d0, u, v, dt):
            Wdt0 = dt * width
            Hdt0 = dt * height
            Wp5 = width + 0.5
            Hp5 = height + 0.5
            for j in range(1, height + 1):
                pos = j * rowSize
                for i in range(1, width + 1):
                    pos += 1
                    x = i - Wdt0 * u[pos]
                    y = j - Hdt0 * v[pos]
                    if x < 0.5:
                        x = 0.5
                    elif x > Wp5:
                        x = Wp5
                    i0 = int(x)
                    i1 = i0 + 1
                    if y < 0.5:
                        y = 0.5
                    elif y > Hp5:
                        y = Hp5
                    j0 = int(y)
                    j1 = j0 + 1
                    s1 = x - i0
                    s0 = 1 - s1
                    t1 = y - j0
                    t0 = 1 - t1
                    row1 = j0 * rowSize
                    row2 = j1 * rowSize
                    d[pos] = s0 * (t0 * d0[i0 + row1] + t1 * d0[i0 + row2]) + s1 * (t0 * d0[i1 + row1] + t1 * d0[i1 + row2])
            set_bnd(b, d)

        def project(u, v, p, div):
            h = -0.5 / math.sqrt(width * height)
            for j in range(1, height + 1):
                row = j * rowSize
                previousRow = (j - 1) * rowSize
                prevValue = row - 1
                currentRow = row
                nextValue = row + 1
                nextRow = (j + 1) * rowSize
                for i in range(1, width + 1):
                    currentRow += 1
                    nextValue += 1
                    prevValue += 1
                    nextRow += 1
                    previousRow += 1
                    div[currentRow] = h * (u[nextValue] - u[prevValue] + v[nextRow] - v[previousRow])
                    p[currentRow] = 0.0
            set_bnd(0, div)
            set_bnd(0, p)

            lin_solve(0, p, div, 1, 4)
            wScale = 0.5 * width
            hScale = 0.5 * height
            for j in range(1, height + 1):
                prevPos = j * rowSize - 1
                currentPos = j * rowSize
                nextPos = j * rowSize + 1
                prevRow = (j - 1) * rowSize
                nextRow = (j + 1) * rowSize
                for i in range(1, width + 1):
                    currentPos += 1
                    nextPos += 1
                    prevPos += 1
                    nextRow += 1
                    prevRow += 1
                    u[currentPos] -= wScale * (p[nextPos] - p[prevPos])
                    v[currentPos] -= hScale * (p[nextRow] - p[prevRow])
            set_bnd(1, u)
            set_bnd(2, v)

        def dens_step(x, x0, u, v, dt):
            addFields(x, x0, dt)
            diffuse(0, x0, x, dt)
            advect(0, x, x0, u, v, dt)

        def vel_step(u, v, u0, v0, dt):
            addFields(u, u0, dt)
            addFields(v, v0, dt)
            u0, u = u, u0
            v0, v = v, v0
            diffuse2(u, u0, v, v0, dt)
            project(u, v, u0, v0)
            u0, u = u, u0
            v0, v = v, v0
            advect(1, u, u0, u0, v0, dt)
            advect(2, v, v0, u0, v0, dt)
            project(u, v, u0, v0)

        def queryUI(d, u, v):
            for i in range(size):
                u[i] = v[i] = d[i] = 0.0
            uiCallback(Field(d, u, v, width, height, rowSize))

        def update():
            queryUI(dens_prev, u_prev, v_prev)
            vel_step(u, v, u_prev, v_prev, dt)
            dens_step(dens, dens_prev, u, v, dt)
            displayFunc(Field(dens, u, v, width, height, rowSize))

        def setDisplayFunction(func):
            nonlocal displayFunc
            displayFunc = func

        def getIterations():
            return iterations

        def setIterations(iters):
            nonlocal iterations
            if 0 < iters <= 100:
                iterations = iters

        def setUICallback(callback):
            nonlocal uiCallback
            uiCallback = callback

        def reset():
            nonlocal rowSize, size, dens, dens_prev, u, u_prev, v, v_prev
            rowSize = width + 2
            size = (width + 2) * (height + 2)
            dens = [0.0] * size
            dens_prev = [0.0] * size
            u = [0.0] * size
            u_prev = [0.0] * size
            v = [0.0] * size
            v_prev = [0.0] * size

        def getDens():
            return dens

        def setResolution(hRes, wRes):
            nonlocal width, height
            res = wRes * hRes
            if 0 < res < 1000000 and (wRes != width or hRes != height):
                width = wRes
                height = hRes
                reset()
                return True
            return False

        self.update = update
        self.setDisplayFunction = setDisplayFunction
        self.iterations = getIterations
        self.setIterations = setIterations
        self.setUICallback = setUICallback
        self.reset = reset
        self.getDens = getDens
        self.setResolution = setResolution
        setResolution(64, 64)


def bench(loops):
    t = pyperf.perf_counter()
    for _ in range(loops):
        runNavierStokes()
    return pyperf.perf_counter() - t


if __name__ == "__main__":
    runner = pyperf.Runner()
    runner.metadata['description'] = 'Stable-fluids solver frames (JetStream 3 navier-stokes)'
    setupNavierStokes()  # once, as when JetStream loads the script; each iteration is a frame
    runner.bench_time_func('navier_stokes', bench)
