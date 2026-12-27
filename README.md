# lejit-perf

Performance tools for LeJIT (`tonysimpson/lejit`): the benchmarks, the
instruction counts and their per-merge history. Moved out of the LeJIT
repository (then `ni`) at `0c1a792` on 20 Nov 2026, where the earlier history
of every file here is.

From a fresh clone, once (it needs pyenv; it installs any missing CPython
3.7.17–3.10.16 and makes a venv for each under `build/venv/`):

    tools/setup.sh

Every tool then runs on `--python` (a version, pyenv's newest installed
match, or a path; default 3.10) with `--lejit` installed into that version's
venv first, a release build by pip: a GitHub ref of `tonysimpson/lejit`
(branch, tag or full SHA) or a local directory, which is copied, so nothing
is built in it; default the `LEJIT` environment variable, else the local checkout `~/work/lejit` (its `main` is never pushed, so GitHub's is behind). Run
Python under `prlimit --as=4000000000`, and take a heavy-job slot before a
long run.

- `tools/pyperformance/`, `tools/pyperf37.py`: the pyperformance benchmarks
  that run on 3.7–3.10, and their driver: LeJIT against CPython, best of five
  in fresh processes. `-k NAME` picks benchmarks.
- `tools/pyperformance_extended/`, `tools/pyperfext.py`: the rest of
  pyperformance 1.14.0 that runs in-process (`benchmarks.py` there lists each
  benchmark's script, options and what it needs), counted as `instrcount.py`
  counts the core 23: `pyperfext.py warm|cold [--set all]`, with the same
  options. `--set all` prints the core rows and total first, as
  `instrcount.py` does. A benchmark is skipped, with a row saying why, on a
  Python that can't compile it, lacks a module or attribute it needs, can't
  install its packages, or fails it under plain CPython. Third-party packages
  are installed by pip, pinned as pyperformance pins them, into
  `build/pydeps/<version>/<script>/` on first use (PyPy's under
  `build/pydeps/pypy<version>-<PyPy version>/`). The `hg_*` benchmarks
  (lejit-perf's own, not pyperformance's) run Mercurial 7.2.4 in-process
  with its pure Python modules only (none of its C or Rust extensions), on
  Mercurial's own repository at the 7.2.4 release, which
  `tools/pyperformance_extended/hg_repo.py` clones into `build/hg/` (about
  100 MB) on first use. Mercurial 7.2.4 needs 3.9 or later, so they are
  skipped on 3.7 and 3.8. `instrcount.py`, the core
  set and the history are unchanged by it.
- `tools/heldout/`: the held-out set, 12 benchmarks LeJIT was never tuned on,
  to check that a change helps code it hasn't seen: byterunner (with its VM,
  brvm, ported to pure Python) and pyelftools reading libpython3.10's ELF and
  DWARF, Voxel Space terrain rendering with lists and with numpy, pycparser,
  A* path finding, and a Quake-style map compiler (BSP tree and lightmaps) on
  a generated level. Run them with `tools/pyperfext.py` and `--set heldout`
  (warm, cold or time), or `tools/benchmarks.sh heldout`. They are never in
  `--set all` or the history. Time them to judge a change once it's done,
  but don't profile or count them while working on it.
  `tools/heldout/benchmarks.py` lists them. A benchmark that has been tuned
  against isn't held out any more; replace it. byterunner needs 3.10 or
  later. The ELF is a copy of pyenv's 3.10.16 libpython, a local build, made
  under `build/heldout/` on first use.
- `tools/jetstream/`: JetStream 3's workloads ported to Python, the ones
  that make sense in Python and aren't in the other sets already
  (`benchmarks.py` there lists them, with what was left out and why). Each
  checks its results against the JavaScript's. Run them with
  `tools/pyperfext.py` and `--set jetstream`, or `tools/benchmarks.sh
  jetstream`. Their licences are in `tools/jetstream/licenses/`.
- `tools/bench.py`: small kernels, LeJIT against CPython.
- `tools/smoke.py`, `tools/smoke_loops.py`, `tools/smoke_budgets.txt`: the
  smoke test to run before pushing a change to the compiler: warm
  instructions per pass of 15 small hot loops (an instance that should stay
  virtual, generators, calls, dicts, strings...) against a budget each, set
  from main plus 10%, in about 2 seconds once LeJIT is built. Exits 1 if any
  loop is over. Budgets are kept for 3.15 and 3.11; `--update` rewrites the
  version's after a change that is meant to move them.
- `tools/showcases.py`: the showcases, LeJIT against CPython, one run each.
- `tools/benchmarks.sh`: installs LeJIT, times the small kernels,
  pyperformance's core set, the extended set (`tools/pyperfext.py time`),
  the showcases, the held-out set and the JetStream ports, and keeps the tables in
  `build/bench/`. A run of several suites ends with each column's geometric
  mean over all their benchmarks, each counting once. `--pypy`
  adds PyPy's time and speed-up over CPython to each table: PyPy runs the
  plain children, timed as CPython is. `--cpython-jit [PATH]` adds CPython's
  own JIT the same way: two columns, one CPython commit built plain and with
  `--enable-experimental-jit` (PATH is the JIT build's python, default the
  newest under `build/cpython/`), each with its speed-up over CPython of
  `--python`, and the JIT's over its plain build too; LeJIT stays on
  `--python`. Each column's header names the Python it ran on.
- `tools/build_cpython_jit.sh [COMMIT]`: builds a CPython commit (default
  `~/work/cpython-src`'s `origin/main`, fetched) plain and with its JIT,
  as pyenv builds CPython, into `build/cpython/<commit>/plain` and `jit`,
  each with a `BUILD-INFO` saying the commit, configure arguments and LLVM
  release (fetched into `build/llvm/` and its SHA-256 checked).
- `tools/setup.sh`, `tools/lejitenv.py`: the Pythons and venvs, and the
  LeJIT install every tool does.
- **CPython's own JIT:** `--cpython-jit PATH` in place of `--python` and
  `--lejit` runs a tool plain on PATH, a CPython configured with
  `--enable-experimental-jit`, with `PYTHON_JIT=1`. `cyclecount.py --plain`
  makes its base plain CPython of `--python`; with `--cpython-jit PATH` in
  place of `--lejit` it compares plain CPython with CPython's JIT.
- `tools/instrcount.py`: instructions per benchmark, warm and cold, under
  `perf stat`. Needs `perf` and `setarch`.
- `tools/cyclecount.py --lejit NEW [--base main]`: cycles, instructions,
  branch misses and L1 instruction, L1 data, L2 and DRAM misses per
  warm iteration, counted inside the benchmark process on chunks free of
  SMT contention, base against new, over three
  alternating rounds, each laid out differently (a small function compiled
  first moves the code and heap), with each round's change and the noise. For changes
  to emitted code, where instruction counts miss microcoded instructions,
  latency and layout. The docstring says what each event counts on Zen 5.
- `tools/instrhistory.py`, `bench/history/instrcount.jsonl`: those counts per
  merge to LeJIT's main: `record [COMMIT]` takes a commit of the repository
  `--lejit DIR` (default `~/work/lejit`) out to `build/instrhistory/`,
  installs it into each version's venv and counts it, `report [A [B]]`
  compares two, `graph` writes an HTML page.
- `tools/samecode.py A B`: does LeJIT emit the same machine code with two
  revisions or checkouts, per test and benchmark. Builds with
  `LEJIT_DEV_CODESTATS=1` in its own trees and needs `capstone` in the Python
  that runs it.
- `tools/realsites.py NAME... --python 3.15 --lejit DIR`: where LeJIT makes
  values real, ranked by run-time count, per benchmark, showcase or script.
  It runs the program under pointbreak (`~/work/pointbreak`, or
  `--pointbreak DIR`; its `.venv` runs the tool) with LeJIT built as it ships
  under `build/realsites/`, so LeJIT needs no hooks; it needs `pahole` and
  `addr2line`.
- `tools/profile_bench.py BENCH SECONDS`: one benchmark warm, for `perf
  record`; run it with a venv's Python after `tools/lejitenv.py install`.
- `mite/`: Tony's mite load-testing framework benchmarked with and without
  LeJIT (21 Nov 2026): `REPORT.md` has the results, where the time goes, and
  how to rerun (it needs a mite clone, a venv and a LeJIT build).

Examples:

    python3 tools/smoke.py --python 3.15 --lejit ~/work/lejit-worktrees/my-branch
    python3 tools/instrcount.py warm -k richards -k nbody -r 2
    python3 tools/pyperfext.py warm --python 3.15 -k regex -r 2
    python3 tools/cyclecount.py --python 3.10 --lejit my-branch -k richards
    python3 tools/pyperf37.py -k richards --lejit ~/work/lejit-worktrees/x
    tools/benchmarks.sh --python 3.7 --lejit my-branch bench
    python3 tools/instrhistory.py record --python 3.10
    python3.10 tools/samecode.py HEAD~1 HEAD --no-tests

## Notes

- **Profiling:** `perf record -m 16 -F 4999 -g` on `build/venv/3.10.16/bin/python tools/profile_bench.py BENCH SECONDS` (release build, warm), then `perf report --no-children --sort sym -g none`. Emitted code shows as `[JIT]`. Needs `kernel.perf_event_paranoid` ≤ 2.
- **The figure to judge a change by** is warm instructions per iteration (`perf stat -e instructions:u` at two run lengths, `PYTHONHASHSEED=0`, `setarch -R`), not wall time. Check a ~1% move against heap state (`GLIBC_TUNABLES=glibc.malloc.tcache_count=0`, `PYTHONMALLOC=malloc`, callgrind by object) before believing it.
- **pyperformance on 3.7:** from 1.0.3 most benchmarks declare `requires-python >=3.8`, and pyperformance drops them. So `tools/pyperf37.py` runs each vendored `bm_X.py` itself, with a stand-in `pyperf` module that calls the benchmark's functions directly, in one process per mode.
- **History records** name the tool by a hash of `instrcount.py`, `pyperf37.py` and the benchmarks, so any change to them starts a new series; `report` compares two commits by a tool that measured both if there is one.
