"""Retrievers for OpenDMA integration with Haystack."""

from __future__ import annotations

import re
from collections.abc import Callable
from enum import Enum
from html import escape as escape_xml_text
from typing import Any, ClassVar

from haystack import Document, component
from opendma.api import OdmaDocument, OdmaId, OdmaQName
from opendma.remote import connect

from opendma_haystack._common import (
    MetadataFn,
    check_oauth_serialization,
    correlated_session,
    extract_metadata,
    handle_error,
    serialize_component_settings,
    validate_alfresco_site_name,
)


def _split_words(query: str) -> list[str]:
    """Split a natural language query into non-empty words."""
    return re.sub(r"\s+", " ", query).strip().split()


class MatchMode(str, Enum):
    """Controls how words from a retriever query are combined."""

    ANY = "any"
    ALL = "all"
    PHRASE = "phrase"


TITLE_METADATA_KEYS = (
    "opendma:Title",
    "opendma:Name",
    "cm:name",
    "cm:title",
)


@component
class OpenDMARetriever:
    """Retrieve metadata-only Haystack Documents from OpenDMA search results."""

    _build_query_language: ClassVar[str | None] = None

    def __init__(
        self,
        endpoint: str,
        username: str | None = None,
        password: str | None = None,
        repository_id: str | None = None,
        query_language: str | None = None,
        top_k: int | None = None,
        raise_on_error: bool = True,
        warn_on_error: bool = True,
        metadata_fn: MetadataFn | None = None,
        match_mode: MatchMode | str = MatchMode.ANY,
        *,
        access_token: str | None = None,
        token_provider: Callable[[bool], str] | None = None,
        correlation_id: str | None = None,
    ) -> None:
        """Initialize the OpenDMA retriever.

        For OAuth, omit username and password and pass either access_token or
        a synchronous token_provider that accepts a force-refresh boolean.
        """
        if not repository_id:
            raise ValueError("repository_id is required")
        if top_k is not None and top_k <= 0:
            raise ValueError("top_k must be greater than 0")

        self.endpoint = endpoint
        self.username = username
        self.password = password
        self.access_token = access_token
        self.token_provider = token_provider
        self.correlation_id = correlation_id
        self.repository_id = repository_id
        self.query_language = query_language
        self.top_k = top_k
        self.raise_on_error = raise_on_error
        self.warn_on_error = warn_on_error
        self.metadata_fn = metadata_fn
        self.match_mode = MatchMode(match_mode)

    def to_dict(self) -> dict[str, Any]:
        """Serialize component settings without exporting OAuth credentials."""
        check_oauth_serialization(self.access_token, self.token_provider)
        return serialize_component_settings(self)

    def _build_query(self, query: str) -> str:  # noqa: ARG002
        """Build the OpenDMA query from the retriever input."""
        raise NotImplementedError(
            "This retriever does not know how to create a query string from the input. "
            "Set query_language to pass a raw query through unchanged."
        )

    def _prepare_query(self, query: str) -> tuple[str, str]:
        """Resolve the query text and language used for retrieval."""
        if self.query_language is not None:
            return query, self.query_language

        built_query = self._build_query(query)
        if self._build_query_language is None:
            raise NotImplementedError("This retriever does not define a generated query language")
        return built_query, self._build_query_language

    def _document_content_from_metadata(self, metadata: dict[str, Any]) -> str:
        """Choose title-like content for metadata-only Haystack retriever documents."""
        for key in TITLE_METADATA_KEYS:
            value = metadata.get(key)
            if isinstance(value, str) and value.strip():
                return value
        value = metadata.get("file_name")
        if isinstance(value, str) and value.strip():
            return value
        return ""

    def _document_from_opendma_document(self, document: OdmaDocument) -> Document:
        metadata = extract_metadata(
            document=document,
            repository_id=self.repository_id,
            metadata_fn=self.metadata_fn,
        )
        return Document(
            id=f"{self.repository_id}:{metadata['opendma_id']}",
            content=self._document_content_from_metadata(metadata),
            meta=metadata,
        )

    @component.output_types(documents=list[Document])
    def run(self, query: str, *, correlation_id: str | None = None) -> dict[str, list[Document]]:
        """Search OpenDMA and return metadata-only Haystack Documents."""
        prepared_query, query_language = self._prepare_query(query)
        documents: list[Document] = []
        with correlated_session(
            connect,
            correlation_id if correlation_id is not None else self.correlation_id,
            endpoint=self.endpoint,
            username=self.username,
            password=self.password,
            access_token=self.access_token,
            token_provider=self.token_provider,
        ) as session:
            search_result = session.search(
                OdmaId(self.repository_id),
                OdmaQName.from_string(query_language),
                prepared_query,
            )

            for obj in search_result.get_objects():
                if not isinstance(obj, OdmaDocument):
                    continue
                try:
                    documents.append(self._document_from_opendma_document(obj))
                except Exception as exc:
                    handle_error(
                        f"OpenDMARetriever failed to map document {obj.get_id()}",
                        exc,
                        self.raise_on_error,
                        self.warn_on_error,
                    )
                    continue

                if self.top_k is not None and len(documents) >= self.top_k:
                    break
        return {"documents": documents}


class AlfrescoRetriever(OpenDMARetriever):
    """Retrieve metadata-only Haystack Documents from Alfresco via AFTS."""

    _build_query_language: ClassVar[str] = "alfresco:afts"

    def __init__(
        self,
        endpoint: str,
        username: str | None = None,
        password: str | None = None,
        repository_id: str = "Alfresco",
        query_language: str | None = None,
        sites: list[str] | None = None,
        top_k: int | None = None,
        raise_on_error: bool = True,
        warn_on_error: bool = True,
        metadata_fn: MetadataFn | None = None,
        match_mode: MatchMode | str = MatchMode.ANY,
        *,
        access_token: str | None = None,
        token_provider: Callable[[bool], str] | None = None,
        correlation_id: str | None = None,
    ) -> None:
        """Initialize the Alfresco retriever."""
        if sites is not None:
            for site in sites:
                validate_alfresco_site_name(site)
        super().__init__(
            endpoint=endpoint,
            username=username,
            password=password,
            access_token=access_token,
            token_provider=token_provider,
            correlation_id=correlation_id,
            repository_id=repository_id,
            query_language=query_language,
            top_k=top_k,
            raise_on_error=raise_on_error,
            warn_on_error=warn_on_error,
            metadata_fn=metadata_fn,
            match_mode=match_mode,
        )
        self.sites = sites

    def _build_query(self, query: str) -> str:
        normalized_query = re.sub(r"\s+", " ", query).strip()
        if not normalized_query:
            raise ValueError("query must not be empty")

        if self.match_mode is MatchMode.PHRASE:
            escaped_query = normalized_query.replace("\\", "\\\\").replace('"', '\\"')
            afts_query = f'TEXT:"{escaped_query}"'
        else:
            words = _split_words(normalized_query)
            operator = " OR " if self.match_mode is MatchMode.ANY else " AND "
            escaped_words = [
                word.replace("\\", "\\\\").replace('"', '\\"') for word in words
            ]
            afts_query = "(" + operator.join(f'TEXT:"{word}"' for word in escaped_words) + ")"
        if self.sites:
            site_filters = [f'SITE:"{site}"' for site in self.sites]
            afts_query += " AND (" + " OR ".join(site_filters) + ")"
        return afts_query


class FileNetP8Retriever(OpenDMARetriever):
    """Retrieve metadata-only Haystack Documents from FileNet P8 via SQL search."""

    _build_query_language: ClassVar[str] = "filenetp8:sql"

    def __init__(
        self,
        endpoint: str,
        username: str | None = None,
        password: str | None = None,
        repository_id: str = "FileNetP8",
        query_language: str | None = None,
        top_k: int | None = None,
        raise_on_error: bool = True,
        warn_on_error: bool = True,
        metadata_fn: MetadataFn | None = None,
        match_mode: MatchMode | str = MatchMode.ANY,
        *,
        access_token: str | None = None,
        token_provider: Callable[[bool], str] | None = None,
        correlation_id: str | None = None,
    ) -> None:
        """Initialize the FileNet P8 retriever."""
        super().__init__(
            endpoint=endpoint,
            username=username,
            password=password,
            access_token=access_token,
            token_provider=token_provider,
            correlation_id=correlation_id,
            repository_id=repository_id,
            query_language=query_language,
            top_k=top_k,
            raise_on_error=raise_on_error,
            warn_on_error=warn_on_error,
            metadata_fn=metadata_fn,
            match_mode=match_mode,
        )

    def _build_query(self, query: str) -> str:
        words = _split_words(query)
        if not words:
            raise ValueError("query must not be empty")

        if self.match_mode is MatchMode.PHRASE:
            phrase = "".join(
                f"\\{character}" if character in '*?"\\' else character
                for character in " ".join(words)
            )
            content_query = f'"{phrase}"'.replace("'", "''")
        else:
            special_characters = frozenset("*?:^()[]{}@\\~")
            escaped_words = [
                "".join(
                    f"\\{character}" if character in special_characters else character
                    for character in word
                )
                for word in words
            ]
            operator = " OR " if self.match_mode is MatchMode.ANY else " AND "
            content_query = operator.join(escaped_words).replace("'", "''")
        return (
            "SELECT d.This FROM Document d "
            "INNER JOIN ContentSearch cs ON d.This = cs.QueriedObject "
            f"WHERE CONTAINS(d.*, '{content_query}')"
        )


class DocumentumRetriever(OpenDMARetriever):
    """Retrieve metadata-only Haystack Documents from Documentum via DQL search."""

    _build_query_language: ClassVar[str] = "dctm:dql"

    def __init__(
        self,
        endpoint: str,
        username: str | None = None,
        password: str | None = None,
        repository_id: str = "Documentum",
        query_language: str | None = None,
        top_k: int | None = None,
        raise_on_error: bool = True,
        warn_on_error: bool = True,
        metadata_fn: MetadataFn | None = None,
        match_mode: MatchMode | str = MatchMode.ANY,
        *,
        access_token: str | None = None,
        token_provider: Callable[[bool], str] | None = None,
        correlation_id: str | None = None,
    ) -> None:
        """Initialize the Documentum retriever."""
        super().__init__(
            endpoint=endpoint,
            username=username,
            password=password,
            access_token=access_token,
            token_provider=token_provider,
            correlation_id=correlation_id,
            repository_id=repository_id,
            query_language=query_language,
            top_k=top_k,
            raise_on_error=raise_on_error,
            warn_on_error=warn_on_error,
            metadata_fn=metadata_fn,
            match_mode=match_mode,
        )

    def _build_query(self, query: str) -> str:
        words = _split_words(query)
        if not words:
            raise ValueError("query must not be empty")

        if self.match_mode is MatchMode.PHRASE:
            content_query = "'" + _quote_search_phrase(" ".join(words)).replace("'", "''") + "'"
        else:
            escaped_words = [word.replace("'", "''") for word in words]
            operator = " OR " if self.match_mode is MatchMode.ANY else " AND "
            content_query = operator.join(f"'{word}'" for word in escaped_words)
        return f"SELECT * FROM dm_document SEARCH DOCUMENT CONTAINS {content_query}"


class OnBaseRetriever(OpenDMARetriever):
    """Retrieve metadata-only Haystack Documents from OnBase via DocumentQuery search."""

    _build_query_language: ClassVar[str] = "onbase:DocumentQuery"

    def __init__(
        self,
        endpoint: str,
        username: str | None = None,
        password: str | None = None,
        repository_id: str = "OnBase",
        query_language: str | None = None,
        top_k: int | None = None,
        raise_on_error: bool = True,
        warn_on_error: bool = True,
        metadata_fn: MetadataFn | None = None,
        match_mode: MatchMode | str = MatchMode.ANY,
        *,
        access_token: str | None = None,
        token_provider: Callable[[bool], str] | None = None,
        correlation_id: str | None = None,
    ) -> None:
        """Initialize the OnBase retriever."""
        super().__init__(
            endpoint=endpoint,
            username=username,
            password=password,
            access_token=access_token,
            token_provider=token_provider,
            correlation_id=correlation_id,
            repository_id=repository_id,
            query_language=query_language,
            top_k=top_k,
            raise_on_error=raise_on_error,
            warn_on_error=warn_on_error,
            metadata_fn=metadata_fn,
            match_mode=match_mode,
        )

    def _build_query(self, query: str) -> str:
        cleaned_query = query.replace('"', "").replace("'", "")
        words = _split_words(cleaned_query)
        if not words:
            raise ValueError("query must not be empty")

        if self.match_mode is MatchMode.PHRASE:
            full_text_query = _quote_search_phrase(" ".join(words))
        else:
            operator = " OR " if self.match_mode is MatchMode.ANY else " AND "
            full_text_query = operator.join(f'"{word}"' for word in words)
        full_text_query = escape_xml_text(full_text_query, quote=False)
        return (
            "<DocumentQuery>"
            '<CustomQueries isList="true"></CustomQueries>'
            '<DateRanges isList="true"></DateRanges>'
            '<DisplayField isList="true"></DisplayField>'
            "<Distinct>false</Distinct>"
            '<DocumentRanges isList="true"></DocumentRanges>'
            "<DocumentTypeGroups></DocumentTypeGroups>"
            "<DocumentTypes></DocumentTypes>"
            f"<FullTextSearchString>{full_text_query}</FullTextSearchString>"
            "<NoteTypes></NoteTypes>"
            '<QueryKeywords isList="true"></QueryKeywords>'
            '<QueryRecords isList="true"></QueryRecords>'
            '<SortBy isList="true"></SortBy>'
            "<TextSearchType>2</TextSearchType>"
            "</DocumentQuery>"
        )


def _quote_search_phrase(value: str) -> str:
    """Quote a phrase for backends that support quoted full-text searches."""
    if '"' in value:
        raise ValueError("phrase queries must not contain double quotes")
    return f'"{value}"'
