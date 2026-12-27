"""
JavaScriptCore's offline assembler front end: the lexer (a dozen regexps tried in turn at
each position) and recursive-descent parser for the LLInt's assembly language, run on
LowLevelInterpreter.asm and the three files it includes (215 KB in all) to build an AST of
macros, instructions, conditionals, constants and expressions. The check dumps the AST back
to text and compares it, line for line, with the expected 5669 lines.

Python port of JetStream 3's OfflineAssembler (workloads/RexBench/OfflineAssembler),
from RexBench by Apple Inc., itself a port of WebKit's offlineasm (Ruby); licence in
licenses/offline_assembler.txt. The .asm sources and the expected dump are in
offline_assembler_data/. The lexer matches at an offset where the original slices the rest of
the string off (cheap in JS engines, a copy in Python). The original's bugs are kept, as they
shape the AST: isRegister() never returns true, annotations are never emitted (a `let` in the
lexer's loop shadows the one they are kept in), and parseInt() is of a token's toString().
Methods the parse and the dump never call are left out.
"""

import os
import re

import pyperf

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'offline_assembler_data')


def js_number_string(n):
    """JS's String(n) of an integer-valued double: its shortest digits, then zeros"""
    if -(1 << 53) <= n <= (1 << 53):
        return str(n)
    r = repr(float(n))
    if 'e' not in r:
        return r[:-2]  # 'ddd.0'
    mantissa, exponent = r.split('e')
    exponent = int(exponent)
    if exponent >= 21:
        return r
    sign = '-' if mantissa[0] == '-' else ''
    digits = mantissa.lstrip('-').replace('.', '')
    return sign + digits + '0' * (exponent + 1 - len(digits))


def to_double_int(n):
    """an int rounded to a double's precision, as JS's parseInt gives it"""
    return n if -(1 << 53) <= n <= (1 << 53) else int(float(n))


_LEADING_INT_RE = re.compile(r'[\t\n\v\f\r \u00a0\ufeff]*([+-]?)([0-9]+)')


def parse_int(value):
    """JS's Number.parseInt(String(value)), for the decimal values here"""
    m = _LEADING_INT_RE.match(str(value))
    if not m:
        return float('nan')
    n = to_double_int(int(m.group(2)))
    return -n if m.group(1) == '-' else n


# registers.js
MACRO_INSTRUCTIONS = [
    "emit", "addi", "andi", "lshifti", "lshiftp", "lshiftq", "muli", "negi", "negp", "negq",
    "noti", "ori", "rshifti", "urshifti", "rshiftp", "urshiftp", "rshiftq", "urshiftq", "subi",
    "xori", "loadi", "loadis", "loadb", "loadbs", "loadh", "loadhs", "storei", "storeb", "loadd",
    "moved", "stored", "addd", "divd", "subd", "muld", "sqrtd", "ci2d", "fii2d", "fd2ii", "fq2d",
    "fd2q", "bdeq", "bdneq", "bdgt", "bdgteq", "bdlt", "bdlteq", "bdequn", "bdnequn", "bdgtun",
    "bdgtequn", "bdltun", "bdltequn", "btd2i", "td2i", "bcd2i", "movdz", "pop", "push", "move",
    "sxi2q", "zxi2q", "nop", "bieq", "bineq", "bia", "biaeq", "bib", "bibeq", "bigt", "bigteq",
    "bilt", "bilteq", "bbeq", "bbneq", "bba", "bbaeq", "bbb", "bbbeq", "bbgt", "bbgteq", "bblt",
    "bblteq", "btis", "btiz", "btinz", "btbs", "btbz", "btbnz", "jmp", "baddio", "baddis",
    "baddiz", "baddinz", "bsubio", "bsubis", "bsubiz", "bsubinz", "bmulio", "bmulis", "bmuliz",
    "bmulinz", "borio", "boris", "boriz", "borinz", "break", "call", "ret", "cbeq", "cbneq", "cba",
    "cbaeq", "cbb", "cbbeq", "cbgt", "cbgteq", "cblt", "cblteq", "cieq", "cineq", "cia", "ciaeq",
    "cib", "cibeq", "cigt", "cigteq", "cilt", "cilteq", "tis", "tiz", "tinz", "tbs", "tbz", "tbnz",
    "tps", "tpz", "tpnz", "peek", "poke", "bpeq", "bpneq", "bpa", "bpaeq", "bpb", "bpbeq", "bpgt",
    "bpgteq", "bplt", "bplteq", "addp", "mulp", "andp", "orp", "subp", "xorp", "loadp", "cpeq",
    "cpneq", "cpa", "cpaeq", "cpb", "cpbeq", "cpgt", "cpgteq", "cplt", "cplteq", "storep", "btps",
    "btpz", "btpnz", "baddpo", "baddps", "baddpz", "baddpnz", "tqs", "tqz", "tqnz", "bqeq",
    "bqneq", "bqa", "bqaeq", "bqb", "bqbeq", "bqgt", "bqgteq", "bqlt", "bqlteq", "addq", "mulq",
    "andq", "orq", "subq", "xorq", "loadq", "cqeq", "cqneq", "cqa", "cqaeq", "cqb", "cqbeq",
    "cqgt", "cqgteq", "cqlt", "cqlteq", "storeq", "btqs", "btqz", "btqnz", "baddqo", "baddqs",
    "baddqz", "baddqnz", "bo", "bs", "bz", "bnz", "leai", "leap", "memfence",
]
X86_INSTRUCTIONS = [
    "cdqi", "idivi",
]
ARM_INSTRUCTIONS = [
    "clrbp", "mvlbl",
]
ARM64_INSTRUCTIONS = [
    "pcrtoaddr", "nopFixCortexA53Err835769",
]
RISC_INSTRUCTIONS = [
    "smulli", "addis", "subis", "oris", "addps",
]
MIPS_INSTRUCTIONS = [
    "la", "movz", "movn", "setcallreg", "slt", "sltu", "pichdr",
]
CXX_INSTRUCTIONS = [
    "cloopCrash", "cloopCallJSFunction", "cloopCallNative", "cloopCallSlowPath",
    "cloopCallSlowPathVoid", "cloopDo",
]
GPRS = [
    "t0", "t1", "t2", "t3", "t4", "t5", "cfr", "a0", "a1", "a2", "a3", "r0", "r1", "sp", "lr",
    "pc", "csr0", "csr1", "csr2", "csr3", "csr4", "csr5", "csr6", "csr7", "csr8", "csr9",
]
FPRS = [
    "ft0", "ft1", "ft2", "ft3", "ft4", "ft5", "fa0", "fa1", "fa2", "fa3", "csfr0", "csfr1",
    "csfr2", "csfr3", "csfr4", "csfr5", "csfr6", "csfr7", "fr",
]

REGISTERS = GPRS + FPRS

GPR_PATTERN = re.compile("^((" + ")|(".join(GPRS) + "))$")
FPR_PATTERN = re.compile("^((" + ")|(".join(FPRS) + "))$")
REGISTER_PATTERN = re.compile("^((" + ")|(".join(REGISTERS) + "))$")

# instructions.js

INSTRUCTIONS = (MACRO_INSTRUCTIONS + X86_INSTRUCTIONS + ARM_INSTRUCTIONS + ARM64_INSTRUCTIONS
                + RISC_INSTRUCTIONS + MIPS_INSTRUCTIONS + CXX_INSTRUCTIONS)
INSTRUCTION_SET = set(INSTRUCTIONS)


# ast.js

class Node:
    def __init__(self, code_origin):
        self._code_origin = code_origin

    @property
    def code_origin_string(self):
        return str(self._code_origin)

    @property
    def code_origin(self):
        return self._code_origin


class NoChildren(Node):
    def children(self):
        return []


def struct_offset_key(struct, field):
    return struct + "::" + field


class StructOffset(NoChildren):
    mapping = {}

    def __init__(self, code_origin, struct, field):
        NoChildren.__init__(self, code_origin)
        self.struct = struct
        self.field = field

    @classmethod
    def for_field(cls, code_origin, struct, field):
        key = struct_offset_key(struct, field)
        if not cls.mapping.get(key):
            cls.mapping[key] = StructOffset(code_origin, struct, field)
        return cls.mapping[key]

    @classmethod
    def reset_mappings(cls):
        cls.mapping = {}

    def dump(self):
        return self.struct + "::" + self.field


class Sizeof(NoChildren):
    mapping = {}

    def __init__(self, code_origin, struct):
        NoChildren.__init__(self, code_origin)
        self.struct = struct

    @classmethod
    def for_name(cls, code_origin, struct):
        if not cls.mapping.get(struct):
            cls.mapping[struct] = Sizeof(code_origin, struct)
        return cls.mapping[struct]

    @classmethod
    def reset_mappings(cls):
        cls.mapping = {}

    def dump(self):
        return "sizeof " + self.struct


class Immediate(NoChildren):
    def __init__(self, code_origin, value):
        NoChildren.__init__(self, code_origin)
        self.value = value
        if not isinstance(value, (int, float)):
            raise Exception("Bad immediate value %r at %s" % (value, self.code_origin_string))

    def dump(self):
        return js_number_string(self.value)


class BinaryImmediates(Node):
    """AddImmediates and the like: an operator and its two operands"""
    OPERATOR = None

    def __init__(self, code_origin, left, right):
        Node.__init__(self, code_origin)
        self.left = left
        self.right = right

    def children(self):
        return [self.left, self.right]

    def dump(self):
        return "(" + self.left.dump() + self.OPERATOR + self.right.dump() + ")"


class AddImmediates(BinaryImmediates):
    OPERATOR = " + "


class SubImmediates(BinaryImmediates):
    OPERATOR = " - "


class MulImmediates(BinaryImmediates):
    OPERATOR = " * "


class OrImmediates(BinaryImmediates):
    OPERATOR = " | "


class AndImmediates(BinaryImmediates):
    OPERATOR = " & "


class XorImmediates(BinaryImmediates):
    OPERATOR = " ^ "


class NegImmediate(Node):
    def __init__(self, code_origin, child):
        Node.__init__(self, code_origin)
        self.child = child

    def children(self):
        return [self.child]

    def dump(self):
        return "(-" + self.child.dump() + ")"


class BitnotImmediate(Node):
    def __init__(self, code_origin, child):
        Node.__init__(self, code_origin)
        self.child = child

    def children(self):
        return [self.child]

    def dump(self):
        return "(~" + self.child.dump() + ")"


class StringLiteral(NoChildren):
    def __init__(self, code_origin, value):
        NoChildren.__init__(self, code_origin)
        if value[0] != "\"" or value[-1] != "\"":
            raise Exception("Bad string literal %r at %s" % (value, self.code_origin_string))
        self.value = value[1:-1]

    def dump(self):
        return "\"" + self.value + "\""


class RegisterID(NoChildren):
    mapping = {}

    def __init__(self, code_origin, name):
        NoChildren.__init__(self, code_origin)
        self.name = name

    @classmethod
    def for_name(cls, code_origin, name):
        if not cls.mapping.get(name):
            cls.mapping[name] = cls(code_origin, name)
        return cls.mapping[name]

    def dump(self):
        return self.name


class FPRegisterID(RegisterID):
    mapping = {}


class Variable(NoChildren):
    mapping = {}  # never reset, as in the original

    def __init__(self, code_origin, name):
        NoChildren.__init__(self, code_origin)
        self.name = name

    @classmethod
    def for_name(cls, code_origin, name):
        if not cls.mapping.get(name):
            cls.mapping[name] = Variable(code_origin, name)
        return cls.mapping[name]

    def dump(self):
        return self.name


class Address(Node):
    # the original's checks of base and offset can't fail (`!base instanceof Variable`)
    def __init__(self, code_origin, base, offset):
        Node.__init__(self, code_origin)
        self.base = base
        self.offset = offset

    def children(self):
        return [self.base, self.offset]

    def dump(self):
        return self.offset.dump() + "[" + self.base.dump() + "]"


class BaseIndex(Node):
    def __init__(self, code_origin, base, index, scale, offset):
        Node.__init__(self, code_origin)
        self.base = base
        self.index = index
        self.scale = scale
        if self.scale not in (1, 2, 4, 8):
            raise Exception("Bad scale %s at %s" % (self.scale, self.code_origin_string))
        self.offset = offset

    def children(self):
        return [self.base, self.index, self.offset]

    def dump(self):
        return (self.offset.dump() + "[" + self.base.dump() + ", " + self.index.dump() + ", "
                + js_number_string(self.scale) + "]")


class AbsoluteAddress(NoChildren):
    def __init__(self, code_origin, address):
        NoChildren.__init__(self, code_origin)
        self.address = address

    def dump(self):
        return self.address.dump() + "[]"


class Instruction(Node):
    def __init__(self, code_origin, opcode, operands, annotation=None):
        Node.__init__(self, code_origin)
        self.opcode = opcode
        self.operands = operands
        self.annotation = annotation

    def children(self):
        return []

    def dump(self):
        return "    " + self.opcode + " " + ", ".join([v.dump() for v in self.operands])


class Error(NoChildren):
    def dump(self):
        return "    error"


class ConstExpr(NoChildren):
    mapping = {}

    def __init__(self, code_origin, value):
        NoChildren.__init__(self, code_origin)
        self.value = value

    @classmethod
    def for_name(cls, code_origin, text):
        if not cls.mapping.get(text):
            cls.mapping[text] = ConstExpr(code_origin, text)
        return cls.mapping[text]

    @classmethod
    def reset_mappings(cls):
        cls.mapping = {}

    def dump(self):
        return "constexpr (" + self.value + ")"


class ConstDecl(Node):
    def __init__(self, code_origin, variable, value):
        Node.__init__(self, code_origin)
        self.variable = variable
        self.value = value

    def children(self):
        return [self.variable, self.value]

    def dump(self):
        return "const " + self.variable.dump() + " = " + self.value.dump()


_label_mapping = {}
_referenced_extern_labels = []


class Label(NoChildren):
    def __init__(self, code_origin, name):
        NoChildren.__init__(self, code_origin)
        self.name = name
        self._extern = True
        self._global = False

    @staticmethod
    def for_name(code_origin, name, defined_in_file=False):
        # (the original's name collision check can't fail)
        if not _label_mapping.get(name):
            _label_mapping[name] = Label(code_origin, name)
        if defined_in_file:
            _label_mapping[name].clear_extern()
        return _label_mapping[name]

    @staticmethod
    def set_as_global(code_origin, name):
        if _label_mapping.get(name):
            label = _label_mapping[name]
            if label.is_global():
                raise Exception("Label: " + name + " declared global multiple times")
            label.set_global()
        else:
            new_label = Label(code_origin, name)
            new_label.set_global()
            _label_mapping[name] = new_label

    @staticmethod
    def reset_mappings():
        global _label_mapping, _referenced_extern_labels
        _label_mapping = {}
        _referenced_extern_labels = []

    def clear_extern(self):
        self._extern = False

    def is_extern(self):
        return self._extern

    def set_global(self):
        self._global = True

    def is_global(self):
        return self._global

    def dump(self):
        return self.name + ":"


class LocalLabel(NoChildren):
    unique_name_counter = 0

    def __init__(self, code_origin, name):
        NoChildren.__init__(self, code_origin)
        self.name = name

    @staticmethod
    def for_name(code_origin, name):
        if not _label_mapping.get(name):
            _label_mapping[name] = LocalLabel(code_origin, name)
        return _label_mapping[name]

    @classmethod
    def reset_mappings(cls):
        cls.uniqu_name_counter = 0  # sic

    def is_global(self):
        return False

    def dump(self):
        return self.name + ":"


class LabelReference(Node):
    def __init__(self, code_origin, label):
        Node.__init__(self, code_origin)
        self.label = label

    def children(self):
        return [self.label]

    def name(self):
        return self.label.name

    def dump(self):
        return self.label.name


class LocalLabelReference(NoChildren):
    def __init__(self, code_origin, label):
        NoChildren.__init__(self, code_origin)
        self.label = label

    def children(self):
        return [self.label]

    def name(self):
        return self.label.name

    def dump(self):
        return self.label.name


class Sequence(Node):
    def __init__(self, code_origin, list):
        Node.__init__(self, code_origin)
        self.list = list

    def children(self):
        return self.list

    def dump(self):
        return "\n".join([v.dump() for v in self.list])


class TrueNode(NoChildren):
    def value(self):
        return True

    def dump(self):
        return "true"


class FalseNode(NoChildren):
    def value(self):
        return False

    def dump(self):
        return "false"


TRUE = TrueNode(None)
FALSE = FalseNode(None)


class Setting(NoChildren):
    mapping = {}

    def __init__(self, code_origin, name):
        NoChildren.__init__(self, code_origin)
        self.name = name

    @classmethod
    def for_name(cls, code_origin, name):
        if not cls.mapping.get(name):
            cls.mapping[name] = Setting(code_origin, name)
        return cls.mapping[name]

    @classmethod
    def reset_mappings(cls):
        cls.mapping = {}

    def dump(self):
        return self.name


class And(Node):
    def __init__(self, code_origin, left, right):
        Node.__init__(self, code_origin)
        self.left = left
        self.right = right

    def children(self):
        return [self.left, self.right]

    def dump(self):
        return "(" + self.left.dump() + " and " + self.right.dump() + ")"


class Or(Node):
    def __init__(self, code_origin, left, right):
        Node.__init__(self, code_origin)
        self.left = left
        self.right = right

    def children(self):
        return [self.left, self.right]

    def dump(self):
        return "(" + self.left.dump() + " or " + self.right.dump() + ")"


class Not(Node):
    def __init__(self, code_origin, child):
        Node.__init__(self, code_origin)
        self.child = child

    def children(self):
        return [self.child]

    def dump(self):
        return "(not" + self.child.dump() + ")"


class Skip(NoChildren):
    def dump(self):
        return "    skip"


class IfThenElse(Node):
    def __init__(self, code_origin, predicate, then_case):
        Node.__init__(self, code_origin)
        self.predicate = predicate
        self.then_case = then_case
        self.else_case = Skip(code_origin)

    def children(self):
        return []

    def dump(self):
        return ("if " + self.predicate.dump() + "\n" + self.then_case.dump() + "\nelse\n"
                + self.else_case.dump() + "\nend")


class Macro(Node):
    def __init__(self, code_origin, name, variables, body):
        Node.__init__(self, code_origin)
        self.name = name
        self.variables = variables
        self.body = body

    def children(self):
        return []

    def dump(self):
        return ("macro " + self.name + "(" + ", ".join([v.dump() for v in self.variables]) + ")\n"
                + self.body.dump() + "\nend")


class MacroCall(Node):
    def __init__(self, code_origin, name, operands, annotation):
        Node.__init__(self, code_origin)
        self.name = name
        self.operands = operands
        if self.operands is None:
            raise Exception("Operands empty to Macro call " + name)
        self.annotation = annotation

    def children(self):
        return []

    def dump(self):
        return "    " + self.name + "(" + ", ".join([v.dump() for v in self.operands]) + ")"


def reset_ast():
    StructOffset.reset_mappings()
    Sizeof.reset_mappings()
    ConstExpr.reset_mappings()
    Label.reset_mappings()
    LocalLabel.reset_mappings()
    Setting.reset_mappings()


# file.js

class File:
    directory = {}

    def __init__(self, file_name, data):
        self.file_name = file_name
        self.data = data
        if file_name in File.directory:
            raise Exception("Creating file named " + file_name + " that already exists")
        File.directory[file_name] = self

    @classmethod
    def open(cls, file_name):
        return cls.directory[file_name]

    def read(self):
        return self.data


# parser.js

GLOBAL_ANNOTATION = "global"
LOCAL_ANNOTATION = "local"


class SourceFile:
    file_names = []

    def __init__(self, file_name):
        self._file_name = file_name
        if file_name in SourceFile.file_names:
            file_number = SourceFile.file_names.index(file_name) + 1  # file numbers are 1 based
        else:
            SourceFile.file_names.append(file_name)
            file_number = len(SourceFile.file_names)
        self._file_number = file_number

    @property
    def name(self):
        return self._file_name

    @property
    def file_number(self):
        return self._file_number


class CodeOrigin:
    def __init__(self, source_file, line_number):
        self._source_file = source_file
        self._line_number = line_number

    def file_name(self):
        return self._source_file.name

    def __str__(self):
        return self.file_name() + ":" + str(self._line_number)

    @property
    def line_number(self):
        return self._line_number


class IncludeFile:
    include_dirs = []

    def __init__(self, module_name, default_dir):
        self.file_name = module_name + ".asm"


class Token:
    __slots__ = ('_code_origin', 'string', 'text')

    def __init__(self, code_origin, string):
        self._code_origin = code_origin
        self.string = string
        # what JS's regexps see: String() of a number
        self.text = string if isinstance(string, str) else js_number_string(string)

    def is_equal_to(self, other):
        if isinstance(other, Token):
            return self.string == other.string
        return self.string == other

    def is_not_equal_to(self, other):
        return not self.is_equal_to(other)

    @property
    def code_origin(self):
        return self._code_origin

    def __str__(self):
        return self.text + "\" at " + str(self._code_origin)

    def parse_error(self, comment=None):
        if not comment:
            raise Exception("Parse error: " + str(self))
        raise Exception("Parse error: " + str(self) + ": " + comment)


class Annotation:
    def __init__(self, code_origin, type, string):
        self.code_origin = code_origin
        self.type = type
        self.string = string


# The lexer. Takes a string and returns a list of tokens.

COMMENT_RE = re.compile(r"#([^\n]*)")
ANNOTATION_RE = re.compile(r"//\ ?([^\n]*)")
NEWLINE_RE = re.compile(r"\n")
IDENTIFIER_TOKEN_RE = re.compile(r"[a-zA-Z]([a-zA-Z0-9_.]*)")
LOCAL_LABEL_TOKEN_RE = re.compile(r"\.([a-zA-Z0-9_]*)")
LABEL_TOKEN_RE = re.compile(r"_([a-zA-Z0-9_]*)")
WHITESPACE_RE = re.compile(r"([ \t]+)")
HEX_RE = re.compile(r"0x([0-9a-fA-F]+)")
OCTAL_RE = re.compile(r"0([0-7]+)")
DECIMAL_RE = re.compile(r"([0-9]+)")
COLON_COLON_RE = re.compile(r"::")
PUNCTUATION_RE = re.compile(r"[:,\(\)\[\]=\+\-~\|&^*]")
STRING_TOKEN_RE = re.compile("\"[^\n\r\u2028\u2029]*\"")  # JS's .* stops at any line break


def lex(s, file):
    def scan_reg_exp(source, pos, regexp):
        return regexp.match(source, pos)

    result = []
    line_number = 1
    whitespace_found = False
    pos = 0
    end = len(s)

    while pos < end:
        # the original declares these afresh in each turn of the loop, so an annotation is
        # forgotten before the newline that would emit it
        annotation = None
        annotation_type = None

        token_match = scan_reg_exp(s, pos, COMMENT_RE)
        if token_match:
            pass  # comment, ignore
        else:
            token_match = scan_reg_exp(s, pos, ANNOTATION_RE)
            if token_match:
                annotation = token_match.group(0)
                annotation_type = LOCAL_ANNOTATION if whitespace_found else GLOBAL_ANNOTATION
            else:
                token_match = scan_reg_exp(s, pos, NEWLINE_RE)
                if token_match:
                    if annotation:
                        result.append(Annotation(CodeOrigin(file, line_number), annotation_type, annotation))
                        annotation = None
                    result.append(Token(CodeOrigin(file, line_number), token_match.group(0)))
                    line_number += 1
                else:
                    token_match = scan_reg_exp(s, pos, IDENTIFIER_TOKEN_RE)
                    if token_match:
                        result.append(Token(CodeOrigin(file, line_number), token_match.group(0)))
                    else:
                        token_match = scan_reg_exp(s, pos, LOCAL_LABEL_TOKEN_RE)
                        if token_match:
                            result.append(Token(CodeOrigin(file, line_number), token_match.group(0)))
                        else:
                            token_match = scan_reg_exp(s, pos, LABEL_TOKEN_RE)
                            if token_match:
                                result.append(Token(CodeOrigin(file, line_number), token_match.group(0)))
                            else:
                                token_match = scan_reg_exp(s, pos, WHITESPACE_RE)
                                if token_match:
                                    # whitespace, ignore
                                    whitespace_found = True
                                    pos = token_match.end()
                                    continue
                                token_match = lex_number_or_punctuation(s, pos, file, line_number, result)
        whitespace_found = False
        pos = token_match.end()

    return result


def lex_number_or_punctuation(s, pos, file, line_number, result):
    """the rest of lex()'s cases (split off to keep the nesting down)"""
    token_match = HEX_RE.match(s, pos)
    if token_match:
        result.append(Token(CodeOrigin(file, line_number), to_double_int(int(token_match.group(1), 16))))
        return token_match
    token_match = OCTAL_RE.match(s, pos)
    if token_match:
        result.append(Token(CodeOrigin(file, line_number), to_double_int(int(token_match.group(1), 8))))
        return token_match
    for regexp in (DECIMAL_RE, COLON_COLON_RE, PUNCTUATION_RE, STRING_TOKEN_RE):
        token_match = regexp.match(s, pos)
        if token_match:
            result.append(Token(CodeOrigin(file, line_number), token_match.group(0)))
            return token_match
    raise Exception("Lexer error at " + str(CodeOrigin(file, line_number)) + ", unexpected sequence "
                    + s[pos:pos + 20])


# Token identification.

KEYWORD_RE = re.compile(r"^((true)|(false)|(if)|(then)|(else)|(elsif)|(end)|(and)|(or)|(not)|(global)"
                        r"|(macro)|(const)|(constexpr)|(sizeof)|(error)|(include))$")
IDENTIFIER_RE = re.compile(r"^[a-zA-Z]([a-zA-Z0-9_.]*)$")
LABEL_RE = re.compile(r"^_([a-zA-Z0-9_]*)$")
LOCAL_LABEL_RE = re.compile(r"^\.([a-zA-Z0-9_]*)$")
INTEGER_RE = re.compile(r"^[0-9]")
STRING_RE = re.compile("^\"[^\n\r\u2028\u2029]*\"")
# `$` is \Z below: JS's $ doesn't match before a final newline, Python's does
THEN_RE = re.compile(r"^((then)|(\n))\Z")
IF_END_RE = re.compile(r"^((else)|(end)|(elsif))\Z")
END_RE = re.compile(r"^end\Z")
OPEN_PAREN_RE = re.compile(r"^\(\Z")


def is_register(token):
    REGISTER_PATTERN.search(token.text)  # the original doesn't return it either


def is_instruction(token):
    return token.string in INSTRUCTION_SET


def is_keyword(token):
    return KEYWORD_RE.search(token.text) is not None or is_register(token) or is_instruction(token)


def is_identifier(token):
    return IDENTIFIER_RE.search(token.text) is not None and not is_keyword(token)


def is_label(token):
    token_string = token.text if isinstance(token, Token) else token
    return LABEL_RE.search(token_string) is not None


def is_local_label(token):
    token_string = token.text if isinstance(token, Token) else token
    return LOCAL_LABEL_RE.search(token_string) is not None


def is_variable(token):
    return is_identifier(token) or is_register(token)


def is_integer(token):
    return INTEGER_RE.search(token.text) is not None


def is_string(token):
    return STRING_RE.search(token.text) is not None


# The parser. Takes a list of tokens and returns an AST.

class Parser:
    def __init__(self, data, file_name):
        self.tokens = lex(data, file_name)
        self.idx = 0
        self.annotation = None

    def parse_error(self, comment=None):
        if self.idx < len(self.tokens):
            self.tokens[self.idx].parse_error(comment)
        else:
            if not comment:
                raise Exception("Parse error at end of file")
            raise Exception("Parse error at end of file: " + comment)

    def consume(self, regexp):
        if regexp:
            if not regexp.search(self.tokens[self.idx].text):
                self.parse_error()
        elif self.idx != len(self.tokens):
            self.parse_error()
        self.idx += 1

    def skip_new_line(self):
        while self.tokens[self.idx].is_equal_to("\n"):
            self.idx += 1

    def parse_predicate_atom(self):
        if self.tokens[self.idx].is_equal_to("not"):
            code_origin = self.tokens[self.idx].code_origin
            self.idx += 1
            return Not(code_origin, self.parse_predicate_atom())
        if self.tokens[self.idx].is_equal_to("("):
            self.idx += 1
            self.skip_new_line()
            result = self.parse_predicate()
            if self.tokens[self.idx].is_not_equal_to(")"):
                self.parse_error()
            self.idx += 1
            return result
        if self.tokens[self.idx].is_equal_to("true"):
            self.idx += 1
            return TRUE
        if self.tokens[self.idx].is_equal_to("false"):
            self.idx += 1
            return FALSE
        if is_identifier(self.tokens[self.idx]):
            result = Setting.for_name(self.tokens[self.idx].code_origin, self.tokens[self.idx].string)
            self.idx += 1
            return result
        self.parse_error()

    def parse_predicate_and(self):
        result = self.parse_predicate_atom()
        while self.tokens[self.idx].is_equal_to("and"):
            code_origin = self.tokens[self.idx].code_origin
            self.idx += 1
            self.skip_new_line()
            right = self.parse_predicate_atom()
            result = And(code_origin, result, right)
        return result

    def parse_predicate(self):
        # some examples of precedence:
        # not a and b -> (not a) and b
        # a and b or c -> (a and b) or c
        # a or b and c -> a or (b and c)
        result = self.parse_predicate_and()
        while self.tokens[self.idx].is_equal_to("or"):
            code_origin = self.tokens[self.idx].code_origin
            self.idx += 1
            self.skip_new_line()
            right = self.parse_predicate_and()
            result = Or(code_origin, result, right)
        return result

    def parse_variable(self):
        result = None
        token = self.tokens[self.idx]
        if is_register(token):
            if FPR_PATTERN.search(token.text):
                result = FPRegisterID.for_name(token.code_origin, token.string)
            else:
                result = RegisterID.for_name(token.code_origin, token.string)
        elif is_identifier(token):
            result = Variable.for_name(token.code_origin, token.string)
        else:
            self.parse_error()
        self.idx += 1
        return result

    def parse_address(self, offset):
        if self.tokens[self.idx].is_not_equal_to("["):
            self.parse_error()
        code_origin = self.tokens[self.idx].code_origin

        # Three possibilities:
        # []       -> AbsoluteAddress
        # [a]      -> Address
        # [a,b]    -> BaseIndex with scale = 1
        # [a,b,c]  -> BaseIndex
        self.idx += 1
        if self.tokens[self.idx].is_equal_to("]"):
            self.idx += 1
            return AbsoluteAddress(code_origin, offset)
        a = self.parse_variable()
        if self.tokens[self.idx].is_equal_to("]"):
            result = Address(code_origin, a, offset)
        else:
            if self.tokens[self.idx].is_not_equal_to(","):
                self.parse_error()
            self.idx += 1
            b = self.parse_variable()
            if self.tokens[self.idx].is_equal_to("]"):
                result = BaseIndex(code_origin, a, b, 1, offset)
            else:
                if self.tokens[self.idx].is_not_equal_to(","):
                    self.parse_error()
                self.idx += 1
                if self.tokens[self.idx].string not in ("1", "2", "4", "8"):
                    self.parse_error()
                c = parse_int(self.tokens[self.idx])
                self.idx += 1
                if self.tokens[self.idx].is_not_equal_to("]"):
                    self.parse_error()
                result = BaseIndex(code_origin, a, b, c, offset)
        self.idx += 1
        return result

    def parse_colon_colon(self):
        self.skip_new_line()
        first_token = self.tokens[self.idx]
        code_origin = self.tokens[self.idx].code_origin
        if not is_identifier(self.tokens[self.idx]):
            self.parse_error()
        names = [self.tokens[self.idx].string]
        self.idx += 1
        while self.tokens[self.idx].is_equal_to("::"):
            self.idx += 1
            if not is_identifier(self.tokens[self.idx]):
                self.parse_error()
            names.append(self.tokens[self.idx].string)
            self.idx += 1
        if not names:
            first_token.parse_error()
        return code_origin, names

    def parse_text_in_parens(self):
        self.skip_new_line()
        code_origin = self.tokens[self.idx].code_origin
        if self.tokens[self.idx].is_not_equal_to("("):
            raise Exception("Missing \"(\" at " + str(code_origin))
        self.idx += 1
        # need at least one item
        if self.tokens[self.idx].is_equal_to(")"):
            raise Exception("No items in list at " + str(code_origin))
        num_enclosed_parens = 0
        text = []
        while self.tokens[self.idx].is_not_equal_to(")") or num_enclosed_parens > 0:
            if self.tokens[self.idx].is_equal_to("("):
                num_enclosed_parens += 1
            elif self.tokens[self.idx].is_equal_to(")"):
                num_enclosed_parens -= 1
            text.append(self.tokens[self.idx].text)
            self.idx += 1
        self.idx += 1
        return code_origin, text

    def parse_expression_atom(self):
        self.skip_new_line()
        if self.tokens[self.idx].is_equal_to("-"):
            self.idx += 1
            return NegImmediate(self.tokens[self.idx - 1].code_origin, self.parse_expression_atom())
        if self.tokens[self.idx].is_equal_to("~"):
            self.idx += 1
            return BitnotImmediate(self.tokens[self.idx - 1].code_origin, self.parse_expression_atom())
        if self.tokens[self.idx].is_equal_to("("):
            self.idx += 1
            result = self.parse_expression()
            if self.tokens[self.idx].is_not_equal_to(")"):
                self.parse_error()
            self.idx += 1
            return result
        if is_integer(self.tokens[self.idx]):
            result = Immediate(self.tokens[self.idx].code_origin, parse_int(self.tokens[self.idx]))
            self.idx += 1
            return result
        if is_string(self.tokens[self.idx]):
            result = StringLiteral(self.tokens[self.idx].code_origin, self.tokens[self.idx].string)
            self.idx += 1
            return result
        if is_identifier(self.tokens[self.idx]):
            code_origin, names = self.parse_colon_colon()
            if len(names) > 1:
                return StructOffset.for_field(code_origin, "::".join(names[:-1]), names[-1])
            return Variable.for_name(code_origin, names[0])
        if is_register(self.tokens[self.idx]):
            return self.parse_variable()
        if self.tokens[self.idx].is_equal_to("sizeof"):
            self.idx += 1
            code_origin, names = self.parse_colon_colon()
            return Sizeof.for_name(code_origin, "::".join(names))
        if self.tokens[self.idx].is_equal_to("constexpr"):
            self.idx += 1
            self.skip_new_line()
            if self.tokens[self.idx].is_equal_to("("):
                code_origin, text = self.parse_text_in_parens()
                text = "".join(text)
            else:
                code_origin, names = self.parse_colon_colon()
                text = "::".join(names)
            return ConstExpr.for_name(code_origin, text)
        if is_label(self.tokens[self.idx]):
            token = self.tokens[self.idx]
            result = LabelReference(token.code_origin, Label.for_name(token.code_origin, token.string))
            self.idx += 1
            return result
        if is_local_label(self.tokens[self.idx]):
            token = self.tokens[self.idx]
            result = LocalLabelReference(token.code_origin, LocalLabel.for_name(token.code_origin, token.string))
            self.idx += 1
            return result
        self.parse_error()

    def parse_expression_mul(self):
        self.skip_new_line()
        result = self.parse_expression_atom()
        while self.tokens[self.idx].is_equal_to("*"):
            if self.tokens[self.idx].is_equal_to("*"):
                self.idx += 1
                result = MulImmediates(self.tokens[self.idx - 1].code_origin, result, self.parse_expression_atom())
            else:
                raise Exception("Invalid token " + str(self.tokens[self.idx]) + " in multiply expression")
        return result

    def could_be_expression(self):
        token = self.tokens[self.idx]
        return (token.is_equal_to("-") or token.is_equal_to("~") or token.is_equal_to("constexpr")
                or token.is_equal_to("sizeof") or is_integer(token) or is_string(token)
                or is_variable(token) or token.is_equal_to("("))

    def parse_expression_add(self):
        self.skip_new_line()
        result = self.parse_expression_mul()
        while self.tokens[self.idx].is_equal_to("+") or self.tokens[self.idx].is_equal_to("-"):
            if self.tokens[self.idx].is_equal_to("+"):
                self.idx += 1
                result = AddImmediates(self.tokens[self.idx - 1].code_origin, result, self.parse_expression_mul())
            elif self.tokens[self.idx].is_equal_to("-"):
                self.idx += 1
                result = SubImmediates(self.tokens[self.idx - 1].code_origin, result, self.parse_expression_mul())
            else:
                raise Exception("Invalid token " + str(self.tokens[self.idx]) + " in addition expression")
        return result

    def parse_expression_and(self):
        self.skip_new_line()
        result = self.parse_expression_add()
        while self.tokens[self.idx].is_equal_to("&"):
            self.idx += 1
            result = AndImmediates(self.tokens[self.idx - 1].code_origin, result, self.parse_expression_add())
        return result

    def parse_expression(self):
        self.skip_new_line()
        result = self.parse_expression_and()
        while self.tokens[self.idx].is_equal_to("|") or self.tokens[self.idx].is_equal_to("^"):
            if self.tokens[self.idx].is_equal_to("|"):
                self.idx += 1
                result = OrImmediates(self.tokens[self.idx - 1].code_origin, result, self.parse_expression_and())
            elif self.tokens[self.idx].is_equal_to("^"):
                self.idx += 1
                result = XorImmediates(self.tokens[self.idx - 1].code_origin, result, self.parse_expression_and())
            else:
                raise Exception("Invalid token " + str(self.tokens[self.idx]) + " in expression")
        return result

    def parse_operand(self, comment):
        self.skip_new_line()
        if self.could_be_expression():
            expr = self.parse_expression()
            if self.tokens[self.idx].is_equal_to("["):
                return self.parse_address(expr)
            return expr
        if self.tokens[self.idx].is_equal_to("["):
            return self.parse_address(Immediate(self.tokens[self.idx].code_origin, 0))
        if is_label(self.tokens[self.idx]):
            token = self.tokens[self.idx]
            result = LabelReference(token.code_origin, Label.for_name(token.code_origin, token.string))
            self.idx += 1
            return result
        if is_local_label(self.tokens[self.idx]):
            token = self.tokens[self.idx]
            result = LocalLabelReference(token.code_origin, LocalLabel.for_name(token.code_origin, token.string))
            self.idx += 1
            return result
        self.parse_error(comment)

    def parse_macro_variables(self):
        self.skip_new_line()
        self.consume(OPEN_PAREN_RE)
        variables = []
        while True:
            self.skip_new_line()
            if self.tokens[self.idx].is_equal_to(")"):
                self.idx += 1
                break
            elif is_identifier(self.tokens[self.idx]):
                variables.append(Variable.for_name(self.tokens[self.idx].code_origin, self.tokens[self.idx].string))
                self.idx += 1
                self.skip_new_line()
                if self.tokens[self.idx].is_equal_to(")"):
                    self.idx += 1
                    break
                elif self.tokens[self.idx].is_equal_to(","):
                    self.idx += 1
                else:
                    self.parse_error()
            else:
                self.parse_error()
        return variables

    def parse_sequence(self, final, comment):
        first_code_origin = self.tokens[self.idx].code_origin
        lst = []
        while True:
            if (self.idx == len(self.tokens) and not final) or (final and final.search(self.tokens[self.idx].text)):
                break
            elif isinstance(self.tokens[self.idx], Annotation):
                # This is the only place where we can encounter a global annotation, and hence
                # need to be able to distinguish between them. Global annotations are the ones
                # that start from column 0; all others are local ones.
                code_origin = self.tokens[self.idx].code_origin
                annotation_opcode = ("globalAnnotation" if self.tokens[self.idx].type == GLOBAL_ANNOTATION
                                     else "localAnnotation")
                lst.append(Instruction(code_origin, annotation_opcode, [], self.tokens[self.idx].string))
                self.annotation = None
                self.idx += 2  # consume the newline as well
            elif self.tokens[self.idx].is_equal_to("\n"):
                # ignore
                self.idx += 1
            elif self.tokens[self.idx].is_equal_to("const"):
                self.idx += 1
                if not is_variable(self.tokens[self.idx]):
                    self.parse_error()
                variable = Variable.for_name(self.tokens[self.idx].code_origin, self.tokens[self.idx].string)
                self.idx += 1
                if self.tokens[self.idx].is_not_equal_to("="):
                    self.parse_error()
                self.idx += 1
                value = self.parse_operand("while inside of const " + variable.name)
                lst.append(ConstDecl(self.tokens[self.idx].code_origin, variable, value))
            elif self.tokens[self.idx].is_equal_to("error"):
                lst.append(Error(self.tokens[self.idx].code_origin))
                self.idx += 1
            elif self.tokens[self.idx].is_equal_to("if"):
                self.parse_if(lst)
            elif self.tokens[self.idx].is_equal_to("macro"):
                code_origin = self.tokens[self.idx].code_origin
                self.idx += 1
                self.skip_new_line()
                if not is_identifier(self.tokens[self.idx]):
                    self.parse_error()
                name = self.tokens[self.idx].string
                self.idx += 1
                variables = self.parse_macro_variables()
                body = self.parse_sequence(END_RE, "while inside of macro " + name)
                self.idx += 1
                lst.append(Macro(code_origin, name, variables, body))
            elif self.tokens[self.idx].is_equal_to("global"):
                code_origin = self.tokens[self.idx].code_origin
                self.idx += 1
                self.skip_new_line()
                if not is_label(self.tokens[self.idx]):
                    self.parse_error()
                name = self.tokens[self.idx].string
                self.idx += 1
                Label.set_as_global(code_origin, name)
            elif is_instruction(self.tokens[self.idx]):
                if self.parse_instruction(lst, final):
                    break
            elif is_identifier(self.tokens[self.idx]):
                self.parse_macro_call(lst)
            elif is_label(self.tokens[self.idx]) or is_local_label(self.tokens[self.idx]):
                code_origin = self.tokens[self.idx].code_origin
                name = self.tokens[self.idx].string
                self.idx += 1
                if self.tokens[self.idx].is_not_equal_to(":"):
                    self.parse_error()
                # it's a label
                if is_label(name):
                    lst.append(Label.for_name(code_origin, name, True))
                else:
                    lst.append(LocalLabel.for_name(code_origin, name))
                self.idx += 1
            elif self.tokens[self.idx].is_equal_to("include"):
                self.idx += 1
                if not is_identifier(self.tokens[self.idx]):
                    self.parse_error()
                module_name = self.tokens[self.idx].string
                file_name = IncludeFile(module_name, None).file_name
                self.idx += 1
                lst.append(parse(file_name))
            else:
                self.parse_error("Expecting terminal " + str(final) + " " + comment)
        return Sequence(first_code_origin, lst)

    def parse_if(self, lst):
        """parse_sequence's case for if ... elsif ... else ... end"""
        code_origin = self.tokens[self.idx].code_origin
        self.idx += 1
        self.skip_new_line()
        predicate = self.parse_predicate()
        self.consume(THEN_RE)
        self.skip_new_line()
        if_then_else = IfThenElse(code_origin, predicate, self.parse_sequence(
            IF_END_RE, "while inside of \"if " + predicate.dump() + "\""))
        lst.append(if_then_else)
        while self.tokens[self.idx].is_equal_to("elsif"):
            code_origin = self.tokens[self.idx].code_origin
            self.idx += 1
            self.skip_new_line()
            predicate = self.parse_predicate()
            self.consume(THEN_RE)
            self.skip_new_line()
            else_case = IfThenElse(code_origin, predicate, self.parse_sequence(
                IF_END_RE, "while inside of \"if " + predicate.dump() + "\""))
            if_then_else.else_case = else_case
            if_then_else = else_case
        if self.tokens[self.idx].is_equal_to("else"):
            self.idx += 1
            if_then_else.else_case = self.parse_sequence(
                END_RE, "while inside of else case for \"if " + predicate.dump() + "\"")
            self.idx += 1
        else:
            if self.tokens[self.idx].is_not_equal_to("end"):
                self.parse_error()
            self.idx += 1

    def parse_instruction(self, lst, final):
        """parse_sequence's case for an instruction; whether the sequence ends with it"""
        code_origin = self.tokens[self.idx].code_origin
        name = self.tokens[self.idx].string
        self.idx += 1
        # (the original's end-of-tokens test here, idx == tokens.size, is never true)
        if final and final.search(self.tokens[self.idx].text):
            # zero operand instruction, and it's the last one
            lst.append(Instruction(code_origin, name, [], self.annotation))
            self.annotation = None
            return True
        elif isinstance(self.tokens[self.idx], Annotation):
            lst.append(Instruction(code_origin, name, [], self.tokens[self.idx].string))
            self.annotation = None
            self.idx += 2  # consume the newline as well
        elif self.tokens[self.idx].is_equal_to("\n"):
            # zero operand instruction
            lst.append(Instruction(code_origin, name, [], self.annotation))
            self.annotation = None
            self.idx += 1
        else:
            # it's definitely an instruction, and it has at least one operand
            operands = []
            end_of_sequence = False
            while True:
                operands.append(self.parse_operand("while inside of instruction " + name))
                if final and final.search(self.tokens[self.idx].text):
                    # the end of the instruction and of the sequence
                    end_of_sequence = True
                    break
                elif self.tokens[self.idx].is_equal_to(","):
                    # has another operand
                    self.idx += 1
                elif isinstance(self.tokens[self.idx], Annotation):
                    self.annotation = self.tokens[self.idx].string
                    self.idx += 2  # consume the newline as well
                    break
                elif self.tokens[self.idx].is_equal_to("\n"):
                    # the end of the instruction
                    self.idx += 1
                    break
                else:
                    self.parse_error("Expected a comma, newline, or " + str(final) + " after "
                                     + operands[-1].dump())
            lst.append(Instruction(code_origin, name, operands, self.annotation))
            self.annotation = None
            if end_of_sequence:
                return True
        return False

    def parse_macro_call(self, lst):
        """parse_sequence's case for an identifier: a macro call"""
        code_origin = self.tokens[self.idx].code_origin
        name = self.tokens[self.idx].string
        self.idx += 1
        if self.tokens[self.idx].is_equal_to("("):
            # macro invocation
            self.idx += 1
            operands = []
            self.skip_new_line()
            if self.tokens[self.idx].is_equal_to(")"):
                self.idx += 1
            else:
                while True:
                    self.skip_new_line()
                    if self.tokens[self.idx].is_equal_to("macro"):
                        # it's a macro lambda!
                        code_origin_inner = self.tokens[self.idx].code_origin
                        self.idx += 1
                        variables = self.parse_macro_variables()
                        body = self.parse_sequence(END_RE, "while inside of anonymous macro passed as argument to " + name)
                        self.idx += 1
                        operands.append(Macro(code_origin_inner, "", variables, body))
                    else:
                        operands.append(self.parse_operand("while inside of macro call to " + name))
                    self.skip_new_line()
                    if self.tokens[self.idx].is_equal_to(")"):
                        self.idx += 1
                        break
                    elif self.tokens[self.idx].is_equal_to(","):
                        self.idx += 1
                    else:
                        self.parse_error("Unexpected " + self.tokens[self.idx].text
                                         + " while parsing invocation of macro " + name)
            # a trailing annotation after the macro invocation?
            if isinstance(self.tokens[self.idx], Annotation):
                self.annotation = self.tokens[self.idx].string
                self.idx += 2  # consume the newline as well
            lst.append(MacroCall(code_origin, name, operands, self.annotation))
            self.annotation = None
        else:
            self.parse_error("Expected \"(\" after " + name)


def parse_data(data, file_name):
    parser = Parser(data, SourceFile(file_name))
    return parser.parse_sequence(None, "")


def parse(file_name):
    return parse_data(File.open(file_name).read(), file_name)


# benchmark.js

SOURCES = ["LowLevelInterpreter.asm", "LowLevelInterpreter32_64.asm", "LowLevelInterpreter64.asm",
           "InitBytecodes.asm"]


def load_data():
    """the .asm files, as File objects; the expected dump's lines"""
    for name in SOURCES:
        if name not in File.directory:
            with open(os.path.join(DATA, name), encoding='utf-8', newline='') as f:
                File(name, f.read())
    with open(os.path.join(DATA, 'expected.txt'), encoding='utf-8', newline='') as f:
        return f.read().split("\n")


def run_one_iteration():
    reset_ast()
    return parse("LowLevelInterpreter.asm")


def check(ast, expected_lines):
    lines = ast.dump().split("\n")
    if len(lines) != len(expected_lines):
        raise AssertionError("Actual number of lines (%d) differs from expected number of lines(%d)"
                             % (len(lines), len(expected_lines)))
    for index, (line, expected_line) in enumerate(zip(lines, expected_lines)):
        if line != expected_line:
            raise AssertionError("Line #%d differs.  Expected: \"%s\", got \"%s\""
                                 % (index + 1, expected_line, line))


def bench(loops, expected_lines):
    t = pyperf.perf_counter()
    for _ in range(loops):
        result = run_one_iteration()
        check(result, expected_lines)
    return pyperf.perf_counter() - t


if __name__ == "__main__":
    runner = pyperf.Runner()
    runner.metadata['description'] = 'JetStream 3 OfflineAssembler: a parser for the LLInt assembly'
    runner.bench_time_func('offline_assembler', bench, load_data())
