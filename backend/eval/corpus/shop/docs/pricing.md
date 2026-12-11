# Pricing rules

All amounts are integer cents. Never use floats for stored money.

- `to_cents("19.99")` parses a decimal string and rounds half up to the nearest cent.
- Percent discounts reduce the price: a 15% discount on 2000 cents leaves 1700 cents.
- Bulk discount: 10 or more units of one SKU get 5% off that line.
- Tax is given in basis points (1 bp = 0.01%). 1000 bp is 10%. Tax is computed on the
  discounted subtotal and truncated to whole cents.
- 할인은 세금보다 먼저 적용한다. 합계 = 할인 후 소계 + 세금.
