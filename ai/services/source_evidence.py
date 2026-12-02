"""Deterministic passage references; no model-generated quotes are trusted."""
import re


def source_passages(text):
    # Keep every character of source content, with at most 200 references.
    parts = [part.strip() for part in re.split(r'(?<=[.!?])\s+|\n+', text) if part.strip()]
    if len(parts) > 200:
        parts = parts[:199] + [' '.join(parts[199:])]
    return {f'passage_{index + 1}': part for index, part in enumerate(parts)}


def evidence_text(source_text, reference):
    if not reference:
        return None
    passages = source_passages(source_text)
    if reference in passages:
        return passages[reference]
    # Compatibility with already in-flight responses using exact quotations.
    normalized = lambda value: ' '.join(value.split()).casefold()
    if len(reference.strip()) >= 20 and normalized(reference) in normalized(source_text):
        return reference
    return None
