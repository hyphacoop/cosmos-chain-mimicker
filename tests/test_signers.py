"""
Tests for signer loading.
"""

import pytest
from src.signers import load_signer, load_signers

# Standard BIP39 test vector; never fund this address.
TEST_MNEMONIC = ' '.join(['abandon'] * 11 + ['about'])
TEST_ADDRESS = 'cosmos19rl4cm2hmr8afy4kldpxz3fka4jguq0auqdal4'


def test_load_signer_derives_address(tmp_path):
    """The address is derived with the Cosmos HD path and configured prefix."""
    path = tmp_path / 'signer.mnemonic'
    path.write_text(f'  {TEST_MNEMONIC}\n', encoding='utf-8')
    assert load_signer(str(path), 'cosmos').address == TEST_ADDRESS


def test_load_signers_rejects_duplicates(tmp_path):
    """The same mnemonic configured twice is an error."""
    path = tmp_path / 'signer.mnemonic'
    path.write_text(TEST_MNEMONIC, encoding='utf-8')
    with pytest.raises(ValueError):
        load_signers([str(path), str(path)], 'cosmos')
