"""
3D cube rotation: 4x4 matrix products to spin a cube 51 frames about all three axes, back-face
tests from the rotated normals, and Bresenham-style stepping along each visible edge (nothing
is drawn). Each iteration does it 8 times for cubes of size 20, 40, 80 and 160, checking the
sum of the final vertices each time.

Python port of JetStream 3's 3d-cube-SP (workloads/SunSpider/3d-cube.js), originally from
SunSpider, by Simon Speich (speich.net); licence in licenses/cube_3d.txt
"""
import math

import pyperf


class Obj:
    """a plain JS Object"""


class QArray(list):
    """Q: the cube's points, a JS Array also carrying LastPx, Line, Normal, ... properties"""


def run():
    Q = QArray([None] * 9)
    MTrans = []  # transformation matrix
    MQube = []  # position information of qube
    I = []  # entity matrix
    Origin = Obj()
    Testing = Obj()

    validation = {
        20: 2889.0000000000045,
        40: 2889.0000000000055,
        80: 2889.000000000005,
        160: 2889.0000000000055,
    }

    DisplArea = Obj()
    DisplArea.Width = 300
    DisplArea.Height = 300

    def DrawLine(From, To):
        x1 = From.V[0]
        x2 = To.V[0]
        y1 = From.V[1]
        y2 = To.V[1]
        dx = abs(x2 - x1)
        dy = abs(y2 - y1)
        x = x1
        y = y1

        if x2 >= x1:
            IncX1 = 1
            IncX2 = 1
        else:
            IncX1 = -1
            IncX2 = -1
        if y2 >= y1:
            IncY1 = 1
            IncY2 = 1
        else:
            IncY1 = -1
            IncY2 = -1
        if dx >= dy:
            IncX1 = 0
            IncY2 = 0
            Den = dx
            Num = dx / 2
            NumAdd = dy
            NumPix = dx
        else:
            IncX2 = 0
            IncY1 = 0
            Den = dy
            Num = dy / 2
            NumAdd = dx
            NumPix = dy

        NumPix = int(math.floor(Q.LastPx + NumPix + 0.5))  # Math.round

        for i in range(Q.LastPx, NumPix):
            Num += NumAdd
            if Num >= Den:
                Num -= Den
                x += IncX1
                y += IncY1
            x += IncX2
            y += IncY2
        Q.LastPx = NumPix

    def CalcCross(V0, V1):
        return [
            V0[1] * V1[2] - V0[2] * V1[1],
            V0[2] * V1[0] - V0[0] * V1[2],
            V0[0] * V1[1] - V0[1] * V1[0],
        ]

    def CalcNormal(V0, V1, V2):
        A = []
        B = []
        for i in range(3):
            A.append(V0[i] - V1[i])
            B.append(V2[i] - V1[i])
        A = CalcCross(A, B)
        Length = math.sqrt(A[0] * A[0] + A[1] * A[1] + A[2] * A[2])
        for i in range(3):
            A[i] = A[i] / Length
        A.append(1)
        return A

    class CreateP:
        def __init__(self, X, Y, Z):
            self.V = [X, Y, Z, 1]

    def MMulti(M1, M2):
        """M1 x M2"""
        M = [[], [], [], []]
        for i in range(4):
            for j in range(4):
                M[i].append(M1[i][0] * M2[0][j] + M1[i][1] * M2[1][j] + M1[i][2] * M2[2][j] + M1[i][3] * M2[3][j])
        return M

    def VMulti(M, V):
        """M x V"""
        Vect = []
        for i in range(4):
            Vect.append(M[i][0] * V[0] + M[i][1] * V[1] + M[i][2] * V[2] + M[i][3] * V[3])
        return Vect

    def VMulti2(M, V):
        Vect = []
        for i in range(3):
            Vect.append(M[i][0] * V[0] + M[i][1] * V[1] + M[i][2] * V[2])
        return Vect

    def MAdd(M1, M2):
        M = [[], [], [], []]
        for i in range(4):
            for j in range(4):
                M[i].append(M1[i][j] + M2[i][j])
        return M

    def Translate(M, Dx, Dy, Dz):
        T = [
            [1, 0, 0, Dx],
            [0, 1, 0, Dy],
            [0, 0, 1, Dz],
            [0, 0, 0, 1],
        ]
        return MMulti(T, M)

    def RotateX(M, Phi):
        a = Phi
        a *= math.pi / 180
        Cos = math.cos(a)
        Sin = math.sin(a)
        R = [
            [1, 0, 0, 0],
            [0, Cos, -Sin, 0],
            [0, Sin, Cos, 0],
            [0, 0, 0, 1],
        ]
        return MMulti(R, M)

    def RotateY(M, Phi):
        a = Phi
        a *= math.pi / 180
        Cos = math.cos(a)
        Sin = math.sin(a)
        R = [
            [Cos, 0, Sin, 0],
            [0, 1, 0, 0],
            [-Sin, 0, Cos, 0],
            [0, 0, 0, 1],
        ]
        return MMulti(R, M)

    def RotateZ(M, Phi):
        a = Phi
        a *= math.pi / 180
        Cos = math.cos(a)
        Sin = math.sin(a)
        R = [
            [Cos, -Sin, 0, 0],
            [Sin, Cos, 0, 0],
            [0, 0, 1, 0],
            [0, 0, 0, 1],
        ]
        return MMulti(R, M)

    def DrawQube():
        # calc current normals
        CurN = [None] * 6
        Q.LastPx = 0
        for i in range(5, -1, -1):
            CurN[i] = VMulti2(MQube, Q.Normal[i])
        Line = Q.Line
        if CurN[0][2] < 0:
            if not Line[0]: DrawLine(Q[0], Q[1]); Line[0] = True
            if not Line[1]: DrawLine(Q[1], Q[2]); Line[1] = True
            if not Line[2]: DrawLine(Q[2], Q[3]); Line[2] = True
            if not Line[3]: DrawLine(Q[3], Q[0]); Line[3] = True
        if CurN[1][2] < 0:
            if not Line[2]: DrawLine(Q[3], Q[2]); Line[2] = True
            if not Line[9]: DrawLine(Q[2], Q[6]); Line[9] = True
            if not Line[6]: DrawLine(Q[6], Q[7]); Line[6] = True
            if not Line[10]: DrawLine(Q[7], Q[3]); Line[10] = True
        if CurN[2][2] < 0:
            if not Line[4]: DrawLine(Q[4], Q[5]); Line[4] = True
            if not Line[5]: DrawLine(Q[5], Q[6]); Line[5] = True
            if not Line[6]: DrawLine(Q[6], Q[7]); Line[6] = True
            if not Line[7]: DrawLine(Q[7], Q[4]); Line[7] = True
        if CurN[3][2] < 0:
            if not Line[4]: DrawLine(Q[4], Q[5]); Line[4] = True
            if not Line[8]: DrawLine(Q[5], Q[1]); Line[8] = True
            if not Line[0]: DrawLine(Q[1], Q[0]); Line[0] = True
            if not Line[11]: DrawLine(Q[0], Q[4]); Line[11] = True
        if CurN[4][2] < 0:
            if not Line[11]: DrawLine(Q[4], Q[0]); Line[11] = True
            if not Line[3]: DrawLine(Q[0], Q[3]); Line[3] = True
            if not Line[10]: DrawLine(Q[3], Q[7]); Line[10] = True
            if not Line[7]: DrawLine(Q[7], Q[4]); Line[7] = True
        if CurN[5][2] < 0:
            if not Line[8]: DrawLine(Q[1], Q[5]); Line[8] = True
            if not Line[5]: DrawLine(Q[5], Q[6]); Line[5] = True
            if not Line[9]: DrawLine(Q[6], Q[2]); Line[9] = True
            if not Line[1]: DrawLine(Q[2], Q[1]); Line[1] = True
        Q.Line = [False, False, False, False, False, False, False, False, False, False, False, False]
        Q.LastPx = 0

    def Loop():
        nonlocal MTrans, MQube
        if Testing.LoopCount > Testing.LoopMax:
            return
        TestingStr = str(Testing.LoopCount)
        while len(TestingStr) < 3:
            TestingStr = "0" + TestingStr
        MTrans = Translate(I, -Q[8].V[0], -Q[8].V[1], -Q[8].V[2])
        MTrans = RotateX(MTrans, 1)
        MTrans = RotateY(MTrans, 3)
        MTrans = RotateZ(MTrans, 5)
        MTrans = Translate(MTrans, Q[8].V[0], Q[8].V[1], Q[8].V[2])
        MQube = MMulti(MTrans, MQube)
        for i in range(8, -1, -1):
            Q[i].V = VMulti(MTrans, Q[i].V)
        DrawQube()
        Testing.LoopCount += 1
        Loop()

    def Init(CubeSize):
        nonlocal MTrans, MQube, I
        # init/reset vars
        Origin.V = [150, 150, 20, 1]
        Testing.LoopCount = 0
        Testing.LoopMax = 50
        Testing.TimeMax = 0
        Testing.TimeAvg = 0
        Testing.TimeMin = 0
        Testing.TimeTemp = 0
        Testing.TimeTotal = 0
        Testing.Init = False

        # transformation matrix
        MTrans = [
            [1, 0, 0, 0],
            [0, 1, 0, 0],
            [0, 0, 1, 0],
            [0, 0, 0, 1],
        ]

        # position information of qube
        MQube = [
            [1, 0, 0, 0],
            [0, 1, 0, 0],
            [0, 0, 1, 0],
            [0, 0, 0, 1],
        ]

        # entity matrix
        I = [
            [1, 0, 0, 0],
            [0, 1, 0, 0],
            [0, 0, 1, 0],
            [0, 0, 0, 1],
        ]

        # create qube
        Q[0] = CreateP(-CubeSize, -CubeSize, CubeSize)
        Q[1] = CreateP(-CubeSize, CubeSize, CubeSize)
        Q[2] = CreateP(CubeSize, CubeSize, CubeSize)
        Q[3] = CreateP(CubeSize, -CubeSize, CubeSize)
        Q[4] = CreateP(-CubeSize, -CubeSize, -CubeSize)
        Q[5] = CreateP(-CubeSize, CubeSize, -CubeSize)
        Q[6] = CreateP(CubeSize, CubeSize, -CubeSize)
        Q[7] = CreateP(CubeSize, -CubeSize, -CubeSize)

        # center of gravity
        Q[8] = CreateP(0, 0, 0)

        # anti-clockwise edge check
        Q.Edge = [[0, 1, 2], [3, 2, 6], [7, 6, 5], [4, 5, 1], [4, 0, 3], [1, 5, 6]]

        # calculate squad normals
        Q.Normal = []
        for i in range(len(Q.Edge)):
            Q.Normal.append(CalcNormal(Q[Q.Edge[i][0]].V, Q[Q.Edge[i][1]].V, Q[Q.Edge[i][2]].V))

        # line drawn ?
        Q.Line = [False, False, False, False, False, False, False, False, False, False, False, False]

        # create line pixels
        Q.NumPx = 9 * 2 * CubeSize
        Q.LinePixels = []
        for i in range(Q.NumPx):
            Q.LinePixels.append(CreateP(0, 0, 0))

        MTrans = Translate(MTrans, Origin.V[0], Origin.V[1], Origin.V[2])
        MQube = MMulti(MTrans, MQube)

        for i in range(9):
            Q[i].V = VMulti(MTrans, Q[i].V)
        DrawQube()
        Testing.Init = True
        Loop()

        # Perform a simple sum-based verification.
        total = 0
        for i in range(len(Q)):
            vector = Q[i].V
            for j in range(len(vector)):
                total += vector[j]
        if total != validation[CubeSize]:
            raise AssertionError("Error: bad vector sum for CubeSize = %d; expected %r but got %r"
                                 % (CubeSize, validation[CubeSize], total))

    i = 20
    while i <= 160:
        Init(i)
        i *= 2


def run_one_iteration():
    for i in range(8):
        run()  # checks its own result


def bench(loops):
    t = pyperf.perf_counter()
    for _ in range(loops):
        run_one_iteration()
    return pyperf.perf_counter() - t


if __name__ == "__main__":
    runner = pyperf.Runner()
    runner.metadata['description'] = 'Spinning a wireframe cube (JetStream 3 3d-cube-SP)'
    runner.bench_time_func('cube_3d', bench)
