import warden


def test_package_imports() -> None:
    assert warden.__version__ == "0.1.0"
