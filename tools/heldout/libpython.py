"""Copy pyenv's libpython3.10.so.1.0 (CPython 3.10.16, as tools/setup.sh installs it: built
with -g, so it has DWARF 5 debug info and a .symtab) to build/heldout/, for the byterunner and
pyelftools benchmarks. A copy already there is kept, so their data doesn't change when pyenv's
Python is rebuilt; delete it to take a new one. Its SHA-256 is written next to it."""

import hashlib
import os
import shutil
import sys

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..'))
NAME = 'libpython3.10.so.1.0'
DEST = os.path.join(ROOT, 'build', 'heldout', NAME)


def main():
    if os.path.exists(DEST):
        return
    pyenv = os.environ.get('PYENV_ROOT') or os.path.expanduser('~/.pyenv')
    src = os.path.join(pyenv, 'versions', '3.10.16', 'lib', NAME)
    if not os.path.exists(src):
        sys.exit('no %s: install CPython 3.10.16 with pyenv (tools/setup.sh)' % src)
    with open(src, 'rb') as f:
        data = f.read()
    if b'.debug_info' not in data:
        sys.exit('%s has no DWARF (.debug_info)' % src)
    os.makedirs(os.path.dirname(DEST), exist_ok=True)
    shutil.copyfile(src, DEST + '.tmp')
    os.replace(DEST + '.tmp', DEST)
    with open(DEST + '.sha256', 'w') as f:
        f.write('%s  %s\n' % (hashlib.sha256(data).hexdigest(), NAME))


if __name__ == '__main__':
    main()
