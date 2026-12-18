import pytest

from html_mcp_web.document.model import ListItem, Paragraph, Run
from html_mcp_web.document.writing import bullet_label, check_hex, clean, level_source, list_definitions, ListDefinition


def item(list_id, level, ordered, fmt, start=1, instance=0):
    return ListItem(Paragraph([Run("x")]), list_id=list_id, level=level, ordered=ordered, format=fmt, start=start,
                    instance=instance)


def test_a_list_and_its_nested_lists_take_definitions_in_order():
    blocks = [item(7, 0, True, "decimal", start=3), item(7, 1, True, "hangul"), item(7, 1, True, "hangul"),
              Paragraph([Run("cut")]), item(7, 0, True, "decimal"), item(7, 1, True, "hangul")]
    definitions, assigned, lists = list_definitions(blocks)
    assert len(definitions) == 3
    assert assigned == {0: 0, 1: 1, 2: 1, 4: 0, 5: 2}
    assert definitions[0].starts == {0: 3, 1: 1}
    assert definitions[1].starts == {1: 1}
    assert lists == 1


def test_each_list_instance_nested_in_a_list_takes_its_own_definition():
    """Two sub-lists one after the other in an item are two lists: the second starts again."""
    blocks = [item(1, 0, True, "decimal"), item(1, 1, True, "hangul", instance=1),
              item(1, 1, True, "hangul", instance=1), item(1, 1, True, "hangul", instance=2),
              item(1, 1, True, "hangul", start=3, instance=2), item(1, 0, True, "decimal")]
    definitions, assigned, _ = list_definitions(blocks)
    assert [assigned[i] for i in range(6)] == [0, 1, 1, 2, 2, 0]
    assert [definition.starts.get(1) for definition in definitions] == [1, 1, 1]
    # The same instance, left unnamed, stays one definition.
    _, assigned, _ = list_definitions([item(1, 0, True, "decimal"), item(1, 1, True, "hangul"),
                                       item(1, 1, True, "hangul")])
    assert assigned == {0: 0, 1: 1, 2: 1}


def test_an_item_of_another_kind_takes_its_own_definition():
    blocks = [item(1, 0, False, "disc"), item(1, 0, False, "none"), item(1, 0, False, "disc")]
    _, assigned, _ = list_definitions(blocks)
    assert [assigned[i] for i in range(3)] == [0, 1, 0]


def test_level_source_takes_the_nearest_level_above():
    zero, two = item(1, 0, True, "decimal"), item(1, 2, True, "lower-alpha")
    definition = ListDefinition({0: zero, 2: two}, {})
    assert level_source(definition, 1) is zero
    assert all(level_source(definition, level) is two for level in range(2, 10))


def test_bullet_labels():
    assert [bullet_label(f) for f in ("disc", "circle", "square", '"→ "', "georgian")] == ["•", "◦", "▪", "→", "•"]


def test_clean_and_check_hex():
    assert clean("a\x01b\ud800c") == "abc"
    assert check_hex("c00000", "a run's") == "C00000"
    with pytest.raises(ValueError, match="is not six hex digits"):
        check_hex("red", "a run's")
