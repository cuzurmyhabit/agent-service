# Log line format

```
2026-03-01T10:00:00Z level=info latency_ms=12 path=/search?q=a=b
```

- The first token is an ISO-8601 UTC timestamp.
- Every other token is `key=value`. Only the **first** `=` separates key and value; values may
  contain `=` (query strings).
- `latency_ms` is an integer number of milliseconds.

이벤트 검증: `ts`(int), `level`(str), `latency_ms`(int)가 필수다. 불리언은 정수로 인정하지 않는다.

Durations are shown as `1m 05s` (seconds always two digits) or `850ms` below one second.
Byte sizes use binary units: 1 KiB = 1024 bytes.
