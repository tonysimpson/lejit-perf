"""The contract between generated programs and brvm (vm/brvm.h). Keep the two in step."""

# Context slots, read by CTX and written by CTXW. Slots 6-8 and 11-15 are unused.
CTX_DATA = 0  # reads as 0: regions are addressed by offset
CTX_LEN = 1  # file mode: the data's length in bytes; live mode: the file image's length, if given
CTX_OUT = 2  # reads as 0
CTX_CAP = 3  # capacity of the output, in rows
CTX_NROWS = 4  # out: rows produced (set even on a capacity error, so the caller can resize)
CTX_ERROR = 5  # out: whole-query error code, 0 if none
CTX_ADDR = 6  # out (write only): the address of a failed read that stopped the query
CTX_BASE = 9  # live mode: where a file image starts (data offsets are relative to it)
CTX_SCRATCH = 10  # reads as 0
CTX_PARAMS = 16  # parameters 0..15; parameter 0 is the root address
CTX_NPARAMS = 16

PAGE = 4096  # the page size of a Target's cache

LEB_MAX = 10  # longest LEB128 accepted (enough for 64 bits)

# Error codes: whole-query (CTX_ERROR) or per row (the row's status byte).
OK = 0
E_FAULT = 1  # read outside the data, or of unreadable target memory
E_CAPACITY = 2  # output too small; CTX_NROWS holds the rows needed (for a Seq, more than
# the capacity, as the total is not known)
E_CASE = 3  # a path went through a Switch case that `on` did not select
E_INDEX = 4  # index past the end of an array or sequence
E_KEY = 5  # a Lookup found no element with that key
E_BUDGET = 6  # the query took more steps than Parser's max_steps (always the whole query)
E_SIZE = 9  # a Switch with no default matched no case where its size was needed (to step past it)
# (7 is brvm's E_INTERNAL, raised as RuntimeError; 8, E_CANCELLED, comes back only with the
# exception a signal handler raised, which is raised instead)
E_EMPTY = 255  # not an error: an outer element of a nested query with no inner rows

# Rows: byte 0 is the status. In a nested query byte 1 is the level: 0 for a row of the innermost
# loop, j + 1 for a row standing for an element of outer loop j (failed, or E_EMPTY). Then a u32
# index per outer loop (as many as are valid for the row's level), then the columns.

ERROR_NAMES = {
    E_FAULT: "read fault",
    E_CAPACITY: "output capacity",
    E_CASE: "wrong Switch case",
    E_INDEX: "index out of range",
    E_KEY: "key not found",
    E_BUDGET: "step budget used up",
    E_SIZE: "size unknown: a Switch with no default matched none of its cases",
}

# Lookup tables in scratch memory, one region per lookup site:
#   +0 base + 1 of the sequence the table was built for (0 = none; reset at each run)
#   +8 entries written, +16 end, +24 count (the rest of the sequence's identity)
#   +32 nonzero if building stopped at an element that couldn't be read
#   +40 where a carried cursor starts (an Each's own data), also part of the identity
#   +64 table: key -> (element address + 1, 0 = absent; the address of its pair, for an Each),
#       16 bytes per key, for keys below LOOKUP_KEYS
#   then the addresses of the entries written, so the next build can clear just those
LOOKUP_KEYS = 4096
LOOKUP_TABLE = 64
LOOKUP_WRITTEN = LOOKUP_TABLE + 16 * LOOKUP_KEYS
LOOKUP_SITE = LOOKUP_WRITTEN + 8 * LOOKUP_KEYS
