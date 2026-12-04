"""Turn a narration label into a concrete provider voice id.

NVIDIA's Magpie voices encode everything we need in the id itself:

    Magpie-Multilingual.EN-US.Mia.Calm
    └─ model ──────────┘ └loc┘ └spk┘ └emotion┘

so "an angry woman" is a lookup, not a synthesis parameter. What the catalogue
does *not* publish is each speaker's gender, so that comes from a gazetteer
(overridable with ``TTS_VOICE_GENDERS``) rather than being guessed per request.

Two rules keep the result listenable rather than merely clever:

  * **A character keeps its voice.** Casting is deterministic in the character
    name, so the same person sounds the same on page 9 and page 400 -- and on
    a re-read, which also keeps the synthesis cache warm.
  * **The narrator is never recast.** Only dialogue switches speaker. Narration
    can take an emotional shading of the reader's own voice, nothing more.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field

from django.conf import settings

logger = logging.getLogger(__name__)

MALE = "male"
FEMALE = "female"
NEUTRAL = "neutral"

# Emotion suffixes as the catalogue spells them, keyed by our tone names.
TONE_TO_EMOTION = {
    "angry": "Angry",
    "happy": "Happy",
    "sad": "Sad",
    "fearful": "Fearful",
    "calm": "Calm",
    "neutral": "",          # no suffix: the speaker's default delivery
}

# When a speaker cannot do the emotion we asked for, try these in order before
# giving up and using their default. Each chain stays inside the same affect
# family, so a missing "Happy" never lands on "Angry".
EMOTION_FALLBACKS = {
    "Angry": ("Angry", "Neutral", ""),
    "Happy": ("Happy", "Calm", "Neutral", ""),
    "Sad": ("Sad", "Calm", "Neutral", ""),
    "Fearful": ("Fearful", "Sad", "Neutral", ""),
    "Calm": ("Calm", "Neutral", ""),
    "": ("", "Neutral"),
}

# The en-US Magpie speakers. The catalogue reports ssml_gender=UNSPECIFIED for
# all of them, so this is the only place the information exists.
DEFAULT_SPEAKER_GENDERS = {
    "aria": FEMALE, "mia": FEMALE, "sofia": FEMALE, "isabela": FEMALE,
    "louise": FEMALE,
    "jason": MALE, "leo": MALE, "ray": MALE, "diego": MALE, "pascal": MALE,
}


@dataclass
class VoiceEntry:
    name: str
    model: str
    locale: str
    speaker: str
    emotion: str          # "" for the default delivery


@dataclass
class VoiceCatalogue:
    """Everything the provider offers, indexed for casting."""

    #: (model, locale, speaker, emotion) -> full voice id
    by_key: dict[tuple[str, str, str, str], str] = field(default_factory=dict)
    #: (model, locale) -> {speaker: gender}
    speakers: dict[tuple[str, str], dict[str, str]] = field(default_factory=dict)

    def emotions_for(self, model: str, locale: str, speaker: str) -> set[str]:
        return {
            key[3] for key in self.by_key
            if key[0] == model and key[1] == locale and key[2] == speaker
        }

    def resolve(self, model: str, locale: str, speaker: str, emotion: str) -> str | None:
        for candidate in EMOTION_FALLBACKS.get(emotion, (emotion, "")):
            hit = self.by_key.get((model, locale, speaker, candidate))
            if hit:
                return hit
        return None

    def speakers_of(self, model: str, locale: str, gender: str) -> list[str]:
        pool = self.speakers.get((model, locale), {})
        return sorted(s for s, g in pool.items() if g == gender)


def _speaker_gender(speaker: str) -> str:
    overrides = {
        k.lower(): v.lower()
        for k, v in (getattr(settings, "TTS_VOICE_GENDERS", {}) or {}).items()
    }
    key = speaker.lower()
    if key in overrides:
        return overrides[key]
    if key in DEFAULT_SPEAKER_GENDERS:
        return DEFAULT_SPEAKER_GENDERS[key]
    # Unknown speaker (a new model, another locale): fall back to the given-name
    # gazetteer the narration classifier already carries.
    from ..narration.lexicon import GIVEN_NAME_GENDER

    return GIVEN_NAME_GENDER.get(key, NEUTRAL)


def parse_voice_id(name: str) -> VoiceEntry:
    """Split a provider voice id into its parts (tolerant of odd shapes)."""
    parts = (name or "").split(".")
    return VoiceEntry(
        name=name,
        model=parts[0] if parts else "",
        locale=parts[1] if len(parts) > 1 else "",
        speaker=parts[2] if len(parts) > 2 else "",
        # "Default" in the catalogue means "no suffix on the id".
        emotion=(parts[3] if len(parts) > 3 else ""),
    )


def build_catalogue(voices: list[dict]) -> VoiceCatalogue:
    """Index the provider's voice list for casting."""
    catalogue = VoiceCatalogue()
    for voice in voices:
        entry = parse_voice_id(voice.get("name", ""))
        if not entry.speaker:
            continue
        emotion = entry.emotion if entry.emotion not in ("", "Default") else ""
        catalogue.by_key[(entry.model, entry.locale, entry.speaker, emotion)] = entry.name
        catalogue.speakers.setdefault((entry.model, entry.locale), {})[entry.speaker] = (
            _speaker_gender(entry.speaker)
        )
    return catalogue


def load_catalogue(language: str | None = None) -> VoiceCatalogue:
    """Fetch and cache the provider catalogue.

    Cached in Django's cache rather than per-process so every worker shares it,
    and because a narration session must never block on a REST round trip.
    """
    from django.core.cache import cache

    from . import get_tts_service

    cache_key = f"tts_catalogue:{language or 'all'}"
    voices = cache.get(cache_key)
    if voices is None:
        try:
            voices = get_tts_service().list_voices(language or None)
        except Exception:
            logger.warning("voice catalogue unavailable; auto-casting disabled",
                           exc_info=True)
            voices = []
        cache.set(cache_key, voices, 60 * 30)
    return build_catalogue(voices or [])


class VoiceCaster:
    """Assigns voices for one book's narration session.

    Construct once per reader session; ``voice_for(label)`` is then a dict
    lookup plus, for a character not seen before, one stable hash.
    """

    def __init__(
        self,
        narrator_voice: str,
        catalogue: VoiceCatalogue | None = None,
        language: str | None = None,
        min_confidence: float = 0.55,
    ):
        self.narrator_voice = narrator_voice
        self.narrator = parse_voice_id(narrator_voice)
        self.catalogue = catalogue if catalogue is not None else load_catalogue(language)
        self.min_confidence = min_confidence
        self._character_speaker: dict[str, str] = {}

    @property
    def available(self) -> bool:
        """False when the provider gave us nothing to cast with."""
        return bool(self.catalogue.by_key) and bool(self.narrator.speaker)

    def voice_for(self, label: dict | None) -> str:
        """Pick the voice for one segment's narration label."""
        if not label or not self.available:
            return self.narrator_voice

        confidence = float(label.get("confidence") or 0.0)
        gender = (label.get("gender") or NEUTRAL).lower()
        tone = (label.get("tone") or "neutral").lower()
        is_dialogue = bool(label.get("is_dialogue"))

        # Too unsure to act on: keep the reader's own voice.
        if confidence < self.min_confidence:
            return self.narrator_voice

        emotion = TONE_TO_EMOTION.get(tone, "")

        if not is_dialogue or gender == NEUTRAL:
            # Narration, or dialogue whose speaker we could not place: shade the
            # reader's own narrator rather than swapping the voice out.
            return self._emotive_narrator(emotion)

        speaker = self._speaker_for(label.get("speaker") or "", gender)
        if not speaker:
            return self._emotive_narrator(emotion)
        resolved = self.catalogue.resolve(
            self.narrator.model, self.narrator.locale, speaker, emotion
        )
        return resolved or self.narrator_voice

    # -- internals --------------------------------------------------------
    def _emotive_narrator(self, emotion: str) -> str:
        if not emotion:
            return self.narrator_voice
        resolved = self.catalogue.resolve(
            self.narrator.model, self.narrator.locale, self.narrator.speaker, emotion
        )
        return resolved or self.narrator_voice

    def _speaker_for(self, character: str, gender: str) -> str:
        """A stable provider speaker for this character, in this book."""
        pool = self.catalogue.speakers_of(self.narrator.model, self.narrator.locale, gender)
        if not pool:
            return ""
        # Keep dialogue audibly distinct from narration where we can afford to.
        distinct = [s for s in pool if s != self.narrator.speaker]
        pool = distinct or pool

        key = character.strip().lower()
        if not key:
            # An unnamed speaker of a known gender still deserves a consistent
            # voice within the session -- use the first of the pool.
            return pool[0]
        cached = self._character_speaker.get(key)
        if cached in pool:
            return cached
        # Deterministic in the name, so the cast survives restarts, workers and
        # re-reads (which keeps the synthesis cache useful).
        digest = hashlib.sha256(key.encode("utf-8")).digest()
        chosen = pool[digest[0] % len(pool)]
        self._character_speaker[key] = chosen
        return chosen
