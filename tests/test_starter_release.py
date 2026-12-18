"""Test the exact archive, not imports from the checkout under test."""
import zipfile

import pytest

from scripts import package_starter, verify_starter


def test_isolated_extract_runs_documented_offline_path(tmp_path):
    archive = tmp_path / "local starter.zip"
    package_starter.package(archive)
    assert len(verify_starter.verify(archive)) == 64


@pytest.mark.parametrize("drift", ["drop", "extra", "bad-template"])
def test_exporter_inventory_is_not_its_own_oracle(monkeypatch, tmp_path, drift):
    # Simulate a mistaken edit to the exporter's list. The gate must still fail.
    if drift == "bad-template":
        monkeypatch.setattr(package_starter, "TEMPLATE_NAMES", package_starter.TEMPLATE_NAMES[:-1])
    else:
        names = package_starter.FILES
        changed = names[1:] if drift == "drop" else (*names, "extra.txt")
        monkeypatch.setattr(package_starter, "FILES", changed)
        original = package_starter._read
        monkeypatch.setattr(package_starter, "_read",
                            lambda root, path: "unexpected" if path == "extra.txt" else original(root, path))
    archive = tmp_path / "bad.zip"
    package_starter.package(archive)
    with zipfile.ZipFile(archive) as bundle, pytest.raises(ValueError):
        verify_starter.inventory(bundle)
