# Showcases

Each program here is written to show off one LeJIT feature, when it lands: a loop the feature should make fast. Run each against plain CPython; when the gain is well short of what the feature should give, find out why and fix it.

Run one: `prlimit --as=4000000000 <python> showcase/<name>.py` with LeJIT on, then with it off (`-S` in a venv where LeJIT starts from a .pth file). Each prints a check value, which must match, then its time.

| program | shows | expected | measured (3.15, main) |
|---|---|---|---|
| `particles.py` | Vec temporaries virtual; compact Vecs with raw float slots (#627); a generator compiled into its loop (#622, #626) | near native in the pair loop | 1.46× at 0f7498e2 (`run(500, 600)`). Causes: `__sub__` in the compiled-in generator isn't inlined (65% of the time; trying it gave 5.4×); `ps` and the Particles are real, so pos/vel are boxed (compact lists); stores of `.vel` make Vecs real. |
