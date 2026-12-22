"""Private key parsing, ported from the C300X integration's SSH login helper."""

import asyncssh

INVALID_SSH_KEY = "invalid_ssh_key"


def normalized_private_key(text: str) -> str:
    """A pasted key with Unix line ends and one final newline."""

    key = text.strip().replace("\r\n", "\n").replace("\r", "\n")
    return f"{key}\n" if key else ""


def import_private_key(private_key: str, passphrase: str) -> asyncssh.SSHKey:
    """Parse a supplied key, omitting key data from errors."""
    try:
        return asyncssh.import_private_key(
            normalized_private_key(private_key), passphrase or None
        )
    except (ValueError, asyncssh.KeyImportError, asyncssh.KeyEncryptionError):
        raise ValueError(INVALID_SSH_KEY) from None
