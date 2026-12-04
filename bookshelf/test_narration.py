"""Tests for narration labelling and voice casting.

These are the two pieces that decide what a listener actually hears, so the
tests are written around behaviour a reader would notice: the right person
gets the right voice, a wrong guess falls back to the narrator rather than
inventing one, and nothing here is slow enough to affect playback.
"""

from __future__ import annotations

import time

from django.test import SimpleTestCase, TestCase, override_settings

from .narration import classify_segment, classify_segments
from .narration.characters import build_character_index
from .narration.classifier import _ConversationState
from .narration.lexicon import ANGRY, NEUTRAL
from .narration.model import extract_features, score_tone
from .tts.casting import VoiceCaster, build_catalogue, parse_voice_id


def _catalogue():
    """A stand-in for the live NVIDIA en-US Magpie catalogue."""
    names = []
    for speaker, emotions in {
        "Aria": ["", "Angry", "Calm", "Neutral", "Sad"],
        "Mia": ["", "Angry", "Calm", "Neutral", "Sad"],
        "Sofia": ["", "Angry", "Calm", "Fearful", "Neutral"],
        "Jason": ["", "Angry", "Calm", "Happy", "Neutral"],
        "Leo": ["", "Angry", "Calm", "Neutral", "Sad"],
        "Ray": ["", "Angry", "Calm", "Fearful", "Neutral"],
    }.items():
        for emotion in emotions:
            suffix = f".{emotion}" if emotion else ""
            names.append({"name": f"Magpie-Multilingual.EN-US.{speaker}{suffix}"})
    return build_catalogue(names)


class CharacterIndexTests(SimpleTestCase):
    def test_learns_gender_from_pronouns(self):
        texts = [
            '"We leave at dawn," said Kesh. He checked the straps on his pack.',
            'Kesh said nothing. He had already decided.',
            '"Not without me," Vela replied. She folded her arms.',
            'Vela said it again, and she meant it.',
        ]
        index = build_character_index(texts)
        self.assertEqual(index.lookup("Kesh")[0], "male")
        self.assertEqual(index.lookup("Vela")[0], "female")

    def test_honorific_outweighs_a_stray_pronoun(self):
        texts = [
            '"Sit down," said Mrs. Thorne. He was already standing.',
            'Mrs. Thorne said it twice.',
            'Mrs. Thorne asked again.',
        ]
        index = build_character_index(texts)
        self.assertEqual(index.lookup("Thorne")[0], "female")

    def test_places_are_not_characters(self):
        # Trantor is mentioned constantly and never speaks: it must not end up
        # in the cast, or narration about it would be read in a character's
        # voice.
        texts = [
            "Trantor was the centre of the Empire, and he knew it.",
            "Trantor stretched from pole to pole.",
            "Nobody leaves Trantor. Trantor is the Empire.",
            '"Trantor is doomed," said Seldon. He said it calmly.',
            "Seldon said it again.",
        ] * 2
        index = build_character_index(texts)
        self.assertEqual(index.lookup("Trantor")[0], "neutral")
        self.assertEqual(index.lookup("Seldon")[0], "male")

    def test_contractions_are_not_names(self):
        texts = ["I'm leaving. I'm not coming back. It's over. It's done."] * 3
        index = build_character_index(texts)
        self.assertNotIn("i'm", index.by_name)
        self.assertNotIn("it's", index.by_name)


class ToneModelTests(SimpleTestCase):
    def test_a_plain_sentence_is_neutral(self):
        tone, _ = score_tone("He walked to the door and opened it.")
        self.assertEqual(tone, "neutral")

    def test_an_angry_speech_verb_wins(self):
        tone, confidence = score_tone("Get out.", speech_verb_tone="angry")
        self.assertEqual(tone, "angry")
        self.assertGreater(confidence, 0.5)

    def test_negation_defuses_an_emotion_word(self):
        angry, _ = score_tone("I am not angry with you at all, truly.")
        self.assertEqual(angry, "neutral")

    def test_idiomatic_afraid_is_not_fear(self):
        tone, _ = score_tone("I'm afraid the shop is closed until Monday.")
        self.assertEqual(tone, "neutral")

    def test_all_caps_title_is_not_shouting(self):
        tone, _ = score_tone("PART III THE MERCHANT PRINCES")
        self.assertEqual(tone, "neutral")


class ClassifySegmentTests(SimpleTestCase):
    def test_headings_are_never_coloured(self):
        label = classify_segment("CHAPTER ONE", kind="heading")
        self.assertFalse(label.is_dialogue)
        self.assertEqual(label.tone, "neutral")
        self.assertEqual(label.gender, "neutral")

    def test_dialogue_with_a_gendered_pronoun_tag(self):
        label = classify_segment('"Stop right there," he snapped.')
        self.assertTrue(label.is_dialogue)
        self.assertEqual(label.gender, "male")
        self.assertEqual(label.tone, "angry")

    def test_narration_is_not_dialogue(self):
        label = classify_segment("The rain had not stopped since Tuesday.")
        self.assertFalse(label.is_dialogue)
        self.assertEqual(label.gender, "neutral")

    def test_a_quoted_scream_inside_narration_does_not_set_the_tag(self):
        # The speech verb must come from the narrator's framing, not from
        # inside the quotes -- otherwise quoting someone shouting makes the
        # quoting character shout.
        label = classify_segment('"He screamed at me," she said quietly.')
        self.assertEqual(label.gender, "female")

    def test_first_person_stays_on_the_narrator(self):
        label = classify_segment('"We should go," I said.')
        self.assertEqual(label.gender, "neutral")

    def test_untagged_dialogue_follows_the_conversation(self):
        texts = [
            '"Where have you been?" asked Marek. He had been waiting an hour.',
            'Marek said it again, and he meant it.',
            '"Out," said Ilsa. She did not look up.',
            'Ilsa said nothing more. She left.',
            '"That is not an answer."',
        ]
        labels, _ = classify_segments(texts)
        # The last line has no tag at all; it should land on one of the two
        # people who have been speaking rather than on the narrator.
        self.assertTrue(labels[-1].is_dialogue)
        self.assertIn(labels[-1].gender, {"male", "female"})

    def test_speakers_do_not_leak_across_chapters(self):
        texts = [
            '"Hello," said Marek. He waved.',
            'Marek said it again. He waved again.',
            '"Nobody here."',
        ]
        labels, _ = classify_segments(texts, chapter_indices=[0, 0, 1])
        self.assertEqual(labels[-1].gender, "neutral")


class VoiceCastingTests(SimpleTestCase):
    def setUp(self):
        self.catalogue = _catalogue()
        self.narrator = "Magpie-Multilingual.EN-US.Ray"

    def caster(self, **kwargs):
        return VoiceCaster(self.narrator, catalogue=self.catalogue, **kwargs)

    def test_parse_voice_id(self):
        entry = parse_voice_id("Magpie-Multilingual.EN-US.Mia.Calm")
        self.assertEqual(entry.speaker, "Mia")
        self.assertEqual(entry.emotion, "Calm")
        self.assertEqual(entry.locale, "EN-US")

    def test_no_label_keeps_the_narrator(self):
        self.assertEqual(self.caster().voice_for(None), self.narrator)

    def test_low_confidence_keeps_the_narrator(self):
        label = {"is_dialogue": True, "gender": "female", "tone": "angry",
                 "confidence": 0.1, "speaker": "Vela"}
        self.assertEqual(self.caster().voice_for(label), self.narrator)

    def test_a_woman_gets_a_female_voice(self):
        label = {"is_dialogue": True, "gender": "female", "tone": "angry",
                 "confidence": 0.9, "speaker": "Vela"}
        voice = self.caster().voice_for(label)
        self.assertIn(parse_voice_id(voice).speaker, {"Aria", "Mia", "Sofia"})
        self.assertEqual(parse_voice_id(voice).emotion, "Angry")

    def test_a_character_keeps_the_same_voice(self):
        caster = self.caster()
        label = {"is_dialogue": True, "gender": "female", "tone": "neutral",
                 "confidence": 0.9, "speaker": "Vela"}
        first = caster.voice_for(label)
        for _ in range(5):
            self.assertEqual(caster.voice_for(label), first)
        # ...and the choice survives a new session, which keeps the synthesis
        # cache useful on a re-read.
        self.assertEqual(self.caster().voice_for(label), first)

    def test_two_characters_get_different_voices_when_possible(self):
        caster = self.caster()
        base = {"is_dialogue": True, "gender": "female", "tone": "neutral",
                "confidence": 0.9}
        voices = {
            parse_voice_id(caster.voice_for({**base, "speaker": name})).speaker
            for name in ("Vela", "Ilsa", "Mara", "Senna")
        }
        self.assertGreater(len(voices), 1)

    def test_dialogue_avoids_the_narrator_speaker(self):
        caster = self.caster()
        label = {"is_dialogue": True, "gender": "male", "tone": "neutral",
                 "confidence": 0.9, "speaker": "Marek"}
        chosen = parse_voice_id(caster.voice_for(label)).speaker
        self.assertNotEqual(chosen, "Ray")

    def test_unsupported_emotion_falls_back_within_its_family(self):
        # Only Jason can do Happy; a happy *woman* must not become angry.
        label = {"is_dialogue": True, "gender": "female", "tone": "happy",
                 "confidence": 0.9, "speaker": "Vela"}
        voice = self.caster().voice_for(label)
        self.assertIn(parse_voice_id(voice).emotion, {"Happy", "Calm", "Neutral", ""})

    def test_narration_shades_the_narrator_rather_than_recasting(self):
        label = {"is_dialogue": False, "gender": "neutral", "tone": "angry",
                 "confidence": 0.9, "speaker": ""}
        voice = parse_voice_id(self.caster().voice_for(label))
        self.assertEqual(voice.speaker, "Ray")
        self.assertEqual(voice.emotion, "Angry")

    def test_an_empty_catalogue_disables_casting(self):
        caster = VoiceCaster(self.narrator, catalogue=build_catalogue([]))
        self.assertFalse(caster.available)
        label = {"is_dialogue": True, "gender": "female", "tone": "angry",
                 "confidence": 0.9, "speaker": "Vela"}
        self.assertEqual(caster.voice_for(label), self.narrator)

    @override_settings(TTS_VOICE_GENDERS={"Ray": "female"})
    def test_speaker_genders_can_be_overridden_in_settings(self):
        catalogue = _catalogue()
        self.assertIn("Ray", catalogue.speakers_of("Magpie-Multilingual", "EN-US", "female"))


class NarrationPerformanceTests(SimpleTestCase):
    """The whole point is that playback pays nothing for this."""

    def test_classifying_a_novel_is_fast(self):
        texts = [
            '"Where have you been?" asked Marek, and he was not pleased.',
            "The rain had not stopped since Tuesday, and the road was gone.",
            '"Out," said Ilsa. She did not look up from the fire.',
            "He considered the map for a long time without speaking.",
        ] * 750  # 3,000 segments: a full-length novel
        start = time.perf_counter()
        labels, _ = classify_segments(texts)
        elapsed = time.perf_counter() - start
        self.assertEqual(len(labels), len(texts))
        # Generous: measured at ~0.1 ms/segment, and it runs at parse time.
        self.assertLess(elapsed, 10.0, f"classification took {elapsed:.1f}s")


class NarrationStorageTests(TestCase):
    def test_labels_are_attached_to_parsed_segments(self):
        from .parsing.segments import Segment
        from .services import annotate_narration

        texts = [
            '"Get out," Marek snarled. He did not look at her.',
            "The door closed behind him.",
            'Marek said it again, and he meant every word.',
        ]
        segments = [
            Segment(index=i, kind="paragraph", level=None, text=t,
                    chapter_index=0, page=None, char_count=len(t))
            for i, t in enumerate(texts)
        ]
        characters = annotate_narration(segments)
        self.assertEqual(characters.get("Marek"), "male")
        self.assertIsNotNone(segments[0].narration)
        self.assertEqual(segments[0].narration["tone"], "angry")
        # Plain narration stores nothing, so a novel does not grow a label per
        # paragraph for no information.
        self.assertIsNone(segments[1].narration)
        self.assertNotIn("narration", segments[1].to_dict())


class CapitalsTests(TestCase):
    """Capitals in prose are typography; capitals in speech are volume."""

    def test_imprint_page_is_not_angry(self):
        text = (
            "CROWN BUSINESS is a trademark and CROWN and the Rising Sun "
            "colophon are trademarks of Penguin Random House LLC."
        )
        tone, _ = score_tone(text)
        self.assertEqual(tone, NEUTRAL)

    def test_small_caps_chapter_opening_is_not_angry(self):
        text = "E VERY MOMENT IN BUSINESS happens only once, and never again."
        tone, _ = score_tone(text)
        self.assertEqual(tone, NEUTRAL)

    def test_shouting_with_an_exclamation_still_reads_as_anger(self):
        tone, confidence = score_tone('"GET OUT OF MY HOUSE!"', "angry")
        self.assertEqual(tone, ANGRY)
        self.assertGreater(confidence, 0.5)

    def test_shouting_inside_quotes_counts_without_an_exclamation(self):
        features = extract_features('"I SAID STOP," she repeated.')
        self.assertIn("punct.shout", features)

    def test_an_acronym_is_not_a_shout(self):
        features = extract_features("The CEO and the CFO met the FBI.")
        self.assertNotIn("punct.shout", features)

    def test_one_quoted_shout_does_not_colour_a_whole_paragraph(self):
        text = (
            "At PayPal, I once interviewed a physics PhD for an engineering "
            "job. Halfway through my first question, he shouted, \"Stop! I "
            "already know what you're going to ask!\" But he was wrong. It "
            "was the easiest no-hire decision I have ever made, and I have "
            "made a great many hiring decisions over the years since then."
        )
        tone, _ = score_tone(text)
        self.assertEqual(tone, NEUTRAL)
