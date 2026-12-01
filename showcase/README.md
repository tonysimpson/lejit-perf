# Showcases

Each program here is written to show off one LeJIT feature, when it lands: a loop the feature should make fast. Run each against plain CPython; when the gain is well short of what the feature should give, find out why and fix it.

Run one under `perf stat -e instructions:u -- setarch x86_64 -R` with `PYTHONHASHSEED=0` and `prlimit --as=4000000000`, with LeJIT on (`<python> -c "import lejit; lejit.start(); import runpy; runpy.run_path('showcase/<name>.py', run_name='__main__')"`: importing lejit alone starts nothing) and then plain (`<python> showcase/<name>.py`). Each prints a check value, which must match, then its time.

| program | shows | expected | measured (3.15, main) |
|---|---|---|---|
| `particles.py` | Vec temporaries virtual; compact Vecs with raw float slots (#627); a generator compiled into its loop (#622, #626) | near native in the pair loop | 11.8× instructions on main 36cbc072 (8.56 G against 100.9 G, 1 Dec 2026), as with #651. ps, the Particles and their Vecs stay compact through the step loop; left: the pair loop's `d`, made compact and freed every pair. |
| `orders.py` | a generator making a small `Order` per row and yielding `Line`s, calls in its body (#622, #631); `Line`s kept in a list (#629); raw int and float slots (#627) | near native in the generator loop | 11.2× instructions on main 36cbc072 (3.45 G against plain 38.6 G, run(20000, 200)); 10.4× with #641. Inlining no longer stops at a merge point's cap, so Order.__init__, Line.__init__, total() and discount() are inlined and the instances stay virtual. |
| `tree_stats.py` | a binary tree of compact nodes built by an insert loop, walked by recursive functions returning tuples | compact walk at native call cost | 7.1× instructions on main 36cbc072 (7.67 G against 54.1 G), as with #641. Left: a compiled recursive call costs about 120 instructions (2/3 of the walk); insert compiles one block per node layout (the None/object combinations of left and right); nodes die by Boehm collections. |
| `mesh.py` | `Edge`s of shared `Point`s in lists, a generator of long edges (#622), points counted once by `id()` in a set (#621, #625) | the survey loop compiled with nothing real | 2.2× on main 36cbc072 (11.61 G against 25.1 G), as with #651: `id()` of a compact Point with no address word makes it real; with #653 5.37 G (4.7×): compact sets keep the points compact. |
