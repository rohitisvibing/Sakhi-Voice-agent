"""Group meetings: who is there, who said it, and whether Sakhi should answer. Pure functions."""

import re
from dataclasses import dataclass, field
from datetime import datetime

SAKHI_RE = re.compile(
    r"(?<!\w)(sakhi|saakhi|sakhee|saki|sakki|सखी|सखि|ಸಖಿ|சகி|సఖి|সখী|ସଖୀ|ସାଖୀ|ସାଖି|ସଖି|സഖി|સખી|ਸਖੀ)(?!\w)", re.IGNORECASE)
_BACKCHANNEL = {"hm", "hmm", "mm", "mhm", "mmhmm", "uh", "uhhuh", "um", "ok", "okay", "yeah",
                "yes", "yep", "right", "sure", "haan", "han", "achha", "accha", "theek", "hai",
                "ହଁ", "ହଉ", "ଠିକ୍", "ଠିକ", "ଅଛି", "ଆଚ୍ଛା", "हाँ", "हां", "ठीक", "है", "अच्छा", "ಹೌದು", "ಸರಿ", "ಹಾ"}


def norm_name(name: str | None) -> str:
    return re.sub(r"\s+", " ", (name or "").strip()).casefold()


def is_backchannel(text: str) -> bool:
    words = re.sub(r"[^\w\s]", "", text.casefold()).split()
    return 0 < len(words) <= 2 and all(w in _BACKCHANNEL for w in words)


_BYE = re.compile(r"\b(bye|goodbye|good night|have to (?:leave|go|drop|run)|need to (?:leave|go|drop|"
                  r"run)|gotta go|take care|see you|talk (?:to you )?later)\b", re.IGNORECASE)


def is_named(text: str, name: str) -> bool:
    if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text, re.IGNORECASE):
        return True
    return name.casefold() == "sakhi" and SAKHI_RE.search(text) is not None


def should_reply(text: str, *, name: str, group: bool, after_own_line: bool,
                 others: list[str] | None = None) -> bool:
    """One other person: always. A group: only when addressed, or answering her own line."""
    if not group or is_named(text, name):
        return True
    for other in others or []:  # "Rahul, did you send the bill?" is for Rahul
        first = other.split()[0] if other.split() else ""
        if len(first) > 2 and re.match(rf"\W*(?:(?:hey|hi|ok|okay|so|and)\W+)?{re.escape(first)}"
                                       r"(?!\w)", text, re.IGNORECASE):
            return False
    return after_own_line and not is_backchannel(text) and not _BYE.search(text)


@dataclass
class Room:
    """The roster and who spoke when, built from Recall's participant events."""

    bot_name: str
    principal: str | None = None
    met_others: bool = False   # someone besides the principal has ever been here
    rehearsed: bool = False    # the principal was here alone before anyone else
    present: dict[str, str] = field(default_factory=dict)   # participant id -> name
    seen: list[str] = field(default_factory=list)           # everyone who was ever there
    spans: list[list] = field(default_factory=list)         # [id, name, start, end|None]

    def apply(self, kind: str, pid: str, name: str | None, at: datetime) -> None:
        label = (name or "").strip()[:80] or "Someone"
        if norm_name(label) == norm_name(self.bot_name):
            return
        if kind == "leave":
            self.present.pop(pid, None)
            kind = "speech_off"
        else:
            self.present[pid] = label
            if label not in self.seen:
                self.seen.append(label)
            if self._named_principal(label):
                self.rehearsed = self.rehearsed or not self.met_others
            else:
                self.met_others = True
        if kind == "speech_on":
            self.spans.append([pid, label, at.timestamp(), None])
            del self.spans[:-80]
        elif kind == "speech_off":
            for s in reversed(self.spans):
                if s[0] == pid and s[3] is None:
                    s[3] = at.timestamp()
                    break

    @property
    def group(self) -> bool:
        return len(self.present) > 1

    def _named_principal(self, name: str | None) -> bool:
        return bool(self.principal) and norm_name(name) == norm_name(self.principal)

    @property
    def rehearsing(self) -> bool:
        """Only the principal has ever been here: they play the other side."""
        return self.rehearsed and not self.met_others

    def is_principal(self, name: str | None) -> bool:
        """Only a hint: anyone can type any Meet name, so it never grants authority. Once
        others have come, the principal stays the principal even if they leave."""
        return self._named_principal(name) and not self.rehearsing

    def who(self, start: float, end: float) -> str | None:
        """Whoever spoke most of [start, end]. None when unclear (two people at once)."""
        if len(self.present) == 1:
            return next(iter(self.present.values()))
        total: dict[str, float] = {}
        for _pid, name, a, b in self.spans:
            overlap = min(end, b if b is not None else end) - max(start, a)
            if overlap > 0:
                total[name] = total.get(name, 0.0) + overlap
        ranked = sorted(total.items(), key=lambda kv: -kv[1])
        if not ranked:
            return None
        if len(ranked) > 1 and ranked[1][1] > 0.6 * ranked[0][1]:
            return None
        return ranked[0][0]


_INTRO = {
    "Odia": "ନମସ୍କାର, ମୁଁ {name}, {who}ଙ୍କ ତରଫରୁ ଯୋଗ ଦେଇଥିବା ଜଣେ AI ସହାୟକ। ଜଣାଇ ଦେଉଛି ଯେ ଏହି "
            "କଥାବାର୍ତ୍ତା ଲେଖାଯାଉଛି।",
    "Tamil": "வணக்கம், நான் {name}, {who} சார்பாக இணைந்துள்ள ஒரு AI உதவியாளர். இந்த உரையாடல் "
             "எழுத்தாகப் பதிவு செய்யப்படுகிறது.",
    "Telugu": "నమస్కారం, నేను {name}, {who} తరఫున చేరిన AI అసిస్టెంట్‌ని. ఈ సంభాషణ రాతపూర్వకంగా "
              "నమోదు అవుతోంది.",
    "Malayalam": "നമസ്കാരം, ഞാൻ {name}, {who} എന്നയാൾക്കു വേണ്ടി ചേർന്ന AI അസിസ്റ്റന്റാണ്. ഈ സംഭാഷണം "
                 "എഴുതി രേഖപ്പെടുത്തുന്നുണ്ട്.",
    "Marathi": "नमस्कार, मी {name}, {who} यांच्या वतीने सहभागी झालेली AI असिस्टंट आहे. हे संभाषण लिहून "
               "नोंदवले जात आहे.",
    "Bengali": "নমস্কার, আমি {name}, {who}-এর পক্ষ থেকে যোগ দেওয়া একজন AI অ্যাসিস্ট্যান্ট। জানিয়ে রাখি, এই "
               "কথোপকথন লিখে রাখা হচ্ছে।",
    "Gujarati": "નમસ્તે, હું {name}, {who} વતી જોડાયેલી AI આસિસ્ટન્ટ છું. આ વાતચીત લખાણમાં નોંધવામાં આવી "
                "રહી છે.",
    "Punjabi": "ਸਤ ਸ੍ਰੀ ਅਕਾਲ, ਮੈਂ {name} ਹਾਂ, {who} ਵੱਲੋਂ ਸ਼ਾਮਲ ਹੋਈ AI ਅਸਿਸਟੈਂਟ। ਦੱਸ ਦਿਆਂ ਕਿ ਇਹ ਗੱਲਬਾਤ ਲਿਖੀ ਜਾ "
               "ਰਹੀ ਹੈ।",
    "English": "Hi, I'm {name}, an AI assistant joining for {who}. Just so you know, this "
               "conversation is being transcribed.",
    "Hindi": "नमस्ते, मैं {name} हूँ, एक AI असिस्टेंट, {who} की ओर से जुड़ रही हूँ। बता दूँ कि यह "
             "बातचीत लिखी जा रही है।",
    "Kannada": "ನಮಸ್ಕಾರ, ನಾನು {name}, {who} ಅವರ ಪರವಾಗಿ ಸೇರಿರುವ AI ಅಸಿಸ್ಟೆಂಟ್. ಈ ಸಂಭಾಷಣೆಯನ್ನು "
               "ಬರಹಕ್ಕೆ ಇಳಿಸಲಾಗುತ್ತಿದೆ.",
}


def introduction(name: str, who: str | None, language: str) -> tuple[str, str, str | None]:
    """(line, its language, English). Always says she is an AI and that it's transcribed."""
    lang = language if who and language in _INTRO else "English"
    who = who or "the person who invited me"
    en = _INTRO["English"].format(name=name, who=who)
    return _INTRO[lang].format(name=name, who=who), lang, None if lang == "English" else en
