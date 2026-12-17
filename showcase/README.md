# Showcases

Each program here is written to show off one LeJIT feature, when it lands: a loop the feature should make fast. Run each against plain CPython; when the gain is well short of what the feature should give, find out why and fix it.

Run one under `perf stat -e instructions:u -- setarch x86_64 -R` with `PYTHONHASHSEED=0` and `prlimit --as=4000000000`, with LeJIT on (`<python> -c "import lejit; lejit.start(); import runpy; runpy.run_path('showcase/<name>.py', run_name='__main__')"`: importing lejit alone starts nothing) and then plain (`<python> showcase/<name>.py`). Each prints a check value, which must match, then its time.

| program | shows | expected | measured (3.15, main) |
|---|---|---|---|
| `particles.py` | Vec temporaries virtual; compact Vecs with raw float slots (#627); a generator compiled into its loop (#622, #626) | near native in the pair loop | 11.8× instructions on main 36cbc072 (8.56 G against 100.9 G, 1 Dec 2026), as with #651. ps, the Particles and their Vecs stay compact through the step loop; left: the pair loop's `d`, made compact and freed every pair. |
| `orders.py` | a generator making a small `Order` per row and yielding `Line`s, calls in its body (#622, #631); `Line`s kept in a list (#629); raw int and float slots (#627) | near native in the generator loop | 11.2× instructions on main 36cbc072 (3.45 G against plain 38.6 G, run(20000, 200)); 10.4× with #641. Inlining no longer stops at a merge point's cap, so Order.__init__, Line.__init__, total() and discount() are inlined and the instances stay virtual. |
| `tree_stats.py` | a binary tree of compact nodes built by an insert loop, walked by recursive functions returning tuples | compact walk at native call cost | 9.1× instructions with #654 (5.95 G against 54.1 G); a constant tuple returned by the base case is now a pattern its caller knows. |
| `mesh.py` | `Edge`s of shared `Point`s in lists, a generator of long edges (#622), points counted once by `id()` in a set (#621, #625) | the survey loop compiled with nothing real | 2.2× on main 36cbc072 (11.61 G against 25.1 G), as with #651: `id()` of a compact Point with no address word makes it real; with #653 5.37 G (4.7×): compact sets keep the points compact. |

The programs below were written to find surprises: each estimate was written down before any LeJIT run and not revised. Measured is instructions:u, plain against LeJIT, on main e0e2cf56 (8 Dec 2026), release build.

| program | shows | estimate | measured (3.15, main e0e2cf56) |
|---|---|---|---|
| `events.py` | an iterator class's `__next__` making `Event`s, consumed by `filter`/`map`/`sum`, a generator expression into `max`, `__bool__` truth tests | 6× | 2.71× (14.14 G against 38.30 G) |
| `inventory.py` | `with` transactions whose `__exit__` undoes and suppresses a failed order, a dict of `Item`s by run-time str key, f-string and `__float__` reports joined | 3× | 2.60× (10.21 G against 26.52 G) |
| `maze.py` | breadth-first search: `Cell`s with their own `__hash__`/`__eq__` in visited and wall sets, neighbours from a generator method | 5× | 5.60× (5.91 G against 33.09 G) |
| `settings.py` | a class with `__getattr__` defaults and a checking `__setattr__`, `hasattr` misses, `del` of an attribute | 3× | 1.78× (18.55 G against 32.96 G) |
| `vectors.py` | `Vec3` with full dunders: arithmetic temporaries, `__bool__`, a set of positions by `__hash__`/`__eq__`, unpacking and `sum` through a generator `__iter__`, `__len__`, `__repr__` | 5× | 1.51× (23.13 G against 34.90 G) |
| `tally.py` | a generator of `Hit`s summarised into dicts with run-time str keys: counts, instances held by key, lists by key; `sorted`/`max` with keys | 2.5× | 1.97× (17.05 G against 33.65 G) |
| `tree_walk.py` | a tree walked by recursive `yield from` (as pyperformance `generators`), consumed by `sum`, `max`, `min`, `sorted`, `enumerate`, `zip` and `in` | 3× | 1.99× (20.29 G against 40.29 G) |
| `calc.py` | a lexer iterator class (`__next__`, `next(it, None)`) making `Token`s, fed to a state-machine instance | 4× | 2.79× (11.35 G against 31.70 G) |
