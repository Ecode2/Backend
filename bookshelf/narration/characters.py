"""Book-local character gender index (classifier pass 1).

Before any segment can be cast to a voice we need to know whether "Bayta" is a
man or a woman *in this book*. A global name list cannot answer that: invented
names dominate science fiction and fantasy, and even ordinary names get used
against type.

So the index learns from the text itself. It walks the whole book once and
collects three kinds of evidence per name:

  * an honorific directly before it         ("Mrs. Palver")   -- very strong
  * a gendered pronoun resolving back to it ("Toran ... he")  -- strong, noisy
  * a common-given-name prior               ("Elizabeth")     -- weak

Evidence is summed as signed scores and the winner must clear a margin, so a
single stray pronoun cannot flip a character who is otherwise consistent.

Cost: one pass, pure regex + dict arithmetic. A 5,000-segment novel indexes in
well under a second, and it happens at parse time -- never during playback.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field

from .lexicon import (
    FEMALE, FEMALE_HONORIFICS, FEMALE_NOUNS, FEMALE_PRONOUNS,
    GENDER_NEUTRAL, GIVEN_NAME_GENDER, HONORIFICS, MALE, MALE_HONORIFICS,
    MALE_NOUNS, MALE_PRONOUNS, NAME_STOPWORDS, UNAMBIGUOUS_SPEECH_VERBS,
)

# A capitalised word, optionally followed by more capitalised words
# ("Hari Seldon", "Mrs. Palver"). Apostrophes and hyphens stay inside a name
# ("O'Brien", "Jean-Luc").
_NAME_RE = re.compile(r"\b([A-Z][a-z'\-]{1,}(?:\s+[A-Z][a-z'\-]{1,}){0,2})\b")
_WORD_RE = re.compile(r"[A-Za-z']+")

# "I'm", "It's", "He'll" are capitalised and match the name shape; they are not
# people. Anything whose apostrophe is followed by a contraction suffix is out.
_CONTRACTION_RE = re.compile(r"'(m|s|ll|re|ve|d|t)$", re.IGNORECASE)

_VERB_ALTERNATION = "|".join(sorted(UNAMBIGUOUS_SPEECH_VERBS, key=len, reverse=True))
_NAME_PATTERN = r"[A-Z][a-z'\-]{1,}(?:\s+[A-Z][a-z'\-]{1,}){0,2}"
# A name in a real dialogue tag -- which means next to a speech verb *and*
# next to quoted speech. This is what separates a character from a place or an
# institution: Trantor is mentioned on every page and never says a word, while
# "The Empire demanded tribute" is not somebody talking.
_SPEAKING_NAME_RE = re.compile(
    # "...," said Kesh
    r'"\s*[,.!?]?\s*(?:' + _VERB_ALTERNATION + r")\s+(?:the\s+|a\s+)?(" + _NAME_PATTERN + r")\b"
    # "...," Kesh said
    r'|"\s*[,.!?]?\s*(' + _NAME_PATTERN + r")\s+(?:" + _VERB_ALTERNATION + r")\b"
    # Kesh said, "...
    r"|\b(" + _NAME_PATTERN + r")\s+(?:" + _VERB_ALTERNATION + r')\b[^"]{0,40}"'
)

# Honorific written with or without a full stop, just before a name.
_HONORIFIC_RE = re.compile(
    r"\b(" + "|".join(sorted(HONORIFICS, key=len, reverse=True)) + r")\.?\s+$",
    re.IGNORECASE,
)

# How far after a name a pronoun still counts as referring to it.
_PRONOUN_WINDOW_WORDS = 12

# Evidence weights. An honorific is near-certain; a pronoun in the same
# sentence is good but can refer to someone else; the name list is a prior.
_W_HONORIFIC = 6.0
_W_PRONOUN = 1.0
_W_NOUN = 1.5
_W_PRIOR = 2.0

# A name is cast only when the evidence is both substantial and one-sided.
# Summed scores alone were the wrong test: two clean pronouns ("Kesh nodded.
# He said nothing.") can land just under any absolute bar, while a dozen
# evenly split mentions can sail over it.
_MIN_EVIDENCE = 1.5
_EVIDENCE_RATIO = 2.5
# Names mentioned fewer times than this are background noise, not characters.
_MIN_MENTIONS = 2


@dataclass
class CharacterGender:
    name: str
    gender: str
    confidence: float
    mentions: int


@dataclass
class CharacterIndex:
    """Name -> gender for one book."""

    by_name: dict[str, CharacterGender] = field(default_factory=dict)

    def lookup(self, name: str) -> tuple[str, float]:
        """Return ``(gender, confidence)`` for a name as written in the text."""
        if not name:
            return GENDER_NEUTRAL, 0.0
        key = _normalize(name)
        hit = self.by_name.get(key)
        if hit:
            return hit.gender, hit.confidence
        # "Hari Seldon" was indexed but the text now says just "Seldon" (or the
        # other way round): try each token on its own.
        for part in key.split():
            hit = self.by_name.get(part)
            if hit and hit.gender != GENDER_NEUTRAL:
                return hit.gender, hit.confidence * 0.8
        prior = GIVEN_NAME_GENDER.get(key.split()[0] if key.split() else "")
        if prior:
            return prior, 0.35
        return GENDER_NEUTRAL, 0.0

    def to_dict(self) -> dict[str, str]:
        """Compact form for storage/debugging: only decided characters."""
        return {
            c.name: c.gender
            for c in self.by_name.values()
            if c.gender != GENDER_NEUTRAL
        }

    def __len__(self) -> int:  # pragma: no cover - convenience
        return len(self.by_name)


def _normalize(name: str) -> str:
    return re.sub(r"\s+", " ", name).strip().lower()


def _strip_honorific(name: str) -> str:
    """"Mrs Palver" -> "Palver" (the honorific is scored separately)."""
    parts = name.split()
    while parts and parts[0].rstrip(".").lower() in HONORIFICS:
        parts = parts[1:]
    return " ".join(parts)


def build_character_index(texts: list[str]) -> CharacterIndex:
    """Scan a whole book's segment texts and resolve each name's gender."""
    # Kept apart rather than netted off, so "lots of evidence, evenly split"
    # is distinguishable from "no evidence at all".
    male_scores: dict[str, float] = defaultdict(float)
    female_scores: dict[str, float] = defaultdict(float)
    scores = (male_scores, female_scores)
    mentions: dict[str, int] = defaultdict(int)
    display: dict[str, str] = {}
    # Names seen somewhere other than the first word of a sentence. Without
    # this, ordinary sentence case ("In the beginning...") enters the index as
    # a character the moment it appears once in a title or a mid-line position.
    confirmed: set[str] = set()
    # Names ever seen speaking. A place is mentioned constantly and says
    # nothing; a character talks. Only speakers (or people with an honorific)
    # are allowed into the index, which is what keeps "Trantor" and
    # "Foundation" out of the cast.
    speaking: set[str] = set()
    titled: set[str] = set()
    # How often each word appears in lower case anywhere in the book. A real
    # name almost never does; "Nothing", "Because" and "Only" do constantly.
    # Learning this from the text beats any fixed stopword list, because it
    # adapts to the book's own vocabulary.
    lowercase_counts: dict[str, int] = defaultdict(int)

    for text in texts:
        if not text:
            continue
        for match in _SPEAKING_NAME_RE.finditer(text):
            raw = match.group(1) or match.group(2) or match.group(3) or ""
            name = _normalize(_strip_honorific(raw))
            if name and name.split()[0] not in NAME_STOPWORDS:
                speaking.add(name)
        for word in _WORD_RE.findall(text):
            if word.islower():
                lowercase_counts[word] += 1
        # Scored over the whole segment, not sentence by sentence: the usual
        # shape is "Kesh nodded. He said nothing." and splitting first put the
        # pronoun out of reach of the name it refers to.
        _score_text(text, scores, mentions, display, confirmed, titled)

    index = CharacterIndex()
    for key, mention_count in mentions.items():
        if mention_count < _MIN_MENTIONS:
            continue
        if key not in confirmed:
            continue
        if key not in speaking and key not in titled:
            # Mentioned often, never speaks, never carries an honorific:
            # a place, a ship, a company -- not somebody to cast.
            continue
        # An ordinary word that also starts sentences, not a name.
        lower_hits = min(lowercase_counts[part] for part in key.split())
        if lower_hits >= max(3, 0.25 * mention_count):
            continue
        male = male_scores[key]
        female = female_scores[key]
        # Fall back to the given-name prior only when the text said nothing.
        if male == 0.0 and female == 0.0:
            prior = GIVEN_NAME_GENDER.get(key.split()[0] if key.split() else "")
            if prior == MALE:
                male = _W_PRIOR
            elif prior == FEMALE:
                female = _W_PRIOR

        winner, loser = (male, female) if male >= female else (female, male)
        if winner >= _MIN_EVIDENCE and winner >= _EVIDENCE_RATIO * loser:
            gender = MALE if male >= female else FEMALE
        else:
            gender = GENDER_NEUTRAL

        # Confidence saturates: ten consistent pronouns is certain enough.
        confidence = min(1.0, winner / 10.0) if gender != GENDER_NEUTRAL else 0.0
        index.by_name[key] = CharacterGender(
            name=display.get(key, key),
            gender=gender,
            confidence=confidence,
            mentions=mention_count,
        )
    return index


def _score_text(
    sentence: str,
    scores: tuple[dict[str, float], dict[str, float]],
    mentions: dict[str, int],
    display: dict[str, str],
    confirmed: set[str],
    titled: set[str],
) -> None:
    if not sentence:
        return
    words = _WORD_RE.findall(sentence)
    lowered = [w.lower() for w in words]

    # Where each word starts, so a name match can be turned into a word index.
    word_starts: list[int] = []
    pos = 0
    for word in words:
        pos = sentence.find(word, pos)
        word_starts.append(pos)
        pos += len(word)

    male_scores, female_scores = scores

    for match in _NAME_RE.finditer(sentence):
        raw = match.group(1)
        bare = _strip_honorific(raw)
        if not bare:
            continue
        key = _normalize(bare)
        parts = key.split()
        first = parts[0]
        # "The", "But", "Chapter" and friends are not people, and neither is
        # "I'm" -- which matches the name shape but is a contraction.
        if first in NAME_STOPWORDS or len(first) < 2:
            continue
        if any(_CONTRACTION_RE.search(p) for p in parts):
            continue

        mentions[key] += 1
        display.setdefault(key, bare)
        # A single capitalised word at the head of a sentence is usually just
        # sentence case. It only becomes a candidate once it also turns up
        # somewhere a capital is not automatic.
        if not _at_sentence_start(sentence, match.start()) or " " in key:
            confirmed.add(key)

        # -- evidence 1: honorific immediately before ---------------------
        prefix = sentence[: match.start()]
        honorific = _leading_honorific(raw) or _trailing_honorific(prefix)
        if honorific:
            titled.add(key)
            confirmed.add(key)
        if honorific in MALE_HONORIFICS:
            male_scores[key] += _W_HONORIFIC
        elif honorific in FEMALE_HONORIFICS:
            female_scores[key] += _W_HONORIFIC

        # -- evidence 2: a gendered pronoun shortly after ------------------
        name_word_index = _word_index_at(word_starts, match.start())
        if name_word_index is None:
            continue
        start = name_word_index + 1
        window = lowered[start: start + _PRONOUN_WINDOW_WORDS]
        for offset, word in enumerate(window):
            # Another capitalised word mid-sentence is probably a second
            # character, and any pronoun past it is more likely theirs.
            original = words[start + offset]
            if (
                original[:1].isupper()
                and word not in NAME_STOPWORDS
                and not _at_sentence_start(sentence, word_starts[start + offset])
            ):
                break
            # Decay with distance: the further away, the likelier the pronoun
            # belongs to somebody else.
            weight = _W_PRONOUN * (1.0 - offset / (_PRONOUN_WINDOW_WORDS * 2))
            if word in MALE_PRONOUNS:
                male_scores[key] += weight
                break
            if word in FEMALE_PRONOUNS:
                female_scores[key] += weight
                break
            if word in MALE_NOUNS:
                male_scores[key] += _W_NOUN
                break
            if word in FEMALE_NOUNS:
                female_scores[key] += _W_NOUN
                break


def _leading_honorific(raw_name: str) -> str:
    parts = raw_name.split()
    if parts and parts[0].rstrip(".").lower() in HONORIFICS:
        return parts[0].rstrip(".").lower()
    return ""


def _trailing_honorific(prefix: str) -> str:
    match = _HONORIFIC_RE.search(prefix)
    return match.group(1).lower() if match else ""


def _at_sentence_start(text: str, pos: int) -> bool:
    """Is the token at ``pos`` the first word of a sentence?

    A capital there is just orthography and says nothing about whether the
    word is a name.
    """
    i = pos - 1
    while i >= 0 and text[i] in " \t\"'(":
        i -= 1
    return i < 0 or text[i] in ".!?:;"


def _word_index_at(word_starts: list[int], char_pos: int) -> int | None:
    """Index of the word beginning at (or just after) ``char_pos``."""
    for i, start in enumerate(word_starts):
        if start >= char_pos:
            return i
    return None
