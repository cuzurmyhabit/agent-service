"""Alert decision (docs/alerts.md): both the error rate and the sample count must reach their minimum."""


def error_rate(errors: int, samples: int) -> float:
    return errors / samples if samples else 0.0


def should_alert(errors: int, samples: int, threshold: float, min_samples: int) -> bool:
    return samples >= min_samples and error_rate(errors, samples) >= threshold
