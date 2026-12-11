"""CSV export of cart lines. Columns: sku,qty,unit_cents,line_cents (docs/config.md)."""

import csv
import io

COLUMNS = ["sku", "qty", "unit_cents", "line_cents"]


def export_lines(lines) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(COLUMNS)
    for line in lines:
        w.writerow([line.sku, line.qty, line.unit_cents, line.line_cents])
    return buf.getvalue()
