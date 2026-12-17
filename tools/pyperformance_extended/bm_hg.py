"""
Mercurial commands run in-process against Mercurial's own repository (made
by hg_repo.py under build/hg/), with Mercurial's pure Python modules only:
none of its C or Rust extensions.
"""

import os
import sys

import pyperf

# hg_repo.py imports this to make the repository, with the C extensions
# where they're built
PURE = __name__ == '__main__'
os.environ.update(HGRCPATH='', HGPLAIN='1', HGENCODING='utf-8',
                  HGMODULEPOLICY='py' if PURE else 'allow')
if PURE:
    # imported directly, not through the module policy
    sys.modules['mercurial.zstd'] = None
    sys.modules['mercurial.thirdparty.sha1dc'] = None

from mercurial import dispatch, main_script, policy  # noqa: E402

DATA = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                    '..', '..', 'build', 'hg'))

# (working copy, arguments)
COMMANDS = {
    'log': ('repo', ['log', '-r', '7.1.2:7.2.3', '-T',
                     '{rev}:{node|short} {author|person} {date|isodate} {desc|firstline}\n']),
    'log_revset': ('repo', ['log', '-r', "only(7.2.3, 7.1.1) and file('mercurial/revlogutils/**')"
                            " and not merge()", '-T', '{rev} {files}\n']),
    'status': ('repo', ['status']),
    'status_dirty': ('dirty', ['status']),
    'diff': ('repo', ['diff', '-r', '7.2.2', '-r', '7.2.3~16']),
    'annotate': ('repo', ['annotate', '-r', '4.5', '-n', '-u', 'mercurial/mdiff.py']),
    'files': ('repo', ['files', '-r', '7.2.3']),
}


def hg(args, out):
    req = main_script.request([a.encode() for a in args], fout=out, ferr=out)
    status = dispatch.dispatch(req)
    if status:
        raise RuntimeError('hg %s: exit status %s' % (' '.join(args), status))


def bench_hg(loops, args, out):
    t = pyperf.perf_counter()
    for _ in range(loops):
        hg(args, out)
    return pyperf.perf_counter() - t


if __name__ == "__main__":
    runner = pyperf.Runner()
    runner.argparser.add_argument('command', choices=sorted(COMMANDS))
    runner.argparser.add_argument('--output', help='write the output here, not to /dev/null')
    options = runner.parse_args()
    assert policy.policy == b'py', policy.policy
    name = 'hg_' + options.command
    runner.metadata['description'] = 'Mercurial: hg ' + options.command
    wc, args = COMMANDS[options.command]
    os.chdir(os.path.join(DATA, wc))
    out = open(options.output or os.devnull, 'wb')
    runner.bench_time_func(name, bench_hg, args, out)
