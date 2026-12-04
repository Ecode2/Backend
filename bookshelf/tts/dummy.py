"""Dummy TTS provider for local dev / tests without cloud credentials.

Returns a small silent MP3 frame so the audio pipeline and WS protocol can be
exercised end-to-end offline.
"""

from __future__ import annotations

from .base import TTSService, SynthesisResult

# A single silent MPEG-1 Layer III frame (very small, decodable by browsers).
_SILENT_MP3_FRAME = bytes.fromhex(
    "fffb9064000000000000000000000000000000000000000000000000000000000000"
    "00000000000000000000000000000000000000000000000000000000000000000000"
)


class DummyTTSService(TTSService):
    encoding = "MP3"

    def synthesize(self, text, voice=None, language=None):
        # Scale length roughly with word count so the scrubber advances.
        frames = max(1, len(text.split()))
        audio = _SILENT_MP3_FRAME * frames
        return SynthesisResult(audio=audio, duration_ms=frames * 120, encoding="MP3")

    def list_voices(self, language=None):
        """A stand-in catalogue shaped like the real one.

        Automatic casting reads the speaker and emotion out of the voice *id*
        ("Magpie-Multilingual.EN-US.Mia.Angry"), so a dummy catalogue of flat
        names like "dummy-voice-a" silently disabled the whole feature
        offline -- it could only ever be exercised against the cloud. These
        are the same ids the provider publishes, so the casting path is the
        real one; only the audio is silent.
        """
        speakers = ("Mia", "Aria", "Sofia", "Jason", "Leo", "Ray")
        emotions = ("", "Calm", "Angry", "Happy", "Sad", "Fearful")
        return [
            {
                "name": f"Magpie-Multilingual.EN-US.{speaker}"
                        + (f".{emotion}" if emotion else ""),
                "language_codes": ["en-US"],
                "ssml_gender": "UNSPECIFIED",
                # The picker groups by speaker and labels the variants by
                # emotion; without these the list degenerates into one group
                # per raw voice id.
                "speaker": speaker,
                "emotion": emotion or "Default",
                "model": "Magpie-Multilingual",
            }
            for speaker in speakers
            for emotion in emotions
        ]
