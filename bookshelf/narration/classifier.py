"""Per-segment narration classifier (pass 2).

Labels every parsed segment with:

    is_dialogue  -- is somebody speaking?
    speaker      -- who, when the text says so
    gender       -- male / female / neutral ("neutral" = keep the narrator)
    tone         -- neutral / calm / angry / happy / sad / fearful
    confidence   -- 0..1; the consumer refuses to switch voice below a floor

The labels are computed once, at parse time, and stored alongside the segments
in ``DocumentStructure``. Playback then costs one dict lookup per paragraph.

Two things matter more than raw accuracy here:

  * **Stability.** A narrator that changes voice every other paragraph is
    unlistenable. Narration is held at the reader's chosen voice unless the
    passage is strongly emotive, and a speaker, once identified, carries
    forward through untagged dialogue.
  * **Silence over guessing.** Anything uncertain comes back as
    ``gender="neutral", tone="neutral"``, which casts to the reader's own
    narrator voice -- exactly what the app did before this existed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .characters import CharacterIndex, build_character_index
from .lexicon import (
    FEMALE, FEMALE_PRONOUNS, GENDER_NEUTRAL, MALE, MALE_PRONOUNS, NEUTRAL,
    SPEECH_VERB_TONE, SPEECH_VERBS,
)
from .model import dominant_emotive_tone, score_tone

# normalize_text() has already folded curly quotes to straight ones, so a
# single pattern covers both. Non-greedy, and a quote must hold something.
_QUOTE_RE = re.compile(r'"([^"]{1,})"')

# "...," said Mary / "...!" shouted the captain
_TAG_AFTER_RE = re.compile(
    r'"\s*[,.!?]?\s*(?:' + "|".join(sorted(SPEECH_VERBS, key=len, reverse=True)) + r')\b'
    r'\s+(?:the\s+|a\s+)?([A-Z][A-Za-z\'\-]+(?:\s+[A-Z][A-Za-z\'\-]+){0,2}|he|she|they|I)',
)
# "...," Mary said / "...," she whispered
_TAG_SUBJECT_FIRST_RE = re.compile(
    r'"\s*[,.!?]?\s*([A-Z][A-Za-z\'\-]+(?:\s+[A-Z][A-Za-z\'\-]+){0,2}|he|she|they|I)\s+'
    r'(?:' + "|".join(sorted(SPEECH_VERBS, key=len, reverse=True)) + r')\b',
)
# Mary said, "..."  (tag before the quote)
_TAG_BEFORE_RE = re.compile(
    r'\b([A-Z][A-Za-z\'\-]+(?:\s+[A-Z][A-Za-z\'\-]+){0,2}|He|She|They|I)\s+'
    r'(?:' + "|".join(sorted(SPEECH_VERBS, key=len, reverse=True)) + r')\b[^"]{0,40}"',
)
_VERB_RE = re.compile(
    r'\b(' + "|".join(sorted(SPEECH_VERBS, key=len, reverse=True)) + r')\b'
)

#: A segment counts as dialogue when this much of it sits inside quotes.
_DIALOGUE_SHARE = 0.4
#: Below this, the label is reported as neutral and the narrator voice is kept.
_MIN_TONE_CONFIDENCE = 0.34
#: Narration has to clear a higher bar than dialogue to colour the voice: a
#: wrong mood on one spoken line passes in a second, a wrong mood on a page of
#: description does not.
_MIN_NARRATION_TONE_CONFIDENCE = 0.72
#: How much easier it is for a *spoken* line to leave neutral. Dialogue is
#: where emotion actually lives, and where a miss is cheapest.
_DIALOGUE_NEUTRAL_BIAS = -0.7


@dataclass
class NarrationLabel:
    is_dialogue: bool = False
    speaker: str = ""
    gender: str = GENDER_NEUTRAL
    tone: str = NEUTRAL
    confidence: float = 0.0

    def to_dict(self) -> dict:
        return {
            "is_dialogue": self.is_dialogue,
            "speaker": self.speaker,
            "gender": self.gender,
            "tone": self.tone,
            "confidence": round(self.confidence, 3),
        }


def classify_segments(
    texts: list[str],
    kinds: list[str] | None = None,
    chapter_indices: list[int] | None = None,
    character_index: CharacterIndex | None = None,
) -> tuple[list[NarrationLabel], CharacterIndex]:
    """Label a whole book. Returns the labels and the character index used."""
    index = character_index or build_character_index(texts)
    kinds = kinds or ["paragraph"] * len(texts)
    chapter_indices = chapter_indices or [0] * len(texts)

    labels: list[NarrationLabel] = []
    state = _ConversationState()
    last_chapter = chapter_indices[0] if chapter_indices else 0

    for i, text in enumerate(texts):
        chapter = chapter_indices[i] if i < len(chapter_indices) else last_chapter
        if chapter != last_chapter:
            # Who was talking in the previous chapter tells us nothing about
            # who is talking in this one.
            state.reset()
            last_chapter = chapter
        kind = kinds[i] if i < len(kinds) else "paragraph"
        labels.append(classify_segment(text, kind, index, state))
    return labels, index


class _ConversationState:
    """Carries speaker continuity across consecutive paragraphs."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        # The two most recent *named* speakers, newest first. Novels alternate
        # between two people far more often than anything else, which is what
        # lets untagged lines be attributed at all.
        self.recent: list[tuple[str, str]] = []   # (speaker, gender)
        self.untagged_run = 0

    def remember(self, speaker: str, gender: str) -> None:
        if not speaker:
            return
        self.recent = [(speaker, gender)] + [
            s for s in self.recent if s[0] != speaker
        ][:2]

    def alternate(self) -> tuple[str, str] | None:
        """Best guess for an untagged line, given who has been speaking."""
        if len(self.recent) < 2:
            return None
        # Odd runs swap to the other party, even runs come back.
        return self.recent[1] if self.untagged_run % 2 == 1 else self.recent[0]


def classify_segment(
    text: str,
    kind: str = "paragraph",
    index: CharacterIndex | None = None,
    state: _ConversationState | None = None,
) -> NarrationLabel:
    """Label one segment. Safe to call standalone (tests, ad-hoc checks)."""
    label = NarrationLabel()
    if not text or kind == "heading":
        # A chapter title read in an angry woman's voice helps nobody.
        return label

    index = index or CharacterIndex()
    quoted = _QUOTE_RE.findall(text)
    quoted_chars = sum(len(q) for q in quoted)
    label.is_dialogue = bool(quoted) and (
        quoted_chars / max(1, len(text)) >= _DIALOGUE_SHARE
        or text.lstrip().startswith('"')
    )

    # Both the tag verb and the speaker must come from the narrator's framing,
    # never from inside the quotes -- otherwise '"He screamed at me," she said'
    # is read as a man screaming. ``frame`` drops the quoted words entirely;
    # ``framed`` keeps the quote marks as anchors for the tag patterns.
    frame = _QUOTE_RE.sub(" ", text) if quoted else text
    framed = _QUOTE_RE.sub('"~"', text) if quoted else text
    verb = _speech_verb(frame)
    verb_tone = SPEECH_VERB_TONE.get(verb or "", NEUTRAL)

    if label.is_dialogue:
        speaker, gender, attribution_confidence = _attribute(framed, index, state)
        label.speaker = speaker
        label.gender = gender
        if state is not None:
            if speaker:
                state.remember(speaker, gender)
                state.untagged_run = 0
            else:
                state.untagged_run += 1
        # Tone is judged on the spoken words, not the narrator's framing.
        spoken = " ".join(quoted) if quoted else text
        tone, tone_confidence = score_tone(
            spoken, verb_tone, neutral_bias_delta=_DIALOGUE_NEUTRAL_BIAS
        )
        if tone_confidence < _MIN_TONE_CONFIDENCE:
            tone, tone_confidence = NEUTRAL, tone_confidence
        label.tone = tone
        label.confidence = (
            min(1.0, (attribution_confidence + tone_confidence) / 2)
            if gender != GENDER_NEUTRAL
            else tone_confidence
        )
        return label

    # -- narration ---------------------------------------------------------
    if state is not None:
        state.untagged_run = 0
    tone, tone_confidence = dominant_emotive_tone(text, verb_tone if verb else None)
    if tone == NEUTRAL or tone_confidence < _MIN_NARRATION_TONE_CONFIDENCE:
        label.tone = NEUTRAL
        label.confidence = tone_confidence
    else:
        label.tone = tone
        label.confidence = tone_confidence
    return label


def _speech_verb(text: str) -> str | None:
    match = _VERB_RE.search(text)
    return match.group(1).lower() if match else None


def _attribute(
    text: str,
    index: CharacterIndex,
    state: _ConversationState | None,
) -> tuple[str, str, float]:
    """Work out who is speaking. Returns ``(speaker, gender, confidence)``."""
    for pattern, weight in (
        (_TAG_AFTER_RE, 1.0),
        (_TAG_SUBJECT_FIRST_RE, 0.95),
        (_TAG_BEFORE_RE, 0.9),
    ):
        match = pattern.search(text)
        if not match:
            continue
        subject = match.group(1).strip()
        lowered = subject.lower()

        if lowered in MALE_PRONOUNS:
            # A bare "he" is only useful if we know who "he" is -- but the
            # gender is certain either way, which is all the cast needs.
            speaker = _pronoun_speaker(state, MALE)
            return speaker, MALE, weight * 0.9
        if lowered in FEMALE_PRONOUNS:
            speaker = _pronoun_speaker(state, FEMALE)
            return speaker, FEMALE, weight * 0.9
        if lowered in {"they", "i"}:
            # First person and plural stay on the narrator's voice.
            return "", GENDER_NEUTRAL, 0.0

        gender, name_confidence = index.lookup(subject)
        if gender != GENDER_NEUTRAL:
            return subject, gender, weight * max(0.5, name_confidence)
        # Named but unresolved: still worth remembering for alternation.
        return subject, GENDER_NEUTRAL, 0.0

    # No tag at all. Fall back to the conversation's rhythm.
    if state is not None:
        guess = state.alternate()
        if guess and guess[1] != GENDER_NEUTRAL:
            return guess[0], guess[1], 0.5
    return "", GENDER_NEUTRAL, 0.0


def _pronoun_speaker(state: _ConversationState | None, gender: str) -> str:
    """Name behind a bare "he"/"she", when the conversation makes it obvious."""
    if state is None:
        return ""
    for speaker, speaker_gender in state.recent:
        if speaker_gender == gender:
            return speaker
    return ""
