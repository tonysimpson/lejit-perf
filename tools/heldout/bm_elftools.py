"""
pyelftools reading libpython3.10 (build/heldout/libpython3.10.so.1.0, a copy of pyenv's, made by
libpython.py), from a fresh ELFFile each time, so nothing is cached between iterations:

- symbols: the symbol tables (name, value, size, type and binding of each symbol), the
  dynamic section's tags and needed libraries, and the dynamic relocations by type;
- dies: a name index of some of the compile units' DIEs (functions, variables and named
  types), with each function's parameters;
- lines: the line programs of some compile units, decoded into rows (address, file, line),
  and the lines of a few functions found from their addresses.
"""

import io
import os

import pyperf
from elftools.elf.dynamic import DynamicSection
from elftools.elf.elffile import ELFFile
from elftools.elf.relocation import RelocationSection
from elftools.elf.sections import SymbolTableSection

HERE = os.path.dirname(os.path.abspath(__file__))
ELF = os.path.join(HERE, '..', '..', 'build', 'heldout', 'libpython3.10.so.1.0')
DIE_UNITS = range(2, 8)  # the compile units the dies benchmark reads: 12.3k DIEs
LINE_UNITS = range(20, 22)  # and the lines benchmark
INDEXED = ('DW_TAG_subprogram', 'DW_TAG_variable', 'DW_TAG_structure_type', 'DW_TAG_typedef',
           'DW_TAG_union_type', 'DW_TAG_enumeration_type')


def symbols(elf):
    out = {}
    for sec in elf.iter_sections():
        if isinstance(sec, SymbolTableSection):
            table = out.setdefault(sec.name, {})
            for sym in sec.iter_symbols():
                table[sym.name] = (sym['st_value'], sym['st_size'], sym['st_info']['type'],
                                   sym['st_info']['bind'])
        elif isinstance(sec, DynamicSection):
            out['tags'] = [(t.entry.d_tag, t.entry.d_val) for t in sec.iter_tags()]
            out['needed'] = [t.needed for t in sec.iter_tags() if t.entry.d_tag == 'DT_NEEDED']
        elif isinstance(sec, RelocationSection):
            kinds = out.setdefault(sec.name, {})
            for rel in sec.iter_relocations():
                kinds[rel['r_info_type']] = kinds.get(rel['r_info_type'], 0) + 1
    return {k: len(v) if isinstance(v, (dict, list)) else v for k, v in out.items()}


def units(dw, which):
    for i, cu in enumerate(dw.iter_CUs()):
        if i in which:
            yield cu
        elif i > which[-1]:
            break


def dies(elf):
    dw = elf.get_dwarf_info()
    index = {}
    params = {}
    for cu in units(dw, DIE_UNITS):
        for die in cu.iter_DIEs():
            if die.tag in INDEXED:
                name = die.attributes.get('DW_AT_name')
                if name is not None:
                    index.setdefault(name.value, []).append(die.offset)
                    if die.tag == 'DW_TAG_subprogram' and die.has_children:
                        params[name.value] = [
                            c.attributes['DW_AT_name'].value for c in die.iter_children()
                            if c.tag == 'DW_TAG_formal_parameter' and 'DW_AT_name' in c.attributes]
    return len(index), sum(len(v) for v in index.values()), sum(len(v) for v in params.values())


def lines(elf):
    dw = elf.get_dwarf_info()
    rows = 0
    found = []
    for cu in units(dw, LINE_UNITS):
        lp = dw.line_program_for_CU(cu)
        table = []
        for entry in lp.get_entries():
            s = entry.state
            if s is not None and not s.end_sequence:
                table.append((s.address, s.file, s.line))
        table.sort()
        rows += len(table)
        # the first line of each function, from its low_pc
        top = cu.get_top_DIE()
        for die in top.iter_children():
            if die.tag == 'DW_TAG_subprogram' and 'DW_AT_low_pc' in die.attributes:
                pc = die.attributes['DW_AT_low_pc'].value
                lo, hi = 0, len(table)
                while lo < hi:
                    mid = (lo + hi) // 2
                    if table[mid][0] <= pc:
                        lo = mid + 1
                    else:
                        hi = mid
                if lo:
                    found.append(table[lo - 1][2])
    return rows, len(found), sum(found)


def bench(loops, data, func):
    want = func(ELFFile(io.BytesIO(data)))
    t = pyperf.perf_counter()
    for _ in range(loops):
        got = func(ELFFile(io.BytesIO(data)))
    dt = pyperf.perf_counter() - t
    assert got == want, (got, want)
    return dt


if __name__ == "__main__":
    runner = pyperf.Runner()
    runner.argparser.add_argument('what', choices=['symbols', 'dies', 'lines'])
    options = runner.parse_args()
    runner.metadata['description'] = 'pyelftools on libpython: ' + options.what
    with open(ELF, 'rb') as f:
        data = f.read()
    func = {'symbols': symbols, 'dies': dies, 'lines': lines}[options.what]
    runner.bench_time_func('elftools_' + options.what, bench, data, func)
