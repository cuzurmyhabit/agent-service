# Runtime behaviour

- TTL cache: an entry set at `t` with ttl `x` is valid while `now < t + x`; at exactly `t + x`
  it has expired.
- Retry backoff: delay i is `base * factor**i`, but never more than `cap` seconds.
- Rate limit: token bucket. Tokens refill continuously at `rate` per second and never exceed
  `capacity`. 버킷은 용량을 넘게 채워지지 않는다.
