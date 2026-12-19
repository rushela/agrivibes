"""Language layer for AgriVibe (Case 7): Sinhala detection, glossary translation, and number checks.

Keeps all specialist agents running in English by:
1. Detecting the farmer's language deterministically from Unicode script ranges.
2. Masking protected identifiers (field IDs, rice varieties, ISO dates, citation IDs)
   before translation and restoring them afterwards.
3. Translating between Sinhala ("si") and English ("en") using a human-editable farm glossary.
4. Verifying that every number and field ID in the English answer survives translation,
   retrying once on mismatch and falling back to English with a short note if it still fails.
"""

import json
import logging
import re
import unicodedata
from pathlib import Path

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage

logger = logging.getLogger(__name__)

DEFAULT_GLOSSARY_PATH = Path(__file__).with_name("glossary.json")

# ISO 639-1 language codes; structured as a mapping so additional languages (e.g. "ta") are easy to add later.
LANGUAGE_NAMES: dict[str, str] = {
    "en": "English",
    "si": "Sinhala",
}

# Sinhala Unicode block: U+0D80 to U+0DFF. Any character in this range marks the message as Sinhala,
# even when mixed with English words like "Minneriya field" or "rain".
SINHALA_SCRIPT = re.compile(r"[\u0d80-\u0dff]")

# Sinhala Lith/astrological digits (U+0DE6..U+0DEF) and Tamil digits (U+0BE6..U+0BEF) -> ASCII 0..9.
_DIGIT_TRANSLATION = str.maketrans(
    {
        **{chr(0x0DE6 + i): str(i) for i in range(10)},
        **{chr(0x0BE6 + i): str(i) for i in range(10)},
        "–": "-",
        "—": "-",
    }
)

# Protected tokens that must pass through translation verbatim without transliteration or alteration:
# - Field IDs like SL-PADDY-MINNERIYA, SL-PADDY-KALA-WEWA
# - Rice varieties like Bg 300, BG-352, Bg 94-1
# - ISO dates like 2026-03-15
# - Citation bracket IDs like [paddy_cultivation_guide:p3] or [1]
PROTECTED_TOKEN_PATTERN = re.compile(
    r"\bSL-[A-Z0-9]+(?:-[A-Z0-9]+)+\b"
    r"|\b[Bb][Gg][\s-]?\d+(?:-\d+)?[a-zA-Z]?\b"
    r"|\b\d{4}-\d{2}-\d{2}\b"
    r"|\[(?:[A-Za-z0-9_.-]+:[A-Za-z0-9_.-]+|\d+)\]"
)

PLACEHOLDER_PATTERN = re.compile(r"__TOKEN_(\d+)__")
FIELD_ID_PATTERN = re.compile(r"\bSL-[A-Z0-9]+(?:-[A-Z0-9]+)+\b")
CITATION_PATTERN = re.compile(r"\[(?:[A-Za-z0-9_.-]+:[A-Za-z0-9_.-]+|\d+)\]")
NUMBER_PATTERN = re.compile(r"\d+(?:\.\d+)?")

FALLBACK_NOTE = (
    "[Note: The translation could not preserve all numbers or field identifiers accurately, "
    "so the English answer is shown below.]"
)


def detect_language(text: str) -> str:
    """Detects the message language deterministically using Unicode script ranges.

    Returns "si" if the message contains any Sinhala script character (U+0D80-U+0DFF),
    including mixed Sinhala/English messages. Returns "en" otherwise (including when unsure).
    """
    if SINHALA_SCRIPT.search(text):
        return "si"
    return "en"


def load_glossary(path: Path | None = None) -> list[dict[str, str]]:
    """Loads the farm-term glossary from a JSON file."""
    target = path or DEFAULT_GLOSSARY_PATH
    data = json.loads(target.read_text(encoding="utf-8"))
    terms = data.get("terms", [])
    if not isinstance(terms, list):
        raise TypeError(f"Invalid glossary format in {target}: 'terms' must be a list")
    return terms


def format_glossary(terms: list[dict[str, str]], lang: str) -> str:
    """Formats glossary pairs for `lang` (e.g. 'top-dressing' -> 'මතුපිට පොහොර යෙදීම')."""
    lines = [f"- {entry['en']} = {entry[lang]}" for entry in terms if "en" in entry and lang in entry]
    return "\n".join(lines)


def mask_protected_tokens(text: str) -> tuple[str, list[str]]:
    """Replaces protected tokens (field IDs, varieties, ISO dates, citations) with __TOKEN_i__ placeholders."""
    tokens: list[str] = []

    def _replace(match: re.Match[str]) -> str:
        idx = len(tokens)
        tokens.append(match.group(0))
        return f"__TOKEN_{idx}__"

    masked = PROTECTED_TOKEN_PATTERN.sub(_replace, text)
    return masked, tokens


def restore_protected_tokens(text: str, tokens: list[str]) -> tuple[str, bool]:
    """Restores __TOKEN_i__ placeholders back to their original values.

    Returns:
        (restored_text, ok): `ok` is False if any expected placeholder is missing after translation.
    """
    if not tokens:
        return text, True
    found_indices = {int(m.group(1)) for m in PLACEHOLDER_PATTERN.finditer(text)}
    expected_indices = set(range(len(tokens)))
    if not expected_indices.issubset(found_indices):
        return text, False
    restored = PLACEHOLDER_PATTERN.sub(
        lambda m: tokens[int(m.group(1))] if int(m.group(1)) < len(tokens) else m.group(0),
        text,
    )
    return restored, True


def normalize_digits(text: str) -> str:
    """Normalizes Sinhala/Tamil Unicode digits and dashes to ASCII."""
    return text.translate(_DIGIT_TRANSLATION)


def extract_numbers_and_field_ids(text: str) -> tuple[set[str], set[str]]:
    """Extracts normalized numbers and field IDs from `text`, ignoring citation bracket IDs.

    Returns:
        (numbers, field_ids): Sets of numeric strings (e.g. {'20', '30', '15.2'}) and
        field IDs (e.g. {'SL-PADDY-MINNERIYA'}).
    """
    normalized = normalize_digits(text)
    field_ids = set(FIELD_ID_PATTERN.findall(normalized))
    # Strip citation IDs and field IDs before extracting numbers so bracketed passage IDs
    # or numeric suffixes inside field IDs are not double-counted as standalone numbers.
    without_citations = CITATION_PATTERN.sub(" ", normalized)
    without_fields = FIELD_ID_PATTERN.sub(" ", without_citations)
    numbers = set(NUMBER_PATTERN.findall(without_fields))
    return numbers, field_ids


def verify_numbers_and_fields(english_text: str, translated_text: str) -> bool:
    """Checks that every number and field ID in `english_text` appears in `translated_text`."""
    expected_nums, expected_fields = extract_numbers_and_field_ids(english_text)
    actual_nums, actual_fields = extract_numbers_and_field_ids(translated_text)
    return expected_nums.issubset(actual_nums) and expected_fields.issubset(actual_fields)


def verify_direct_against_evidence(direct_text: str, evidence_text: str) -> bool:
    """Checks that every number and field ID in a direct-mode answer appears in the evidence."""
    answer_nums, answer_fields = extract_numbers_and_field_ids(direct_text)
    evidence_nums, evidence_fields = extract_numbers_and_field_ids(evidence_text)
    return answer_nums.issubset(evidence_nums) and answer_fields.issubset(evidence_fields)


def is_script_pure(text: str, target_lang: str) -> bool:
    """Checks that `text` contains only `target_lang` script and Latin/English letters.

    Protected tokens (field IDs, varieties, ISO dates, citations) are stripped first.
    Any remaining Unicode letter outside Sinhala (U+0D80-U+0DFF) and Latin (U+0041-U+024F)
    — such as Hangul, Bengali, Cyrillic, CJK, or Arabic — causes this check to return False.
    """
    if target_lang == "en":
        return True
    cleaned = PROTECTED_TOKEN_PATTERN.sub(" ", text)
    for ch in cleaned:
        if not unicodedata.category(ch).startswith("L"):
            continue
        if target_lang == "si" and "\u0d80" <= ch <= "\u0dff":
            continue
        if ch.isascii() or "\u0041" <= ch <= "\u024f":
            continue
        return False
    return True


def direct_advisory_instruction(
    target_lang: str,
    glossary: list[dict[str, str]] | None = None,
    strict: bool = False,
) -> str:
    """Builds the direct-language instruction and glossary block for the Advisory Agent."""
    lang_name = LANGUAGE_NAMES.get(target_lang, target_lang)
    terms = glossary if glossary is not None else load_glossary()
    glossary_block = format_glossary(terms, target_lang)
    strict_line = (
        f"\nCRITICAL: Do NOT use any Korean, Bengali, Cyrillic, Chinese, or other foreign characters. "
        f"Write ONLY in {lang_name} script and English letters, and keep all numbers and IDs exact."
        if strict
        else ""
    )
    return (
        f"\n\nIMPORTANT: Write your recommendation directly in {lang_name}. "
        f"Write only in {lang_name}. Use only {lang_name} and English letters. "
        "Keep numbers, units, dates and IDs exactly as given.\n"
        f"Use this farm glossary:\n{glossary_block}{strict_line}"
    )


class LanguageLayer:
    """Translates farmer messages to English and verifies translated answers back."""

    def __init__(self, model: BaseChatModel, glossary_path: Path | None = None):
        """Initializes the language layer with a chat model and farm glossary."""
        self.model = model
        self.glossary = load_glossary(glossary_path)

    def detect(self, text: str) -> str:
        """Detects the language of `text` ('si' or 'en')."""
        return detect_language(text)

    async def _translate(
        self,
        text: str,
        source_lang: str,
        target_lang: str,
        strict: bool = False,
    ) -> tuple[str, bool]:
        """Masks protected tokens, invokes the LLM to translate, and restores placeholders."""
        masked, tokens = mask_protected_tokens(text)
        glossary_lang = source_lang if target_lang == "en" else target_lang
        glossary_block = format_glossary(self.glossary, glossary_lang)

        strict_note = (
            "\nCRITICAL: You MUST keep every __TOKEN_0__, __TOKEN_1__, ... placeholder "
            "and every number, percentage, range, and date EXACTLY as written. "
            "Use ONLY Sinhala script and English/Latin letters; never mix other scripts."
            if strict
            else ""
        )
        system_prompt = (
            f"You are a precise agricultural translator translating from "
            f"{LANGUAGE_NAMES.get(source_lang, source_lang)} to {LANGUAGE_NAMES.get(target_lang, target_lang)}.\n"
            "Rules:\n"
            "- Translate meaning accurately and concisely.\n"
            "- Keep all __TOKEN_N__ placeholders completely unchanged.\n"
            "- Keep all numbers, decimals, ranges (e.g. 20-30), percentages, and units accurate.\n"
            f"- Use this farm glossary:\n{glossary_block}{strict_note}\n"
            "Return ONLY the translated text, with no extra commentary."
        )
        response = await self.model.ainvoke([SystemMessage(content=system_prompt), HumanMessage(content=masked)])
        translated_masked = response.text.strip()
        return restore_protected_tokens(translated_masked, tokens)

    async def translate_to_english(self, text: str, source_lang: str) -> str:
        """Translates a non-English farmer message to English for the agents.

        If a protected placeholder is lost during translation, retries once; if it still fails,
        returns the original message so no protected farm identifiers are corrupted.
        """
        if source_lang == "en":
            return text
        for strict in (False, True):
            try:
                translated, placeholders_ok = await self._translate(text, source_lang, "en", strict=strict)
            except Exception as error:  # noqa: BLE001 - fall back to original text if translator fails
                logger.warning("Input translation failed (strict=%s): %s", strict, error)
                continue
            if placeholders_ok:
                return translated
            logger.warning("Input translation dropped protected placeholder (strict=%s)", strict)
        return text

    async def translate_from_english(self, english_text: str, target_lang: str) -> tuple[str, bool]:
        """Translates an English answer to `target_lang`, verifying numbers, field IDs, and placeholders.

        Retries once on mismatch or missing placeholder. If the retry still fails, returns the
        English answer with a short explanatory note and `verified=False`.
        """
        if target_lang == "en":
            return english_text, True

        for strict in (False, True):
            try:
                translated, placeholders_ok = await self._translate(english_text, "en", target_lang, strict=strict)
            except Exception as error:  # noqa: BLE001 - fall back to English + note if translator fails
                logger.warning("Output translation failed (strict=%s): %s", strict, error)
                continue
            if (
                placeholders_ok
                and verify_numbers_and_fields(english_text, translated)
                and is_script_pure(translated, target_lang)
            ):
                return translated, True
            logger.warning(
                "Output translation check failed (placeholders_ok=%s, strict=%s)",
                placeholders_ok,
                strict,
            )

        return f"{FALLBACK_NOTE}\n\n{english_text}", False
