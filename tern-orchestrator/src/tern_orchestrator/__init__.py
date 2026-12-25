"""Delegate work between official agent CLIs, each in its own visible Tern tab."""


class DelegateError(Exception):
    """A failure the calling agent can read and act on."""
