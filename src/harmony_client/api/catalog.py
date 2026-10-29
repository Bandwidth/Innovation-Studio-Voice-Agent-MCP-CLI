"""Load the reviewed private bindings without discovering or exposing new tools."""

import re
from collections.abc import Mapping
from copy import deepcopy
from types import MappingProxyType

from harmony_client.contracts import load_contracts
from harmony_client.contracts.schema import Operation, OperationBinding
from harmony_client.results import ConfigurationError


def load_catalog(*, api_prefix: str = "/v1") -> Mapping[str, OperationBinding]:
    """Materialize only bundled, reachable operations at the selected API prefix.

    Keep canonical operation paths (including any :path converter) for safe
    argument encoding. The binding path is the normalized HTTP request path.
    Public tool schemas and hidden parameters remain owned by the facade.
    """
    if not re.fullmatch(r"/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+", api_prefix):
        raise ConfigurationError("Invalid provisioning API prefix.")
    bundle = load_contracts()
    exported_prefix = bundle["api_prefix"]
    bindings = {}
    for name, item in bundle["operations"].items():
        bindings[name] = OperationBinding(
            operation=Operation(**item["operation"]),
            path=api_prefix + item["path"][len(exported_prefix) :],
            input_schema=deepcopy(item["input_schema"]),
            path_parameters=tuple(item["path_parameters"]),
            query_parameters=tuple(item["query_parameters"]),
            body_parameters=tuple(item["body_parameters"]),
            body_required=item["body_required"],
        )
    return MappingProxyType(bindings)
