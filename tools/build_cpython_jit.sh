#!/bin/bash
# Build one CPython commit twice, as pyenv builds CPython (gcc, -O3,
# --enable-shared, no PGO or LTO): plain, and with its own JIT
# (--enable-experimental-jit, its stencils built by the official LLVM release
# Tools/jit asks for, downloaded once and its SHA-256 checked). For
# tools/benchmarks.sh --cpython-jit.
#
#   tools/build_cpython_jit.sh            # the CPython checkout's origin/main, fetched
#   tools/build_cpython_jit.sh COMMIT     # any commit of it
#
# The checkout is $CPYTHON_SRC, else ~/work/cpython-src; nothing in it is
# changed but its remote refs. The builds go to build/cpython/<commit>/plain
# and .../jit, each with BUILD-INFO (commit, configure arguments, LLVM, date);
# one already built is left alone. JOBS sets make's -j (default 6). Take a
# heavy-job slot first: the two builds take about 10 minutes.
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)
# the real directory: each build keeps its prefix in it, and build/ may be
# a link shared by worktrees
build=$(realpath -m "$here/build")
src=${CPYTHON_SRC:-$HOME/work/cpython-src}

llvm_release=21.1.8
llvm_sha256=b3b7f2801d15d50736acea3c73982994d025b01c2f035b91ae3b49d1b575732b
llvm_name=LLVM-$llvm_release-Linux-X64

if [ $# -eq 0 ]; then
    git -C "$src" fetch -q origin main
    set -- origin/main
fi
commit=$(git -C "$src" rev-parse --verify "$1^{commit}")
want=$(git -C "$src" show "$commit:Tools/jit/_llvm.py" | sed -n 's/^_LLVM_VERSION = "\(.*\)"$/\1/p')
if [ "$want" != "${llvm_release%%.*}" ]; then
    echo "$commit's JIT wants LLVM $want; this script fetches $llvm_release: update llvm_release and llvm_sha256"
    exit 2
fi

llvm=$build/llvm/$llvm_name
if [ ! -x "$llvm/bin/clang" ]; then
    mkdir -p "$build/llvm"
    tarball=$build/llvm/$llvm_name.tar.xz
    curl -fsSL --retry 3 -o "$tarball" \
        "https://github.com/llvm/llvm-project/releases/download/llvmorg-$llvm_release/$llvm_name.tar.xz"
    echo "$llvm_sha256  $tarball" | sha256sum -c -
    tar -xf "$tarball" -C "$build/llvm"
    rm -f "${tarball:?}"
fi

# configure would pick pyenv's python3.16 shim to regenerate files, which fails
regen=${PYTHON_FOR_REGEN:-$(ls -d "$(pyenv root 2>/dev/null || echo ~/.pyenv)"/versions/3.* \
    | grep -E '/3\.[0-9]+\.[0-9]+$' | sort -V | tail -n 1)/bin/python3}

top=$build/cpython/$commit
mkdir -p "$top"
for kind in plain jit; do
    prefix=$top/$kind
    if [ -f "$prefix/BUILD-INFO" ]; then
        echo "$prefix: already built"
        continue
    fi
    work=$top/src-$kind
    rm -rf "${work:?}" "${prefix:?}"
    mkdir -p "$work"
    git -C "$src" archive "$commit" | tar -x -C "$work"
    args=(--prefix="$prefix" --libdir="$prefix/lib" --enable-shared
          "LDFLAGS=-L$prefix/lib -Wl,-rpath,$prefix/lib"
          "LIBS=-L$prefix/lib -Wl,-rpath,$prefix/lib"
          "CPPFLAGS=-I$prefix/include")
    llvm_env=()
    if [ $kind = jit ]; then
        args+=(--enable-experimental-jit)
        llvm_env=(LLVM_TOOLS_INSTALL_DIR="$llvm")
    fi
    echo "building $kind CPython $commit into $prefix (logs in $work)"
    (cd "$work" && env "${llvm_env[@]}" ./configure "${args[@]}" PYTHON_FOR_REGEN="$regen" \
        >configure.log 2>&1 && make -j"${JOBS:-6}" >make.log 2>&1 && make install >install.log 2>&1) \
        || { echo "failed: see the logs in $work"; exit 1; }
    py=$(ls "$prefix"/bin/python3.* | grep -E 'python3\.[0-9]+$' | head -n 1)
    {
        echo "commit: $commit"
        echo "version: $("$py" -c 'import sys; print(sys.version.splitlines()[0])')"
        printf 'configure:'; printf " '%s'" "${args[@]}"; echo
        [ $kind = jit ] && echo "LLVM: $llvm_release ($llvm_name.tar.xz, sha256 $llvm_sha256)"
        echo "built: $(date -u +%FT%TZ) on $(uname -srm), $(gcc --version | head -n 1)"
    } >"$prefix/BUILD-INFO"
    rm -rf "${work:?}"
done

jit=$(ls "$top"/jit/bin/python3.* | grep -E 'python3\.[0-9]+$' | head -n 1)
plain=$(ls "$top"/plain/bin/python3.* | grep -E 'python3\.[0-9]+$' | head -n 1)
# setuptools gives the benchmarks that still import distutils (django,
# sympy) what LeJIT's environments give them (tools/lejitenv.py).
for py in "$plain" "$jit"; do
    "$py" -c 'import setuptools' 2>/dev/null ||
        "$py" -m pip install -q --disable-pip-version-check 'setuptools>=61' wheel
done
on=$(env -u PYTHON_JIT "$jit" -c 'import sys; print(sys._jit.is_enabled())')
echo "plain: $plain"
echo "JIT:   $jit (JIT on without PYTHON_JIT: $on)"
