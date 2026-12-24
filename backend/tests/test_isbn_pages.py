"""ISBNs out of printed text: the forms a number is printed in (``isbn.occurrences``) and which of a file's ISBNs are the
book's own (``isbn_pages.own``). Every title, name and number here is made up."""

import time

import pytest

from app.services import isbn, isbn_pages
from app.services.books import _isbn13_check, normalize_isbn


def make(first12: str) -> str:
    return first12 + _isbn13_check(first12)


def dashed(n: str) -> str:
    return f"{n[:3]}-{n[3]}-{n[4:8]}-{n[8:12]}-{n[12]}"


THIRTEEN = make("978123456789")
TEN = "123456789X"  # the same book
D = dashed(THIRTEEN)


# --- how a number is printed ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    f"ISBN {D}", f"ISBN-13: {D}", f"ISBN 13: {D}", f"ISBN13: {D}", f"ISBN-10 {TEN}", f"ISBN 10: {TEN}", f"ISBN10: {TEN}",
    f"ISBN # {TEN}", f"ISBN#{TEN}", f"ISBN No. {TEN}", f"ISBN Nr {TEN}", f"ISBN number: {TEN}", f"ISBN = {TEN}",
    f"SBN {TEN}", f"(SBN: {TEN})", f"lSBN {D}", f"1SBN {D}", f"e-ISBN {D}", f"eISBN: {D}", f"ISBN\n{TEN}",
    f"ISBN (paperback edition, revised): {TEN}", f"ISBN: {TEN[:9]} {TEN[9]}", "ISBN 978.1.2345.6789.7", "978.1.2345.6789.7",
    "ISBN 978—1—2345—6789—7", "ISBN 978-1-2345-6789–7", "ISBN 978-1-\n2345-6789-7", "978-1-\n2345-6789-7",
    "ISBN: 978­-1-2345-6789-7", "ISBN 978 1 2345 6789 7 51999", "ISBN 9 781234 567897",
    "ISBN " + "".join(chr(0x660 + int(c)) for c in THIRTEEN),  # Arabic-Indic digits: stored as 0-9
])
def test_the_forms_a_number_is_printed_in(text):
    assert isbn.find_all(text) == [THIRTEEN]


@pytest.mark.parametrize("text", [
    # the first ten digits of each pass as an ISBN-10:
    "ISBN 978-1-0000-0742-0",  # a misread digit
    "ISBN 978-1-0000-1542",  # one missing
    "ISBN 978-1-0000-23\n\n1009876543", "ISBN: 979-8-8000-013",
    "ISBN 978-1-0000-31O2-9",  # a letter for a digit
    "ISBN 978-I-2345-6789-7", "xSBN 123456789X", "ISBN 978³1234567890", "tel. 123456789X", "ISBN",
])
def test_a_damaged_number_is_no_isbn(text):
    assert isbn.find_all(text) == []


def test_an_isbn10_that_begins_like_an_isbn13():
    assert isbn.find_all("ISBN 978-100-000-7") == [normalize_isbn("9781000007")]  # Nigeria's group, printed as an ISBN-10


def test_a_number_that_begins_like_its_label_is_still_read():
    assert isbn.find_all("ISBN 1002345677") == isbn.find_all("ISBN 10 1002345677") == [normalize_isbn("1002345677")]


def test_only_decimal_digits_are_stored():
    arabic = "".join(chr(0x660 + int(c)) for c in THIRTEEN)
    assert normalize_isbn(arabic) == THIRTEEN and normalize_isbn(arabic).isascii()
    assert normalize_isbn("ISBN-13: 978-1-2345-6789-7") == normalize_isbn("urn:isbn:" + TEN) == THIRTEEN
    assert normalize_isbn("97812345678²7") is None


@pytest.mark.parametrize("piece", ["ISBN", "ISBN ", "ISBN (", "978-", "9", " ", "ISBN 1", "-", "ISBN\n", "ISBN 978-1-\n"])
def test_long_input_takes_no_long_time(piece):
    began = time.process_time()
    isbn.find_all(piece * (200_000 // len(piece)))
    assert time.process_time() - began < 5


def test_the_registration_group():
    assert [isbn.area(make(p)) for p in ("978030640615", "978100000000", "979850000000", "978300010001", "978400070001",
                                         "978830050001", "978999000000", "978615000000", "979100000000")] \
        == ["en", "en", "en", "9783", "9784", "97883", "978999", "978615", "97910"]


# --- whose number it is ---------------------------------------------------------------------------------------------

DE, DE2, FR, FR2, ES, IT = (make(p) for p in ("978300010001", "978300010002", "978200020001", "978200020002",
                                              "978840030001", "978880040001"))
PL, PL_EBOOK, EN, EN_EBOOK, JP = (make(p) for p in ("978830050001", "978830050002", "978100060001", "978100060002",
                                                    "978400070001"))
A, B, C = (make(p) for p in ("978100090001", "978100090002", "978100090003"))
ADVERT = (f"MORE GREAT BOOKS from Moonlit Press! Night Harbor Vol. 1 ISBN {dashed(A)} $19.99 Tin Parade Vol. 2 "
          f"ISBN {dashed(B)} $17.99 Star Orchard ISBN {dashed(C)} Available now")
IMPRINT = f"© 2021 A. Berg. All rights reserved. First printing. Printed in Canada. ISBN {dashed(EN)}"


@pytest.mark.parametrize("texts, expected", [
    ([ADVERT, "Impressum. Deutsche Erstausgabe 2019. © 2019 Mondverlag GmbH, Hamburg. Alle Rechte vorbehalten. Übersetzung: "
              f"A. Berg. Druck: Druckhaus Nord. ISBN {dashed(DE)}. Printed in Germany"], DE),
    ([f"Weitere Titel aus unserem Programm: Nachtwald 2 ISBN {dashed(DE2)} Mondsee ISBN {dashed(A)} 14,99 EUR",
      f"© 2019 Mondverlag. Alle Rechte vorbehalten. 1. Auflage. Gedruckt in Italien. ISBN {dashed(DE)}"], DE),
    ([f"Du même auteur, chez le même éditeur : La Nuit ISBN {dashed(FR2)}",
      "© Éditions du Quai, 2018. Tous droits réservés. Dépôt légal : mars 2018. Achevé d'imprimer en France. "
      f"ISBN {dashed(FR)}"], FR),
    ([f"© 2020 Editorial Luna. Todos los derechos reservados. Primera edición: mayo 2020. ISBN: {dashed(ES)}", ADVERT], ES),
    ([f"© 2017 Edizioni Mare. Tutti i diritti riservati. Prima edizione. Stampato in Italia. ISBN {dashed(IT)}", ADVERT], IT),
    ([f"2015年3月1日 初版発行 発行所 月光社 印刷 東日 ISBN {dashed(JP)} 定価 本体600円"], JP),
    ([f"A tale of two lighthouses. $24.99 ISBN {dashed(EN)}"], EN),  # a back cover alone
    ([f"A tale of two lighthouses. $24.99 ISBN {dashed(EN)}", ADVERT], EN),
    ([IMPRINT + " Library of Congress data. Also available from Moonlit: Tin Parade", ADVERT], EN),
    ([f"{IMPRINT} (paperback). A catalogue record for this book is available from the British Library"], EN),
    ([f"First published in 1999 by Quai, ISBN {dashed(FR2)}. © 2021 Moonlit. All rights reserved."], FR2),
    ([ADVERT], None),
    # a list of many books and a page with one: a full-page advert
    ([" ".join(f"ISBN {make(f'9781000700{i:02d}')}" for i in range(12)), f"Night Harbor Vol. 1 ISBN {dashed(A)}"], None),
    ([f"The story continues in Night Harbor! On sale in May. ISBN {dashed(A)}"], None),
    ([f"MORE LIGHTHOUSE TITLES FROM MOONLIT: Night Harbor ISBN {dashed(A)}"], None),
    ([f"A tale of two lighthouses. ISBN {dashed(EN)}", f"Night Harbor, a novel. ISBN {dashed(A)}"], None),  # which one?
    ([f"Berg A., Lighthouses, 2001, ISBN {dashed(A)}. Morel L., Harbors, 1999, ISBN {dashed(B)}."], None),
    (["© 2021 Moonlit. All rights reserved. First printing."], None),
    ([], None), (["", None], None),
])
def test_the_books_own_isbn(texts, expected):
    assert next(iter(isbn_pages.own(texts).isbns), None) == expected


def test_an_adverts_numbers_are_known_as_other_books():
    got = isbn_pages.own([ADVERT, IMPRINT])
    assert (got.isbns, got.sure, got.others) == ((EN,), True, {A, B, C})
    back = isbn_pages.own([f"A tale. ISBN {dashed(EN)}"])
    assert (back.isbns, back.sure) == ((EN,), False)
    # an imprint with an advert line on it: its own number is not "another book's" for standing in an advert too
    assert EN not in isbn_pages.own([IMPRINT, f"Coming soon! ISBN {dashed(EN)}"]).others


def test_print_and_ebook_editions():
    text = (f"© 2021 Moonlit Press. All rights reserved. First edition. ISBN {dashed(EN)} (hardcover) "
            f"ISBN {dashed(EN_EBOOK)} (ebook) ISBN {dashed(A)}")
    got = isbn_pages.own([text])
    assert got.isbns == (EN, A, EN_EBOOK)  # after the primary: print and unnamed ones before an e-book's
    assert got.editions == {EN: "print", EN_EBOOK: "ebook"}
    text = (f"Wydanie I. Wydawca: Wydawnictwo Kwadra. Wszelkie prawa zastrzeżone. e-ISBN {dashed(PL_EBOOK)} "
            f"ISBN {dashed(PL)} (oprawa miękka)")
    got = isbn_pages.own([text])
    assert got.isbns == (PL_EBOOK, PL) and got.editions == {PL_EBOOK: "ebook", PL: "print"}


def test_a_translation_names_the_originals_isbn_too():
    text = (f"Tytuł oryginału: The Lamp. Original ISBN {dashed(EN)}. Przekład: J. Nowak. Wydawnictwo Kwadra. Wszelkie prawa "
            f"zastrzeżone. ISBN {dashed(PL)}")
    assert isbn_pages.own([text]).isbns == (PL,)
    # Japanese publishers print English books: the first number stays the first
    text = f"© 2021 Moonlit. All rights reserved. First edition. ISBN {dashed(JP)} ISBN {dashed(EN)} (ebook)"
    assert isbn_pages.own([text]).isbns == (JP, EN)


def test_a_page_that_lists_the_whole_set():
    text = (f"© 2021 Moonlit Press. All rights reserved. First edition. Printed in China. Boxed set ISBN {dashed(C)} "
            f"Vol. 1 ISBN {dashed(EN)} Vol. 2 ISBN {dashed(A)} Vol. 3 ISBN {dashed(B)}")
    assert isbn_pages.own([text], 2).isbns == (A,)
    assert isbn_pages.own([text]).isbns == (EN,)  # the volume is not known: the first, and no other volume beside it
    text = f"Wydanie I. Wydawnictwo Kwadra. Druk: Drukarnia. ISBN {dashed(PL)} (całość) ISBN {dashed(PL_EBOOK)} (t. II)"
    assert isbn_pages.own([text]).isbns == (PL_EBOOK,)
    text = f"Wydanie I. Wydawnictwo Kwadra. Druk: Drukarnia. ISBN {dashed(PL)} (całość)"
    assert isbn_pages.own([text]).isbns == (PL,)  # nothing better


def test_a_text_without_pages_is_judged_by_its_passages():
    story = "It rained all night over the harbor and nobody came. " * 400
    got = isbn_pages.own([IMPRINT + story + ADVERT + story + f" See Night Harbor, ISBN {dashed(DE)}. " + story])
    assert got.isbns == (EN,) and got.sure and {A, B, C} <= got.others
    assert isbn_pages.pages_of("short") == ["short"] and isbn_pages.pages_of(story) == []


def test_a_long_text_takes_no_long_time():
    for piece in ("more titles ", "© copyright wydanie ", f"ISBN {D} vol. 2 ", "printed and bound "):
        began = time.process_time()
        isbn_pages.own([piece * (100_000 // len(piece))])
        assert time.process_time() - began < 5, piece
