import pytest

from demo import mock_catalog
from tools.product_search import CatalogProductSearch


@pytest.fixture
def scripted_catalog():
    """Keep exact rejection and appeal scenarios independent of catalog growth."""
    catalog = mock_catalog()
    ids = (
        "mock-logo", "mock-knit", "mock-linen", "mock-jacket",
        "mock-shell", "mock-trouser", "mock-denim", "mock-dress",
    )
    return CatalogProductSearch(catalog.products[product_id] for product_id in ids)
