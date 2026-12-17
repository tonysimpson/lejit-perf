"""
byterunner (Tony's lazy binary parser: ~/work/bytequery, vendored at d4ecea0 in byterunner_lib/)
reading libpython3.10's ELF headers and DWARF, with its VM, brvm, in pure Python
(byterunner_lib/byterunner/_vm.py) in place of its C extension:

- compile: make the ELF, DWARF and line-table schemas and compile a set of queries on them,
  from paths through the IR and its optimiser to brvm code, with the program cache emptied
  each time;
- elf: section headers, the symbol tables (names, values, sizes), functions over 1 KB, and
  some single values, run on brvm;
- dwarf: a name index (offset, tag and name of each DIE) of some of the compile units, the
  names of their functions, and their line programs' opcodes, run on brvm.

The ELF is build/heldout/libpython3.10.so.1.0, a copy of pyenv's (libpython.py).
"""

import os
import sys

import pyperf

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, 'byterunner_lib'))
import numpy as np  # noqa: E402

import byterunner as br  # noqa: E402
import byterunner_dwarf as dwarf  # noqa: E402
from byterunner import (  # noqa: E402
    U8, U16, U32, Array, Bytes, CString, Ref, Struct, USize, api, root, this)

ELF = os.path.join(HERE, '..', '..', 'build', 'heldout', 'libpython3.10.so.1.0')
UNITS = slice(5, 7)  # the compile units the dwarf benchmark reads: 2175 DIEs
TAGS = [0x2E, 0x34, 0x13, 0x16, 0x17, 0x04]  # subprogram variable structure typedef union enum


def elf_schema():
    Sym = Struct(
        "Elf64_Sym",
        st_name=U32, st_info=U8, st_other=U8, st_shndx=U16, st_value=USize, st_size=USize,
        name=Ref(CString(128), at=root.sections[this._.sh_link].sh_offset + this.st_name),
    )
    Shdr = Struct(
        "Elf_Shdr",
        sh_name=U32, sh_type=U32, sh_flags=USize, sh_addr=USize, sh_offset=USize,
        sh_size=USize, sh_link=U32, sh_info=U32, sh_addralign=USize, sh_entsize=USize,
        name=Ref(CString(64), at=root.sections[root.e_shstrndx].sh_offset + this.sh_name),
        symbols=Ref(Array(Sym, count=this.sh_size // this.sh_entsize), at=this.sh_offset),
    )
    Phdr = Struct(
        "Elf64_Phdr",
        p_type=U32, p_flags=U32, p_offset=USize, p_vaddr=USize, p_paddr=USize,
        p_filesz=USize, p_memsz=USize, p_align=USize,
    )
    return Struct(
        "Elf_Ehdr",
        e_ident=Bytes(16), e_type=U16, e_machine=U16, e_version=U32, e_entry=USize,
        e_phoff=USize, e_shoff=USize, e_flags=U32, e_ehsize=U16, e_phentsize=U16,
        e_phnum=U16, e_shentsize=U16, e_shnum=U16, e_shstrndx=U16,
        sections=Ref(Array(Shdr, count=this.e_shnum), at=this.e_shoff),
        segments=Ref(Array(Phdr, count=this.e_phnum), at=this.e_phoff),
    )


def symtabs(e):
    """the symbol tables (SHT_SYMTAB, SHT_DYNSYM)"""
    return br.where(e.sections, (this.sh_type == 2) | (this.sh_type == 11))


def elf_queries(e):
    """the elf benchmark's queries on the root e of an ELF parser, as (paths, how)"""
    syms = symtabs(e)[:].symbols[:]
    funcs = br.where(symtabs(e)[0].symbols, ((this.st_info & 15) == 2) & (this.st_size > 1024))
    return [
        ((e.sections[:].name, e.sections[:].sh_type, e.sections[:].sh_size), 'rows'),
        ((e.segments[:].p_type, e.segments[:].p_vaddr, e.segments[:].p_memsz), 'rows'),
        ((syms.name, syms.st_value, syms.st_size, syms.st_info), 'rows'),
        ((funcs[:].name, funcs[:].st_size), 'rows'),
        (lambda: e.sections[e.e_shstrndx()].name(), 'value'),
        (lambda: e.sections[-1].name(), 'value'),
        (lambda: [e.sections[i].sh_offset() for i in range(e.e_shnum())], 'value'),
    ]


def dwarf_queries(secs, data):
    """the dwarf benchmark's queries, as elf_queries"""
    d = br.Parser(dwarf.schema(secs), data).root.units[UNITS].dies[:]
    funcs = br.where(br.Parser(dwarf.schema(secs), data).root.units[UNITS].dies,
                     this.body.tag == 0x2E)
    ops = br.Parser(dwarf.line_schema(secs), data).root.units[UNITS].ops[:]
    return [
        ((d.offset, d.body.tag, br.offsetof(d.body.name.value.s)), 'index'),
        ((funcs[:].offset, funcs[:].body.name.value.s), 'rows'),
        ((ops.body.k, ops.body.a, ops.body.b), 'rows'),
    ]


def run(queries):
    """run each query; a summary of what each returned, to check"""
    out = []
    for paths, how in queries:
        if how == 'value':
            out.append(paths())
        elif how == 'index':
            r = br.rows(*paths, as_=np.ndarray, errors='ignore')
            r = r[(r['status'] == 0) & np.isin(r['c1'], TAGS)]
            out.append((len(r), int(r['c0'].sum())))
        else:
            r = br.rows(*paths, errors='ignore')
            out.append((len(r), r[0], r[-1]))
    return out


def compile_all(data):
    """make the schemas and compile every query of the other two benchmarks, uncached"""
    api._cache.clear()
    secs = dwarf.sections(data)
    e = br.Parser(elf_schema(), data).root
    n = 0
    for paths, how in elf_queries(e) + dwarf_queries(secs, data):
        if how != 'value':
            parser, c, params = api.compiled(*paths)
            n += len(c.code)
    return n


def bench_compile(loops, data):
    want = compile_all(data)
    t = pyperf.perf_counter()
    for _ in range(loops):
        got = compile_all(data)
    dt = pyperf.perf_counter() - t
    assert got == want
    return dt


def bench_queries(loops, queries):
    want = run(queries)  # compiled, so the loop times brvm and the conversions
    t = pyperf.perf_counter()
    for _ in range(loops):
        got = run(queries)
    dt = pyperf.perf_counter() - t
    assert got == want, (got, want)
    return dt


if __name__ == "__main__":
    runner = pyperf.Runner()
    runner.argparser.add_argument('what', choices=['compile', 'elf', 'dwarf'])
    options = runner.parse_args()
    runner.metadata['description'] = 'byterunner on pure-Python brvm: ' + options.what
    with open(ELF, 'rb') as f:
        data = f.read()
    name = 'byterunner_' + options.what
    if options.what == 'compile':
        runner.bench_time_func(name, bench_compile, data)
    elif options.what == 'elf':
        runner.bench_time_func(name, bench_queries, elf_queries(br.Parser(elf_schema(), data).root))
    else:
        runner.bench_time_func(name, bench_queries, dwarf_queries(dwarf.sections(data), data))
