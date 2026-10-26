"""Port of the reference schema builder, with no FastAPI/runtime dependency.

Only the source of the document and selected operations changes: callers supply
OpenAPI data and the reachable operation inventory instead of an application.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from copy import deepcopy
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class Operation:
    """Private REST operation metadata exported from the reviewed catalog."""

    name: str
    method: str
    path: str
    description: str
    read_only: bool = False
    destructive: bool = False
    idempotent: bool = False


@dataclass(frozen=True, slots=True)
class OperationBinding:
    """Bind a catalog operation to its flat tool arguments and API parameters."""

    operation: Operation
    path: str
    input_schema: dict[str, Any]
    path_parameters: tuple[str, ...]
    query_parameters: tuple[str, ...]
    body_parameters: tuple[str, ...]
    body_required: bool


class _SchemaBuilder:
    """Rewrite only the component schemas reachable from an operation's inputs."""

    def __init__(self, components: dict[str, Any]) -> None:
        self.components = components
        self.definitions: dict[str, Any] = {}

    def rewrite(self, value: Any) -> Any:
        if isinstance(value, list):
            return [self.rewrite(item) for item in value]
        if not isinstance(value, dict):
            return deepcopy(value)

        rewritten: dict[str, Any] = {}
        for key, item in value.items():
            if key == "$ref" and isinstance(item, str):
                rewritten[key] = self._rewrite_ref(item)
            else:
                rewritten[key] = self.rewrite(item)
        return rewritten

    def _rewrite_ref(self, reference: str) -> str:
        prefix = "#/components/schemas/"
        if not reference.startswith(prefix):
            if reference.startswith("#/components/"):
                raise ValueError(f"Unsupported OpenAPI component reference: {reference}")
            return reference

        encoded_name = reference[len(prefix) :]
        if not encoded_name or "/" in encoded_name:
            raise ValueError(f"Unsupported OpenAPI schema reference: {reference}")
        name = _decode_pointer_token(encoded_name)
        if name not in self.components:
            raise ValueError(f"OpenAPI schema reference does not exist: {reference}")
        self._ensure_definition(name)
        return f"#/$defs/{_encode_pointer_token(name)}"

    def _ensure_definition(self, name: str) -> None:
        if name in self.definitions:
            return
        component = self.components.get(name)
        if not isinstance(component, dict):
            raise ValueError(f"OpenAPI schema component {name!r} must be an object")

        # Install a placeholder before walking children so self-referential
        # schemas resolve to this definition rather than recursing forever.
        self.definitions[name] = {}
        self.definitions[name] = self.rewrite(component)


def build_bindings(
    document: dict[str, Any], operations: Iterable[Operation], api_prefix: str = "/v1"
) -> dict[str, OperationBinding]:
    """Build bindings from supplied OpenAPI and an explicitly selected operation set.

    The tool schema is a closed flat object. API path, query, and JSON body
    properties are merged at the top level; authentication, event headers, and
    tenant context remain transport concerns and are never tool arguments.
    """
    paths = document.get("paths", {})
    components = document.get("components", {}).get("schemas", {})
    if not isinstance(paths, dict) or not isinstance(components, dict):
        raise ValueError("OpenAPI document must contain object paths and schema components")

    bindings: dict[str, OperationBinding] = {}
    for operation in operations:
        effective_path = _replace_api_prefix(operation.path, api_prefix)
        openapi_path = _normalize_path(effective_path)
        path_item = paths.get(openapi_path)
        method_operation = path_item.get(operation.method.lower()) if isinstance(path_item, dict) else None
        if not isinstance(method_operation, dict):
            raise ValueError(f"Catalog operation is missing from OpenAPI: {operation.method} {openapi_path}")

        schema_builder = _SchemaBuilder(components)
        properties: dict[str, Any] = {}
        required: list[str] = []
        property_origins: dict[str, str] = {}
        path_parameter_names: list[str] = []
        query_parameter_names: list[str] = []

        parameters = method_operation.get("parameters", [])
        if not isinstance(parameters, list):
            raise ValueError(f"OpenAPI parameters must be a list for {operation.name}")
        for parameter in parameters:
            if not isinstance(parameter, dict):
                raise ValueError(f"OpenAPI parameter must be an object for {operation.name}")
            location = parameter.get("in")
            if location not in {"path", "query"}:
                continue

            name = parameter.get("name")
            parameter_schema = parameter.get("schema")
            if not isinstance(name, str) or not isinstance(parameter_schema, dict):
                raise ValueError(f"OpenAPI {location} parameter is missing name or schema for {operation.name}")
            _add_property(
                properties,
                property_origins,
                name,
                schema_builder.rewrite(parameter_schema),
                f"{location} parameter",
                operation.name,
            )
            is_required = bool(parameter.get("required", location == "path"))
            if is_required:
                required.append(name)
            if location == "path":
                path_parameter_names.append(name)
            else:
                query_parameter_names.append(name)

        request_body = method_operation.get("requestBody")
        body_required = False
        body_parameter_names: list[str] = []
        if request_body is not None:
            if not isinstance(request_body, dict):
                raise ValueError(f"OpenAPI requestBody must be an object for {operation.name}")
            body_required = bool(request_body.get("required", False))
            body_schema = _json_body_schema(request_body, operation.name)
            body_object = _resolve_object_schema(body_schema, components)
            # Flattening body fields must not silently drop constraints that
            # apply to the object as a whole. The reference currently uses
            # properties/required; new root constraints need an explicit port.
            supported_root = {
                "type",
                "properties",
                "required",
                "additionalProperties",
                "title",
                "description",
                "default",
                "example",
                "examples",
                "deprecated",
                "readOnly",
                "writeOnly",
            }
            if any(key not in supported_root and not key.startswith("x-") for key in body_object):
                raise ValueError(f"Unsupported request-body root constraint for {operation.name}")
            body_properties = body_object.get("properties")
            if not isinstance(body_properties, dict):
                raise ValueError(f"JSON request body must define object properties for {operation.name}")

            body_required_names = body_object.get("required", [])
            if not isinstance(body_required_names, list) or not all(
                isinstance(name, str) for name in body_required_names
            ):
                raise ValueError(f"OpenAPI body required must be a list of property names for {operation.name}")

            for name, property_schema in body_properties.items():
                if not isinstance(name, str) or not isinstance(property_schema, dict):
                    raise ValueError(f"OpenAPI body properties must be named schema objects for {operation.name}")
                _add_property(
                    properties,
                    property_origins,
                    name,
                    schema_builder.rewrite(property_schema),
                    "JSON body",
                    operation.name,
                )
                body_parameter_names.append(name)
                if body_required and name in body_required_names:
                    required.append(name)

        route_path_names = _path_parameter_names(effective_path)
        if set(route_path_names) != set(path_parameter_names):
            raise ValueError(
                f"OpenAPI path parameters do not match the route for {operation.name}: "
                f"route={route_path_names}, parameters={path_parameter_names}"
            )

        input_schema: dict[str, Any] = {
            "type": "object",
            "properties": properties,
            "additionalProperties": False,
        }
        ordered_required = _unique_in_order(required)
        if ordered_required:
            input_schema["required"] = ordered_required
        if schema_builder.definitions:
            input_schema["$defs"] = schema_builder.definitions

        bindings[operation.name] = OperationBinding(
            operation=operation,
            path=openapi_path,
            input_schema=input_schema,
            path_parameters=tuple(route_path_names),
            query_parameters=tuple(query_parameter_names),
            body_parameters=tuple(body_parameter_names),
            body_required=body_required,
        )

    return bindings


def _replace_api_prefix(path: str, api_prefix: str) -> str:
    """Use the configured API prefix while keeping catalog paths canonical at /v1."""
    if not path.startswith("/v1/"):
        raise ValueError(f"Catalog path must use the canonical /v1 prefix: {path}")
    normalized_prefix = "/" + api_prefix.strip("/") if api_prefix.strip("/") else ""
    return normalized_prefix + path[len("/v1") :]


def _normalize_path(path: str) -> str:
    """Normalize FastAPI path converters to their OpenAPI placeholder form."""
    return re.sub(r"\{([^{}:]+):[^{}]+\}", r"{\1}", path)


def _path_parameter_names(path: str) -> list[str]:
    return re.findall(r"\{([^{}:]+)(?::[^{}]+)?\}", path)


def _json_body_schema(request_body: dict[str, Any], operation_name: str) -> dict[str, Any]:
    content = request_body.get("content")
    if not isinstance(content, dict):
        raise ValueError(f"OpenAPI request body has no content for {operation_name}")
    json_content = content.get("application/json")
    if not isinstance(json_content, dict) or not isinstance(json_content.get("schema"), dict):
        raise ValueError(f"MCP operations require an application/json request body for {operation_name}")
    return json_content["schema"]


def _resolve_object_schema(schema: dict[str, Any], components: dict[str, Any]) -> dict[str, Any]:
    """Resolve only the request body's root object so its fields can be flattened."""
    current = deepcopy(schema)
    seen: set[str] = set()
    while "$ref" in current:
        reference = current.pop("$ref")
        if not isinstance(reference, str) or not reference.startswith("#/components/schemas/"):
            raise ValueError(f"Unsupported OpenAPI request body reference: {reference!r}")
        name = _decode_pointer_token(reference.removeprefix("#/components/schemas/"))
        if name in seen:
            raise ValueError(f"OpenAPI request body root reference cycle at {name!r}")
        seen.add(name)
        component = components.get(name)
        if not isinstance(component, dict):
            raise ValueError(f"OpenAPI request body schema component {name!r} does not exist")
        current = _merge_schema_objects(deepcopy(component), current)

    if "allOf" in current:
        all_of = current.pop("allOf")
        if not isinstance(all_of, list):
            raise ValueError("OpenAPI request body allOf must be a list")
        merged: dict[str, Any] = {}
        for part in all_of:
            if not isinstance(part, dict):
                raise ValueError("OpenAPI request body allOf entries must be objects")
            merged = _merge_schema_objects(merged, _resolve_object_schema(part, components))
        current = _merge_schema_objects(merged, current)

    if current.get("type") not in (None, "object"):
        raise ValueError("MCP request bodies must be JSON objects")
    return current


def _merge_schema_objects(target: dict[str, Any], source: dict[str, Any]) -> dict[str, Any]:
    merged = deepcopy(target)
    for key, value in source.items():
        if key == "properties":
            existing = merged.setdefault(key, {})
            if not isinstance(existing, dict) or not isinstance(value, dict):
                raise ValueError("OpenAPI object properties must be mappings")
            existing.update(deepcopy(value))
        elif key == "required":
            existing_required = merged.setdefault(key, [])
            if not isinstance(existing_required, list) or not isinstance(value, list):
                raise ValueError("OpenAPI object required values must be lists")
            existing_required.extend(name for name in value if name not in existing_required)
        else:
            merged[key] = deepcopy(value)
    return merged


def _add_property(
    properties: dict[str, Any],
    origins: dict[str, str],
    name: str,
    schema: dict[str, Any],
    origin: str,
    operation_name: str,
) -> None:
    if name in properties:
        raise ValueError(f"MCP argument {name!r} is duplicated by {origins[name]} and {origin} for {operation_name}")
    properties[name] = schema
    origins[name] = origin


def _unique_in_order(values: list[str]) -> list[str]:
    return list(dict.fromkeys(values))


def _decode_pointer_token(value: str) -> str:
    return value.replace("~1", "/").replace("~0", "~")


def _encode_pointer_token(value: str) -> str:
    return value.replace("~", "~0").replace("/", "~1")
