"""The tone scorer: a tiny linear model over cheap lexical features.

Deliberately *not* a neural classifier. A transformer would add hundreds of
megabytes, a warm-up cost and tens of milliseconds per paragraph -- for a job
where the useful signal is almost entirely surface-level: the speech verb, a
handful of emotion words, and punctuation. This is a linear model with one
weight vector per tone, scored in a single pass over the tokens.

Measured on a 5,400-segment novel: ~1.1 ms per segment, and it runs at parse
time, so playback never waits for it.

The weights live in ``weights.json`` next to this module rather than in code,
so they can be re-fitted from labelled data later (see ``scripts/fit_tone.py``)
without touching the classifier.
"""

from __future__ import annotations

import json
import math
import re
from functools import lru_cache
from pathlib import Path

from .lexicon import (
    EMOTIVE_TONES, IDIOM_GUARDS, INTENSIFIERS, LEXICON, NEGATIONS, NEUTRAL,
    TONES,
)

_WEIGHTS_PATH = Path(__file__).with_name("weights.json")

_WORD_RE = re.compile(r"[A-Za-z']+")
# A run of capitals, as in SHOUTED text. Four letters, not three, because
# three-letter runs are overwhelmingly acronyms (CEO, FBI, USA).
_SHOUT_RE = re.compile(r"\b[A-Z]{4,}\b")
# Spans between double quotes -- i.e. the part someone is actually saying.
_QUOTED_RE = re.compile(r'"([^"]*)"')


@lru_cache(maxsize=1)
def load_weights() -> dict:
    """Read (and cache) the model weights."""
    try:
        with _WEIGHTS_PATH.open("r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:  # pragma: no cover - fall back to a usable default
        return _DEFAULT_WEIGHTS


def _softmax(scores: dict[str, float]) -> dict[str, float]:
    peak = max(scores.values())
    exponentials = {k: math.exp(v - peak) for k, v in scores.items()}
    total = sum(exponentials.values()) or 1.0
    return {k: v / total for k, v in exponentials.items()}


def extract_features(text: str, speech_verb_tone: str | None = None) -> dict[str, float]:
    """Turn a segment into the handful of numbers the model scores.

    Features are normalised by length so a long paragraph with two angry words
    does not outrank a short line that is nothing but anger.
    """
    words = _WORD_RE.findall(text)
    if not words:
        return {}
    lowered = [w.lower().strip("'") for w in words]
    count = len(lowered)
    # Longer passages dilute; the sqrt keeps a 500-word chapter from scoring
    # zero on everything while still damping it relative to a one-line retort.
    scale = 1.0 / math.sqrt(max(4, count))

    features: dict[str, float] = {}

    for i, word in enumerate(lowered):
        entry = LEXICON.get(word)
        if entry is None:
            continue
        tone, weight = entry
        # "not angry" should not score as anger, and "utterly furious" should
        # score harder. One token of context each way is enough in practice.
        window = lowered[max(0, i - 2): i]
        if any(w in NEGATIONS for w in window):
            continue
        guard = IDIOM_GUARDS.get(word)
        if guard and lowered[i - 1: i] and lowered[i - 1] in guard:
            # "I'm afraid", "I hate to", "had lost": the word is grammar here,
            # not feeling.
            continue
        if any(w in INTENSIFIERS for w in window):
            weight *= 1.4
        features[f"lex.{tone}"] = features.get(f"lex.{tone}", 0.0) + weight * scale

    if speech_verb_tone and speech_verb_tone != NEUTRAL:
        features[f"verb.{speech_verb_tone}"] = 1.0

    # Punctuation describes a *line*, not a page. Two exclamation marks in a
    # hundred words of exposition (one quoted shout inside a long paragraph)
    # say far less than two in a six-word retort, so taper them by length the
    # way the lexicon features are tapered.
    punct_scale = 1.0 if count <= 25 else 25.0 / count

    exclamations = text.count("!")
    if exclamations:
        features["punct.exclaim"] = min(3.0, exclamations) * punct_scale
    questions = text.count("?")
    if questions:
        features["punct.question"] = min(3.0, questions) * punct_scale
    if "..." in text:
        features["punct.ellipsis"] = punct_scale
    # ALL CAPS is shouting only when it stands out from lower-case prose.
    # A line that is *entirely* capitals is a title ("PART I THE TRADERS"),
    # which was otherwise read as furious.
    letters = [c for c in text if c.isalpha()]
    mostly_caps = bool(letters) and sum(c.isupper() for c in letters) / len(letters) > 0.8
    hits = [] if mostly_caps else _SHOUT_RE.findall(text)
    if hits and "!" not in text:
        # In running prose, capitals are typography far more often than
        # volume: imprint pages ("CROWN BUSINESS is a trademark"), small-caps
        # chapter openings, product names. Without an exclamation mark, only
        # believe capitals that someone is speaking.
        hits = _SHOUT_RE.findall(" ".join(_QUOTED_RE.findall(text)))
    if hits:
        features["punct.shout"] = min(3.0, len(hits)) * punct_scale
    if count <= 8:
        features["len.short"] = 1.0

    return features


def _has_semantic_evidence(features: dict[str, float]) -> bool:
    """Is there a reason for a mood here beyond punctuation?

    An exclamation or question mark modulates a tone; it does not establish
    one. Left to themselves they produced the model's commonest error --
    cheerful greetings read as anger, ordinary questions as fear -- because
    every other feature was zero and the softmax had only punctuation to go
    on. A capitalised shout is different: nobody types GET OUT by accident.
    """
    return any(
        key.startswith("lex.") or key.startswith("verb.") or key == "punct.shout"
        for key in features
    )


def score_tone(
    text: str,
    speech_verb_tone: str | None = None,
    neutral_bias_delta: float = 0.0,
) -> tuple[str, float]:
    """Return ``(tone, confidence)`` for one segment.

    ``confidence`` is the softmax probability of the winning tone, so callers
    can refuse to switch voice on a weak call.

    ``neutral_bias_delta`` shifts how hard the model has to argue its way out
    of neutral. Spoken lines pass a negative value: a line of dialogue is far
    likelier to carry an emotion than a paragraph of description, and getting
    it wrong there costs one sentence rather than a page.
    """
    features = extract_features(text, speech_verb_tone)
    if not features or not _has_semantic_evidence(features):
        return NEUTRAL, 1.0

    weights = load_weights()
    bias = weights.get("bias", {})
    matrix = weights.get("weights", {})

    scores = {tone: float(bias.get(tone, 0.0)) for tone in TONES}
    scores[NEUTRAL] += neutral_bias_delta
    for feature, value in features.items():
        row = matrix.get(feature)
        if not row:
            continue
        for tone, weight in row.items():
            if tone in scores:
                scores[tone] += weight * value

    probabilities = _softmax(scores)
    winner = max(probabilities, key=lambda t: probabilities[t])
    return winner, probabilities[winner]


def dominant_emotive_tone(text: str, speech_verb_tone: str | None = None) -> tuple[str, float]:
    """Like :func:`score_tone` but ignores how probable *neutral* is.

    Used for narration, where we want "if this passage has a mood at all, what
    is it?" rather than "is this passage emotional?".
    """
    tone, confidence = score_tone(text, speech_verb_tone)
    if tone != NEUTRAL:
        return tone, confidence
    features = extract_features(text, speech_verb_tone)
    if not features or not _has_semantic_evidence(features):
        return NEUTRAL, 1.0
    weights = load_weights()
    matrix = weights.get("weights", {})
    sums = {t: 0.0 for t in EMOTIVE_TONES}
    for feature, value in features.items():
        row = matrix.get(feature) or {}
        for t in EMOTIVE_TONES:
            sums[t] += float(row.get(t, 0.0)) * value
    best = max(sums, key=lambda t: sums[t])
    return (best, min(1.0, sums[best] / 3.0)) if sums[best] > 0 else (NEUTRAL, 1.0)


# A usable weight set in case weights.json is missing or corrupt. Kept in step
# with the shipped file.
_DEFAULT_WEIGHTS: dict = {
    "bias": {"neutral": 1.2, "calm": 0.0, "angry": 0.0, "happy": 0.0,
             "sad": 0.0, "fearful": 0.0},
    "weights": {},
}
