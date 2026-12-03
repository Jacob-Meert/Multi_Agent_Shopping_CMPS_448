from fashion.providers.keywords import VOCABULARY, load


def test_the_vocabulary_file_loads_with_store_values():
    assert {"Black", "Navy", "Gray"} <= set(VOCABULARY.colors) and "Navy Blue" not in VOCABULARY.colors
    assert VOCABULARY.genders == ("Male", "Female", "Unisex")
    assert VOCABULARY.category_id("Jeans") == "aa-1-12-4" and VOCABULARY.category_id("cape") is None


def test_picks_outside_the_vocabulary_are_dropped():
    assert VOCABULARY.colors_from(["black", "Navy Blue", "navy", "Black"]) == ("Black", "Navy")
    assert VOCABULARY.genders_from(["Men", "male", "unisex"]) == ("Male", "Unisex")


def test_a_store_category_must_sit_inside_the_cart_category():
    assert VOCABULARY.narrows("t-shirt", "shirt") and VOCABULARY.narrows("jeans", "pants")
    assert not VOCABULARY.narrows("jeans", "shirt") and not VOCABULARY.narrows("cape", "shirt")
    assert VOCABULARY.narrows("t-shirt", "kimono")  # an unlisted cart category has no filter to narrow


def test_lines_outside_a_section_are_refused(tmp_path):
    path = tmp_path / "words.txt"
    path.write_text("top = aa-1-13\n")
    try:
        load(path)
    except ValueError as exc:
        assert "outside a section" in str(exc)
    else:
        raise AssertionError("expected a ValueError")
