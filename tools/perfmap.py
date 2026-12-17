"""Profile a program under LeJIT with perf, compiled code named by the
Python function it was compiled for.

    build/venv/prof-3.12/bin/python tools/perfmap.py PYTHON SCRIPT [ARGS...]

PYTHON runs SCRIPT (which starts LeJIT itself), under pointbreak: a
breakpoint on vcompiler.c:psyco_compile_code reads, from the process's
memory through _core's DWARF (byterunner-dwarf), the code object being
compiled and its bytecode position on entry, and the buffer's start on
return. Each buffer is written to /tmp/perf-PID.map as running to the
next buffer's start (capped), so `perf report` names it
`qualname@position (file)`. perf records the process meanwhile; the
recording goes to OUT (default perf.data). With DUMP=FILE, the compiled
code is saved there as the process finalizes: for each buffer, its start
and size (8 bytes each, little-endian) then its bytes.

Trapping slows compiling only; warm code runs untrapped. One thread.
The prof venv: pointbreak (its .py and built extensions copied in),
byterunner and byterunner-dwarf (editable), pyelftools, intervaltree,
capstone, numpy.
"""
import os
import shlex
import signal
import subprocess
import sys

import byterunner as br
import byterunner_dwarf as dwarf
import pointbreak

CAP = 1 << 16  # largest size given to one buffer


def core_path(python, script_dir):
    out = subprocess.run(
        [python, '-c', 'import lejit._core as c; print(c.__file__)'],
        capture_output=True, text=True, cwd=script_dir, check=True)
    return out.stdout.strip()


def main():
    out = os.environ.get('OUT', 'perf.data')
    python, script = sys.argv[1], sys.argv[2]
    core = core_path(python, os.path.dirname(os.path.abspath(script)))
    types = dwarf.Types(open(core, 'rb').read(), cache=True)
    Po, Code, Buf = (types.struct(n) for n in
                     ('PsycoObject', 'PyCodeObject', 'CodeBufferObject'))
    ascii_size = 40  # sizeof(PyASCIIObject): a compact ASCII str's text follows

    db = pointbreak.create_debugger(' '.join(shlex.quote(a) for a in sys.argv[1:]))
    pid = db._pid
    starts = {}  # buffer start -> name
    names = {}  # code object address -> 'qualname (file)'

    def text(addr):
        n = db.read_fmt(addr + 16, 'q')[0]  # PyASCIIObject.length
        return db.read(addr + ascii_size, min(n, 200)).decode('ascii', 'replace')

    def code_name(co):
        if co not in names:
            c = br.Parser(Code, pid=pid, at=co).root
            try:
                names[co] = '%s (%s)' % (text(c.co_qualname()),
                                         os.path.basename(text(c.co_filename())))
            except Exception:
                names[co] = 'code@%x' % co
        return names[co]

    def compiling(db):
        p = br.Parser(Po, pid=pid, at=db.registers.rdi).root
        co, at = p.pr.co(), p.pr.next_instr()
        name = '%s@%d' % (code_name(co), at) if co else 'stub'

        def returned(db):
            buf = db.registers.rax
            if buf:
                start = br.Parser(Buf, pid=pid, at=buf).root.codestart()
                starts[start] = name
            return True
        db.finish(returned)
        return True

    db.add_breakpoint('psyco_compile_code', compiling)
    dump = os.environ.get('DUMP')

    def finalizing(db):
        # the compiled code, saved while the process still has it
        order = sorted(starts)
        with open(dump, 'wb') as f:
            for i, s in enumerate(order):
                end = order[i + 1] if i + 1 < len(order) else s + CAP
                n = min(end - s, CAP)
                f.write(s.to_bytes(8, 'little') + n.to_bytes(8, 'little'))
                f.write(db.read(s, n))
        return False
    if dump:
        db.add_breakpoint('Py_FinalizeEx', finalizing)
    perf = subprocess.Popen(['perf', 'record', '-q', '-F', '2000', '-o', out,
                             '-p', str(pid)])
    try:
        db.continue_to_last_event()
    finally:
        perf.send_signal(signal.SIGINT)
        perf.wait()
    order = sorted(starts)
    with open('/tmp/perf-%d.map' % pid, 'w') as f:
        for i, s in enumerate(order):
            end = order[i + 1] if i + 1 < len(order) else s + CAP
            f.write('%x %x %s\n' % (s, min(end - s, CAP), starts[s]))
    print('%d buffers named in /tmp/perf-%d.map' % (len(order), pid))


if __name__ == '__main__':
    main()
