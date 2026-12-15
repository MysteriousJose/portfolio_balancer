"""Line-based edits to portfolio.yaml that preserve comments and layout.

PyYAML round-trips values but drops comments and reflows the file, so
`pb buy` records purchases by editing the relevant lines of portfolio.yaml
directly instead of re-dumping it. The supported shape mirrors the
config.py validator: a top-level ``portfolio:`` mapping holding a
block-style ``positions:`` (or ``holdings:`` alias) block of
``TICKER: shares`` lines and an optional ``cash:`` scalar. Anything the
line editor cannot handle safely (inline flow mappings, duplicate
section-level keys, malformed entry lines, missing portfolio section)
raises PortfolioEditError rather than
risking a silent rewrite. Shares are written with three decimal places
(matching the repo's example config); cash is written as a rounded dollar
amount with trailing zeros trimmed.

These are the only edits in the project that rewrite a user's
``portfolio.yaml``, so the write itself is atomic and leaves a rolling
``.bak`` behind — see :func:`_write_atomically`.
"""

from __future__ import annotations

import os
import re
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path


class PortfolioEditError(Exception):
    """Raised when portfolio.yaml cannot be edited without risking damage."""


@dataclass(frozen=True)
class PurchaseEdit:
    """Summary of what record_purchase wrote, for the CLI confirmation."""

    ticker: str
    shares_added: float
    previous_shares: float
    new_shares: float
    # None when the file has no cash line (cash is left alone); otherwise
    # the cash balance before and after the purchase.
    previous_cash: float | None
    new_cash: float | None


# YAML-ish number scalar: integers, decimals, and exponent forms. Kept
# non-capturing so the patterns embedding it keep stable group indices.
_NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
# A section header may carry trailing whitespace and/or a comment; any
# other trailing content (e.g. 'portfolio: {}') is unsupported syntax.
_PORTFOLIO_KEY = re.compile(r"^portfolio:(?:[ \t]*(?:#.*)?)?$")
_POSITIONS_KEY = re.compile(r"^(\s+)(positions|holdings):(.*)$")
_CASH_LINE = re.compile(rf"^(\s+)cash\s*:\s*({_NUMBER})((?:\s|#).*)?$")
_POSITION_ENTRY = re.compile(
    rf"^(\s+)([^\s:#]+)\s*:\s*({_NUMBER})((?:\s|#).*)?$"
)


@dataclass(frozen=True)
class CashIncrementEdit:
    """Summary of what record_cash_increment wrote, for the CLI confirmation.

    Both fields are None when the file has no cash line (cash is left alone).
    """

    previous_cash: float | None
    new_cash: float | None


def record_purchase(
    path: Path,
    ticker: str,
    shares_added: float,
    *,
    cash_dollars: float,
) -> PurchaseEdit:
    """Add *shares_added* shares of *ticker* to the positions in *path*.

    Edits the file line-by-line so comments and formatting survive. The
    ticker's position line gets ``previous_shares + shares_added`` rounded
    to three decimals; when the ticker has no line yet, one is appended to
    the positions block (creating the block itself when absent). When a
    ``cash:`` line exists, ``cash_dollars`` is subtracted from it — an
    insufficient cash balance is an error, so the file never records a
    negative cash balance the config validator would reject. With no cash
    line, cash is left alone.

    Raises PortfolioEditError with an actionable message on any problem;
    the file is only written once every edit has been validated.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise PortfolioEditError(f"Cannot read {path} for editing: {exc}") from exc

    lines = text.splitlines(keepends=True)
    section_start, section_end = _find_portfolio_section(lines, path)
    section_indent = _section_indent(lines, section_start, section_end)
    if section_indent is None:
        raise PortfolioEditError(
            f"{path}: 'portfolio' section is empty; nothing to edit"
        )
    _reject_duplicate_section_keys(lines, section_start, section_end, section_indent, path)

    block = _find_positions_block(lines, section_start, section_end, section_indent, path)
    previous_shares = block.entry_values.get(ticker, 0.0)
    new_shares = round(previous_shares + shares_added, 3)

    cash = _find_cash_line(lines, section_start, section_end, section_indent, path)
    previous_cash: float | None = None
    new_cash: float | None = None
    if cash is not None:
        previous_cash = cash.value
        new_cash = round(previous_cash - cash_dollars, 2)
        if new_cash < 0:
            raise PortfolioEditError(
                f"{path}: 'cash' is {previous_cash:g} but the purchase costs "
                f"{cash_dollars:g}; update the cash line before recording this change"
            )

    # All edits validated: apply them. The cash rewrite must come first:
    # replacing a line in place never shifts indices, whereas inserting a
    # position line below a cash line would move cash.index.
    if cash is not None:
        lines[cash.index] = (
            f"{cash.indent}cash: {_format_dollars(new_cash)}{cash.tail}"
            f"{_line_ending(lines[cash.index])}"
        )

    if block.key_index is not None:
        if block.inline_expansion is not None:
            lines[block.key_index] = block.inline_expansion
        if ticker in block.entry_values:
            lines[block.entry_indices[ticker]] = _rewrite_entry(
                lines[block.entry_indices[ticker]], ticker, new_shares, path
            )
        else:
            insert_at = (
                max(block.entry_indices.values()) + 1
                if block.entry_indices
                else block.key_index + 1
            )
            ending = _line_ending(lines[block.key_index])
            _ensure_trailing_newline(lines, insert_at - 1)
            lines.insert(
                insert_at,
                f"{' ' * block.child_indent}{ticker}: {new_shares:.3f}{ending}",
            )
    else:
        insert_at = _positions_block_insertion_point(lines, section_start, section_end)
        indent = " " * section_indent
        ending = _line_ending(lines[section_start])
        _ensure_trailing_newline(lines, insert_at - 1)
        lines[insert_at:insert_at] = [
            f"{indent}positions:{ending}",
            f"{indent}  {ticker}: {new_shares:.3f}{ending}",
        ]

    _write_atomically(path, "".join(lines))

    return PurchaseEdit(
        ticker=ticker,
        shares_added=shares_added,
        previous_shares=previous_shares,
        new_shares=new_shares,
        previous_cash=previous_cash,
        new_cash=new_cash,
    )


def record_cash_increment(path: Path, dollars: float) -> CashIncrementEdit:
    """Add *dollars* to the ``cash:`` line in *path* (issue #22).

    Mirrors the cash half of record_purchase: the file is edited line-by-line
    so comments and formatting survive, the new value is
    ``previous + dollars`` rounded to two decimals, and a missing ``cash:``
    line leaves the file alone (reported as None/None). Any edit the line
    editor cannot handle safely — duplicate section keys, unsupported
    section shape, unreadable or unwritable file — raises
    PortfolioEditError before anything is written.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise PortfolioEditError(f"Cannot read {path} for editing: {exc}") from exc

    lines = text.splitlines(keepends=True)
    section_start, section_end = _find_portfolio_section(lines, path)
    section_indent = _section_indent(lines, section_start, section_end)
    if section_indent is None:
        raise PortfolioEditError(
            f"{path}: 'portfolio' section is empty; nothing to edit"
        )
    _reject_duplicate_section_keys(lines, section_start, section_end, section_indent, path)

    cash = _find_cash_line(lines, section_start, section_end, section_indent, path)
    if cash is None:
        # No cash line: leave the file alone entirely, like record_purchase.
        return CashIncrementEdit(previous_cash=None, new_cash=None)

    previous_cash = cash.value
    new_cash = round(previous_cash + dollars, 2)
    lines[cash.index] = (
        f"{cash.indent}cash: {_format_dollars(new_cash)}{cash.tail}"
        f"{_line_ending(lines[cash.index])}"
    )

    _write_atomically(path, "".join(lines))

    return CashIncrementEdit(previous_cash=previous_cash, new_cash=new_cash)


@dataclass(frozen=True)
class _PositionsBlock:
    """Parsed state of the positions/holdings block inside portfolio:.

    ``key_index`` is None when the file has no positions/holdings key at
    all (a cash-only plan); ``entry_indices``/``entry_values`` map each
    ticker to its line index and share count; ``inline_expansion`` is the
    replacement text for a ``positions: {}`` key that must become a block.
    """

    key_index: int | None
    child_indent: int
    entry_indices: dict[str, int]
    entry_values: dict[str, float]
    inline_expansion: str | None


@dataclass(frozen=True)
class _CashLine:
    """Parsed state of the optional section-level cash: line."""

    index: int
    indent: str
    value: float
    tail: str  # trailing whitespace and/or comment after the value


def _backup_path(path: Path) -> Path:
    """The rolling backup for *path*: ``portfolio.yaml`` → ``portfolio.yaml.bak``."""
    return path.with_name(f"{path.name}.bak")


def _write_atomically(path: Path, text: str) -> None:
    """Replace *path* with *text* so it is never left half-written.

    Two safety nets, because this is the only code path that rewrites the
    user's ``portfolio.yaml`` — and since the web UI reaches it over an
    unauthenticated localhost port, a truncated config is a real failure
    mode rather than a theoretical one:

    1. **A rolling ``.bak``** of the previous contents, written before the
       new one lands. One generation is enough to undo a bad edit; a
       timestamped trail is what version control is for. The backup is of
       the file as read at the start of this edit, which the line editor
       has already validated, so it is a known-good copy by construction.
    2. **A same-directory temp file**, flushed and fsync'd, then
       ``os.replace``'d over the target. ``os.replace`` is atomic within a
       filesystem, so a crash mid-write leaves either the old file or the
       new one — never a partial ``portfolio.yaml``.

    The target's permission bits are copied onto the temp file first, so
    the replace does not silently tighten them to ``mkstemp``'s 0600.

    Ordering matters: the backup is written before the temp file exists,
    so every failure path leaves the original config untouched.
    """
    try:
        previous = path.read_bytes()
    except FileNotFoundError:
        previous = None  # nothing to back up; the edit creates the file
    except OSError as exc:
        raise PortfolioEditError(
            f"Cannot read {path} to back it up: {exc}"
        ) from exc

    if previous is not None:
        try:
            backup = _backup_path(path)
            backup.write_bytes(previous)
            # Match the source's mode: a 0600 portfolio.yaml must not leak
            # its holdings through a world-readable .bak.
            os.chmod(backup, stat.S_IMODE(path.stat().st_mode))
        except OSError as exc:
            raise PortfolioEditError(
                f"Cannot write the backup of {path} to {_backup_path(path)}: {exc}"
            ) from exc

    temp_path: Path | None = None
    try:
        descriptor, temp_name = tempfile.mkstemp(
            dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp"
        )
        temp_path = Path(temp_name)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(temp_path, stat.S_IMODE(path.stat().st_mode))
        except OSError:
            pass  # permissions are a nicety; the atomic replace still matters
        os.replace(temp_path, path)
        temp_path = None
    except OSError as exc:
        raise PortfolioEditError(f"Cannot write {path}: {exc}") from exc
    finally:
        if temp_path is not None:
            # Failed before the replace landed: never leave debris behind.
            temp_path.unlink(missing_ok=True)


def _is_content_line(line: str) -> bool:
    """True when *line* carries a key or value (not blank, not a comment)."""
    stripped = line.strip()
    return bool(stripped) and not stripped.startswith("#")


def _find_portfolio_section(lines: list[str], path: Path) -> tuple[int, int]:
    """Return (start, end) line indices of the top-level 'portfolio:' block.

    The block runs until the next non-blank, non-comment line at column 0.
    """
    start: int | None = None
    for i, raw in enumerate(lines):
        if _PORTFOLIO_KEY.match(raw.rstrip("\r\n")):
            start = i
            break
    if start is None:
        raise PortfolioEditError(
            f"{path}: no top-level 'portfolio:' section to edit"
        )
    end = len(lines)
    for j in range(start + 1, len(lines)):
        line = lines[j]
        if not line[0].isspace() and _is_content_line(line):
            end = j
            break
    return start, end


def _section_indent(lines: list[str], start: int, end: int) -> int | None:
    """Smallest indent of the section's content lines (the key indent)."""
    indents = [
        len(line) - len(line.lstrip())
        for line in lines[start + 1 : end]
        if _is_content_line(line)
    ]
    return min(indents) if indents else None


def _reject_duplicate_section_keys(
    lines: list[str], start: int, end: int, section_indent: int, path: Path
) -> None:
    """Raise PortfolioEditError when 'positions'/'holdings' or 'cash' repeats.

    PyYAML keeps only the last duplicate mapping key on load, while the
    line editor locates and rewrites the first occurrence — so a file with
    two ``positions:`` keys (or two ``cash:`` lines) would have shares
    written to a dead block or cash decremented on the wrong line, with
    the error visible only on a later reload. Such files are rejected
    instead of silently mis-edited.
    """
    positions_count = 0
    cash_count = 0
    for i in range(start + 1, end):
        line = lines[i].rstrip("\r\n")
        key = _POSITIONS_KEY.match(line)
        if key and len(key.group(1)) == section_indent:
            positions_count += 1
        cash = _CASH_LINE.match(line)
        if cash and len(cash.group(1)) == section_indent:
            cash_count += 1
    if positions_count > 1:
        raise PortfolioEditError(
            f"{path}: 'positions'/'holdings' appears {positions_count} times "
            "in the 'portfolio' section — remove the duplicates before "
            "recording this buy"
        )
    if cash_count > 1:
        raise PortfolioEditError(
            f"{path}: 'cash' appears {cash_count} times in the 'portfolio' "
            "section — remove the duplicates before recording this change"
        )


def _find_positions_block(
    lines: list[str],
    start: int,
    end: int,
    section_indent: int,
    path: Path,
) -> _PositionsBlock:
    """Locate the section-level positions/holdings key and its entries.

    Only block style is supported: ``positions:`` alone (or ``positions:
    {}``, expanded into a block) followed by deeper-indented
    ``TICKER: shares`` lines. Inline non-empty flow mappings and malformed
    entry lines raise PortfolioEditError instead of being rewritten.
    """
    key_index: int | None = None
    key_match = None
    for i in range(start + 1, end):
        line = lines[i].rstrip("\r\n")
        match = _POSITIONS_KEY.match(line)
        if match and len(match.group(1)) == section_indent:
            key_index = i
            key_match = match
            break

    if key_index is None or key_match is None:
        return _PositionsBlock(None, section_indent + 2, {}, {}, None)

    match = key_match
    inline = match.group(3).strip()
    ending = _line_ending(lines[key_index])
    inline_expansion: str | None = None
    if inline.startswith("#"):
        # A header comment (e.g. 'positions:  # current holdings') is block
        # style; the header line is left untouched.
        pass
    elif inline:
        code = inline.split("#")[0].strip()
        if code != "{}":
            raise PortfolioEditError(
                f"{path}: cannot edit inline 'positions: {inline}' — use block "
                "style (one 'TICKER: shares' line per entry)"
            )
        comment = inline[len(code) :].strip()
        inline_expansion = (
            f"{' ' * section_indent}{match.group(2)}:"
            f"{f'  {comment}' if comment else ''}{ending}"
        )

    entry_indices: dict[str, int] = {}
    entry_values: dict[str, float] = {}
    child_indent = section_indent + 2
    seen_first_child = False
    for j in range(key_index + 1, end):
        line = lines[j].rstrip("\r\n")
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        if indent <= section_indent:
            break
        if line.strip().startswith("#"):
            continue
        entry = _POSITION_ENTRY.match(line)
        if entry is None:
            raise PortfolioEditError(
                f"{path}: cannot edit 'positions' entry on line {j + 1}: "
                f"{line.strip()!r} — expected 'TICKER: shares'"
            )
        if not seen_first_child:
            child_indent = indent
            seen_first_child = True
        ticker = _entry_ticker(entry.group(2), j + 1, path)
        if ticker in entry_indices:
            raise PortfolioEditError(
                f"{path}: ticker '{ticker}' appears more than once in positions"
            )
        entry_indices[ticker] = j
        entry_values[ticker] = float(entry.group(3))

    return _PositionsBlock(
        key_index, child_indent, entry_indices, entry_values, inline_expansion
    )


def _find_cash_line(
    lines: list[str],
    start: int,
    end: int,
    section_indent: int,
    path: Path,
) -> _CashLine | None:
    """Locate the section-level ``cash:`` scalar, if the file has one."""
    for i in range(start + 1, end):
        match = _CASH_LINE.match(lines[i].rstrip("\r\n"))
        if match and len(match.group(1)) == section_indent:
            return _CashLine(
                index=i,
                indent=match.group(1),
                value=float(match.group(2)),
                tail=match.group(3) or "",
            )
    return None


def _positions_block_insertion_point(
    lines: list[str], start: int, end: int
) -> int:
    """Index to insert a fresh positions block at: after the section's
    last content line, keeping any trailing comments with their keys."""
    insert_at = start + 1
    for i in range(start + 1, end):
        if _is_content_line(lines[i]):
            insert_at = i + 1
    return insert_at


def _entry_ticker(raw_key: str, line_number: int, path: Path) -> str:
    """Normalize a positions entry key, stripping one quoted layer.

    A hand-written entry like ``"VTI": 6.429`` is loaded by PyYAML — and
    therefore by config.py — as the plain ticker ``VTI``. Keying entries by
    the raw quoted text would let ``pb buy VTI`` miss the existing line and
    append a duplicate that silently replaces the prior balance on the next
    reload. An opening quote with no matching close (or a quote-only key)
    is rejected with PortfolioEditError instead of being rewritten.
    """
    quote = raw_key[:1]
    if quote in ("'", '"'):
        inner = raw_key[1:-1] if raw_key.endswith(quote) and len(raw_key) >= 2 else ""
        if not inner:
            raise PortfolioEditError(
                f"{path}: cannot edit positions entry on line {line_number}: "
                f"key {raw_key!r} has an unmatched quote — write the ticker "
                "unquoted (e.g. 'VTI: 6.429')"
            )
        return inner
    return raw_key


def _rewrite_entry(line: str, ticker: str, new_shares: float, path: Path) -> str:
    """Replace an entry line's share value, keeping its comment and ending."""
    match = _POSITION_ENTRY.match(line.rstrip("\r\n"))
    if match is None:
        # Callers only pass entry lines already matched in
        # _find_positions_block, so this branch guards against future
        # callers skipping that parse.
        raise PortfolioEditError(
            f"{path}: cannot rewrite positions entry line {line.strip()!r} — "
            "expected 'TICKER: shares'"
        )
    tail = match.group(4) or ""
    return f"{match.group(1)}{ticker}: {new_shares:.3f}{tail}{_line_ending(line)}"


def _line_ending(line: str) -> str:
    """The line's trailing newline characters, or '\\n' when absent."""
    stripped = line.rstrip("\r\n")
    return line[len(stripped) :] if line != stripped else "\n"


def _ensure_trailing_newline(lines: list[str], index: int) -> None:
    """Give lines[index] a trailing newline when it has none.

    Inserting after a final line that lacks a newline would otherwise
    merge the inserted text onto it.
    """
    if 0 <= index < len(lines) and not lines[index].endswith(("\n", "\r")):
        lines[index] += "\n"


def _format_dollars(value: float) -> str:
    """Money with at most two decimals and no trailing zeros: 1234.5, 750."""
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    # '0.00' and IEEE negative zero ('-0.00') both strip to nothing or '-0';
    # cash landing exactly on zero must never read as '-0' in the file.
    return "0" if text in ("", "-0") else text
