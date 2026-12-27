"""
Gaussian blur of an RGBA image with a recursive (IIR) filter: per row, a left-to-right and a
right-to-left pass over the four channels, writing the result transposed, then the same again
over the transposed image. Pixels are packed in 32-bit ints, the line buffer and coefficients
are float32 (array 'f'), as with the JS typed arrays; each iteration blurs the image again in
place.

JetStream blurs 800x450 pixels per iteration; that takes seconds in CPython, so this blurs
400x225 (1/4 the pixels), filled by the same generator.

Python port of JetStream 3's gaussian-blur (workloads/SeaMonster/gaussian-blur.js), originally
glur (github.com/nodeca/glur) by Andrei Tupitcyn; licence in licenses/gaussian_blur.txt
"""
import math
from array import array

import pyperf

WIDTH = 400     # JetStream: 800
HEIGHT = 225    # JetStream: 450
RADIUS = 15

# sum(pixel * (index % 8 + 1)) after each iteration, from the JS under node at this size;
# by the 21st the image no longer changes
EXPECTED = [
    47538940542084, 43410854708905, 38941459428740, 37266128370851, 37242651260898,
    37224364988037, 37206457198379, 37190695879446, 37182208050828, 37173144819133,
    37162062769636, 37148696845605, 37139250679597, 37128994128120, 37123742359169,
    37118212536316, 37118212289328, 37118212152075, 37118212067025, 37118211981975,
    37118211930000,
]


def gaussCoef(sigma):
    if sigma < 0.5:
        sigma = 0.5

    a = math.exp(0.726 * 0.726) / sigma
    g1 = math.exp(-a)
    g2 = math.exp(-2 * a)
    k = (1 - g1) * (1 - g1) / (1 + 2 * a * g1 - g2)

    a0 = k
    a1 = k * (a - 1) * g1
    a2 = k * (a + 1) * g1
    a3 = -k * g2
    b1 = 2 * g1
    b2 = -g2
    left_corner = (a0 + a1) / (1 - b1 - b2)
    right_corner = (a2 + a3) / (1 - b1 - b2)

    # float32, as the JS's Float32Array
    return array('f', [a0, a1, a2, a3, b1, b2, left_corner, right_corner])


def convolveRGBA(src, out, line, coeff, width, height):
    """blur src's rows and write them, transposed, into out"""
    for i in range(height):
        src_index = i * width
        out_index = i
        line_index = 0

        # left to right
        rgba = src[src_index]

        prev_src_r = rgba & 0xff
        prev_src_g = (rgba >> 8) & 0xff
        prev_src_b = (rgba >> 16) & 0xff
        prev_src_a = (rgba >> 24) & 0xff

        prev_prev_out_r = prev_src_r * coeff[6]
        prev_prev_out_g = prev_src_g * coeff[6]
        prev_prev_out_b = prev_src_b * coeff[6]
        prev_prev_out_a = prev_src_a * coeff[6]

        prev_out_r = prev_prev_out_r
        prev_out_g = prev_prev_out_g
        prev_out_b = prev_prev_out_b
        prev_out_a = prev_prev_out_a

        coeff_a0 = coeff[0]
        coeff_a1 = coeff[1]
        coeff_b1 = coeff[4]
        coeff_b2 = coeff[5]

        for j in range(width):
            rgba = src[src_index]
            curr_src_r = rgba & 0xff
            curr_src_g = (rgba >> 8) & 0xff
            curr_src_b = (rgba >> 16) & 0xff
            curr_src_a = (rgba >> 24) & 0xff

            curr_out_r = curr_src_r * coeff_a0 + prev_src_r * coeff_a1 + prev_out_r * coeff_b1 + prev_prev_out_r * coeff_b2
            curr_out_g = curr_src_g * coeff_a0 + prev_src_g * coeff_a1 + prev_out_g * coeff_b1 + prev_prev_out_g * coeff_b2
            curr_out_b = curr_src_b * coeff_a0 + prev_src_b * coeff_a1 + prev_out_b * coeff_b1 + prev_prev_out_b * coeff_b2
            curr_out_a = curr_src_a * coeff_a0 + prev_src_a * coeff_a1 + prev_out_a * coeff_b1 + prev_prev_out_a * coeff_b2

            prev_prev_out_r = prev_out_r
            prev_prev_out_g = prev_out_g
            prev_prev_out_b = prev_out_b
            prev_prev_out_a = prev_out_a

            prev_out_r = curr_out_r
            prev_out_g = curr_out_g
            prev_out_b = curr_out_b
            prev_out_a = curr_out_a

            prev_src_r = curr_src_r
            prev_src_g = curr_src_g
            prev_src_b = curr_src_b
            prev_src_a = curr_src_a

            line[line_index] = prev_out_r
            line[line_index + 1] = prev_out_g
            line[line_index + 2] = prev_out_b
            line[line_index + 3] = prev_out_a
            line_index += 4
            src_index += 1

        src_index -= 1
        line_index -= 4
        out_index += height * (width - 1)

        # right to left
        rgba = src[src_index]

        prev_src_r = rgba & 0xff
        prev_src_g = (rgba >> 8) & 0xff
        prev_src_b = (rgba >> 16) & 0xff
        prev_src_a = (rgba >> 24) & 0xff

        prev_prev_out_r = prev_src_r * coeff[7]
        prev_prev_out_g = prev_src_g * coeff[7]
        prev_prev_out_b = prev_src_b * coeff[7]
        prev_prev_out_a = prev_src_a * coeff[7]

        prev_out_r = prev_prev_out_r
        prev_out_g = prev_prev_out_g
        prev_out_b = prev_prev_out_b
        prev_out_a = prev_prev_out_a

        curr_src_r = prev_src_r
        curr_src_g = prev_src_g
        curr_src_b = prev_src_b
        curr_src_a = prev_src_a

        coeff_a0 = coeff[2]
        coeff_a1 = coeff[3]

        for j in range(width - 1, -1, -1):
            curr_out_r = curr_src_r * coeff_a0 + prev_src_r * coeff_a1 + prev_out_r * coeff_b1 + prev_prev_out_r * coeff_b2
            curr_out_g = curr_src_g * coeff_a0 + prev_src_g * coeff_a1 + prev_out_g * coeff_b1 + prev_prev_out_g * coeff_b2
            curr_out_b = curr_src_b * coeff_a0 + prev_src_b * coeff_a1 + prev_out_b * coeff_b1 + prev_prev_out_b * coeff_b2
            curr_out_a = curr_src_a * coeff_a0 + prev_src_a * coeff_a1 + prev_out_a * coeff_b1 + prev_prev_out_a * coeff_b2

            prev_prev_out_r = prev_out_r
            prev_prev_out_g = prev_out_g
            prev_prev_out_b = prev_out_b
            prev_prev_out_a = prev_out_a

            prev_out_r = curr_out_r
            prev_out_g = curr_out_g
            prev_out_b = curr_out_b
            prev_out_a = curr_out_a

            prev_src_r = curr_src_r
            prev_src_g = curr_src_g
            prev_src_b = curr_src_b
            prev_src_a = curr_src_a

            rgba = src[src_index]
            curr_src_r = rgba & 0xff
            curr_src_g = (rgba >> 8) & 0xff
            curr_src_b = (rgba >> 16) & 0xff
            curr_src_a = (rgba >> 24) & 0xff

            # JS: (x << 0) + (y << 8) + ... truncates each sum to an int; the Uint32Array
            # store wraps mod 2**32
            rgba = (int(line[line_index] + prev_out_r) +
                    (int(line[line_index + 1] + prev_out_g) << 8) +
                    (int(line[line_index + 2] + prev_out_b) << 16) +
                    (int(line[line_index + 3] + prev_out_a) << 24)) & 0xffffffff

            out[out_index] = rgba

            src_index -= 1
            line_index -= 4
            out_index -= height


def blurRGBA(src32, width, height, radius):
    """blur src32 (array 'I' of packed RGBA) in place"""
    if not radius:
        return
    out = array('I', bytes(4 * len(src32)))
    tmp_line = array('f', bytes(4 * 4 * max(width, height)))

    coeff = gaussCoef(radius)

    convolveRGBA(src32, out, tmp_line, coeff, width, height)
    convolveRGBA(out, src32, tmp_line, coeff, height, width)


class Benchmark:
    def __init__(self):
        self.width = WIDTH
        self.height = HEIGHT
        self.radius = RADIUS

        seed = [49734321]

        def randUint32():
            # Robert Jenkins' 32 bit integer hash function; JS's int32 arithmetic is
            # uint32 here, as only the low 32 bits matter
            s = seed[0]
            s = (s + 0x7ed55d16 + (s << 12)) & 0xffffffff
            s = (s ^ 0xc761c23c) ^ (s >> 19)
            s = ((s + 0x165667b1) + (s << 5)) & 0xffffffff
            s = ((s + 0xd3a2646c) ^ (s << 9)) & 0xffffffff
            s = ((s + 0xfd7046c5) + (s << 3)) & 0xffffffff
            s = (s ^ 0xb55a4f09) ^ (s >> 16)
            seed[0] = s
            return s & 0xfffffff

        assert array('I').itemsize == 4
        buffer = array('I', bytes(4 * self.width * self.height))
        for i in range(len(buffer)):
            buffer[i] = randUint32()
        self.buffer = buffer
        self.iteration = 0

    def runIteration(self):
        blurRGBA(self.buffer, self.width, self.height, self.radius)
        self.iteration += 1
        return self.buffer

    def check(self, buffer):
        want = EXPECTED[min(self.iteration, len(EXPECTED)) - 1]
        got = 0
        for i in range(8):
            got += sum(buffer[i::8]) * (i + 1)
        assert got == want, "wrong blur"


def bench(loops, benchmark):
    t = pyperf.perf_counter()
    for _ in range(loops):
        result = benchmark.runIteration()
        benchmark.check(result)
    return pyperf.perf_counter() - t


if __name__ == "__main__":
    runner = pyperf.Runner()
    runner.metadata['description'] = 'IIR Gaussian blur of an RGBA image (JetStream 3 gaussian-blur)'
    runner.bench_time_func('gaussian_blur', bench, Benchmark())
