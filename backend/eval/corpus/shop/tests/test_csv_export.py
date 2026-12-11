from shop.cart import Line
from shop.csv_export import export_lines


def test_export_header_and_rows():
    out = export_lines([Line("A,1", 2, 150)])
    assert out.splitlines()[0] == "sku,qty,unit_cents,line_cents"
    assert out.splitlines()[1] == '"A,1",2,150,300'
