"""Turn Air's generated JS (payload-*.js, opcode.js) into compact JSON for bm_air.py.

    python3 -I air_convert.py JETSTREAM_AIR_DIR OUT_DIR

Each payload becomes OUT_DIR/<name>.json: {"function": ..., "ops": [...]}, one op per
statement of the JS, in order; bm_air.py replays the ops through the same Code/Inst/Arg API
calls the JS makes. opcode.js becomes OUT_DIR/opcodes.json: the opcodes in order, each one's
forEachArg signature(s), which have non-arg effects, and opcodeCode's numbers.
Any line the converter doesn't recognise is an error, so nothing is dropped silently.
"""
import json
import os
import re
import sys

NUM = r'(-?\d+)'
ID = r'([A-Za-z_][A-Za-z0-9_]*)'
REG = r'Reg\.([a-z0-9]+)'

# (pattern, op builder); vars: bbN/slotN are indices, tmp names are dropped (only created)
PAYLOAD_LINES = [
    (r'let bb(\d+) = code\.addBlock\(\);', lambda m: ['block', int(m[1])]),
    (r'let slot(\d+) = code\.addStackSlot\(' + NUM + r', (Locked|Spill)\);',
     lambda m: ['slot', int(m[1]), int(m[2]), m[3]]),
    (r'slot(\d+)\.setOffsetFromFP\(' + NUM + r'\);', lambda m: ['offset', int(m[1]), int(m[2])]),
    (r'let f?tmp\d+ = code\.newTmp\((GP|FP)\);', lambda m: ['tmp', m[1]]),
    (r'bb(\d+)\.successors\.push\(new FrequentedBlock\(bb(\d+), (Normal|Rare)\)\);',
     lambda m: ['succ', int(m[1]), int(m[2]), m[3]]),
    (r'bb(\d+)\.predecessors\.push\(bb(\d+)\);', lambda m: ['pred', int(m[1]), int(m[2])]),
    (r'inst = new Inst\(' + ID + r'\);', lambda m: ['inst', m[1]]),
    (r'bb(\d+)\.append\(inst\);', lambda m: ['append', int(m[1])]),
    (r'arg = Arg\.createTmp\(' + REG + r'\);', lambda m: ['Tmp', m[1]]),
    (r'arg = Arg\.createImm\(' + NUM + r'\);', lambda m: ['Imm', int(m[1])]),
    (r'arg = Arg\.createBigImm\(' + NUM + ', ' + NUM + r'\);',
     lambda m: ['BigImm', int(m[1]), int(m[2])]),
    (r'arg = Arg\.createAddr\(' + REG + ', ' + NUM + r'\);',
     lambda m: ['Addr', m[1], int(m[2])]),
    (r'arg = Arg\.createIndex\(' + REG + ', ' + REG + ', ' + NUM + ', ' + NUM + r'\);',
     lambda m: ['Index', m[1], m[2], int(m[3]), int(m[4])]),
    (r'arg = Arg\.createStack\(slot(\d+), ' + NUM + r'\);',
     lambda m: ['Stack', int(m[1]), int(m[2])]),
    (r'arg = Arg\.createCallArg\(' + NUM + r'\);', lambda m: ['CallArg', int(m[1])]),
    (r'arg = Arg\.create(RelCond|ResCond|DoubleCond)\(' + ID + r'\);',
     lambda m: [m[1], m[2]]),
    (r'arg = Arg\.createSpecial\(\);', lambda m: ['Special']),
    (r'inst\.args\.push\(arg\);', lambda m: ['push']),
    (r'inst\.patchHasNonArgEffects = true;', lambda m: ['patchEffects']),
    (r'inst\.extraEarlyClobberedRegs = new Set\(\);', lambda m: ['earlySet']),
    (r'inst\.extraClobberedRegs = new Set\(\);', lambda m: ['lateSet']),
    (r'inst\.extraEarlyClobberedRegs\.add\(' + REG + r'\);', lambda m: ['early', m[1]]),
    (r'inst\.extraClobberedRegs\.add\(' + REG + r'\);', lambda m: ['late', m[1]]),
    (r'inst\.patchArgData = \[\];', lambda m: ['patchData']),
    (r'inst\.patchArgData\.push\(\{role: Arg\.' + ID + r', type: (GP|FP), width: ' + NUM + r'\}\);',
     lambda m: ['patchArg', m[1], m[2], int(m[3])]),
]
PAYLOAD_SKIP = [r'"use strict";', r'//.*', r'\{', r'\}', r'let code = new Code\(\);', r'let inst;',
                r'let arg;', r'return code;']


def convert_payload(path):
    ops = []
    function = None
    pats = [(re.compile(p + '$'), f) for p, f in PAYLOAD_LINES]
    skips = [re.compile(p + '$') for p in PAYLOAD_SKIP]
    blocks = slots = 0
    with open(path) as f:
        for lineno, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            m = re.match(r'function (\w+)\(\)$', line)
            if m:
                assert function is None
                function = m[1]
                continue
            for pat, build in pats:
                m = pat.match(line)
                if m:
                    op = build(m)
                    # blocks and slots are made in index order, so ops can refer to them by index
                    if op[0] == 'block':
                        assert op[1] == blocks, line
                        blocks += 1
                        op = op[:1]
                    elif op[0] == 'slot':
                        assert op[1] == slots, line
                        slots += 1
                        op = ['slot'] + op[2:]
                    ops.append(op)
                    break
            else:
                if not any(s.match(line) for s in skips):
                    raise SystemExit('%s:%d: unrecognised: %s' % (path, lineno, line))
    return {'function': function, 'ops': ops}


def convert_opcodes(path):
    with open(path) as f:
        lines = [l.rstrip('\n') for l in f]
    opcodes = [m[1] for m in (re.match(r'const (\w+) = Symbol\("\1"\);$', l) for l in lines) if m]

    def body(name):
        start = lines.index('function %s(inst, func)' % name if name == 'Inst_forEachArg'
                            else 'function %s(%s)' % (name, 'inst' if name != 'opcodeCode' else 'opcode'))
        end = lines.index('}', start)
        return lines[start:end]

    # forEachArg: opcode -> {"custom": name} or {"forms": {nargs or "any": [[role, type, width]]}}
    forEachArg = {}
    current = form = None
    for l in body('Inst_forEachArg'):
        m = re.match(r'    case (\w+):$', l)
        if m:
            current = forEachArg.setdefault(m[1], {'forms': {}})
            form = 'any'
            continue
        m = re.match(r'        case (\d+):$', l)
        if m:
            form = m[1]
            continue
        m = re.match(r'\s+inst\.visitArg\((\d+), func, Arg\.(\w+), (GP|FP), (\d+|Ptr)\);$', l)
        if m:
            sig = current['forms'].setdefault(form, [])
            assert int(m[1]) == len(sig), l
            sig.append([m[2], m[3], m[4] if m[4] == 'Ptr' else int(m[4])])
            continue
        m = re.match(r'        (\w+)Custom\.forEachArg\(inst, func\);$', l)
        if m:
            current['custom'] = m[1]
            del current['forms']
            continue
        if re.match(r'\s*(break;|default:|throw new Error\("Bad overload"\);|throw "Bad opcode";|'
                    r'switch \(inst\.(args\.length|opcode)\) \{|\}|let replacement;|\{|'
                    r'function Inst_forEachArg\(inst, func\))$', l):
            continue
        raise SystemExit('opcode.js forEachArg: unrecognised: ' + l)
    # a case with no visitArg (Nop, Jump, Oops) takes any number of args and visits none
    for v in forEachArg.values():
        if 'forms' in v and not v['forms']:
            v['forms'] = {'any': []}

    nonArgEffects, customEffects, pending = [], {}, []
    for l in body('Inst_hasNonArgEffects'):
        m = re.match(r'    case (\w+):$', l)
        if m:
            pending.append(m[1])
            continue
        if l == '        return true;':
            nonArgEffects += pending
            pending = []
            continue
        m = re.match(r'        return (\w+)Custom\.hasNonArgNonControlEffects\(inst\);$', l)
        if m:
            assert pending == [m[1]], l
            customEffects[m[1]] = m[1]
            pending = []
            continue
        if re.match(r'\s*(default:|return false;|switch \(inst\.opcode\) \{|\}|\{|function .*)$', l):
            continue
        raise SystemExit('opcode.js hasNonArgEffects: unrecognised: ' + l)

    codes, op = {}, None
    for l in body('opcodeCode'):
        m = re.match(r'    case (\w+):$', l)
        if m:
            op = m[1]
            continue
        m = re.match(r'        return (\d+)$', l)
        if m:
            codes[op] = int(m[1])
            continue
        if re.match(r'\s*(default:|throw new Error\("bad opcode"\);|switch \(opcode\) \{|\}|\{|function .*)$', l):
            continue
        raise SystemExit('opcode.js opcodeCode: unrecognised: ' + l)

    assert set(forEachArg) == set(opcodes) == set(codes)
    return {'opcodes': opcodes, 'forEachArg': forEachArg, 'nonArgEffects': nonArgEffects,
            'customEffects': sorted(customEffects), 'codes': codes}


def main():
    src, out = sys.argv[1], sys.argv[2]
    os.makedirs(out, exist_ok=True)
    for name in sorted(os.listdir(src)):
        if name.startswith('payload-') and name.endswith('.js'):
            data = convert_payload(os.path.join(src, name))
            with open(os.path.join(out, name[len('payload-'):-3] + '.json'), 'w') as f:
                f.write('{"function": %s,\n "ops": [\n' % json.dumps(data['function']))
                f.write(',\n'.join(json.dumps(op, separators=(',', ':')) for op in data['ops']))
                f.write(']}\n')
    with open(os.path.join(out, 'opcodes.json'), 'w') as f:
        json.dump(convert_opcodes(os.path.join(src, 'opcode.js')), f, indent=0, sort_keys=True)
        f.write('\n')


if __name__ == '__main__':
    main()
