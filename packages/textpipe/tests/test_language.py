"""Tests for language detection and normalization (textpipe.language)."""

from __future__ import annotations

import pytest
from pathlib import Path

from reportlab.pdfgen import canvas

from textpipe.language import detect_language, normalize_language_tag
from .language_samples import SAMPLES
from textpipe.extract import extract_document


class TestNormalizeLanguageTag:
    """Test cases for normalize_language_tag()."""

    def test_normalize_lowercase(self):
        """2-letter lowercase codes pass through unchanged."""
        assert normalize_language_tag("en") == "en"
        assert normalize_language_tag("es") == "es"
        assert normalize_language_tag("fr") == "fr"

    def test_normalize_uppercase(self):
        """Uppercase codes are converted to lowercase."""
        assert normalize_language_tag("EN") == "en"
        assert normalize_language_tag("ES") == "es"
        assert normalize_language_tag("FR") == "fr"

    def test_normalize_mixed_case(self):
        """Mixed case is normalized to lowercase."""
        assert normalize_language_tag("En") == "en"
        assert normalize_language_tag("eN") == "en"

    def test_normalize_with_region_hyphen(self):
        """Hyphen-separated region codes are preserved with uppercase region."""
        assert normalize_language_tag("en-US") == "en-US"
        assert normalize_language_tag("pt-BR") == "pt-BR"
        assert normalize_language_tag("es-ES") == "es-ES"

    def test_normalize_with_region_lowercase(self):
        """Lowercase region codes are converted to uppercase."""
        assert normalize_language_tag("en-us") == "en-US"
        assert normalize_language_tag("pt-br") == "pt-BR"

    def test_normalize_with_region_underscore(self):
        """Underscores are converted to hyphens."""
        assert normalize_language_tag("en_US") == "en-US"
        assert normalize_language_tag("pt_BR") == "pt-BR"
        assert normalize_language_tag("en_us") == "en-US"

    def test_normalize_three_letter_iso_639_2(self):
        """3-letter ISO-639-2 codes are mapped to 2-letter codes."""
        assert normalize_language_tag("eng") == "en"
        assert normalize_language_tag("spa") == "es"
        assert normalize_language_tag("fra") == "fr"
        assert normalize_language_tag("fre") == "fr"  # alternate French
        assert normalize_language_tag("ita") == "it"
        assert normalize_language_tag("por") == "pt"
        assert normalize_language_tag("hin") == "hi"

    def test_normalize_three_letter_with_region(self):
        """3-letter codes with regions are normalized (region must be 2 letters)."""
        assert normalize_language_tag("eng-US") == "en-US"
        assert normalize_language_tag("spa-ES") == "es-ES"
        assert normalize_language_tag("por-BR") == "pt-BR"

    def test_normalize_three_letter_uppercase(self):
        """3-letter codes in uppercase are normalized."""
        assert normalize_language_tag("ENG") == "en"
        assert normalize_language_tag("SPA") == "es"

    def test_normalize_additional_three_letter_codes(self):
        """Additional 3-letter codes from the extended map."""
        assert normalize_language_tag("deu") == "de"
        assert normalize_language_tag("ger") == "de"  # alternate German
        assert normalize_language_tag("jpn") == "ja"
        assert normalize_language_tag("zho") == "zh"
        assert normalize_language_tag("chi") == "zh"  # alternate Chinese

    def test_normalize_none_and_empty(self):
        """None, empty strings, and whitespace return None."""
        assert normalize_language_tag(None) is None
        assert normalize_language_tag("") is None
        assert normalize_language_tag("   ") is None

    def test_normalize_undetermined(self):
        """'und' and full 'undetermined' return None."""
        assert normalize_language_tag("und") is None
        assert normalize_language_tag("undetermined") is None

    def test_normalize_invalid_full_words(self):
        """Full language names are not accepted."""
        assert normalize_language_tag("english") is None
        assert normalize_language_tag("Spanish") is None
        assert normalize_language_tag("FRENCH") is None
        assert normalize_language_tag("italian") is None
        assert normalize_language_tag("portuguese") is None
        assert normalize_language_tag("hindi") is None

    def test_normalize_invalid_too_many_parts(self):
        """Too many parts (e.g., 'xx-yy-zz-ww') return None."""
        assert normalize_language_tag("en-US-foobar") is None
        assert normalize_language_tag("xx-yy-zz-ww") is None

    def test_normalize_invalid_region_length(self):
        """Region codes that aren't exactly 2 letters return None."""
        assert normalize_language_tag("en-USA") is None  # region too long
        assert normalize_language_tag("en-U") is None   # region too short

    def test_normalize_invalid_language_length(self):
        """Language codes that aren't 2 or 3 letters return None."""
        assert normalize_language_tag("e") is None       # too short
        assert normalize_language_tag("engl") is None    # 4 letters
        assert normalize_language_tag("english") is None # 7 letters

    def test_normalize_codes_of_every_language_a_voice_model_speaks(self):
        """EPUB metadata in 3-letter or legacy form: each comes back as the
        code the voice models use."""
        for raw, want in {
            "nld": "nl", "dut": "nl", "swe": "sv", "dan": "da", "nob": "no", "nno": "no",
            "fin": "fi", "pol": "pl", "ces": "cs", "cze": "cs", "ron": "ro", "rus": "ru",
            "ukr": "uk", "tur": "tr", "kor": "ko", "swa": "sw",
        }.items():
            assert normalize_language_tag(raw) == want, raw

    def test_normalize_norwegian_bokmal_and_nynorsk_to_no(self):
        """Every model calls Norwegian "no"; a book tagged nb/nn must match."""
        assert normalize_language_tag("nb") == "no"
        assert normalize_language_tag("nn-NO") == "no-NO"
        assert normalize_language_tag("nb_NO") == "no-NO"

    def test_normalize_unknown_three_letter_code(self):
        """Unknown 3-letter codes return None."""
        assert normalize_language_tag("zzz") is None
        assert normalize_language_tag("xxx") is None


class TestDetectLanguage:
    """Test cases for detect_language()."""

    def test_detect_english(self):
        """A typical English paragraph should be detected."""
        text = (
            "The quick brown fox jumps over the lazy dog. This is a common English phrase "
            "used to test keyboards and fonts. English is one of the most widely spoken "
            "languages in the world. The language has influenced many other languages with "
            "its vocabulary and grammar patterns. Today, English is used as a lingua franca "
            "in international business, science, and diplomacy. Many people learn English as "
            "a second language to improve their career prospects. The structure of English "
            "sentences follows subject-verb-object word order. English also features definite "
            "and indefinite articles like 'the' and 'a' that modify nouns."
        )
        result = detect_language(text)
        assert result == "en"

    def test_detect_spanish(self):
        """A typical Spanish paragraph should be detected."""
        text = (
            "El rápido zorro marrón salta sobre el perro perezoso. Esta es una frase común "
            "en español utilizada para probar teclados y fuentes. El español es uno de los "
            "idiomas más hablados en el mundo. El idioma ha influido en muchos otros idiomas "
            "con su vocabulario y patrones gramaticales. Hoy en día, el español se utiliza como "
            "lengua internacional en los negocios, la ciencia y la diplomacia. Muchas personas "
            "aprenden español como segundo idioma para mejorar sus perspectivas de carrera. "
            "La estructura de las oraciones en español sigue el orden sujeto-verbo-objeto. "
            "El español también presenta artículos definidos e indefinidos como 'el' y 'un'."
        )
        result = detect_language(text)
        assert result == "es"

    def test_detect_french(self):
        """A typical French paragraph should be detected."""
        text = (
            "Le rapide renard brun saute par-dessus le chien paresseux. C'est une phrase commune "
            "en français utilisée pour tester les claviers et les polices. Le français est l'une "
            "des langues les plus parlées au monde. La langue a influencé de nombreuses autres "
            "langues avec son vocabulaire et ses modèles grammaticaux. Aujourd'hui, le français "
            "est utilisé comme une lingua franca dans les affaires internationales, la science "
            "et la diplomatie. De nombreuses personnes apprennent le français comme deuxième langue "
            "pour améliorer leurs perspectives de carrière. La structure des phrases en français "
            "suit l'ordre sujet-verbe-objet. Le français comporte également des articles définis "
            "et indéfinis comme 'le' et 'un'."
        )
        result = detect_language(text)
        assert result == "fr"

    def test_detect_italian(self):
        """A typical Italian paragraph should be detected."""
        text = (
            "La veloce volpe marrone salta oltre il cane pigro. Questa è una frase comune in "
            "italiano utilizzata per testare tastiere e caratteri. L'italiano è una delle lingue "
            "più parlate al mondo. La lingua ha influenzato molte altre lingue con il suo vocabolario "
            "e i modelli grammaticali. Oggi, l'italiano viene utilizzato come una lingua franca "
            "negli affari internazionali, nella scienza e nella diplomazia. Molte persone imparano "
            "l'italiano come seconda lingua per migliorare le loro prospettive di carriera. La struttura "
            "delle frasi in italiano segue l'ordine soggetto-verbo-oggetto. L'italiano ha anche articoli "
            "definiti e indefiniti come 'il' e 'un'."
        )
        result = detect_language(text)
        assert result == "it"

    def test_detect_portuguese(self):
        """A typical Portuguese paragraph should be detected."""
        text = (
            "A rápida raposa marrom salta sobre o cão preguiçoso. Esta é uma frase comum em "
            "português usada para testar teclados e fontes. O português é um dos idiomas mais "
            "falados no mundo. O idioma influenciou muitos outros idiomas com seu vocabulário "
            "e padrões gramaticais. Hoje, o português é usado como uma língua franca nos negócios "
            "internacionais, ciência e diplomacia. Muitas pessoas aprendem português como segundo "
            "idioma para melhorar suas perspectivas de carreira. A estrutura das sentenças em português "
            "segue a ordem sujeito-verbo-objeto. O português também possui artigos definidos e indefinidos "
            "como 'o' e 'um'."
        )
        result = detect_language(text)
        assert result == "pt"

    def test_detect_hindi(self):
        """A typical Hindi paragraph should be detected."""
        text = (
            "तेज लोमड़ी भूरे रंग का कुत्ता पार कूद गया। यह एक सामान्य हिंदी वाक्य है जो कीबोर्ड और फॉन्ट "
            "का परीक्षण करने के लिए उपयोग किया जाता है। हिंदी विश्व में सबसे अधिक बोली जाने वाली भाषाओं में से "
            "एक है। भाषा ने अपनी शब्दावली और व्याकरणिक पैटर्न के साथ कई अन्य भाषाओं को प्रभावित किया है। आजकल, "
            "हिंदी का उपयोग अंतर्राष्ट्रीय व्यवसाय, विज्ञान और राजनयिकता में एक सामान्य भाषा के रूप में किया जाता है। "
            "बहुत से लोग अपने करियर की संभावनाओं में सुधार के लिए हिंदी को दूसरी भाषा के रूप में सीखते हैं।"
        )
        result = detect_language(text)
        assert result == "hi"

    def test_detect_english_with_numbers_and_punctuation(self):
        """English with numbers and punctuation should still be detected."""
        text = (
            "The year 2024 is here! We have 100% confidence that the English language "
            "will remain dominant. This is because: (1) it is widely spoken, (2) it dominates "
            "technology, and (3) it influences culture. Dr. Smith noted that over $1,000,000 "
            "has been invested in language education. The ratio is approximately 3:1. "
            "See www.example.com for more info! Important note: English matters to everyone. "
            "Will you learn? Of course! The answer is 'yes' – absolutely."
        )
        result = detect_language(text)
        assert result == "en"

    def test_detect_short_text_returns_none(self):
        """Very short text (< 20 tokens) should return None."""
        text = "Hello, how are you today?"
        result = detect_language(text)
        assert result is None

    def test_detect_empty_text_returns_none(self):
        """Empty text should return None."""
        assert detect_language("") is None
        assert detect_language(None) is None

    def test_detect_whitespace_only_returns_none(self):
        """Whitespace-only text should return None."""
        assert detect_language("   ") is None
        assert detect_language("\n\n\t") is None

    def test_detect_mixed_language_returns_none(self):
        """Mixed-language text (ambiguous) may return None or dominant language."""
        # 50/50 mix should be ambiguous
        english = "the and of to in is that it for was with as on at from by this have or be"
        spanish = "el la de que y en los del las por con para una su al lo como más o pero"
        mixed = english + " " + spanish
        result = detect_language(mixed)
        # Just assert it doesn't crash; the result is implementation-dependent
        assert result in (None, "en", "es")

    def test_detect_with_max_words_limit(self):
        """Respects the max_words parameter."""
        # Create a very long English text
        text = (
            "the and of to in is that it for was with as on at from by this have or be "
            * 100  # Repeat to create a long text with many stopwords
        )
        # With high max_words, should detect "en"
        result = detect_language(text, max_words=10000)
        assert result == "en"

    def test_detect_devanagari_detection_via_script(self):
        """Devanagari script (>= 30%) triggers Hindi detection."""
        # Mostly Hindi Devanagari text
        hindi = (
            "हिंदी भाषा है जो भारत में बोली जाती है। "
            "यह एक महत्वपूर्ण भाषा है। "
            "हिंदी बहुत सुंदर है। "
            * 3
        )
        result = detect_language(hindi)
        assert result == "hi"


class TestDetectLanguageEdgeCases:
    """Edge cases and boundary conditions."""

    def test_detect_exactly_20_tokens(self):
        """Text with exactly 20 tokens should be detected."""
        # Crafted to have exactly 20 stopwords in English
        text = (
            "the and of to in is that it for was with as on at from by this have or be"
        )
        tokens = text.split()
        assert len(tokens) == 20
        result = detect_language(text)
        # Should potentially be detected since we have 20 tokens
        # (but depends on stopword match threshold)
        assert result in (None, "en")

    def test_detect_19_tokens(self):
        """Text with 19 tokens should return None."""
        text = "the and of to in is that it for was with as on at from by this have or"
        tokens = text.split()
        assert len(tokens) == 19
        result = detect_language(text)
        assert result is None

    def test_detect_punctuation_stripped(self):
        """Punctuation should be stripped during tokenization."""
        text = (
            "The, and, of... to! in? is: that; it, for. was; with, as; on. at, from; by! this? have. or; be, on! "
            "The and of to in is that it for was with as on at from by this have or be on "
            "The and of to in is that it for was with as on at from by this have or be"
        )
        result = detect_language(text)
        assert result == "en"

    def test_detect_case_insensitive(self):
        """Detection should work regardless of case."""
        english_upper = (
            "THE AND OF TO IN IS THAT IT FOR WAS WITH AS ON AT FROM BY THIS HAVE OR BE "
            "THE AND OF TO IN IS THAT IT FOR WAS WITH AS ON AT FROM BY THIS HAVE OR BE ON "
            "THE AND OF TO IN IS THAT IT FOR WAS WITH AS ON AT FROM BY THIS HAVE OR BE ON"
        )
        result = detect_language(english_upper)
        assert result == "en"


class TestPDFLanguageExtraction:
    """Test PDF /Lang catalog extraction."""

    def test_extract_pdf_lang_from_catalog(self, tmp_path: Path):
        """PDF with /Lang in catalog should have language extracted."""
        # Create a minimal PDF with /Lang set to fr-FR
        pdf_path = tmp_path / "test_lang.pdf"
        # reportlab writes `lang` as the catalog's /Lang entry
        c = canvas.Canvas(str(pdf_path), lang="fr-FR")
        c.drawString(72, 720, "Bonjour le monde")
        c.showPage()
        c.save()

        # Extract and verify language is detected from PDF metadata
        raw = extract_document(pdf_path)
        assert raw.metadata.get("language") == "fr-FR"

    def test_extract_pdf_lang_normalized(self, tmp_path: Path):
        """PDF /Lang should be stored as-is and normalized during pipeline."""
        # Create a PDF with /Lang set to "en"
        pdf_path = tmp_path / "test_lang_en.pdf"
        c = canvas.Canvas(str(pdf_path), lang="en")
        c.drawString(72, 720, "Hello world")
        c.showPage()
        c.save()

        # Extract and verify
        raw = extract_document(pdf_path)
        assert raw.metadata.get("language") == "en"


class TestDetectManyLanguages:
    """Every sample in `language_samples` -- prose, dialogue, non-fiction,
    old literary text, ~50-word chapter-sized pieces, and non-Latin
    scripts -- comes back as its own language."""

    @pytest.mark.parametrize("key", sorted(SAMPLES))
    def test_sample_detected(self, key):
        assert detect_language(SAMPLES[key]) == key.split("_")[0]

    @pytest.mark.parametrize(
        ("key", "old_wrong_answer"),
        [("nl", "fr"), ("nl_dialog", "fr"), ("ca", "es"), ("gl", "pt"), ("sv", "es")],
    )
    def test_unsupported_neighbours_are_not_pulled_onto_a_voice_language(self, key, old_wrong_answer):
        """Regression: before these languages had stopword lists, their
        "de"/"en"/"la"/"que" made Dutch look French, Catalan and Swedish
        Spanish, Galician Portuguese -- and the book got that voice."""
        assert detect_language(SAMPLES[key]) not in (old_wrong_answer, None)

    def test_japanese_needs_kana_else_chinese(self):
        assert detect_language(SAMPLES["ja"]) == "ja"
        assert detect_language(SAMPLES["zh"]) == "zh"

    def test_bulgarian_is_not_russian(self):
        bulgarian = (
            "Беше късна есен, когато непознатият дойде за първи път в селото. Никой не знаеше "
            "откъде е дошъл, а той не изглеждаше да иска да каже на някого. Той нае стая над "
            "фурната и прекарваше повечето дни в разходки покрай реката."
        )
        assert detect_language(bulgarian) == "bg"
        assert detect_language(SAMPLES["ru"]) == "ru"
        assert detect_language(SAMPLES["uk"]) == "uk"
