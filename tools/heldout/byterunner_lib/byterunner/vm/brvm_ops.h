/* The instruction set: one line per op, the only definition of each. Included with X defined.
 *
 * An instruction is 16 bytes: u8 op, u8 fl, u16 x, u32 a, u32 b, u32 c (little-endian).
 * Operand kinds, for x, a, b and c:
 *   N  unused (must be 0)        R  a register (< nregs)       K  an immediate (b: int32,
 *   RK a register, or with FL_K an immediate (b only)          sign-extended to 64 bits)
 *   T  a jump target (< ninsns)  S  a context slot to read     W  a context slot to write
 * fl: bits 0-3 a width (1, 2, 4 or 8) where the op has one (FLAGS W); FL_BIG, FL_SIGNED and FL_K
 * where allowed (FLAGS B, G, K); every other bit must be 0.
 *
 *  name     x   a   b   c   flags  what it does */
/* clang-format off */
#define BRVM_OPS(X)                                                                                \
    X(HALT, N, N, K, N, 0)       /* stop; b nonzero: error = b */                                  \
    X(JA, N, N, N, T, 0)         /* goto c */                                                      \
    X(MOV, R, N, RK, N, K)       /* x = b */                                                       \
    X(MOVK, R, K, K, N, 0)       /* x = a | b << 32 */                                             \
    X(ADD, R, R, RK, N, K)       /* x = a + b */                                                   \
    X(SUB, R, R, RK, N, K)       /* x = a - b */                                                   \
    X(MUL, R, R, RK, N, K)       /* x = a * b */                                                   \
    X(DIV, R, R, RK, N, K)       /* x = a / b (unsigned; 0 if b is 0) */                           \
    X(AND, R, R, RK, N, K)       /* x = a & b */                                                   \
    X(OR, R, R, RK, N, K)        /* x = a | b */                                                   \
    X(XOR, R, R, RK, N, K)       /* x = a ^ b */                                                   \
    X(LSH, R, R, RK, N, K)       /* x = a << (b & 63) */                                           \
    X(RSH, R, R, RK, N, K)       /* x = a >> (b & 63) */                                           \
    X(ARSH, R, R, RK, N, K)      /* x = (signed) a >> (b & 63) */                                  \
    X(SETEQ, R, R, RK, N, K)     /* x = a == b; and the other comparisons (unsigned) */            \
    X(SETNE, R, R, RK, N, K)                                                                       \
    X(SETLT, R, R, RK, N, K)                                                                       \
    X(SETLE, R, R, RK, N, K)                                                                       \
    X(SETGT, R, R, RK, N, K)                                                                       \
    X(SETGE, R, R, RK, N, K)                                                                       \
    X(JEQ, N, R, RK, T, K)       /* if a == b goto c; and the others (unsigned) */                 \
    X(JNE, N, R, RK, T, K)                                                                         \
    X(JLT, N, R, RK, T, K)                                                                         \
    X(JLE, N, R, RK, T, K)                                                                         \
    X(JGT, N, R, RK, T, K)                                                                         \
    X(JGE, N, R, RK, T, K)                                                                         \
    X(JSET, N, R, RK, T, K)      /* if a & b goto c */                                             \
    X(CTX, R, S, N, N, 0)        /* x = context slot a */                                          \
    X(CTXW, N, W, R, N, 0)       /* context slot a = b (NROWS, ERROR) */                           \
    X(LD, R, R, K, T, WB)        /* x = the w bytes of data at a + b; unreadable: goto c */        \
    X(LDO, R, R, K, N, W)        /* x = the w bytes of output at a + b */                          \
    X(STO, R, R, K, N, W)        /* output at a + b = x (w bytes) */                               \
    X(STOK, N, R, K, K, W)       /* output at a + b = c (w bytes) */                               \
    X(LDS, R, R, K, N, W)        /* x = the w bytes of scratch at a + b */                         \
    X(STS, R, R, K, N, W)        /* scratch at a + b = x (w bytes) */                              \
    X(STSK, N, R, K, K, W)       /* scratch at a + b = c (w bytes) */                              \
    X(STRCPY, R, R, R, T, 0)     /* the C string at data a into output b, at most x bytes with    \
                                    its NUL; unreadable: goto c */                                 \
    X(MEMCPY, R, R, R, T, 0)     /* x bytes of data at a into output b; unreadable: goto c */      \
    X(STRSIZE, R, R, K, T, 0)    /* x = length of the C string at data a, its NUL included,       \
                                    within b bytes; none or unreadable: goto c */                  \
    X(LEBSIZE, R, R, K, T, 0)    /* x = length of the LEB128 at data a + b; bad: goto c */         \
    X(LEBVAL, R, R, K, N, G)     /* x = value of the LEB128 at data a + b (0 if bad) */            \
    X(LEB, R, R, K, T, G)        /* x = length of the LEB128 at data a + b, register x + 1 its    \
                                    value; bad: goto c */                                          \
    X(SWITCH, N, R, K, T, 0)     /* goto the target of the CASE (of the b after this one) whose   \
                                    key is a, else goto c */                                       \
    X(CASE, N, K, K, T, 0)       /* a SWITCH's entry: key a | b << 32, target c; keys strictly    \
                                    increasing; never run, nor jumped to */
/* clang-format on */
