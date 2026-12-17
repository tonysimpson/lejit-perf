"""The showcases (showcase/*.py) with and without LeJIT: each run once per
mode in a fresh process, its check lines compared, its own time (the last
line it prints) reported, with the geometric mean of the speed-ups.

    python3 tools/showcases.py            # table
    python3 tools/showcases.py -k mesh    # only names containing 'mesh'
    python3 tools/showcases.py --pypy PATH   # PyPy's columns too: it runs each as CPython does
    python3 tools/showcases.py --cpython-jit PATH   # CPython's JIT's (pyperf37.take_columns)

--python and --lejit pick the Python and the LeJIT, which is installed into
that Python's venv first (tools/lejitenv.py: default 3.10 and main).
"""
import glob
import os
import runpy
import subprocess
import sys

TOOLS = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(TOOLS)
sys.path.insert(0, TOOLS)
import instrcount  # noqa: E402
import pyperf37  # noqa: E402


def child(path):
    pyperf37.start_lejit()
    runpy.run_path(path, run_name='__main__')


def run(mode, path, python=None, env=None):
    """(check lines, time) of one run, or (None, why it failed); env is
    added to the environment"""
    cmd = [python or sys.executable, path] if mode == 'plain' else \
        [sys.executable, os.path.abspath(__file__), '--child', path]
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           universal_newlines=True, timeout=900, preexec_fn=instrcount.limit,
                           env=dict(os.environ, PYTHONHASHSEED='0', **(env or {})), cwd=ROOT)
    except subprocess.TimeoutExpired:
        return None, 'timed out'
    lines = p.stdout.strip().splitlines()
    try:
        return lines[:-1], float(lines[-1])
    except (IndexError, ValueError):
        return None, (p.stderr.strip().splitlines() or ['?'])[-1][-80:]


def main():
    import lejitenv
    lejitenv.prepare(sys.argv, cpython_jit=False)
    columns = pyperf37.take_columns(sys.argv)
    paths = sorted(glob.glob(os.path.join(ROOT, 'showcase', '*.py')))
    if '-k' in sys.argv:
        k = sys.argv[sys.argv.index('-k') + 1]
        paths = [p for p in paths if k in os.path.basename(p)]
    if columns:
        return columns_main(paths, columns)
    print('%-16s %9s %9s %8s' % ('', 'CPython', 'LeJIT', 'speed-up'), flush=True)
    ratios = []
    for path in paths:
        name = os.path.basename(path)[:-3]
        check, tp = run('plain', path)
        if check is None:
            print('%-16s CPython failed: %s' % (name, tp), flush=True)
            continue
        jcheck, tn = run('lejit', path)
        if jcheck is None:
            print('%-16s %8.3fs   LeJIT failed: %s' % (name, tp, tn), flush=True)
        elif jcheck != check:
            print('%-16s %8.3fs %8.3fs  results differ' % (name, tp, tn), flush=True)
        else:
            ratios.append(tp / tn)
            pyperf37.keep_ratio('LeJIT', tp / tn)
            print('%-16s %8.3fs %8.3fs %7.1fx' % (name, tp, tn, tp / tn), flush=True)
    if ratios:
        g = 1.0
        for r in ratios:
            g *= r
        print('%-16s %27.1fx  (%d showcases)' % ('geometric mean', g ** (1 / len(ratios)),
                                                  len(ratios)))


def columns_main(paths, columns):
    """main's table with more columns (pyperf37.take_columns): each other
    Python runs each showcase as CPython does"""
    table = pyperf37.Table(16, columns, 1)
    print(table.header(), flush=True)
    for path in paths:
        name = os.path.basename(path)[:-3]
        check, tp = run('plain', path)
        if check is None:
            print('%-16s CPython failed: %s' % (name, tp), flush=True)
            continue
        got = {}
        for c in columns:
            other, t = run(c.mode, path, c.python, c.env)
            if other is None:
                got[c.name] = None, ('failed', t)
            elif other != check:
                got[c.name] = t, ('differ', '')
            else:
                got[c.name] = t, None
        print(table.row(name, tp, got), flush=True)
    print(table.geomean('showcases'))


if __name__ == '__main__':
    if sys.argv[1:2] == ['--child']:
        child(sys.argv[2])
    else:
        main()
