"""The extended set: the rest of pyperformance 1.14.0's benchmarks that run
in-process, each as pyperformance runs it (its name, script and options).

needs: what a Python must have for the benchmark, checked before it runs
(tools/pyperfext.py:missing): a module, or module.attribute, or either
after cpython: for a need of CPython only. A script that
doesn't compile on a version is skipped there too.

The decimal benchmarks need _decimal, CPython's C decimal (libmpdec), so a
CPython built without it isn't timed on the pure-Python one. PyPy has no
_decimal: it runs decimal_pi and telco on its own decimal, _pydecimal, which
it compiles; decimal_factorial's exact 100000! is for the C library only.

REQUIREMENTS: pyperformance's pins for a script's third-party packages,
installed per CPython version into build/pydeps/ (tools/pyperfext.py); an
item starting with -- is an option to pip.

PREPARE: a script here that makes a benchmark script's data under build/,
run before it is counted (tools/pyperfext.py:prepare).

The scripts and their data are pyperformance's (MIT, COPYING), with only
the paths to their data changed, except bm_hg.py and hg_repo.py, which are
lejit-perf's: Mercurial 7.2.4's pure Python modules (no C or Rust
extensions) on Mercurial's own repository.
"""

# (name, script, options, needs)
BENCHMARKS = [
    ('argparse_many_optionals', 'argparse', ['many_optionals'], []),
    ('argparse_subparsers', 'argparse', ['subparsers'], []),
    ('async_generators', 'async_generators', [], []),
    ('async_tree', 'async_tree', ['none'], []),
    ('async_tree_cpu_io_mixed', 'async_tree', ['cpu_io_mixed'], []),
    ('async_tree_io', 'async_tree', ['io'], []),
    ('async_tree_memoization', 'async_tree', ['memoization'], []),
    ('async_tree_eager', 'async_tree', ['eager'], ['asyncio.eager_task_factory']),
    ('async_tree_eager_cpu_io_mixed', 'async_tree', ['eager_cpu_io_mixed'],
     ['asyncio.eager_task_factory']),
    ('async_tree_eager_io', 'async_tree', ['eager_io'], ['asyncio.eager_task_factory']),
    ('async_tree_eager_memoization', 'async_tree', ['eager_memoization'],
     ['asyncio.eager_task_factory']),
    ('async_tree_tg', 'async_tree', ['none', '--task-groups'], ['asyncio.TaskGroup']),
    ('async_tree_cpu_io_mixed_tg', 'async_tree', ['cpu_io_mixed', '--task-groups'],
     ['asyncio.TaskGroup']),
    ('async_tree_io_tg', 'async_tree', ['io', '--task-groups'], ['asyncio.TaskGroup']),
    ('async_tree_memoization_tg', 'async_tree', ['memoization', '--task-groups'],
     ['asyncio.TaskGroup']),
    ('async_tree_eager_tg', 'async_tree', ['eager', '--task-groups'],
     ['asyncio.TaskGroup', 'asyncio.eager_task_factory']),
    ('async_tree_eager_cpu_io_mixed_tg', 'async_tree', ['eager_cpu_io_mixed', '--task-groups'],
     ['asyncio.TaskGroup', 'asyncio.eager_task_factory']),
    ('async_tree_eager_io_tg', 'async_tree', ['eager_io', '--task-groups'],
     ['asyncio.TaskGroup', 'asyncio.eager_task_factory']),
    ('async_tree_eager_memoization_tg', 'async_tree', ['eager_memoization', '--task-groups'],
     ['asyncio.TaskGroup', 'asyncio.eager_task_factory']),
    ('asyncio_tcp', 'asyncio_tcp', [], []),
    ('asyncio_tcp_ssl', 'asyncio_tcp', ['--ssl'], ['ssl']),
    ('asyncio_websockets', 'asyncio_websockets', [], ['websockets']),
    ('barnes_hut', 'barnes_hut', [], []),
    ('base64', 'base64', [], ['random.randbytes']),
    ('bpe_tokeniser', 'bpe_tokeniser', [], []),
    ('chameleon', 'chameleon', [], ['chameleon']),
    ('crypto_pyaes', 'crypto_pyaes', [], ['pyaes']),
    ('decimal_factorial', 'decimal_factorial', [], ['_decimal']),
    ('decimal_pi', 'decimal_pi', [], ['cpython:_decimal']),
    ('django_template', 'django_template', [], ['django']),
    ('docutils', 'docutils', [], ['docutils']),
    ('dulwich_log', 'dulwich_log', [], ['dulwich']),
    ('genshi', 'genshi', [], ['genshi']),
    ('hg_log', 'hg', ['log'], ['mercurial']),
    ('hg_log_revset', 'hg', ['log_revset'], ['mercurial']),
    ('hg_status', 'hg', ['status'], ['mercurial']),
    ('hg_status_dirty', 'hg', ['status_dirty'], ['mercurial']),
    ('hg_diff', 'hg', ['diff'], ['mercurial']),
    ('hg_annotate', 'hg', ['annotate'], ['mercurial']),
    ('hg_files', 'hg', ['files'], ['mercurial']),
    ('html5lib', 'html5lib', [], ['html5lib']),
    ('json_dumps', 'json_dumps', [], []),
    ('json_loads', 'json_loads', [], []),
    ('logging', 'logging', [], []),
    ('mako', 'mako', [], ['mako']),
    ('networkx_shortest_path', 'networkx', ['shortest_path'], ['networkx']),
    ('networkx_connected_components', 'networkx', ['connected_components'], ['networkx']),
    ('networkx_k_core', 'networkx', ['k_core'], ['networkx']),
    ('pathlib', 'pathlib', [], []),
    ('pickle', 'pickle', ['pickle'], []),
    ('pickle_dict', 'pickle', ['pickle_dict'], []),
    ('pickle_list', 'pickle', ['pickle_list'], []),
    ('pickle_pure_python', 'pickle', ['--pure-python', 'pickle'], []),
    ('unpickle', 'pickle', ['unpickle'], []),
    ('unpickle_list', 'pickle', ['unpickle_list'], []),
    ('unpickle_pure_python', 'pickle', ['--pure-python', 'unpickle'], []),
    ('pidigits', 'pidigits', [], []),
    ('pprint', 'pprint', [], []),
    ('regex_compile', 'regex_compile', [], []),
    ('regex_dna', 'regex_dna', [], []),
    ('regex_effbot', 'regex_effbot', [], []),
    ('regex_v8', 'regex_v8', [], []),
    ('sphinx', 'sphinx', [], ['sphinx']),
    ('sqlalchemy_declarative', 'sqlalchemy_declarative', [], ['sqlalchemy']),
    ('sqlalchemy_imperative', 'sqlalchemy_imperative', [], ['sqlalchemy']),
    ('sqlglot_v2', 'sqlglot_v2', ['normalize'], ['sqlglot']),
    ('sqlglot_v2_parse', 'sqlglot_v2', ['parse'], ['sqlglot']),
    ('sqlglot_v2_transpile', 'sqlglot_v2', ['transpile'], ['sqlglot']),
    ('sqlglot_v2_optimize', 'sqlglot_v2', ['optimize'], ['sqlglot']),
    ('sqlite_synth', 'sqlite_synth', [], ['sqlite3']),
    ('sympy', 'sympy', [], ['sympy']),
    ('telco', 'telco', [], ['cpython:_decimal']),
    ('tomli_loads', 'tomli_loads', [], ['tomli']),
    ('tornado_http', 'tornado_http', [], ['tornado']),
    ('typing_runtime_protocols', 'typing_runtime_protocols', [], ['typing.Protocol']),
    ('xdsl', 'xdsl', [], ['xdsl']),
    ('xml_etree', 'xml_etree', [], []),
    ('yaml', 'yaml', [], ['yaml']),
]

REQUIREMENTS = {
    'asyncio_websockets': ['websockets==11.0.3'],
    'chameleon': ['chameleon==4.6.0'],
    'crypto_pyaes': ['pyaes==1.6.1'],
    'django_template': ['asgiref==3.3.4', 'django==3.2.4', 'pytz==2021.1', 'sqlparse==0.4.1',
                        'legacy-cgi==2.6'],
    'docutils': ['docutils==0.18.1'],
    'dulwich_log': ['certifi==2021.5.30', 'dulwich==0.20.23', 'urllib3==1.26.5'],
    'genshi': ['genshi==0.7.7', 'six==1.16.0'],
    'hg': ['--no-binary=mercurial', '--config-settings=--global-option=--pure',
           'mercurial==7.2.5'],
    'html5lib': ['html5lib==1.1', 'six==1.16.0', 'webencodings==0.5.1'],
    'mako': ['mako==1.1.4', 'markupsafe==2.0.1'],
    'networkx': ['networkx==3.4.2'],
    'sphinx': ['sphinx==7.3.7', 'python-docs-theme==2024.6'],
    'sqlalchemy_declarative': ['greenlet==3.2.4', 'sqlalchemy==1.4.19'],
    'sqlalchemy_imperative': ['greenlet==3.2.4', 'sqlalchemy==1.4.19'],
    'sqlglot_v2': ['sqlglot==4.6.0'],
    'sympy': ['mpmath==1.2.1', 'sympy==1.8'],
    'tomli_loads': ['tomli==2.0.1'],
    'tornado_http': ['tornado==6.5.2'],
    'xdsl': ['xdsl==0.54.3'],
    'yaml': ['pyyaml==6.0.1'],
}

PREPARE = {
    'hg': 'hg_repo.py',
}
