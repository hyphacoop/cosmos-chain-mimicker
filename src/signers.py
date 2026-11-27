"""
Loads signer wallets from mnemonic files.
"""

from dataclasses import dataclass
from cosmpy.aerial.wallet import LocalWallet


@dataclass(frozen=True)
class Signer:
    """
    A configured signing account.
    """
    address: str
    wallet: LocalWallet

    def __str__(self):
        return self.address


def load_signer(mnemonic_file: str, prefix: str) -> Signer:
    """
    Derives a signer from a file containing a BIP39 mnemonic (coin type 118).
    """
    with open(mnemonic_file, 'r', encoding='utf-8') as infile:
        mnemonic = ' '.join(infile.read().split())
    if not mnemonic:
        raise ValueError(f'Mnemonic file {mnemonic_file} is empty')
    wallet = LocalWallet.from_mnemonic(mnemonic, prefix=prefix)
    return Signer(address=str(wallet.address()), wallet=wallet)


def load_signers(mnemonic_files: list, prefix: str) -> list:
    """
    Derives a signer for each mnemonic file, rejecting duplicates.
    """
    signers = [load_signer(path, prefix) for path in mnemonic_files]
    addresses = [signer.address for signer in signers]
    if len(set(addresses)) != len(addresses):
        raise ValueError('Duplicate signer mnemonics configured')
    return signers
