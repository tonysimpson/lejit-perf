"""A quick check that LeJIT's hot loops are still fast: warm instructions
per pass of each loop in smoke_loops.py, against its budget in
smoke_budgets.txt. Exits 1 if any loop is over budget. About 2 seconds.

    python3 tools/smoke.py [--python V|PATH] [--lejit REF|DIR] [-k NAME] [--update]

--python is a version (pyenv's newest match, as the other tools take it;
default 3.15) or the path of a Python, such as a venv's. With --lejit, that
GitHub ref or local checkout is built as a release build into its own
directory under build/smoke/ (tools/lejitenv.py; about 20 seconds) and
counted from there, leaving the venvs alone. Without it, the LeJIT that
Python imports is counted (for a version, whatever another tool last
installed in its venv under build/venv/; PYTHONPATH is passed on). A
checked build is refused. -k (repeatable) counts only loops whose names
contain it. --update writes the figures, plus 10%, as the budgets of this
Python's version; a version with none fails.

Each loop is counted in two fresh processes, both warmed by three short
runs: one then runs it PASSES more times and one doesn't; the difference
over PASSES is the figure, so start-up and compiling cancel out.
PYTHONHASHSEED=0 and address-space randomisation off, as instrcount.py.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

TOOLS = os.path.dirname(os.path.abspath(__file__))
BUDGETS = os.path.join(TOOLS, 'smoke_budgets.txt')
SMOKE_BUILDS = os.path.join(os.path.dirname(TOOLS), 'build', 'smoke')
HEADROOM = 1.10
WARM_PASSES = 200
WARM_RUNS = 3
sys.path.insert(0, TOOLS)
import instrcount  # noqa: E402
import lejitenv  # noqa: E402


def child(name, passes):
    import pyperf37
    import smoke_loops
    core = pyperf37.start_lejit()
    if hasattr(core, '_code_info'):
        sys.exit('a checked build of LeJIT: count a release build')
    fn = smoke_loops.LOOPS[name][0]
    for _ in range(WARM_RUNS):
        fn(WARM_PASSES)
    if passes:
        fn(passes)


def count(py, env, name, passes):
    """instructions:u of a child counting loop name, passes more times"""
    with tempfile.NamedTemporaryFile('r', suffix='.perf') as out:
        p = subprocess.run(['perf', 'stat', '-x,', '-e', 'instructions:u', '-o', out.name,
                            '--', 'setarch', os.uname().machine, '-R',
                            py, os.path.abspath(__file__), '--child', name, str(passes)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, env=env,
                           preexec_fn=instrcount.limit, universal_newlines=True, timeout=300)
        died = [l for l in p.stderr.splitlines()
                if l.endswith(instrcount.SIGNAL_TEXTS) or 'Fatal Python error' in l]
        if p.returncode or died:
            raise RuntimeError('%s: %s' % (name, p.stderr.strip()[-300:]))
        for line in out.read().splitlines():
            f = line.split(',')
            if len(f) > 2 and f[2].startswith('instructions'):
                return int(f[0])
    raise RuntimeError('no count for %s' % name)


def per_pass(py, env, name, passes):
    return (count(py, env, name, passes) - count(py, env, name, 0)) / passes


def measured(ref):
    """ref, and for a checkout its commit and whether it had changes"""
    if not os.path.isdir(ref):
        return ref
    git = ['git', '-C', ref]
    head = subprocess.run(git + ['rev-parse', '--short=12', 'HEAD'], stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, universal_newlines=True).stdout.strip()
    if not head:
        return ref
    dirty = subprocess.run(git + ['status', '--porcelain', '--untracked-files=normal'],
                           stdout=subprocess.PIPE, universal_newlines=True).stdout.strip()
    return '%s at %s%s' % (ref, head, ' with uncommitted changes' if dirty else '')


def read_budgets():
    """{version: {loop: budget}}"""
    budgets = {}
    if os.path.exists(BUDGETS):
        for line in open(BUDGETS):
            f = line.split('#')[0].split()
            if f:
                budgets.setdefault(f[1], {})[f[0]] = int(f[2])
    return budgets


def write_budgets(budgets):
    with open(BUDGETS, 'w') as out:
        out.write('# loop, Python version, budget: the most warm instructions per pass\n'
                  '# (main\'s count plus 10%), written by tools/smoke.py --update\n')
        for version in sorted(budgets, key=lejitenv.version_key):
            for loop, budget in budgets[version].items():
                out.write('%-16s %-6s %8d\n' % (loop, version, budget))


def main(argv):
    if not instrcount.shutil.which('setarch'):
        raise SystemExit('smoke.py needs setarch (util-linux)')
    spec, ref = lejitenv.take(argv, '--python'), lejitenv.take(argv, '--lejit')
    keys = []
    while '-k' in argv:
        keys.append(lejitenv.take(argv, '-k'))
    update = '--update' in argv
    if update:
        argv.remove('--update')
    if argv:
        raise SystemExit(__doc__)
    spec = spec or '3.15'
    if os.sep in spec:
        py = os.path.abspath(spec)          # as given: a venv's python keeps its venv
    else:
        py = lejitenv.venv_python(lejitenv.find_python(spec))
    full = lejitenv.output([py, '-c', 'import platform; print(platform.python_version())'])
    version = '.'.join(full.split('.')[:2])
    # a .pyc written by one of a pair of runs would count in it alone
    env = dict(os.environ, PYTHONHASHSEED='0', PYTHONDONTWRITEBYTECODE='1')
    if ref:
        target = os.path.join(SMOKE_BUILDS, '%s-%s' % (
            full, re.sub(r'[^\w.-]+', '_', os.path.abspath(ref) if os.path.isdir(ref) else ref)))
        # pip --target leaves a package already there in place
        if os.path.isdir(target):
            shutil.rmtree(target)
        lejitenv.install(py, ref, target)
        env['PYTHONPATH'] = target
    from smoke_loops import LOOPS
    names = [n for n in LOOPS if not keys or any(k in n for k in keys)]
    budgets = read_budgets()
    mine = budgets.get(version, {})
    start = time.time()
    figures = {n: per_pass(py, env, n, LOOPS[n][1]) for n in names}
    over = []
    for name in names:
        budget = mine.get(name)
        if budget is None:
            verdict = 'no budget'
        elif figures[name] > budget:
            verdict = 'OVER BUDGET'
            over.append(name)
        else:
            verdict = 'ok'
        print('%-16s %8.0f  budget %8s  %s' % (name, figures[name], budget or '-', verdict))
    print('%s, %s, %.0f s' % (version, measured(ref) if ref else py, time.time() - start))
    if update:
        mine.update((n, int(figures[n] * HEADROOM + 0.5)) for n in names)
        budgets[version] = mine
        write_budgets(budgets)
        print('budgets for %s written to %s' % (version, BUDGETS))
        return 0
    if over:
        print('FAIL: over budget: %s' % ' '.join(over))
        return 1
    if not mine:
        print('FAIL: no budgets for %s' % version)
        return 1
    print('PASS')
    return 0


if __name__ == '__main__':
    if sys.argv[1:2] == ['--child']:
        child(sys.argv[2], int(sys.argv[3]))
    else:
        sys.exit(main(sys.argv[1:]))
