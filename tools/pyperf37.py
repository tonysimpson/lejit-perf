"""pyperformance's pure-Python benchmarks (tools/pyperformance/, vendored
from pyperformance 1.11.0, MIT) with and without LeJIT, on the Python that
runs this, a venv under build/venv/ (tools/lejitenv.py).

pyperformance itself won't run them on 3.7 (they declare 3.8+) and needs
pyperf; here a stand-in 'pyperf' module calls each benchmark's function
directly. The loop count is calibrated on CPython (about 0.2 s), then each
mode runs one warm-up and the best of five, in a fresh process.

    python3 tools/pyperf37.py                       # table
    python3 tools/pyperf37.py -k richards           # names containing 'richards'
    python3 tools/pyperf37.py --python 3.7 --lejit ~/work/lejit-worktrees/x
    python3 tools/pyperf37.py --pypy PATH           # PyPy's columns too: it
                                                    # runs the plain child

--python and --lejit pick the Python and the LeJIT, which is installed into
that Python's venv first (tools/lejitenv.py: default 3.10 and main).
"""
import argparse
import glob
import os
import subprocess
import sys
import time
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BMDIR = os.path.join(ROOT, 'tools', 'pyperformance')
TARGET = 0.2


def take_pypy(argv):
    """the PyPy given by --pypy PATH, taken out of argv, or None"""
    if '--pypy' not in argv:
        return None
    i = argv.index('--pypy')
    path = argv[i + 1]
    del argv[i:i + 2]
    return path


def cells(tp, t, problem, who, prec):
    """a time column and a speed-up column against CPython's time tp, a
    note on what went wrong for who, and the speed-up when it counts; t is
    a time or None, problem None or (what, why): what is failed, skipped or
    differ"""
    if problem is None:
        return ' %8.3fs %7.*fx' % (t, prec, tp / t), '', tp / t
    what, why = problem
    tcol = '%8.3fs' % t if t is not None else '%9s' % what
    word = 'results differ' if what == 'differ' else what
    return ' %s %8s' % (tcol, 'differs' if what == 'differ' else ''), \
        '%s %s: %s' % (who, word, why) if why else '%s %s' % (who, word), None


def geomean(ratios):
    g = 1.0
    for r in ratios:
        g *= r
    return g ** (1 / len(ratios))


def pypy_header(width):
    return '%-*s %9s %9s %8s %9s %8s' % (width, '', 'CPython', 'LeJIT', 'speed-up',
                                          'PyPy', 'speed-up')


def pypy_geomean(width, jit, pypy, prec, what):
    """the geometric mean row of a table with PyPy's columns"""
    col = lambda rs: '%7.*fx' % (prec, geomean(rs)) if rs else '%8s' % '-'
    return '%-*s %9s %9s %s %9s %s  (%d %s with LeJIT, %d with PyPy)' % (
        width, 'geometric mean', '', '', col(jit), '', col(pypy), len(jit), what, len(pypy))


def lejit_dir(argv=None):
    """the LeJIT repository, for tools that read its history or tests:
    --lejit DIR (taken out of argv, and passed on to
    child processes in $LEJIT), else $LEJIT, else ~/work/lejit"""
    if argv and '--lejit' in argv:
        i = argv.index('--lejit')
        os.environ['LEJIT'] = os.path.abspath(argv[i + 1])
        del argv[i:i + 2]
    return os.path.abspath(os.path.expanduser(
        os.environ.get('LEJIT') or '~/work/lejit'))


def start_lejit(d=None):
    """import LeJIT, the one installed or else from the checkout d, start it
    and return its extension module; an older checkout's ni starts on import"""
    if d:
        sys.path.insert(0, d)
        has_lejit = os.path.isdir(os.path.join(d, 'lejit'))
    else:
        try:
            import lejit  # noqa: F401
            has_lejit = True
        except ImportError:
            has_lejit = False
    if has_lejit:
        import lejit
        if lejit._core is None:
            raise SystemExit('no LeJIT built for this Python in %s' % (d or lejit.__file__))
        lejit.start()
        return lejit._core
    import ni
    if hasattr(ni, 'start'):
        ni.start()
        return ni._core
    return ni


class Runner:
    """the part of pyperf.Runner the benchmarks use"""

    def __init__(self, *a, **kw):
        self.metadata = {}
        self.argparser = argparse.ArgumentParser()
        self.benches = []

    def parse_args(self, args=None):
        return self.argparser.parse_args([])

    def bench_func(self, name, func, *args, **kw):
        def timed(loops):
            t = time.perf_counter()
            for _ in range(loops):
                func(*args)
            return time.perf_counter() - t
        self.benches.append((name, timed))

    def bench_time_func(self, name, func, *args, **kw):
        self.benches.append((name, lambda loops: func(loops, *args)))

    def bench_async_func(self, name, func, *args, **kw):
        import asyncio

        def timed(loops):
            t = time.perf_counter()
            for _ in range(loops):
                asyncio.get_event_loop().run_until_complete(func(*args))
            return time.perf_counter() - t
        self.benches.append((name, timed))


def fake_pyperf():
    m = types.ModuleType('pyperf')
    m.Runner = Runner
    m.perf_counter = time.perf_counter
    m.python_implementation = lambda: 'cpython'
    sys.modules['pyperf'] = m
    return m


def load(script):
    """run the script as __main__ with the stand-in; its Runner's benches"""
    made = []
    orig = Runner.__init__

    def init(self, *a, **kw):
        orig(self, *a, **kw)
        made.append(self)
    Runner.__init__ = init
    fake_pyperf()
    sys.argv = [script]
    code = compile(open(script).read(), script, 'exec')
    # a real module in sys.modules, as when the script is run, so its classes
    # are found in their module like any program's
    main = types.ModuleType('__main__')
    main.__file__ = script
    sys.modules['__main__'] = main
    exec(code, main.__dict__)
    return [b for r in made for b in r.benches]


def measure(timed, n=None):
    """(loops, best time of five) of timed(loops) after one warm-up, the
    loops calibrated to about TARGET when n is None"""
    if n is None:
        n = 1
        while timed(n) < TARGET / 4 and n < 1 << 20:
            n *= 2
        n = max(1, int(n * TARGET / max(timed(n), 1e-6)))
    timed(n)               # warm-up (and compilation)
    return n, min(timed(n) for _ in range(5))


def child(mode, script, loops):
    if mode == 'lejit':
        start_lejit()
    out = {}
    for name, timed in load(script):
        out[name] = measure(timed, loops.get(name))
    print('RESULT ' + repr(out))


def run_child(mode, script, loops, python=None):
    p = subprocess.run([python or sys.executable, __file__, '--child', mode, script,
                        repr(loops)], stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, universal_newlines=True)
    lines = [l for l in p.stdout.splitlines() if l.startswith('RESULT ')]
    if p.returncode or not lines:
        return None, (p.stderr.strip().splitlines() or ['?'])[-1]
    return eval(lines[-1][7:]), None


def main():
    import lejitenv
    lejitenv.prepare(sys.argv)
    pypy = take_pypy(sys.argv)
    scripts = sorted(glob.glob(os.path.join(BMDIR, 'bm_*.py')))
    if '-k' in sys.argv:
        k = sys.argv[sys.argv.index('-k') + 1]
        scripts = [s for s in scripts if k in os.path.basename(s)]
    if pypy:
        return pypy_main(scripts, pypy)
    print('%-26s %9s %9s %8s' % ('', 'CPython', 'LeJIT', 'speed-up'))
    ratios = []
    for s in scripts:
        plain, err = run_child('plain', s, {})
        if plain is None:
            print('%-26s CPython failed: %s' % (os.path.basename(s), err))
            continue
        jit_res, err = run_child('lejit', s, {k: v[0] for k, v in plain.items()})
        for name, (n, tp) in sorted(plain.items()):
            if jit_res is None:
                print('%-26s %8.3fs   LeJIT failed: %s' % (name, tp, err[:60]))
                continue
            nn, tn = jit_res[name]
            if nn != n:
                print('%-26s loop counts differ: %d, %d' % (name, n, nn))
                continue
            ratios.append(tp / tn)
            print('%-26s %8.3fs %8.3fs %7.2fx %6d' % (name, tp, tn, tp / tn, n))
    if ratios:
        g = 1.0
        for r in ratios:
            g *= r
        print('%-26s %28.2fx  (%d benchmarks)' % ('geometric mean', g ** (1 / len(ratios)), len(ratios)))


def pypy_main(scripts, pypy):
    """main's table with PyPy's columns: PyPy runs the plain child with
    CPython's loop counts"""
    print(pypy_header(26))
    jit_ratios, pypy_ratios = [], []
    for s in scripts:
        plain, err = run_child('plain', s, {})
        if plain is None:
            print('%-26s CPython failed: %s' % (os.path.basename(s), err))
            continue
        loops = {k: v[0] for k, v in plain.items()}
        jit_res, jit_err = run_child('lejit', s, loops)
        pypy_res, pypy_err = run_child('plain', s, loops, pypy)
        for name, (n, tp) in sorted(plain.items()):
            row, notes = '%-26s %8.3fs' % (name, tp), []
            for res, err, who, ratios in ((jit_res, jit_err, 'LeJIT', jit_ratios),
                                          (pypy_res, pypy_err, 'PyPy', pypy_ratios)):
                t, problem = None, None
                if res is None:
                    problem = ('failed', err[:60])
                elif name not in res:
                    problem = ('skipped', 'its benches are %s' % ', '.join(sorted(res)))
                elif res[name][0] != n:
                    problem = ('failed', 'loop counts differ: %d, %d' % (n, res[name][0]))
                else:
                    t = res[name][1]
                text, note, ratio = cells(tp, t, problem, who, 2)
                row += text
                if note:
                    notes.append(note)
                if ratio:
                    ratios.append(ratio)
            print(row + ' %6d' % n + ('  ' + '; '.join(notes) if notes else ''))
    if jit_ratios or pypy_ratios:
        print(pypy_geomean(26, jit_ratios, pypy_ratios, 2, 'benchmarks'))


if __name__ == '__main__':
    if sys.argv[1:2] == ['--child']:
        child(sys.argv[2], sys.argv[3], eval(sys.argv[4]))
    else:
        main()
