"""Mohawk Fabric thin SDK (contract v1.0.0 + Gateway stable subset).

Standard library only. See docs/SDK.md for the operator-facing guide.
"""

from .jsonutil import canonical_json
from .client import (
    ChatCompletion,
    ChatMessage,
    Client,
    Choice,
    StreamChunk,
    Usage,
    validate_messages,
)
from .contract import (
    CONTRACT_VERSION,
    Capabilities,
    DatapathCapability,
    FederatedAdapter,
    FederatedRound,
    InferenceJob,
    Message,
    NodeManifest,
    PlacementPlan,
    Participant,
    adapter_digest,
    parse_contract,
    parse_contract_file,
)
from .errors import ApiError, ContractError, MohawkError, TransportError

__version__ = "1.0.0"
__all__ = [
    "CONTRACT_VERSION",
    "ApiError",
    "Capabilities",
    "ChatCompletion",
    "ChatMessage",
    "Client",
    "canonical_json",
    "ContractError",
    "DatapathCapability",
    "FederatedAdapter",
    "FederatedRound",
    "InferenceJob",
    "Message",
    "MohawkError",
    "NodeManifest",
    "PlacementPlan",
    "Participant",
    "StreamChunk",
    "TransportError",
    "Usage",
    "adapter_digest",
    "parse_contract",
    "parse_contract_file",
    "validate_messages",
    "__version__",
]
