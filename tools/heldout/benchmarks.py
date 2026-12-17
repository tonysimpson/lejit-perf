"""The held-out set: programs LeJIT was never tuned on, to check that what helps the other sets
helps code it hasn't seen. Don't profile LeJIT on these or count them while working on a change:
time them (tools/pyperfext.py time --set heldout) to judge one that's done. A benchmark that
has been tuned against stops being held out: move it to the extended set and replace it.

The format is tools/pyperformance_extended/benchmarks.py's, run by tools/pyperfext.py with
--set heldout: (name, script, options, needs), REQUIREMENTS and PREPARE. A need python>=3.10 is
a Python version.

- byterunner_*: byterunner (bm_byterunner.py, byterunner_lib/) with its VM in pure Python, on
  libpython3.10's ELF headers and DWARF: compiling queries, and running ELF and DWARF queries.
- elftools_*: pyelftools on the same file: its symbols and dynamic section; a name index of some
  of its compile units' DIEs; their line programs.
- voxelspace_*: Comanche-style voxel terrain rendering, of a generated height and colour map,
  with lists of lists, and with numpy every screen column at once at each distance.
- pycparser: parsing a C file and writing it back out.
- astar: A* paths across a generated weighted grid.
- bsp_*: a Quake-style map compiler on a generated level (bsp_data/): parsing the .map, brush
  windings and a polygon BSP tree; and lightmaps with shadow rays traced through the tree.

PREPARE's libpython.py copies pyenv's CPython 3.10.16 libpython to build/heldout/: the ELF the
byterunner and pyelftools benchmarks read, a local build, so their numbers are this machine's.
"""

# PyPy 8.0 is on 2.4.6 too, the last for 3.11: numpy's PyPy wheels are for PyPy 7.3's ABI, so pip
# builds it from source, once, which needs a C and C++ compiler. It runs on PyPy's C API emulation.
NUMPY = ['numpy==1.21.6; python_version < "3.8"',
         'numpy==1.24.4; python_version == "3.8"',
         'numpy==2.0.2; python_version == "3.9"',
         'numpy==2.2.6; python_version == "3.10"',
         'numpy==2.4.6; python_version == "3.11"',
         'numpy==2.5.5; python_version >= "3.12"']

# (name, script, options, needs)
BENCHMARKS = [
    ('byterunner_compile', 'byterunner', ['compile'], ['python>=3.10', 'numpy']),
    ('byterunner_elf', 'byterunner', ['elf'], ['python>=3.10', 'numpy']),
    ('byterunner_dwarf', 'byterunner', ['dwarf'], ['python>=3.10', 'numpy']),
    ('elftools_symbols', 'elftools', ['symbols'], ['elftools']),
    ('elftools_dies', 'elftools', ['dies'], ['elftools']),
    ('elftools_lines', 'elftools', ['lines'], ['elftools']),
    ('voxelspace_lists', 'voxelspace', ['lists'], []),
    ('voxelspace_numpy', 'voxelspace', ['numpy'], ['numpy']),
    ('pycparser', 'pycparser', [], ['pycparser']),
    ('astar', 'astar', [], []),
    ('bsp_build', 'bsp', ['build'], []),
    ('bsp_light', 'bsp', ['light'], []),
]

REQUIREMENTS = {
    'byterunner': NUMPY,
    'elftools': ['pyelftools==0.32'],
    'voxelspace': NUMPY,
    'pycparser': ['pycparser==2.21'],
}

PREPARE = {
    'byterunner': 'libpython.py',
    'elftools': 'libpython.py',
}
