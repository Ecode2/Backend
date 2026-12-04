"""Narration analysis: who is speaking, and in what mood.

Public surface:

    classify_segments(texts, kinds, chapter_indices) -> (labels, character_index)
    classify_segment(text, kind, index, state)       -> NarrationLabel

Both run at *parse* time (see ``bookshelf.services.get_or_build_structure``)
and their output is cached in ``DocumentStructure`` alongside the segments, so
narration playback pays nothing for it.
"""

from .characters import CharacterIndex, build_character_index
from .classifier import (
    NarrationLabel, classify_segment, classify_segments,
)
from .lexicon import (
    EMOTIVE_TONES, FEMALE, GENDER_NEUTRAL, MALE, NEUTRAL, TONES,
)

#: Bump when labelling logic changes, so cached structures are recomputed.
#: Read by bookshelf.parsing.base.PARSER_VERSION.
NARRATION_VERSION = 1

__all__ = [
    "CharacterIndex",
    "EMOTIVE_TONES",
    "FEMALE",
    "GENDER_NEUTRAL",
    "MALE",
    "NEUTRAL",
    "NARRATION_VERSION",
    "NarrationLabel",
    "TONES",
    "build_character_index",
    "classify_segment",
    "classify_segments",
]
