"""Bounded policy indexing: score a section, quote its surrounding context."""
import re

MAX_TEXT = 1400
MAX_CHUNKS = 64

def policy_chunks(content):
    parts = [part.strip() for part in re.split(r"\n(?=\s*\d+[.)]\s)|\n[ \t]*\n", content) if part.strip()]
    centers = [(part[start:start + MAX_TEXT], len(part) < 1200) for part in parts for start in range(0, len(part), 1200)]
    if len(centers) > MAX_CHUNKS:
        centers = [(content[start:start + MAX_TEXT], False) for start in range(0, len(content), 1200)]
    chunks = []
    for index, (center, complete) in enumerate(centers):
        # Keep the central section intact when adding surrounding context.
        text = center
        if index and len(centers[index - 1][0]) + 1 + len(text) <= MAX_TEXT:
            text = centers[index - 1][0] + "\n" + text
        if index + 1 < len(centers) and len(text) + 1 + len(centers[index + 1][0]) <= MAX_TEXT:
            text += "\n" + centers[index + 1][0]
        chunks.append({"section_text": center, "text": text, "section_complete": complete})
    return chunks
