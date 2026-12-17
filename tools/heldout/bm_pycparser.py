"""
pycparser: parse a C file (pycparser_data/calc.c, 865 lines: an arena, a hash map, a tokenizer,
a recursive-descent parser, a bytecode compiler and interpreter, a heap and a merge sort, with
no #include or macros, so only its comments need taking out, as cpp would, at setup), walk its
AST to count what's in it, and write it back out as C with pycparser's generator. The parser
is made once, as a program using pycparser would make it.
"""

import os
import re

import pyperf
from pycparser import c_ast, c_generator, c_parser

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'pycparser_data', 'calc.c')


class Census(c_ast.NodeVisitor):
    """the functions, the calls in each, and how many of each kind of node there are"""

    def __init__(self):
        self.kinds = {}
        self.calls = {}
        self.function = None

    def generic_visit(self, node):
        name = type(node).__name__
        self.kinds[name] = self.kinds.get(name, 0) + 1
        for c in node:
            self.visit(c)

    def visit_FuncDef(self, node):
        self.function = node.decl.name
        self.calls[self.function] = set()
        self.generic_visit(node)
        self.function = None

    def visit_FuncCall(self, node):
        if self.function and isinstance(node.name, c_ast.ID):
            self.calls[self.function].add(node.name.name)
        self.generic_visit(node)


def work(parser, text):
    ast = parser.parse(text, 'calc.c')
    census = Census()
    census.visit(ast)
    out = c_generator.CGenerator().visit(ast)
    return (len(out), sorted(census.kinds.items()),
            sorted((f, sorted(c)) for f, c in census.calls.items()))


def bench(loops, parser, text):
    want = work(parser, text)
    t = pyperf.perf_counter()
    for _ in range(loops):
        got = work(parser, text)
    dt = pyperf.perf_counter() - t
    assert got == want
    return dt


if __name__ == "__main__":
    runner = pyperf.Runner()
    runner.metadata['description'] = 'pycparser: parse a C file and write it back out'
    with open(DATA) as f:
        text = re.sub(r'/\*.*?\*/', lambda m: '\n' * m.group().count('\n'), f.read(), flags=re.S)
    parser = c_parser.CParser()
    # the generated C parses to the same C again
    out = c_generator.CGenerator().visit(parser.parse(text, 'calc.c'))
    assert c_generator.CGenerator().visit(parser.parse(out, 'out.c')) == out
    runner.bench_time_func('pycparser', bench, parser, text)
