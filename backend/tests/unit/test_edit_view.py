"""What the model sees of a file when it proposes an edit."""

from agent_service.agent.patching import EditFile, _imports, edit_messages, file_view, inner_first

LONG = "\n".join(["import os", "", *(f"x{i} = {i}" for i in range(3, 301))]) + "\n"


def test_a_short_file_is_shown_whole():
    assert file_view("a = 1\nb = 2\n", [(2, 2)], 120) == ("a = 1\nb = 2", {1, 2})


def test_a_long_file_shows_imports_and_the_lines_around_the_evidence():
    """The first 120 lines used to be shown whatever the evidence said, so a bug further down could not be fixed."""
    view, shown = file_view(LONG, [(250, 252)], 40)
    assert {1, 250, 251, 252} <= shown and len(shown) == 40
    assert "import os" in view and "x251 = 251" in view and "줄 생략)" in view and "x100 = 100" not in view


def test_evidence_longer_than_the_limit_is_cut_not_dropped():
    view, shown = file_view(LONG, [(100, 290)], 30)
    assert len(shown) == 30 and 100 in shown and "x100 = 100" in view


def _file(path, text, tested):
    return EditFile({"path": path, "line_count": len(text.splitlines())}, text, [(1, 1)], tested)


def test_the_function_that_fails_its_own_test_comes_before_its_caller():
    cart = _file("shop/cart.py", "from shop.discounts import apply_percent\n", True)
    discounts = _file("shop/discounts.py", "def apply_percent(a, b):\n    return a\n", True)
    assert _imports(cart.text, "shop/discounts.py") and not _imports(discounts.text, "shop/cart.py")
    assert _imports("from shop import discounts\n", "src/shop/discounts.py") and not _imports("import os\n", "shop/discounts.py")
    assert inner_first([cart, discounts]) and not inner_first([discounts, cart])
    assert not inner_first([cart, _file("shop/discounts.py", discounts.text, False)])   # no failing test of its own: no claim
    body = edit_messages("log", {"summary": "s"}, "h", [("S1", discounts, "d"), ("S2", cart, "c")], [])[1]["content"]
    assert "S1부터 확인" in body
