"""Settings from environment variables (docs/config.md)."""

from dataclasses import dataclass

TRUE_VALUES = {"1", "true", "yes", "on"}


def parse_bool(value: str) -> bool:
    return value.strip().lower() in TRUE_VALUES


@dataclass(frozen=True)
class Settings:
    tax_bp: int = 1000
    free_shipping: bool = True
    currency: str = "USD"


def load(env: dict[str, str]) -> Settings:
    return Settings(
        tax_bp=int(env.get("SHOP_TAX_BP", "1000")),
        free_shipping=parse_bool(env.get("SHOP_FREE_SHIPPING", "true")),
        currency=env.get("SHOP_CURRENCY", "USD"),
    )
