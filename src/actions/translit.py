"""Zero-dependency Gujarati/Devanagari -> English contact name transliteration & alias book.

Indian/multilingual users frequently speak contact names in Gujarati or Hindi
(e.g. 'ધર્મ', 'દર્શન', 'રાહુલ', 'धर्म') while their WhatsApp contacts are saved in
English/Latin letters ('Dharm', 'Darshan', 'Rahul'). This module resolves contacts
using:
1) Optional persistent alias book (`contacts.json`, e.g. `{"મમ્મી": "Mom"}`).
2) Built-in common name overrides & Gujarati/Hindi suffix stripping (`-ને`, `-કો`).
3) Rule-based Indic syllable transliteration with schwa deletion (`ધર્મ` -> `Dharm`).
"""

from __future__ import annotations

import csv
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Final

DEFAULT_CONTACTS_PATH: Final[Path] = Path(
    os.environ.get("IOIF_CONTACTS_PATH", r"D:\IOIF\contacts.json")
)
DEFAULT_CONTACTS_CSV_PATH: Final[Path] = Path(
    os.environ.get("IOIF_CONTACTS_CSV_PATH", r"D:\IOIF\contacts.csv")
)

_GUJARATI_RE: Final = re.compile(r"[\u0A80-\u0AFF]")
_DEVANAGARI_RE: Final = re.compile(r"[\u0900-\u097F]")

# Common Gujarati / Hindi case postpositions accidentally attached to contact names.
_GU_SUFFIXES: Final[tuple[str, ...]] = ("ને", "માં", "થી", "ના", "ની", "નું", "નો", "પાસે")
_HI_SUFFIXES: Final[tuple[str, ...]] = ("को", "से", "में", "का", "की", "के")

# High-frequency Indian contact names & family labels for exact natural English spelling.
_COMMON_NAME_MAP: Final[dict[str, str]] = {
    "ધર્મ": "Dharm",
    "ધરમ": "Dharm",
    "દર્શન": "Darshan",
    "રાહુલ": "Rahul",
    "અમિત": "Amit",
    "રોહિત": "Rohit",
    "પ્રિયા": "Priya",
    "જય": "Jay",
    "રાજ": "Raj",
    "વિરાટ": "Virat",
    "પટેલ": "Patel",
    "સવાણી": "Savani",
    "મમ્મી": "Mummy",
    "મમી": "Mummy",
    "પપ્પા": "Papa",
    "પપા": "Papa",
    "ભાઈ": "Bhai",
    "બહેન": "Sister",
    "धर्म": "Dharm",
    "दर्शन": "Darshan",
    "राहुल": "Rahul",
    "अमित": "Amit",
    "रोहित": "Rohit",
    "प्रिया": "Priya",
    "विराट": "Virat",
    "मम्मी": "Mummy",
    "पापा": "Papa",
    "भाई": "Bhai",
}

_GU_VOWELS: Final[dict[str, str]] = {
    "અ": "a",
    "આ": "aa",
    "ઇ": "i",
    "ઈ": "ee",
    "ઉ": "u",
    "ઊ": "oo",
    "ઋ": "ru",
    "એ": "e",
    "ઐ": "ai",
    "ઓ": "o",
    "ઔ": "au",
}
_GU_MATRAS: Final[dict[str, str]] = {
    "\u0abe": "a",  # ા
    "\u0abf": "i",  # િ
    "\u0ac0": "i",  # ી
    "\u0ac1": "u",  # ુ
    "\u0ac2": "u",  # ૂ
    "\u0ac3": "ru",  # ૃ
    "\u0ac7": "e",  # ે
    "\u0ac8": "ai",  # ૈ
    "\u0acb": "o",  # ો
    "\u0acc": "au",  # ૌ
    "\u0ac5": "e",  # ૅ
    "\u0ac9": "o",  # ૉ
}
_GU_CONS: Final[dict[str, str]] = {
    "ક": "k",
    "ખ": "kh",
    "ગ": "g",
    "ઘ": "gh",
    "ઙ": "ng",
    "ચ": "ch",
    "છ": "chh",
    "જ": "j",
    "ઝ": "jh",
    "ઞ": "ny",
    "ટ": "t",
    "ઠ": "th",
    "ડ": "d",
    "ઢ": "dh",
    "ણ": "n",
    "ત": "t",
    "થ": "th",
    "દ": "d",
    "ધ": "dh",
    "ન": "n",
    "પ": "p",
    "ફ": "f",
    "બ": "b",
    "ભ": "bh",
    "મ": "m",
    "ય": "y",
    "ર": "r",
    "લ": "l",
    "ળ": "l",
    "વ": "v",
    "શ": "sh",
    "ષ": "sh",
    "સ": "s",
    "હ": "h",
    "ક્ષ": "ksh",
    "જ્ઞ": "gn",
}

_HI_VOWELS: Final[dict[str, str]] = {
    "अ": "a",
    "आ": "aa",
    "इ": "i",
    "ई": "ee",
    "उ": "u",
    "ऊ": "oo",
    "ऋ": "ru",
    "ए": "e",
    "ऐ": "ai",
    "ओ": "o",
    "औ": "au",
}
_HI_MATRAS: Final[dict[str, str]] = {
    "\u093e": "a",  # ा
    "\u093f": "i",  # ि
    "\u0940": "i",  # ी
    "\u0941": "u",  # ु
    "\u0942": "u",  # ू
    "\u0943": "ru",  # ृ
    "\u0947": "e",  # े
    "\u0948": "ai",  # ै
    "\u094b": "o",  # ो
    "\u094c": "au",  # ौ
    "\u0945": "e",  # ॅ
    "\u0949": "o",  # ॉ
}
_HI_CONS: Final[dict[str, str]] = {
    "क": "k",
    "ख": "kh",
    "ग": "g",
    "घ": "gh",
    "ङ": "ng",
    "च": "ch",
    "छ": "chh",
    "ज": "j",
    "झ": "jh",
    "ञ": "ny",
    "ट": "t",
    "ठ": "th",
    "ड": "d",
    "ढ": "dh",
    "ण": "n",
    "त": "t",
    "थ": "th",
    "द": "d",
    "ध": "dh",
    "न": "n",
    "प": "p",
    "फ": "f",
    "ब": "b",
    "भ": "bh",
    "म": "m",
    "य": "y",
    "र": "r",
    "ल": "l",
    "ळ": "l",
    "व": "v",
    "श": "sh",
    "ष": "sh",
    "स": "s",
    "ह": "h",
}


def has_indic_script(text: str) -> bool:
    return bool(_GUJARATI_RE.search(text) or _DEVANAGARI_RE.search(text))


def _translit_word(
    word: str,
    vowels: dict[str, str],
    matras: dict[str, str],
    cons: dict[str, str],
    virama: str,
    anusvara: str,
) -> str:
    if word in _COMMON_NAME_MAP:
        return _COMMON_NAME_MAP[word]

    out: list[str] = []
    n = len(word)
    i = 0
    while i < n:
        ch = word[i]
        if ch in vowels:
            out.append(vowels[ch])
            i += 1
            continue
        if ch in cons:
            base = cons[ch]
            nxt = word[i + 1] if i + 1 < n else ""
            if nxt == virama:
                out.append(base)
                i += 2
                continue
            if nxt in matras:
                out.append(base + matras[nxt])
                i += 2
                continue
            if nxt == anusvara:
                # Nasal sound before p/b/m -> 'm', else 'n'.
                after = word[i + 2] if i + 2 < n else ""
                nasal = "m" if cons.get(after, "") in {"p", "ph", "f", "b", "bh", "m"} else "n"
                out.append(base + "a" + nasal)
                i += 2
                continue
            # Word-final schwa deletion (`ધર્મ` -> `dharm`, `રાહુલ` -> `rahul`).
            is_end = i == n - 1
            out.append(base if is_end else base + "a")
            i += 1
            continue
        if ch == anusvara:
            out.append("n")
            i += 1
            continue
        if ch in matras:
            out.append(matras[ch])
            i += 1
            continue
        if ch != virama:
            out.append(ch)
        i += 1
    result = "".join(out).strip()
    return result.capitalize() if result else word


def strip_case_suffix(name: str) -> str:
    """Strip common Gujarati/Hindi dative/genitive suffixes (e.g. 'ધર્મને' -> 'ધર્મ')."""
    s = name.strip()
    for suf in (*_GU_SUFFIXES, *_HI_SUFFIXES):
        if len(s) > len(suf) + 1 and s.endswith(suf):
            candidate = s[: -len(suf)].strip()
            if candidate in _COMMON_NAME_MAP or len(candidate) >= 2:
                return candidate
    return s


def transliterate_indic_to_latin(text: str) -> str:
    """Transliterate Gujarati or Devanagari (Hindi) text into clean Latin letters."""
    raw = text.strip()
    if not raw or not has_indic_script(raw):
        return raw

    words = raw.split()
    converted: list[str] = []
    for w in words:
        w_clean = strip_case_suffix(w)
        if w_clean in _COMMON_NAME_MAP:
            converted.append(_COMMON_NAME_MAP[w_clean])
        elif _GUJARATI_RE.search(w_clean):
            converted.append(
                _translit_word(w_clean, _GU_VOWELS, _GU_MATRAS, _GU_CONS, "\u0acd", "\u0a82")
            )
        elif _DEVANAGARI_RE.search(w_clean):
            converted.append(
                _translit_word(w_clean, _HI_VOWELS, _HI_MATRAS, _HI_CONS, "\u094d", "\u0902")
            )
        else:
            converted.append(w_clean)
    return " ".join(converted).strip()


def load_contact_aliases(path: Path | None = None) -> dict[str, str]:
    """Load optional persistent user contact aliases (e.g. {'મમ્મી': 'Mom'})."""
    target = path if path is not None else DEFAULT_CONTACTS_PATH
    if not target.is_file():
        return {}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {
                str(k).strip().lower(): str(v).strip()
                for k, v in data.items()
                if str(k).strip() and str(v).strip()
            }
    except Exception:
        return {}
    return {}


@dataclass(frozen=True, slots=True)
class ContactMatch:
    """Resolved contact lookup combining CSV phone book, aliases, and transliteration."""

    query: str
    display_name: str
    phone: str | None
    candidates: tuple[str, ...]
    source: str  # "csv" | "alias" | "transliterated" | "exact"


def _clean_phone_digits(raw: str) -> str | None:
    digits = re.sub(r"[^\d]", "", raw or "")
    return digits if len(digits) >= 8 else None


def load_contacts_csv(path: Path | None = None) -> list[tuple[str, str | None]]:
    """Load contacts from a Google Contacts / Phone exported CSV (Name + optional Phone)."""
    target = path if path is not None else DEFAULT_CONTACTS_CSV_PATH
    if not target.is_file():
        return []
    entries: list[tuple[str, str | None]] = []
    try:
        with target.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                norm = {str(k).strip().lower(): str(v or "").strip() for k, v in row.items() if k}
                name = (
                    norm.get("name")
                    or f"{norm.get('first name', '')} {norm.get('last name', '')}".strip()
                    or f"{norm.get('given name', '')} {norm.get('family name', '')}".strip()
                )
                if not name:
                    continue
                phone_raw = ""
                for key, val in norm.items():
                    if ("phone" in key or "mobile" in key or "whatsapp" in key) and val:
                        phone_raw = val.split(":::")[0].strip()
                        break
                entries.append((name, _clean_phone_digits(phone_raw)))
    except Exception:
        return []
    return entries


def _match_csv_contact(
    targets: list[str], csv_entries: list[tuple[str, str | None]]
) -> tuple[str, str | None] | None:
    lowered = [t.strip().lower() for t in targets if t.strip()]
    if not lowered or not csv_entries:
        return None
    # Pass 1: exact name match.
    for cand in lowered:
        for name, phone in csv_entries:
            if name.lower() == cand:
                return (name, phone)
    # Pass 2: token / prefix match (e.g. "Dharm" matches "Dharm Savani").
    for cand in lowered:
        if len(cand) < 2:
            continue
        for name, phone in csv_entries:
            tokens = name.lower().split()
            if cand in tokens or name.lower().startswith(cand + " "):
                return (name, phone)
    return None


def contact_search_candidates(name: str, *, aliases_path: Path | None = None) -> tuple[str, ...]:
    """Return ordered unique search candidates: [English/alias first, original script fallback]."""
    raw = name.strip()
    if not raw:
        return ()
    stripped = strip_case_suffix(raw)
    resolved = resolve_contact_name(raw, aliases_path=aliases_path)
    out: list[str] = []
    for item in (resolved, stripped, raw):
        clean = item.strip()
        if clean and clean not in out:
            out.append(clean)
    return tuple(out)


def resolve_contact_match(
    name: str,
    *,
    aliases_path: Path | None = None,
    csv_path: Path | None = None,
) -> ContactMatch:
    """Resolve a contact across aliases, Indic transliteration, and optional contacts.csv."""
    raw = name.strip()
    if not raw:
        return ContactMatch(query="", display_name="", phone=None, candidates=(), source="exact")

    aliases = load_contact_aliases(aliases_path)
    stripped = strip_case_suffix(raw)
    source = "exact"
    resolved = raw

    if raw.lower() in aliases:
        resolved = aliases[raw.lower()]
        source = "alias"
    elif stripped.lower() in aliases:
        resolved = aliases[stripped.lower()]
        source = "alias"
    elif stripped in _COMMON_NAME_MAP:
        resolved = _COMMON_NAME_MAP[stripped]
        source = "transliterated"
    elif has_indic_script(stripped):
        resolved = transliterate_indic_to_latin(stripped)
        source = "transliterated"

    candidates = list(dict.fromkeys(c for c in (resolved, stripped, raw) if c.strip()))
    csv_hit = _match_csv_contact(candidates, load_contacts_csv(csv_path))
    if csv_hit is not None:
        csv_name, csv_phone = csv_hit
        merged = tuple(dict.fromkeys([csv_name, *candidates]))
        return ContactMatch(
            query=raw,
            display_name=csv_name,
            phone=csv_phone,
            candidates=merged,
            source="csv",
        )

    return ContactMatch(
        query=raw,
        display_name=resolved,
        phone=None,
        candidates=tuple(candidates),
        source=source,
    )


def resolve_contact_name(name: str, *, aliases_path: Path | None = None) -> str:
    """Resolve a contact name to its best English/Latin WhatsApp search string."""
    raw = name.strip()
    if not raw:
        return raw

    aliases = load_contact_aliases(aliases_path)
    low = raw.lower()
    if low in aliases:
        return aliases[low]

    stripped = strip_case_suffix(raw)
    if stripped.lower() in aliases:
        return aliases[stripped.lower()]

    if stripped in _COMMON_NAME_MAP:
        return _COMMON_NAME_MAP[stripped]

    if has_indic_script(stripped):
        return transliterate_indic_to_latin(stripped)

    return raw


# Common English software / brand / tech terms spoken in Gujarati or Hindi scripts.
# Maps phonetic STT output (e.g. 'ઓડું', 'ઓડુ', 'ओडू' -> 'Odoo') straight to clean English.
_INDIC_TECH_TERM_MAP: Final[dict[str, str]] = {
    "ઓડુ": "Odoo",
    "ઓડું": "Odoo",
    "ઓડૂ": "Odoo",
    "ઓડો": "Odoo",
    "ઓડૂં": "Odoo",
    "ओडू": "Odoo",
    "ओडूं": "Odoo",
    "ओडो": "Odoo",
    "પાયથોન": "Python",
    "પાયથન": "Python",
    "पायथन": "Python",
    "ગિટહબ": "GitHub",
    "गिटहब": "GitHub",
    "ચેટજીપીટી": "ChatGPT",
    "चैटजीपीटी": "ChatGPT",
    "ઓપનએઆઈ": "OpenAI",
    "ओपनएआई": "OpenAI",
    "જીમેલ": "Gmail",
    "जीमेल": "Gmail",
    "યુટ્યુબ": "YouTube",
    "યૂટ્યૂબ": "YouTube",
    "यूट्यूब": "YouTube",
    "વોટ્સએપ": "WhatsApp",
    "વૉટ્સએપ": "WhatsApp",
    "व्हाट्सएप": "WhatsApp",
    "ફેસબુક": "Facebook",
    "फेसबुक": "Facebook",
    "ઇન્સ્ટાગ્રામ": "Instagram",
    "इंस्टाग्राम": "Instagram",
    "લિંક્ડઇન": "LinkedIn",
    "लिंक्डइन": "LinkedIn",
    "કેનવા": "Canva",
    "कैनवा": "Canva",
    "ફિગ્મા": "Figma",
    "फिग्मा": "Figma",
    "ફ્લટર": "Flutter",
    "फ्लटर": "Flutter",
    "રિએક્ટ": "React",
    "रिएक्ट": "React",
    "ડોકર": "Docker",
    "डॉकर": "Docker",
    "ક્રોમ": "Chrome",
    "क्रोम": "Chrome",
    "ગૂગલ": "Google",
    "गूगल": "Google",
    "જેમિની": "Gemini",
    "जेमिनी": "Gemini",
    "ગ્રોક": "Groq",
    "ग्रोक": "Groq",
}


def resolve_indic_search_term(query: str) -> str | None:
    """Return canonical English term for known Gujarati/Hindi tech/brand search queries.

    Returns the query unchanged if it is already ASCII/Latin, returns the exact English
    name for known tech/brand terms (e.g. 'ઓડું' -> 'Odoo'), and returns None for unseen
    Indic phrases so the LLM can decide whether English transliteration or native script
    gives the best search results.
    """
    clean = query.strip()
    if not clean:
        return None
    if not has_indic_script(clean):
        return clean
    if clean in _INDIC_TECH_TERM_MAP:
        return _INDIC_TECH_TERM_MAP[clean]
    # Also check word-by-word ONLY when every word is ASCII or in the known map.
    words = clean.split()
    mapped: list[str] = []
    for w in words:
        if not has_indic_script(w):
            mapped.append(w)
        elif w in _INDIC_TECH_TERM_MAP:
            mapped.append(_INDIC_TECH_TERM_MAP[w])
        else:
            return None
    return " ".join(mapped).strip() or None
