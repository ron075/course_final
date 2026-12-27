from dataclasses import dataclass
import math


VOLUME_UNITS = {"mL", "ml", "L", "l", "uL", "µL", "μL", "nL"}
MASS_UNITS = {"mg", "g", "kg", "ug", "µg", "μg", "ng"}
UNIT_TO_BASE = {
    "L": ("volume", 1000.0), "l": ("volume", 1000.0),
    "mL": ("volume", 1.0), "ml": ("volume", 1.0),
    "uL": ("volume", 0.001), "µL": ("volume", 0.001), "μL": ("volume", 0.001),
    "nL": ("volume", 0.000001),
    "kg": ("mass", 1000.0), "g": ("mass", 1.0), "mg": ("mass", 0.001),
    "ug": ("mass", 0.000001), "µg": ("mass", 0.000001), "μg": ("mass", 0.000001),
    "ng": ("mass", 0.000000001),
    "unit": ("count", 1.0), "units": ("count", 1.0),
}


@dataclass(frozen=True)
class Quantity:
    amount: float
    unit: str


def convert_volume(amount: float, unit: str) -> tuple[float, str] | None:
    normalized = unit.strip()
    if normalized in {"L", "l"}:
        return amount * 1000.0, "mL"
    if normalized in {"uL", "µL", "μL"}:
        return amount / 1000.0, "mL"
    if normalized == "nL":
        return amount / 1_000_000.0, "mL"
    if normalized in {"mL", "ml"}:
        return amount, "mL"
    return None


def convert_mass(amount: float, unit: str) -> tuple[float, str] | None:
    normalized = unit.strip()
    if normalized == "kg":
        return amount * 1000.0, "g"
    if normalized in {"mg"}:
        return amount / 1000.0, "g"
    if normalized in {"ug", "µg", "μg"}:
        return amount / 1_000_000.0, "g"
    if normalized == "ng":
        return amount / 1_000_000_000.0, "g"
    if normalized == "g":
        return amount, "g"
    return None


def scale_quantity(amount: float, source_unit: str, target_unit: str,
                   source_amount: float, target_amount: float) -> Quantity:
    amount = float(amount)
    source_amount = float(source_amount)
    target_amount = float(target_amount)
    if not all(math.isfinite(value) for value in (amount, source_amount, target_amount)):
        raise ValueError("Preparation amounts must be finite numbers.")
    if source_amount <= 0:
        raise ValueError("Source preparation amount must be greater than zero.")
    if target_amount < 0:
        raise ValueError("Target preparation amount cannot be negative.")
    ratio = target_amount / source_amount

    source_unit = source_unit.strip()
    target_unit = target_unit.strip()
    if source_unit == target_unit:
        return Quantity(amount * ratio, target_unit)

    source_volume = convert_volume(amount, source_unit)
    target_volume = convert_volume(target_amount, target_unit)
    if source_volume and target_volume:
        # Linear scaling is explicit: the source recipe amount and target amount
        # must use compatible volume units.
        return Quantity(source_volume[0] * ratio, target_unit)

    source_mass = convert_mass(amount, source_unit)
    target_mass = convert_mass(target_amount, target_unit)
    if source_mass and target_mass:
        return Quantity(source_mass[0] * ratio, target_unit)

    raise ValueError(
        f"Cannot scale {source_unit} using target unit {target_unit}; "
        "the units are incompatible."
    )


def scale_batch_amount(amount: float, amount_unit: str, batch_amount: float, batch_unit: str) -> float:
    """Return a dimensionless scale factor for a required amount of a mixture batch."""
    amount = float(amount)
    batch_amount = float(batch_amount)
    amount_unit = amount_unit.strip()
    batch_unit = batch_unit.strip()
    if not math.isfinite(amount) or not math.isfinite(batch_amount):
        raise ValueError("Mixture amounts must be finite numbers.")
    if batch_amount <= 0:
        raise ValueError("Mixture batch amount must be greater than zero.")
    if amount_unit not in UNIT_TO_BASE or batch_unit not in UNIT_TO_BASE:
        raise ValueError("A known unit is required to scale nested mixture components.")
    amount_dimension, amount_factor = UNIT_TO_BASE[amount_unit]
    batch_dimension, batch_factor = UNIT_TO_BASE[batch_unit]
    if amount_dimension != batch_dimension:
        raise ValueError(
            f"Cannot scale a {batch_unit} mixture batch from a component measured in {amount_unit}."
        )
    return (amount * amount_factor) / (batch_amount * batch_factor)
