"""byterunner-dwarf: DWARF debugging information, read with byterunner.

- `sections(data)`: an ELF64 file's sections, by name.
- `schema(sections)`: a byterunner schema for .debug_info: units, DIEs, attributes, references
  and children.
- `Types(data)`: the C types in the DWARF, as byterunner schemas (`cache=True` keeps what it
  reads on disk, keyed by `build_id(data)`).
- `lines(data)`: every row of the line tables (.debug_line), as numpy arrays, with `lookup`.
"""

from .info import ATTRS, TAGS, Types, build_id, schema, sections
from .line import Lines, lines
from .line import schema as line_schema
from .version import __version__  # noqa: F401

__all__ = ["ATTRS", "TAGS", "Lines", "Types", "build_id", "line_schema", "lines", "schema", "sections"]
