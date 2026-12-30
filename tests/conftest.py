"""Shared fixtures for the Caruna+ tests."""

import pytest


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Enable the custom_components directory for every test."""
    yield
