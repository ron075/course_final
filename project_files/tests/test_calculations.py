import pytest

from lab_manager.calculations import scale_batch_amount, scale_quantity


def test_volume_scale_uses_ratio():
    result = scale_quantity(10, "mL", "mL", 100, 250)
    assert result.amount == 25
    assert result.unit == "mL"


def test_volume_units_convert():
    result = scale_quantity(1, "L", "L", 1, 2)
    assert result.amount == 2


def test_incompatible_units_raise():
    with pytest.raises(ValueError):
        scale_quantity(10, "g", "mL", 100, 250)


def test_nested_mixture_scaling_uses_compatible_batch_units():
    assert scale_batch_amount(250, "mL", 0.5, "L") == 0.5


def test_nested_mixture_scaling_rejects_incompatible_units():
    with pytest.raises(ValueError, match="Cannot scale"):
        scale_batch_amount(250, "mL", 2, "g")


def test_nano_units_scale_with_base_volume_and_mass_units():
    assert scale_batch_amount(1_000_000, "nL", 1, "mL") == 1
    assert scale_batch_amount(1_000_000_000, "ng", 1, "g") == 1
