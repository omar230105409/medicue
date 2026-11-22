"""Turn the pg_dump file db/mydb.sql into SQL that can run through a normal DB connection.

pg_dump writes a psql script. A few lines in it only make sense to psql, only exist on
PostgreSQL 17+, or assume the objects belong to a role called ``postgres``. This module
drops exactly those lines and keeps everything else (extensions, tables, the sequence and
its setval, constraints, indexes, foreign keys).

Dropped:
  * psql meta-commands: any line starting with a backslash (``\\restrict``, ``\\unrestrict``,
    and the ``\\.`` that ends a COPY block)
  * ``SET transaction_timeout = ...;`` (the setting only exists on PostgreSQL 17+)
  * ``SELECT pg_catalog.set_config('search_path', '', false);`` (it would empty the
    search_path for the rest of the Alembic connection, breaking the alembic_version update)
  * every ``ALTER ... OWNER TO ...;`` statement (the role may not exist on other machines)
  * ``COMMENT ON EXTENSION ...;`` (needs extension ownership, adds nothing to the schema)
  * ``COPY ... FROM stdin;`` ... ``\\.`` data blocks. The dump is schema-only, so they are
    empty. A COPY block that contains rows raises ``DumpFormatError`` instead of silently
    losing data.

The splitter assumes pg_dump output without function bodies (no dollar quoting): every
statement ends with ``;`` at the end of a line. It raises if that stops being true.
"""

from __future__ import annotations

import re
from pathlib import Path

DEFAULT_DUMP_PATH = Path(__file__).resolve().parent / "mydb.sql"

_TRANSACTION_TIMEOUT = re.compile(r"^SET\s+transaction_timeout\s*=.*;$", re.IGNORECASE)
_SEARCH_PATH_RESET = re.compile(
    r"^SELECT\s+pg_catalog\.set_config\(\s*'search_path'\s*,\s*''\s*,\s*false\s*\)\s*;$",
    re.IGNORECASE,
)
_OWNER_TO = re.compile(r"^ALTER\s+.+\s+OWNER\s+TO\s+.+;$", re.IGNORECASE)
_COMMENT_ON_EXTENSION = re.compile(r"^COMMENT\s+ON\s+EXTENSION\s", re.IGNORECASE)
_COPY_FROM_STDIN = re.compile(r"^COPY\s+.+\s+FROM\s+stdin;$", re.IGNORECASE)
_DOLLAR_QUOTE = re.compile(r"\$[A-Za-z_]*\$")


class DumpFormatError(ValueError):
    """The dump contains something this loader does not know how to handle safely."""


def clean_dump(raw: str) -> str:
    """Return the dump text with the psql-only / version-specific / owner lines removed."""
    out: list[str] = []
    in_copy = False
    for lineno, line in enumerate(raw.splitlines(), start=1):
        stripped = line.strip()

        if in_copy:
            if stripped == "\\.":
                in_copy = False
                continue
            raise DumpFormatError(
                f"line {lineno}: COPY block contains data; the loader only accepts a schema-only dump"
            )
        if _COPY_FROM_STDIN.match(stripped):
            in_copy = True
            continue

        if stripped.startswith("\\"):
            continue
        if _TRANSACTION_TIMEOUT.match(stripped):
            continue
        if _SEARCH_PATH_RESET.match(stripped):
            continue
        if _OWNER_TO.match(stripped):
            continue
        if _COMMENT_ON_EXTENSION.match(stripped):
            continue

        out.append(line)

    if in_copy:
        raise DumpFormatError("unterminated COPY block at end of dump")
    return "\n".join(out) + "\n"


def split_statements(sql: str) -> list[str]:
    """Split cleaned dump SQL into single statements (comments and blank lines removed)."""
    statements: list[str] = []
    current: list[str] = []
    for lineno, line in enumerate(sql.splitlines(), start=1):
        stripped = line.strip()
        if not current and (not stripped or stripped.startswith("--")):
            continue
        if _DOLLAR_QUOTE.search(line):
            raise DumpFormatError(f"line {lineno}: dollar-quoted bodies are not supported by this loader")
        current.append(line)
        if stripped.endswith(";"):
            statements.append("\n".join(current).strip())
            current = []
    if current:
        raise DumpFormatError("dump ends in the middle of a statement (missing ';')")
    return statements


def load_dump_statements(path: str | Path = DEFAULT_DUMP_PATH) -> list[str]:
    """Read the dump at ``path`` and return the executable statements, in order."""
    raw = Path(path).read_text(encoding="utf-8")
    return split_statements(clean_dump(raw))


def load_dump_sql(path: str | Path = DEFAULT_DUMP_PATH) -> str:
    """Read the dump at ``path`` and return it as one executable SQL script."""
    return "\n\n".join(load_dump_statements(path)) + "\n"
