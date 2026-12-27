#!/bin/bash
# Install LeJIT into a venv and run the timing suites, printing the tables
# and keeping a copy in build/bench/<date>-<python>.txt. Run from anywhere:
#
#   tools/benchmarks.sh                # every suite
#   tools/benchmarks.sh pyperf ext     # some: bench, pyperf, ext, showcase, heldout, jetstream
#   tools/benchmarks.sh -k richards    # only names containing 'richards'
#   tools/benchmarks.sh --python 3.7   # pyenv's 3.7, or a path
#   tools/benchmarks.sh --lejit my-branch          # a GitHub ref
#   tools/benchmarks.sh --lejit ~/work/lejit-worktrees/x   # a checkout
#   tools/benchmarks.sh --pypy         # PyPy's columns too: pyenv's newest pypy3.*
#   tools/benchmarks.sh --pypy ~/pypy/bin/pypy3            # or that PyPy
#   tools/benchmarks.sh --cpython-jit  # CPython's JIT's columns too: the newest
#                                      # tools/build_cpython_jit.sh build
#   tools/benchmarks.sh --cpython-jit build/cpython/<commit>/jit/bin/python3.16
#
# Suites: bench     tools/bench.py           small kernels, LeJIT against CPython
#         pyperf    tools/pyperf37.py        pyperformance, LeJIT against CPython
#         ext       tools/pyperfext.py time  the rest of pyperformance, timed the same way
#         showcase  tools/showcases.py       showcase/, LeJIT against CPython
#         heldout   tools/pyperfext.py time --set heldout
#                                            programs LeJIT was never tuned on
#                                            (tools/heldout/), timed the same way
#         jetstream tools/pyperfext.py time --set jetstream
#                                            JetStream 3's workloads ported to Python
#                                            (tools/jetstream/), timed the same way
#
# A run of several suites ends with the geometric mean of the speed-ups over
# all their benchmarks, each counting once, so a suite weighs as many as it has.
#
# --python defaults to 3.10 and --lejit to $LEJIT, else main
# (tools/lejitenv.py). --pypy adds PyPy's time and speed-up over CPython to
# every table, and its geometric mean over the benchmarks it ran: PyPy runs
# the same plain code CPython runs, timed the same way (ext with PyPy's own
# packages under build/pydeps/). A benchmark PyPy can't run says why in its
# row. --cpython-jit adds two columns the same way, both of one CPython
# commit built as pyenv builds CPython (tools/build_cpython_jit.sh): plain,
# and with its JIT on (PYTHON_JIT=1), each with its time and speed-up over
# CPython of --python, and the JIT's over its plain build too; LeJIT stays on
# --python. Each column's header says which Python it ran on. Take a
# heavy-job slot first.
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)

suites=()
filter=()
python=3.10
lejit=${LEJIT:-main}
pypy=
cpython_jit=
while [ $# -gt 0 ]; do
    case "$1" in
        bench|pyperf|ext|showcase|heldout|jetstream) suites+=("$1") ;;
        -k) filter=(-k "$2"); shift ;;
        --python) python=$2; shift ;;
        --lejit) lejit=$2; shift ;;
        --pypy) if [ $# -gt 1 ] && [[ $2 != -* ]] && [[ ! $2 =~ ^(bench|pyperf|ext|showcase|heldout|jetstream)$ ]]; then
                    pypy=$2; shift
                else
                    pypy=newest
                fi ;;
        --cpython-jit) if [ $# -gt 1 ] && [[ $2 != -* ]] && [[ ! $2 =~ ^(bench|pyperf|ext|showcase|heldout|jetstream)$ ]]; then
                    cpython_jit=$2; shift
                else
                    cpython_jit=newest
                fi ;;
        -h|--help) sed -n '2,41p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "unknown argument: $1 (try --help)"; exit 2 ;;
    esac
    shift
done
[ ${#suites[@]} -eq 0 ] && suites=(bench pyperf ext showcase heldout jetstream)

extra_args=()
if [ "$pypy" = newest ]; then
    pypy=$(ls -d "$(pyenv root 2>/dev/null || echo ~/.pyenv)"/versions/pypy3.* 2>/dev/null | sort -V | tail -n 1)
    [ -n "$pypy" ] || { echo "--pypy: no pypy3.* installed in pyenv"; exit 2; }
    pypy=$pypy/bin/pypy3
fi
if [ -n "$pypy" ]; then
    pypy=$(command -v "$pypy") && [ -x "$pypy" ] || { echo "--pypy: no PyPy at $pypy"; exit 2; }
    pypy=$(realpath -s "$pypy")
    extra_args=(--pypy "$pypy")
fi

if [ "$cpython_jit" = newest ]; then
    cpython_jit=$(ls -td "$here"/build/cpython/*/jit/bin 2>/dev/null | head -n 1)
    [ -n "$cpython_jit" ] || { echo "--cpython-jit: no build; make one with tools/build_cpython_jit.sh"; exit 2; }
    cpython_jit=$(ls "$cpython_jit"/python3.* | grep -E 'python3\.[0-9]+$' | head -n 1)
fi
if [ -n "$cpython_jit" ]; then
    [ -x "$cpython_jit" ] || { echo "--cpython-jit: no Python at $cpython_jit"; exit 2; }
    cpython_jit=$(realpath -s "$cpython_jit")
    extra_args+=(--cpython-jit "$cpython_jit")
fi

py=$(python3 "$here/tools/lejitenv.py" install --python "$python" --lejit "$lejit")
mkdir -p "$here/build/bench"
out=$here/build/bench/$(date +%Y-%m-%d-%H%M)-$("$py" -c 'import platform; print(platform.python_version())').txt
ratios=$(mktemp)                       # every table's speed-ups (pyperf37.keep_ratio)
trap 'rm -f "$ratios"' EXIT
export LEJIT_BENCH_RATIOS=$ratios

{
    echo "LeJIT benchmarks: $(date '+%Y-%m-%d %H:%M'), LeJIT $lejit"
    echo "release build, $("$py" --version 2>&1), $(nproc) CPUs"
    [ -n "$pypy" ] && echo "PyPy: $pypy, $("$pypy" -c 'import platform, sys
print("PyPy %d.%d.%d (Python %s)" % (sys.pypy_version_info[:3] + (platform.python_version(),)))')"
    if [ -n "$cpython_jit" ]; then
        echo "CPython's JIT: $cpython_jit, $("$cpython_jit" --version 2>&1)"
        info=$(dirname "$(dirname "$cpython_jit")")/BUILD-INFO
        [ -f "$info" ] && sed 's/^/    /' "$info"
    fi
    for s in "${suites[@]}"; do
        echo
        case $s in
            bench)   echo "== small kernels (tools/bench.py)"
                     "$py" "$here/tools/bench.py" "${filter[@]}" "${extra_args[@]}" || echo "(failed)" ;;
            pyperf)  echo "== pyperformance (tools/pyperf37.py)"
                     "$py" "$here/tools/pyperf37.py" "${filter[@]}" "${extra_args[@]}" || echo "(failed)" ;;
            ext)     echo "== pyperformance, the rest (tools/pyperfext.py time)"
                     "$py" "$here/tools/pyperfext.py" time "${filter[@]}" "${extra_args[@]}" || echo "(failed)" ;;
            showcase) echo "== showcases (tools/showcases.py)"
                     "$py" "$here/tools/showcases.py" "${filter[@]}" "${extra_args[@]}" || echo "(failed)" ;;
            heldout) echo "== held out (tools/pyperfext.py time --set heldout)"
                     "$py" "$here/tools/pyperfext.py" time --set heldout "${filter[@]}" "${extra_args[@]}" || echo "(failed)" ;;
            jetstream) echo "== JetStream 3, ported to Python (tools/pyperfext.py time --set jetstream)"
                     "$py" "$here/tools/pyperfext.py" time --set jetstream "${filter[@]}" "${extra_args[@]}" || echo "(failed)" ;;
        esac
    done
    if [ ${#suites[@]} -gt 1 ]; then
        echo
        echo "== overall: every benchmark above"
        "$py" "$here/tools/pyperf37.py" --overall "$ratios"
    fi
} 2>&1 | tee "$out"
echo
echo "saved: $out"
