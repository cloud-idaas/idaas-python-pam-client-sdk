from importlib.metadata import PackageNotFoundError, version

import pytest

from cloud_idaas import pam_client


def test_version_matches_installed_distribution():
    try:
        installed_version = version("cloud-idaas-pam-client")
    except PackageNotFoundError:
        pytest.skip("PAM Client distribution metadata is unavailable")

    assert pam_client.__version__ == installed_version
