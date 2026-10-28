"""Load bundled contracts without importing the provisioning application."""

import json
from importlib.resources import files
from typing import Any

from harmony_client.contracts.validation import validate_bundle


def load_contracts() -> dict[str, Any]:
    """Read and validate the packaged operation inventory and its checksum."""
    directory = files(__package__)
    payload = directory.joinpath("operations.json").read_bytes()
    provenance = json.loads(directory.joinpath("provenance.json").read_text(encoding="utf-8"))
    bundle = json.loads(payload)
    validate_bundle(bundle, provenance, payload)
    return bundle
