"""Telugu for JARVIS, on this PC only.

Whisper's English model hears the name "Jarvis" in Telugu speech too, but not
the rest. A second recogniser (a NeMo conformer with CTC, about 130 MB, no
graphics card) writes the Telugu; English words in it come out in Telugu
letters ("బ్రౌజర్ ఓపెన్ చేయి"). It never makes up sentences on noise.

`command` turns the everyday requests (open, close, left and right, screens,
bigger, scroll, stop, play a video) into the English ones JARVIS does at once, without a
model. Any other Telugu request goes to the model as it was said: see `task`.
"""

from __future__ import annotations

import difflib
import logging
import os
import re
import threading
import unicodedata
from pathlib import Path

import numpy as np

MODEL = Path(os.environ.get("JARVIS_TELUGU_MODEL") or r"C:\Master-AI\local_runtime\speech_recognition\telugu")
RATE = 16_000
log = logging.getLogger("jarvis")


class Recogniser:
    """Loads in the background; "" until then, and when it is not installed."""

    def __init__(self, folder: Path = MODEL):
        self.folder, self.model = folder, None
        self.lock = threading.Lock()

    def load(self) -> bool:
        if not (self.folder / "model.int8.onnx").is_file():
            log.info("no Telugu model: English only")
            return False
        try:
            import onnx_asr
            import onnxruntime

            options = onnxruntime.SessionOptions()
            options.intra_op_num_threads = 4
            # Threads that wait do not spin: the laptop stays cool between commands.
            options.add_session_config_entry("session.intra_op.allow_spinning", "0")
            self.model = onnx_asr.load_model(
                "nemo-conformer-ctc",
                path=self.folder,
                quantization="int8",
                providers=["CPUExecutionProvider"],
                sess_options=options,
            )
            self.hear(np.zeros(RATE, np.int16))
            log.info("Telugu is ready")
            return True
        except Exception as exc:
            self.model = None
            log.warning("Telugu is not available (%s)", type(exc).__name__)
            return False

    def hear(self, pcm16: np.ndarray) -> str:
        if self.model is None or pcm16 is None:
            return ""
        with self.lock:
            return tidy(self.model.recognize(pcm16.astype(np.float32) / 32768.0, sample_rate=RATE))


def tidy(text: str) -> str:
    """The recogniser sometimes writes a vowel sign twice ("చేిి")."""
    text = unicodedata.normalize("NFC", text).replace("\u200c", "").replace("\u200d", "")
    return " ".join(re.sub(r"([\u0c02\u0c3e-\u0c4d])[\u0c3e-\u0c4d]+", r"\1", text).split())


# జార్విస్, and how it is written at times: జార్వీస్, జార్వస్, జార్మిస్, జార్నీస్, జార్స్.
_NAME = re.compile(
    r"^(?:(?:హే|హేయ్|హాయ్|హలో|ఓకే|ఓ)\s+)?(?:జా?|చా|గా)ర్(?:[వమనబ][ిీ](?:స్|సు|జ్|ష్)|(?:[వమనబ][ిీ]?(?:స్|స)?|స్)(?=\s|$))\s*"
)
_NAMED = re.compile(rf"(?:(?<=\s)|^){_NAME.pattern[1:]}")
# What is left of the name when its start was not heard.
_PIECE = re.compile(r"^(?:[జచసగ][^\s]{0,3}స్|జ్?యా?విస్|[జా]{0,2}వ[ిీ](?!\s+ఎస్)|విస్|స్|మ్)\s+")


def after_name(text: str) -> str | None:
    """What was said after "Jarvis"; None when the name is not at the start."""
    m = _NAME.match(text)
    return text[m.end() :] if m else None


def from_name(text: str) -> str:
    """`text` from "Jarvis" on, when it comes after the words of a song or a video."""
    m = _NAMED.search(text)
    return text[m.start() :] if m else text


def without_name(text: str) -> str:
    """`text` without "Jarvis", whole or a piece of it, for speech that is known to begin with it."""
    rest = after_name(text)
    return _PIECE.sub("", text) if rest is None else rest


# Words only Telugu speech has. The recogniser writes English in Telugu letters
# too ("ఓపెన్ ద బ్రౌజర్"), so the letters alone say nothing.
_TELUGU = re.compile(
    r"(?:^|\s)(?:"
    # do, put, close, open, stop, search, see, say, write, send, want, go, bring, take, give, play
    r"చ[ేె]య|చ[ేె]య్|చ[ేె]సి|చ[ేె]సె|చ[ేె]స్త|చ[ేె]యి|చేి|పెట్ట|పెటి|ఉంచ|మూస|మూయ|తెరువ|తెరవ|తెరిచ|తెరు|ఆపు|ఆపె|ఆపే|ఆగు|ఆగి"
    r"|వెతు|వెదు|చూడ|చూపి|చూసి|చెప్ప|చెప్పు|రాయ|రాసి|పంప|కావాల|వెళ్ళ|వెళ్ల|వెళ్లి|వెళ్ళి|తీసు|తియ్య|తీయ|ఇవ్వ|మార్చ|జరుప|ప్లే\s+చ|వద్దు|చాలు|ఉండా|వినిపి|పాడ"
    # is, what, how, where, when, why, who, how much
    r"|ఉంది|ఉన్న|ఏంటి|ఏమి|ఏమిటి|ఏం\s|ఎలా|ఎక్కడ|ఎప్పుడ|ఎందుకు|ఎవరు|ఎంత|ఎన్ని"
    # right, left, big, small, down, up, today, tomorrow, first, second, other
    r"|చై\s|చ[ేె]\s|కుడి|ఎడమ|ఎడ\s|ఎడవై|పెద్ద|చిన్న|కింద|క్రింద|పైకి|పైన|వైపు|పక్క|ఈ\s*రోజు|రేపు|నిన్న|మొదటి|రెండ|వేరే|ఇంకో"
    # this, that, my, me, and the like
    r"|ఇది|అది|దీన్ని|దాన్ని|ఇక్కడ|అక్కడ|నాకు|నా\s|నేను|మనం|మీరు|అని\s|అన్ని\s|కొంచెం|ఒకసారి|తర్వాత|మరియు|గురించి|కోసం"
    r")"
)


def is_telugu(text: str) -> bool:
    return bool(_TELUGU.search(f"{text} "))


_LOOSE = str.maketrans(
    {
        "ీ": "ి", "ూ": "ు", "ే": "ె", "ో": "ొ", "ా": None, "ం": "న", "ఖ": "క", "ఘ": "గ", "ఛ": "చ", "ఝ": "జ", "ఠ": "ట",
        "ఢ": "డ", "థ": "త", "ధ": "ద", "ఫ": "ప", "భ": "బ", "ష": "స", "శ": "స", "ణ": "న", "ళ": "ల", "ఱ": "ర", "్": None,
        "ఏ": "ఎ", "ఓ": "ఒ", "ఆ": "అ", "ఈ": "ఇ", "ఊ": "ఉ", "ౌ": "ొ", "ై": "ి", "జ": "స",
    }
)  # fmt: skip


def loose(text: str) -> str:
    """A spelling without what the recogniser is unsure of: long and short
    vowels, doubled and breathed letters."""
    return re.sub(r"(.)\1+", r"\1", text.translate(_LOOSE)).replace(" ", "")


# English names as they are said, in Telugu letters. Anything else: the model.
_NAMES = {
    "browser": "బ్రౌజర్ బ్రౌసర్ బౌజర్ బలజర్",
    "YouTube": "యూట్యూబ్",
    "WhatsApp": "వాట్సాప్ వాట్సప్ వాట్సాప్",
    "File Explorer": "ఫైల్ఎక్స్ప్లోరర్ ఫైలుఎక్స్పోరర్ ఫైల్మేనేజర్ ఎక్స్ప్లోరర్",
    "Notepad": "నోట్ప్యాడ్ నోడ్ప్యాడ్",
    "Google": "గూగుల్",
    "Gmail": "జీమెయిల్",
    "Microsoft Edge": "మైక్రోసాఫ్ట్ఎడ్జ్ ఎడ్జ్",
    "Chrome": "క్రోమ్ గూగుల్క్రోమ్",
    "Calculator": "క్యాలిక్యులేటర్ కాలిక్యులేటర్",
    "Settings": "సెట్టింగ్స్",
    "Downloads": "డౌన్లోడ్స్ డౌన్లోడ్",
    "Documents": "డాక్యుమెంట్స్",
    "Pictures": "పిక్చర్స్ ఫోటోలు ఫోటోస్",
    "Videos": "వీడియోస్ వీడియోలు",
    "Desktop": "డెస్క్టాప్",
    "VS Code": "విఎస్కోడ్ వీఎస్కోడ్ విజువల్స్టూడియోకోడ్",
    "CapCut": "క్యాప్కట్ కాప్కట్",
    "Word": "వర్డ్",
    "Excel": "ఎక్సెల్",
    "PowerPoint": "పవర్పాయింట్",
    "Paint": "పెయింట్",
    "Camera": "కెమెరా",
    "Facebook": "ఫేస్బుక్",
    "Instagram": "ఇన్స్టాగ్రామ్ ఇన్స్టా",
    "ChatGPT": "చాట్జీపీటీ",
}
_KNOWN = [(loose(said), name) for name, spelled in _NAMES.items() for said in spelled.split()]


def name_in_english(text: str) -> str | None:
    """The app or site a Telugu spelling names; None when not sure."""
    said = loose(text)
    if len(said) < 3:
        return None
    score, name = max((difflib.SequenceMatcher(None, said, k).ratio(), n) for k, n in _KNOWN)
    return name if score >= 0.78 else None


_DO = r"\s*(?:చై|చ[ేె](?:య్?య?[ిీుం]?|యండి|యాలి|సెయ్|సేయ్|సెయి|ి|య్యండి)?|ఛేయి)"
_END = r"(?:\s+(?:ప్లీజ్|జార్విస్))?$"
_STOP = re.compile(
    rf"^(?:ఆపు|ఆపండి|ఆప[ేె]య్?[ిీ]?|ఆగు|ఆగండి|ఆగిపో|స్టాప్(?:{_DO})?|వద్దు|చాలు|క్యాన్సిల్(?:{_DO})?|క్యాన్సల్(?:{_DO})?){_END}"
)
_RIGHT = r"(?:కుడి|రైట్)(?:\s*(?:వైపు|పక్క|సైడ్|సైడు|భాగం))?(?:\s*(?:లో|కి|కు|న|ని))?"
_LEFT = r"(?:ఎడమ|ఎడం|ఎడ|లెఫ్ట్)(?:\s*(?:వైపు|పక్క|సైడ్|సైడు|భాగం))?(?:\s*(?:లో|కి|కు|న|ని))?"
_SCREEN = r"(?:స్క్రీన్|స్క్రీను|మానిటర్)"
_AT = r"(?:\s*(?:లో|లోకి|కి|కు|మీద|పైన|పై|ని))?"
_LAPTOP, _HP = r"ల్యా?ప్\s?టా?ప్", r"(?:హెచ్|ఎచ్|హెచ)\s?పి|(?:హెచ్|ఎచ్)\s?పీ"
_FIRST = rf"(?:(?:మొదటి|ఫస్ట్|మెయిన్|{_LAPTOP})\s*{_SCREEN}|{_SCREEN}\s*(?:వన్|ఒకటి|1)|{_LAPTOP}(?=\s*(?:లో|మీద|పైన))){_AT}"
_SECOND = rf"(?:(?:రెండో|రెండవ|రెండు|సెకండ్|{_HP})\s*{_SCREEN}|{_SCREEN}\s*(?:టూ|టు|రెండు|2)|(?:{_HP})(?=\s*(?:లో|మీద|పైన))){_AT}"
_LEFT_SCREEN, _RIGHT_SCREEN = (
    rf"(?:{side})(?:\s*(?:వైపు|పక్క|సైడ్|సైడు))?\s*(?:ఉన్న\s*)?{_SCREEN}{_AT}" for side in ("ఎడమ|ఎడం|ఎడ|లెఫ్ట్", "కుడి|రైట్")
)
_OTHER = rf"(?:వేరే|ఇంకో|అదర్|పక్క|మరో)\s*{_SCREEN}{_AT}"
_PUT = (
    r"(?:\s*(?:పెట్ట[ుి]?|పెట్టండి|[పవ]ెట్?[ిు]|పెట్టెయ్|పెట్టేయ్|ఉంచు|ఉంచండి|ఉండాలి|జరుపు|జరపండి|మార్చు|పంపు|పంపించు|వెయ్యి|వెయ్|వేయి|కీప్|మూవ్)(?:%s)?)"
    % _DO
)
_SCREENS = (("first", _FIRST), ("second", _SECOND), ("left_screen", _LEFT_SCREEN), ("right_screen", _RIGHT_SCREEN))
_PLACES = (*_SCREENS, ("other", _OTHER), ("right", _RIGHT), ("left", _LEFT))
_ON_SCREEN = re.compile(rf"(?:^|\s)(?:{'|'.join(f'(?P<{n}>{rx})' for n, rx in _SCREENS)})(?=\s|$)")
# The side names it; the verb after it may be any short word ("పెట్టు" is heard as "ఉటి").
_PUT_THERE = re.compile(
    rf"^(?P<what>.*?)\s*(?:{'|'.join(f'(?P<{n}>{rx})' for n, rx in _PLACES)})(?:{_PUT}|{_DO}|\s+[^\s]{{1,5}})?{_END}"
)
_IN_ENGLISH = {
    "first": "on the first screen",
    "second": "on the second screen",
    "left_screen": "on the left screen",
    "right_screen": "on the right screen",
    "other": "on the other screen",
    "right": "on the right side",
    "left": "on the left side",
}
# "ఛానల్ ఓపెన్" run together is heard as "ఛానల్ లోపన్".
_OPENED = r"(?:ల?ఓప[ెి]?న్|లోప[ెి]?న్)"
_OPEN = re.compile(rf"^(?P<what>.+?)\s*(?:(?:{_OPENED}|స్టార్ట్|ఓపించ)(?:{_DO})?|తెర[ువ]\S{{0,5}}){_END}")
_CLOSE = re.compile(rf"^(?P<what>.+?)\s*(?:(?:క్లోజ్|బంద్)(?:{_DO})?|మూస(?:ె|ే)(?:య్?య?[ిీు]?)?|మూసివేయి|మూయి|మూయండి|మూసేయండి){_END}")
_FULL = re.compile(rf"^(?P<what>.*?)\s*(?:(?:మ్యాక్సిమైజ్|మాక్సిమైజ్|మ్యాక్సిమైస్|పెద్దది|పెద్దగా|పెద్ద|ఫుల్\s*{_SCREEN})(?:{_DO}|{_PUT})){_END}")
_HIDE = re.compile(rf"^(?P<what>.*?)\s*(?:(?:మినిమైజ్|మినిమైస్|చిన్నది|చిన్నగా)(?:{_DO}|{_PUT})|దాచు|దాచెయ్){_END}")
_SCROLL = re.compile(
    rf"^(?:(?P<down>కిందకి|కిందికి|క్రిందకి|కింద|కిందకు|డౌన్)|(?P<up>పైకి|పైన|అప్))\s*"
    rf"(?:స్క\S{{1,6}}(?:{_DO})?|జరుపు|వెళ్ళు|వెళ్లు|పో|రా){_END}"
)
_SEARCH = re.compile(
    rf"^(?P<site>యూట్యూబ్|గూగుల్)\s*(?:లో|లోకి|ఓపెన్\s*చేసి)?\s*(?P<what>.+?)\s*(?:ని|కోసం|అని|వీడియోస్)?\s*"
    rf"(?:వెతుకు|వెదుకు|వెతకండి|వెతికి\s*చూపించు|సెర్చ్(?:{_DO})?|చూపించు|చూపు|ఓపెన్(?:{_DO})?){_END}"
)
_SIDE_THEN = re.compile(rf"^(?:(?P<left>{_LEFT})|(?P<right>{_RIGHT}))\s+(?P<rest>\S.*)$")
# Only a screen: from now on everything opens there.
_USE = re.compile(rf"^(?:(?:అన్ని|అన్నీ|ఎప్పుడు|ఎప్పుడూ|మాత్రమే)\s+)*(?:{_OPENED}(?:{_DO})?|వాడ\S{{0,3}}|యూస్(?:{_DO})?){_END}")
_VIDEOS, _SOUND = r"(?:వీడియో|పాట|సాంగ్|మ్యూజిక్)(?:ని|ను)?", r"(?:సౌండ్|వాల్యూ?మ్|వాల్యూం|శబ్దం)(?:ని|ను)?"
# Requests done at once (jarvis_controls), in English.
_QUICK = [
    (re.compile(rf"^(?:{rx}){_END}"), english)
    for rx, english in (
        (rf"(?:\S{{0,8}}డ్\s*|ప్రకటన\s*)?(?:ని|ను)?\s*స్కిప్(?:{_DO})?", "skip the ad"),
        (rf"{_VIDEOS}\s*(?:ఆపు|ఆపండి|ఆప[ేె]య్?[ిీ]?|పాజ్(?:{_DO})?|స్టాప్(?:{_DO})?)|పాజ్(?:{_DO})?", "pause the video"),
        (rf"(?:{_VIDEOS}\s*)?(?:కంటిన్యూ|రెజ్యూమ్)(?:{_DO})?", "resume"),
        (rf"(?:నెక్స్ట్|తర్వాతి|తరువాతి|తర్వాత)\s*{_VIDEOS}(?:\s*(?:ప్లే|{_OPENED})?(?:{_DO})?|\s*పెట్టు)?", "next video"),
        (rf"{_SOUND}\s*(?:పెంచ\S{{0,3}}|ఎక్కువ(?:{_DO})?|అప్(?:{_DO})?)", "volume up"),
        (rf"{_SOUND}\s*(?:తగ్గించ\S{{0,3}}|తగ్గిం\S{{0,3}}|తక్కువ(?:{_DO})?|డౌన్(?:{_DO})?)", "volume down"),
        (rf"(?:{_SOUND}\s*)?మ్యూట్(?:{_DO})?", "mute"),
        (r"(?:ఇప్పుడు\s*)?(?:టై[ంమ]్?|సమయం)\s*(?:ఎంత\S{0,5}|చెప్పు)(?:\s*(?:అయింది|అయ్యింది|ఉంది))?", "what time is it"),
        (r"(?:ఈ\s*రోజు\s*)?(?:తేదీ|డేట్)\s*(?:ఎంత|ఏంటి|ఏమిటి|చెప్పు)", "what is the date"),
        (r"(?:బ్యాటరీ|బ్యాటరి)\s*(?:ఎంత|చెప్పు)(?:\s*ఉంది)?", "battery"),
        (
            rf"(?:అన్ని|అన్నీ)\s*బ్రౌజర్\S{{0,3}}\s*క్లోజ్(?:{_DO})?|బ్రౌజర్\S{{0,3}}\s*(?:అన్ని|అన్నీ)\s*క్లోజ్(?:{_DO})?",
            "close all browsers",
        ),
        (r"డెస్క్\s?టాప్\s*(?:చూపించు|చూపు)", "show desktop"),
        (rf"స్క్రీన్\s?షాట్\s*(?:తీ\S{{1,5}}|{_DO})?", "take a screenshot"),
        (rf"యూ?ట్యూ?బ్\S{{0,2}}\s*(?:[ఛచ]ా?న[ెే]?ల్\S{{0,2}}\s*)?(?:క్లోజ్(?:{_DO})?|మూసె?\S{{1,4}})", "close YouTube"),
        (r"(?:నేను\s*)?(?:చెప్పింది|చెప్పేది|చెప్తున్నది|మాట్లాడింది)\s*(?:టైప్\s*(?:చ\S{1,5})?|రాయి|రాయు)", "type in Telugu"),
        (r"తెలుగు\s?లో\s*(?:టైపింగ్|టైప్|రాయి|రాయు)(?:\s*(?:చ\S{1,5}|స్టార్ట్(?:\s*చ\S{1,5})?))?", "type in Telugu"),
        (r"(?:టైపింగ్|టైప్)\s*(?:ఆపు|ఆపెయ్|స్టాప్|చాలు)", "stop typing"),
        (r"(?:నా\s*)?రిమైండర్\S{0,2}\s*(?:ఏంటి|ఏమిటి|చెప్పు|చూపించు)", "what are my reminders"),
        (r"(?:ఈ\s*రోజు\s*)?వాతావరణం\s*(?:ఎలా\s*(?:ఉంది)?|చెప్పు)", "what is the weather"),
        (r"(?:గుడ్\s*మార్నింగ్|శుభోదయం)", "good morning"),
        (rf"(?:ఒక\s*)?(?:మంచి\s*)?(?:తెలుగు\s*)?పాటలు?\s*(?:పెట్టు|ప్లే(?:{_DO})?|వినిపించు)", "play Telugu songs"),
        *(
            (
                rf"(?:ఫైల్\s*ఎ\S+\s*(?:లో\s*)?)?{folder}\s*(?:ఫోల్డర్\s*)?(?:లో(?:కి)?\s*వెళ్\S{{1,4}}|(?:{_OPENED})(?:{_DO})?|చూపించు|తెరువు)",
                f"open {name}",
            )
            for folder, name in ((r"డాక్యుమెంట్స?్?", "Documents"), (r"డౌన్\s?లోడ్స?్?", "Downloads"), (r"పిక్చర్స్", "Pictures"))
        ),
    )
]
_START_MENU = re.compile(r"^స్టార్ట్\s*మ[ిీెే]న\S{0,4}\s+")
_FULL_VIDEO = re.compile(
    rf"^(?:వీడియో(?:ని|ను)?\s*)?ఫు?ల్\s*{_SCREEN}(?:\s*(?:లో|కి|ని))?\s*(?:(?P<off>ఆఫ్|క్లోజ్|తీసెయ్|వద్దు|ఎగ్జిట్)(?:{_DO})?"
    rf"|(?:ఆన్\s*)?(?:{_DO}|చూపించు|చూపు|పెట్టు|ప్లే(?:{_DO})?))?{_END}"
)
_THIS = re.compile(r"^(?:|ఇది|ఇదే|దీన్ని|దీనిని|ఈ\s*(?:విండో|పేజీ|స్క్రీన్)|విండో)$")
_EDGES = re.compile(r"^(?:ఆ|ఈ|నా|ఒకసారి|కొంచెం|ప్లీజ్)\s+|\s*(?:\s(?:ని|ను|నీ|కి|కు|లో|యాప్|విండో|పేజీ|ఒకసారి|కొంచెం|ప్లీజ్))$")


_TUBE = re.compile(r"యూ?ట్యూ?బ్(?:లో|లోకి|ని|కి)?")
_CHANNEL = re.compile(r"[ఛచ]ా?న[ెే]?ల్(?:లో|లోకి|ని|ను|కి)?")
_DOES = re.compile(rf"(?:{_OPENED}|పెన్)(?:{_DO})?|చూపించు|చూపు|వెళ్ళు|వెళ్లు|పెట్టు")
_BETWEEN = re.compile(
    rf"{_DO}|చ[ేె]సి|చ[ేె]యం|చ[ేె]డి|ఉన్న|దాంట్లో|దానిలో|దాన్లో|అందులో|అక్కడ|లో(?:కి)?|నుంచి|నుండి|ని|ను|కి|ఒక|ఏదైనా|ఏదో|ఒకసారి|వెళ్ళి|వెళ్లి"
    r"|మరియు|అండ్|న్యూ|(?:న్యూ)?ట[్యా]*బ్(?:లో|ని)?|తర్వాత|ఇప్పుడు|నా|మన|మా|ప్లీజ్|బ్రౌజర్\S{0,2}"
)
# ప్లే, also heard as ప్రేన్.
_PLAY = re.compile(rf"ప్[లర][ేె](?:న్|ని|యి|య్)?(?:{_DO})?")
_VIDEO = re.compile(r"వ[ిీ]డియ[ోొ](?:ని|ను|స్|లు|లో)?")
# The one on the page in front, or no video's name, or another thing to do: for the model.
_NOT_A_VIDEO = re.compile(
    r"(?:^|\s)(?:(?:ఈ|ఆ|ఇది|అది|నెక్స్ట్|ఫస్ట్|మొదటి|తర్వాతి|రెండో)(?=\s|$)"
    r"|సెర్చ్|వెతు|వెదు|వెతి|క్లిక్|నొక్క|టైప్|రాయ|రాసి|పంప|క్లోజ్|మూస|మూయ|ఆపు|సబ్స్క్ర|కామెంట్|డౌన్లోడ్|చెప్ప|ట్యాబ్|విండో)"
)


def _page(text: str, names) -> str | None:
    """YouTube, the user's channel or one of their names to open, or a video
    to play, however many steps it was said in ("open YouTube, in it open Anna
    Bakes, play the tomato rasam video")."""
    if _NOT_A_VIDEO.search(text):
        return None
    name, text = names.take(text, pages=True) if names is not None else ("", text)
    tube = channel = does = play = video = open_video = False
    what, last = [], ""
    for word in text.split():
        if _TUBE.fullmatch(word):
            tube = True
        elif _CHANNEL.fullmatch(word):
            channel = True
        elif _DOES.fullmatch(word):
            does = True
            open_video = open_video or bool(_VIDEO.fullmatch(last))
        elif _PLAY.fullmatch(word):
            play = True
        elif _VIDEO.fullmatch(word):
            video = True
        elif not _BETWEEN.fullmatch(word):
            what.append(word)
        last = word
    if play and (what or name or tube or video) or does and what and (name or open_video):
        if not (name or video or tube or len(what) > 1):
            return None  # "play the song": not a video's name
        the = f"the {' '.join(what)}" if what else "a"
        return f"play {the} video" + (f" from {name}" if name else "")
    if what or not does:
        return None
    if name:
        return f"open {name}" if names.page(name) else f"open YouTube and search for {name}"
    if tube:
        return "open YouTube channel" if channel else "open YouTube"
    return None


def _what(text: str) -> str | None:
    """The window or app `text` names, in English; "this" for the one in front."""
    text = text.strip()
    while (cut := _EDGES.sub("", text).strip()) != text:
        text = cut
    return "this" if _THIS.match(text) else name_in_english(text)


def command(text: str, names=None) -> str | None:
    """The English command for an everyday Telugu request, or None: for the
    model. `names`: the user's own names (jarvis_links.Names)."""
    if _STOP.match(text):
        return "stop"
    m = _SCROLL.match(text)
    if m:
        return "scroll down" if m["down"] else "scroll up"
    for rx, english in _QUICK:
        if rx.match(text):
            return english
    m = _FULL_VIDEO.match(text)
    if m:
        return "exit full screen" if m["off"] else "full screen"
    text = _START_MENU.sub("", text)
    on = _ON_SCREEN.search(text)
    if on and not goes_on(text):
        # The same request without its screen, then the screen: it may name a side too.
        there = _IN_ENGLISH[next(n for n, _ in _SCREENS if on[n])]
        rest = " ".join(f"{text[: on.start()]} {text[on.end() :]}".split())
        if _USE.match(rest):
            return f"use {there.removeprefix('on ')}"
        english = command(rest, names) if rest else None
        if english and english.startswith(("open ", "play ", "keep ")):
            return f"{english} {there}"
    m = _SIDE_THEN.match(text)
    if m:  # "on the left side, open Notepad"
        english = command(m["rest"], names)
        if english and english.startswith("open ") and " on the " not in english:
            return f"{english} {_IN_ENGLISH['left' if m['left'] else 'right']}"
    page = None if on or goes_on(text) else _page(text, names)
    if page:
        return page
    m = _SEARCH.match(text)
    if m and names is not None:
        what = names.right(m["what"])
        # A Telugu query is long in an address: the model writes it in English.
        if what.strip() and what.isascii():
            return f"open {'YouTube' if m['site'].startswith('య') else 'Google'} and search for {what}"
    for rx, verb in ((_FULL, "maximize"), (_HIDE, "minimize"), (_CLOSE, "close")):
        m = rx.match(text)
        if m:
            what = _what(m["what"])
            # What to close is always named: never the window in front by mistake.
            return f"{verb} {what}" if what and (verb != "close" or what != "this") else None
    m = _OPEN.match(text)
    if m:
        there = _PUT_THERE.match(m["what"])  # "open the browser on the second screen"
        place = next((n for n, _ in _PLACES if there[n]), "") if there else ""
        what = names.right(m["what"]) if names is not None else m["what"]
        if place in dict(_SCREENS) or place in ("left", "right"):
            what = there["what"]
            what = names.right(what) if names is not None else what
        elif place:
            return None
        english = what if what.isascii() else _what(what)
        if not english or english == "this":
            return None
        return f"open {english}" + (f" {_IN_ENGLISH[place]}" if place else "")
    m = _PUT_THERE.match(text)
    if m:
        what = _what(m["what"])
        return f"keep {what} {_IN_ENGLISH[next(n for n, _ in _PLACES if m[n])]}" if what else None
    return None


# Telugu puts the verb last: a request that ends in one of these goes on.
_GOES_ON = re.compile(r"(?:^|\s)(?:చ[ేె]సి|తెరిచి|పెట్టి|వెళ్ళి|వెళ్లి|అని|మరియు|తర్వాత|ఓపెన్\s*చ[ేె]సి|లో|లో\s*ఉన్న)$")


def goes_on(text: str) -> bool:
    return bool(_GOES_ON.search(text))


def task(text: str, english: str, names=None) -> str:
    """A Telugu request for the model. Several lines, so the brain never takes
    it for a short English command."""
    known = ", ".join(name for name, *_ in names.known) if names is not None else ""
    return (
        f"{text}\n"
        "(Spoken in Telugu and written by a speech recogniser: English words and names are in Telugu letters, "
        "with small mistakes. Type English words and names in English letters.\n"
        f'An English recogniser heard the same speech as "{english}": use it only for how names are spelled.'
        + (f" Names the user knows: {known}." if known else "")
        + ")"
    )
