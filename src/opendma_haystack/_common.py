"""Shared helpers for OpenDMA Haystack components."""

from __future__ import annotations

import warnings
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager, nullcontext
from inspect import Parameter, signature
from typing import Any, cast

from haystack.core.errors import SerializationError
from haystack.core.serialization import default_to_dict
from opendma.api import OdmaDataContentElement, OdmaDocument
from opendma.remote import audit_correlation_id

MetadataFn = Callable[[OdmaDocument], dict[str, Any]]

SCALAR_PROPERTY_TYPES = {
    "STRING",
    "INTEGER",
    "SHORT",
    "LONG",
    "FLOAT",
    "DOUBLE",
    "BOOLEAN",
    "DATETIME",
}


@contextmanager
def correlated_session(
    connect: Callable[..., Any], correlation_id: str | None, **options: Any
) -> Iterator[Any]:
    """Keep the request's audit ID active for the whole remote session."""
    scope = nullcontext() if correlation_id is None else audit_correlation_id(correlation_id)
    with scope, closing(connect(**options)) as session:
        yield session


def check_oauth_serialization(
    access_token: str | None, token_provider: Callable[[bool], str] | None
) -> None:
    """Keep bearer tokens and runtime providers out of saved configurations."""
    if access_token is not None or token_provider is not None:
        raise SerializationError(
            "OpenDMA OAuth credentials are runtime settings. "
            "Construct the component or toolset in Python with its OAuth credentials."
        )


def serialize_component_settings(component: Any) -> dict[str, Any]:
    """Use Haystack's constructor-based format for components without OAuth."""
    init_parameters: dict[str, Any] = {}
    for name, parameter in signature(component.__init__).parameters.items():
        if parameter.kind in (Parameter.VAR_POSITIONAL, Parameter.VAR_KEYWORD):
            continue
        value = getattr(component, name, parameter.default)
        if value is Parameter.empty:
            raise SerializationError(f"Cannot determine the value of init parameter {name!r}.")
        init_parameters[name] = value
    return cast(dict[str, Any], default_to_dict(component, **init_parameters))


def normalize_mime_type(mime_type: str | None) -> str | None:
    """Normalize a MIME type value for Haystack metadata and routing."""
    if mime_type is None:
        return None
    return mime_type.split(";", 1)[0].strip().lower() or None


def extract_metadata(
    document: OdmaDocument,
    repository_id: str,
    metadata_fn: MetadataFn | None = None,
) -> dict[str, Any]:
    """Extract OpenDMA document metadata suitable for Haystack."""
    metadata: dict[str, Any] = {
        "repository_id": repository_id,
        "opendma_id": str(document.get_id()),
        "opendma_class": str(document.get_odma_class().get_qname()),
    }

    content_element = document.get_primary_content_element()
    if content_element is not None:
        mime_type = normalize_mime_type(content_element.get_content_type())
    else:
        mime_type = None

    if mime_type is not None:
        metadata["mime_type"] = mime_type
        metadata["content_type"] = mime_type

    if isinstance(content_element, OdmaDataContentElement):
        file_name = content_element.get_file_name()
        if file_name:
            metadata["file_name"] = file_name

    for property_info in document.get_odma_class().get_properties():
        property_qname = property_info.get_qname()
        prop = document.get_property(property_qname)
        metadata_key = str(property_qname)
        prop_type_name = prop.get_type().name

        if prop_type_name in SCALAR_PROPERTY_TYPES:
            metadata[metadata_key] = prop.get_value()
        elif prop_type_name == "ID":
            if prop.is_multi_value():
                metadata[metadata_key] = [str(value) for value in prop.get_value()]
            else:
                value = prop.get_value()
                if value is not None:
                    metadata[metadata_key] = str(value)
        elif prop_type_name == "REFERENCE":
            if prop.is_multi_value():
                referenced_ids = []
                for ref_obj in prop.get_reference_iterable():
                    ref_id = ref_obj.get_id()
                    if ref_id is not None:
                        referenced_ids.append(str(ref_id))
                metadata[metadata_key] = referenced_ids
            else:
                ref_id = prop.get_reference_id()
                if ref_id is not None:
                    metadata[metadata_key] = str(ref_id)

    if metadata_fn is not None:
        metadata.update(metadata_fn(document))

    return metadata


def handle_error(message: str, exc: Exception, raise_on_error: bool, warn_on_error: bool) -> None:
    """Apply common per-item error behavior."""
    if raise_on_error:
        raise exc
    if warn_on_error:
        warnings.warn(f"{message}: {exc}", RuntimeWarning, stacklevel=3)


def validate_alfresco_site_name(site: str) -> None:
    """Validate an Alfresco site short name."""
    invalid_characters = frozenset('"*\\><?/:|')
    if any(character in site for character in invalid_characters):
        raise ValueError(
            "Alfresco site names cannot contain any of these characters: "
            r'" * \ > < ? / : |'
        )
    if site.endswith("."):
        raise ValueError("Alfresco site names cannot end with a period")
    if site.endswith(" "):
        raise ValueError("Alfresco site names cannot end with a space")
