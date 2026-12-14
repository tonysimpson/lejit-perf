"""The showcases (showcase/*.py) with and without LeJIT: each run once per
mode in a fresh process, its check lines compared, its own time (the last
line it prints) reported, with the geometric mean of the speed-ups.

    python3 tools/showcases.py            # table
    python3 tools/showcases.py -k mesh    # only names containing 'mesh'
    python3 tools/showcases.py --pypy PATH   # PyPy's columns too: it runs each as CPython does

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


def run(mode, path, python=None):
    """(check lines, time) of one run, or (None, why it failed)"""
    cmd = [python or sys.executable, path] if mode == 'plain' else \
        [sys.executable, os.path.abspath(__file__), '--child', path]
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           universal_newlines=True, timeout=900, preexec_fn=instrcount.limit,
                           env=dict(os.environ, PYTHONHASHSEED='0'), cwd=ROOT)
    except subprocess.TimeoutExpired:
        return None, 'timed out'
    lines = p.stdout.strip().splitlines()
    try:
        return lines[:-1], float(lines[-1])
    except (IndexError, ValueError):
        return None, (p.stderr.strip().splitlines() or ['?'])[-1][-80:]


def main():
    import lejitenv
    lejitenv.prepare(sys.argv)
    pypy = pyperf37.take_pypy(sys.argv)
    paths = sorted(glob.glob(os.path.join(ROOT, 'showcase', '*.py')))
    if '-k' in sys.argv:
        k = sys.argv[sys.argv.index('-k') + 1]
        paths = [p for p in paths if k in os.path.basename(p)]
    if pypy:
        return pypy_main(paths, pypy)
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
            print('%-16s %8.3fs %8.3fs %7.1fx' % (name, tp, tn, tp / tn), flush=True)
    if ratios:
        g = 1.0
        for r in ratios:
            g *= r
        print('%-16s %27.1fx  (%d showcases)' % ('geometric mean', g ** (1 / len(ratios)),
                                                  len(ratios)))


def pypy_main(paths, pypy):
    """main's table with PyPy's columns: PyPy runs each showcase as CPython
    does"""
    print(pyperf37.pypy_header(16), flush=True)
    jit_ratios, pypy_ratios = [], []
    for path in paths:
        name = os.path.basename(path)[:-3]
        check, tp = run('plain', path)
        if check is None:
            print('%-16s CPython failed: %s' % (name, tp), flush=True)
            continue
        row, notes = '%-16s %8.3fs' % (name, tp), []
        for mode, python, who, ratios in (('lejit', None, 'LeJIT', jit_ratios),
                                          ('plain', pypy, 'PyPy', pypy_ratios)):
            other, t = run(mode, path, python)
            problem = None
            if other is None:
                t, problem = None, ('failed', t)
            elif other != check:
                problem = ('differ', '')
            text, note, ratio = pyperf37.cells(tp, t, problem, who, 1)
            row += text
            if note:
                notes.append(note)
            if ratio:
                ratios.append(ratio)
        print(row + ('  ' + '; '.join(notes) if notes else ''), flush=True)
    if jit_ratios or pypy_ratios:
        print(pyperf37.pypy_geomean(16, jit_ratios, pypy_ratios, 1, 'showcases'))


if __name__ == '__main__':
    if sys.argv[1:2] == ['--child']:
        child(sys.argv[2])
    else:
        main()
