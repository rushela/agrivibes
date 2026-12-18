"""Unit tests for Case 7: LanguageLayer (detection, glossary, mask/restore, number check)."""

import asyncio

from langchain_core.messages import AIMessage

from agrivibe.core.language import (
    FALLBACK_NOTE,
    LanguageLayer,
    detect_language,
    extract_numbers_and_field_ids,
    load_glossary,
    mask_protected_tokens,
    normalize_digits,
    restore_protected_tokens,
    verify_numbers_and_fields,
)
from tests.fakes import ScriptedChatModel


def test_detect_language_sinhala_mixed_and_unsure():
    assert detect_language("මගේ කුඹුරට මතුපිට පොහොර යොදන්නද?") == "si"
    # Mixed Sinhala + English ("Minneriya field", "rain")
    assert detect_language("Minneriya field එකට rain තියෙනවද? වී වගාවට බලපානවද?") == "si"
    # Pure English
    assert detect_language("Should I apply top-dressing to SL-PADDY-MINNERIYA?") == "en"
    # Unsure / non-Sinhala (punctuation, digits, Tamil) -> treated as English
    assert detect_language("??? 12345") == "en"
    assert detect_language("நெல் வயல்") == "en"


def test_glossary_has_at_least_10_terms():
    terms = load_glossary()
    assert len(terms) >= 10
    for term in terms:
        assert term.get("en")
        assert term.get("si")


def test_mask_and_restore_protected_tokens():
    text = "Apply Bg 300 on SL-PADDY-MINNERIYA sown 2026-03-15 [paddy_cultivation_guide:p3]."
    masked, tokens = mask_protected_tokens(text)
    assert tokens == ["Bg 300", "SL-PADDY-MINNERIYA", "2026-03-15", "[paddy_cultivation_guide:p3]"]
    assert "__TOKEN_0__" in masked
    assert "SL-PADDY-MINNERIYA" not in masked

    restored, ok = restore_protected_tokens(masked, tokens)
    assert ok is True
    assert restored == text

    # Missing placeholder is detected
    broken, ok = restore_protected_tokens("Apply __TOKEN_0__ on __TOKEN_1__", tokens)
    assert ok is False


def test_number_check_normalizes_digits_ranges_and_ignores_citations():
    assert normalize_digits("෨෦–෩෦ mm") == "20-30 mm"
    nums, fields = extract_numbers_and_field_ids(
        "Field SL-PADDY-MINNERIYA: 20–30 mm rain, NDVI -15.2% on 2026-03-15 [paddy_guide:p3]."
    )
    assert fields == {"SL-PADDY-MINNERIYA"}
    assert {"20", "30", "15.2", "2026", "03", "15"}.issubset(nums)
    assert "3" not in nums  # citation page number ignored

    assert verify_numbers_and_fields(
        "Wait: 20-30 mm rain expected on SL-PADDY-MINNERIYA (NDVI -15.2%).",
        "රැඳී සිටින්න: SL-PADDY-MINNERIYA හි 20–30 mm වැසි ඇත (NDVI -15.2%).",
    )


def test_translate_to_english_injects_glossary_and_preserves_tokens():
    model = ScriptedChatModel(
        replies=[AIMessage(content="Should I apply top-dressing on __TOKEN_0__ for __TOKEN_1__?")]
    )
    layer = LanguageLayer(model)
    original = "SL-PADDY-MINNERIYA හි Bg 300 සඳහා මතුපිට පොහොර යොදන්නද?"

    translated = asyncio.run(layer.translate_to_english(original, "si"))

    assert translated == "Should I apply top-dressing on SL-PADDY-MINNERIYA for Bg 300?"
    # Glossary was injected into the system prompt
    system_prompt = model.received[0][0].content
    assert "top-dressing = මතුපිට පොහොර යෙදීම" in system_prompt


def test_translate_from_english_number_mismatch_retries_then_falls_back():
    # Both initial translation and retry alter "20 mm" -> "25 mm"
    model = ScriptedChatModel(
        replies=[
            AIMessage(content="__TOKEN_0__ හි 25 mm වැසි ඇත."),
            AIMessage(content="__TOKEN_0__ හි 25 mm වැසි ඇත."),
        ]
    )
    layer = LanguageLayer(model)
    english = "SL-PADDY-MINNERIYA has 20 mm of rain."

    answer, verified = asyncio.run(layer.translate_from_english(english, "si"))

    assert verified is False
    assert model.calls == 2  # initial + 1 retry
    assert answer.startswith(FALLBACK_NOTE)
    assert english in answer


def test_translate_from_english_missing_placeholder_retries_then_falls_back():
    # Fake translator drops __TOKEN_0__ on both attempts
    model = ScriptedChatModel(
        replies=[
            AIMessage(content="20 mm වැසි ඇත."),
            AIMessage(content="20 mm වැසි ඇත."),
        ]
    )
    layer = LanguageLayer(model)
    english = "SL-PADDY-MINNERIYA has 20 mm of rain."

    answer, verified = asyncio.run(layer.translate_from_english(english, "si"))

    assert verified is False
    assert model.calls == 2
    assert answer.startswith(FALLBACK_NOTE)
    assert english in answer


def test_translate_from_english_retry_succeeds():
    # First attempt drops "20", retry fixes it
    model = ScriptedChatModel(
        replies=[
            AIMessage(content="__TOKEN_0__ හි 25 mm වැසි ඇත."),
            AIMessage(content="__TOKEN_0__ හි 20 mm වැසි ඇත."),
        ]
    )
    layer = LanguageLayer(model)
    english = "SL-PADDY-MINNERIYA has 20 mm of rain."

    answer, verified = asyncio.run(layer.translate_from_english(english, "si"))

    assert verified is True
    assert model.calls == 2
    assert answer == "SL-PADDY-MINNERIYA හි 20 mm වැසි ඇත."
