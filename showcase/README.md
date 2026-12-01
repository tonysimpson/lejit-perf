# Showcases

Each program here is written to show off one LeJIT feature, when it lands: a loop the feature should make fast. Run each against plain CPython; when the gain is well short of what the feature should give, find out why and fix it.

Run one: `prlimit --as=4000000000 <python> showcase/<name>.py` with LeJIT on, then with it off (`-S` in a venv where LeJIT starts from a .pth file). Each prints a check value, which must match, then its time.

| program | shows | expected | measured (3.15, main) |
|---|---|---|---|
| `particles.py` | Vec temporaries virtual; compact Vecs with raw float slots (#627); a generator compiled into its loop (#622, #626) | near native in the pair loop | 8.4× instructions with #641 (12.0 G against 100.9 G, run(500, 200)); before it 2.45×. Left: ps and the Particles are real, so pos/vel are boxed; stores of .vel make Vecs real. |
| `orders.py` | a generator making a small `Order` per row and yielding `Line`s, calls in its body (#622, #631); `Line`s kept in a list (#629); raw int and float slots (#627) | near native in the generator loop | 10.4× instructions with #641 (3.71 G against plain 38.6 G, run(20000, 200)); main before it 1.44×. Inlining no longer stops at a merge point's cap, so Order.__init__, Line.__init__, total() and discount() are inlined and the instances stay virtual. |
| `tree_stats.py` | a binary tree of compact nodes built by an insert loop, walked by recursive functions returning tuples | compact walk at native call cost | 7.1× instructions with #641 (7.58 G against 54.1 G); before it 5.40×. Left: a compiled recursive call costs about 120 instructions (2/3 of the walk); insert compiles one block per node layout (the None/object combinations of left and right); nodes die by Boehm collections. |
| `mesh.py` | `Edge`s of shared `Point`s in lists, a generator of long edges (#622), points counted once by `id()` in a set (#621, #625) | the survey loop compiled with nothing real | 3.1× instructions with #641 (8.04 G against 25.1 G); before it 2.92×. Causes as before: the id() set is CPython's; for p in (e.a, e.b) makes the tuple real; make_mesh's lists hold real objects; about 130 instructions a step for the compiled-in generator. |
