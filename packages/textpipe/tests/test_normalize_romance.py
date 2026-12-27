"""Numbers and abbreviations the voice reads wrong in Spanish, French,
Italian and Portuguese (`normalize_romance.py`)."""

import pytest

from textpipe.clean import nfkc
from textpipe.normalize import normalize, reads_otherwise


@pytest.mark.parametrize(
    "language,src,want",
    [
        ("es", "1.234 personas, 1.234.567", "1234 personas, 1234567"),
        ("es", "3,50 € y 1.234,5", "3 coma 50 € y 1234 coma 5"),
        ("es", "1,234 en México, 3.50, 0.234", "1,234 en México, 3.50, 0.234"),
        ("es", "El Sr. López y D. Juan", "El señor López y don Juan"),
        ("es", "D. H. Lawrence", "D. H. Lawrence"),
        ("es", "Franklin D. Roosevelt, J. D. Salinger", "Franklin D. Roosevelt, J. D. Salinger"),
        ("es", "Según D. Juan, el Rey D. Felipe y a D. Luis", "Según don Juan, el Rey don Felipe y a don Luis"),
        ("es", "Vino Ana. D. Juan no.", "Vino Ana. don Juan no."),
        ("fr", "Edward M. Forster, J. M. Coetzee, J.-M. Roux", "Edward M. Forster, J. M. Coetzee, J.-M. Roux"),
        ("fr", "Selon M. Dupont, D’après M. Roux, dit M. Petit", "Selon Monsieur Dupont, D’après Monsieur Roux, dit Monsieur Petit"),
        ("es", "Voy con Ud. No sé, Ud. sabe.", "Voy con usted. No sé, usted sabe."),
        ("es", "2½ tazas, 1½ litro, ½ taza", "2 y media tazas, 1 y medio litro, media taza"),
        ("es", "21⁄2 tazas", "2 y media tazas"),
        ("es", "1.º y 2.ª, n.º 5, pág. 7", "1º y 2ª, número 5, página 7"),
        ("es", "1.o de mayo", "1º de mayo"),
        ("es", "10⁶, 5 m², 10 km/h", "10 elevado a 6, 5 metros cuadrados, 10 kilómetros por hora"),
        ("es", "la guerra.¹ En 1914² fue", "la guerra. En 1914 fue"),
        ("es", "de 1914–1918, a -5 °C", "de 1914 a 1918, a menos 5 °C"),
        ("es", "-20 años, 10-20, cap. 1,2,3", "-20 años, 10-20, cap. 1,2,3"),
        ("fr", "M. Dupont et MM. Roux", "Monsieur Dupont et Messieurs Roux"),
        ("fr", "le XIXe siècle, Ier, Louis XIV", "le dix-neuvième siècle, premier, Louis XIV"),
        ("fr", "le 2e jour, 80e, XXIe", "le deuxième jour, quatre-vingtième, vingt et unième"),
        ("fr", "n° 5, p. 7, 3,50 €", "numéro 5, page 7, 3 virgule 50 €"),
        ("fr", "en 44 av. J.-C. Puis", "en 44 avant Jésus-Christ. Puis"),
        ("it", "Il Sig. Rossi, 1.234 persone, n. 5", "Il signor Rossi, 1234 persone, numero 5"),
        ("pt", "O Sr. Silva pagou R$ 5,00.", "O senhor Silva pagou 5 reais."),
        ("pt", "R$ 1.234,56 e R$ 5 milhões", "1234 reais e 56 centavos e 5 milhões de reais"),
        ("pt-BR", "1.234", "1234"),
        ("de", "1.234 und 3,50", "1.234 und 3,50"),
    ],
)
def test_romance_numbers(language, src, want):
    n = normalize(src, language)
    assert n.text == want
    assert "".join(src[a:b] for *_, a, b in n.spans) == src
    assert "".join(n.text[a:b] for a, b, *_ in n.spans) == n.text
    assert reads_otherwise(src, language) or n.text == src


def test_a_book_read_with_an_initial_as_a_title_is_read_again():
    assert reads_otherwise("Franklin D. Roosevelt", "es")


def test_ordinal_signs_stay_in_the_text():
    assert nfkc("1.º y 2ª") == "1.º y 2ª"
