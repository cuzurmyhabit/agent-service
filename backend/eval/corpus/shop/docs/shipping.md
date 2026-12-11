# Shipping

배송비는 무게 구간으로 정한다.

| weight | fee |
|---|---|
| up to 500 g | 300 cents |
| up to 2000 g | 700 cents |
| heavier | 700 cents + 200 cents per started kg above 2 kg |

Orders whose discounted subtotal is **at least** 5000 cents ship for free (the threshold itself qualifies).

배송 예정일은 영업일 기준이다. 토요일과 일요일은 영업일이 아니다. `business_days_after(start, n)`은
start 다음 날부터 영업일 n개를 센다.
