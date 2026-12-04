"""Word lists behind the narration classifier.

Everything here is plain data so the classifier stays dependency-free and fast:
no model download, no tokenizer, no numpy. Lookups are set/dict hits.

The lists are deliberately small and high-precision. A word earns its place
only if it is a *reliable* signal in prose; ambiguous words ("cross", "blue",
"mad" as in "crazy") are left out, because a wrong voice switch is far more
jarring to a listener than a missed one.
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# Tone classes
#
# These are exactly the emotions the NVIDIA Magpie en-US voices expose
# (Angry / Calm / Happy / Sad / Fearful / Neutral), so a predicted tone always
# has somewhere to land. See bookshelf/tts/casting.py for the mapping.
# ---------------------------------------------------------------------------
NEUTRAL = "neutral"
CALM = "calm"
ANGRY = "angry"
HAPPY = "happy"
SAD = "sad"
FEARFUL = "fearful"

TONES = (NEUTRAL, CALM, ANGRY, HAPPY, SAD, FEARFUL)
EMOTIVE_TONES = (CALM, ANGRY, HAPPY, SAD, FEARFUL)

MALE = "male"
FEMALE = "female"
# "neutral" is the narrator / unknown speaker, not a third gender: it means
# "keep the reader's chosen narrator voice".
GENDER_NEUTRAL = "neutral"


# ---------------------------------------------------------------------------
# Dialogue tag verbs -> tone
#
# The speech verb is the single strongest tone signal in fiction: an author who
# writes "he snarled" has already done the classification for us.
# ---------------------------------------------------------------------------
SPEECH_VERB_TONE: dict[str, str] = {
    # anger
    "snapped": ANGRY, "snarled": ANGRY, "barked": ANGRY, "roared": ANGRY,
    "bellowed": ANGRY, "spat": ANGRY, "growled": ANGRY, "thundered": ANGRY,
    "raged": ANGRY, "scolded": ANGRY, "retorted": ANGRY, "hissed": ANGRY,
    "shouted": ANGRY, "yelled": ANGRY, "screamed": ANGRY, "demanded": ANGRY,
    "fumed": ANGRY, "accused": ANGRY,
    # joy
    "laughed": HAPPY, "chuckled": HAPPY, "giggled": HAPPY, "beamed": HAPPY,
    "grinned": HAPPY, "cheered": HAPPY, "exclaimed": HAPPY, "chirped": HAPPY,
    "enthused": HAPPY, "crowed": HAPPY, "teased": HAPPY, "joked": HAPPY,
    # sorrow
    "sobbed": SAD, "wept": SAD, "cried": SAD, "mourned": SAD, "sighed": SAD,
    "lamented": SAD, "moaned": SAD, "whimpered": SAD, "croaked": SAD,
    "faltered": SAD, "mumbled": SAD,
    # fear
    "stammered": FEARFUL, "stuttered": FEARFUL, "gasped": FEARFUL,
    "trembled": FEARFUL, "quavered": FEARFUL, "squeaked": FEARFUL,
    "blurted": FEARFUL, "shrieked": FEARFUL, "panicked": FEARFUL,
    "pleaded": FEARFUL, "begged": FEARFUL,
    # calm / measured
    # "whispered" sits here rather than under fear: in prose it is far more
    # often intimate or conspiratorial than frightened, and reading every
    # whisper in a terrified voice was the classifier's loudest early mistake.
    "whispered": CALM,
    "murmured": CALM, "soothed": CALM, "assured": CALM, "reassured": CALM,
    "mused": CALM, "reflected": CALM, "observed": CALM, "explained": CALM,
    "offered": CALM, "conceded": CALM, "breathed": CALM, "purred": CALM,
    # neutral reporting verbs: carry no tone but DO mark a dialogue tag
    "said": NEUTRAL, "asked": NEUTRAL, "replied": NEUTRAL, "answered": NEUTRAL,
    "added": NEUTRAL, "continued": NEUTRAL, "told": NEUTRAL, "stated": NEUTRAL,
    "remarked": NEUTRAL, "repeated": NEUTRAL, "announced": NEUTRAL,
    "responded": NEUTRAL, "put": NEUTRAL, "went": NEUTRAL, "noted": NEUTRAL,
    "called": NEUTRAL, "wondered": NEUTRAL, "began": NEUTRAL, "concluded": NEUTRAL,
    "insisted": NEUTRAL, "admitted": NEUTRAL, "agreed": NEUTRAL,
    "interrupted": NEUTRAL, "countered": NEUTRAL, "suggested": NEUTRAL,
}

#: Every verb that can introduce or close a line of dialogue.
SPEECH_VERBS = frozenset(SPEECH_VERB_TONE)

#: Verbs that almost only ever mean "spoke".
#:
#: Used when deciding whether a *name* belongs to a character at all. The full
#: set above includes workhorses like "went", "called", "began" and "told",
#: which are far more often ordinary verbs -- and which happily promoted
#: "Foundation began" and "Terminus called" into the cast list.
AMBIGUOUS_SPEECH_VERBS = frozenset({
    "went", "put", "called", "began", "told", "added", "continued", "noted",
    "agreed", "concluded", "shot", "offered", "observed", "reflected",
    "cried", "breathed", "faltered", "countered", "suggested",
    "announced", "repeated", "stated", "wondered", "admitted", "insisted",
    "scolded", "accused", "teased", "joked", "raged", "panicked", "trembled",
    "pleaded", "begged", "soothed", "assured", "reassured", "mourned",
    "lamented", "cheered", "beamed", "grinned", "laughed",
})
UNAMBIGUOUS_SPEECH_VERBS = SPEECH_VERBS - AMBIGUOUS_SPEECH_VERBS


# ---------------------------------------------------------------------------
# Tone lexicons (content words)
#
# Weighted in model.py; the value here is the per-hit strength, so a word that
# is almost always emotive ("furious") outranks one that merely leans that way
# ("annoyed").
# ---------------------------------------------------------------------------
TONE_LEXICON: dict[str, dict[str, float]] = {
    ANGRY: {
        "furious": 1.0, "enraged": 1.0, "outrage": 1.0, "outraged": 1.0,
        "rage": 1.0, "livid": 1.0, "seething": 1.0, "wrath": 1.0,
        "fury": 1.0, "hatred": 0.9, "hate": 0.8, "disgust": 0.7,
        "angry": 0.9, "anger": 0.9, "angrily": 0.9, "snarl": 0.8,
        "glare": 0.6, "glared": 0.6, "glaring": 0.6, "scowl": 0.7,
        "scowled": 0.7, "slammed": 0.6, "stormed": 0.6, "fist": 0.4,
        "betrayal": 0.6, "betrayed": 0.6, "idiot": 0.7, "fool": 0.5,
        "damn": 0.6, "hell": 0.4, "shut": 0.3, "insolent": 0.8,
        "contempt": 0.7, "bitter": 0.5, "bitterly": 0.6, "resent": 0.6,
        "accusation": 0.5, "threat": 0.5, "threatened": 0.5, "violence": 0.5,
    },
    HAPPY: {
        "delighted": 1.0, "joy": 1.0, "joyful": 1.0, "jubilant": 1.0,
        "elated": 1.0, "ecstatic": 1.0, "thrilled": 0.9, "glee": 0.9,
        "happy": 0.8, "happily": 0.8, "happiness": 0.8, "cheerful": 0.8,
        "laughter": 0.8, "laughing": 0.7, "smile": 0.5, "smiled": 0.5,
        "smiling": 0.5, "grin": 0.6, "grinning": 0.6, "wonderful": 0.7,
        "marvellous": 0.7, "marvelous": 0.7, "splendid": 0.7, "brilliant": 0.5,
        "celebrate": 0.7, "celebration": 0.7, "triumph": 0.6, "relief": 0.5,
        "warmth": 0.4, "affection": 0.5, "love": 0.4, "excited": 0.7,
        "excitement": 0.7, "congratulations": 0.9, "hooray": 1.0,
    },
    SAD: {
        "grief": 1.0, "sorrow": 1.0, "mourning": 1.0, "despair": 1.0,
        "anguish": 1.0, "heartbroken": 1.0, "weeping": 0.9, "tears": 0.8,
        "sad": 0.8, "sadly": 0.8, "sadness": 0.8, "wept": 0.9, "sob": 0.9,
        "sobbing": 0.9, "lonely": 0.7, "loneliness": 0.7, "miserable": 0.8,
        "misery": 0.8, "mourned": 0.9, "funeral": 0.6, "died": 0.5,
        "death": 0.4, "loss": 0.5, "lost": 0.3, "regret": 0.6,
        "hopeless": 0.8, "empty": 0.4, "ache": 0.5, "aching": 0.5,
        "farewell": 0.5, "goodbye": 0.4, "alone": 0.4, "gloom": 0.7,
    },
    FEARFUL: {
        "terror": 1.0, "terrified": 1.0, "horror": 1.0, "horrified": 1.0,
        "panic": 1.0, "panicked": 1.0, "dread": 0.9, "petrified": 1.0,
        "afraid": 0.8, "fear": 0.8, "fearful": 0.8, "frightened": 0.9,
        "scared": 0.8, "trembling": 0.8, "shaking": 0.5, "shudder": 0.7,
        "shuddered": 0.7, "nightmare": 0.7, "danger": 0.5, "dangerous": 0.4,
        "threatening": 0.4, "escape": 0.4, "run": 0.2, "scream": 0.6,
        "screaming": 0.7, "desperate": 0.6, "desperately": 0.6,
        "frantic": 0.7, "frantically": 0.7, "help": 0.3, "trapped": 0.6,
    },
    CALM: {
        "calm": 0.9, "calmly": 0.9, "quiet": 0.5, "quietly": 0.6,
        "peaceful": 0.9, "peace": 0.7, "gentle": 0.7, "gently": 0.7,
        "serene": 1.0, "tranquil": 1.0, "still": 0.3, "softly": 0.6,
        "soothing": 0.9, "patient": 0.5, "patiently": 0.6, "steady": 0.4,
        "slowly": 0.3, "warm": 0.3, "comfort": 0.5, "reassuring": 0.8,
        "thoughtful": 0.5, "thoughtfully": 0.6, "silence": 0.4,
        "restful": 0.8, "settled": 0.3, "content": 0.4,
    },
}

#: Flattened for one-pass scoring: word -> (tone, weight).
_FLAT_LEXICON: dict[str, tuple[str, float]] = {}
for _tone, _words in TONE_LEXICON.items():
    for _word, _weight in _words.items():
        # First tone wins on collision; the lists are curated not to overlap.
        _FLAT_LEXICON.setdefault(_word, (_tone, _weight))

LEXICON = _FLAT_LEXICON


INTENSIFIERS = frozenset({
    "very", "utterly", "absolutely", "completely", "deeply", "terribly",
    "incredibly", "extremely", "so", "such", "truly", "profoundly",
})

#: Emotion words that are idioms in the given context and carry no feeling:
#: "I'm afraid it's closed" is an apology, "I hate to ask" is politeness.
#: Keyed by the emotion word, valued by the preceding words that defuse it.
IDIOM_GUARDS: dict[str, frozenset[str]] = {
    "afraid": frozenset({"im", "i'm", "m", "are", "'re", "re", "youre"}),
    "hate": frozenset({"i", "we", "they", "youd", "would"}),
    "lost": frozenset({"had", "have", "has", "was", "were", "got"}),
    "run": frozenset({"to", "could", "would", "will", "can", "long"}),
    "help": frozenset({"to", "can", "could", "would", "will", "may"}),
    "still": frozenset({"was", "is", "are", "were", "and", "but", "it"}),
    "content": frozenset({"the", "its", "it's", "of", "a"}),
}

NEGATIONS = frozenset({
    "not", "no", "never", "nothing", "neither", "nor", "without",
    "hardly", "barely", "scarcely", "cannot", "cant", "wasnt", "isnt",
    "didnt", "dont", "wouldnt", "couldnt", "shouldnt", "wont",
})


# ---------------------------------------------------------------------------
# Gender signals
# ---------------------------------------------------------------------------
MALE_HONORIFICS = frozenset({
    "mr", "mister", "sir", "lord", "king", "prince", "duke", "father",
    "brother", "uncle", "grandfather", "grandpa", "dad", "papa", "master",
    "baron", "earl", "count", "emperor", "monsieur", "herr", "senor", "don",
})
FEMALE_HONORIFICS = frozenset({
    "mrs", "ms", "miss", "madam", "madame", "lady", "queen", "princess",
    "duchess", "mother", "sister", "aunt", "grandmother", "grandma", "mum",
    "mom", "mama", "mistress", "baroness", "countess", "empress", "nun",
    "frau", "senora", "senorita", "dona",
})
#: Honorifics that carry no gender on their own ("Dr.", "Captain", ...).
NEUTRAL_HONORIFICS = frozenset({
    "dr", "doctor", "prof", "professor", "captain", "commander", "colonel",
    "general", "major", "lieutenant", "sergeant", "admiral", "officer",
    "president", "chancellor", "minister", "director", "agent", "judge",
})
HONORIFICS = MALE_HONORIFICS | FEMALE_HONORIFICS | NEUTRAL_HONORIFICS

MALE_PRONOUNS = frozenset({"he", "him", "his", "himself"})
FEMALE_PRONOUNS = frozenset({"she", "her", "hers", "herself"})
# "they" is deliberately treated as unknown rather than neutral-by-default:
# it is just as often plural, and guessing wrong flips a character's voice.
UNKNOWN_PRONOUNS = frozenset({"they", "them", "their", "theirs", "themselves",
                              "i", "me", "my", "mine", "you", "your", "it"})
PRONOUNS = MALE_PRONOUNS | FEMALE_PRONOUNS | UNKNOWN_PRONOUNS

MALE_NOUNS = frozenset({
    "man", "men", "boy", "boys", "gentleman", "gentlemen", "husband", "son",
    "nephew", "widower", "lad", "fellow", "guy", "bloke", "chap",
})
FEMALE_NOUNS = frozenset({
    "woman", "women", "girl", "girls", "lady", "ladies", "wife", "daughter",
    "niece", "widow", "lass", "gal",
})


# ---------------------------------------------------------------------------
# A compact given-name gazetteer.
#
# Only a prior: the book's own pronoun evidence always outranks it (see
# characters.py), so an unusual name used for an unusual gender still resolves
# correctly once the text establishes it. Kept short on purpose -- the point is
# to cover the first mention of a common name before evidence accumulates.
# ---------------------------------------------------------------------------
_MALE_NAMES = """
james john robert michael william david richard joseph thomas charles
christopher daniel matthew anthony mark donald steven paul andrew joshua
kenneth kevin brian george timothy ronald edward jason jeffrey ryan jacob
gary nicholas eric jonathan stephen larry justin scott brandon benjamin
samuel frank gregory raymond alexander patrick jack dennis jerry tyler
aaron henry douglas peter adam nathan zachary walter kyle harold carl
jeremy keith roger gerald ethan arthur terry christian andrew joe albert
lawrence willie jesse bruce billy bryan ralph roy noah dylan eugene wayne
alan juan louis russell gabriel randy philip harry vincent bobby johnny
logan martin victor oliver ivan simon hugo felix leo max oscar theodore
elijah caleb isaac luke owen levi julian lucas mason liam evan colin
nathaniel sebastian dominic cole miles wesley graham desmond malcolm
hari salvor gaal lewis preben jerril linge bel sutt mallow ponyets
abbott rupert clive nigel giles roland percy cedric alastair angus duncan
"""
_FEMALE_NAMES = """
mary patricia jennifer linda elizabeth barbara susan jessica sarah karen
nancy lisa margaret betty sandra ashley dorothy kimberly emily donna
michelle carol amanda melissa deborah stephanie rebecca laura sharon
cynthia kathleen amy angela shirley anna ruth brenda pamela nicole
katherine virginia catherine christine samantha debra janet rachel carolyn
emma maria heather diane julie joyce victoria olivia kelly christina
lauren joan evelyn judith megan andrea cheryl hannah martha jacqueline
frances gloria ann teresa kathryn sara janice jean alice madison doris
abigail julia judy grace denise amber marilyn danielle beverly charlotte
theresa sophia marie diana brittany natalie isabella chloe zoe lily
eleanor clara nora ivy maya ruby alma elena sofia camila valentina
bayta arcadia callia lathan wanda ducem toran magnifico
irene helena cassandra penelope rosalind beatrice imogen clarissa
"""
GIVEN_NAME_GENDER: dict[str, str] = {}
for _n in _MALE_NAMES.split():
    GIVEN_NAME_GENDER[_n] = MALE
for _n in _FEMALE_NAMES.split():
    # A name appearing in both lists is genuinely ambiguous; drop it rather
    # than let list order decide.
    if _n in GIVEN_NAME_GENDER:
        GIVEN_NAME_GENDER.pop(_n)
    else:
        GIVEN_NAME_GENDER[_n] = FEMALE


# ---------------------------------------------------------------------------
# Capitalised words that are NOT character names.
#
# Without this the gazetteer fills up with "The", "But", "Chapter" and every
# place name, and speaker attribution starts picking them.
# ---------------------------------------------------------------------------
NAME_STOPWORDS = frozenset("""
the a an and but or so yet for nor if then than that this these those
there here when where while what which who whom whose why how
i you he she it we they me him her us them my your his its our their
is are was were be been being am do does did have has had will would
shall should can could may might must
chapter part book section page volume prologue epilogue contents appendix
introduction foreword afterword preface index note notes
monday tuesday wednesday thursday friday saturday sunday
january february march april may june july august september october
november december
yes no oh ah well now just only also even still again very too
one two three four five six seven eight nine ten
god lord heaven earth hell sir madam mister
""".split())
