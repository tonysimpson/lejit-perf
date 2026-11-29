"""Make the repositories bm_hg.py runs on, under build/hg/, once:

  repo   Mercurial's own repository up to REVISION (the 7.2.4 release, 55155
         changesets), cloned from URL with a working copy of REVISION
  dirty  a local clone of it whose working copy has MODIFIED files grown by
         a line, REMOVED files deleted and UNKNOWN new files

Cloned without clone bundles or stream clones, recomputing every delta and
storing with zlib (pure Mercurial has no zstd), so the store is the same
byte for byte whenever it is made with the same Mercurial; it is made with
the C extensions, which are much faster at it. Working files get one fixed time, and the
dirstate records them, so status reads no file and writes nothing. Then
each command bm_hg.py runs is run once, so caches are filled before any is
counted; the commands are checked to leave both repositories unchanged.

Run by tools/pyperfext.py, with Mercurial on sys.path; prints nothing when
build/hg/ is already made.
"""
import hashlib
import os
import shutil
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
URL = 'https://www.mercurial-scm.org/repo/hg'
REVISION = '9cd0b72b5e8e3b5b0ec8e0b60b9114d3aa22218d'
FILE_TIME = 1767225600  # 1 January 2026
MODIFIED, REMOVED, UNKNOWN = 40, 10, 20

sys.argv = [os.path.join(HERE, 'bm_hg.py')]
sys.modules.setdefault('pyperf', types.ModuleType('pyperf'))
import bm_hg  # noqa: E402
from mercurial import util  # noqa: E402

DATA = bm_hg.DATA


def hg(*args):
    with open(os.devnull, 'wb') as out:
        bm_hg.hg(list(args), out)


def settle(wc):
    """give every working file FILE_TIME and record it in the dirstate"""
    for top, dirs, files in os.walk(wc):
        dirs[:] = [d for d in dirs if d != '.hg']
        for f in files:
            os.utime(os.path.join(top, f), (FILE_TIME, FILE_TIME))
    hg('-R', wc, 'debugrebuilddirstate')
    hg('-R', wc, 'status')


def dirty(wc):
    files = sorted(os.path.relpath(os.path.join(top, f), wc)
                   for top, dirs, fs in os.walk(wc) if '.hg' not in top.split(os.sep)
                   for f in fs)
    step = len(files) // (MODIFIED + REMOVED)
    chosen = files[::step][:MODIFIED + REMOVED]
    for f in chosen[:MODIFIED]:
        with open(os.path.join(wc, f), 'ab') as fh:
            fh.write(b'# changed\n')
    for f in chosen[MODIFIED:]:
        os.unlink(os.path.join(wc, f))
    for i in range(UNKNOWN):
        with open(os.path.join(wc, os.path.dirname(chosen[i]), 'new-%d.txt' % i), 'w') as fh:
            fh.write('new file %d\n' % i)


def state():
    """a hash of every file in both repositories, caches included"""
    h = hashlib.sha256()
    for wc in ('repo', 'dirty'):
        for top, dirs, files in sorted(os.walk(os.path.join(DATA, wc))):
            dirs.sort()
            for f in sorted(files):
                p = os.path.join(top, f)
                st = os.lstat(p)
                h.update(('%s %d %d\n' % (p, st.st_size, st.st_mtime_ns)).encode())
                with open(p, 'rb') as fh:
                    h.update(fh.read())
    return h.hexdigest()


def make():
    made = os.path.join(DATA, 'made')
    if os.path.exists(made) and open(made).read().split() == [REVISION, util.version().decode()]:
        return
    print('making %s from %s at %s' % (DATA, URL, REVISION[:12]), file=sys.stderr, flush=True)
    shutil.rmtree(DATA, ignore_errors=True)
    os.makedirs(DATA)
    repo, other = os.path.join(DATA, 'repo'), os.path.join(DATA, 'dirty')
    hg('clone', '--pull', '-U', '-r', REVISION, '--config', 'ui.clonebundles=false',
       '--config', 'storage.revlog.reuse-external-delta=no',
       '--config', 'format.revlog-compression=zlib', URL, repo)
    hg('-R', repo, 'update', '-r', REVISION)
    hg('clone', '-U', repo, other)
    hg('-R', other, 'update', '-r', REVISION)
    settle(repo)
    settle(other)
    dirty(other)
    hg('-R', repo, 'debugupdatecaches')
    for name, (wc, args) in sorted(bm_hg.COMMANDS.items()):
        os.chdir(os.path.join(DATA, wc))
        hg(*args)
    before = state()
    for name, (wc, args) in sorted(bm_hg.COMMANDS.items()):
        os.chdir(os.path.join(DATA, wc))
        hg(*args)
    if state() != before:
        sys.exit('hg_repo: a command changed the repositories')
    with open(made, 'w') as fh:
        fh.write('%s %s\n' % (REVISION, util.version().decode()))


if __name__ == '__main__':
    make()
