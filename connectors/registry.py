from __future__ import annotations

import importlib
import inspect
import pkgutil
from typing import Any

from .base import ReceiptConnector

_SKIP_MODULES = {"base", "registry", "__init__"}


def discover_connector_classes() -> dict[str, type[ReceiptConnector]]:
    """Auto-discover every `ReceiptConnector` subclass placed inside `connectors/`."""
    package_name = __package__ or "connectors"
    pkg = importlib.import_module(package_name)
    found: dict[str, type[ReceiptConnector]] = {}

    for module_info in pkgutil.iter_modules(pkg.__path__):
        mod_name = module_info.name
        if mod_name in _SKIP_MODULES or mod_name.startswith("_"):
            continue
        module = importlib.import_module(f"{package_name}.{mod_name}")
        for _, obj in inspect.getmembers(module, inspect.isclass):
            if (
                issubclass(obj, ReceiptConnector)
                and obj is not ReceiptConnector
                and obj.__module__ == module.__name__
                and getattr(obj, "provider_id", "")
            ):
                found[obj.provider_id] = obj
    return found


class ConnectorRegistry:
    """Holds instantiated provider connectors and supports reference auto-detection."""

    def __init__(self, connectors: list[ReceiptConnector] | None = None):
        self._connectors: dict[str, ReceiptConnector] = {}
        if connectors:
            for conn in connectors:
                self.register(conn)

    def register(self, connector: ReceiptConnector) -> None:
        self._connectors[connector.provider_id] = connector

    def get(self, provider_id: str) -> ReceiptConnector | None:
        return self._connectors.get(provider_id)

    def all(self) -> list[ReceiptConnector]:
        # Deterministic ordering: verified/most common Ethiopian providers first.
        priority = {
            "telebirr": 0,
            "cbe": 1,
            "awash": 2,
            "boa": 3,
            "dashen": 4,
            "mpesa": 5,
            "amhara": 6,
            "bunna": 7,
            "zemen": 8,
            "wegagen": 9,
            "abay": 10,
            "siinqee": 11,
            "zamzam": 12,
            "cbebirr": 13,
            "nib": 14,
            "ahadu": 15,
            "coopay": 16,
            "kaafi": 17,
            "ebirr": 18,
        }
        return sorted(
            self._connectors.values(),
            key=lambda c: (priority.get(c.provider_id, 100), c.provider_id),
        )

    def ids(self) -> list[str]:
        return [c.provider_id for c in self.all()]

    def auto_detect(self, text: str) -> tuple[ReceiptConnector, str, dict[str, str]] | None:
        """Attempt to identify the provider and extract (reference, extra) from raw text."""
        raw = text.strip()
        if not raw:
            return None
        # Check URL-bearing matches first (ONLY connectors whose URL regex actually matches).
        has_url = "http://" in raw.lower() or "https://" in raw.lower() or ".et/" in raw.lower()
        ordered = self.all()
        if has_url:
            for conn in ordered:
                if conn.has_receipt_url(raw):
                    extracted = conn.extract_reference(raw)
                    if extracted is not None:
                        ref, extra = extracted
                        return conn, ref, extra

        # Prefer connectors with distinctive prefixes (e.g. CBE's "FT") before generic codes.
        for conn in sorted(ordered, key=lambda c: (0 if c.provider_id == "cbe" else 1, c.provider_id)):
            if conn.matches_input(raw):
                extracted = conn.extract_reference(raw)
                if extracted is not None:
                    ref, extra = extracted
                    return conn, ref, extra
        return None


def build_default_registry(**connector_kwargs: Any) -> ConnectorRegistry:
    """Instantiate all auto-discovered connectors with shared HTTP/config options."""
    classes = discover_connector_classes()
    instances: list[ReceiptConnector] = []
    base_params = set(inspect.signature(ReceiptConnector.__init__).parameters.keys()) - {"self"}
    for _, cls in classes.items():
        # Pass only kwargs supported by the connector (or ReceiptConnector.__init__ when **kwargs is used).
        params = inspect.signature(cls.__init__).parameters
        allowed = (set(params.keys()) - {"self"}) | base_params
        if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
            filtered = {k: v for k, v in connector_kwargs.items() if k in allowed}
            instances.append(cls(**filtered))
        else:
            filtered = {k: v for k, v in connector_kwargs.items() if k in params}
            instances.append(cls(**filtered))
    return ConnectorRegistry(instances)
