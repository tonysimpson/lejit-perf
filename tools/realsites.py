"""Where LeJIT makes values real, and how often: each place a virtual or
compact value becomes a real object, ranked by how many times it ran.

    python3 tools/realsites.py raytrace mesh [--python 3.15] [--lejit DIR]
                               [--top 5] [-n 5] [--limit N] [--pointbreak DIR]

A name is a pyperformance benchmark (tools/pyperformance/bm_NAME.py), an
extended one as tools/pyperfext.py names it (networkx_connected_components),
a showcase (showcase/NAME.py) or a script's path. LeJIT (--lejit DIR, else
$LEJIT, else ~/work/lejit) is built as it ships into build/realsites/<version>,
once per run, for the venv of --python (default 3.10). A benchmark runs
once to compile and then -n iterations (default 5); only those iterations
are counted, not the imports and the first iteration's compiling. A
showcase or script runs once as __main__, counted from its start.

LeJIT has no hooks for this: the program runs under pointbreak (--pointbreak
DIR, else $POINTBREAK, else ~/work/pointbreak; its .venv runs this tool),
which follows one thread. Breakpoints on the compiler's make-real functions
(each virtual kind's compute function, read from its source_virtual_t) give
each site: the code the compiler writes for it, the function and
instruction being compiled, the type and form, and why, from the compiler's
C stack. An int3 at the start of that code then counts each run of it, in
pointbreak's C, so a site counts each time compiled code makes the value
real there, whether by a C call or inline. Breakpoints on le_compact_real,
real_of and the direct compute functions count what C code makes real at
run time. --limit N stops counting a site's code after N runs (shown as
N+), for speed. Struct offsets come from LeJIT's DWARF, read with pahole.

Each row is a site: where in compiled code (function, file:line), the type
and the form before (virtual or compact), why, and the count. Why is a C
call (the C function compiled code calls with the value), part of a value
being made real, a block reached from one being made real, or else what
the compiler or C code was doing, from its return addresses (addr2line): a
return or yield, a frame read (introspection), the garbage collector, an
item read by C code, and so on. Rows made real by C code at run time have
no compiled site; theirs is where C code did it, and "from compiled code"
or "from the interpreter" where its caller was. Code the compiler writes
nothing for (a constant) is no site.
"""
import collections
import glob
import json
import os
import re
import resource
import runpy
import shlex
import shutil
import signal
import subprocess
import sys

TOOLS = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(TOOLS)
sys.path.insert(0, TOOLS)
import lejitenv  # noqa: E402

BUILDS = os.path.join(ROOT, 'build', 'realsites')

# the child's signals to the tool: counting starts, counting stops (the
# first one also says LeJIT is loaded), and the run is over
ON, OFF, DONE = signal.SIGUSR1, signal.SIGUSR2, signal.SIGURG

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
    (r'traverse|gc_lister|get_referents|get_referrers|find_cycles|cycles_\w+',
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
PLUMBING = re.compile(r'^(psyco_compute_virtual|compute_vinfo|c_frames|le_compact_real\w*|'
                      r'real_of|face_fill|item_value|direct_xobj_vinfo|'
                      r'compute_\w+|direct_compute_\w+|psyco_generic_call|generic_call|'
                      r'direct_\w+|\?\?|_start|__libc_start\w*|main)$')
# what makes a block reached from another real
LINKING = re.compile(r'^(slot_value|set_fill|compact_dict_fill)$')
# a compute function that is no make-real: placeholders and frame words
NOT_MADE = re.compile(r'^(computed_do_not_use|generic_computed_cc|compute_frame_word)$')
MAX_FRAMES = 12


# ---- the target ------------------------------------------------------------

def where_line(code, instr):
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
    return line


def answer(query, answers):
    """for each [code object's address, instruction] in the file query, its
    [qualified name, file, line], or None where no code object there is
    alive, into the file answers"""
    import gc
    import types
    codes = {}

    def add(co):
        if id(co) not in codes:
            codes[id(co)] = co
            for c in co.co_consts:
                if isinstance(c, types.CodeType):
                    add(c)
    for o in gc.get_objects():
        if isinstance(o, types.FunctionType):
            add(o.__code__)
        elif isinstance(o, types.CodeType):
            add(o)
    out = []
    for address, instr in json.load(open(query)):
        co = codes.get(address)
        out.append(None if co is None else
                   [getattr(co, 'co_qualname', co.co_name), co.co_filename,
                    where_line(co, instr)])
    with open(answers, 'w') as f:
        json.dump(out, f)


def run(name, iterations, counted):
    """name's benchmark, showcase or script, with counted(f, *args) around
    what is counted"""
    import pyperf37

    def each(bench_name, timed):
        timed(1)
        counted(timed, iterations)
    script = os.path.join(TOOLS, 'pyperformance', 'bm_%s.py' % name)
    if os.path.exists(script):
        for bench_name, timed in pyperf37.load(script):
            each(bench_name, timed)
        return
    import pyperfext
    if any(b.name == name for b in pyperfext.extended()):
        b = pyperfext.find(name)
        pyperfext.install_deps([b])
        reason = pyperfext.missing(b)
        if reason:
            raise SystemExit('%s: %s' % (name, reason))
        pyperfext.load(b, each)
        return
    path = os.path.join(ROOT, 'showcase', name + '.py')
    if not os.path.exists(path):
        path = name
    if not os.path.exists(path):
        raise SystemExit('%s: no benchmark, showcase or script of that name' % name)
    counted(runpy.run_path, path, None, '__main__')


def child(argv):
    target, name, iterations, query, answers = argv
    sys.path.insert(0, target)
    for s in (ON, OFF, DONE):
        signal.signal(s, signal.SIG_IGN)
    # the program's own output isn't the report's
    null = os.open(os.devnull, os.O_WRONLY)
    os.dup2(null, 1)
    import pyperf37
    pyperf37.start_lejit()
    me = os.getpid()
    os.kill(me, OFF)

    def counted(f, *args):
        os.kill(me, ON)
        try:
            f(*args)
        finally:
            os.kill(me, OFF)
    run(name, int(iterations), counted)
    os.kill(me, DONE)
    answer(query, answers)


# ---- the tool --------------------------------------------------------------

def build(py, ref):
    version = lejitenv.output([py, '-c', 'import platform; print(platform.python_version())'])
    if not version:
        raise SystemExit('%s: no Python version' % py)
    target = os.path.join(BUILDS, version)
    # pip --target won't replace what an earlier run installed there
    shutil.rmtree(target, ignore_errors=True)
    lejitenv.install(py, ref, target)
    return target


def struct_offsets(so, name):
    """{member: offset} of struct or typedef name in so's DWARF (pahole),
    and its size as ''"""
    p = subprocess.run(['pahole', '-C', name, so], stdout=subprocess.PIPE,
                       stderr=subprocess.DEVNULL, universal_newlines=True)
    size = re.search(r'/\* size: (\d+)', p.stdout)
    out = {'': int(size.group(1))} if size else {}
    for line in p.stdout.splitlines():
        m = re.match(r'\s+.*?[\s*](\w+)(\[\d*\])*(:\d+)?;\s+/\*\s+(\d+)', line)
        if m and line.startswith('\t') and not line.startswith('\t\t'):
            out[m.group(1)] = int(m.group(4))
    if not out:
        raise SystemExit('pahole found no %s in %s (is pahole installed?)' % (name, so))
    return out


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

    def frame_names(self, frames):
        out = []
        for f, off in frames:
            out += self.names(f, off)
        return out


def reason(lines, frames, linked=False):
    names = [n for n in lines.frame_names(frames)
             if not PLUMBING.match(n) and not (linked and LINKING.match(n))]
    found = None
    for n in names:
        for pattern, r in WHY:
            if found is None and re.search(pattern, n):
                found = '%s (%s)' % (r, n)
    return found or 'other (%s)' % ' < '.join(names[:3]), names


class Site:
    """a place the compiler wrote code to make a value real"""
    __slots__ = ('start', 'co', 'instr', 'tp', 'form', 'c_function', 'part_of', 'frames',
                 'counter')


class Realsites:
    """the debugger's side: sites from the compiler, counts from the run"""

    def __init__(self, db, so, limit):
        import pointbreak
        self.pointbreak = pointbreak
        self.db = db
        self.so = so
        self.limit = limit
        po = struct_offsets(so, 'PsycoObject_s')
        pr = struct_offsets(so, 'pyc_data_t')
        vi = struct_offsets(so, 'vinfo_s')
        sk = struct_offsets(so, 'source_known_t')
        sv = struct_offsets(so, 'source_virtual_t')
        self.at_code = po['code']
        self.at_respawn_cnt = po['respawn_cnt']
        self.at_co = po['pr'] + pr['co']
        self.at_next_instr = po['pr'] + pr['next_instr']
        self.at_source = vi['source']
        self.at_array = vi['array']
        self.at_value = sk['value']
        self.at_compute_fn = sv['compute_fn']
        self.at_direct_fn = sv['direct_compute_fn']
        layout = struct_offsets(so, 'le_layout_t')
        self.at_layout_tp, self.at_layout_ops = layout['tp'], layout['ops']
        self.sv_size = sv['']
        self.sites = []
        self.computing = []           # (site or None) of each compute running
        self.c_calls = {}             # psyco_generic_call's entry stack pointer: C function
        self.counting = False
        self.since = {}               # counter: its hits when counting started
        self.counted = collections.Counter()   # counter: its hits counted
        self.runtime = collections.Counter()   # (form, type, frames, linked): count
        self.tp_names = {}
        self.code_ranges = []         # (lower, upper) of anonymous executable mappings
        self.mapped = []              # (lower, upper, pathname, base) of file mappings

    # -- reading the target
    def q(self, address):
        return self.db.read_fmt(address, 'Q')[0]

    def i32(self, address):
        return self.db.read_fmt(address, 'i')[0]

    def type_name(self, tp):
        if not tp:
            return None
        name = self.tp_names.get(tp)
        if name is None:
            try:
                name = self.db.read_string(self.q(tp + 24))
            except self.pointbreak.PointBreakException:
                name = '?'
            self.tp_names[tp] = name
        return name

    def remap(self):
        self.code_ranges, self.mapped = [], []
        for m in self.db.mappings():
            if m.executable and not m.pathname:
                self.code_ranges.append((m.lower, m.upper))
            elif m.pathname and not m.pathname.startswith('['):
                self.mapped.append((m.lower, m.upper, m.pathname, m.lower - m.offset))

    def place(self, address):
        """(file, offset) of a C address, or (None, 0) in compiled code
        (an anonymous executable mapping), or None where nothing maps it"""
        for again in (False, True):
            if again:
                self.remap()
            for lower, upper in self.code_ranges:
                if lower <= address < upper:
                    return None, 0
            for lower, upper, path, base in self.mapped:
                if lower <= address < upper:
                    return path, address - base
        return None

    def stack(self):
        """(the return addresses of the C stack as (file, offset), out to the
        first in compiled code; the C function of the psyco_generic_call
        among them, if any, as (file, offset), and that frame's index)"""
        out, c_function = [], None
        frame = self.db.frame
        rip = frame.registers.rip
        while len(out) < MAX_FRAMES:
            frame = frame.parent
            if frame is None:
                break
            lower, upper = self.generic_call
            if c_function is None and lower <= rip < upper:
                # its stack pointer at entry is its caller's, less the return address
                fn = self.c_calls.get(frame.registers.rsp - 8)
                c_function = fn and (self.place(fn), len(out) - 1)
            rip = frame.registers.rip
            p = self.place(rip)
            if p is None:
                break
            out.append(p)
            if p[0] is None:
                break
        return tuple(out), c_function

    def in_compiled_code(self, address):
        p = self.place(address)
        return p is not None and p[0] is None

    def vinfo(self, vi):
        """(its source_virtual_t, its type) of a virtual vinfo_t, or None"""
        source = self.q(vi + self.at_source)
        if source & 3 != 2:
            return None
        array = self.q(vi + self.at_array)
        if self.i32(array) <= 0:
            return None
        tp = None
        t = self.q(array + 8)
        if t:
            ts = self.q(t + self.at_source)
            if ts & 3 == 1:
                tp = self.q(ts - 1 + self.at_value)
        return source - 2, tp

    # -- setting up, once LeJIT is loaded
    def start(self):
        db = self.db
        syms = db.symbols(self.so)
        funcs = {s.low_addr: s.name for s in syms if s.is_code}
        base = re.compile(r'\.(lto_priv|constprop|isra|part)\.\d+')
        named = {base.sub('', n): a for a, n in funcs.items()}
        computes, directs = set(), set()
        for s in syms:
            if s.is_code or s.high_addr - s.low_addr != self.sv_size:
                continue
            fn, direct = self.q(s.low_addr + self.at_compute_fn), self.q(s.low_addr + self.at_direct_fn)
            if fn not in funcs or (direct and direct not in funcs):
                continue
            if not NOT_MADE.match(base.sub('', funcs[fn])):
                computes.add(fn)
            if direct and not re.match(r'direct_(compute_compact|compute_frame_word|computed_do_not_use)$',
                                       base.sub('', funcs[direct])):
                directs.add(direct)
        if not computes:
            raise SystemExit('no make-real functions found in %s' % self.so)
        self.compact_sv = next(s.low_addr for s in syms if s.name == 'psyco_compact_instance')
        handlers = [(fn, self.on_compute) for fn in computes] + \
                   [(fn, self.on_direct) for fn in directs] + \
                   [(named['psyco_generic_call'], self.on_generic_call),
                    (named['le_compact_real'], self.on_compact_real),
                    (named['real_of'], self.on_real_of)]
        self.breakpoints = [db.add_breakpoint(a, h, immediately=True) for a, h in handlers]
        span = {s.low_addr: (s.low_addr, s.high_addr) for s in syms if s.is_code}
        self.le_compact_real = span[named['le_compact_real']]
        self.generic_call = span[named['psyco_generic_call']]
        self.remap()

    # -- the compiler
    def on_generic_call(self, db):
        self.c_calls[db.registers.rsp] = db.registers.rsi
        return True

    def on_compute(self, db):
        regs = db.registers
        po, vi, fn = regs.rdi, regs.rsi, regs.rip
        made = self.vinfo(vi)
        site = None
        if (made is not None and self.q(made[0] + self.at_compute_fn) == fn
                and self.i32(po + self.at_respawn_cnt) >= 0):
            sv, tp = made
            site = Site()
            site.start = self.q(po + self.at_code)
            site.co = self.q(po + self.at_co)
            site.instr = self.i32(po + self.at_next_instr) & 0x7FFFFFFF
            site.tp = self.type_name(tp)
            site.form = 'compact' if sv == self.compact_sv else 'virtual'
            site.counter = None
            outer = [s for s in self.computing if s is not None]
            site.part_of = outer[-1].tp if outer else None
            site.c_function = None
            site.frames = ()
            if site.part_of is None:
                site.frames, site.c_function = self.stack()
        self.computing.append(site)

        def done(db):
            self.computing.pop()
            if site is None:
                return
            end = self.q(po + self.at_code)
            if not site.start < end:
                return              # nothing written: a constant
            site.counter = db.count_hits(site.start, limit=self.counting and self.limit)
            self.sites.append(site)
        db.finish(done)
        return True

    # -- C code at run time
    def note_runtime(self, form, tp, linked):
        self.runtime[form, self.type_name(tp), self.stack()[0], linked] += 1

    def block(self, c):
        """(type, whether it is filled after its object is made) of a block
        not yet made real, else None"""
        head = self.q(c)
        if head & 1:
            return None
        layout = head & 0xFFFFFFF0       # compact.h:LE_COMPACT_POINTER of a layout
        return self.q(layout + self.at_layout_tp), not self.q(layout + self.at_layout_ops)

    def on_compact_real(self, db):
        if self.counting and not self.in_compiled_code(self.q(db.registers.rsp)):
            made = self.block(db.registers.rdi)
            if made is not None:
                self.note_runtime('compact', made[0], False)
        return True

    def on_real_of(self, db):
        """a block reached from one being made real, which is then filled"""
        if self.counting:
            lower, upper = self.le_compact_real
            if not lower <= self.q(db.registers.rsp) < upper:
                made = self.block(db.registers.rdi)
                if made is not None and made[1]:
                    self.note_runtime('compact', made[0], True)
        return True

    def on_direct(self, db):
        if self.counting:
            made = self.vinfo(db.registers.rdi)
            if made is not None and self.q(made[0] + self.at_direct_fn) == db.registers.rip:
                self.note_runtime('virtual', made[1], False)
        return True

    # -- counting on and off
    def count(self, on):
        """counting starts or stops: --limit applies only while it runs"""
        for c in {s.counter for s in self.sites}:
            if on:
                self.since[c] = c.hits
                if self.limit and not c.done:
                    c.limit = c.hits + self.limit
            else:
                self.counted[c] += c.hits - self.since.get(c, 0)
                if self.limit and not c.done:
                    c.limit = None
        if not on:
            self.since = {}
        self.counting = on

    def run(self, query):
        """runs the target to its end, giving its last event"""
        P = self.pointbreak
        started = False
        while True:
            event = self.db.next_event()
            if event.name == P.EVENT_NAME_STOPPED and event.signal in (ON, OFF, DONE):
                if not started:
                    self.start()
                    started = True
                if event.signal == ON:
                    self.count(True)
                elif event.signal == OFF and self.counting:
                    self.count(False)
                elif event.signal == DONE:
                    self.ask(query)
                    self.finish_run()
            elif event.name in (P.EVENT_NAME_EXITED, P.EVENT_NAME_TERMINATED):
                return event
            elif event.name == P.EVENT_NAME_STOPPED and event.signal in (signal.SIGSEGV, signal.SIGBUS,
                                                                       signal.SIGILL, signal.SIGFPE):
                print('stopped by signal %d at %s' % (event.signal, event.location), file=sys.stderr)

    def ask(self, query):
        self.keys = sorted({(s.co, s.instr) for s in self.sites})
        with open(query, 'w') as f:
            json.dump([list(k) for k in self.keys], f)

    def finish_run(self):
        # nothing more to find or count: the target answers in peace
        for bp in self.breakpoints:
            self.db.remove_breakpoint(bp)

    # -- the report
    def table(self, answers, top, limit):
        lines = Lines()
        names = dict(zip(self.keys, json.load(open(answers))))
        lines.resolve([fr for s in self.sites for fr in s.frames] +
                      [(s.c_function[0][0], s.c_function[0][1] + 1) for s in self.sites
                       if s.c_function and s.c_function[0][0]] +
                      [fr for r in self.runtime for fr in r[2]])
        total = collections.Counter()
        capped = set()
        seen = set()
        for s in self.sites:
            n = self.counted.get(s.counter, 0)
            # a counter shared by several sites (the same code made real
            # twice, or nested) counts once for each
            if n == 0 or (s.counter, s.co, s.instr, s.tp, s.form) in seen:
                continue
            seen.add((s.counter, s.co, s.instr, s.tp, s.form))
            name = names.get((s.co, s.instr))
            if name is None:
                where = '? (code %#x)' % s.co
            else:
                qualname, f, line = name
                for d in (ROOT, os.path.expanduser('~')):
                    if f.startswith(d + os.sep):
                        f = f[len(d) + 1:]
                if f == __file__ or f.endswith('tools/realsites.py'):
                    continue
                where = '%s (%s:%d)' % (qualname, f, line)
            if s.part_of is not None:
                why = 'part of a %s made real' % s.part_of
            elif s.c_function is not None and all(
                    PLUMBING.match(x) for x in lines.frame_names(s.frames[:s.c_function[1] + 1])):
                # made real for the C call's arguments, not later in the call
                fn = s.c_function[0]
                why = 'C call: %s' % (lines.names(fn[0], fn[1] + 1)[-1] if fn[0] else '<compiled code>')
            else:
                why = reason(lines, s.frames)[0]
            key = (where, s.tp or '?', s.form, why)
            total[key] += n
            if limit and s.counter.done:
                capped.add(key)
        for (form, tp, frames, linked), n in self.runtime.items():
            names_ = lines.frame_names(frames)
            origin = ('from compiled code' if names_ and names_[-1] == '<compiled code>'
                      else 'from the interpreter' if any('EvalFrame' in x for x in names_)
                      else 'from C')
            why, kept = reason(lines, frames, linked)
            if linked:
                why = ('reached from a block compiled code made real'
                       if kept[:1] == ['<compiled code>'] else 'reached from a block made real: %s' % why)
            total['run time, %s' % origin, tp or '?', form, why] += n
        allc = sum(total.values())
        print('%d made real in all, at %d sites' % (allc, len(total)))
        print('%12s %6s  %-10s %-8s %-48s %s' % ('count', '%', 'type', 'form', 'site', 'why'))
        for key, n in total.most_common(top):
            site, tp, form, why = key
            shown = '%d+' % n if key in capped else '%d' % n
            print('%12s %5.1f%%  %-10s %-8s %-48s %s' % (shown, 100.0 * n / max(allc, 1), tp[:10],
                                                         form, site, why))


def realsites(py, target, name, iterations, top, limit):
    import pointbreak
    so = glob.glob(os.path.join(target, 'lejit', '_core*.so'))
    if not so:
        raise SystemExit('no LeJIT in %s' % target)
    work = os.path.join(target, 'run')
    os.makedirs(work, exist_ok=True)
    query, answers = os.path.join(work, 'query.json'), os.path.join(work, 'answers.json')
    for f in (query, answers):
        if os.path.exists(f):
            os.remove(f)
    env = dict(os.environ, PYTHONHASHSEED='0')
    cmd = ' '.join(shlex.quote(a) for a in
                   [py, os.path.abspath(__file__), '--child', target, name,
                    str(iterations), query, answers])
    db = pointbreak.create_debugger(cmd, environment=env)
    r = Realsites(db, so[0], limit)
    end = r.run(query)
    print('realsites: %s' % name)
    if not os.path.exists(answers):
        print('%s: ended before its report (%s)' % (name, end))
        return 1
    r.table(answers, top, limit)
    status = getattr(end, 'status', None)
    if status:
        print('%s: exit %d' % (name, status))
    return 1 if status else 0


def with_pointbreak(argv):
    """pointbreak imported, from --pointbreak DIR, $POINTBREAK or
    ~/work/pointbreak, re-running this under its .venv where need be"""
    d = lejitenv.take(argv, '--pointbreak') or os.environ.get('POINTBREAK') or \
        os.path.expanduser('~/work/pointbreak')
    d = os.path.abspath(d)
    sys.path.insert(0, d)
    try:
        import pointbreak  # noqa: F401
        return
    except ImportError:
        pass
    for venv in (d, os.path.expanduser('~/work/pointbreak')):
        py = os.path.join(venv, '.venv', 'bin', 'python')
        if os.path.exists(py) and os.path.realpath(py) != os.path.realpath(sys.executable):
            env = dict(os.environ, POINTBREAK=d)
            os.execve(py, [py, os.path.abspath(__file__)] + argv, env)
    raise SystemExit('no pointbreak at %s' % d)


def main(argv):
    if argv[:1] == ['--child']:
        return child(argv[1:])
    with_pointbreak(argv)
    # the target inherits it
    resource.setrlimit(resource.RLIMIT_AS, (4000000000, 4000000000))
    spec, ref = lejitenv.take(argv, '--python'), lejitenv.take(argv, '--lejit')
    top = int(lejitenv.take(argv, '--top') or 5)
    iterations = int(lejitenv.take(argv, '-n') or 5)
    limit = int(lejitenv.take(argv, '--limit') or 0) or None
    if not argv or any(a.startswith('-') for a in argv):
        raise SystemExit(__doc__)
    py = lejitenv.venv_python(lejitenv.find_python(spec or lejitenv.DEFAULT_PYTHON))
    target = build(py, ref or os.environ.get('LEJIT') or lejitenv.DEFAULT_LEJIT)
    failed = 0
    for name in argv:
        failed |= realsites(py, target, name, iterations, top, limit)
        sys.stdout.flush()
    return failed


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
