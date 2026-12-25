"""Tests for answer detection, .md/.txt file creation, collisions, and manifest privacy."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from ask_cli.detector import detect_output_target
from ask_cli.file_manager import save_answer_file
from ask_cli.manifest import compute_file_sha256, load_manifest


def test_short_answer_stays_in_terminal():
    decision = detect_output_target("TCP is connection-oriented; UDP is connectionless.")
    assert decision.save_to_file is False
    assert decision.extension is None


def test_long_plain_text_creates_txt():
    answer = "\n\n".join(
        f"Paragraph {i}. " + ("Dynamic programming breaks problems into subproblems. " * 12)
        for i in range(10)
    )
    decision = detect_output_target(answer)
    assert decision.save_to_file is True
    assert decision.extension == ".txt"
    assert decision.format_label == "Plain text"


def test_complete_code_creates_md_even_when_short():
    code = """Here is a complete merge sort implementation:

```python
def merge_sort(arr):
    if len(arr) <= 1:
        return arr
    mid = len(arr) // 2
    left = merge_sort(arr[:mid])
    right = merge_sort(arr[mid:])
    result = []
    i = j = 0
    while i < len(left) and j < len(right):
        if left[i] <= right[j]:
            result.append(left[i])
            i += 1
        else:
            result.append(right[j])
            j += 1
    result.extend(left[i:])
    result.extend(right[j:])
    return result

if __name__ == "__main__":
    print(merge_sort([5, 2, 9, 1, 5, 6]))
```
"""
    decision = detect_output_target(code)
    assert decision.save_to_file is True
    assert decision.extension == ".md"
    assert decision.format_label == "Markdown"
    assert decision.reason == "complete_code"


def test_long_mixed_markdown_creates_md():
    answer = "# Overview\n\n" + ("Concept explanation sentence. " * 160) + "\n\n## Summary\n\n- A\n- B\n- C\n"
    decision = detect_output_target(answer)
    assert decision.save_to_file is True
    assert decision.extension == ".md"


def test_collision_safe_naming_and_exact_character_count(tmp_path: Path):
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    manifest_file = tmp_path / "manifest.json"
    fixed_date = datetime(2026, 12, 25, 10, 0, 0)

    # Pre-create ask-20261225-001.md representing an unrelated existing file.
    preexisting = work_dir / "ask-20261225-001.md"
    preexisting.write_text("USER EXISTING FILE", encoding="utf-8")

    content_1 = "Hello Unicode: αβγ — complete answer."
    saved_1 = save_answer_file(
        content_1, ".md", directory=work_dir, date=fixed_date, manifest_path=manifest_file
    )
    saved_2 = save_answer_file(
        "Second answer.", ".txt", directory=work_dir, date=fixed_date, manifest_path=manifest_file
    )

    # Existing file was never overwritten.
    assert preexisting.read_text(encoding="utf-8") == "USER EXISTING FILE"
    assert saved_1.path.name == "ask-20261225-002.md"
    assert saved_2.path.name == "ask-20261225-003.txt"

    # Saved content & character count match verbatim.
    assert saved_1.path.read_text(encoding="utf-8") == content_1
    assert saved_1.char_count == len(content_1)
    assert saved_1.sha256 == compute_file_sha256(saved_1.path)

    # Manifest records metadata only—no answer text!
    manifest = load_manifest(manifest_file)
    raw_manifest = json.dumps(manifest)
    assert "Hello Unicode" not in raw_manifest
    assert "Second answer" not in raw_manifest
    assert len(manifest["files"]) == 2
