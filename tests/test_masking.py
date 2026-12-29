from orderdesk.masking import Masker


def test_personal_data_goes_and_the_order_stays():
    text = ("Ansprechpartner: Clara Winter\nTel. 040 5550 1180, Mobil +49 171 5550 1234, clara@firma.example\nIBAN DE02 1203 0000 0000 2020 51\n"
            "0010 WM-4711 1000 200 M 10 100 50\n0020 SK-0933-0840-ZN 4099900001022\nLieferung an Windhof Metallbau GmbH\n\nMit freundlichen Grüßen\nClara Winter")
    masked = Masker().mask(text).text
    for private in ("Clara", "Winter", "5550", "firma.example", "1203"):
        assert private not in masked
    for needed in ("0010 WM-4711 1000 200 M 10 100 50", "0020 SK-0933-0840-ZN 4099900001022", "Windhof Metallbau GmbH"):
        assert needed in masked


def test_known_contacts_go_wherever_they_stand():
    assert Masker(["Björn Hansen"]).mask("fragt björn hansen, der weiß es").text == "fragt [PERSON_1], der weiß es"


def test_one_person_is_one_token_across_documents():
    m = Masker(["Björn Hansen"])
    assert m.mask("Björn Hansen").text == m.mask("Björn Hansen").text == "[PERSON_1]"


def test_a_company_after_a_label_is_not_a_person():
    assert "Käfer" in Masker().mask("Besteller: Käfer & Sohn Maschinenbau KG").text


def test_the_model_never_gets_the_sender_or_a_contact(desk, gateway, send):
    send(sender="einkauf@windhof-metallbau.example", po="WH-77")
    assert "windhof-metallbau.example" not in str(gateway.seen)
