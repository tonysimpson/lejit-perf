"""Instruction counts of the extended set of pyperformance benchmarks
(tools/pyperformance_extended/, listed in its benchmarks.py): the rest of
pyperformance 1.14.0 that runs in-process, counted as tools/instrcount.py
counts the core set (the 23 in tools/pyperformance/), by its functions.

    python3 tools/pyperfext.py cold|warm [--set extended|all|heldout|jetstream] [-k NAME]
                               [-b BENCH | --each] [-n 20] [-r 1] [--plain]
                               [--python V] [--lejit REF]
    python3 tools/pyperfext.py time [--set extended|heldout|jetstream] [-k NAME] [--python V]
                                    [--lejit REF] [--pypy PATH]
                                    [--cpython-jit PATH [--cpython-plain PATH]]

time prints times, not counts: each bench timed as tools/pyperf37.py times
the core set (loops calibrated on CPython, one warm-up, best of five, a
fresh process per mode), against plain CPython, with their geometric mean.
--pypy adds PyPy's columns: PyPy runs the plain child with CPython's loop
counts, its packages installed with its own pip; --cpython-jit adds
CPython's JIT's and its plain build's the same way (pyperf37.take_columns).

--set all runs tools/instrcount.py's rows and total for the core set first,
as it prints them, then the extended rows and "total extended". --set
heldout runs the held-out set instead (tools/heldout/, listed in its
benchmarks.py the same way): programs LeJIT was never tuned on, to check
that what helps the other sets helps code it hasn't seen. It is never part
of --set all, nor of tools/instrhistory.py's records. --set jetstream runs
Python ports of JetStream 3's workloads (tools/jetstream/), neither. The other
options are tools/instrcount.py's; -k matches benchmark names. A benchmark
this Python can't run gets a row saying why: its script doesn't compile, a
module or attribute in its needs is missing, its packages don't install, or
it fails under plain CPython. One that fails under the mode counted gets a
row saying how, and the rest go on.

Third-party packages are installed with pip, pinned as pyperformance pins
them, one directory per script and Python version under build/pydeps/, put
on sys.path only for that benchmark; a directory is made again when its pins
change. A script with data to make (PREPARE in benchmarks.py) has its
preparing script run first, plain, in this Python with its packages; a
benchmark whose data can't be made is skipped. tools/instrcount.py,
tools/pyperf37.py and tools/pyperformance/ are untouched, so the core
counts and the history's tool name are too.
"""
import asyncio
import builtins
import importlib
import os
import platform
import shutil
import subprocess
import sys
import time
import types

TOOLS = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(TOOLS)
EXTENDED_DIR = os.path.join(TOOLS, 'pyperformance_extended')
HELDOUT_DIR = os.path.join(TOOLS, 'heldout')
SET_DIRS = {'extended': EXTENDED_DIR, 'heldout': HELDOUT_DIR,
            'jetstream': os.path.join(TOOLS, 'jetstream')}
PYDEPS = os.path.join(ROOT, 'build', 'pydeps')
SETS = ('core', 'extended', 'all', 'heldout', 'jetstream')
sys.path.insert(0, TOOLS)
import instrcount  # noqa: E402
import pyperf37  # noqa: E402


class Bench:
    """extended: from a manifest (extended or heldout, its set), not the core set"""
    def __init__(self, name, script, options=(), needs=(), extended=False, set='extended'):
        self.name, self.script = name, script
        self.options, self.needs, self.extended = list(options), list(needs), extended
        self.set = set


def manifest(which='extended'):
    m = {}
    path = os.path.join(SET_DIRS[which], 'benchmarks.py')
    exec(compile(open(path).read(), path, 'exec'), m)
    return m


def extended(which='extended'):
    """the benchmarks of a manifest's set: extended or heldout"""
    return [Bench(name, os.path.join(SET_DIRS[which], 'bm_%s.py' % script), options, needs, True,
                  which)
            for name, script, options, needs in manifest(which)['BENCHMARKS']]


def find(name):
    for which in SET_DIRS:
        for b in extended(which):
            if b.name == name:
                return b
    raise SystemExit('no extended or held-out benchmark %s' % name)


def stem(b):
    return os.path.basename(b.script)[3:-3]


def deps_name(b):
    """b's script's directory under build/pydeps/<python>/: its stem, a
    held-out one's prefixed, so the sets never share one"""
    return stem(b) if b.set == 'extended' else '%s-%s' % (b.set, stem(b))


def python_name():
    """this Python's directory under build/pydeps/: its version, and for
    PyPy its own version too"""
    if hasattr(sys, 'pypy_version_info'):
        return 'pypy%s-%d.%d.%d' % ((platform.python_version(),) + sys.pypy_version_info[:3])
    return platform.python_version()


def deps_dir(b):
    """where b's packages are for this Python, or None if it has none"""
    if stem(b) not in manifest(b.set)['REQUIREMENTS']:
        return None
    return os.path.join(PYDEPS, python_name(), deps_name(b))


def install_deps(benches):
    """pip install the pinned packages of each of benches that has any and
    whose directory doesn't have them yet; a failed install is kept (and
    named by missing) until the pins change"""
    todo = {(b.set, stem(b)): b for b in benches if b.extended}
    for (which, s), b in sorted(todo.items()):
        reqs = manifest(which)['REQUIREMENTS']
        if s not in reqs:
            continue
        d = os.path.join(PYDEPS, python_name(), deps_name(b))
        want = ' '.join(reqs[s])
        marker = os.path.join(d, '.pins')
        if os.path.exists(marker) and open(marker).readline().strip() == want:
            continue
        if os.path.isdir(d):
            shutil.rmtree(d)
        print('installing %s for %s' % (want, s), file=sys.stderr, flush=True)
        p = subprocess.run([sys.executable, '-m', 'pip', 'install', '-q',
                            '--disable-pip-version-check', '--no-cache-dir', '--target', d]
                           + reqs[s], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           universal_newlines=True)
        os.makedirs(d, exist_ok=True)
        with open(marker, 'w') as f:
            f.write(want + '\n')
            if p.returncode:
                lines = [l for l in p.stdout.splitlines() if l.strip()]
                f.write('failed: %s\n' % (lines[-1] if lines else 'pip failed'))


def prepare(benches):
    """run the PREPARE script of each of benches' scripts that has one,
    plain in this Python with the script's packages; why each script whose
    preparation failed can't run"""
    failed = {}
    todo = {(b.set, stem(b)): b for b in benches if b.extended}
    for (which, s), b in sorted(todo.items()):
        scripts = manifest(which).get('PREPARE', {})
        if s not in scripts:
            continue
        d = deps_dir(b) or ''
        if d and len(open(os.path.join(d, '.pins')).read().splitlines()) > 1:
            continue                   # missing says why
        p = subprocess.run([sys.executable, os.path.join(SET_DIRS[which], scripts[s])],
                           stderr=subprocess.PIPE, universal_newlines=True,
                           preexec_fn=instrcount.limit,
                           env=dict(os.environ, PYTHONPATH=d, PYTHONHASHSEED='0'))
        sys.stderr.write(p.stderr)
        if p.returncode:
            last = (p.stderr.strip().splitlines() or ['?'])[-1]
            failed[s] = "data can't be made: %s" % last[-80:]
    return failed


def use_deps(b):
    d = deps_dir(b)
    if d:
        sys.path.insert(0, d)


def missing(b):
    """why this Python can't run b, or None"""
    try:
        compile(open(b.script).read(), b.script, 'exec')
    except SyntaxError as e:
        return 'syntax (%s, line %s)' % (e.msg, e.lineno)
    d = deps_dir(b)
    if d:
        lines = open(os.path.join(d, '.pins')).read().splitlines()
        if len(lines) > 1:
            return "packages don't install: " + lines[1][len('failed: '):][:80]
        use_deps(b)
    for need in b.needs:
        if need.startswith('python>='):
            want = tuple(int(x) for x in need[len('python>='):].split('.'))
            if sys.version_info[:len(want)] < want:
                return 'needs Python %s or later' % need[len('python>='):]
            continue
        if need.startswith('cpython:'):
            if hasattr(sys, 'pypy_version_info'):
                continue
            need = need[len('cpython:'):]
        module, _, attr = need.partition('.')
        try:
            m = importlib.import_module(module)
        except Exception as e:
            return 'no %s (%s: %s)' % (module, type(e).__name__, str(e)[:60])
        if attr and not hasattr(m, attr):
            return 'no %s' % need
    return None


class Runner(pyperf37.Runner):
    """the stand-in with the benchmark's options, each bench measured (by
    load's run) when the script declares it, as pyperf does, so a script
    may clean up after it; bench_async_func as pyperf runs it: a new event
    loop per timing, the iterations in one coroutine"""
    options = []
    run = None

    def parse_args(self, args=None):
        return self.argparser.parse_args(self.options)

    def bench_func(self, name, *a, **kw):
        pyperf37.Runner.bench_func(self, name, *a, **kw)
        self.declared()

    def bench_time_func(self, name, *a, **kw):
        pyperf37.Runner.bench_time_func(self, name, *a, **kw)
        self.declared()

    def bench_async_func(self, name, func, *args, **kw):
        def timed(loops):
            async def main():
                t = time.perf_counter()
                for _ in range(loops):
                    await func(*args)
                return time.perf_counter() - t
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                return loop.run_until_complete(main())
            finally:
                asyncio.set_event_loop(None)
                loop.close()
        self.benches.append((name, timed))
        self.declared()

    def declared(self):
        if self.run:
            self.run(*self.benches[-1])


def load(b, run=None):
    """run b's script as __main__ with its options, calling run(name, timed)
    for each bench as the script declares it; its benches"""
    use_deps(b)
    made = []
    Runner.options, Runner.run = b.options, staticmethod(run) if run else None

    class Made(Runner):
        def __init__(self, *a, **kw):
            Runner.__init__(self, *a, **kw)
            made.append(self)
    m = pyperf37.fake_pyperf()
    m.Runner = Made
    sys.argv = [b.script] + b.options
    code = compile(open(b.script).read(), b.script, 'exec')
    main = types.ModuleType('__main__')
    main.__file__ = b.script
    # the module, as a real __main__ has (sphinx's script sets attributes on it)
    main.__builtins__ = builtins
    sys.modules['__main__'] = main
    exec(code, main.__dict__)
    return [x for r in made for x in r.benches]


def child_bench(mode, name, first, more, only):
    """the counted process: start LeJIT unless plain, then each bench (or
    only the one named) for first iterations, then more"""
    bench = find(name)
    if mode == 'lejit':
        pyperf37.start_lejit()

    def run(bench_name, timed):
        if only and bench_name != only:
            return
        timed(first)
        if more:
            timed(more)
    load(bench, run)


def child_names(name):
    """the benches an extended benchmark declares, or why it is skipped"""
    bench = find(name)
    reason = missing(bench)
    if reason:
        sys.stdout.write('skipped: %s\n' % reason)
    else:
        sys.stdout.write('\n'.join(n for n, _ in load(bench)) + '\n')


def names(bench):
    """child_names in a plain child; a benchmark that fails there is
    skipped too"""
    p = subprocess.run([sys.executable, os.path.abspath(__file__), '--names', bench.name],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                       env=dict(os.environ, PYTHONHASHSEED='0'), preexec_fn=instrcount.limit)
    if p.returncode:
        return ['skipped: fails under plain CPython: %s'
                % (p.stderr.strip().splitlines() or ['?'])[-1][-100:]]
    return p.stdout.splitlines()


def failed(me, mode, b, only):
    """what a failed count's row says: skipped when plain CPython fails
    too, else that LeJIT failed"""
    if mode == 'lejit':
        try:
            instrcount.count([me, '--bench', 'plain', b.name, '1', '0', only])
            return 'failed under LeJIT'
        except (RuntimeError, subprocess.TimeoutExpired):
            pass
    return 'skipped: fails under plain CPython'


def child_time(mode, name, loops):
    """the timed process: why b can't run, else each bench's (loops, best
    time), loops calibrated where loops has none"""
    b = find(name)
    reason = missing(b)
    if reason:
        print('SKIPPED ' + reason)
        return
    if mode == 'lejit':
        pyperf37.start_lejit()
    out = {}

    def run(bench_name, timed):
        out[bench_name] = pyperf37.measure(timed, loops.get(bench_name))
    load(b, run)
    print('RESULT ' + repr(out))


def run_time(mode, b, loops, python=None, env=None):
    """child_time's answer: ('ok', results), ('skipped', why) or ('failed', why);
    env is added to the environment"""
    try:
        p = subprocess.run([python or sys.executable, os.path.abspath(__file__), '--time', mode, b.name,
                            repr(loops)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           universal_newlines=True, timeout=900, preexec_fn=instrcount.limit,
                           env=dict(os.environ, PYTHONHASHSEED='0', **(env or {})))
    except subprocess.TimeoutExpired:
        return 'failed', 'timed out'
    for line in reversed(p.stdout.splitlines()):
        if line.startswith('SKIPPED '):
            return 'skipped', line[8:]
        if line.startswith('RESULT ') and not p.returncode:
            return 'ok', eval(line[7:])
    return 'failed', (p.stderr.strip().splitlines() or ['?'])[-1][-80:]


def time_main(argv):
    columns = pyperf37.take_columns(argv)
    which = argv[argv.index('--set') + 1] if '--set' in argv else 'extended'
    if which not in SET_DIRS:
        sys.exit('time --set takes %s' % ', '.join(SET_DIRS))
    keys = [argv[i + 1] for i, a in enumerate(argv) if a == '-k']
    chosen = [b for b in extended(which) if not keys or any(k in b.name for k in keys)]
    install_deps(chosen)
    unprepared = prepare(chosen)
    if columns:
        # each other Python's packages with its own pip; the data prepare
        # made is shared
        for c in columns:
            if c.python:
                subprocess.run([c.python, os.path.abspath(__file__), '--install-deps']
                               + [b.name for b in chosen], check=True, env=c.environ())
        return columns_time(chosen, unprepared, columns)
    print('%-34s %9s %9s %8s' % ('', 'CPython', 'LeJIT', 'speed-up'), flush=True)
    ratios = []
    for b in chosen:
        if stem(b) in unprepared:
            print('%-34s skipped: %s' % (b.name, unprepared[stem(b)]), flush=True)
            continue
        how, plain = run_time('plain', b, {})
        if how != 'ok':
            why = 'skipped' if how == 'skipped' else 'skipped: fails under plain CPython'
            print('%-34s %s: %s' % (b.name, why, plain), flush=True)
            continue
        how, jit = run_time('lejit', b, {k: v[0] for k, v in plain.items()})
        for name, (n, tp) in sorted(plain.items()):
            row = name if len(plain) > 1 else b.name
            if how != 'ok' or name not in jit:
                print('%-34s %8.3fs   LeJIT failed: %s' % (row, tp, jit if how != 'ok' else '?'),
                      flush=True)
                continue
            tn = jit[name][1]
            ratios.append(tp / tn)
            pyperf37.keep_ratio('LeJIT', tp / tn)
            print('%-34s %8.3fs %8.3fs %7.2fx %6d' % (row, tp, tn, tp / tn, n), flush=True)
    if ratios:
        g = 1.0
        for r in ratios:
            g *= r
        print('%-34s %28.2fx  (%d benchmarks)' % ('geometric mean', g ** (1 / len(ratios)),
                                                   len(ratios)))


def columns_time(chosen, unprepared, columns):
    """time_main's table with more columns (pyperf37.take_columns): each
    runs its child with CPython's loop counts"""
    table = pyperf37.Table(34, columns, 2)
    print(table.header(), flush=True)
    for b in chosen:
        if stem(b) in unprepared:
            print('%-34s skipped: %s' % (b.name, unprepared[stem(b)]), flush=True)
            continue
        how, plain = run_time('plain', b, {})
        if how != 'ok':
            why = 'skipped' if how == 'skipped' else 'skipped: fails under plain CPython'
            print('%-34s %s: %s' % (b.name, why, plain), flush=True)
            continue
        loops = {k: v[0] for k, v in plain.items()}
        runs = {c.name: run_time(c.mode, b, loops, c.python, c.env) for c in columns}
        for name, (n, tp) in sorted(plain.items()):
            got = {}
            for c in columns:
                how, res = runs[c.name]
                if how != 'ok':
                    got[c.name] = None, (how, res)
                elif name not in res:
                    got[c.name] = None, ('skipped', 'its benches are %s' % ', '.join(sorted(res)))
                else:
                    got[c.name] = res[name][1], None
            print(table.row(name if len(plain) > 1 else b.name, tp, got, ' %6d' % n), flush=True)
    print(table.geomean('benchmarks'))


def main(argv):
    what = argv[0]
    which = argv[argv.index('--set') + 1] if '--set' in argv else 'extended'
    if which not in ('all',) + tuple(SET_DIRS):
        sys.exit('--set takes all, %s' % ', '.join(SET_DIRS))
    if which == 'all':
        instrcount.main([a for i, a in enumerate(argv)
                         if a != '--set' and argv[i - 1] != '--set'])
    keys = [argv[i + 1] for i, a in enumerate(argv) if a == '-k']
    n = int(argv[argv.index('-n') + 1]) if '-n' in argv else 20
    reps = int(argv[argv.index('-r') + 1]) if '-r' in argv else 1
    benches = [argv[i + 1] for i, a in enumerate(argv) if a == '-b']
    mode = 'plain' if '--plain' in argv else 'lejit'
    each = '--each' in argv
    me = os.path.abspath(__file__)
    chosen = [b for b in extended('extended' if which == 'all' else which)
              if not keys or any(k in b.name for k in keys)]
    install_deps(chosen)
    unprepared = prepare(chosen)
    total = 0
    for b in chosen:
        if stem(b) in unprepared:
            print('%-32s skipped: %s' % (b.name, unprepared[stem(b)]), flush=True)
            continue
        declared = names(b)
        if declared[:1] and declared[0].startswith('skipped: '):
            print('%-32s %s' % (b.name, declared[0]), flush=True)
            continue
        # with --each, a row per bench the script declares, if it has several
        for only in (declared if each and len(declared) > 1 else benches or ['']):
            try:
                if what == 'cold':
                    cs = [instrcount.count([me, '--bench', mode, b.name, '1', '0', only])
                          for _ in range(reps)]
                else:
                    cs = instrcount.warm(me, mode, b.name, n, only, reps)
            except (RuntimeError, subprocess.TimeoutExpired) as e:
                print('%-32s %s: %s' % (only or b.name, failed(me, mode, b, only),
                                        str(e).strip().splitlines()[-1][-120:]), flush=True)
                continue
            total += cs[0]
            print('%-32s %s' % (only or b.name, ' '.join('%15d' % c for c in cs)), flush=True)
    print('%-32s %15d' % ('total extended' if which == 'all' else 'total', total))


if __name__ == '__main__':
    if sys.argv[1:2] == ['--bench']:
        child_bench(sys.argv[2], sys.argv[3], int(sys.argv[4]), int(sys.argv[5]), sys.argv[6])
    elif sys.argv[1:2] == ['--names']:
        child_names(sys.argv[2])
    elif sys.argv[1:2] == ['--install-deps']:
        install_deps([find(name) for name in sys.argv[2:]])
    elif sys.argv[1:2] == ['--time']:
        child_time(sys.argv[2], sys.argv[3], eval(sys.argv[4]))
    elif sys.argv[1:2] == ['time']:
        import lejitenv
        lejitenv.prepare(sys.argv, cpython_jit=False)
        time_main(sys.argv[1:])
    elif sys.argv[1:2] in (['cold'], ['warm']):
        import lejitenv
        lejitenv.prepare(sys.argv)
        main(sys.argv[1:])
    else:
        sys.exit(__doc__)
