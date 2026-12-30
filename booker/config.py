import os
from dataclasses import dataclass, field

import yaml

from .auth import Credentials

MEDITERANA_ID = "0273e18b-52bf-404e-afa6-8bfb2eeccbad"
MEDITERANA_NAME = "mediterana"


class ConfigError(ValueError):
    pass


@dataclass
class Account:
    name: str
    timezone: str = "UTC"
    credentials: Credentials | None = None
    available: bool = True
    skip_reason: str | None = None


@dataclass
class Facility:
    id: str
    name: str = ""


@dataclass
class Config:
    facility: Facility = field(default_factory=lambda: Facility(id=MEDITERANA_ID, name=MEDITERANA_NAME))
    accounts: list[Account] = field(default_factory=list)


def load_config(path: str) -> Config:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = yaml.safe_load(fh)
    except FileNotFoundError as exc:
        raise ConfigError(f"{path}: file not found") from exc
    except OSError as exc:
        raise ConfigError(f"{path}: cannot read: {exc}") from exc
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path}: invalid YAML: {exc}") from exc
    return parse_config(raw, source=path)


def parse_config(raw, source: str = "<config>") -> Config:
    if not isinstance(raw, dict):
        raise ConfigError(f"{source}: must be a YAML mapping")

    accounts_raw = raw.get("accounts", [])
    if not isinstance(accounts_raw, list):
        raise ConfigError(f"{source}: 'accounts' must be a list")

    accounts = []
    for i, acc_raw in enumerate(accounts_raw):
        path = f"{source}: accounts[{i}]"
        if not isinstance(acc_raw, dict):
            raise ConfigError(f"{path}: must be a mapping")

        name = acc_raw.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ConfigError(f"{path}.name: is required and must not be empty")
        name = name.strip()

        timezone = acc_raw.get("timezone", "UTC")
        if not isinstance(timezone, str) or not timezone.strip():
            raise ConfigError(f"{path}.timezone: must be a non-empty string")

        # Bookings are managed as UI reservations (reservations.json).
        # A legacy "targets" key in this file is ignored (hard migration).

        env_prefix = f"MEDI_CREDS_{name.upper()}"
        cred_name = os.environ.get(f"{env_prefix}_NAME")
        cred_pw = os.environ.get(f"{env_prefix}_PW")

        username = acc_raw.get("username")
        password = acc_raw.get("password")
        inline: bool = isinstance(username, str) and bool(username) and isinstance(password, str) and bool(password)
        if inline:
            credentials = Credentials(username=username, password=password)
        elif cred_name and cred_pw:
            credentials = Credentials(username=cred_name, password=cred_pw)
        else:
            credentials = None
        available = credentials is not None

        accounts.append(
            Account(
                name=name,
                timezone=timezone.strip(),
                credentials=credentials,
                available=available,
                skip_reason=None if available else "missing credentials",
            )
        )

    if not accounts:
        raise ConfigError(f"{source}: no accounts configured")

    return Config(accounts=accounts)