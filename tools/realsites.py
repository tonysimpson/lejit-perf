"""Where LeJIT makes values real, and how often: each place a virtual or
compact value becomes a real object, ranked by how many times it ran.

    python3 tools/realsites.py raytrace mesh [--python 3.15] [--lejit DIR]
                               [--top 5] [-n 5]

A name is a pyperformance benchmark (tools/pyperformance/bm_NAME.py), an
extended one as tools/pyperfext.py names it (networkx_connected_components),
a showcase (showcase/NAME.py) or a script's path. LeJIT (--lejit DIR, else
$LEJIT, else main) is built with LEJIT_DEV_REALSITES=1 into
build/realsites/<version>, once per run, for the venv of --python (default
3.10). A benchmark runs once to compile and then -n iterations (default
5); only those iterations are counted, not the imports and the first
iteration's compiling. A showcase or script runs once as __main__, counted
from its start.

Each row is a site: where in compiled code (function, file:line), the type
and the form before (virtual or compact), why, and the count. Why is a C
call (the C function named), part of a value being made real, a block
reached from one being made real, or else what the compiler or C code was
doing, from its return addresses (addr2line): a return or yield, a frame
read (introspection), the garbage collector, an item read by C code, and
so on. Rows made real by C code at run time have no compiled site; theirs
is where C code did it, and "from compiled code" or "from the
interpreter" where its caller was.
"""
import collections
import os
import re
import runpy
import shutil
import subprocess
import sys

TOOLS = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(TOOLS)
sys.path.insert(0, TOOLS)
import lejitenv  # noqa: E402
import pyperf37  # noqa: E402

BUILDS = os.path.join(ROOT, 'build', 'realsites')

# what the compiler or C code was doing, from the names of the functions
# its return addresses are in, innermost first: the first match names it
WHY = [
    (r'PsycoObject_Is$|integer_cmp', 'an identity test (is)'),
    (r'builtin_id|CompactAddress', 'id()'),
    (r'make_dead_virtuals_real', 'a dead local, at a loop head'),
    (r'limit_nested_weight', 'nesting limit, at a call'),
    (r'ForcePieces|force_walk', "a list's pieces joined"),
    (r'iternext|compile_iteration', 'iteration'),
    (r'^slot_locals$|f_locals|frame_locals|locals_map|_getframe|lm_vinfo',
     'introspection: a frame read'),
    (r'traverse|gc_lister|get_referents|get_referrers|find_cycles|cycles_real',
     'introspection: the garbage collector'),
    (r'trace|profile|monitor', 'introspection: tracing'),
    (r'genrecord|gen_escape|gen_record|escaped', 'generator escape'),
    (r'(?i)yield', 'yield'),
    (r'(?i)return|vr_|RETURN_VALUE', 'return'),
    (r'le_list_item|le_tuple_item|le_list_as_tuple|slot_value|le_\w+_item',
     'an item read by C code'),
    (r'(?i)store|setattr|setitem|set_item|STORE_', 'a store into a real object'),
    (r'(?i)fallback|interpret', 'handed to the interpreter'),
]
# functions that say nothing about why
PLUMBING = re.compile(r'^(psyco_realsite_compute|psyco_compute_virtual|compute_vinfo|'
                      r'le_realsite_runtime|c_frames|le_compact_real\w*|real_of|'
                      r'compute_\w+|psyco_generic_call|generic_call|direct_\w+|'
                      r'\?\?|_start|__libc_start\w*|main)$')


def build(py, ref):
    version = lejitenv.output([py, '-c', 'import platform; print(platform.python_version())'])
    if not version:
        raise SystemExit('%s: no Python version' % py)
    target = os.path.join(BUILDS, version)
    # pip --target won't replace what an earlier run installed there
    shutil.rmtree(target, ignore_errors=True)
    lejitenv.install(py, ref, target, dev={'LEJIT_DEV_REALSITES': '1'})
    return target


class Lines:
    """addr2line for return addresses in mapped files, one call per file"""

    def __init__(self):
        self.cache = {}

    def resolve(self, addrs):
        byfile = collections.defaultdict(set)
        for f, off in addrs:
            if f and (f, off) not in self.cache:
                byfile[f].add(off)
        for f, offs in byfile.items():
            offs = sorted(offs)
            # a return address is past its call: look up the call
            p = subprocess.run(['addr2line', '-f', '-i', '-C', '-a', '-e', f]
                               + ['%#x' % max(o - 1, 0) for o in offs],
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               universal_newlines=True)
            chunks, cur = [], None
            for line in p.stdout.splitlines():
                if line.startswith('0x') and re.match(r'^0x[0-9a-f]+$', line):
                    cur = []
                    chunks.append(cur)
                elif cur is not None:
                    cur.append(line)
            for off, chunk in zip(offs, chunks):
                names = [re.sub(r'\.(isra|constprop|part|cold|lto_priv)\.\d+', '', chunk[i])
                         for i in range(0, len(chunk) - 1, 2)]
                self.cache[f, off] = names or ['??']
            for off in offs:
                self.cache.setdefault((f, off), ['??'])

    def names(self, f, off):
        if not f:
            return ['<compiled code>']
        return self.cache.get((f, off), ['??'])


def symbol(lines, f, off):
    lines.resolve([(f, off)])
    return lines.names(f, off)[-1]


def frame_names(lines, frames):
    out = []
    for f, off in frames:
        out += lines.names(f, off)
    return out


def why(lines, row):
    code, instr, form, tp, fn, part_of, linked, frames, count = row
    if fn:
        # a function's address, not a return address: undo resolve's -1
        return 'C call: %s' % symbol(lines, fn[0], fn[1] + 1)
    if part_of is not None:
        return 'part of a %s made real' % part_of.__name__
    names = [n for n in frame_names(lines, frames) if not PLUMBING.match(n)]
    reason = None
    for n in names:
        for pattern, r in WHY:
            if reason is None and re.search(pattern, n):
                reason = '%s (%s)' % (r, n)
    if reason is None:
        reason = 'other (%s)' % ' < '.join(names[:3])
    if linked:
        # the frames are those of the block it was reached from
        if names[:1] == ['<compiled code>']:
            return 'reached from a block compiled code made real'
        return 'reached from a block made real: %s' % reason
    return reason


def where(lines, row):
    code, instr, form, tp, fn, part_of, linked, frames, count = row
    if code is None:
        names = frame_names(lines, frames)
        origin = ('from compiled code' if names and names[-1] == '<compiled code>'
                  else 'from the interpreter' if any('EvalFrame' in n for n in names)
                  else 'from C')
        return 'run time, %s' % origin
    line = code.co_firstlineno
    if hasattr(code, 'co_lines'):
        for start, end, ln in code.co_lines():
            if start <= instr < end and ln is not None:
                line = ln
                break
    else:
        import dis
        for off, ln in dis.findlinestarts(code):
            if off > instr:
                break
            line = ln
    f = code.co_filename
    for d in (ROOT, os.path.expanduser('~')):
        if f.startswith(d + os.sep):
            f = f[len(d) + 1:]
    return '%s (%s:%d)' % (code.co_qualname if hasattr(code, 'co_qualname') else code.co_name,
                           f, line)


def table(counts, top):
    lines = Lines()
    lines.resolve([fr for r in counts for fr in r[7]] +
                  [(r[4][0], r[4][1] + 1) for r in counts if r[4]])
    total = collections.Counter()
    for r, n in counts.items():
        if n == 0 or (r[0] is not None and r[0].co_filename == __file__):
            continue
        r = r + (n,)
        tp = r[3].__name__ if r[3] is not None else '?'
        total[where(lines, r), tp, r[2], why(lines, r)] += n
    allc = sum(total.values())
    print('%d made real in all, at %d sites' % (allc, len(total)))
    print('%12s %6s  %-10s %-8s %-48s %s' % ('count', '%', 'type', 'form', 'site', 'why'))
    for (site, tp, form, reason), n in total.most_common(top):
        print('%12d %5.1f%%  %-10s %-8s %-48s %s' % (n, 100.0 * n / max(allc, 1), tp[:10],
                                                     form, site, reason))


def run(name, iterations):
    """name's benchmark, showcase or script under LeJIT: the count of each
    site's row (_realsites' rows without their count) while it ran"""
    core = pyperf37.start_lejit()
    if not hasattr(core, '_realsites'):
        raise SystemExit('LeJIT here was not built with LEJIT_DEV_REALSITES=1')
    counts = collections.Counter()

    def counted(f, *args):
        before = {r[:8]: r[8] for r in core._realsites()}
        f(*args)
        for r in core._realsites():
            counts[r[:8]] += r[8] - before.get(r[:8], 0)

    def each(bench_name, timed):
        timed(1)
        counted(timed, iterations)
    script = os.path.join(TOOLS, 'pyperformance', 'bm_%s.py' % name)
    if os.path.exists(script):
        for bench_name, timed in pyperf37.load(script):
            each(bench_name, timed)
        return counts
    import pyperfext
    if any(b.name == name for b in pyperfext.extended()):
        b = pyperfext.find(name)
        pyperfext.install_deps([b])
        reason = pyperfext.missing(b)
        if reason:
            raise SystemExit('%s: %s' % (name, reason))
        pyperfext.load(b, each)
        return counts
    path = os.path.join(ROOT, 'showcase', name + '.py')
    if not os.path.exists(path):
        path = name
    if not os.path.exists(path):
        raise SystemExit('%s: no benchmark, showcase or script of that name' % name)
    counted(runpy.run_path, path, None, '__main__')
    return counts


def child(argv):
    target, name, iterations, top = argv[0], argv[1], int(argv[2]), int(argv[3])
    sys.path.insert(0, target)
    counts = run(name, iterations)
    sys.stdout.flush()
    print('== realsites: %s' % name)
    table(counts, top)
    sys.stdout.flush()


def main(argv):
    if argv[:1] == ['--child']:
        return child(argv[1:])
    spec, ref = lejitenv.take(argv, '--python'), lejitenv.take(argv, '--lejit')
    top = int(lejitenv.take(argv, '--top') or 5)
    iterations = int(lejitenv.take(argv, '-n') or 5)
    if not argv or any(a.startswith('-') for a in argv):
        raise SystemExit(__doc__)
    py = lejitenv.venv_python(lejitenv.find_python(spec or lejitenv.DEFAULT_PYTHON))
    target = build(py, ref or os.environ.get('LEJIT') or 'main')
    failed = 0
    for name in argv:
        p = subprocess.run(['prlimit', '--as=4000000000', py, os.path.abspath(__file__),
                            '--child', target, name, str(iterations), str(top)],
                           env=dict(os.environ, PYTHONHASHSEED='0'),
                           stdout=subprocess.PIPE, universal_newlines=True)
        out = p.stdout
        # the program's own output comes before the table
        mark = '== realsites: '
        print(out[out.find(mark) + 3:] if mark in out else out, end='')
        if p.returncode:
            print('%s: exit %d' % (name, p.returncode))
            failed = 1
    return failed


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
