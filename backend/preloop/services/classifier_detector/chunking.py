"""Split long text into bounded chunks and batch short ones (#2760 section 3).

Each chunk is judged separately, so padding cannot push content out of the
model's context window. Long text is split on paragraph boundaries with an
overlap so a sentence cut at a boundary is seen whole in one chunk.
"""

from __future__ import annotations

from typing import List, Sequence

#: Characters repeated at the start of the next chunk.
CHUNK_OVERLAP_CHARS = 200


def split_text(
    text: str, max_chars: int, *, overlap: int = CHUNK_OVERLAP_CHARS
) -> List[str]:
    """Split ``text`` into chunks of at most ``max_chars`` characters.

    Paragraph breaks (a blank line) are preferred cut points, then line
    breaks, then spaces; a run without any is cut hard. Every chunk after the
    first starts with up to ``overlap`` characters from the end of the
    previous one.

    Args:
        text: Text to split.
        max_chars: Largest chunk, in characters.
        overlap: Characters carried into the next chunk.

    Returns:
        Chunks in order; ``[text]`` when it already fits.

    Raises:
        ValueError: ``max_chars`` is not larger than ``overlap``.
    """
    if max_chars <= overlap:
        raise ValueError("max_chars must be larger than the overlap")
    if len(text) <= max_chars:
        return [text]
    chunks: List[str] = []
    start = 0
    while start < len(text):
        end = min(start + max_chars, len(text))
        if end < len(text):
            window = text[start:end]
            floor = max_chars // 2
            cut = -1
            for separator in ("\n\n", "\n", " "):
                position = window.rfind(separator)
                if position >= floor:
                    cut = position + len(separator)
                    break
            if cut > 0:
                end = start + cut
        chunks.append(text[start:end])
        if end >= len(text):
            break
        start = max(end - overlap, start + 1)
    return chunks


def batch_items(items: Sequence[str], max_chars: int) -> List[List[int]]:
    """Group item indices into calls of at most ``max_chars`` total.

    Items are assumed to fit on their own (split long text first). Order is
    preserved.

    Args:
        items: Texts to judge.
        max_chars: Character budget per call.

    Returns:
        Lists of indices into ``items``, one list per call.
    """
    batches: List[List[int]] = []
    current: List[int] = []
    size = 0
    for index, item in enumerate(items):
        if current and size + len(item) > max_chars:
            batches.append(current)
            current, size = [], 0
        current.append(index)
        size += len(item)
    if current:
        batches.append(current)
    return batches
