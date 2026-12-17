/* A small calculator language: an arena, a string-keyed hash map, a tokenizer, a
   recursive-descent parser to an AST, a compiler to stack-machine code and its interpreter,
   a binary heap and a merge sort. Written for lejit-perf's pycparser benchmark: preprocessed
   by hand (no #include or macros), so pycparser can parse it as it is. */

typedef unsigned long size_t;
typedef long ptrdiff_t;
typedef unsigned char uint8_t;
typedef unsigned short uint16_t;
typedef unsigned int uint32_t;
typedef unsigned long uint64_t;
typedef int int32_t;
typedef long int64_t;
typedef int bool_t;

extern void *malloc(size_t n);
extern void *realloc(void *p, size_t n);
extern void free(void *p);
extern void *memcpy(void *d, const void *s, size_t n);
extern void *memset(void *d, int c, size_t n);
extern int memcmp(const void *a, const void *b, size_t n);
extern size_t strlen(const char *s);
extern int printf(const char *fmt, ...);
extern int snprintf(char *buf, size_t n, const char *fmt, ...);
extern void abort(void);

/* ---- arena ------------------------------------------------------------------------------- */

typedef struct Block {
    struct Block *next;
    size_t used, size;
    uint8_t data[];
} Block;

typedef struct {
    Block *head;
    size_t total;
} Arena;

static size_t align_up(size_t n, size_t a) { return (n + a - 1) & ~(a - 1); }

static void *arena_alloc(Arena *a, size_t n) {
    n = align_up(n, 16);
    if (!a->head || a->head->size - a->head->used < n) {
        size_t size = n > 65536 ? n : 65536;
        Block *b = (Block *)malloc(sizeof(Block) + size);
        if (!b)
            abort();
        b->next = a->head;
        b->used = 0;
        b->size = size;
        a->head = b;
    }
    void *p = a->head->data + a->head->used;
    a->head->used += n;
    a->total += n;
    return p;
}

static void arena_free(Arena *a) {
    Block *b = a->head;
    while (b) {
        Block *next = b->next;
        free(b);
        b = next;
    }
    a->head = 0;
    a->total = 0;
}

static char *arena_strndup(Arena *a, const char *s, size_t n) {
    char *d = (char *)arena_alloc(a, n + 1);
    memcpy(d, s, n);
    d[n] = '\0';
    return d;
}

/* ---- hash map: open addressing, string keys ------------------------------------------------ */

typedef struct {
    const char *key;
    uint32_t hash;
    int64_t value;
} Slot;

typedef struct {
    Slot *slots;
    uint32_t cap, count, tombstones;
} Map;

static uint32_t fnv1a(const char *s, size_t n) {
    uint32_t h = 2166136261u;
    for (size_t i = 0; i < n; i++) {
        h ^= (uint8_t)s[i];
        h *= 16777619u;
    }
    return h ? h : 1;
}

static const char TOMBSTONE[] = "";

static Slot *map_find(Map *m, const char *key, size_t n, uint32_t h) {
    uint32_t mask = m->cap - 1, i = h & mask;
    Slot *grave = 0;
    for (;;) {
        Slot *s = &m->slots[i];
        if (!s->key)
            return grave ? grave : s;
        if (s->key == TOMBSTONE) {
            if (!grave)
                grave = s;
        } else if (s->hash == h && strlen(s->key) == n && memcmp(s->key, key, n) == 0) {
            return s;
        }
        i = (i + 1) & mask;
    }
}

static void map_grow(Map *m) {
    Map bigger = {0, m->cap ? m->cap * 2 : 16, 0, 0};
    bigger.slots = (Slot *)malloc(sizeof(Slot) * bigger.cap);
    memset(bigger.slots, 0, sizeof(Slot) * bigger.cap);
    for (uint32_t i = 0; i < m->cap; i++) {
        Slot *s = &m->slots[i];
        if (s->key && s->key != TOMBSTONE) {
            Slot *d = map_find(&bigger, s->key, strlen(s->key), s->hash);
            *d = *s;
            bigger.count++;
        }
    }
    free(m->slots);
    *m = bigger;
}

static int64_t *map_put(Map *m, Arena *a, const char *key, size_t n) {
    if ((m->count + m->tombstones + 1) * 4 >= m->cap * 3)
        map_grow(m);
    uint32_t h = fnv1a(key, n);
    Slot *s = map_find(m, key, n, h);
    if (!s->key || s->key == TOMBSTONE) {
        if (s->key == TOMBSTONE)
            m->tombstones--;
        s->key = arena_strndup(a, key, n);
        s->hash = h;
        s->value = 0;
        m->count++;
    }
    return &s->value;
}

static bool_t map_get(Map *m, const char *key, size_t n, int64_t *out) {
    if (!m->cap)
        return 0;
    Slot *s = map_find(m, key, n, fnv1a(key, n));
    if (!s->key || s->key == TOMBSTONE)
        return 0;
    *out = s->value;
    return 1;
}

static bool_t map_remove(Map *m, const char *key, size_t n) {
    if (!m->cap)
        return 0;
    Slot *s = map_find(m, key, n, fnv1a(key, n));
    if (!s->key || s->key == TOMBSTONE)
        return 0;
    s->key = TOMBSTONE;
    m->count--;
    m->tombstones++;
    return 1;
}

/* ---- tokens ------------------------------------------------------------------------------- */

typedef enum {
    T_EOF,
    T_NUM,
    T_IDENT,
    T_LET = 16,
    T_IF,
    T_ELSE,
    T_WHILE,
    T_PRINT,
    T_PLUS = 32,
    T_MINUS,
    T_STAR,
    T_SLASH,
    T_PERCENT,
    T_LT,
    T_LE,
    T_GT,
    T_GE,
    T_EQ,
    T_NE,
    T_ASSIGN,
    T_LPAREN,
    T_RPAREN,
    T_LBRACE,
    T_RBRACE,
    T_SEMI,
    T_ERROR = 255
} TokenKind;

typedef struct {
    TokenKind kind;
    const char *start;
    uint32_t len, line;
    int64_t num;
} Token;

typedef struct {
    const char *src, *p;
    uint32_t line;
    Token peeked;
    bool_t has_peeked;
} Lexer;

static const struct {
    const char *word;
    TokenKind kind;
} KEYWORDS[] = {
    {"let", T_LET}, {"if", T_IF}, {"else", T_ELSE}, {"while", T_WHILE}, {"print", T_PRINT},
};

static bool_t is_digit(char c) { return c >= '0' && c <= '9'; }
static bool_t is_alpha(char c) { return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || c == '_'; }

static Token make(Lexer *lx, TokenKind kind, const char *start) {
    Token t;
    t.kind = kind;
    t.start = start;
    t.len = (uint32_t)(lx->p - start);
    t.line = lx->line;
    t.num = 0;
    return t;
}

static Token lex_next(Lexer *lx) {
    if (lx->has_peeked) {
        lx->has_peeked = 0;
        return lx->peeked;
    }
    for (;;) {
        char c = *lx->p;
        if (c == '\n') {
            lx->line++;
            lx->p++;
        } else if (c == ' ' || c == '\t' || c == '\r') {
            lx->p++;
        } else if (c == '#') {
            while (*lx->p && *lx->p != '\n')
                lx->p++;
        } else {
            break;
        }
    }
    const char *start = lx->p;
    char c = *lx->p;
    if (!c)
        return make(lx, T_EOF, start);
    lx->p++;
    if (is_digit(c)) {
        int64_t v = c - '0';
        while (is_digit(*lx->p))
            v = v * 10 + (*lx->p++ - '0');
        Token t = make(lx, T_NUM, start);
        t.num = v;
        return t;
    }
    if (is_alpha(c)) {
        while (is_alpha(*lx->p) || is_digit(*lx->p))
            lx->p++;
        size_t n = (size_t)(lx->p - start);
        for (size_t i = 0; i < sizeof KEYWORDS / sizeof KEYWORDS[0]; i++)
            if (strlen(KEYWORDS[i].word) == n && memcmp(KEYWORDS[i].word, start, n) == 0)
                return make(lx, KEYWORDS[i].kind, start);
        return make(lx, T_IDENT, start);
    }
    switch (c) {
    case '+': return make(lx, T_PLUS, start);
    case '-': return make(lx, T_MINUS, start);
    case '*': return make(lx, T_STAR, start);
    case '/': return make(lx, T_SLASH, start);
    case '%': return make(lx, T_PERCENT, start);
    case '(': return make(lx, T_LPAREN, start);
    case ')': return make(lx, T_RPAREN, start);
    case '{': return make(lx, T_LBRACE, start);
    case '}': return make(lx, T_RBRACE, start);
    case ';': return make(lx, T_SEMI, start);
    case '<':
        if (*lx->p == '=') {
            lx->p++;
            return make(lx, T_LE, start);
        }
        return make(lx, T_LT, start);
    case '>':
        if (*lx->p == '=') {
            lx->p++;
            return make(lx, T_GE, start);
        }
        return make(lx, T_GT, start);
    case '=':
        if (*lx->p == '=') {
            lx->p++;
            return make(lx, T_EQ, start);
        }
        return make(lx, T_ASSIGN, start);
    case '!':
        if (*lx->p == '=') {
            lx->p++;
            return make(lx, T_NE, start);
        }
        /* fall through */
    default:
        return make(lx, T_ERROR, start);
    }
}

static Token lex_peek(Lexer *lx) {
    if (!lx->has_peeked) {
        lx->peeked = lex_next(lx);
        lx->has_peeked = 1;
    }
    return lx->peeked;
}

/* ---- AST ---------------------------------------------------------------------------------- */

typedef enum { N_NUM, N_VAR, N_BINARY, N_NEG, N_ASSIGN, N_LET, N_IF, N_WHILE, N_PRINT, N_BLOCK } NodeKind;

typedef struct Node Node;
struct Node {
    NodeKind kind;
    uint32_t line;
    union {
        int64_t num;
        struct {
            const char *name;
            uint32_t len;
            Node *value;
        } var;
        struct {
            TokenKind op;
            Node *left, *right;
        } binary;
        struct {
            Node *cond, *then, *otherwise;
        } branch;
        struct {
            Node **items;
            uint32_t count;
        } block;
        Node *operand;
    } as;
};

typedef struct {
    Lexer lx;
    Arena *arena;
    const char *error;
    uint32_t error_line;
} Parser;

static Node *new_node(Parser *p, NodeKind kind, uint32_t line) {
    Node *n = (Node *)arena_alloc(p->arena, sizeof(Node));
    memset(n, 0, sizeof *n);
    n->kind = kind;
    n->line = line;
    return n;
}

static void fail(Parser *p, const char *msg, uint32_t line) {
    if (!p->error) {
        p->error = msg;
        p->error_line = line;
    }
}

static bool_t expect(Parser *p, TokenKind kind, const char *msg) {
    Token t = lex_next(&p->lx);
    if (t.kind != kind) {
        fail(p, msg, t.line);
        return 0;
    }
    return 1;
}

static Node *parse_expr(Parser *p);
static Node *parse_stmt(Parser *p);

static Node *parse_primary(Parser *p) {
    Token t = lex_next(&p->lx);
    switch (t.kind) {
    case T_NUM: {
        Node *n = new_node(p, N_NUM, t.line);
        n->as.num = t.num;
        return n;
    }
    case T_IDENT: {
        Node *n = new_node(p, N_VAR, t.line);
        n->as.var.name = t.start;
        n->as.var.len = t.len;
        return n;
    }
    case T_MINUS: {
        Node *n = new_node(p, N_NEG, t.line);
        n->as.operand = parse_primary(p);
        return n;
    }
    case T_LPAREN: {
        Node *n = parse_expr(p);
        expect(p, T_RPAREN, "expected ')'");
        return n;
    }
    default:
        fail(p, "expected an expression", t.line);
        return new_node(p, N_NUM, t.line);
    }
}

static int precedence(TokenKind k) {
    switch (k) {
    case T_STAR:
    case T_SLASH:
    case T_PERCENT:
        return 5;
    case T_PLUS:
    case T_MINUS:
        return 4;
    case T_LT:
    case T_LE:
    case T_GT:
    case T_GE:
        return 3;
    case T_EQ:
    case T_NE:
        return 2;
    default:
        return -1;
    }
}

static Node *parse_binary(Parser *p, int min_prec) {
    Node *left = parse_primary(p);
    for (;;) {
        Token op = lex_peek(&p->lx);
        int prec = precedence(op.kind);
        if (prec < min_prec)
            return left;
        lex_next(&p->lx);
        Node *right = parse_binary(p, prec + 1);
        Node *n = new_node(p, N_BINARY, op.line);
        n->as.binary.op = op.kind;
        n->as.binary.left = left;
        n->as.binary.right = right;
        left = n;
    }
}

static Node *parse_expr(Parser *p) {
    Node *left = parse_binary(p, 0);
    if (lex_peek(&p->lx).kind == T_ASSIGN && left->kind == N_VAR) {
        Token t = lex_next(&p->lx);
        Node *n = new_node(p, N_ASSIGN, t.line);
        n->as.var.name = left->as.var.name;
        n->as.var.len = left->as.var.len;
        n->as.var.value = parse_expr(p);
        return n;
    }
    return left;
}

static Node *parse_block(Parser *p) {
    Token open = lex_peek(&p->lx);
    expect(p, T_LBRACE, "expected '{'");
    Node *n = new_node(p, N_BLOCK, open.line);
    uint32_t cap = 8;
    n->as.block.items = (Node **)arena_alloc(p->arena, sizeof(Node *) * cap);
    while (lex_peek(&p->lx).kind != T_RBRACE && lex_peek(&p->lx).kind != T_EOF && !p->error) {
        if (n->as.block.count == cap) {
            Node **more = (Node **)arena_alloc(p->arena, sizeof(Node *) * cap * 2);
            memcpy(more, n->as.block.items, sizeof(Node *) * cap);
            n->as.block.items = more;
            cap *= 2;
        }
        n->as.block.items[n->as.block.count++] = parse_stmt(p);
    }
    expect(p, T_RBRACE, "expected '}'");
    return n;
}

static Node *parse_stmt(Parser *p) {
    Token t = lex_peek(&p->lx);
    Node *n;
    switch (t.kind) {
    case T_LET: {
        lex_next(&p->lx);
        Token name = lex_next(&p->lx);
        if (name.kind != T_IDENT)
            fail(p, "expected a name after let", name.line);
        n = new_node(p, N_LET, t.line);
        n->as.var.name = name.start;
        n->as.var.len = name.len;
        expect(p, T_ASSIGN, "expected '='");
        n->as.var.value = parse_expr(p);
        expect(p, T_SEMI, "expected ';'");
        return n;
    }
    case T_IF:
        lex_next(&p->lx);
        n = new_node(p, N_IF, t.line);
        n->as.branch.cond = parse_expr(p);
        n->as.branch.then = parse_block(p);
        if (lex_peek(&p->lx).kind == T_ELSE) {
            lex_next(&p->lx);
            n->as.branch.otherwise = lex_peek(&p->lx).kind == T_IF ? parse_stmt(p) : parse_block(p);
        }
        return n;
    case T_WHILE:
        lex_next(&p->lx);
        n = new_node(p, N_WHILE, t.line);
        n->as.branch.cond = parse_expr(p);
        n->as.branch.then = parse_block(p);
        return n;
    case T_PRINT:
        lex_next(&p->lx);
        n = new_node(p, N_PRINT, t.line);
        n->as.operand = parse_expr(p);
        expect(p, T_SEMI, "expected ';'");
        return n;
    case T_LBRACE:
        return parse_block(p);
    default:
        n = parse_expr(p);
        expect(p, T_SEMI, "expected ';'");
        return n;
    }
}

/* ---- code: a stack machine ---------------------------------------------------------------- */

typedef enum {
    OP_PUSH, OP_LOAD, OP_STORE, OP_POP, OP_ADD, OP_SUB, OP_MUL, OP_DIV, OP_MOD, OP_NEG,
    OP_LT, OP_LE, OP_GT, OP_GE, OP_EQ, OP_NE, OP_JUMP, OP_JUMP_IF_FALSE, OP_PRINT, OP_HALT
} Op;

typedef struct {
    uint8_t op;
    uint8_t pad[3];
    int32_t arg;
} Insn;

typedef struct {
    Insn *code;
    uint32_t len, cap;
    Map slots;
    uint32_t nslots;
    Arena *arena;
} Compiler;

static uint32_t emit(Compiler *c, Op op, int32_t arg) {
    if (c->len == c->cap) {
        c->cap = c->cap ? c->cap * 2 : 64;
        c->code = (Insn *)realloc(c->code, sizeof(Insn) * c->cap);
    }
    Insn in = {(uint8_t)op, {0, 0, 0}, arg};
    c->code[c->len] = in;
    return c->len++;
}

static int32_t slot_of(Compiler *c, const char *name, uint32_t len, bool_t create) {
    int64_t v;
    if (map_get(&c->slots, name, len, &v))
        return (int32_t)v;
    if (!create)
        return -1;
    *map_put(&c->slots, c->arena, name, len) = c->nslots;
    return (int32_t)c->nslots++;
}

static const Op BINARY_OPS[][2] = {
    {T_PLUS, OP_ADD}, {T_MINUS, OP_SUB}, {T_STAR, OP_MUL}, {T_SLASH, OP_DIV}, {T_PERCENT, OP_MOD},
    {T_LT, OP_LT}, {T_LE, OP_LE}, {T_GT, OP_GT}, {T_GE, OP_GE}, {T_EQ, OP_EQ}, {T_NE, OP_NE},
};

static void compile(Compiler *c, Node *n) {
    switch (n->kind) {
    case N_NUM:
        emit(c, OP_PUSH, (int32_t)n->as.num);
        break;
    case N_VAR:
        emit(c, OP_LOAD, slot_of(c, n->as.var.name, n->as.var.len, 0));
        break;
    case N_NEG:
        compile(c, n->as.operand);
        emit(c, OP_NEG, 0);
        break;
    case N_BINARY: {
        compile(c, n->as.binary.left);
        compile(c, n->as.binary.right);
        for (size_t i = 0; i < sizeof BINARY_OPS / sizeof BINARY_OPS[0]; i++)
            if (BINARY_OPS[i][0] == (Op)n->as.binary.op)
                emit(c, BINARY_OPS[i][1], 0);
        break;
    }
    case N_ASSIGN:
    case N_LET: {
        compile(c, n->as.var.value);
        int32_t s = slot_of(c, n->as.var.name, n->as.var.len, n->kind == N_LET);
        emit(c, OP_STORE, s);
        if (n->kind == N_ASSIGN)
            emit(c, OP_LOAD, s);
        break;
    }
    case N_IF: {
        compile(c, n->as.branch.cond);
        uint32_t skip = emit(c, OP_JUMP_IF_FALSE, 0);
        compile(c, n->as.branch.then);
        if (n->as.branch.otherwise) {
            uint32_t end = emit(c, OP_JUMP, 0);
            c->code[skip].arg = (int32_t)c->len;
            compile(c, n->as.branch.otherwise);
            c->code[end].arg = (int32_t)c->len;
        } else {
            c->code[skip].arg = (int32_t)c->len;
        }
        break;
    }
    case N_WHILE: {
        uint32_t top = c->len;
        compile(c, n->as.branch.cond);
        uint32_t exit = emit(c, OP_JUMP_IF_FALSE, 0);
        compile(c, n->as.branch.then);
        emit(c, OP_JUMP, (int32_t)top);
        c->code[exit].arg = (int32_t)c->len;
        break;
    }
    case N_PRINT:
        compile(c, n->as.operand);
        emit(c, OP_PRINT, 0);
        break;
    case N_BLOCK:
        for (uint32_t i = 0; i < n->as.block.count; i++) {
            Node *item = n->as.block.items[i];
            compile(c, item);
            if (item->kind == N_NUM || item->kind == N_VAR || item->kind == N_BINARY ||
                item->kind == N_NEG || item->kind == N_ASSIGN)
                emit(c, OP_POP, 0);
        }
        break;
    }
}

/* ---- the interpreter ---------------------------------------------------------------------- */

typedef struct {
    int64_t *stack;
    int64_t *slots;
    uint64_t steps;
    char out[4096];
    size_t outlen;
} Machine;

static int run(Machine *m, const Insn *code, uint64_t budget) {
    int64_t *sp = m->stack;
    uint32_t pc = 0;
    for (m->steps = 0; m->steps < budget; m->steps++) {
        Insn in = code[pc++];
        int64_t b;
        switch ((Op)in.op) {
        case OP_PUSH: *sp++ = in.arg; break;
        case OP_LOAD: *sp++ = m->slots[in.arg]; break;
        case OP_STORE: m->slots[in.arg] = *--sp; break;
        case OP_POP: --sp; break;
        case OP_ADD: b = *--sp; sp[-1] += b; break;
        case OP_SUB: b = *--sp; sp[-1] -= b; break;
        case OP_MUL: b = *--sp; sp[-1] *= b; break;
        case OP_DIV: b = *--sp; sp[-1] = b ? sp[-1] / b : 0; break;
        case OP_MOD: b = *--sp; sp[-1] = b ? sp[-1] % b : 0; break;
        case OP_NEG: sp[-1] = -sp[-1]; break;
        case OP_LT: b = *--sp; sp[-1] = sp[-1] < b; break;
        case OP_LE: b = *--sp; sp[-1] = sp[-1] <= b; break;
        case OP_GT: b = *--sp; sp[-1] = sp[-1] > b; break;
        case OP_GE: b = *--sp; sp[-1] = sp[-1] >= b; break;
        case OP_EQ: b = *--sp; sp[-1] = sp[-1] == b; break;
        case OP_NE: b = *--sp; sp[-1] = sp[-1] != b; break;
        case OP_JUMP: pc = (uint32_t)in.arg; break;
        case OP_JUMP_IF_FALSE:
            if (!*--sp)
                pc = (uint32_t)in.arg;
            break;
        case OP_PRINT: {
            int n = snprintf(m->out + m->outlen, sizeof m->out - m->outlen, "%ld\n", (long)*--sp);
            if (n > 0 && m->outlen + (size_t)n < sizeof m->out)
                m->outlen += (size_t)n;
            break;
        }
        case OP_HALT:
            return 0;
        default:
            return -1;
        }
    }
    return 1; /* out of steps */
}

/* ---- a binary heap of (priority, value), and a merge sort --------------------------------- */

typedef struct {
    int64_t priority;
    uint32_t value;
} Entry;

typedef struct {
    Entry *items;
    size_t len, cap;
} Heap;

static void heap_swap(Entry *a, Entry *b) {
    Entry t = *a;
    *a = *b;
    *b = t;
}

static void heap_push(Heap *h, int64_t priority, uint32_t value) {
    if (h->len == h->cap) {
        h->cap = h->cap ? h->cap * 2 : 16;
        h->items = (Entry *)realloc(h->items, sizeof(Entry) * h->cap);
    }
    size_t i = h->len++;
    h->items[i].priority = priority;
    h->items[i].value = value;
    while (i > 0) {
        size_t parent = (i - 1) / 2;
        if (h->items[parent].priority <= h->items[i].priority)
            break;
        heap_swap(&h->items[parent], &h->items[i]);
        i = parent;
    }
}

static bool_t heap_pop(Heap *h, Entry *out) {
    if (!h->len)
        return 0;
    *out = h->items[0];
    h->items[0] = h->items[--h->len];
    size_t i = 0;
    for (;;) {
        size_t l = 2 * i + 1, r = l + 1, best = i;
        if (l < h->len && h->items[l].priority < h->items[best].priority)
            best = l;
        if (r < h->len && h->items[r].priority < h->items[best].priority)
            best = r;
        if (best == i)
            break;
        heap_swap(&h->items[i], &h->items[best]);
        i = best;
    }
    return 1;
}

typedef int (*Compare)(const void *, const void *);

static void merge_sort(uint8_t *base, uint8_t *tmp, size_t n, size_t size, Compare cmp) {
    if (n < 2)
        return;
    size_t half = n / 2;
    merge_sort(base, tmp, half, size, cmp);
    merge_sort(base + half * size, tmp, n - half, size, cmp);
    size_t i = 0, j = half, k = 0;
    while (i < half && j < n) {
        if (cmp(base + j * size, base + i * size) < 0)
            memcpy(tmp + k++ * size, base + j++ * size, size);
        else
            memcpy(tmp + k++ * size, base + i++ * size, size);
    }
    while (i < half)
        memcpy(tmp + k++ * size, base + i++ * size, size);
    while (j < n)
        memcpy(tmp + k++ * size, base + j++ * size, size);
    memcpy(base, tmp, n * size);
}

static int compare_entries(const void *a, const void *b) {
    const Entry *x = (const Entry *)a, *y = (const Entry *)b;
    if (x->priority != y->priority)
        return x->priority < y->priority ? -1 : 1;
    return (x->value > y->value) - (x->value < y->value);
}

/* ---- main --------------------------------------------------------------------------------- */

static const char *PROGRAM =
    "let n = 30; let a = 0; let b = 1; let i = 0;\n"
    "while i < n { let t = a + b; a = b; b = t; i = i + 1; }\n"
    "print a;\n"
    "let primes = 0; let k = 2;\n"
    "while k < 2000 {\n"
    "  let d = 2; let prime = 1;\n"
    "  while d * d <= k { if k % d == 0 { prime = 0; } d = d + 1; }\n"
    "  primes = primes + prime; k = k + 1;\n"
    "}\n"
    "print primes;\n";

int main(void) {
    Arena arena = {0, 0};
    Parser p;
    memset(&p, 0, sizeof p);
    p.lx.src = p.lx.p = PROGRAM;
    p.lx.line = 1;
    p.arena = &arena;
    Node *top = new_node(&p, N_BLOCK, 1);
    uint32_t cap = 0;
    while (lex_peek(&p.lx).kind != T_EOF && !p.error) {
        if (top->as.block.count == cap) {
            uint32_t more = cap ? cap * 2 : 16;
            Node **items = (Node **)arena_alloc(&arena, sizeof(Node *) * more);
            if (cap)
                memcpy(items, top->as.block.items, sizeof(Node *) * cap);
            top->as.block.items = items;
            cap = more;
        }
        top->as.block.items[top->as.block.count++] = parse_stmt(&p);
    }
    if (p.error) {
        printf("line %u: %s\n", p.error_line, p.error);
        return 1;
    }
    Compiler c;
    memset(&c, 0, sizeof c);
    c.arena = &arena;
    compile(&c, top);
    emit(&c, OP_HALT, 0);

    Machine m;
    memset(&m, 0, sizeof m);
    int64_t stack[256], slots[64];
    m.stack = stack;
    m.slots = slots;
    int status = run(&m, c.code, (uint64_t)1 << 32);
    printf("%.*s(%lu steps, status %d)\n", (int)m.outlen, m.out, (unsigned long)m.steps, status);

    Heap h = {0, 0, 0};
    uint32_t x = 12345;
    for (uint32_t i = 0; i < 1000; i++) {
        x = x * 1103515245u + 12345u;
        heap_push(&h, (int64_t)(x >> 16) % 1000, i);
    }
    Entry sorted[1000], tmp[1000];
    size_t n = 0;
    while (heap_pop(&h, &sorted[n]))
        n++;
    merge_sort((uint8_t *)sorted, (uint8_t *)tmp, n, sizeof(Entry), compare_entries);
    for (size_t i = 1; i < n; i++)
        if (compare_entries(&sorted[i - 1], &sorted[i]) > 0)
            abort();
    printf("heap: %lu entries, first %ld, last %ld\n", (unsigned long)n, (long)sorted[0].priority,
           (long)sorted[n - 1].priority);

    free(h.items);
    free(c.code);
    free(c.slots.slots);
    arena_free(&arena);
    return 0;
}
