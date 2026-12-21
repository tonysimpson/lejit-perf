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
    python3 tools/pyperf37.py --cpython-jit PATH    # CPython's JIT's columns
                                                    # too (take_columns)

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


class Column:
    """a column of a timing table beside plain CPython's: LeJIT (mode
    'lejit', in this Python) or another Python running the plain child with
    env; its speed-up is over plain CPython, and over each column named in
    against too"""

    def __init__(self, name, mode='plain', python=None, env=None, against=()):
        self.name, self.mode, self.python = name, mode, python
        self.env, self.against = env or {}, tuple(against)
        self.ratios = {b: [] for b in ('CPython',) + self.against}
        self.totals = {b: [0.0, 0.0] for b in self.ratios}   # base's time, this one's
        self.version = python_version(python, self.env)

    def environ(self):
        return dict(os.environ, **self.env)


def python_version(python=None, env=None):
    """the version of python (this one if None), PyPy's own as well"""
    return subprocess.run(
        [python or sys.executable, '-c', 'import platform, sys\n'
         'v = platform.python_version()\n'
         'p = getattr(sys, "pypy_version_info", None)\n'
         'print("PyPy %d.%d.%d/%s" % (p[:3] + (v[:v.rindex(".")],)) if p else v)'],
        stdout=subprocess.PIPE, universal_newlines=True, check=True,
        env=dict(os.environ, **(env or {}))).stdout.strip()


def take_columns(argv):
    """the columns of a timing table, taken out of argv: LeJIT's, then
    PyPy's for --pypy PATH, then for --cpython-jit PATH plain CPython of
    that build (--cpython-plain PATH, else the plain build beside it that
    tools/build_cpython_jit.sh makes) and its JIT, set against it; None
    when neither is given (the tool's own short table)"""
    import lejitenv
    pypy, jit = lejitenv.take(argv, '--pypy'), lejitenv.take(argv, '--cpython-jit')
    plain = lejitenv.take(argv, '--cpython-plain')
    if not pypy and not jit:
        return None
    cols = [Column('LeJIT', 'lejit')]
    if pypy:
        cols.append(Column('PyPy', python=pypy))
    if jit:
        jit = os.path.abspath(jit)
        if plain is None:
            prefix, rest = jit.split(os.sep + 'bin' + os.sep, 1)
            plain = os.path.join(os.path.dirname(prefix), 'plain', 'bin', rest)
            if os.path.basename(prefix) != 'jit' or not os.path.exists(plain):
                raise SystemExit('--cpython-jit %s: no plain build beside it; '
                                 'give one with --cpython-plain PATH' % jit)
        on = {'PYTHON_JIT': '1'}
        if subprocess.run([jit, '-c', 'import sys; print(sys._jit.is_enabled())'],
                          stdout=subprocess.PIPE, universal_newlines=True,
                          env=dict(os.environ, **on)).stdout.strip() != 'True':
            raise SystemExit('%s has no JIT that PYTHON_JIT=1 turns on' % jit)
        cols.append(Column('CPython plain', python=os.path.abspath(plain)))
        cols.append(Column('CPython JIT', python=jit, env=on, against=('CPython plain',)))
    return cols


def short(version):
    """X.Y of a version"""
    return '.'.join(version.split('.')[:2])


def geomean(ratios):
    g = 1.0
    for r in ratios:
        g *= r
    return g ** (1 / len(ratios))


def keep_ratio(column, ratio, base='CPython', version=''):
    """add a benchmark's speed-up to the file $LEJIT_BENCH_RATIOS, if set, for
    overall: tools/benchmarks.sh sets it for every table of a run. version is
    the column's Python, if it isn't this one"""
    path = os.environ.get('LEJIT_BENCH_RATIOS')
    if path:
        with open(path, 'a') as f:
            f.write('%s\t%s\t%s\t%r\n' % (column, version, base, ratio))


def overall(path):
    """print the geometric mean of each column's speed-ups in path (keep_ratio),
    every benchmark of every table counting once: those over this Python's
    CPython, then those over another column, each saying what it's over"""
    me = python_version()
    ratios, labels = {}, {'CPython': 'CPython ' + me}
    with open(path) as f:
        for line in f:
            column, version, base, ratio = line.rstrip('\n').split('\t')
            ratios.setdefault(base, {}).setdefault(column, []).append(float(ratio))
            labels[column] = {'LeJIT': 'LeJIT on ' + me, 'PyPy': version,
                              'CPython plain': 'CPython %s without its JIT' % version,
                              'CPython JIT': 'CPython %s with its JIT' % version}[column]
    if not ratios:
        print('(no benchmark ran)')
    for i, (base, columns) in enumerate(ratios.items()):
        if i:
            print()
        print('%-50s %8s %11s' % ('speed-up over ' + labels[base], 'geomean', 'benchmarks'))
        for column, rs in columns.items():
            print('%-50s %7.2fx %11d' % ('  ' + labels[column], geomean(rs), len(rs)))


class Table:
    """a timing table: plain CPython's time, then each column's time and
    speed-ups. A column's speed-up over another column counts only when
    both ran; its notes say why one didn't"""

    def __init__(self, width, columns, prec):
        self.width, self.columns, self.prec = width, columns, prec

    def cols(self, c):
        """the speed-up columns of c: over plain CPython, then its against"""
        return ('CPython',) + c.against

    def header(self):
        me = python_version()
        names, versions, what = '%-*s %9s' % (self.width, '', 'CPython'), \
            '%-*s %9s' % (self.width, '', me), '%-*s %9s' % (self.width, '', 'time')
        for c in self.columns:
            n = len(self.cols(c))
            span = 10 + 9 * n
            names += ' %*s' % (span - 1, c.name)
            versions += ' %*s' % (span - 1, c.version if c.mode == 'plain' else 'on ' + me)
            what += ' %9s' % 'time' + ''.join(
                ' %8s' % ('speed-up' if b == 'CPython' and len(self.cols(c)) == 1 else
                          'vs ' + short(me) if b == 'CPython' else
                          'vs ' + short(self.find(b).version))
                for b in self.cols(c))
        return '\n'.join((names, versions, what))

    def find(self, name):
        return next(c for c in self.columns if c.name == name)

    def row(self, name, tp, got, tail=''):
        """the row for plain CPython's time tp; got maps each column's name
        to (time or None, problem or None), problem being (what, why): what
        is failed, skipped or differ"""
        row, notes = '%-*s %8.3fs' % (self.width, name, tp), []
        for c in self.columns:
            t, problem = got[c.name]
            if problem is not None:
                what, why = problem
                word = 'results differ' if what == 'differ' else what
                notes.append('%s %s: %s' % (c.name, word, why) if why else '%s %s' % (c.name, word))
                row += ' %8.3fs' % t if t is not None else ' %9s' % what
                row += ''.join(' %8s' % ('differs' if what == 'differ' else '')
                               for _ in self.cols(c))
                continue
            row += ' %8.3fs' % t
            for b in self.cols(c):
                bt = tp if b == 'CPython' else got[b][0] if got[b][1] is None else None
                if bt is None:
                    row += ' %8s' % '-'
                    continue
                row += ' %7.*fx' % (self.prec, bt / t)
                c.ratios[b].append(bt / t)
                keep_ratio(c.name, bt / t, b, c.version)
                c.totals[b][0] += bt
                c.totals[b][1] += t
        return row + tail + ('  ' + '; '.join(notes) if notes else '')

    def total(self):
        """the row of total times and speed-ups over the benchmarks each
        pair ran"""
        row = '%-*s %9s' % (self.width, 'total', '')
        for c in self.columns:
            row += ' %8.3fs' % c.totals['CPython'][1] if c.totals['CPython'][1] else ' %9s' % '-'
            row += ''.join(' %7.*fx' % (self.prec, c.totals[b][0] / c.totals[b][1])
                           if c.totals[b][1] else ' %8s' % '-' for b in self.cols(c))
        return row

    def geomean(self, what):
        row, counts = '%-*s %9s' % (self.width, 'geometric mean', ''), []
        for c in self.columns:
            row += ' %9s' % ''
            for b in self.cols(c):
                rs = c.ratios[b]
                row += ' %7.*fx' % (self.prec, geomean(rs)) if rs else ' %8s' % '-'
            counts.append('%d %s' % (len(c.ratios['CPython']), c.name))
        return row + '  (%s: %s)' % (what, ', '.join(counts))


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
        if not hasattr(lejit, '_core'):
            # today's LeJIT: the extension itself, which starts on import
            return lejit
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


def run_child(mode, script, loops, python=None, env=None):
    p = subprocess.run([python or sys.executable, __file__, '--child', mode, script,
                        repr(loops)], stdout=subprocess.PIPE, env=env,
                       stderr=subprocess.PIPE, universal_newlines=True)
    lines = [l for l in p.stdout.splitlines() if l.startswith('RESULT ')]
    if p.returncode or not lines:
        return None, (p.stderr.strip().splitlines() or ['?'])[-1]
    return eval(lines[-1][7:]), None


def main():
    import lejitenv
    lejitenv.prepare(sys.argv, cpython_jit=False)
    columns = take_columns(sys.argv)
    scripts = sorted(glob.glob(os.path.join(BMDIR, 'bm_*.py')))
    if '-k' in sys.argv:
        k = sys.argv[sys.argv.index('-k') + 1]
        scripts = [s for s in scripts if k in os.path.basename(s)]
    if columns:
        return columns_main(scripts, columns)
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
            keep_ratio('LeJIT', tp / tn)
            print('%-26s %8.3fs %8.3fs %7.2fx %6d' % (name, tp, tn, tp / tn, n))
    if ratios:
        g = 1.0
        for r in ratios:
            g *= r
        print('%-26s %28.2fx  (%d benchmarks)' % ('geometric mean', g ** (1 / len(ratios)), len(ratios)))


def columns_main(scripts, columns):
    """main's table with more columns (take_columns): each runs its child
    with CPython's loop counts"""
    table = Table(26, columns, 2)
    print(table.header(), flush=True)
    for s in scripts:
        plain, err = run_child('plain', s, {})
        if plain is None:
            print('%-26s CPython failed: %s' % (os.path.basename(s), err), flush=True)
            continue
        loops = {k: v[0] for k, v in plain.items()}
        runs = {c.name: run_child(c.mode, s, loops, c.python, c.environ()) for c in columns}
        for name, (n, tp) in sorted(plain.items()):
            got = {}
            for c in columns:
                res, err = runs[c.name]
                if res is None:
                    got[c.name] = None, ('failed', err[:60])
                elif name not in res:
                    got[c.name] = None, ('skipped', 'its benches are %s' % ', '.join(sorted(res)))
                elif res[name][0] != n:
                    got[c.name] = None, ('failed', 'loop counts differ: %d, %d'
                                         % (n, res[name][0]))
                else:
                    got[c.name] = res[name][1], None
            print(table.row(name, tp, got, ' %6d' % n), flush=True)
    print(table.geomean('benchmarks'))


if __name__ == '__main__':
    if sys.argv[1:2] == ['--child']:
        child(sys.argv[2], sys.argv[3], eval(sys.argv[4]))
    elif sys.argv[1:2] == ['--overall']:
        overall(sys.argv[2])
    else:
        main()
