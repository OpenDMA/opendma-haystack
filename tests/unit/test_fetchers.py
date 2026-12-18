"""Unit tests for pure OpenDMAFetcher behavior."""

from __future__ import annotations

from io import BytesIO
from unittest.mock import Mock, call

import pytest
from haystack import Document, Pipeline
from opendma.api import OdmaDataContentElement, OdmaDocument, OdmaFolder, OdmaId, OdmaQName

from opendma_haystack import AlfrescoFetcher, OpenDMAFetcher
from opendma_haystack.fetchers import _resolve_target


@pytest.mark.parametrize(
    ("fetcher_class", "targets"), [(OpenDMAFetcher, ["by-id"]), (AlfrescoFetcher, None)]
)
def test_fetches_document_and_recursive_folder_paths_in_pipeline(
    monkeypatch: pytest.MonkeyPatch,
    fetcher_class: type[OpenDMAFetcher],
    targets: list[str] | None,
) -> None:
    document_path = "/Finance/Résumé 100%.txt"
    folder_path = "/Finance/Policy & Review"

    def make_document(object_id: str) -> Mock:
        document = Mock(spec=OdmaDocument)
        document.get_id.return_value = OdmaId(object_id)
        document.get_odma_class.return_value.get_qname.return_value = OdmaQName.from_string(
            "opendma:Document"
        )
        document.get_odma_class.return_value.get_properties.return_value = []
        element = Mock(spec=OdmaDataContentElement)
        element.get_content_type.return_value = "text/plain"
        element.get_file_name.return_value = f"{object_id}.txt"
        element.get_content.return_value.get_stream.return_value = BytesIO(object_id.encode())
        document.get_primary_content_element.return_value = element
        return document

    subfolder = Mock(spec=OdmaFolder)
    subfolder.get_containees.return_value = [make_document("nested")]
    subfolder.get_sub_folders.return_value = []
    folder = Mock(spec=OdmaFolder)
    folder.get_containees.return_value = []
    folder.get_sub_folders.return_value = [subfolder]
    session = Mock()
    session.get_object.return_value = make_document("by-id")
    session.get_object_by_path.side_effect = [make_document("by-path"), folder]
    monkeypatch.setattr("opendma_haystack.fetchers.connect", lambda **_: session)
    pipeline = Pipeline()
    pipeline.add_component(
        "fetcher", fetcher_class(endpoint="http://localhost/opendma", repository_id="default")
    )

    result = pipeline.run(
        {
            "fetcher": {
                "repository_id": "repo",
                "targets": targets,
                "document_paths": [document_path],
                "folder_paths": [folder_path],
                "recurse_folders": True,
            }
        }
    )

    streams = result["fetcher"]["streams"]
    expected_ids = [*(targets or []), "by-path", "nested"]
    assert [stream.data for stream in streams] == [value.encode() for value in expected_ids]
    assert [stream.meta["opendma_id"] for stream in streams] == expected_ids
    assert all(stream.meta["repository_id"] == "repo" for stream in streams)
    if targets:
        session.get_object.assert_called_once_with(OdmaId("repo"), OdmaId("by-id"), None)
    else:
        session.get_object.assert_not_called()
    assert session.get_object_by_path.call_args_list == [
        call(OdmaId("repo"), document_path, None),
        call(OdmaId("repo"), folder_path, None),
    ]
    session.close.assert_called_once_with()


@pytest.mark.parametrize(
    ("document_paths", "folder_paths"), [(["/Finance/Report.txt"], None), (None, ["/Finance"])]
)
def test_path_requires_repository_id(
    document_paths: list[str] | None, folder_paths: list[str] | None
) -> None:
    fetcher = OpenDMAFetcher(endpoint="http://localhost/opendma")
    with pytest.raises(ValueError, match="repository_id is required when paths"):
        fetcher.run(document_paths=document_paths, folder_paths=folder_paths)


def test_init_stores_options() -> None:
    fetcher = OpenDMAFetcher(
        endpoint="http://localhost:8080/opendma",
        username="admin",
        password="admin",
        repository_id="repo",
        include_no_content=True,
        raise_on_error=False,
    )

    assert fetcher.endpoint == "http://localhost:8080/opendma"
    assert fetcher.repository_id == "repo"
    assert fetcher.include_no_content is True
    assert fetcher.raise_on_error is False


def test_run_requires_targets_or_folder_ids() -> None:
    fetcher = OpenDMAFetcher(endpoint="http://localhost:8080/opendma", repository_id="repo")

    with pytest.raises(ValueError, match="Must provide at least one"):
        fetcher.run()


@pytest.mark.parametrize(
    "kwargs",
    [
        {"targets": []},
        {"folder_ids": []},
        {"targets": [], "folder_ids": []},
    ],
)
def test_run_accepts_explicit_empty_inputs(
    monkeypatch: pytest.MonkeyPatch,
    kwargs: dict[str, list[str]],
) -> None:
    fetcher = OpenDMAFetcher(endpoint="http://localhost:8080/opendma", repository_id="repo")

    def fail_connect(**_: object) -> object:
        raise AssertionError("connect must not be called for explicit empty inputs")

    monkeypatch.setattr("opendma_haystack.fetchers.connect", fail_connect)

    assert fetcher.run(**kwargs) == {"streams": []}


def test_run_requires_repository_id_for_folder_ids() -> None:
    fetcher = OpenDMAFetcher(endpoint="http://localhost:8080/opendma")

    with pytest.raises(ValueError, match="repository_id is required"):
        fetcher.run(folder_ids=["folder"])


def test_resolve_raw_target_requires_repository_id() -> None:
    with pytest.raises(ValueError, match="repository_id is required"):
        _resolve_target("document-1")


def test_resolve_document_target_uses_metadata() -> None:
    repository_id, document_id = _resolve_target(
        Document(meta={"repository_id": "repo", "opendma_id": "document-1"}),
    )

    assert repository_id == "repo"
    assert document_id == "document-1"


def test_alfresco_fetcher_defaults_repository_id() -> None:
    fetcher = AlfrescoFetcher(
        endpoint="http://localhost:8080/opendma",
        sites=["swsdp"],
    )

    assert fetcher.repository_id == "Alfresco"
    assert fetcher.sites == ["swsdp"]


def test_alfresco_fetcher_requires_source() -> None:
    fetcher = AlfrescoFetcher(endpoint="http://localhost:8080/opendma")

    with pytest.raises(ValueError, match="Must provide at least one"):
        fetcher.run()


@pytest.mark.parametrize(
    "kwargs",
    [
        {"targets": []},
        {"folder_ids": []},
        {"sites": []},
        {"targets": [], "folder_ids": [], "sites": []},
    ],
)
def test_alfresco_fetcher_accepts_explicit_empty_inputs(
    monkeypatch: pytest.MonkeyPatch,
    kwargs: dict[str, list[str]],
) -> None:
    fetcher = AlfrescoFetcher(endpoint="http://localhost:8080/opendma")

    def fail_connect(**_: object) -> object:
        raise AssertionError("connect must not be called for explicit empty inputs")

    monkeypatch.setattr("opendma_haystack.fetchers.connect", fail_connect)

    assert fetcher.run(**kwargs) == {"streams": []}


@pytest.mark.parametrize("character", ['"', "*", "\\", ">", "<", "?", "/", ":", "|"])
def test_alfresco_fetcher_rejects_invalid_constructor_site_names(character: str) -> None:
    with pytest.raises(ValueError, match="Alfresco site names cannot contain"):
        AlfrescoFetcher(
            endpoint="http://localhost:8080/opendma",
            sites=[f"site{character}name"],
        )


def test_alfresco_fetcher_rejects_invalid_run_site_names() -> None:
    fetcher = AlfrescoFetcher(endpoint="http://localhost:8080/opendma")

    with pytest.raises(ValueError, match="Alfresco site names cannot end with a period"):
        fetcher.run(sites=["site."])
