# Showcases

Each program here is written to show off one LeJIT feature, when it lands: a loop the feature should make fast. Run each against plain CPython; when the gain is well short of what the feature should give, find out why and fix it.

Run one: `prlimit --as=4000000000 <python> showcase/<name>.py` with LeJIT on, then with it off (`-S` in a venv where LeJIT starts from a .pth file). Each prints a check value, which must match, then its time.

| program | shows | expected | measured (3.15, main) |
|---|---|---|---|
| `particles.py` | Vec temporaries virtual; compact Vecs with raw float slots (#627); a generator compiled into its loop (#622, #626) | near native in the pair loop | 1.46× at 0f7498e2; 9× plain with #631 (2.6 s against 10.8 s on main, plain 24.2 s, `run(500, 600)`, busy machine; pair loop 1,638 → 473 instructions an iteration). Left: `ps` and the Particles are real, so pos/vel are boxed (compact lists); stores of `.vel` make Vecs real. |
