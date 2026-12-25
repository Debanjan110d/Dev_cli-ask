"""Collision-safe file generation in the current working directory."""

from __future__ import annotations

import errno
import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

from ask_cli.manifest import compute_text_sha256, record_generated_file

_SEQ_RE_TEMPLATE = r"^ask-{date_str}-(\d{{3,}})\.(?:md|txt)$"


class FileSaveError(Exception):
    """Raised when saving a generated answer file fails safely."""


@dataclass(frozen=True)
class SavedAnswer:
    """Metadata returned after saving an answer file to disk."""

    path: Path
    format_label: Literal["Markdown", "Plain text"]
    extension: Literal[".md", ".txt"]
    char_count: int
    byte_size: int
    sha256: str


def _next_sequence_number(directory: Path, date_str: str) -> int:
    pattern = re.compile(_SEQ_RE_TEMPLATE.format(date_str=re.escape(date_str)))
    highest = 0
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                match = pattern.match(entry.name)
                if match:
                    highest = max(highest, int(match.group(1)))
    except OSError:
        # Proceed from 1; exclusive creation ("x") still prevents overwriting.
        return 1
    return highest + 1


def save_answer_file(
    answer: str,
    extension: Literal[".md", ".txt"],
    *,
    directory: Path | None = None,
    date: datetime | None = None,
    manifest_path: Path | None = None,
    record_in_manifest: bool = True,
) -> SavedAnswer:
    """Write `answer` verbatim to a unique `ask-YYYYMMDD-NNN.<ext>` file in CWD.

    Uses exclusive creation mode (`"x"`) so existing files can never be overwritten
    even under concurrent CLI invocations.
    """
    target_dir = (directory or Path.cwd()).resolve()
    now = date or datetime.now()
    date_str = now.strftime("%Y%m%d")
    format_label: Literal["Markdown", "Plain text"] = (
        "Markdown" if extension == ".md" else "Plain text"
    )
    encoded = answer.encode("utf-8")
    char_count = len(answer)
    sha256 = compute_text_sha256(answer)

    seq = _next_sequence_number(target_dir, date_str)
    max_attempts = 1000
    for _ in range(max_attempts):
        filename = f"ask-{date_str}-{seq:03d}{extension}"
        candidate = target_dir / filename
        try:
            # Exclusive create avoids race conditions and guarantees no overwrites.
            with candidate.open("xb") as fh:
                fh.write(encoded)
        except FileExistsError:
            seq += 1
            continue
        except PermissionError as exc:
            raise FileSaveError(
                f"Permission denied while writing to {target_dir}."
            ) from exc
        except OSError as exc:
            if exc.errno == errno.ENOSPC:
                raise FileSaveError("Disk is full; unable to save answer file.") from exc
            raise FileSaveError(f"Could not write answer file: {exc.strerror or exc}.") from exc

        if record_in_manifest:
            try:
                record_generated_file(
                    candidate,
                    file_format=format_label,
                    sha256=sha256,
                    byte_size=len(encoded),
                    manifest_path=manifest_path,
                )
            except OSError:
                # File itself is already safely written; do not falsely fail the answer.
                pass

        return SavedAnswer(
            path=candidate,
            format_label=format_label,
            extension=extension,
            char_count=char_count,
            byte_size=len(encoded),
            sha256=sha256,
        )

    raise FileSaveError("Could not allocate a unique filename in the current directory.")
