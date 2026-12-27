"""JetStream 3's workloads (github.com/WebKit/JetStream at 3ed0ccc) ported to Python: the
ones whose work makes sense in Python. Each port does the same work on the same data as one
JetStream iteration, or a stated multiple or fraction of it, and checks its results against
those of the JavaScript, run under node. Their licences are in licenses/.

The format is tools/pyperformance_extended/benchmarks.py's, run by tools/pyperfext.py with
--set jetstream.

Left out:
- already in the other sets: richards, delta-blue, raytrace (and its class-field forms),
  n-body-SP, regex-dna-SP, regexp-octane, base64-SP, crypto-aes-SP, stanford-crypto-aes,
  json-parse/stringify-inspector, ai-astar (heldout's astar);
- WebAssembly: every -wasm workload, richards-wasm, the Dart, Kotlin, J2CL and .NET ones;
- JavaScript tooling and libraries: the Web Tooling Benchmark (-wtb), Babylon, typescript-*,
  code loading (*-code-load, octane-code-load), babylonjs, threejs, prismjs, mobx, proxy-*,
  jsdom-d3, web-ssr, validatorjs, js-tokens, intl, WSL;
- the rest: Box2D, gbemu, mandreel, pdfjs and earley-boyer (Octane: large programs compiled or
  translated to JS), crypto (Octane's RSA on JS arrays of digits, where Python has big ints),
  bigint-noble-bls12-381, 3d-raytrace-SP, date-format-*-SP and string-unpack-code-SP (JS Date
  and eval), doxbee-promise (doxbee_async is its Python form), bomb-workers (Web Workers).
"""

# (name, script, options, needs)
BENCHMARKS = [(name, name, [], []) for name in [
    # Octane, Kraken, SunSpider and WebKit
    'splay', 'navier_stokes', 'gaussian_blur', 'cube_3d', 'hash_map', 'cdjs',
    # ARES-6, and the performance dashboard's segmentation
    'air', 'basic', 'ml', 'segmentation',
    # BigInt and cryptography
    'noble_ed25519', 'noble_secp256k1', 'paillier', 'bigdenary', 'sjcl_sha256', 'sjcl_pbkdf2',
    'sunspider_md5', 'sunspider_sha1',
    # RexBench, generators, async and strings
    'unipoker', 'flight_planner', 'offline_assembler', 'lazy_collections', 'sync_fs',
    'async_fs', 'doxbee_async', 'tagcloud',
]]

REQUIREMENTS = {}
