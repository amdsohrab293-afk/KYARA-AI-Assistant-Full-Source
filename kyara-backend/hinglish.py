from __future__ import annotations

import re

CONSONANTS: dict[str, str] = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "ng",
    "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "n",
    "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n",
    "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
    "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m",
    "य": "y", "र": "r", "ल": "l", "व": "v", "श": "sh",
    "ष": "sh", "स": "s", "ह": "h", "ळ": "l",
    "क़": "q", "ख़": "kh", "ग़": "g", "ज़": "z", "ड़": "r",
    "ढ़": "rh", "फ़": "f", "य़": "y",
}

INDEPENDENT_VOWELS: dict[str, str] = {
    "अ": "a", "आ": "aa", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo",
    "ऋ": "ri", "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au", "ऑ": "o",
}

MATRAS: dict[str, str] = {
    "ा": "aa", "ि": "i", "ी": "ee", "ु": "u", "ू": "oo", "ृ": "ri",
    "े": "e", "ै": "ai", "ो": "o", "ौ": "au", "ॉ": "o",
}

MARKS: dict[str, str] = {"ं": "n", "ँ": "n", "ः": "h", "्": ""}

PUNCTUATION: dict[str, str] = {"।": ".", "॥": ".", "॰": "."}

DIGITS: dict[str, str] = {
    "०": "0", "१": "1", "२": "2", "३": "3", "४": "4",
    "५": "5", "६": "6", "७": "7", "८": "8", "९": "9",
}

DEVANAGARI = re.compile(r"[\u0900-\u097F]")
SPACE = re.compile(r"\s+")
WORD = re.compile(r"[A-Za-z]+")

PRONUNCIATION: dict[str, str] = {
    "namaste": "nuh-mus-tay",
    "namaskar": "nuh-mus-kaar",
    "mujhe": "moo-jhay",
    "tumhe": "toom-hay",
    "aapko": "aap-koh",
    "humko": "hoom-koh",
    "samajh": "suh-muj",
    "samajhna": "suh-muj-naa",
    "rahe": "ruh-hey",
    "raha": "ruh-hah",
    "rahi": "ruh-hee",
    "gaya": "guh-yah",
    "gayi": "guh-yee",
    "kya": "kyah",
    "nahi": "nuh-hee",
    "karo": "kuh-roh",
    "karna": "kur-naa",
    "karne": "kur-nay",
    "batao": "buh-tao",
    "bata": "buh-taa",
    "chahiye": "chuh-hee-yay",
    "sakta": "suk-taa",
    "sakti": "suk-tee",
    "sakte": "suk-tay",
    "hoga": "hoh-gah",
    "hogi": "hoh-gee",
    "tha": "thaa",
    "thi": "thee",
    "accha": "uch-chaa",
    "achha": "uch-chaa",
    "bahut": "buh-hoot",
    "thoda": "thoh-daa",
    "zyada": "zyaa-daa",
    "phir": "phir",
    "abhi": "ub-hee",
    "kal": "kul",
    "aaj": "aaj",
    "sab": "sub",
    "kuch": "kooch",
    "kaam": "kaam",
    "samay": "suh-muy",
    "paisa": "puy-saa",
    "ghar": "ghur",
    "dost": "dohst",
    "bhai": "bhaa-ee",
    "didi": "dee-dee",
    "ji": "jee",
    "haan": "haan",
    "matlab": "mut-lub",
    "kyunki": "kyoon-kee",
    "isliye": "iss-lee-yay",
    "lekin": "lay-kin",
    "agar": "uh-gur",
    "toh": "toh",
    "wala": "waa-laa",
    "wali": "waa-lee",
    "banaya": "buh-naa-yah",
    "kholo": "khoh-loh",
    "chalao": "chuh-lao",
    "suno": "soo-noh",
    "dekho": "day-khoh",
    "bolo": "boh-loh",
    "rukho": "roo-khoh",
    "chalo": "chuh-loh",
    "aao": "aa-oh",
    "jaao": "jaa-oh",
    "kyaa": "kyah",
    "kyun": "kyoon",
    "kyon": "kyoon",
    "kar": "kur",
    "karnaa": "kur-naa",
    "karanaa": "kur-naa",
    "karte": "kur-tay",
    "sakataa": "suk-taa",
    "sakati": "suk-tee",
    "sakatee": "suk-tee",
    "sakate": "suk-tay",
    "hogaa": "hoh-gah",
    "hogii": "hoh-gee",
    "rahaa": "ruh-hah",
    "rahee": "ruh-hee",
    "chaahie": "chuh-hee-yay",
    "bhi": "bhee",
    "nahin": "nuh-heen",
    "bohot": "buh-hoot",
    "kaise": "kai-say",
    "sahi": "suh-hee",
    "madad": "muh-dud",
    "chalega": "chuh-lay-gah",
    "chalegaa": "chuh-lay-gah",
    "chalta": "chul-taa",
    "chalataa": "chul-taa",
}


def has_devanagari(text: str) -> bool:
    return bool(DEVANAGARI.search(text or ""))


def transliterate(text: str) -> str:
    out: list[str] = []
    pending_consonant = False
    for char in text or "":
        if char in CONSONANTS:
            if pending_consonant:
                out.append("a")
            out.append(CONSONANTS[char])
            pending_consonant = True
            continue
        if char in INDEPENDENT_VOWELS:
            if pending_consonant:
                out.append("a")
                pending_consonant = False
            out.append(INDEPENDENT_VOWELS[char])
            continue
        if char in MATRAS:
            out.append(MATRAS[char])
            pending_consonant = False
            continue
        if char == "्":
            pending_consonant = False
            continue
        if char in MARKS:
            if pending_consonant:
                out.append("a")
                pending_consonant = False
            out.append(MARKS[char])
            continue
        if char in PUNCTUATION:
            pending_consonant = False
            out.append(PUNCTUATION[char])
            continue
        if char in DIGITS:
            pending_consonant = False
            out.append(DIGITS[char])
            continue
        pending_consonant = False
        out.append(char)
    return SPACE.sub(" ", "".join(out)).strip()


def respell(text: str) -> str:
    def swap(match: re.Match[str]) -> str:
        word = match.group(0)
        return PRONUNCIATION.get(word.lower(), word)

    return WORD.sub(swap, text)


def normalize(text: str) -> str:
    body = text or ""
    if has_devanagari(body):
        body = transliterate(body)
    body = respell(body)
    return SPACE.sub(" ", body).strip()
