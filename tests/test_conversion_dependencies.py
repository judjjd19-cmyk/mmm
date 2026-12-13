from minecraft_mod_ai.conversion_dependencies import material_frontier, repair_material_frontier


def row(inputs, result, details=""):
    return ("runtime_action", "crafting_recipe", inputs, result, details)


def test_bootstrap_cycles_are_repaired_before_result_identity_is_published():
    rows = [row(["finished"], "finished", "guard"), row(["ore"], "bar"),
            row(["tool"], "part"), row(["part"], "tool"), row(["bar"], "finish2")]
    available, blocked = material_frontier(rows, {"raw", "ore"})
    assert blocked == [0, 2, 3]
    assert "finished" not in available
    calls = []
    def select(index, source, choices):
        calls.append((index, choices))
        assert source[3] not in choices
        return ["raw", "raw"] if index == 0 else ["bar"]
    result, receipts = repair_material_frontier(rows, {"raw", "ore"}, select)
    assert [entry[0] for entry in calls] == [0, 2]
    assert result[0] == row(["raw", "raw"], "finished", "guard")
    assert result[1] == rows[1] and result[3] == rows[3]
    assert material_frontier(result, {"raw", "ore"})[1] == []
    assert len(receipts) == 2


def test_productive_alternative_does_not_destroy_a_later_self_dependent_conversion():
    rows = [row(["source"], "device"), row(["device"], "device", "in-place action")]
    result, repairs = repair_material_frontier(rows, {"source"}, lambda *_: None)
    assert result == rows and repairs == []
