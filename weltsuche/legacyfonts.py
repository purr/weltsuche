"""text set in legacy hindi fonts: kruti dev 010, devlys 010 and walkman
chanakya 905 draw devanagari glyphs at the codes of latin letters and
punctuation, so a pdf's text layer holds latin garbage ("dk;kZy;" where the
page shows कार्यालय). pdftext turns the runs set in them into unicode: the
longest legacy sequence at each place by the font's table, then the short i
(typed before its consonant cluster) moved after the cluster and the reph
(typed after its syllable) before it.

the tables: kruti dev 010 after sil international's teckit map
(KrutiDev010.map 1.3), walkman chanakya 905 after sil's draft (W-C-905.map
0.61), both at github.com/silnrsi/wsresources, scripts/Deva/legacy; the
sequences sil lacks after the technical hindi converters
(github.com/sanskrit-coders/tech_hindi_font_converters). devlys 010 draws
kruti dev 010's layout. checked on 2026-11-29 against the glyphs real pdfs
draw: a district court's work list (kruti dev 010), a rajasthan court notice
(devlys 010 and kruti dev 010 on one page), a legal services letter (devlys
010), a trade notice (kruti dev 010) and two ncert chapters (walkman
chanakya 905). where the sources disagreed the pages decided, see the
comments."""

import re

# the short i before its cluster, the same with an anusvara, the reph after its syllable: placeholders
# that to_unicode moves and replaces
_I, _IN, _REPH = "\ue000", "\ue001", "\ue002"

# kruti dev 010 (and devlys 010): a legacy code, as a pdf decodes it (cp1252), or a sequence, to unicode
_KRUTI = {
    # vowels
    "v": "अ", "vk": "आ", "b": "इ", "bZ": "ई", "b±": "ईं", "Ã": "ई", "m": "उ", "Å": "ऊ", "_": "ऋ", ",": "ए",
    ",s": "ऐ", "vks": "ओ", "v¨": "ओ", "vkS": "औ", "v©": "औ", "v‚": "ऑ",
    # consonants; a half form and the bar "k" after it make the full one (_with_bars)
    "d": "क", "D": "क्", "[": "ख्", "x": "ग", "X": "ग्", "Ä": "घ", "?": "घ्", "³": "ङ", "p": "च", "P": "च्",
    "N": "छ", "t": "ज", "T": "ज्", ">": "झ", "Ö": "झ्", "÷": "झ्", "¥": "ञ", "´": "ञ", "V": "ट", "B": "ठ",
    "M": "ड", "<": "ढ", ".": "ण्", "r": "त", "R": "त्", "F": "थ्", "n": "द", "/": "ध्", "Ë": "ध्", "è": "ध्",
    "u": "न", "U": "न्", "i": "प", "I": "प्", "Q": "फ", "¶": "फ्", "c": "ब", "C": "ब्", "Ò": "भ", "H": "भ्",
    "e": "म", "E": "म्", ";": "य", "¸": "य्", "j": "र", "Ú": "र्\u200d", "y": "ल", "Y": "ल्", "G": "ळ", "o": "व",
    "O": "व्", "'": "श्", "Ü": "श्", '"': "ष्", "l": "स", "L": "स्", "g": "ह", "º": "ह्",
    # a word processor writes ' and " as curly quotes, and the font draws श् and ष् there too: "U;k;k/kh’k" and
    # "fo’o" are drawn न्यायाधीश and विश्व (kruti dev 010 and devlys 010), where sil and technical hindi read ष्
    "‘": "श्", "’": "श्", "“": "ष्", "”": "ष्",
    # conjuncts
    "{": "क्ष्", "K": "ज्ञ", "J": "श्र", "=": "त्र", "«": "त्र्", "Ÿ": "त्त्", "Ù": "त्त्", "™": "न्न्", "é": "न्न",
    ")": "द्ध", "|": "द्य", "}": "द्व", "Ì": "द्द", "í": "द्द", "˜": "द्भ", "ö": "द्भ", "æ": "द्र", "Í": "ट्ट",
    "ê": "ट्ट", "Î": "ट्ठ", "ë": "ट्ठ", "ð": "ठ्ठ", "Ï": "ड्ड", "ì": "ड्ड", "Ô": "ड्ढ", "ï": "ड्ढ", "ô": "क्क",
    "ä": "क्त", "Ø": "क्र", "£": "ख्र", "Á": "प्र", "ç": "प्र", "Ý": "फ्र", "à": "ह्न", "á": "ह्य", "ã": "ह्म",
    "ó": "स्त्र", "#": "रु", ":": "रू", "–": "दृ", "—": "कृ", "Ñ": "कृ", "â": "हृ",
    # signs; "f" and the reph are reordered
    "k": "ा", "f": _I, "h": "ी", "q": "ु", "w": "ू", "`": "ृ", "s": "े", "¢": "े", "S": "ै", "ks": "ो", "¨": "ो",
    "®": "ो", "kS": "ौ", "©": "ौ", "‚": "ॉ", "W": "ॅ", "a": "ं", "¡": "ँ", "%": "ः", "z": "्र", "ª": "्र",
    "Ó": "्य", "î": "्य", "~": "्", "+": "़", "Z": _REPH, "Ç": _IN, "Æ": "र्" + _I, "É": "र्" + _IN, "È": "ीं",
    "Ê": "ी" + _REPH, "±": _REPH + "ं", "›": "ै" + _REPH + "ं", "õ": "ै" + _REPH + "ं", "·": "ऽ",
    # digits and punctuation
    "ƒ": "१", "„": "२", "…": "३", "†": "४", "‡": "५", "ˆ": "६", "‰": "७", "Š": "८", "‹": "९", "Œ": "०",
    "A": "।", "AA": "॥", "å": "॰", "ñ": "॰", "(": ";", "¼": "(", "½": ")", "-": ".", "&": "-", "]": ",",
    "@": "/", "\\": "?", "$": "+", "^": "‘", "*": "’", "Þ": "”", "ß": "“", "¾": "=", "»": "÷", "¿": "{",
    "À": "}", "Û": "•",
}

# walkman chanakya 905. where sil's draft and technical hindi (which copied kruti dev 010) disagree, an ncert
# chapter's words follow sil: "¯cnq" बिंदु, "fpÉ" चिह्न, "Í.kkRed" ऋणात्मक, "ßkleku" ह्रासमान, "cksjÔkS" बोर्यौ,
# "”kathjsa" ज़ंजीरें, "Fks_" थे; (2026-11-29)
_WALKMAN = {
    # vowels
    "v": "अ", "Ã": "अ", "vk": "आ", "b": "इ", "bZ": "ई", "b±": "ईं", "m": "उ", "Å": "ऊ", "½": "ऋ", "Í": "ऋ",
    "Î": "ॠ", "Æ": "ऌ", "Ç": "ऌ", ",": "ए", ",W": "ऍ", ",s": "ऐ", "vks": "ओ", "vkS": "औ",
    # consonants; "Q" after a letter adds a hook (technical hindi, and ncert's words): "iQyu" फलन, "osQ" के,
    # "mQij" ऊपर, "jQudrk" रुनकता, "cI +kQhZyk" बर्फ़ीला, "oko~Qpkrq;Z" वाक्चातुर्य
    "d": "क", "é": "क", "oQ": "क", "OkQ": "क", "OQ": "क्", "o~Q": "क्", "o+Q": "क़", "D": "क्", "mQ": "ऊ",
    "jQ": "रु", "i+Q": "फ़", "I+kQ": "फ़", "•": "ख", "[": "ख्", "x": "ग", "X": "ग्", "?": "घ्",
    "Ä": "ङ", "p": "च", "P": "च्", "N": "छ", "t": "ज", "T": "ज्", "”": "ज़्", ">": "झ", "Ö": "झ्", "×": "ञ्",
    "V": "ट", "ê": "ट", "B": "ठ", "ë": "ठ", "M": "ड", "î": "ड", "<": "ढ", "ì": "ढ", ".": "ण्", "r": "त",
    "R": "त्", "F": "थ्", "n": "द", "/": "ध", "è": "ध्", "u": "न", "U": "न्", "i": "प", "I": "प्", "iQ": "फ",
    "IkQ": "फ", "ÝQ": "फ", "c": "ब", "C": "ब्", "H": "भ्", "e": "म", "E": "म्", ";": "य", "Õ": "य्", "j": "र",
    "y": "ल", "Y": "ल्", "G": "ळ", "Ÿ": "ळ्", "›": "ळ्", "o": "व", "O": "व्", "'": "श्", '"': "ष्", "l": "स",
    "L": "स्", "g": "ह", "Þ": "ह",
    # "Ük`a[kyk" is drawn शृंखला (technical hindi; sil's draft lacks the code)
    "Ü": "श्",
    # conjuncts
    "‚": "क्च", "Ø": "क्र", "‡": "क्व", "{": "क्ष्", "—": "ख्फ", "–": "ख्र", "ƒ": "ङ्क्त", "Œ": "ङ्क्ष",
    "…": "ङ्ख", "†": "ङ्घ", "„": "छ्व", "K": "ज्ञ", "®": "ज्ञ्", "Á": "ड्म", "Ù": "त्त्", "Ë": "त्र", "=": "त्र्",
    "å": "द्ग", "í": "द्द", "¼": "द्ध", "‰": "द्ध", "\x7f": "द्ध", "ä": "द्न", "ˆ": "द्ब", "œ": "द्ब्र", "|": "द्य",
    "æ": "द्र", "}": "द्व", "Â": "न्न", "ç": "प्र", "Ú": "फ्र", "#": "रु", ":": "रू", "Š": "ल्ल", "J": "श्र",
    "‘": "ष्ट", "‹": "ष्ट्व", "’": "ष्ठ", "â": "हृ", "Ê": "ह्ण", "É": "ह्न", "ã": "ह्म", "á": "ह्य", "ß": "ह्र",
    "È": "ह्ल", "à": "ह्व", "Ñ": "कृ",
    # signs after a consonant, then the vowel signs; "f", "¯", "£", "²" stand before their cluster
    "ï": "्क", "õ": "्ग", "Ó": "्च", "“": "्ज", "Û": "्ञ", "ð": "्ट", "ò": "्ठ", "ó": "्ड", "ô": "्ढ", "Ô": "्य",
    "z": "्र", "ª": "्र", "š": "्ल", "Ò": "्व", "k": "ा", "f": _I, "¯": _IN, "£": "र्" + _I, "²": "र्" + _IN,
    "h": "ी", "q": "ु", "˜": "ु", "°": "ु", "w": "ू", "™": "ू", "`": "ृ", "W": "ॅ", "s": "े", "S": "ै", "kW": "ॉ",
    "ks": "ो", "kS": "ौ", "a": "ं", "¡": "ँ", "%": "ः", "Z": _REPH, "±": _REPH + "ं", "~": "्", "+": "़",
    "¿": "ऽ", "ñ": "॰", "¬": "ॐ",
    # digits and punctuation
    "ú": "०", "û": "१", "ü": "२", "ý": "३", "þ": "४", "ÿ": "५", "ö": "६", "÷": "७", "ø": "८", "ù": "९",
    "A": "।", "AA": "॥", "«": "॥", "»": "%", "·": "*", "$": "+", "]": ",", "&": "-", "µ": "-", "-": ".",
    "@": "/", "_": ";", "¾": "=", "\\": "?", "¹": "[", "º": "]", "^": "‘", "*": "’",
}


def _with_bars(table):
    """`table` with each half form followed by the bar "k" as its full
    form ("[k" ख, "{k" क्ष): matched as one sequence, "{ks" is क्षे, where
    the longest match alone took "ks" (ो) after क्ष्."""
    return {**{key + "k": value[:-1] for key, value in table.items() if value.endswith("्") and len(value) > 1},
            **table}


_FONTS = {"krutidev010": "kruti dev 010", "devlys010": "devlys 010", "walkmanchanakya905": "walkman chanakya 905"}
_TABLES = {"kruti dev 010": _with_bars(_KRUTI), "devlys 010": _with_bars(_KRUTI),
           "walkman chanakya 905": _with_bars(_WALKMAN)}
_LONGEST = max(len(key) for table in _TABLES.values() for key in table)
# a code 128 to 159 that a text map gave as latin-1's control character, as cp1252 has it
_C1 = {code: bytes([code]).decode("cp1252") for code in range(0x80, 0xA0) if code not in (0x81, 0x8D, 0x8F, 0x90, 0x9D)}

_CONS = "[\u0915-\u0939\u0958-\u095f]\u093c?"
_CLUSTER = f"{_CONS}(?:्{_CONS})*"
# the legacy code walkman adds a hook to the letter before it with
_HOOK = {"kruti dev 010": "", "devlys 010": "", "walkman chanakya 905": "Q"}
# a nukta, or the hook, typed after the signs of its consonant. this pattern and _gaps, _REPH_BEFORE and _NASAL
# start a match only where a run starts and keep all of the run (possessive): retried from every place in a
# long run, each backtracked over the rest of it inside one re.sub that holds the gil, and 8,000 half forms took
# 9.2 s (review, 2026-11-29)
_MARK_LATE = {family: re.compile(f"(?<![ZzsSqwa¡`])([ZzsSqwa¡`]++)([+{hook}])") for family, hook in _HOOK.items()}
# a sign that follows its letter: a vowel sign, virama, nukta, anusvara, candrabindu, the reph
_SIGN = re.compile(f"[ँं़ा-्ॢॣ{_REPH}]")


def _gaps(table, hook):
    """the spaces a pdf put inside a word: before a code that stands for a
    sign of the letter before it, or for the hook ("cI +kQhZyk"
    बर्फ़ीला, ncert), and after one that stands before its consonant."""
    signs = "".join(key for key, value in table.items() if len(key) == 1 and _SIGN.match(value)) + hook
    before = "".join(key for key, value in table.items() if len(key) == 1 and value.endswith((_I, _IN)))
    return re.compile(f"(?<![ ])[ ]++(?=[{re.escape(signs)}])|(?<=[{re.escape(before)}])[ ]+")


_GAPS = {family: _gaps(_TABLES[family], hook) for family, hook in _HOOK.items()}
# a half form and its bar came apart ("H k"), or an anusvara came between them ("Üak`[kyk" शृंखला, ncert), or a
# half form was typed without its bar before a vowel sign or the reph ("of.Zr" वर्णित, a legal services letter in
# devlys 010): the full form
_BARE_HALF = re.compile(f"्([ँं]?)ा|्(?=[ि-ौ{_REPH}])")
# a reph, an anusvara or a candrabindu typed twice ("laacaf/kr" संबंधित, a district court's list; "rq;ZZ" तुर्य,
# ncert; sil's map and technical hindi do the same)
_TWICE = re.compile(f"([ँं{_REPH}])\\1+")
_I_AFTER = re.compile(f"([{_I}{_IN}])({_CLUSTER})")
# where a cluster starts: not after a consonant's virama, with or without a nukta
_START = "(?<![\u0915-\u0939\u0958-\u095f]\u094d)(?<![\u0915-\u0939]\u093c\u094d)"
_REPH_BEFORE = re.compile(f"{_START}({_CONS}(?:्{_CONS})*+[ँ-ःा-ौॢॣ]*+){_REPH}")
# an anusvara typed before a vowel sign, or after a half form ("lLaFkk" संस्था)
_NASAL = re.compile(f"([ँं])([ा-ौ])|{_START}((?:{_CONS}्)++)([ँं])")
# two signs typed for one: ा and ॅ for ॉ ("dkWaQzsa", कॉन्फ्रेंस), अ and ो for ओ
_PAIRS = {"ाॅ": "ॉ", "ाे": "ो", "ाै": "ौ", "आॅ": "ऑ", "आे": "ओ", "आै": "औ", "अो": "ओ", "अौ": "औ"}
_PAIR = re.compile("|".join(_PAIRS))
# the visarga's glyph is the colon's: after a digit (sil) or a space, or before a dash ("gS%&", है:-)
_COLON = re.compile("(?<=[0-9 ])ः|ः(?=-)")
_SUBSET = re.compile(r"^[A-Z]{6}\+")


def font(base_font):
    """the legacy font a pdf's /BaseFont names ("/ABCDEE+Kruti Dev 010",
    "/AAWYJH+Walkman-Chanakya905Bold"): "kruti dev 010", "devlys 010",
    "walkman chanakya 905", or ""."""
    name = re.sub(r"[^a-z0-9]", "", _SUBSET.sub("", str(base_font or "").lstrip("/")).lower())
    return next((family for key, family in _FONTS.items() if name.startswith(key)), "")


def to_unicode(text, family):
    """`text` of a run set in the legacy font `family` (font()), its
    characters as the pdf decodes them, in unicode."""
    table = _TABLES[family]
    text = _MARK_LATE[family].sub(r"\2\1", _GAPS[family].sub("", text.translate(_C1)))
    out, at = [], 0
    while at < len(text):
        for size in range(min(_LONGEST, len(text) - at), 0, -1):
            piece = table.get(text[at:at + size])
            if piece is not None:
                break
        else:
            piece, size = text[at], 1
        out.append(piece)
        at += size
    text = _TWICE.sub(r"\1", _BARE_HALF.sub(r"\1", "".join(out)))
    text = _I_AFTER.sub(r"\2\1", text).replace(_I, "ि").replace(_IN, "िं")
    text = _REPH_BEFORE.sub(r"र्\1", text).replace(_REPH, "र्")
    text = _NASAL.sub(lambda m: m[2] + m[1] if m[1] else m[4] + m[3], text)
    return _COLON.sub(":", _PAIR.sub(lambda m: _PAIRS[m[0]], text))
