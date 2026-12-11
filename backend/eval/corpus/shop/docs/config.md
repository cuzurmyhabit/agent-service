# Configuration

Settings come from environment variables. Boolean values accept `1`, `true`, `yes`, `on`
in any letter case (for example `True` or `YES`); anything else is false.

| key | default | meaning |
|---|---|---|
| SHOP_TAX_BP | 1000 | tax rate in basis points |
| SHOP_FREE_SHIPPING | true | enable the free shipping threshold |
| SHOP_CURRENCY | USD | display currency code |

CSV export columns are always `sku,qty,unit_cents,line_cents` in that order.
