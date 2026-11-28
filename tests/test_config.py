"""Environment and key-file loading."""

import os
import stat

import pytest

from id42_work_odoo.config import OdooConfig
from id42_work_odoo.errors import OdooConfigError


def _env(**overrides: str) -> dict[str, str]:
    base = {
        "ODOO_URL": "https://odoo.example.com",
        "ODOO_DB": "acme",
        "ODOO_USER": "id42@example.com",
        "ODOO_API_KEY": "super-secret",
    }
    base.update(overrides)
    return base


def test_from_env_strips_the_url_and_hides_the_key() -> None:
    config = OdooConfig.from_env(_env(ODOO_URL="https://odoo.example.com/odoo/"))
    assert config.url == "https://odoo.example.com/odoo"
    assert config.protocol == "jsonrpc"
    assert config.database == "acme"
    assert "super-secret" not in repr(config)


def test_key_file_is_used_when_the_variable_is_absent(tmp_path) -> None:
    path = tmp_path / "odoo.key"
    path.write_text("file-secret\n", encoding="utf-8")
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    env = _env()
    del env["ODOO_API_KEY"]
    env["ODOO_API_KEY_FILE"] = str(path)
    assert OdooConfig.from_env(env).api_key == "file-secret"


def test_inline_key_wins_over_the_file(tmp_path) -> None:
    path = tmp_path / "odoo.key"
    path.write_text("file-secret\n", encoding="utf-8")
    os.chmod(path, 0o600)
    env = _env(ODOO_API_KEY_FILE=str(path))
    assert OdooConfig.from_env(env).api_key == "super-secret"


@pytest.mark.parametrize(
    "updates",
    [
        {"ODOO_URL": ""},
        {"ODOO_DB": ""},
        {"ODOO_USER": ""},
        {"ODOO_URL": "ftp://odoo.example.com"},
        {"ODOO_URL": "https://user:pw@odoo.example.com"},
        {"ODOO_URL": "https://odoo.example.com/db?x=1"},
        {"ODOO_PROTOCOL": "graphql"},
        {"ODOO_TIMEOUT": "0"},
        {"ODOO_TIMEOUT": "nope"},
    ],
)
def test_bad_environment_is_rejected(updates: dict[str, str]) -> None:
    env = _env()
    env.update(updates)
    with pytest.raises(OdooConfigError):
        OdooConfig.from_env(env)


def test_missing_key_is_rejected() -> None:
    env = _env()
    del env["ODOO_API_KEY"]
    with pytest.raises(OdooConfigError, match="ODOO_API_KEY"):
        OdooConfig.from_env(env)


def test_world_readable_key_file_is_rejected(tmp_path) -> None:
    path = tmp_path / "odoo.key"
    path.write_text("file-secret\n", encoding="utf-8")
    os.chmod(path, 0o644)
    env = _env()
    del env["ODOO_API_KEY"]
    env["ODOO_API_KEY_FILE"] = str(path)
    with pytest.raises(OdooConfigError, match="0600"):
        OdooConfig.from_env(env)


def test_multiline_key_is_rejected() -> None:
    with pytest.raises(OdooConfigError, match="multiple lines"):
        OdooConfig.from_env(_env(ODOO_API_KEY="one\ntwo"))


def test_overlong_values_fragments_and_unreadable_key_files_are_rejected(tmp_path) -> None:
    with pytest.raises(OdooConfigError, match="too long"):
        OdooConfig.from_env(_env(ODOO_DB="x" * 2049))
    with pytest.raises(OdooConfigError, match="too long"):
        OdooConfig.from_env(_env(ODOO_API_KEY="k" * 4097))
    with pytest.raises(OdooConfigError, match="fragment"):
        OdooConfig.from_env(_env(ODOO_URL="https://odoo.example.com/#x"))
    with pytest.raises(OdooConfigError, match="300"):
        OdooConfig.from_env(_env(ODOO_TIMEOUT="301"))
    blank = _env(ODOO_TIMEOUT="  ")
    assert OdooConfig.from_env(blank).timeout_s == 30
    directory = _env()
    del directory["ODOO_API_KEY"]
    directory["ODOO_API_KEY_FILE"] = str(tmp_path)
    with pytest.raises(OdooConfigError, match="regular file"):
        OdooConfig.from_env(directory)
    missing = _env()
    del missing["ODOO_API_KEY"]
    missing["ODOO_API_KEY_FILE"] = str(tmp_path / "absent.key")
    with pytest.raises(OdooConfigError, match="cannot read"):
        OdooConfig.from_env(missing)


def test_a_key_file_that_cannot_be_read_is_rejected(tmp_path, monkeypatch) -> None:
    path = tmp_path / "odoo.key"
    path.write_text("one\ntwo", encoding="utf-8")
    os.chmod(path, 0o600)
    env = _env()
    del env["ODOO_API_KEY"]
    env["ODOO_API_KEY_FILE"] = str(path)
    with pytest.raises(OdooConfigError, match="multiple lines"):
        OdooConfig.from_env(env)

    def boom(*args: object, **kwargs: object) -> object:
        del args, kwargs
        raise OSError(13, "denied")

    monkeypatch.setattr("builtins.open", boom)
    with pytest.raises(OdooConfigError, match="cannot read"):
        OdooConfig.from_env(env)


def test_xmlrpc_and_timeout_are_accepted() -> None:
    config = OdooConfig.from_env(_env(ODOO_PROTOCOL="xmlrpc", ODOO_TIMEOUT="12"))
    assert config.protocol == "xmlrpc"
    assert config.timeout_s == 12
