# Alerts

경보는 오류율이 임계값 **이상**이고, 표본 수가 최소 표본 수 **이상일 때만** 낸다.
표본이 적으면 오류율이 높아도 경보하지 않는다 (both conditions must hold).

Latency percentiles use the nearest-rank method: p-th percentile = the value at rank
ceil(p/100 * n) in the sorted list (1-based).

Events are grouped into fixed windows aligned to the epoch: a window of `size` seconds that
contains `ts` starts at `ts - ts % size`.
