"""Exceptions raised by the Electrica client."""

from __future__ import annotations


class ElectricaError(Exception):
    """Base Electrica exception."""


class ElectricaAuthError(ElectricaError):
    """Credentials rejected, or the session could not be renewed."""


class ElectricaConnectionError(ElectricaError):
    """The API could not be reached or did not give a usable answer."""
