#!/bin/bash
# Install LeJIT into a venv and run the timing suites, printing the tables
# and keeping a copy in build/bench/<date>-<python>.txt. Run from anywhere:
#
#   tools/benchmarks.sh                # every suite
#   tools/benchmarks.sh pyperf ext     # some: bench, pyperf, ext, showcase
#   tools/benchmarks.sh -k richards    # only names containing 'richards'
#   tools/benchmarks.sh --python 3.7   # pyenv's 3.7, or a path
#   tools/benchmarks.sh --lejit my-branch          # a GitHub ref
#   tools/benchmarks.sh --lejit ~/work/lejit-worktrees/x   # a checkout
#   tools/benchmarks.sh --pypy         # PyPy's columns too: pyenv's newest pypy3.*
#   tools/benchmarks.sh --pypy ~/pypy/bin/pypy3            # or that PyPy
#
# Suites: bench     tools/bench.py           small kernels, LeJIT against CPython
#         pyperf    tools/pyperf37.py        pyperformance, LeJIT against CPython
#         ext       tools/pyperfext.py time  the rest of pyperformance, timed the same way
#         showcase  tools/showcases.py       showcase/, LeJIT against CPython
#
# --python defaults to 3.10 and --lejit to $LEJIT, else main
# (tools/lejitenv.py). --pypy adds PyPy's time and speed-up over CPython to
# every table, and its geometric mean over the benchmarks it ran: PyPy runs
# the same plain code CPython runs, timed the same way (ext with PyPy's own
# packages under build/pydeps/). A benchmark PyPy can't run says why in its
# row. Take a heavy-job slot first.
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)

suites=()
filter=()
python=3.10
lejit=${LEJIT:-main}
pypy=
while [ $# -gt 0 ]; do
    case "$1" in
        bench|pyperf|ext|showcase) suites+=("$1") ;;
        -k) filter=(-k "$2"); shift ;;
        --python) python=$2; shift ;;
        --lejit) lejit=$2; shift ;;
        --pypy) if [ $# -gt 1 ] && [[ $2 != -* ]] && [[ ! $2 =~ ^(bench|pyperf|ext|showcase)$ ]]; then
                    pypy=$2; shift
                else
                    pypy=newest
                fi ;;
        -h|--help) sed -n '2,24p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "unknown argument: $1 (try --help)"; exit 2 ;;
    esac
    shift
done
[ ${#suites[@]} -eq 0 ] && suites=(bench pyperf ext showcase)

pypy_args=()
if [ "$pypy" = newest ]; then
    pypy=$(ls -d "$(pyenv root 2>/dev/null || echo ~/.pyenv)"/versions/pypy3.* 2>/dev/null | sort -V | tail -n 1)
    [ -n "$pypy" ] || { echo "--pypy: no pypy3.* installed in pyenv"; exit 2; }
    pypy=$pypy/bin/pypy3
fi
if [ -n "$pypy" ]; then
    pypy=$(command -v "$pypy") && [ -x "$pypy" ] || { echo "--pypy: no PyPy at $pypy"; exit 2; }
    pypy=$(realpath -s "$pypy")
    pypy_args=(--pypy "$pypy")
fi

py=$(python3 "$here/tools/lejitenv.py" install --python "$python" --lejit "$lejit")
mkdir -p "$here/build/bench"
out=$here/build/bench/$(date +%Y-%m-%d-%H%M)-$("$py" -c 'import platform; print(platform.python_version())').txt

{
    echo "LeJIT benchmarks: $(date '+%Y-%m-%d %H:%M'), LeJIT $lejit"
    echo "release build, $("$py" --version 2>&1), $(nproc) CPUs"
    [ -n "$pypy" ] && echo "PyPy: $pypy, $("$pypy" -c 'import platform, sys
print("PyPy %d.%d.%d (Python %s)" % (sys.pypy_version_info[:3] + (platform.python_version(),)))')"
    for s in "${suites[@]}"; do
        echo
        case $s in
            bench)   echo "== small kernels (tools/bench.py)"
                     "$py" "$here/tools/bench.py" "${filter[@]}" "${pypy_args[@]}" || echo "(failed)" ;;
            pyperf)  echo "== pyperformance (tools/pyperf37.py)"
                     "$py" "$here/tools/pyperf37.py" "${filter[@]}" "${pypy_args[@]}" || echo "(failed)" ;;
            ext)     echo "== pyperformance, the rest (tools/pyperfext.py time)"
                     "$py" "$here/tools/pyperfext.py" time "${filter[@]}" "${pypy_args[@]}" || echo "(failed)" ;;
            showcase) echo "== showcases (tools/showcases.py)"
                     "$py" "$here/tools/showcases.py" "${filter[@]}" "${pypy_args[@]}" || echo "(failed)" ;;
        esac
    done
} 2>&1 | tee "$out"
echo
echo "saved: $out"
