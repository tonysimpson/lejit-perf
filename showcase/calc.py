import time

time.time()


class Token:
    def __init__(self, kind, value):
        self.kind = kind
        self.value = value

    def __repr__(self):
        return f'Token({self.kind!r}, {self.value!r})'


class Lexer:
    # Splits an expression into number and operator tokens.
    def __init__(self, text):
        self.text = text
        self.pos = 0

    def __iter__(self):
        return self

    def __next__(self):
        text = self.text
        pos = self.pos
        while pos < len(text) and text[pos] == ' ':
            pos += 1
        if pos == len(text):
            raise StopIteration
        c = text[pos]
        if '0' <= c <= '9':
            value = 0
            while pos < len(text) and '0' <= text[pos] <= '9':
                value = value * 10 + ord(text[pos]) - 48
                pos += 1
            self.pos = pos
            return Token('num', value)
        self.pos = pos + 1
        return Token('op', c)


class Machine:
    # Evaluates left to right, * and / binding tighter than + and -.
    def __init__(self):
        self.total = 0
        self.term = 0
        self.sign = 1
        self.op = '*'
        self.state = 'operand'

    def feed(self, token):
        if self.state == 'operand':
            if token.kind != 'num':
                raise ValueError(repr(token))
            if self.op == '*':
                self.term = self.term * token.value
            else:
                self.term = self.term // max(token.value, 1)
            self.state = 'operator'
        else:
            op = token.value
            if op == '+' or op == '-':
                self.total += self.sign * self.term
                self.sign = 1 if op == '+' else -1
                self.term = 1
                self.op = '*'
            else:
                self.op = op
            self.state = 'operand'

    def result(self):
        return self.total + self.sign * self.term


def evaluate(text):
    m = Machine()
    m.term = 1
    tokens = Lexer(text)
    first = next(tokens, None)
    if first is None:
        return 0
    m.feed(first)
    for token in tokens:
        m.feed(token)
    return m.result()


def make_lines(count, seed):
    # A fixed pseudo-random set of expressions, so every run gives the same answer.
    lines = []
    for i in range(count):
        parts = []
        for j in range(8):
            seed = (seed * 75 + 74) % 65537
            parts.append(str(seed % 100))
            parts.append('+-*/'[seed % 4])
        parts.append('7')
        lines.append(' '.join(parts))
    return lines


def run(count, rounds):
    lines = make_lines(count, 1)
    check = 0
    for r in range(rounds):
        for line in lines:
            check += evaluate(line)
    return check


if __name__ == "__main__":
    t1 = time.time()
    print('check %d' % run(2000, 120))
    print(time.time() - t1)
