import pytest

from product.limits import MAX_CREATOR_STORAGE_BYTES, MAX_GLOBAL_STORAGE_BYTES, validate_upload


def test_total_storage_limit_rejects_overage():
    with pytest.raises(ValueError, match="storage limit"):
        validate_upload(1, MAX_CREATOR_STORAGE_BYTES)


def test_global_storage_limit_rejects_overage():
    with pytest.raises(ValueError, match="shared"):
        validate_upload(1, 0, MAX_GLOBAL_STORAGE_BYTES)
