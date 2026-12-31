from .base import ExtraFieldSpec, ReceiptConnector, VerificationResult, VerificationStatus
from .registry import ConnectorRegistry, build_default_registry, discover_connector_classes

__all__ = [
    "ConnectorRegistry",
    "ExtraFieldSpec",
    "ReceiptConnector",
    "VerificationResult",
    "VerificationStatus",
    "build_default_registry",
    "discover_connector_classes",
]
