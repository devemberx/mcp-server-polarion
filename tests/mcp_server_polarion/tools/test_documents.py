"""Document query/read/create/update tool tests."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Iterator
from typing import Annotated, ClassVar, cast, get_type_hints
from unittest.mock import AsyncMock, MagicMock

import pytest
from bs4 import BeautifulSoup
from pydantic import TypeAdapter, ValidationError

from mcp_server_polarion.core.exceptions import (
    PolarionAuthError,
    PolarionError,
    PolarionNotFoundError,
)
from mcp_server_polarion.models import (
    DocumentCopyResult,
    DocumentCreateResult,
    DocumentDetail,
    DocumentPart,
    DocumentReadResult,
    DocumentUpdateResult,
    JsonValue,
    PaginatedResult,
)
from mcp_server_polarion.server import mcp
from mcp_server_polarion.tools import documents as _mod
from mcp_server_polarion.tools._shared import cache as _cache_mod
from mcp_server_polarion.tools.documents import (
    _build_copy_document_payload,
    _build_create_document_payload,
    _build_update_document_payload,
    _merge_rendering_layouts,
    copy_document,
    create_document,
    get_document,
    list_documents,
    read_document,
    read_document_parts,
    update_document,
)
from tests.mcp_server_polarion.tools._shared.guard._builders import (
    attachments_response,
)


def _make_part(
    *,
    type_: str,
    part_id: str = "polarion_x",
    title: str = "",
    content: str = "",
    description: str = "",
    level: int = 0,
    work_item_id: str = "",
    outline_number: str = "",
) -> DocumentPart:
    """``DocumentPart`` with sensible defaults for render-rule tests."""
    return DocumentPart(
        id=part_id,
        title=title,
        content=content,
        type=type_,  # type: ignore[arg-type]
        level=level,
        description=description,
        work_item_id=work_item_id,
        work_item_type="",
        work_item_status="",
        external=False,
        outline_number=outline_number,
        next_part_id="",
    )


def _stub_parts(
    monkeypatch: pytest.MonkeyPatch, parts: list[DocumentPart]
) -> AsyncMock:
    """Replace ``read_document_parts`` with AsyncMock returning *parts*; page
    metadata derived from list. Return mock for call assertions.
    """
    stub = AsyncMock(
        return_value=PaginatedResult[DocumentPart](
            items=parts,
            total_count=len(parts),
            page=1,
            page_size=100,
            has_more=False,
        )
    )
    monkeypatch.setattr(_mod, "read_document_parts", stub)
    return stub


def _enum_get_response(ids: list[str]) -> dict[str, object]:
    """``getAvailableOptions`` reply for guard tests."""
    return {
        "data": [{"id": i, "name": i} for i in ids],
        "meta": {"totalCount": len(ids)},
    }


def _doc_type_get_response(document_type: str) -> dict[str, object]:
    """Sparse ``fields[documents]=type`` reply the status guard key on."""
    return {"data": {"attributes": {"type": document_type}}}


def _enum_probe_types(mock_client: AsyncMock) -> list[str]:
    """``type`` axis of each ``getAvailableOptions`` GET, call order kept."""
    return [
        str(kwargs["params"]["type"])
        for (_args, kwargs) in mock_client.get.call_args_list
        if "getAvailableOptions" in _args[0]
    ]


def _type_resolution_get_count(mock_client: AsyncMock) -> int:
    """GETs spent resolving the document's own type."""
    return sum(
        1
        for (_args, kwargs) in mock_client.get.call_args_list
        if kwargs.get("params", {}).get("fields[documents]") == "type"
    )


def _layout_entry(type_id: str, label: str = "") -> dict[str, object]:
    """Expected generated ``renderingLayouts`` entry; full literal pinned in
    ``test_create_entry_matches_ui_shape``.
    """
    entry: dict[str, object] = {"type": type_id}
    if label:
        entry["label"] = label
    entry["layouter"] = "paragraph"
    entry["properties"] = [
        {"key": "fieldsAtStart", "value": "id"},
        {"key": "fieldsAtEnd", "value": "status"},
    ]
    return entry


def _enum_get_by_resource(
    document_types: list[str], work_item_types: list[str]
) -> Callable[..., dict[str, object]]:
    """``getAvailableOptions`` stub answering per resource in path."""

    def _get(path: str, **_kwargs: object) -> dict[str, object]:
        in_work_items = "/workitems/" in path
        return _enum_get_response(work_item_types if in_work_items else document_types)

    return _get


async def _call_create_doc(mock_ctx: MagicMock, **overrides: object) -> object:
    """Invoke ``create_document``, explicit defaults for every Field."""
    defaults: dict[str, object] = {
        "project_id": "MyProj",
        "space_id": "_default",
        "document_name": "Doc",
        "title": "x",
        "type": "systemRequirementSpecification",
        "status": None,
        "home_page_content": None,
        "rendering_layout_types": None,
        "custom_fields": None,
        "dry_run": False,
    }
    defaults.update(overrides)
    return await create_document(mock_ctx, **defaults)  # type: ignore[arg-type]


async def _call_update_doc(mock_ctx: MagicMock, **overrides: object) -> object:
    """Invoke ``update_document``, explicit defaults for every Field."""
    defaults: dict[str, object] = {
        "project_id": "MyProj",
        "space_id": "_default",
        "document_name": "Doc",
        "title": None,
        "status": None,
        "type": None,
        "home_page_content_html": None,
        # Omitted bool leak FieldInfo (non-None) = at-least-one check pass
        # alone, every such test vacuous.
        "auto_suspect": None,
        "uses_outline_numbering": None,
        "rendering_layout_types": None,
        "custom_fields": None,
        "workflow_action": None,
        "dry_run": False,
    }
    defaults.update(overrides)
    return await update_document(mock_ctx, **defaults)  # type: ignore[arg-type]


async def _call_copy_doc(mock_ctx: MagicMock, **overrides: object) -> object:
    """Invoke ``copy_document``, explicit defaults for every Field."""
    defaults: dict[str, object] = {
        "project_id": "MyProj",
        "space_id": "_default",
        "document_name": "Doc",
        "target_document_name": "DocCopy",
        "target_project_id": None,
        "target_space_id": None,
        "link_original_items_with_role": None,
        "remove_outgoing_links": None,
        "revision": None,
        "dry_run": False,
    }
    defaults.update(overrides)
    return await copy_document(mock_ctx, **defaults)  # type: ignore[arg-type]


def _project_enum_get_response(enum_name: str, ids: list[str]) -> dict[str, object]:
    """Project enumeration reply: ``data`` = dict, options nested under."""
    return {
        "data": {
            "type": "enumerations",
            "id": enum_name,
            "attributes": {"options": [{"id": i, "name": i} for i in ids]},
        }
    }


@pytest.fixture
def reset_enum_guard_caches() -> None:
    """Drop guard caches between tests — each scenario start cold."""
    _cache_mod._field_option_cache.clear()
    _cache_mod._enum_option_id_cache.clear()
    _cache_mod._work_item_custom_key_cache.clear()
    _cache_mod._document_type_custom_key_cache.clear()


def _module_resource(
    full_id: str,
    doc_type: str = "generic",
    *,
    status: str = "",
    updated: str = "",
    author_id: str = "",
    updated_by_id: str = "",
) -> dict:
    """``included`` document resource as returned by ``include=module``."""
    attributes: dict = {"type": doc_type}
    if status:
        attributes["status"] = status
    if updated:
        attributes["updated"] = updated
    resource: dict = {"type": "documents", "id": full_id, "attributes": attributes}
    relationships: dict = {}
    if author_id:
        relationships["author"] = {"data": {"type": "users", "id": author_id}}
    if updated_by_id:
        relationships["updatedBy"] = {"data": {"type": "users", "id": updated_by_id}}
    if relationships:
        resource["relationships"] = relationships
    return resource


def _user_resource(user_id: str, name: str) -> dict:
    """``included`` user resource from ``include=`` user path."""
    return {"type": "users", "id": user_id, "attributes": {"name": name}}


def _discovery_response(
    included: list[dict],
    *,
    total: int | None = None,
    data_count: int | None = None,
) -> dict:
    """Discovery page: ``data`` drive pagination, ``included`` the docs.

    Discovery read documents from ``included``; ``data`` (one heading per
    doc) only feed page-walk loop — rows are bare placeholders.
    """
    rows = data_count if data_count is not None else len(included)
    response: dict = {
        "data": [{"type": "workitems"} for _ in range(rows)],
        "included": included,
    }
    if total is not None:
        response["meta"] = {"totalCount": total}
    return response


class TestListDocuments:
    """``list_documents`` tool."""

    @pytest.fixture(autouse=True)
    def _clear_doc_cache(self) -> Iterator[None]:
        """Reset module-level TTL cache around every test.

        Several tests reuse ``project_id='proj1'`` — without reset, first
        test poison later ones via cache hits.
        """
        _cache_mod._document_list_cache.clear()
        yield
        _cache_mod._document_list_cache.clear()

    async def test_extracts_documents_from_modules(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        included = [
            _module_resource("proj1/_default/Doc1", "generic"),
            _module_resource("proj1/_default/Doc2", "generic"),
            _module_resource("proj1/Design/SRS", "req_specification"),
            _module_resource("proj1/Design/SDD", "generic"),
            _module_resource("proj1/Testing/TestPlan", "testspecification"),
        ]
        # Single page — totalCount ≤ page_size, so no binary search.
        mock_client.get.return_value = _discovery_response(included, total=5)

        result = await list_documents(
            mock_ctx,
            project_id="proj1",
            page_size=100,
            page_number=1,
        )

        assert isinstance(result, PaginatedResult)
        assert result.total_count == 5
        triples = [(d.space_id, d.document_name, d.type) for d in result.items]
        assert ("_default", "Doc1", "generic") in triples
        assert ("_default", "Doc2", "generic") in triples
        assert ("Design", "SDD", "generic") in triples
        assert ("Design", "SRS", "req_specification") in triples
        assert ("Testing", "TestPlan", "testspecification") in triples

    async def test_metadata_fields_populated(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """status/updated come from attributes, editor names from included users."""
        included = [
            _module_resource(
                "proj1/_default/Doc1",
                "generic",
                status="draft",
                updated="2026-02-22T14:53:03.244Z",
                author_id="admin",
                updated_by_id="72c2462f",
            ),
            _user_resource("admin", "System Administrator"),
            _user_resource("72c2462f", "Dev Member"),
        ]
        mock_client.get.return_value = _discovery_response(
            included, total=1, data_count=1
        )

        result = await list_documents(
            mock_ctx,
            project_id="proj1",
            page_size=100,
            page_number=1,
        )

        doc = result.items[0]
        assert doc.status == "draft"
        assert doc.updated == "2026-02-22T14:53:03.244Z"
        assert doc.author_name == "System Administrator"
        assert doc.last_updated_by_name == "Dev Member"

    async def test_unresolved_user_yields_empty_name(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """Relationship point at user missing from ``included`` → ``""``."""
        included = [
            _module_resource("proj1/_default/Doc1", author_id="ghost"),
        ]
        mock_client.get.return_value = _discovery_response(
            included, total=1, data_count=1
        )

        result = await list_documents(
            mock_ctx,
            project_id="proj1",
            page_size=100,
            page_number=1,
        )

        # Unresolvable author id → name stay blank.
        assert result.items[0].author_name == ""

    async def test_id_less_included_user_never_matches(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """Id-less included user must not join with absent relationship."""
        included = [
            _module_resource("proj1/_default/Doc1"),
            {"type": "users", "attributes": {"name": "Phantom"}},
        ]
        mock_client.get.return_value = _discovery_response(
            included, total=1, data_count=1
        )

        result = await list_documents(
            mock_ctx,
            project_id="proj1",
            page_size=100,
            page_number=1,
        )

        doc = result.items[0]
        assert doc.author_name == ""
        assert doc.last_updated_by_name == ""

    async def test_missing_metadata_defaults_empty(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """Bare module resources (no status/updated/relationships) → empty fields."""
        included = [_module_resource("proj1/_default/Doc1")]
        mock_client.get.return_value = _discovery_response(included, total=1)

        result = await list_documents(
            mock_ctx,
            project_id="proj1",
            page_size=100,
            page_number=1,
        )

        doc = result.items[0]
        assert doc.status == ""
        assert doc.updated == ""
        assert doc.author_name == ""
        assert doc.last_updated_by_name == ""

    async def test_deduplicates_documents(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        included = [_module_resource("proj1/Space1/DocA", "generic")] * 3
        mock_client.get.return_value = _discovery_response(included, total=3)

        result = await list_documents(
            mock_ctx,
            project_id="proj1",
            page_size=100,
            page_number=1,
        )

        assert result.total_count == 1
        assert result.items[0].space_id == "Space1"
        assert result.items[0].document_name == "DocA"
        assert result.items[0].type == "generic"

    async def test_pagination_slicing(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        included = [_module_resource(f"proj1/Space{i}/Doc") for i in range(5)]
        mock_client.get.return_value = _discovery_response(included, total=5)

        result = await list_documents(
            mock_ctx,
            project_id="proj1",
            page_size=2,
            page_number=2,
        )

        assert result.total_count == 5
        assert len(result.items) == 2
        assert result.page == 2

    async def test_empty_modules(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        # Malformed/under-segmented module ids yield no documents.
        included = [
            {"type": "documents", "id": None},
            {"type": "documents"},
            {"type": "documents", "id": "proj1/onlytwo"},
        ]
        mock_client.get.return_value = _discovery_response(
            included, total=3, data_count=3
        )

        result = await list_documents(
            mock_ctx,
            project_id="proj1",
            page_size=100,
            page_number=1,
        )

        assert result.total_count == 0
        assert result.items == []

    async def test_linear_scan_walks_all_pages(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """Discovery walk every document page exactly once."""
        page = {
            1: ([_module_resource("p/S/DocA")], 100),
            2: ([_module_resource("p/S/DocA"), _module_resource("p/S/DocB")], 100),
            3: ([_module_resource("p/S/DocB")], 30),
        }

        async def _mock_get(_path, *, params=None):
            included, rows = page[params["page[number]"]]
            return _discovery_response(included, total=230, data_count=rows)

        mock_client.get.side_effect = _mock_get

        result = await list_documents(
            mock_ctx,
            project_id="p",
            page_size=100,
            page_number=1,
        )

        assert result.total_count == 2
        pairs = {(d.space_id, d.document_name) for d in result.items}
        assert pairs == {("S", "DocA"), ("S", "DocB")}
        # Page 1, 2, 3 — exactly 3 API calls, no extra probes.
        assert mock_client.get.call_count == 3

    async def test_linear_scan_stops_on_partial_page(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """Short final page (no totalCount/links.next) end the loop."""
        # Partial page 2 (50 < 100), no totalCount — stop scan.
        page = {
            1: ([_module_resource("p/S/DocA")], 100),
            2: ([_module_resource("p/S/DocB")], 50),
        }

        async def _mock_get(_path, *, params=None):
            included, rows = page[params["page[number]"]]
            return _discovery_response(included, data_count=rows)

        mock_client.get.side_effect = _mock_get

        result = await list_documents(
            mock_ctx,
            project_id="p",
            page_size=100,
            page_number=1,
        )

        assert result.total_count == 2
        assert mock_client.get.call_count == 2

    async def test_single_page_uses_one_call(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """Multiple documents on single page → one API call."""
        included = [
            _module_resource("p/S/Alpha"),
            _module_resource("p/S/Bravo"),
            _module_resource("p/S/Charlie"),
            _module_resource("p/S/Delta"),
        ]
        mock_client.get.return_value = _discovery_response(
            included, total=100, data_count=100
        )

        result = await list_documents(
            mock_ctx,
            project_id="p",
            page_size=100,
            page_number=1,
        )

        assert result.total_count == 4
        names = {d.document_name for d in result.items}
        assert names == {"Alpha", "Bravo", "Charlie", "Delta"}
        assert mock_client.get.call_count == 1

    async def test_cache_hit_skips_api_calls(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """Second call with same project_id served from cache."""
        mock_client.get.return_value = _discovery_response(
            [_module_resource("proj1/_default/Doc1")], total=1
        )

        first = await list_documents(
            mock_ctx, project_id="proj1", page_size=100, page_number=1
        )
        calls_after_first = mock_client.get.call_count

        second = await list_documents(
            mock_ctx, project_id="proj1", page_size=100, page_number=1
        )

        assert mock_client.get.call_count == calls_after_first
        assert [(d.space_id, d.document_name, d.type) for d in first.items] == [
            (d.space_id, d.document_name, d.type) for d in second.items
        ]

    async def test_cache_isolated_per_project(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """Different project IDs do not share cache entries."""

        async def _mock_get(_path, *, params=None):
            # Distinct document per call — cross-project sharing show up.
            return _discovery_response(
                [_module_resource(f"x/S/Doc{mock_client.get.call_count}")], total=1
            )

        mock_client.get.side_effect = _mock_get

        await list_documents(mock_ctx, project_id="projA", page_size=100, page_number=1)
        await list_documents(mock_ctx, project_id="projB", page_size=100, page_number=1)
        # Each project trigger own fetch — no cross-project cache hit.
        assert mock_client.get.call_count == 2

    async def test_cache_expires_after_ttl(
        self,
        mock_ctx: MagicMock,
        mock_client: AsyncMock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """After TTL elapse, next call re-fetch from API."""
        mock_client.get.return_value = _discovery_response(
            [_module_resource("proj1/_default/Doc1")], total=1
        )

        fake_now = [1000.0]

        def _fake_monotonic() -> float:
            return fake_now[0]

        monkeypatch.setattr(_cache_mod, "_now", _fake_monotonic)

        await list_documents(mock_ctx, project_id="proj1", page_size=100, page_number=1)
        first_calls = mock_client.get.call_count

        fake_now[0] += _cache_mod._DOCUMENT_LIST_TTL_SECONDS + 1.0

        await list_documents(mock_ctx, project_id="proj1", page_size=100, page_number=1)
        assert mock_client.get.call_count > first_calls

    async def test_api_params_include_query(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.get.return_value = {
            "data": [],
            "meta": {"totalCount": 0},
        }

        await list_documents(
            mock_ctx,
            project_id="proj1",
            page_size=100,
            page_number=1,
        )

        call_args = mock_client.get.call_args
        params = call_args[1].get(
            "params",
            call_args[0][1] if len(call_args[0]) > 1 else {},
        )
        query = params["query"]
        # SQL GROUP BY collapse headings to one row per document.
        assert query.startswith("SQL:(")
        assert "GROUP BY mod.c_uri" in query
        assert "wi.c_type = 'heading'" in query
        # Recycle-bin exclusion mirror Lucene type:heading default.
        assert "wi.c_deleted IS NOT TRUE" in query
        assert "p.c_id = 'proj1'" in query
        # module pull document attrs, dot-paths the editor names;
        # intermediate ``module`` must stay listed or documents drop out.
        assert params["include"] == "module,module.author,module.updatedBy"
        # Relationship names listed explicitly: sparse fieldsets drop them.
        assert params["fields[documents]"] == "type,status,updated,author,updatedBy"
        assert params["fields[users]"] == "name"
        # No sort=module: server-side sort cost more than client-side dedup.
        assert "sort" not in params

    async def test_not_found_raises_value_error(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.get.side_effect = PolarionNotFoundError(
            "Not found", status_code=404
        )

        with pytest.raises(ValueError, match="not found"):
            await list_documents(
                mock_ctx,
                project_id="missing",
                page_size=100,
                page_number=1,
            )

    async def test_auth_error_raises_permission_error(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.get.side_effect = PolarionAuthError("Forbidden", status_code=403)

        with pytest.raises(PermissionError, match="POLARION_TOKEN"):
            await list_documents(
                mock_ctx,
                project_id="proj1",
                page_size=100,
                page_number=1,
            )


class TestGetDocument:
    """``get_document`` tool."""

    async def test_returns_document_detail(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.get.return_value = {
            "data": {
                "type": "documents",
                "id": "proj1/_default/SRS",
                "attributes": {
                    "id": "SRS",
                    "title": "Software Requirement Spec",
                    "type": "req_specification",
                    "status": "approved",
                    "created": "2025-11-30T09:00:00.000Z",
                    "updated": "2026-02-22T14:53:03.244Z",
                    "homePageContent": {
                        "type": "text/html",
                        "value": ("<p>This is the <strong>SRS</strong> document.</p>"),
                    },
                },
                "relationships": {
                    "author": {"data": {"type": "users", "id": "admin"}},
                    "updatedBy": {"data": {"type": "users", "id": "72c2462f"}},
                },
            },
            "included": [
                _user_resource("admin", "System Administrator"),
                _user_resource("72c2462f", "Dev Member"),
            ],
        }

        result = await get_document(
            mock_ctx,
            project_id="proj1",
            space_id="_default",
            document_name="SRS",
            include_home_page_content_html=True,
        )

        assert isinstance(result, DocumentDetail)
        assert result.title == "Software Requirement Spec"
        assert result.type == "req_specification"
        assert result.status == "approved"
        # get_* expose created; list_* summaries stay updated-only.
        assert result.created == "2025-11-30T09:00:00.000Z"
        assert result.updated == "2026-02-22T14:53:03.244Z"
        # Editor id + name pair both surface for requery and intent matching.
        assert result.author_id == "admin"
        assert result.author_name == "System Administrator"
        assert result.last_updated_by_id == "72c2462f"
        assert result.last_updated_by_name == "Dev Member"
        # Raw HTML round-trip: <p>/<strong> survive verbatim.
        assert result.content_html == (
            "<p>This is the <strong>SRS</strong> document.</p>"
        )
        assert result.custom_fields == {}

    async def test_403_carries_server_detail(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.get.side_effect = PolarionAuthError(
            "read blocked by policy", status_code=403
        )

        with pytest.raises(PermissionError, match="read blocked by policy"):
            await get_document(
                mock_ctx,
                project_id="proj1",
                space_id="_default",
                document_name="SRS",
            )

    async def test_editor_fields_default_empty(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """No relationships / included users → editor fields stay empty."""
        mock_client.get.return_value = {
            "data": {
                "attributes": {"title": "Doc", "type": "generic", "status": "draft"},
            },
        }

        result = await get_document(
            mock_ctx,
            project_id="proj1",
            space_id="_default",
            document_name="Doc",
        )

        assert result.created == ""
        assert result.updated == ""
        assert result.author_id == ""
        assert result.author_name == ""
        assert result.last_updated_by_id == ""
        assert result.last_updated_by_name == ""

    async def test_outline_and_autosuspect_parsed(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.get.return_value = {
            "data": {
                "attributes": {
                    "title": "Doc",
                    "type": "generic",
                    "status": "draft",
                    "autoSuspect": True,
                    "usesOutlineNumbering": True,
                },
            },
        }

        result = await get_document(
            mock_ctx, project_id="proj1", space_id="_default", document_name="Doc"
        )

        assert result.auto_suspect is True
        assert result.uses_outline_numbering is True
        # Standard attrs never leak into custom_fields.
        assert result.custom_fields == {}

    async def test_outline_and_autosuspect_default_when_absent(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """Missing usesOutlineNumbering / autoSuspect → safe defaults."""
        mock_client.get.return_value = {
            "data": {"attributes": {"title": "Doc", "type": "generic"}},
        }

        result = await get_document(
            mock_ctx, project_id="proj1", space_id="_default", document_name="Doc"
        )

        assert result.auto_suspect is False
        assert result.uses_outline_numbering is False

    async def test_include_home_page_content_html_false_omits_content(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """include_home_page_content_html=False → body hidden even though ``@all``
        always carry it on wire.
        """
        mock_client.get.return_value = {
            "data": {
                "attributes": {
                    "id": "SRS",
                    "title": "SRS",
                    "type": "req_specification",
                    "status": "draft",
                    "homePageContent": {
                        "type": "text/html",
                        "value": "<p>should be ignored</p>",
                    },
                },
            },
        }

        result = await get_document(
            mock_ctx,
            project_id="proj1",
            space_id="_default",
            document_name="SRS",
            include_home_page_content_html=False,
        )

        assert result.title == "SRS"
        assert result.type == "req_specification"
        assert result.status == "draft"
        assert result.content_html == ""

    async def test_include_home_page_content_html_returns_raw_html(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """include_home_page_content_html=True → raw HTML, no markdownify."""
        mock_client.get.return_value = {
            "data": {
                "attributes": {
                    "title": "Doc",
                    "type": "generic",
                    "status": "draft",
                    "homePageContent": {
                        "type": "text/html",
                        "value": "<p>body</p>",
                    },
                },
            },
        }

        result = await get_document(
            mock_ctx,
            project_id="proj1",
            space_id="_default",
            document_name="Doc",
            include_home_page_content_html=True,
        )

        # Verbatim HTML; no Markdown conversion.
        assert result.content_html == "<p>body</p>"

    async def test_polarion_specific_markup_round_trips(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """Core round-trip guarantee: Polarion spans / data-* attrs survive read —
        string can go back into update_document unchanged.
        """
        raw = (
            '<p>See <span class="polarion-rte-link" '
            'data-item-id="MCPT-7" data-scope="proj1">link</span>.</p>'
        )
        mock_client.get.return_value = {
            "data": {
                "attributes": {
                    "title": "Doc",
                    "homePageContent": {"type": "text/html", "value": raw},
                },
            },
        }

        result = await get_document(
            mock_ctx,
            project_id="proj1",
            space_id="_default",
            document_name="Doc",
            include_home_page_content_html=True,
        )

        assert result.content_html == raw

    async def test_encodes_document_name_with_spaces(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.get.return_value = {
            "data": {
                "attributes": {"title": "Test", "id": "Test Doc"},
            },
        }

        await get_document(
            mock_ctx,
            project_id="proj1",
            space_id="_default",
            document_name="Software Requirement Specification",
        )

        call_path = mock_client.get.call_args[0][0]
        assert "Software%20Requirement%20Specification" in call_path

    async def test_empty_content(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.get.return_value = {
            "data": {
                "attributes": {
                    "id": "EmptyDoc",
                    "title": "Empty",
                    "homePageContent": {
                        "type": "text/html",
                        "value": "",
                    },
                },
            },
        }

        result = await get_document(
            mock_ctx,
            project_id="proj1",
            space_id="_default",
            document_name="EmptyDoc",
            include_home_page_content_html=True,
        )

        assert result.content_html == ""

    async def test_not_found_raises_value_error(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.get.side_effect = PolarionNotFoundError(
            "Not found",
            status_code=404,
        )

        with pytest.raises(ValueError, match="not found"):
            await get_document(
                mock_ctx,
                project_id="proj1",
                space_id="_default",
                document_name="Missing",
            )

    async def test_no_content_field(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """Missing homePageContent → content stay empty even when requested."""
        mock_client.get.return_value = {
            "data": {
                "attributes": {
                    "id": "NoContent",
                    "title": "No Content",
                },
            },
        }

        result = await get_document(
            mock_ctx,
            project_id="proj1",
            space_id="_default",
            document_name="NoContent",
            include_home_page_content_html=True,
        )

        assert result.content_html == ""

    async def test_custom_fields_populated_from_response(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """Inline non-standard attrs flow through as ``custom_fields``."""
        rich_value = {"type": "text/html", "value": "<p>note</p>"}
        mock_client.get.return_value = {
            "data": {
                "id": "proj1/_default/SRS",
                "attributes": {
                    # Standard attrs: excluded from custom_fields.
                    "title": "SRS",
                    "type": "req_specification",
                    "status": "approved",
                    # Inline customs: top-level keys.
                    "summary": rich_value,
                    "documentVersion": "1.0",
                    "reviewerName": "alice",
                    "complianceLevel": "L3",
                },
            },
        }

        result = await get_document(
            mock_ctx,
            project_id="proj1",
            space_id="_default",
            document_name="SRS",
            include_home_page_content_html=False,
        )

        # Raw passthrough: rich-text and structured values stay verbatim.
        assert result.custom_fields == {
            "summary": rich_value,
            "documentVersion": "1.0",
            "reviewerName": "alice",
            "complianceLevel": "L3",
        }

    async def test_custom_fields_empty_when_only_standard_attrs(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """All-standard attributes → empty custom_fields dict."""
        mock_client.get.return_value = {
            "data": {
                "attributes": {
                    "title": "Plain Doc",
                    "type": "generic",
                    "status": "draft",
                },
            },
        }

        result = await get_document(
            mock_ctx,
            project_id="proj1",
            space_id="_default",
            document_name="Plain",
            include_home_page_content_html=False,
        )

        assert result.custom_fields == {}

    async def test_sparse_fieldset_uses_all_token(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """``fields[documents]=@all`` sent regardless of include flag."""
        mock_client.get.return_value = {
            "data": {
                "attributes": {"title": "x", "type": "generic", "status": "draft"},
            },
        }

        await get_document(
            mock_ctx,
            project_id="proj1",
            space_id="_default",
            document_name="A",
            include_home_page_content_html=False,
        )
        _, kwargs_a = mock_client.get.call_args
        assert kwargs_a["params"]["fields[documents]"] == "@all"
        # Editor names ride same request.
        assert kwargs_a["params"]["include"] == "author,updatedBy"
        assert kwargs_a["params"]["fields[users]"] == "name"

        await get_document(
            mock_ctx,
            project_id="proj1",
            space_id="_default",
            document_name="B",
            include_home_page_content_html=True,
        )
        _, kwargs_b = mock_client.get.call_args
        assert kwargs_b["params"]["fields[documents]"] == "@all"


class TestReadDocumentParts:
    """``read_document_parts`` tool."""

    async def test_403_carries_server_detail(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.get.side_effect = PolarionAuthError(
            "parts blocked by policy", status_code=403
        )

        with pytest.raises(PermissionError, match="parts blocked by policy"):
            await read_document_parts(
                mock_ctx,
                project_id="proj1",
                space_id="_default",
                document_name="SRS",
                page_size=100,
                page_number=1,
            )

    async def test_returns_document_parts(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.get.return_value = {
            "data": [
                {
                    "type": "document_parts",
                    "id": "proj1/_default/SRS/heading_MCPT-001",
                    "attributes": {
                        "id": "heading_MCPT-001",
                        "content": (
                            '<h1 id="polarion_wiki macro'
                            " name=module-workitem;"
                            'params=id=MCPT-001"></h1>'
                        ),
                        "type": "heading",
                    },
                    "relationships": {
                        "nextPart": {
                            "data": {
                                "type": "document_parts",
                                "id": "proj1/_default/SRS/workitem_MCPT-002",
                            }
                        },
                        "workItem": {
                            "data": {
                                "type": "workitems",
                                "id": "proj1/MCPT-001",
                            }
                        },
                    },
                },
                {
                    "type": "document_parts",
                    "id": "proj1/_default/SRS/workitem_MCPT-002",
                    "attributes": {
                        "id": "workitem_MCPT-002",
                        "content": (
                            '<div id="polarion_wiki macro'
                            " name=module-workitem;"
                            'params=id=MCPT-002"></div>'
                        ),
                        "type": "workitem",
                        "external": True,
                        "level": 0,
                        "layout": 0,
                    },
                    "relationships": {
                        "previousPart": {
                            "data": {
                                "type": "document_parts",
                                "id": "proj1/_default/SRS/heading_MCPT-001",
                            }
                        },
                        "nextPart": {
                            "data": {
                                "type": "document_parts",
                                "id": "proj1/_default/SRS/polarion_1",
                            }
                        },
                        "workItem": {
                            "data": {
                                "type": "workitems",
                                "id": "proj1/MCPT-002",
                            }
                        },
                    },
                },
                {
                    "type": "document_parts",
                    "id": "proj1/_default/SRS/polarion_1",
                    "attributes": {
                        "id": "polarion_1",
                        "content": "<p>Normal text content.</p>",
                        "type": "normal",
                    },
                    "relationships": {
                        "previousPart": {
                            "data": {
                                "type": "document_parts",
                                "id": "proj1/_default/SRS/workitem_MCPT-002",
                            }
                        },
                    },
                },
            ],
            "included": [
                {
                    "type": "workitems",
                    "id": "proj1/MCPT-001",
                    "attributes": {
                        "type": "heading",
                        "title": "Introduction",
                        "status": "open",
                    },
                },
                {
                    "type": "workitems",
                    "id": "proj1/MCPT-002",
                    "attributes": {
                        "type": "requirement",
                        "title": "Login Feature",
                        "description": {
                            "type": "text/html",
                            "value": "<p>The system shall support login.</p>",
                        },
                        "status": "draft",
                    },
                },
            ],
            "meta": {"totalCount": 3},
        }

        result = await read_document_parts(
            mock_ctx,
            project_id="proj1",
            space_id="_default",
            document_name="SRS",
            page_size=100,
            page_number=1,
        )

        assert isinstance(result, PaginatedResult)
        assert len(result.items) == 3
        assert result.total_count == 3

        heading = result.items[0]
        assert isinstance(heading, DocumentPart)
        assert heading.id == "heading_MCPT-001"
        assert heading.type == "heading"
        assert heading.level == 1
        assert heading.title == "Introduction"
        assert heading.content == ""
        assert heading.work_item_id == "MCPT-001"
        assert heading.work_item_type == "heading"
        assert heading.work_item_status == "open"
        assert heading.external is False
        assert heading.next_part_id == "workitem_MCPT-002"

        work_item_part = result.items[1]
        assert work_item_part.id == "workitem_MCPT-002"
        assert work_item_part.type == "workitem"
        assert work_item_part.level == 0
        assert work_item_part.title == "Login Feature"
        assert work_item_part.content == ""
        assert "login" in work_item_part.description.lower()
        assert work_item_part.work_item_id == "MCPT-002"
        assert work_item_part.work_item_type == "requirement"
        assert work_item_part.work_item_status == "draft"
        assert work_item_part.external is True
        assert work_item_part.next_part_id == "polarion_1"

        normal_part = result.items[2]
        assert normal_part.type == "normal"
        assert normal_part.level == 0
        assert normal_part.title == ""
        assert "Normal text content" in normal_part.content
        assert normal_part.work_item_id == ""
        assert normal_part.work_item_type == ""
        assert normal_part.work_item_status == ""
        assert normal_part.external is False
        assert normal_part.next_part_id == ""

    async def test_pagination_params_forwarded(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.get.return_value = {
            "data": [],
            "meta": {"totalCount": 0},
        }

        await read_document_parts(
            mock_ctx,
            project_id="proj1",
            space_id="_default",
            document_name="Doc",
            page_size=10,
            page_number=2,
        )

        _, kwargs = mock_client.get.call_args
        assert kwargs["params"]["fields[document_parts]"] == "@all"
        assert kwargs["params"]["include"] == "workItem"
        assert kwargs["params"]["page[size]"] == 10
        assert kwargs["params"]["page[number]"] == 2

    async def test_uses_tight_workitem_fieldset(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """Embedded work items use WORK_ITEM_PART_FIELDS, not ``@all`` — ``@all``
        ship KBs of unused inline customs per page.
        """
        mock_client.get.return_value = {
            "data": [],
            "meta": {"totalCount": 0},
        }

        await read_document_parts(
            mock_ctx,
            project_id="proj1",
            space_id="_default",
            document_name="Doc",
            page_size=100,
            page_number=1,
        )

        _, kwargs = mock_client.get.call_args
        assert (
            kwargs["params"]["fields[workitems]"]
            == "title,type,status,description,outlineNumber"
        )

    async def test_not_found_raises_value_error(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.get.side_effect = PolarionNotFoundError(
            "Not found",
            status_code=404,
        )

        with pytest.raises(ValueError, match="not found"):
            await read_document_parts(
                mock_ctx,
                project_id="proj1",
                space_id="_default",
                document_name="Missing",
                page_size=100,
                page_number=1,
            )

    async def test_string_content_field(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """Plain string content (not dict) handled for normal parts."""
        mock_client.get.return_value = {
            "data": [
                {
                    "id": "proj1/_default/Doc/polarion_42",
                    "attributes": {
                        "id": "polarion_42",
                        "content": "<p>Plain string content.</p>",
                        "type": "normal",
                    },
                    "relationships": {},
                },
            ],
            "meta": {"totalCount": 1},
        }

        result = await read_document_parts(
            mock_ctx,
            project_id="proj1",
            space_id="_default",
            document_name="Doc",
            page_size=100,
            page_number=1,
        )

        assert len(result.items) == 1
        assert result.items[0].type == "normal"
        assert "Plain string content" in result.items[0].content

    async def test_tof_part_reclassified_from_id_prefix(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """Polarion report TOF as ``type=normal``; ID prefix win."""
        mock_client.get.return_value = {
            "data": [
                {
                    "id": "proj1/_default/Doc/tof_20",
                    "attributes": {
                        "id": "tof_20",
                        "content": "",
                        "type": "normal",
                    },
                    "relationships": {},
                },
            ],
            "meta": {"totalCount": 1},
        }

        result = await read_document_parts(
            mock_ctx,
            project_id="proj1",
            space_id="_default",
            document_name="Doc",
            page_size=100,
            page_number=1,
        )

        assert result.items[0].type == "tof"

    async def test_page_break_part_reclassified_from_id_prefix(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """``pagebreak_*`` IDs surface as ``page_break`` parts."""
        mock_client.get.return_value = {
            "data": [
                {
                    "id": "proj1/_default/Doc/pagebreak_23",
                    "attributes": {
                        "id": "pagebreak_23",
                        "content": "",
                        "type": "normal",
                    },
                    "relationships": {},
                },
            ],
            "meta": {"totalCount": 1},
        }

        result = await read_document_parts(
            mock_ctx,
            project_id="proj1",
            space_id="_default",
            document_name="Doc",
            page_size=100,
            page_number=1,
        )

        assert result.items[0].type == "page_break"

    async def test_normal_part_without_special_prefix_stays_normal(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """Plain ``polarion_*`` IDs must not be reclassified."""
        mock_client.get.return_value = {
            "data": [
                {
                    "id": "proj1/_default/Doc/polarion_99",
                    "attributes": {
                        "id": "polarion_99",
                        "content": "<p>body</p>",
                        "type": "normal",
                    },
                    "relationships": {},
                },
            ],
            "meta": {"totalCount": 1},
        }

        result = await read_document_parts(
            mock_ctx,
            project_id="proj1",
            space_id="_default",
            document_name="Doc",
            page_size=100,
            page_number=1,
        )

        assert result.items[0].type == "normal"

    async def test_outline_number_surfaced_on_heading_part(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """Heading parts expose Polarion's ``outlineNumber`` verbatim."""
        mock_client.get.return_value = {
            "data": [
                {
                    "id": "proj1/_default/Doc/heading_MCPT-149",
                    "attributes": {
                        "id": "heading_MCPT-149",
                        "content": (
                            '<h3 id="polarion_wiki macro '
                            'name=module-workitem;params=id=MCPT-149"></h3>'
                        ),
                        "type": "heading",
                    },
                    "relationships": {
                        "workItem": {
                            "data": {"type": "workitems", "id": "proj1/MCPT-149"},
                        },
                    },
                },
            ],
            "included": [
                {
                    "type": "workitems",
                    "id": "proj1/MCPT-149",
                    "attributes": {
                        "type": "heading",
                        "title": "Purpose",
                        "status": "open",
                        "outlineNumber": "1.1",
                    },
                },
            ],
            "meta": {"totalCount": 1},
        }

        result = await read_document_parts(
            mock_ctx,
            project_id="proj1",
            space_id="_default",
            document_name="Doc",
            page_size=100,
            page_number=1,
        )

        heading = result.items[0]
        assert heading.type == "heading"
        assert heading.outline_number == "1.1"

    async def test_richpage_link_in_normal_part_becomes_markdown_link(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """``polarion-rte-link`` spans inside normal parts surface as Markdown."""
        mock_client.get.return_value = {
            "data": [
                {
                    "id": "proj1/_default/Doc/polarion_2",
                    "attributes": {
                        "id": "polarion_2",
                        "content": (
                            '<p>Browse using <span class="polarion-rte-link" '
                            'data-type="richPage" '
                            'data-item-name="Coverage" '
                            'data-space-name="Design"></span>.</p>'
                        ),
                        "type": "normal",
                    },
                    "relationships": {},
                },
            ],
            "meta": {"totalCount": 1},
        }

        result = await read_document_parts(
            mock_ctx,
            project_id="proj1",
            space_id="_default",
            document_name="Doc",
            page_size=100,
            page_number=1,
        )

        assert "[Coverage](polarion:Design/Coverage)" in result.items[0].content

    async def test_total_count_floor_when_api_returns_zero(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """totalCount=0 with items present uses item count."""
        mock_client.get.return_value = {
            "data": [
                {
                    "id": "proj1/_default/Doc/heading_MCPT-001",
                    "attributes": {
                        "id": "heading_MCPT-001",
                        "content": "<h1>Intro</h1>",
                        "type": "heading",
                    },
                },
                {
                    "id": "proj1/_default/Doc/workitem_MCPT-002",
                    "attributes": {
                        "id": "workitem_MCPT-002",
                        "content": "",
                        "type": "workitem",
                    },
                },
            ],
            "meta": {"totalCount": 0},  # Polarion quirk
        }

        result = await read_document_parts(
            mock_ctx,
            project_id="proj1",
            space_id="_default",
            document_name="Doc",
            page_size=100,
            page_number=1,
        )

        assert len(result.items) == 2
        assert result.total_count >= 2


class TestReadDocument:
    """``read_document`` tool."""

    # End-to-end wiring: exercise read_document_parts via client.get.
    async def test_end_to_end_renders_document(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """Real fetch path: stub HTTP layer, verify rendered Markdown."""
        mock_client.get.return_value = {
            "data": [
                {
                    "type": "document_parts",
                    "id": "proj1/_default/SRS/heading_MCPT-001",
                    "attributes": {
                        "id": "heading_MCPT-001",
                        "content": (
                            '<h1 id="polarion_wiki macro'
                            " name=module-workitem;"
                            'params=id=MCPT-001"></h1>'
                        ),
                        "type": "heading",
                    },
                    "relationships": {
                        "workItem": {
                            "data": {"type": "workitems", "id": "proj1/MCPT-001"},
                        },
                    },
                },
                {
                    "type": "document_parts",
                    "id": "proj1/_default/SRS/workitem_MCPT-002",
                    "attributes": {
                        "id": "workitem_MCPT-002",
                        "content": "",
                        "type": "workitem",
                    },
                    "relationships": {
                        "workItem": {
                            "data": {"type": "workitems", "id": "proj1/MCPT-002"},
                        },
                    },
                },
                {
                    "type": "document_parts",
                    "id": "proj1/_default/SRS/polarion_1",
                    "attributes": {
                        "id": "polarion_1",
                        "content": (
                            "<p>Some prose between the work item and a heading.</p>"
                        ),
                        "type": "normal",
                    },
                    "relationships": {},
                },
                {
                    "type": "document_parts",
                    "id": "proj1/_default/SRS/polarion_2",
                    "attributes": {
                        "id": "polarion_2",
                        # Empty paragraph — must not appear in render.
                        "content": "<p></p>",
                        "type": "normal",
                    },
                    "relationships": {},
                },
            ],
            "included": [
                {
                    "type": "workitems",
                    "id": "proj1/MCPT-001",
                    "attributes": {
                        "type": "heading",
                        "title": "Introduction",
                        "status": "open",
                    },
                },
                {
                    "type": "workitems",
                    "id": "proj1/MCPT-002",
                    "attributes": {
                        "type": "requirement",
                        "title": "Login Feature",
                        "description": {
                            "type": "text/html",
                            "value": "<p>The system shall support login.</p>",
                        },
                        "status": "draft",
                    },
                },
            ],
            "meta": {"totalCount": 4},
        }

        result = await read_document(
            mock_ctx,
            project_id="proj1",
            space_id="_default",
            document_name="SRS",
            page_size=100,
            page_number=1,
        )

        assert isinstance(result, DocumentReadResult)
        assert result.part_count == 4
        assert result.total_parts == 4
        assert result.page == 1
        assert result.page_size == 100
        assert result.has_more is False

        # Heading, work item lead-in + description, prose; empty paragraph skipped.
        assert result.content == (
            "# Introduction\n"
            "\n"
            "**Login Feature** (`MCPT-002`)\n"
            "\n"
            "The system shall support login.\n"
            "\n"
            "Some prose between the work item and a heading."
        )

    async def test_pagination_params_forwarded_to_http(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """``page_size``/``page_number`` reach underlying client.get call."""
        mock_client.get.return_value = {"data": [], "meta": {"totalCount": 0}}

        await read_document(
            mock_ctx,
            project_id="proj1",
            space_id="_default",
            document_name="Doc",
            page_size=25,
            page_number=3,
        )

        _, kwargs = mock_client.get.call_args
        assert kwargs["params"]["page[size]"] == 25
        assert kwargs["params"]["page[number]"] == 3

    async def test_empty_document_returns_empty_content(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.get.return_value = {"data": [], "meta": {"totalCount": 0}}

        result = await read_document(
            mock_ctx,
            project_id="proj1",
            space_id="_default",
            document_name="Empty",
            page_size=100,
            page_number=1,
        )

        assert result.content == ""
        assert result.part_count == 0
        assert result.total_parts == 0
        assert result.has_more is False

    async def test_not_found_propagates_value_error(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """Delegation to ``read_document_parts`` surface its ValueError verbatim."""
        mock_client.get.side_effect = PolarionNotFoundError(
            "Not found", status_code=404
        )

        with pytest.raises(ValueError, match="not found"):
            await read_document(
                mock_ctx,
                project_id="proj1",
                space_id="_default",
                document_name="Missing",
                page_size=100,
                page_number=1,
            )

    # Render-rule tests: isolated via monkeypatched read_document_parts.
    async def test_workitem_with_description_renders_lead_in_plus_body(
        self, mock_ctx: MagicMock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stub_parts(
            monkeypatch,
            [
                _make_part(
                    type_="workitem",
                    title="Login Feature",
                    description="The system shall support login.",
                    work_item_id="MCPT-002",
                ),
            ],
        )

        result = await read_document(
            mock_ctx,
            project_id="p",
            space_id="s",
            document_name="d",
            page_size=100,
            page_number=1,
        )

        assert result.content == (
            "**Login Feature** (`MCPT-002`)\n\nThe system shall support login."
        )

    async def test_workitem_without_description_renders_lead_in_only(
        self, mock_ctx: MagicMock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stub_parts(
            monkeypatch,
            [
                _make_part(
                    type_="workitem",
                    title="Stub Requirement",
                    description="",
                    work_item_id="MCPT-099",
                ),
            ],
        )

        result = await read_document(
            mock_ctx,
            project_id="p",
            space_id="s",
            document_name="d",
            page_size=100,
            page_number=1,
        )

        assert result.content == "**Stub Requirement** (`MCPT-099`)"

    async def test_workitem_empty_title_and_description_renders_bare_id(
        self, mock_ctx: MagicMock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Defensive guard for sparse-data work items (rare but observed)."""
        _stub_parts(
            monkeypatch,
            [
                _make_part(
                    type_="workitem",
                    title="",
                    description="",
                    work_item_id="MCPT-7",
                ),
            ],
        )

        result = await read_document(
            mock_ctx,
            project_id="p",
            space_id="s",
            document_name="d",
            page_size=100,
            page_number=1,
        )

        assert result.content == "`MCPT-7`"

    async def test_empty_normal_parts_skipped(
        self, mock_ctx: MagicMock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Polarion empty placeholder paragraphs (polarion_3, _4, ...) drop out."""
        _stub_parts(
            monkeypatch,
            [
                _make_part(type_="heading", title="Section", level=2),
                _make_part(type_="normal", content="   "),  # whitespace-only
                _make_part(type_="normal", content=""),
                _make_part(type_="normal", content="Real content."),
            ],
        )

        result = await read_document(
            mock_ctx,
            project_id="p",
            space_id="s",
            document_name="d",
            page_size=100,
            page_number=1,
        )

        assert result.content == "## Section\n\nReal content."

    async def test_toc_emits_widget_placeholder(
        self, mock_ctx: MagicMock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stub_parts(
            monkeypatch,
            [
                _make_part(type_="heading", title="Top", level=1),
                _make_part(type_="toc", content=""),
                _make_part(type_="normal", content="After TOC."),
            ],
        )

        result = await read_document(
            mock_ctx,
            project_id="p",
            space_id="s",
            document_name="d",
            page_size=100,
            page_number=1,
        )

        assert result.content == (
            "# Top\n\n*[Table of Contents (Polarion widget)]*\n\nAfter TOC."
        )

    async def test_tof_emits_widget_placeholder(
        self, mock_ctx: MagicMock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stub_parts(
            monkeypatch,
            [
                _make_part(type_="heading", title="Top", level=1),
                _make_part(type_="tof", content=""),
                _make_part(type_="normal", content="After TOF."),
            ],
        )

        result = await read_document(
            mock_ctx,
            project_id="p",
            space_id="s",
            document_name="d",
            page_size=100,
            page_number=1,
        )

        assert result.content == (
            "# Top\n\n*[Table of Figures (Polarion widget)]*\n\nAfter TOF."
        )

    async def test_page_break_emits_thematic_break(
        self, mock_ctx: MagicMock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stub_parts(
            monkeypatch,
            [
                _make_part(type_="normal", content="Before."),
                _make_part(type_="page_break", content=""),
                _make_part(type_="normal", content="After."),
            ],
        )

        result = await read_document(
            mock_ctx,
            project_id="p",
            space_id="s",
            document_name="d",
            page_size=100,
            page_number=1,
        )

        assert result.content == "Before.\n\n---\n\nAfter."

    async def test_wikiblock_lifts_macro_name_as_info_string(
        self, mock_ctx: MagicMock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stub_parts(
            monkeypatch,
            [
                _make_part(
                    type_="wikiblock",
                    content='```\n#documentPanel(true "approved")\n```',
                ),
            ],
        )

        result = await read_document(
            mock_ctx,
            project_id="p",
            space_id="s",
            document_name="d",
            page_size=100,
            page_number=1,
        )

        assert result.content == (
            '```documentPanel\n#documentPanel(true "approved")\n```'
        )

    async def test_wikiblock_without_macro_falls_back_to_plain_fence(
        self, mock_ctx: MagicMock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Wikiblock not starting with ``#name(`` keep plain fence."""
        _stub_parts(
            monkeypatch,
            [_make_part(type_="wikiblock", content="```\njust text\n```")],
        )

        result = await read_document(
            mock_ctx,
            project_id="p",
            space_id="s",
            document_name="d",
            page_size=100,
            page_number=1,
        )

        assert result.content == "```\njust text\n```"

    async def test_empty_wikiblock_skipped(
        self, mock_ctx: MagicMock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Whitespace-only wikiblock dropped, mirror empty normal parts."""
        _stub_parts(
            monkeypatch,
            [
                _make_part(type_="heading", title="Top", level=1),
                _make_part(type_="wikiblock", content="   \n  "),
                _make_part(type_="normal", content="After block."),
            ],
        )

        result = await read_document(
            mock_ctx,
            project_id="p",
            space_id="s",
            document_name="d",
            page_size=100,
            page_number=1,
        )

        assert result.content == "# Top\n\nAfter block."

    async def test_heading_level_clamp_low(
        self, mock_ctx: MagicMock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``level=0`` (model default for non-headings) become ``#``."""
        _stub_parts(
            monkeypatch,
            [_make_part(type_="heading", title="Corrupt", level=0)],
        )

        result = await read_document(
            mock_ctx,
            project_id="p",
            space_id="s",
            document_name="d",
            page_size=100,
            page_number=1,
        )

        assert result.content == "# Corrupt"

    async def test_heading_level_clamp_high(
        self, mock_ctx: MagicMock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``level`` above 6 clamp to ``######`` — stay valid Markdown."""
        _stub_parts(
            monkeypatch,
            [_make_part(type_="heading", title="Deep", level=10)],
        )

        result = await read_document(
            mock_ctx,
            project_id="p",
            space_id="s",
            document_name="d",
            page_size=100,
            page_number=1,
        )

        assert result.content == "###### Deep"

    async def test_heading_with_outline_number_prefix(
        self, mock_ctx: MagicMock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Outline number prefixed before heading title."""
        _stub_parts(
            monkeypatch,
            [
                _make_part(
                    type_="heading", title="Purpose", level=3, outline_number="1.1"
                ),
            ],
        )

        result = await read_document(
            mock_ctx,
            project_id="p",
            space_id="s",
            document_name="d",
            page_size=100,
            page_number=1,
        )

        assert result.content == "### 1.1 Purpose"

    async def test_heading_without_outline_number_unchanged(
        self, mock_ctx: MagicMock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Headings without outline number render as before."""
        _stub_parts(
            monkeypatch,
            [_make_part(type_="heading", title="Standalone", level=2)],
        )

        result = await read_document(
            mock_ctx,
            project_id="p",
            space_id="s",
            document_name="d",
            page_size=100,
            page_number=1,
        )

        assert result.content == "## Standalone"

    async def test_newline_collapse(
        self, mock_ctx: MagicMock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Runs of 3+ blank lines from joined chunks collapse to one blank."""
        _stub_parts(
            monkeypatch,
            [
                _make_part(type_="normal", content="A\n\n\n\nB"),
                _make_part(type_="normal", content="C"),
            ],
        )

        result = await read_document(
            mock_ctx,
            project_id="p",
            space_id="s",
            document_name="d",
            page_size=100,
            page_number=1,
        )

        assert result.content == "A\n\nB\n\nC"

    async def test_pagination_metadata_propagated(
        self, mock_ctx: MagicMock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``page``/``page_size``/``total_parts``/``has_more`` echo inner page."""
        stub = AsyncMock(
            return_value=PaginatedResult[DocumentPart](
                items=[_make_part(type_="normal", content="X")],
                total_count=250,
                page=2,
                page_size=100,
                has_more=True,
            )
        )
        monkeypatch.setattr(_mod, "read_document_parts", stub)

        result = await read_document(
            mock_ctx,
            project_id="p",
            space_id="s",
            document_name="d",
            page_size=100,
            page_number=2,
        )

        assert result.part_count == 1
        assert result.total_parts == 250
        assert result.page == 2
        assert result.page_size == 100
        assert result.has_more is True


class TestReadDocumentFieldValidation:
    """Field constraints on ``read_document`` — direct calls bypass FastMCP JSON
    Schema gate, so rebuild ``TypeAdapter`` per parameter.
    """

    @staticmethod
    def _adapter_for(param_name: str) -> TypeAdapter[object]:
        hints = get_type_hints(read_document)
        sig = inspect.signature(read_document)
        field_info = sig.parameters[param_name].default
        return TypeAdapter(Annotated[hints[param_name], field_info])

    def test_page_size_rejects_above_max(self) -> None:
        with pytest.raises(ValidationError):
            self._adapter_for("page_size").validate_python(101)

    def test_page_size_rejects_zero(self) -> None:
        with pytest.raises(ValidationError):
            self._adapter_for("page_size").validate_python(0)

    def test_page_size_accepts_max(self) -> None:
        assert self._adapter_for("page_size").validate_python(100) == 100

    def test_page_number_rejects_zero(self) -> None:
        with pytest.raises(ValidationError):
            self._adapter_for("page_number").validate_python(0)

    def test_page_number_accepts_one(self) -> None:
        assert self._adapter_for("page_number").validate_python(1) == 1


class TestBuildUpdateDocumentPayload:
    """Private ``_build_update_document_payload`` helper."""

    def test_only_set_fields_appear_in_attributes(self) -> None:
        # None fields stay unserialized — JSON:API omit-preserve apply.
        payload = _build_update_document_payload(
            project_id="MyProj",
            space_id="Requirements",
            document_name="SRS",
            title="New Title",
            status=None,
            type=None,
        )

        # data is a single dict (PATCH-shape), NOT a list.
        assert payload == {
            "data": {
                "type": "documents",
                "id": "MyProj/Requirements/SRS",
                "attributes": {"title": "New Title"},
            }
        }
        assert isinstance(payload["data"], dict)

    def test_all_three_fields_serialised_when_set(self) -> None:
        payload = _build_update_document_payload(
            project_id="MyProj",
            space_id="S",
            document_name="D",
            title="T",
            status="approved",
            type="req_specification",
        )

        data = cast(dict[str, object], payload["data"])
        attributes = cast(dict[str, object], data["attributes"])
        assert attributes == {
            "title": "T",
            "status": "approved",
            "type": "req_specification",
        }

    def test_no_attributes_when_all_fields_are_none(self) -> None:
        # All-None yield no attributes key; tool reject upstream.
        payload = _build_update_document_payload(
            project_id="MyProj",
            space_id="S",
            document_name="D",
            title=None,
            status=None,
            type=None,
        )

        data = cast(dict[str, object], payload["data"])
        assert "attributes" not in data
        assert data["id"] == "MyProj/S/D"

    def test_home_page_content_omitted_when_not_passed(self) -> None:
        # Omit home_page_content_html leave body untouched.
        payload = _build_update_document_payload(
            project_id="MyProj",
            space_id="S",
            document_name="D",
            title="T",
            status="approved",
            type="generic",
        )
        body_str = repr(payload)
        assert "homePageContent" not in body_str

    def test_home_page_content_html_wrapped_verbatim(self) -> None:
        # Raw HTML pass-through — no sanitization, no markdownify.
        raw = '<p>x <span class="polarion-rte-link" data-item-id="MCPT-1">y</span></p>'
        payload = _build_update_document_payload(
            project_id="MyProj",
            space_id="S",
            document_name="D",
            title=None,
            status=None,
            type=None,
            home_page_content_html=raw,
        )

        data = cast(dict[str, object], payload["data"])
        attributes = cast(dict[str, object], data["attributes"])
        assert attributes["homePageContent"] == {"type": "text/html", "value": raw}

    def test_document_name_with_slashes_preserved_verbatim(self) -> None:
        # JSON body IDs must NOT be URL-encoded.
        payload = _build_update_document_payload(
            project_id="MyProj",
            space_id="Design",
            document_name="Folder/Sub Doc",
            title="t",
            status=None,
            type=None,
        )

        data = cast(dict[str, object], payload["data"])
        assert data["id"] == "MyProj/Design/Folder/Sub Doc"

    def test_custom_fields_inlined_in_document_patch(self) -> None:
        payload = _build_update_document_payload(
            project_id="MyProj",
            space_id="S",
            document_name="D",
            title=None,
            status=None,
            type=None,
            home_page_content_html=None,
            custom_fields={"complianceLevel": "L3", "reviewerName": "alice"},
        )
        data = cast(dict[str, object], payload["data"])
        attributes = cast(dict[str, object], data["attributes"])
        assert attributes == {"complianceLevel": "L3", "reviewerName": "alice"}

    def test_custom_fields_collision_raises_for_document_standard(self) -> None:
        # ``moduleFolder`` in document standard set — collision.
        with pytest.raises(ValueError, match="custom_fields keys collide"):
            _build_update_document_payload(
                project_id="MyProj",
                space_id="S",
                document_name="D",
                title=None,
                status=None,
                type=None,
                home_page_content_html=None,
                custom_fields={"moduleFolder": "Other"},
            )

    def test_outline_and_autosuspect_serialised_when_set(self) -> None:
        payload = _build_update_document_payload(
            project_id="MyProj",
            space_id="S",
            document_name="D",
            title=None,
            status=None,
            type=None,
            auto_suspect=True,
            uses_outline_numbering=True,
        )

        data = cast(dict[str, object], payload["data"])
        attributes = cast(dict[str, object], data["attributes"])
        assert attributes == {
            "autoSuspect": True,
            "usesOutlineNumbering": True,
        }

    def test_outline_and_autosuspect_omitted_when_none(self) -> None:
        payload = _build_update_document_payload(
            project_id="MyProj",
            space_id="S",
            document_name="D",
            title="T",
            status=None,
            type=None,
        )
        body_str = repr(payload)
        assert "autoSuspect" not in body_str
        assert "usesOutlineNumbering" not in body_str

    def test_false_autosuspect_and_outline_are_serialised(self) -> None:
        # False (unlike None) clear values server-side.
        payload = _build_update_document_payload(
            project_id="MyProj",
            space_id="S",
            document_name="D",
            title=None,
            status=None,
            type=None,
            auto_suspect=False,
            uses_outline_numbering=False,
        )

        data = cast(dict[str, object], payload["data"])
        attributes = cast(dict[str, object], data["attributes"])
        assert attributes == {
            "autoSuspect": False,
            "usesOutlineNumbering": False,
        }


class TestUpdateDocumentValidation:
    """Tool-layer validation against empty / no-op PATCHes."""

    async def test_no_fields_raises_value_error(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        with pytest.raises(ValueError, match="at least one"):
            await update_document(
                mock_ctx,
                project_id="MyProj",
                space_id="S",
                document_name="D",
                title=None,
                status=None,
                type=None,
                home_page_content_html=None,
                auto_suspect=None,
                uses_outline_numbering=None,
                custom_fields=None,
                workflow_action=None,
                dry_run=True,
                rendering_layout_types=None,
            )
        mock_client.patch.assert_not_called()

    async def test_workflow_action_alone_raises_value_error(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        with pytest.raises(ValueError, match="workflow_action alone"):
            await update_document(
                mock_ctx,
                project_id="MyProj",
                space_id="S",
                document_name="D",
                title=None,
                status=None,
                type=None,
                home_page_content_html=None,
                auto_suspect=None,
                uses_outline_numbering=None,
                custom_fields=None,
                workflow_action="approve",
                dry_run=True,
                rendering_layout_types=None,
            )
        mock_client.patch.assert_not_called()

    async def test_custom_fields_unresolvable_type_raises_runtime_error(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        # Doc exists but no type attr: cannot key schema guard, so write
        # refused rather than validated against empty "" schema.
        mock_client.get.return_value = {"data": {"attributes": {"title": "D"}}}
        with pytest.raises(RuntimeError, match="no resolvable type"):
            await update_document(
                mock_ctx,
                project_id="MyProj",
                space_id="S",
                document_name="D",
                title=None,
                status=None,
                type=None,
                home_page_content_html=None,
                custom_fields={"documentVersion": "0.2"},
                workflow_action=None,
                dry_run=True,
                rendering_layout_types=None,
            )
        mock_client.patch.assert_not_called()

    async def test_workflow_action_with_status_passes(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        # workflow_action paired with at least one attribute = OK.
        # status guard resolve doc type first; enum probe then defer (no ids).
        mock_client.get.return_value = _doc_type_get_response("generic")
        result = await update_document(
            mock_ctx,
            project_id="MyProj",
            space_id="S",
            document_name="D",
            title=None,
            status="approved",
            type=None,
            home_page_content_html=None,
            custom_fields=None,
            workflow_action="approve",
            dry_run=True,
            rendering_layout_types=None,
        )
        assert result.dry_run is True

    async def test_custom_fields_alone_satisfies_at_least_one_check(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        # custom_fields count as body field; type sample know the key.
        mock_client.get.return_value = {
            "data": {"attributes": {"title": "D", "type": "generic"}}
        }
        _cache_mod.store_document_type_custom_keys(
            "MyProj", "generic", frozenset({"documentVersion"})
        )
        result = await update_document(
            mock_ctx,
            project_id="MyProj",
            space_id="S",
            document_name="D",
            title=None,
            status=None,
            type=None,
            home_page_content_html=None,
            custom_fields={"documentVersion": "0.2"},
            workflow_action=None,
            dry_run=True,
            rendering_layout_types=None,
        )
        assert result.dry_run is True

    async def test_workflow_action_with_custom_fields_passes(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        # workflow_action + custom_fields-only satisfy body-field check.
        mock_client.get.return_value = {
            "data": {"attributes": {"title": "D", "type": "generic"}}
        }
        _cache_mod.store_document_type_custom_keys(
            "MyProj", "generic", frozenset({"documentVersion"})
        )
        result = await update_document(
            mock_ctx,
            project_id="MyProj",
            space_id="S",
            document_name="D",
            title=None,
            status=None,
            type=None,
            home_page_content_html=None,
            custom_fields={"documentVersion": "0.2"},
            workflow_action="approve",
            dry_run=True,
            rendering_layout_types=None,
        )
        assert result.dry_run is True

    async def test_workflow_action_with_home_page_content_html_passes(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """workflow_action + home_page_content_html-only is OK.

        home_page_content_html count as required attribute — body-field
        check must not regress to title/status/type/customs only.
        """
        result = await update_document(
            mock_ctx,
            project_id="MyProj",
            space_id="S",
            document_name="D",
            title=None,
            status=None,
            type=None,
            home_page_content_html='<p id="b1">new body</p>',
            custom_fields=None,
            workflow_action="approve",
            dry_run=True,
            rendering_layout_types=None,
        )
        assert result.dry_run is True
        # Payload carry both body and workflow query param.
        assert result.payload_preview is not None
        item = cast(dict[str, object], result.payload_preview["data"])
        attributes = cast(dict[str, object], item["attributes"])
        assert attributes["homePageContent"] == {
            "type": "text/html",
            "value": '<p id="b1">new body</p>',
        }

    async def test_custom_fields_collision_raises(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        with pytest.raises(ValueError, match="custom_fields keys collide"):
            await update_document(
                mock_ctx,
                project_id="MyProj",
                space_id="S",
                document_name="D",
                title="t",
                status=None,
                type=None,
                home_page_content_html=None,
                custom_fields={"title": "y"},
                workflow_action=None,
                dry_run=True,
                rendering_layout_types=None,
            )
        mock_client.patch.assert_not_called()

    async def test_custom_fields_home_page_content_collision_raises(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """`homePageContent` collision raise — allow via custom_fields would
        bypass explicit parameter and its empty-string guard.
        """
        with pytest.raises(ValueError, match="custom_fields keys collide"):
            await update_document(
                mock_ctx,
                project_id="MyProj",
                space_id="S",
                document_name="D",
                title="t",
                status=None,
                type=None,
                home_page_content_html=None,
                custom_fields={
                    "homePageContent": {
                        "type": "text/html",
                        "value": "<p>sneak</p>",
                    }
                },
                workflow_action=None,
                dry_run=True,
                rendering_layout_types=None,
            )
        mock_client.patch.assert_not_called()


class TestUpdateDocumentDryRun:
    """``update_document`` with ``dry_run=True``."""

    async def test_dry_run_returns_payload_without_calling_patch(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        result = await update_document(
            mock_ctx,
            project_id="MyProj",
            space_id="Requirements",
            document_name="SRS",
            title="New Title",
            status=None,
            type=None,
            home_page_content_html=None,
            auto_suspect=None,
            uses_outline_numbering=None,
            custom_fields=None,
            workflow_action=None,
            dry_run=True,
            rendering_layout_types=None,
        )

        mock_client.patch.assert_not_called()
        assert isinstance(result, DocumentUpdateResult)
        assert result.updated is False
        assert result.dry_run is True
        assert result.payload_preview is not None
        data = cast(dict[str, object], result.payload_preview["data"])
        assert data["type"] == "documents"
        attributes = cast(dict[str, object], data["attributes"])
        assert attributes == {"title": "New Title"}


class TestUpdateDocumentHappyPath:
    """Successful ``update_document`` call."""

    async def test_returns_updated_true_on_204(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.patch.return_value = {}

        result = await update_document(
            mock_ctx,
            project_id="MyProj",
            space_id="Requirements",
            document_name="SRS",
            title="New Title",
            status=None,
            type=None,
            home_page_content_html=None,
            custom_fields=None,
            workflow_action=None,
            dry_run=False,
            rendering_layout_types=None,
        )

        assert isinstance(result, DocumentUpdateResult)
        assert result.updated is True
        assert result.dry_run is False
        assert result.payload_preview is None

    async def test_patch_called_with_correct_path_and_body(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.patch.return_value = {}

        await update_document(
            mock_ctx,
            project_id="MyProj",
            space_id="Requirements",
            document_name="My Doc",
            title="T",
            status=None,
            type=None,
            home_page_content_html=None,
            auto_suspect=None,
            uses_outline_numbering=None,
            custom_fields=None,
            workflow_action=None,
            dry_run=False,
            rendering_layout_types=None,
        )

        args, kwargs = mock_client.patch.call_args
        expected_path = "/projects/MyProj/spaces/Requirements/documents/My%20Doc"
        assert args == (expected_path,)
        body = kwargs["json"]
        assert isinstance(body["data"], dict)
        assert body["data"]["id"] == "MyProj/Requirements/My Doc"
        assert body["data"]["attributes"] == {"title": "T"}

    async def test_workflow_action_appended_as_query_param(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.patch.return_value = {}
        mock_client.get.return_value = _doc_type_get_response("generic")

        await update_document(
            mock_ctx,
            project_id="MyProj",
            space_id="S",
            document_name="D",
            title=None,
            status="approved",
            type=None,
            home_page_content_html=None,
            custom_fields=None,
            workflow_action="approve",
            dry_run=False,
            rendering_layout_types=None,
        )

        args, _ = mock_client.patch.call_args
        path = args[0]
        assert path.startswith("/projects/MyProj/spaces/S/documents/D")
        assert "workflowAction=approve" in path

    async def test_home_page_content_html_is_sent_verbatim(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """home_page_content_html pass through, no sanitization."""
        mock_client.patch.return_value = {}

        raw = (
            '<p id="b1">Body with <span class="polarion-rte-link" '
            'data-item-id="MCPT-1">link</span></p>'
        )
        await update_document(
            mock_ctx,
            project_id="MyProj",
            space_id="S",
            document_name="D",
            title=None,
            status=None,
            type=None,
            home_page_content_html=raw,
            auto_suspect=None,
            uses_outline_numbering=None,
            custom_fields=None,
            workflow_action=None,
            dry_run=False,
            rendering_layout_types=None,
        )

        _, kwargs = mock_client.patch.call_args
        attributes = kwargs["json"]["data"]["attributes"]
        assert attributes["homePageContent"] == {"type": "text/html", "value": raw}
        # Nothing else slipped in.
        assert set(attributes.keys()) == {"homePageContent"}

    async def test_home_page_content_html_omitted_when_not_passed(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """Omit-preserve: no homePageContent in body when not passed."""
        mock_client.patch.return_value = {}

        await update_document(
            mock_ctx,
            project_id="MyProj",
            space_id="S",
            document_name="D",
            title="T",
            status="approved",
            type="generic",
            home_page_content_html=None,
            custom_fields=None,
            workflow_action=None,
            dry_run=False,
            rendering_layout_types=None,
        )

        _, kwargs = mock_client.patch.call_args
        body_str = repr(kwargs["json"])
        assert "homePageContent" not in body_str

    async def test_home_page_content_html_empty_string_raises(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """Empty string rejected at tool layer (body-wipe guard)."""
        with pytest.raises(ValueError, match="would wipe"):
            await update_document(
                mock_ctx,
                project_id="MyProj",
                space_id="S",
                document_name="D",
                title=None,
                status=None,
                type=None,
                home_page_content_html="",
                custom_fields=None,
                workflow_action=None,
                dry_run=False,
                rendering_layout_types=None,
            )
        mock_client.patch.assert_not_called()

    @pytest.mark.parametrize("whitespace", ["   ", "\n", "\t", "\n\n  \t"])
    async def test_home_page_content_html_whitespace_raises(
        self,
        mock_ctx: MagicMock,
        mock_client: AsyncMock,
        whitespace: str,
    ) -> None:
        """Whitespace-only strings strip to '' server-side — reject too."""
        with pytest.raises(ValueError, match="would wipe"):
            await update_document(
                mock_ctx,
                project_id="MyProj",
                space_id="S",
                document_name="D",
                title=None,
                status=None,
                type=None,
                home_page_content_html=whitespace,
                custom_fields=None,
                workflow_action=None,
                dry_run=False,
                rendering_layout_types=None,
            )
        mock_client.patch.assert_not_called()

    async def test_home_page_content_html_alone_passes_has_attrs_guard(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """home_page_content_html alone count as body field."""
        result = await update_document(
            mock_ctx,
            project_id="MyProj",
            space_id="S",
            document_name="D",
            title=None,
            status=None,
            type=None,
            home_page_content_html='<p id="b1">x</p>',
            custom_fields=None,
            workflow_action=None,
            dry_run=True,
            rendering_layout_types=None,
        )
        assert result.dry_run is True

    async def test_outline_param_alone_passes_has_attrs_guard(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """Outline/suspect param alone satisfy has_attrs guard."""
        result = await update_document(
            mock_ctx,
            project_id="MyProj",
            space_id="S",
            document_name="D",
            title=None,
            status=None,
            type=None,
            home_page_content_html=None,
            auto_suspect=None,
            uses_outline_numbering=True,
            custom_fields=None,
            workflow_action=None,
            dry_run=True,
            rendering_layout_types=None,
        )
        assert result.dry_run is True
        data = cast(dict[str, object], result.payload_preview["data"])  # type: ignore[index]
        attributes = cast(dict[str, object], data["attributes"])
        assert attributes == {"usesOutlineNumbering": True}

    async def test_explicit_empty_title_is_serialized(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        # title="" (unlike None) sent in attributes — clear it server-side.
        mock_client.patch.return_value = {}

        await update_document(
            mock_ctx,
            project_id="MyProj",
            space_id="S",
            document_name="D",
            title="",
            status=None,
            type=None,
            home_page_content_html=None,
            auto_suspect=None,
            uses_outline_numbering=None,
            custom_fields=None,
            workflow_action=None,
            dry_run=False,
            rendering_layout_types=None,
        )

        _, kwargs = mock_client.patch.call_args
        attributes = kwargs["json"]["data"]["attributes"]
        assert attributes == {"title": ""}

    async def test_path_url_encodes_special_chars_in_space_id(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.patch.return_value = {}

        await update_document(
            mock_ctx,
            project_id="MyProj",
            space_id="My Space",
            document_name="D",
            title="t",
            status=None,
            type=None,
            home_page_content_html=None,
            custom_fields=None,
            workflow_action=None,
            dry_run=False,
            rendering_layout_types=None,
        )

        args, _ = mock_client.patch.call_args
        assert args == ("/projects/MyProj/spaces/My%20Space/documents/D",)

    async def test_workflow_action_url_encoded_when_special(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        # Action IDs with reserved chars must be URL-encoded.
        mock_client.patch.return_value = {}
        mock_client.get.return_value = _doc_type_get_response("generic")

        await update_document(
            mock_ctx,
            project_id="MyProj",
            space_id="S",
            document_name="D",
            title=None,
            status="approved",
            type=None,
            home_page_content_html=None,
            custom_fields=None,
            workflow_action="needs review",
            dry_run=False,
            rendering_layout_types=None,
        )

        args, _ = mock_client.patch.call_args
        path = args[0]
        # Space encode to "+" or "%20"; Polarion accept either.
        assert "workflowAction=needs+review" in path or (
            "workflowAction=needs%20review" in path
        )


class TestUpdateDocumentErrorMapping:
    """Domain exceptions mapped at tool layer."""

    async def test_401_raises_permission_error(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.patch.side_effect = PolarionAuthError("auth", status_code=401)

        with pytest.raises(PermissionError):
            await update_document(
                mock_ctx,
                project_id="MyProj",
                space_id="S",
                document_name="D",
                title="t",
                status=None,
                type=None,
                home_page_content_html=None,
                custom_fields=None,
                workflow_action=None,
                dry_run=False,
                rendering_layout_types=None,
            )

    async def test_403_on_type_lookup_carries_server_detail(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        # custom_fields path resolve document type first -- that GET own 403.
        mock_client.get.side_effect = PolarionAuthError(
            "type lookup blocked", status_code=403
        )

        with pytest.raises(PermissionError, match="type lookup blocked"):
            await update_document(
                mock_ctx,
                project_id="MyProj",
                space_id="S",
                document_name="D",
                title=None,
                status=None,
                type=None,
                home_page_content_html=None,
                custom_fields={"version": "1.0"},
                workflow_action=None,
                dry_run=False,
                rendering_layout_types=None,
            )

    async def test_403_names_document_status(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.patch.side_effect = PolarionAuthError(
            "no permission to modify Document", status_code=403
        )
        mock_client.get.return_value = {"data": {"attributes": {"status": "reviewed"}}}

        with pytest.raises(PermissionError) as excinfo:
            await update_document(
                mock_ctx,
                project_id="MyProj",
                space_id="S",
                document_name="D",
                title="t",
                status=None,
                type=None,
                home_page_content_html=None,
                custom_fields=None,
                workflow_action=None,
                dry_run=False,
                rendering_layout_types=None,
            )

        message = str(excinfo.value)
        assert "no permission to modify Document" in message
        assert "'S/D' status is 'reviewed'" in message

    async def test_404_raises_value_error_with_doc_in_message(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.patch.side_effect = PolarionNotFoundError(
            "not found", status_code=404
        )

        with pytest.raises(ValueError, match="ghost-document") as exc_info:
            await update_document(
                mock_ctx,
                project_id="MyProj",
                space_id="ghost-space",
                document_name="ghost-document",
                title="t",
                status=None,
                type=None,
                home_page_content_html=None,
                custom_fields=None,
                workflow_action=None,
                dry_run=False,
                rendering_layout_types=None,
            )
        assert "ghost-space" in str(exc_info.value)

    async def test_other_error_raises_runtime_error(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.patch.side_effect = PolarionError("boom", status_code=500)

        with pytest.raises(RuntimeError, match="boom"):
            await update_document(
                mock_ctx,
                project_id="MyProj",
                space_id="S",
                document_name="D",
                title="t",
                status=None,
                type=None,
                home_page_content_html=None,
                custom_fields=None,
                workflow_action=None,
                dry_run=False,
                rendering_layout_types=None,
            )


class TestUpdateDocumentFieldValidation:
    """``min_length=1`` constraints on required path parameters."""

    @staticmethod
    def _adapter_for(param_name: str) -> TypeAdapter[object]:
        hints = get_type_hints(update_document)
        sig = inspect.signature(update_document)
        field_info = sig.parameters[param_name].default
        return TypeAdapter(Annotated[hints[param_name], field_info])

    def test_space_id_rejects_empty_string(self) -> None:
        with pytest.raises(ValidationError):
            self._adapter_for("space_id").validate_python("")

    def test_document_name_rejects_empty_string(self) -> None:
        with pytest.raises(ValidationError):
            self._adapter_for("document_name").validate_python("")

    def test_optional_metadata_fields_accept_none(self) -> None:
        for name in ("title", "status", "type", "workflow_action"):
            assert self._adapter_for(name).validate_python(None) is None

    def test_home_page_content_html_rejects_overlong_input(self) -> None:
        """``max_length=MAX_BODY_HTML_LEN`` defend against runaway HTML."""
        adapter = self._adapter_for("home_page_content_html")
        assert adapter.validate_python("<p>ok</p>") == "<p>ok</p>"
        with pytest.raises(ValidationError):
            adapter.validate_python("x" * (2_000_000 + 1))


class TestUpdateDocumentPitfallDocumentation:
    """Lock macro-div pitfall into ``update_document.__doc__`` — reproduced on
    live testdrive server, user-facing (other MCP hosts never load AGENTS.md).
    Anchorless-block pitfall intentionally absent: ids now auto-stamped.
    """

    def test_docstring_warns_about_macro_div_module_relationship_gap(self) -> None:
        """Macro <div> reference via update_document leave module unset."""
        document = update_document.__doc__ or ""
        assert "polarion_wiki macro" in document, (
            "update_document docstring must mention the polarion_wiki macro pitfall"
        )
        assert "module" in document, (
            "update_document docstring must surface that the work item's module "
            "relationship stays unset after a macro <div> injection"
        )

    def test_docstring_directs_get_before_update(self) -> None:
        """Partial-PATCH semantics demand observing current state first."""
        document = update_document.__doc__ or ""
        assert "get_document" in document, (
            "update_document docstring must direct callers to read the "
            "document before patching it"
        )
        assert "BEFORE" in document, (
            "update_document docstring must state the read happens BEFORE the update"
        )


class TestBuildCreateDocumentPayload:
    """Private ``_build_create_document_payload`` helper."""

    def test_minimal_payload_has_only_required_attrs(self) -> None:
        payload = _build_create_document_payload(
            document_name="MySpec",
            title="My Spec",
            type="req_specification",
            home_page_content_html="",
            status=None,
        )

        assert payload == {
            "data": [
                {
                    "type": "documents",
                    "attributes": {
                        "moduleName": "MySpec",
                        "title": "My Spec",
                        "type": "req_specification",
                    },
                }
            ]
        }
        item = cast(list[dict[str, object]], payload["data"])[0]
        attributes = cast(dict[str, object], item["attributes"])
        assert "status" not in attributes
        assert "homePageContent" not in attributes

    def test_status_attached_when_set(self) -> None:
        payload = _build_create_document_payload(
            document_name="MySpec",
            title="t",
            type="generic",
            home_page_content_html="",
            status="draft",
        )

        item = cast(list[dict[str, object]], payload["data"])[0]
        attributes = cast(dict[str, object], item["attributes"])
        assert attributes["status"] == "draft"

    def test_home_page_content_wrapped_as_html_block(self) -> None:
        payload = _build_create_document_payload(
            document_name="MySpec",
            title="t",
            type="generic",
            home_page_content_html="<p>Hi</p>",
            status=None,
        )

        item = cast(list[dict[str, object]], payload["data"])[0]
        attributes = cast(dict[str, object], item["attributes"])
        assert attributes["homePageContent"] == {
            "type": "text/html",
            "value": "<p>Hi</p>",
        }

    def test_skips_none_status_and_empty_body(self) -> None:
        payload = _build_create_document_payload(
            document_name="MySpec",
            title="t",
            type="generic",
            home_page_content_html="",
            status=None,
        )

        item = cast(list[dict[str, object]], payload["data"])[0]
        attributes = cast(dict[str, object], item["attributes"])
        assert set(attributes.keys()) == {"moduleName", "title", "type"}

    def test_custom_fields_inlined_alongside_standard_attrs(self) -> None:
        payload = _build_create_document_payload(
            document_name="MySpec",
            title="t",
            type="generic",
            home_page_content_html="",
            status=None,
            custom_fields={"projectOwner": "alice", "phase": "design"},
        )

        item = cast(list[dict[str, object]], payload["data"])[0]
        attributes = cast(dict[str, object], item["attributes"])
        assert attributes["projectOwner"] == "alice"
        assert attributes["phase"] == "design"

    def test_custom_fields_collision_with_standard_attr_raises(self) -> None:
        with pytest.raises(ValueError, match="title"):
            _build_create_document_payload(
                document_name="MySpec",
                title="t",
                type="generic",
                home_page_content_html="",
                status=None,
                custom_fields={"title": "duplicate"},
            )

    def test_outline_and_autosuspect_attached_when_set(self) -> None:
        payload = _build_create_document_payload(
            document_name="MySpec",
            title="t",
            type="generic",
            home_page_content_html="",
            status=None,
            auto_suspect=True,
            uses_outline_numbering=True,
        )

        item = cast(list[dict[str, object]], payload["data"])[0]
        attributes = cast(dict[str, object], item["attributes"])
        assert attributes["autoSuspect"] is True
        assert attributes["usesOutlineNumbering"] is True

    def test_outline_and_autosuspect_omitted_when_none(self) -> None:
        payload = _build_create_document_payload(
            document_name="MySpec",
            title="t",
            type="generic",
            home_page_content_html="",
            status=None,
        )

        item = cast(list[dict[str, object]], payload["data"])[0]
        attributes = cast(dict[str, object], item["attributes"])
        assert set(attributes.keys()) == {"moduleName", "title", "type"}

    def test_false_autosuspect_and_outline_serialised(self) -> None:
        payload = _build_create_document_payload(
            document_name="MySpec",
            title="t",
            type="generic",
            home_page_content_html="",
            status=None,
            auto_suspect=False,
            uses_outline_numbering=False,
        )

        item = cast(list[dict[str, object]], payload["data"])[0]
        attributes = cast(dict[str, object], item["attributes"])
        assert attributes["autoSuspect"] is False
        assert attributes["usesOutlineNumbering"] is False


class TestCreateDocumentDryRun:
    """``create_document`` with ``dry_run=True``."""

    async def test_dry_run_returns_payload_without_calling_post(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        result = await create_document(
            mock_ctx,
            project_id="MyProj",
            space_id="_default",
            document_name="MySpec",
            title="Dry test",
            type="req_specification",
            status=None,
            home_page_content=None,
            auto_suspect=None,
            uses_outline_numbering=None,
            custom_fields=None,
            dry_run=True,
            rendering_layout_types=None,
        )

        mock_client.post.assert_not_called()
        assert isinstance(result, DocumentCreateResult)
        assert result.dry_run is True
        assert result.created is False
        assert result.document_name is None
        assert result.payload_preview is not None
        assert isinstance(result.payload_preview, dict)
        item = cast(list[dict[str, object]], result.payload_preview["data"])[0]
        attributes = cast(dict[str, object], item["attributes"])
        assert attributes == {
            "moduleName": "MySpec",
            "title": "Dry test",
            "type": "req_specification",
        }


class TestCreateDocumentHappyPath:
    """Successful ``create_document`` call."""

    async def test_returns_document_name_on_201(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.post.return_value = {
            "data": [
                {
                    "type": "documents",
                    "id": "MyProj/_default/MySpec",
                    "links": {"self": "..."},
                }
            ]
        }

        result = await create_document(
            mock_ctx,
            project_id="MyProj",
            space_id="_default",
            document_name="MySpec",
            title="Real",
            type="req_specification",
            status=None,
            home_page_content=None,
            custom_fields=None,
            dry_run=False,
            rendering_layout_types=None,
        )

        assert isinstance(result, DocumentCreateResult)
        assert result.created is True
        assert result.dry_run is False
        assert result.document_name == "MySpec"
        assert result.payload_preview is None

    async def test_post_called_with_correct_path_and_body(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.post.return_value = {
            "data": [{"type": "documents", "id": "MyProj/_default/MySpec"}]
        }

        await create_document(
            mock_ctx,
            project_id="MyProj",
            space_id="_default",
            document_name="MySpec",
            title="t",
            type="req_specification",
            status="draft",
            home_page_content=None,
            custom_fields=None,
            dry_run=False,
            rendering_layout_types=None,
        )

        args, kwargs = mock_client.post.call_args
        assert args == ("/projects/MyProj/spaces/_default/documents",)
        body = kwargs["json"]
        item = body["data"][0]
        assert item["type"] == "documents"
        assert item["attributes"]["moduleName"] == "MySpec"
        assert item["attributes"]["title"] == "t"
        assert item["attributes"]["type"] == "req_specification"
        assert item["attributes"]["status"] == "draft"

    async def test_path_url_encodes_special_chars(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.post.return_value = {
            "data": [{"type": "documents", "id": "Proj With Space/My Space/MySpec"}]
        }

        await create_document(
            mock_ctx,
            project_id="Proj With Space",
            space_id="My Space",
            document_name="MySpec",
            title="t",
            type="generic",
            status=None,
            home_page_content=None,
            custom_fields=None,
            dry_run=False,
            rendering_layout_types=None,
        )

        args, _ = mock_client.post.call_args
        assert args == ("/projects/Proj%20With%20Space/spaces/My%20Space/documents",)

    async def test_home_page_content_markdown_converted_and_sanitized(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.post.return_value = {
            "data": [{"type": "documents", "id": "MyProj/_default/MySpec"}]
        }

        await create_document(
            mock_ctx,
            project_id="MyProj",
            space_id="_default",
            document_name="MySpec",
            title="t",
            type="generic",
            status=None,
            home_page_content="**bold** [link](https://example.com)",
            custom_fields=None,
            dry_run=False,
            rendering_layout_types=None,
        )

        _, kwargs = mock_client.post.call_args
        body = kwargs["json"]["data"][0]["attributes"]["homePageContent"]
        assert body["type"] == "text/html"
        assert "<strong>bold</strong>" in body["value"]
        assert 'href="https://example.com"' in body["value"]

    async def test_home_page_content_table_and_caption_polarionified(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.post.return_value = {
            "data": [{"type": "documents", "id": "MyProj/_default/MySpec"}]
        }

        await create_document(
            mock_ctx,
            project_id="MyProj",
            space_id="_default",
            document_name="MySpec",
            title="t",
            type="generic",
            status=None,
            home_page_content="| a |\n| --- |\n| 1 |\n\nTable: légende\n",
            custom_fields=None,
            dry_run=False,
            rendering_layout_types=None,
        )

        _, kwargs = mock_client.post.call_args
        value = kwargs["json"]["data"][0]["attributes"]["homePageContent"]["value"]
        assert 'class="polarion-Document-table"' in value
        assert 'data-sequence="Table"' in value
        soup = BeautifulSoup(value, "html.parser")
        caption = soup.find("p", class_="polarion-rte-caption-paragraph")
        assert caption is not None
        table = soup.find("table")
        assert table is not None
        # Stamping run after polarionify — both new blocks anchored.
        assert str(caption.get("id", "")).strip()
        assert str(table.get("id", "")).strip()

    async def test_home_page_content_stamps_unique_block_ids(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """Every block-level element from target set get unique
        ``polarion_mcp_N`` id; headings intentionally left bare so
        Polarion can rewrite them to macro form on save.
        """
        mock_client.post.return_value = {
            "data": [{"type": "documents", "id": "MyProj/_default/MySpec"}]
        }

        await create_document(
            mock_ctx,
            project_id="MyProj",
            space_id="_default",
            document_name="MySpec",
            title="t",
            type="generic",
            status=None,
            home_page_content="# H\n\npara1\n\n* item\n\npara2",
            custom_fields=None,
            dry_run=False,
            rendering_layout_types=None,
        )

        _, kwargs = mock_client.post.call_args
        body_html = kwargs["json"]["data"][0]["attributes"]["homePageContent"]["value"]
        assert '<p id="polarion_mcp_0">' in body_html
        assert '<ul id="polarion_mcp_1">' in body_html
        assert '<p id="polarion_mcp_2">' in body_html
        assert "<h1>" in body_html
        assert "<h1 id=" not in body_html

    async def test_defensive_guard_raises_when_stamp_leaves_anchorless(
        self,
        mock_ctx: MagicMock,
        mock_client: AsyncMock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """stamp_block_ids regression leaving block anchorless caught by
        trailing first_anchorless_block guard before POST.
        """
        monkeypatch.setattr(_mod, "stamp_block_ids", lambda html: html)
        with pytest.raises(RuntimeError, match="anchorless block"):
            await create_document(
                mock_ctx,
                project_id="MyProj",
                space_id="_default",
                document_name="MySpec",
                title="t",
                type="generic",
                status=None,
                home_page_content="plain para",
                custom_fields=None,
                dry_run=False,
                rendering_layout_types=None,
            )
        mock_client.post.assert_not_called()

    async def test_home_page_content_strips_dangerous_link_schemes(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.post.return_value = {
            "data": [{"type": "documents", "id": "MyProj/_default/MySpec"}]
        }

        await create_document(
            mock_ctx,
            project_id="MyProj",
            space_id="_default",
            document_name="MySpec",
            title="t",
            type="generic",
            status=None,
            home_page_content="[click](javascript:alert(1))",
            custom_fields=None,
            dry_run=False,
            rendering_layout_types=None,
        )

        _, kwargs = mock_client.post.call_args
        body_html = kwargs["json"]["data"][0]["attributes"]["homePageContent"]["value"]
        assert 'href="javascript:' not in body_html
        assert "href='javascript:" not in body_html

    async def test_document_name_with_slashes_extracted_correctly(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """``split_module_id`` preserve slashes in document_name segment."""
        mock_client.post.return_value = {
            "data": [{"type": "documents", "id": "MyProj/_default/Folder/Sub/Doc"}]
        }

        result = await create_document(
            mock_ctx,
            project_id="MyProj",
            space_id="_default",
            document_name="Folder/Sub/Doc",
            title="t",
            type="generic",
            status=None,
            home_page_content=None,
            custom_fields=None,
            dry_run=False,
            rendering_layout_types=None,
        )

        assert result.document_name == "Folder/Sub/Doc"

    async def test_invalidates_documents_cache_on_success(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """``create_document`` drop project docs cache entry on 201."""
        _cache_mod.store_cached_documents("MyProj", [("_default", "OldDoc")])
        mock_client.post.return_value = {
            "data": [{"type": "documents", "id": "MyProj/_default/MySpec"}]
        }

        await create_document(
            mock_ctx,
            project_id="MyProj",
            space_id="_default",
            document_name="MySpec",
            title="t",
            type="generic",
            status=None,
            home_page_content=None,
            custom_fields=None,
            dry_run=False,
            rendering_layout_types=None,
        )

        assert _cache_mod.get_cached_documents("MyProj") is None

    async def test_does_not_invalidate_cache_on_failure(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """Cache preserved when POST raise — no half-state change."""
        _cache_mod.store_cached_documents("MyProj", [("_default", "OldDoc")])
        mock_client.post.side_effect = PolarionError("boom", status_code=500)

        with pytest.raises(RuntimeError):
            await create_document(
                mock_ctx,
                project_id="MyProj",
                space_id="_default",
                document_name="MySpec",
                title="t",
                type="generic",
                status=None,
                home_page_content=None,
                custom_fields=None,
                dry_run=False,
                rendering_layout_types=None,
            )

        cached = _cache_mod.get_cached_documents("MyProj")
        assert cached == [("_default", "OldDoc")]
        _cache_mod.invalidate_documents_cache("MyProj")


class TestCreateDocumentErrorMapping:
    """Domain exceptions mapped at tool layer."""

    async def test_401_raises_permission_error(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.post.side_effect = PolarionAuthError("auth", status_code=401)

        with pytest.raises(PermissionError):
            await create_document(
                mock_ctx,
                project_id="MyProj",
                space_id="_default",
                document_name="MySpec",
                title="t",
                type="generic",
                status=None,
                home_page_content=None,
                custom_fields=None,
                dry_run=False,
                rendering_layout_types=None,
            )

    async def test_404_raises_value_error_mentioning_project_and_space(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.post.side_effect = PolarionNotFoundError(
            "not found", status_code=404
        )

        with pytest.raises(ValueError, match="space") as exc_info:
            await create_document(
                mock_ctx,
                project_id="ghost",
                space_id="ghost_space",
                document_name="MySpec",
                title="t",
                type="generic",
                status=None,
                home_page_content=None,
                custom_fields=None,
                dry_run=False,
                rendering_layout_types=None,
            )
        assert "ghost" in str(exc_info.value)
        assert "ghost_space" in str(exc_info.value)

    async def test_other_error_raises_runtime_error(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.post.side_effect = PolarionError("conflict", status_code=409)

        with pytest.raises(RuntimeError, match="conflict"):
            await create_document(
                mock_ctx,
                project_id="MyProj",
                space_id="_default",
                document_name="MySpec",
                title="t",
                type="generic",
                status=None,
                home_page_content=None,
                custom_fields=None,
                dry_run=False,
                rendering_layout_types=None,
            )


class TestCreateDocumentResponseParsing:
    """Unexpected 2xx response shapes from Polarion."""

    async def test_empty_data_array_raises_runtime_error(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.post.return_value = {"data": []}

        with pytest.raises(RuntimeError, match="no document name"):
            await create_document(
                mock_ctx,
                project_id="MyProj",
                space_id="_default",
                document_name="MySpec",
                title="t",
                type="generic",
                status=None,
                home_page_content=None,
                custom_fields=None,
                dry_run=False,
                rendering_layout_types=None,
            )

    async def test_data_not_a_list_raises_runtime_error(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.post.return_value = {"data": {"id": "MyProj/_default/MySpec"}}

        with pytest.raises(RuntimeError, match="no document name"):
            await create_document(
                mock_ctx,
                project_id="MyProj",
                space_id="_default",
                document_name="MySpec",
                title="t",
                type="generic",
                status=None,
                home_page_content=None,
                custom_fields=None,
                dry_run=False,
                rendering_layout_types=None,
            )

    async def test_two_segment_id_raises_runtime_error(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """``split_module_id`` return ``('','')`` for under-3-segment IDs."""
        mock_client.post.return_value = {
            "data": [{"type": "documents", "id": "MyProj/MySpec"}]
        }

        with pytest.raises(RuntimeError, match="no document name"):
            await create_document(
                mock_ctx,
                project_id="MyProj",
                space_id="_default",
                document_name="MySpec",
                title="t",
                type="generic",
                status=None,
                home_page_content=None,
                custom_fields=None,
                dry_run=False,
                rendering_layout_types=None,
            )


class TestCreateDocumentFieldValidation:
    """``min_length``/``max_length`` constraints on parameters."""

    @staticmethod
    def _adapter_for(param_name: str) -> TypeAdapter[object]:
        hints = get_type_hints(create_document)
        sig = inspect.signature(create_document)
        field_info = sig.parameters[param_name].default
        return TypeAdapter(Annotated[hints[param_name], field_info])

    def test_project_id_rejects_empty_string(self) -> None:
        with pytest.raises(ValidationError):
            self._adapter_for("project_id").validate_python("")

    def test_space_id_rejects_empty_string(self) -> None:
        with pytest.raises(ValidationError):
            self._adapter_for("space_id").validate_python("")

    def test_document_name_rejects_empty_string(self) -> None:
        with pytest.raises(ValidationError):
            self._adapter_for("document_name").validate_python("")

    def test_document_name_accepts_non_empty(self) -> None:
        assert self._adapter_for("document_name").validate_python("MySpec") == "MySpec"

    def test_title_rejects_empty_string(self) -> None:
        with pytest.raises(ValidationError):
            self._adapter_for("title").validate_python("")

    def test_type_rejects_empty_string(self) -> None:
        with pytest.raises(ValidationError):
            self._adapter_for("type").validate_python("")

    def test_home_page_content_rejects_overlong_input(self) -> None:
        adapter = self._adapter_for("home_page_content")
        assert adapter.validate_python("hello") == "hello"
        with pytest.raises(ValidationError):
            adapter.validate_python("x" * (2_000_000 + 1))


class TestCreateDocumentRegistration:
    """Tool must be registered on FastMCP server instance."""

    async def test_create_document_tool_registered(self) -> None:
        tools = await mcp.list_tools()
        assert any(tool.name == "create_document" for tool in tools)


class TestCreateDocumentDocstringGuidance:
    """Lock load-bearing steers into public docstring.

    Enum values (standard and custom-field) tool-guarded, so no
    enum-resolution steer needed; uniqueness is not.
    """

    def test_docstring_mentions_document_name_uniqueness(self) -> None:
        document = create_document.__doc__ or ""
        assert "unique" in document.lower()
        assert "409" in document or "conflict" in document.lower()


class TestBuildCopyDocumentPayload:
    """``_build_copy_document_payload`` flat body, skip unset."""

    def test_minimal_only_target_name(self) -> None:
        payload = _build_copy_document_payload(
            target_document_name="DocCopy",
            target_project_id=None,
            target_space_id=None,
            link_original_items_with_role=None,
            remove_outgoing_links=None,
        )
        assert payload == {"targetDocumentName": "DocCopy"}

    def test_all_fields_camel_case(self) -> None:
        payload = _build_copy_document_payload(
            target_document_name="DocCopy",
            target_project_id="OtherProj",
            target_space_id="Design",
            link_original_items_with_role="duplicates",
            remove_outgoing_links=True,
        )
        assert payload == {
            "targetDocumentName": "DocCopy",
            "targetProjectId": "OtherProj",
            "targetSpaceId": "Design",
            "linkOriginalItemsWithRole": "duplicates",
            "removeOutgoingLinks": True,
        }

    def test_remove_outgoing_links_false_is_sent(self) -> None:
        # Explicit False differs from omission (None) — must survive.
        payload = _build_copy_document_payload(
            target_document_name="DocCopy",
            target_project_id=None,
            target_space_id=None,
            link_original_items_with_role=None,
            remove_outgoing_links=False,
        )
        assert payload["removeOutgoingLinks"] is False


class TestCopyDocumentDryRun:
    """``copy_document`` with ``dry_run=True``."""

    async def test_dry_run_returns_payload_without_post(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        result = await _call_copy_doc(
            mock_ctx, target_document_name="DocCopy", dry_run=True
        )

        mock_client.post.assert_not_called()
        assert isinstance(result, DocumentCopyResult)
        assert result.copied is False
        assert result.dry_run is True
        assert result.document_name is None
        assert result.target_project_id is None
        assert result.payload_preview == {"targetDocumentName": "DocCopy"}

    async def test_dry_run_preview_folds_in_revision(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        # revision = query param, not body — dry_run preview still surface it.
        result = await _call_copy_doc(
            mock_ctx, target_document_name="DocCopy", revision="1234", dry_run=True
        )

        mock_client.post.assert_not_called()
        assert isinstance(result, DocumentCopyResult)
        assert result.payload_preview == {
            "targetDocumentName": "DocCopy",
            "revision": "1234",
        }

    async def test_dry_run_still_guards_bogus_role(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        # Guard run before dry_run return — ghost role blocked either way.
        mock_client.get.side_effect = lambda path, **_: (
            _project_enum_get_response("workitem-link-role", ["duplicates", "parent"])
            if "/enumerations/" in path
            else {}
        )

        with pytest.raises(ValueError, match="ghost_role"):
            await _call_copy_doc(
                mock_ctx,
                link_original_items_with_role="ghost_role",
                dry_run=True,
            )
        mock_client.post.assert_not_called()


class TestCopyDocumentHappyPath:
    """Successful ``copy_document`` call."""

    @staticmethod
    def _sparse_201(full_id: str) -> dict[str, object]:
        """Copy 201 body: ``data`` = single dict (not list)."""
        return {
            "data": {
                "type": "documents",
                "id": full_id,
                "attributes": {"status": "draft"},
            }
        }

    async def test_returns_parsed_location_on_201(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.post.return_value = self._sparse_201("MyProj/_default/DocCopy")

        result = await _call_copy_doc(mock_ctx, target_document_name="DocCopy")

        assert isinstance(result, DocumentCopyResult)
        assert result.copied is True
        assert result.dry_run is False
        assert result.target_project_id == "MyProj"
        assert result.target_space_id == "_default"
        assert result.document_name == "DocCopy"
        assert result.payload_preview is None

    async def test_post_called_with_path_and_flat_body(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.post.return_value = self._sparse_201("MyProj/_default/DocCopy")

        await _call_copy_doc(mock_ctx, target_document_name="DocCopy")

        args, kwargs = mock_client.post.call_args
        assert args == ("/projects/MyProj/spaces/_default/documents/Doc/actions/copy",)
        # Flat action body — no JSON:API "data" wrapper.
        assert kwargs["json"] == {"targetDocumentName": "DocCopy"}

    async def test_path_url_encodes_segments(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.post.return_value = self._sparse_201("MyProj/_default/DocCopy")

        await _call_copy_doc(
            mock_ctx,
            project_id="Proj With Space",
            space_id="My Space",
            document_name="My Doc",
        )

        args, _ = mock_client.post.call_args
        assert args == (
            "/projects/Proj%20With%20Space/spaces/My%20Space"
            "/documents/My%20Doc/actions/copy",
        )

    async def test_revision_appended_as_query(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.post.return_value = self._sparse_201("MyProj/_default/DocCopy")

        await _call_copy_doc(mock_ctx, revision="1234")

        args, _ = mock_client.post.call_args
        assert args[0].endswith("/actions/copy?revision=1234")

    async def test_no_revision_no_query(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.post.return_value = self._sparse_201("MyProj/_default/DocCopy")

        await _call_copy_doc(mock_ctx, revision=None)

        args, _ = mock_client.post.call_args
        assert "?" not in args[0]

    async def test_cross_project_target_derived_from_response(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.post.return_value = self._sparse_201("OtherProj/Design/DocCopy")

        result = await _call_copy_doc(
            mock_ctx,
            target_project_id="OtherProj",
            target_space_id="Design",
        )

        assert isinstance(result, DocumentCopyResult)
        assert result.target_project_id == "OtherProj"
        assert result.target_space_id == "Design"
        assert result.document_name == "DocCopy"

    async def test_missing_id_raises_runtime(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.post.return_value = {"data": {"type": "documents"}}

        with pytest.raises(RuntimeError, match="verify with list_documents"):
            await _call_copy_doc(mock_ctx)

    async def test_list_shaped_data_raises_runtime(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        # Copy 201 = single dict; a list body is unexpected → no id parsed.
        mock_client.post.return_value = {"data": [{"id": "MyProj/_default/DocCopy"}]}

        with pytest.raises(RuntimeError, match="verify with list_documents"):
            await _call_copy_doc(mock_ctx)

    async def test_invalidates_target_project_cache(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        _cache_mod.store_cached_documents("OtherProj", [("Design", "OldDoc")])
        mock_client.post.return_value = self._sparse_201("OtherProj/Design/DocCopy")

        await _call_copy_doc(mock_ctx, target_project_id="OtherProj")

        assert _cache_mod.get_cached_documents("OtherProj") is None


class TestCopyDocumentRoleGuard:
    """``copy_document`` reject ghost link roles before write."""

    @staticmethod
    def _stub(valid_roles: list[str], captured: dict[str, str]) -> object:
        """GET stub serving role enumeration; capture the enum path."""

        def fake_get(path: str, **_: object) -> dict[str, object]:
            if "/enumerations/" in path:
                captured["path"] = path
                return _project_enum_get_response("workitem-link-role", valid_roles)
            return {}

        return fake_get

    async def test_bogus_role_raises_without_post(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.get.side_effect = self._stub(["duplicates", "parent"], {})

        with pytest.raises(ValueError, match="ghost_role") as exc:
            await _call_copy_doc(mock_ctx, link_original_items_with_role="ghost_role")

        assert "duplicates" in str(exc.value)
        mock_client.post.assert_not_called()

    async def test_valid_role_proceeds_to_post(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.get.side_effect = self._stub(["duplicates", "parent"], {})
        mock_client.post.return_value = {
            "data": {"type": "documents", "id": "MyProj/_default/DocCopy"}
        }

        result = await _call_copy_doc(
            mock_ctx, link_original_items_with_role="duplicates"
        )

        assert isinstance(result, DocumentCopyResult)
        assert result.copied is True
        mock_client.post.assert_called_once()

    async def test_role_validated_against_target_project(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        captured: dict[str, str] = {}
        mock_client.get.side_effect = self._stub(["duplicates"], captured)
        mock_client.post.return_value = {
            "data": {"type": "documents", "id": "OtherProj/_default/DocCopy"}
        }

        await _call_copy_doc(
            mock_ctx,
            target_project_id="OtherProj",
            link_original_items_with_role="duplicates",
        )

        assert captured["path"].startswith("/projects/OtherProj/enumerations/")

    async def test_no_role_skips_enum_probe(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        def fake_get(path: str, **_: object) -> dict[str, object]:
            if "/enumerations/" in path:
                raise AssertionError("enum probed despite no role")
            return {}

        mock_client.get.side_effect = fake_get
        mock_client.post.return_value = {
            "data": {"type": "documents", "id": "MyProj/_default/DocCopy"}
        }

        await _call_copy_doc(mock_ctx, link_original_items_with_role=None)

        mock_client.post.assert_called_once()


class TestCopyDocumentErrorMapping:
    """Domain exceptions mapped at tool layer."""

    async def test_401_raises_permission_error(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.post.side_effect = PolarionAuthError("auth", status_code=401)

        with pytest.raises(PermissionError):
            await _call_copy_doc(mock_ctx)

    async def test_403_names_source_document_status(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.post.side_effect = PolarionAuthError("denied", status_code=403)
        mock_client.get.return_value = {"data": {"attributes": {"status": "approved"}}}

        with pytest.raises(PermissionError) as excinfo:
            await _call_copy_doc(mock_ctx)

        assert "'_default/Doc' status is 'approved'" in str(excinfo.value)

    async def test_404_raises_value_error_naming_source(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.post.side_effect = PolarionNotFoundError(
            "not found", status_code=404
        )

        with pytest.raises(ValueError, match="not found") as exc:
            await _call_copy_doc(
                mock_ctx,
                project_id="ghost",
                space_id="ghost_space",
                document_name="GhostDoc",
            )
        assert "GhostDoc" in str(exc.value)
        assert "ghost_space" in str(exc.value)

    async def test_409_duplicate_raises_runtime_error(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.post.side_effect = PolarionError("conflict", status_code=409)

        with pytest.raises(RuntimeError, match="conflict"):
            await _call_copy_doc(mock_ctx)


class TestCopyDocumentFieldValidation:
    """``Field`` constraints bypass direct call — verify via TypeAdapter."""

    @staticmethod
    def _adapter_for(param_name: str) -> TypeAdapter[object]:
        hints = get_type_hints(copy_document)
        sig = inspect.signature(copy_document)
        field_info = sig.parameters[param_name].default
        return TypeAdapter(Annotated[hints[param_name], field_info])

    def test_target_document_name_rejects_empty_string(self) -> None:
        with pytest.raises(ValidationError):
            self._adapter_for("target_document_name").validate_python("")

    def test_document_name_rejects_empty_string(self) -> None:
        with pytest.raises(ValidationError):
            self._adapter_for("document_name").validate_python("")


class TestCopyDocumentRegistration:
    """Tool must be registered on FastMCP server instance."""

    async def test_copy_document_tool_registered(self) -> None:
        tools = await mcp.list_tools()
        assert any(tool.name == "copy_document" for tool in tools)


class TestEnumGuardCreateDocument:
    """Integration: ``create_document`` reject ghost document types."""

    async def test_unlisted_type_raises_before_post(
        self,
        mock_ctx: MagicMock,
        mock_client: AsyncMock,
        reset_enum_guard_caches: None,
    ) -> None:
        mock_client.get.return_value = _enum_get_response(
            ["systemRequirementSpecification", "softwareRequirementSpecification"]
        )

        with pytest.raises(ValueError, match="type='productRequirementSpecification'"):
            await _call_create_doc(
                mock_ctx,
                document_name="NewSpec",
                type="productRequirementSpecification",
            )
        mock_client.post.assert_not_called()

    async def test_custom_fields_pass_when_in_type_sample(
        self,
        mock_ctx: MagicMock,
        mock_client: AsyncMock,
        reset_enum_guard_caches: None,
    ) -> None:
        # GETs: type options, heading + include=module sample, enum-value
        # probe (404 = not enum field, defer).
        dtype = "systemRequirementSpecification"
        mock_client.get.side_effect = [
            _enum_get_response([dtype]),
            {
                "data": [{"type": "workitems"}],
                "included": [
                    {"type": "documents", "attributes": {"type": dtype, "version": "1"}}
                ],
            },
            PolarionNotFoundError("not an Enumeration field", status_code=404),
        ]
        mock_client.post.return_value = {
            "data": [{"type": "documents", "id": "MyProj/_default/NewSpec"}]
        }

        result = await _call_create_doc(
            mock_ctx,
            document_name="NewSpec",
            type=dtype,
            custom_fields={"version": "2"},
        )

        assert result.created is True  # type: ignore[attr-defined]
        mock_client.post.assert_awaited_once()

    async def test_custom_field_enum_value_rejected_on_create(
        self,
        mock_ctx: MagicMock,
        mock_client: AsyncMock,
        reset_enum_guard_caches: None,
    ) -> None:
        # GETs: type options, heading sample (know docRisk), enum-value
        # probe -- 'severe' not among field options.
        dtype = "generic"
        mock_client.get.side_effect = [
            _enum_get_response([dtype]),
            {
                "data": [{"type": "workitems"}],
                "included": [
                    {
                        "type": "documents",
                        "attributes": {"type": dtype, "docRisk": "low"},
                    }
                ],
            },
            _enum_get_response(["high", "moderate", "low"]),
        ]

        with pytest.raises(ValueError, match=r"'docRisk'.*'severe'"):
            await _call_create_doc(
                mock_ctx,
                document_name="NewSpec",
                type=dtype,
                custom_fields={"docRisk": "severe"},
            )
        mock_client.post.assert_not_called()

    async def test_custom_fields_reject_ghost_key(
        self,
        mock_ctx: MagicMock,
        mock_client: AsyncMock,
        reset_enum_guard_caches: None,
    ) -> None:
        dtype = "systemRequirementSpecification"
        sample = {
            "data": [{"type": "workitems"}],
            "included": [
                {"type": "documents", "attributes": {"type": dtype, "version": "1"}}
            ],
        }
        mock_client.get.side_effect = [_enum_get_response([dtype]), sample, sample]

        with pytest.raises(ValueError, match="ghostField"):
            await _call_create_doc(
                mock_ctx,
                document_name="NewSpec",
                type=dtype,
                custom_fields={"ghostField": "x"},
            )
        mock_client.post.assert_not_called()

    async def test_custom_fields_fail_closed_on_empty_sample(
        self,
        mock_ctx: MagicMock,
        mock_client: AsyncMock,
        reset_enum_guard_caches: None,
    ) -> None:
        dtype = "systemRequirementSpecification"
        mock_client.get.side_effect = [
            _enum_get_response([dtype]),
            {"data": []},
            {"data": []},
        ]

        with pytest.raises(RuntimeError, match="Refusing the write"):
            await _call_create_doc(
                mock_ctx,
                document_name="NewSpec",
                type=dtype,
                custom_fields={"version": "2"},
            )
        mock_client.post.assert_not_called()


class TestEnumGuardUpdateDocument:
    """Integration: ``update_document`` reject ghost type / status."""

    async def test_unlisted_status_raises_before_patch(
        self,
        mock_ctx: MagicMock,
        mock_client: AsyncMock,
        reset_enum_guard_caches: None,
    ) -> None:
        # GETs: resolve doc type, then that type's status options.
        mock_client.get.side_effect = [
            _doc_type_get_response("softwareReqSpecification"),
            _enum_get_response(["draft", "approved"]),
        ]

        with pytest.raises(ValueError, match="status='ghost'") as exc:
            await _call_update_doc(mock_ctx, status="ghost")

        # Message name resolved type, so model know which type to pass to
        # list_document_enum_options.
        assert "softwareReqSpecification" in str(exc.value)
        mock_client.patch.assert_not_called()

    async def test_status_checked_against_resolved_type_not_generic(
        self,
        mock_ctx: MagicMock,
        mock_client: AsyncMock,
        reset_enum_guard_caches: None,
    ) -> None:
        """Type-specific status pass — '~' options would false-reject it."""
        mock_client.get.side_effect = [
            _doc_type_get_response("softwareReqSpecification"),
            _enum_get_response(["draft", "inreview", "reviewed"]),
        ]

        result = await _call_update_doc(mock_ctx, status="reviewed", dry_run=True)

        assert result.dry_run is True  # type: ignore[attr-defined]
        assert _enum_probe_types(mock_client) == ["softwareReqSpecification"]

    async def test_explicit_type_skips_resolution_get(
        self,
        mock_ctx: MagicMock,
        mock_client: AsyncMock,
        reset_enum_guard_caches: None,
    ) -> None:
        """Retype PATCH set both attrs — new type is the status axis."""
        mock_client.get.side_effect = [
            _enum_get_response(["generic", "softwareReqSpecification"]),
            _enum_get_response(["draft", "reviewed"]),
        ]

        await _call_update_doc(
            mock_ctx, status="reviewed", type="softwareReqSpecification", dry_run=True
        )

        # type probe on '~' axis, status probe on supplied type; no
        # resolution GET between.
        assert _enum_probe_types(mock_client) == ["~", "softwareReqSpecification"]

    async def test_status_and_custom_fields_resolve_type_once(
        self,
        mock_ctx: MagicMock,
        mock_client: AsyncMock,
        reset_enum_guard_caches: None,
    ) -> None:
        # GETs: resolve doc type, status options, custom-field enum probe
        # (404 = not enum field, defer). Key schema primed, so no sample GET.
        mock_client.get.side_effect = [
            _doc_type_get_response("generic"),
            _enum_get_response(["draft", "published"]),
            PolarionNotFoundError("not an Enumeration field", status_code=404),
        ]
        _cache_mod.store_document_type_custom_keys(
            "MyProj", "generic", frozenset({"doc_risk"})
        )

        await _call_update_doc(
            mock_ctx, status="draft", custom_fields={"doc_risk": 9}, dry_run=True
        )

        assert _type_resolution_get_count(mock_client) == 1

    async def test_unresolvable_type_blocks_status_write(
        self,
        mock_ctx: MagicMock,
        mock_client: AsyncMock,
        reset_enum_guard_caches: None,
    ) -> None:
        """Fail closed: no type axis, no silent '~' fallback."""
        mock_client.get.return_value = {"data": {"attributes": {}}}

        with pytest.raises(RuntimeError, match="status"):
            await _call_update_doc(mock_ctx, status="reviewed")
        mock_client.patch.assert_not_called()

    async def test_unknown_custom_field_key_raises_via_priming_get(
        self,
        mock_ctx: MagicMock,
        mock_client: AsyncMock,
        reset_enum_guard_caches: None,
    ) -> None:
        # GETs: resolve doc type, then type sample (+ bypass-retry).
        # Sample know only doc_risk — ghost_key rejected.
        type_resp = {"data": {"attributes": {"title": "x", "type": "generic"}}}
        sample = {
            "data": [{"type": "workitems"}],
            "included": [
                {"type": "documents", "attributes": {"type": "generic", "doc_risk": 3}}
            ],
        }
        mock_client.get.side_effect = [type_resp, sample, sample]

        with pytest.raises(ValueError, match="ghost_key"):
            await _call_update_doc(mock_ctx, custom_fields={"ghost_key": 1})
        mock_client.patch.assert_not_called()

    async def test_custom_field_enum_value_rejected_on_update(
        self,
        mock_ctx: MagicMock,
        mock_client: AsyncMock,
        reset_enum_guard_caches: None,
    ) -> None:
        # GETs: resolve doc type, type sample (know doc_risk), enum probe.
        type_resp = {"data": {"attributes": {"title": "x", "type": "generic"}}}
        sample = {
            "data": [{"type": "workitems"}],
            "included": [
                {
                    "type": "documents",
                    "attributes": {"type": "generic", "doc_risk": "low"},
                }
            ],
        }
        mock_client.get.side_effect = [
            type_resp,
            sample,
            _enum_get_response(["high", "moderate", "low"]),
        ]

        with pytest.raises(ValueError, match=r"'doc_risk'.*'severe'"):
            await _call_update_doc(mock_ctx, custom_fields={"doc_risk": "severe"})
        mock_client.patch.assert_not_called()

    async def test_known_custom_field_key_passes_guard(
        self,
        mock_ctx: MagicMock,
        mock_client: AsyncMock,
        reset_enum_guard_caches: None,
    ) -> None:
        # Resolve doc type; cached type schema know doc_risk.
        mock_client.get.return_value = {
            "data": {"attributes": {"title": "x", "type": "generic"}}
        }
        _cache_mod.store_document_type_custom_keys(
            "MyProj", "generic", frozenset({"doc_risk"})
        )

        result = await _call_update_doc(
            mock_ctx, custom_fields={"doc_risk": 9}, dry_run=True
        )
        assert result.dry_run is True  # type: ignore[attr-defined]


def _doc_body_value(result: object) -> str:
    """Pull ``homePageContent.value`` from update_document dry-run preview."""
    preview = result.payload_preview  # type: ignore[attr-defined]
    assert preview is not None
    data = cast(dict[str, object], preview["data"])
    attrs = cast(dict[str, object], data["attributes"])
    body = cast(dict[str, object], attrs["homePageContent"])
    return cast(str, body["value"])


class TestUpdateDocumentAnchorlessGuard:
    """Integration: ``update_document`` auto-stamp anchorless body blocks."""

    async def test_anchorless_paragraph_is_stamped(
        self,
        mock_ctx: MagicMock,
        mock_client: AsyncMock,
        reset_enum_guard_caches: None,
    ) -> None:
        result = await _call_update_doc(
            mock_ctx, home_page_content_html="<p>Note</p>", dry_run=True
        )
        body = _doc_body_value(result)
        assert "Note" in body
        assert 'id="polarion_mcp_' in body
        mock_client.patch.assert_not_called()

    async def test_top_level_non_block_elements_are_stamped(
        self,
        mock_ctx: MagicMock,
        mock_client: AsyncMock,
        reset_enum_guard_caches: None,
    ) -> None:
        # Live: id-less top-level <hr>/<span> 500 /parts like a bare <p>.
        result = await _call_update_doc(
            mock_ctx,
            home_page_content_html='<p id="a">x</p><hr/><span>s</span>',
            dry_run=True,
        )
        body = _doc_body_value(result)
        assert '<hr id="polarion_mcp_0"/>' in body
        assert '<span id="polarion_mcp_1">s</span>' in body

    async def test_anchored_body_sent_verbatim(
        self,
        mock_ctx: MagicMock,
        mock_client: AsyncMock,
        reset_enum_guard_caches: None,
    ) -> None:
        """Already-anchored body round-trip byte-for-byte: stamp_block_ids
        short-circuit before reserializing, so ``&nbsp;`` not mangled.
        """
        raw = '<p id="polarion_mcp_1">Note&nbsp;here</p>'
        result = await _call_update_doc(
            mock_ctx, home_page_content_html=raw, dry_run=True
        )
        assert _doc_body_value(result) == raw

    async def test_heading_only_passes(
        self,
        mock_ctx: MagicMock,
        mock_client: AsyncMock,
        reset_enum_guard_caches: None,
    ) -> None:
        result = await _call_update_doc(
            mock_ctx, home_page_content_html="<h1>Title</h1>", dry_run=True
        )
        assert result.dry_run is True  # type: ignore[attr-defined]

    async def test_defensive_guard_raises_when_stamp_leaves_anchorless(
        self,
        mock_ctx: MagicMock,
        mock_client: AsyncMock,
        reset_enum_guard_caches: None,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Future stamp_block_ids regression leaving block anchorless —
        trailing first_anchorless_block guard block the PATCH.
        """
        monkeypatch.setattr(_mod, "stamp_block_ids", lambda html: html)
        with pytest.raises(RuntimeError, match="anchorless block"):
            await _call_update_doc(
                mock_ctx, home_page_content_html="<p>Note</p>", dry_run=True
            )
        mock_client.patch.assert_not_called()


class TestCreateDocumentAttachmentRefGuard:
    """Create -- any scheme ref block write; no attachments pre-create."""

    async def test_clean_markdown_body_is_unaffected(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.post.return_value = {
            "data": [{"type": "documents", "id": "MyProj/_default/Doc"}]
        }

        result = await _call_create_doc(
            mock_ctx, home_page_content="Plain paragraph, no refs."
        )

        assert result.created is True  # type: ignore[attr-defined]
        mock_client.post.assert_awaited_once()

    async def test_markdown_image_ref_rejected_before_create(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """Guard run pre-sanitize -- Markdown image = real <img> there;
        sanitize_html would strip it and hide ref.
        """
        with pytest.raises(ValueError, match="attachments cannot exist"):
            await _call_create_doc(
                mock_ctx, home_page_content="![x](attachment:ghost.png)"
            )
        mock_client.post.assert_not_called()

    async def test_raw_inline_img_tag_is_html_escaped_before_guard_sees_it(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        """markdown_to_html disable html_inline -- raw <img> markup =
        escaped literal text, never real tag.
        """
        mock_client.post.return_value = {
            "data": [{"type": "documents", "id": "MyProj/_default/Doc"}]
        }

        result = await _call_create_doc(
            mock_ctx,
            home_page_content='before <img src="workitemimg:ghost.png"/> after',
        )

        assert result.created is True  # type: ignore[attr-defined]
        mock_client.post.assert_awaited_once()


class TestUpdateDocumentAttachmentRefGuard:
    """``update_document`` verify body refs vs live attachment list pre-PATCH."""

    async def test_dangling_ref_raises_before_patch(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.get.return_value = attachments_response(["1-real.png"], meta=False)

        with pytest.raises(ValueError, match="list_document_attachments"):
            await _call_update_doc(
                mock_ctx,
                home_page_content_html=(
                    '<p id="b1"><img src="attachment:ghost.png"/></p>'
                ),
            )
        mock_client.patch.assert_not_called()

    async def test_matching_ref_allows_patch(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.get.return_value = attachments_response(["1-real.png"], meta=False)
        mock_client.patch.return_value = {}

        result = await _call_update_doc(
            mock_ctx,
            home_page_content_html=(
                '<p id="b1"><img src="attachment:1-real.png"/></p>'
            ),
        )

        assert result.updated is True  # type: ignore[attr-defined]
        mock_client.patch.assert_awaited_once()

    async def test_dry_run_still_queries_attachments(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.get.return_value = attachments_response(["1-real.png"], meta=False)

        result = await _call_update_doc(
            mock_ctx,
            home_page_content_html=(
                '<p id="b1"><img src="attachment:1-real.png"/></p>'
            ),
            dry_run=True,
        )

        assert result.dry_run is True  # type: ignore[attr-defined]
        mock_client.get.assert_awaited()
        mock_client.patch.assert_not_called()

    async def test_no_ref_html_adds_no_attachments_get(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.patch.return_value = {}

        await _call_update_doc(
            mock_ctx, home_page_content_html='<p id="b1">No refs here</p>'
        )

        mock_client.get.assert_not_awaited()


class TestUpdateDocumentAttachmentRefDocstringClause:
    """Lock attachment-ref validation clause into public docstring."""

    def test_docstring_names_list_document_attachments(self) -> None:
        document = update_document.__doc__ or ""
        assert "list_document_attachments" in document


class TestBuildDocumentPayloadRenderingLayouts:
    """``renderingLayouts`` serialization in both payload builders."""

    def test_create_entry_matches_ui_shape(self) -> None:
        # Byte-exact entry portal write for fresh document -- helper elsewhere
        # build from this shape, so pin it once literally.
        payload = _build_create_document_payload(
            document_name="D",
            title="T",
            type="softwareReqSpecification",
            home_page_content_html="",
            status=None,
            rendering_layout_types=["softwarerequirement"],
            rendering_layout_labels={"softwarerequirement": "Software Requirement"},
        )

        item = cast(list[dict[str, object]], payload["data"])[0]
        attributes = cast(dict[str, object], item["attributes"])
        assert attributes["renderingLayouts"] == [
            {
                "type": "softwarerequirement",
                "label": "Software Requirement",
                "layouter": "paragraph",
                "properties": [
                    {"key": "fieldsAtStart", "value": "id"},
                    {"key": "fieldsAtEnd", "value": "status"},
                ],
            }
        ]

    def test_create_wraps_each_type_with_fixed_paragraph_layouter(self) -> None:
        payload = _build_create_document_payload(
            document_name="D",
            title="T",
            type="softwareReqSpecification",
            home_page_content_html="",
            status=None,
            rendering_layout_types=["softwarerequirement", "softwaretestcase"],
            rendering_layout_labels={
                "softwarerequirement": "Software Requirement",
                "softwaretestcase": "Software Test Case",
            },
        )

        item = cast(list[dict[str, object]], payload["data"])[0]
        attributes = cast(dict[str, object], item["attributes"])
        assert attributes["renderingLayouts"] == [
            _layout_entry("softwarerequirement", "Software Requirement"),
            _layout_entry("softwaretestcase", "Software Test Case"),
        ]

    def test_create_omits_label_when_name_unresolved(self) -> None:
        payload = _build_create_document_payload(
            document_name="D",
            title="T",
            type="softwareReqSpecification",
            home_page_content_html="",
            status=None,
            rendering_layout_types=["task"],
            rendering_layout_labels={"task": ""},
        )

        item = cast(list[dict[str, object]], payload["data"])[0]
        attributes = cast(dict[str, object], item["attributes"])
        assert attributes["renderingLayouts"] == [_layout_entry("task")]

    def test_update_serializes_merged_layouts_verbatim(self) -> None:
        payload = _build_update_document_payload(
            project_id="MyProj",
            space_id="S",
            document_name="D",
            title=None,
            status=None,
            type=None,
            rendering_layouts=[
                {"type": "task", "layouter": "paragraph", "label": "Tasks"}
            ],
        )

        data = cast(dict[str, object], payload["data"])
        attributes = cast(dict[str, object], data["attributes"])
        assert attributes == {
            "renderingLayouts": [
                {"type": "task", "layouter": "paragraph", "label": "Tasks"}
            ]
        }

    @pytest.mark.parametrize("types", [None, []])
    def test_create_omits_attribute_when_unset(self, types: list[str] | None) -> None:
        payload = _build_create_document_payload(
            document_name="D",
            title="T",
            type="generic",
            home_page_content_html="",
            status=None,
            rendering_layout_types=types,
        )

        item = cast(list[dict[str, object]], payload["data"])[0]
        attributes = cast(dict[str, object], item["attributes"])
        assert "renderingLayouts" not in attributes

    @pytest.mark.parametrize("layouts", [None, []])
    def test_update_omits_attribute_when_unset(
        self, layouts: list[JsonValue] | None
    ) -> None:
        payload = _build_update_document_payload(
            project_id="MyProj",
            space_id="S",
            document_name="D",
            title="T",
            status=None,
            type=None,
            rendering_layouts=layouts,
        )

        data = cast(dict[str, object], payload["data"])
        attributes = cast(dict[str, object], data["attributes"])
        assert attributes == {"title": "T"}


class TestCreateDocumentRenderingLayouts:
    """``rendering_layout_types`` on the create path."""

    async def test_dry_run_previews_paragraph_entries(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        result = cast(
            DocumentCreateResult,
            await _call_create_doc(
                mock_ctx,
                rendering_layout_types=["softwarerequirement"],
                dry_run=True,
            ),
        )

        mock_client.post.assert_not_called()
        preview = cast(dict[str, object], result.payload_preview)
        item = cast(list[dict[str, object]], preview["data"])[0]
        attributes = cast(dict[str, object], item["attributes"])
        assert attributes["renderingLayouts"] == [_layout_entry("softwarerequirement")]

    async def test_unknown_type_blocks_post(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.get.side_effect = _enum_get_by_resource(
            ["systemRequirementSpecification"], ["softwarerequirement"]
        )

        with pytest.raises(ValueError, match="list_work_item_enum_options"):
            await _call_create_doc(mock_ctx, rendering_layout_types=["nosuchtype_zz"])

        mock_client.post.assert_not_called()

    async def test_duplicate_types_block_post(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        with pytest.raises(ValueError, match="repeats"):
            await _call_create_doc(mock_ctx, rendering_layout_types=["task", "task"])

        mock_client.post.assert_not_called()

    async def test_guard_runs_on_dry_run(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        # dry_run preview must not smuggle ghost type past validation.
        mock_client.get.side_effect = _enum_get_by_resource(
            ["systemRequirementSpecification"], ["softwarerequirement"]
        )

        with pytest.raises(ValueError, match="nosuchtype_zz"):
            await _call_create_doc(
                mock_ctx, rendering_layout_types=["nosuchtype_zz"], dry_run=True
            )

    async def test_post_body_carries_layouts(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.post.return_value = {
            "data": [{"type": "documents", "id": "MyProj/_default/Doc"}]
        }

        mock_client.get.side_effect = _enum_get_by_resource(
            ["systemRequirementSpecification"], ["softwarerequirement"]
        )

        await _call_create_doc(mock_ctx, rendering_layout_types=["softwarerequirement"])

        body = mock_client.post.call_args.kwargs["json"]
        attributes = body["data"][0]["attributes"]
        assert attributes["renderingLayouts"] == [
            _layout_entry("softwarerequirement", "softwarerequirement")
        ]

    async def test_label_reuses_guard_options_without_extra_request(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        # Label come from type options guard already fetch -- second GET for
        # same options would double every layout write's request cost.
        mock_client.post.return_value = {
            "data": [{"type": "documents", "id": "MyProj/_default/Doc"}]
        }
        mock_client.get.side_effect = _enum_get_by_resource(
            ["systemRequirementSpecification"], ["task"]
        )

        await _call_create_doc(mock_ctx, rendering_layout_types=["task"])

        work_item_gets = [
            call
            for call in mock_client.get.call_args_list
            if "/workitems/" in str(call.args[0])
        ]
        assert len(work_item_gets) == 1
        body = mock_client.post.call_args.kwargs["json"]
        assert body["data"][0]["attributes"]["renderingLayouts"] == [
            _layout_entry("task", "task")
        ]


class TestUpdateDocumentRenderingLayouts:
    """``rendering_layout_types`` on the update path."""

    async def test_alone_satisfies_at_least_one_check(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        result = cast(
            DocumentUpdateResult,
            await _call_update_doc(
                mock_ctx, rendering_layout_types=["task"], dry_run=True
            ),
        )

        assert result.dry_run is True
        preview = cast(dict[str, object], result.payload_preview)
        data = cast(dict[str, object], preview["data"])
        attributes = cast(dict[str, object], data["attributes"])
        assert attributes["renderingLayouts"] == [_layout_entry("task")]

    async def test_listed_in_missing_field_error(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        with pytest.raises(ValueError, match="rendering_layout_types"):
            await update_document(
                mock_ctx,
                project_id="MyProj",
                space_id="_default",
                document_name="Doc",
                title=None,
                status=None,
                type=None,
                home_page_content_html=None,
                auto_suspect=None,
                uses_outline_numbering=None,
                rendering_layout_types=None,
                custom_fields=None,
                workflow_action=None,
                dry_run=True,
            )

    async def test_unknown_type_blocks_patch(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.get.return_value = _enum_get_response(["task"])

        with pytest.raises(ValueError, match="list_work_item_enum_options"):
            await _call_update_doc(mock_ctx, rendering_layout_types=["nosuchtype_zz"])

        mock_client.patch.assert_not_called()

    async def test_patch_body_carries_layouts(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        await _call_update_doc(
            mock_ctx,
            rendering_layout_types=["softwarerequirement", "softwaretestcase"],
        )

        body = mock_client.patch.call_args.kwargs["json"]
        assert body["data"]["attributes"]["renderingLayouts"] == [
            _layout_entry("softwarerequirement"),
            _layout_entry("softwaretestcase"),
        ]

    async def test_new_type_entry_carries_label(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.get.side_effect = [
            {
                "data": [{"id": "task", "name": "Task"}],
                "meta": {"totalCount": 1},
            },
            {"data": {"attributes": {}}},
        ]

        await _call_update_doc(mock_ctx, rendering_layout_types=["task"])

        body = mock_client.patch.call_args.kwargs["json"]
        assert body["data"]["attributes"]["renderingLayouts"] == [
            _layout_entry("task", "Task")
        ]

    async def test_served_layout_settings_survive_echo(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        # Served layouter differ from fallback — echo assertion then also
        # prove entry reused, not rebuilt.
        served = {
            "type": "requirement",
            "layouter": "title",
            "label": "Requirement",
            "properties": [{"key": "fieldsAtStart", "value": "id"}],
        }
        mock_client.get.side_effect = [
            _enum_get_response(["requirement", "task"]),
            {"data": {"attributes": {"renderingLayouts": [served]}}},
        ]

        await _call_update_doc(mock_ctx, rendering_layout_types=["requirement", "task"])

        body = mock_client.patch.call_args.kwargs["json"]
        assert body["data"]["attributes"]["renderingLayouts"] == [
            served,
            _layout_entry("task", "task"),
        ]

    async def test_unlisted_type_dropped_from_array(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.get.side_effect = [
            _enum_get_response(["requirement", "task"]),
            {
                "data": {
                    "attributes": {
                        "renderingLayouts": [
                            {"type": "requirement", "layouter": "title"},
                            {"type": "task", "layouter": "section"},
                        ]
                    }
                }
            },
        ]

        await _call_update_doc(mock_ctx, rendering_layout_types=["requirement"])

        body = mock_client.patch.call_args.kwargs["json"]
        assert body["data"]["attributes"]["renderingLayouts"] == [
            {"type": "requirement", "layouter": "title"}
        ]

    async def test_dry_run_preview_reflects_served_layouts(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        # Preview must show bytes real write send, so read run on dry_run too.
        mock_client.get.side_effect = [
            _enum_get_response(["task"]),
            {
                "data": {
                    "attributes": {
                        "renderingLayouts": [
                            {"type": "task", "layouter": "title", "label": "Tasks"}
                        ]
                    }
                }
            },
        ]

        result = cast(
            DocumentUpdateResult,
            await _call_update_doc(
                mock_ctx, rendering_layout_types=["task"], dry_run=True
            ),
        )

        preview = cast(dict[str, object], result.payload_preview)
        data = cast(dict[str, object], preview["data"])
        attributes = cast(dict[str, object], data["attributes"])
        assert attributes["renderingLayouts"] == [
            {"type": "task", "layouter": "title", "label": "Tasks"}
        ]
        mock_client.patch.assert_not_called()

    async def test_read_failure_blocks_patch(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.get.side_effect = [
            _enum_get_response(["task"]),
            PolarionNotFoundError("gone"),
        ]

        with pytest.raises(ValueError, match="list_documents"):
            await _call_update_doc(mock_ctx, rendering_layout_types=["task"])

        mock_client.patch.assert_not_called()

    async def test_read_error_blocks_patch(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.get.side_effect = [
            _enum_get_response(["task"]),
            PolarionError("boom", status_code=500),
        ]

        with pytest.raises(RuntimeError):
            await _call_update_doc(mock_ctx, rendering_layout_types=["task"])

        mock_client.patch.assert_not_called()


class TestMergeRenderingLayouts:
    """``_merge_rendering_layouts`` — served entries reused, served order kept."""

    def test_repeated_served_entries_all_kept(self) -> None:
        # Dropping one delete document data type-set surface never asked about.
        current = [
            {"type": "task", "layouter": "section"},
            {"type": "task", "layouter": "paragraph", "label": "Tasks"},
        ]

        assert _merge_rendering_layouts(current, ["task"], {}) == current

    def test_served_order_survives_requested_order(self) -> None:
        # Live: body placeholders address entries by position, never re-resolved.
        current = [
            {"type": "task", "layouter": "section"},
            {"type": "defect", "layouter": "title"},
        ]

        assert _merge_rendering_layouts(current, ["defect", "task"], {}) == current

    def test_new_type_appended_after_served(self) -> None:
        current = [{"type": "task", "layouter": "section"}]

        assert _merge_rendering_layouts(current, ["defect", "task"], {}) == [
            {"type": "task", "layouter": "section"},
            _layout_entry("defect"),
        ]

    def test_served_entry_keeps_own_label_over_type_name(self) -> None:
        # Portal-tuned label survive even when enum name differ.
        current = [{"type": "task", "layouter": "section", "label": "Chores"}]

        assert _merge_rendering_layouts(current, ["task"], {"task": "Task"}) == current

    @pytest.mark.parametrize(
        "current",
        [None, "notalist", [], ["notadict"], [{"layouter": "section"}], [{"type": 7}]],
    )
    def test_unusable_served_entries_fall_back_to_paragraph(
        self, current: object
    ) -> None:
        assert _merge_rendering_layouts(current, ["task"], {"task": "Task"}) == [
            _layout_entry("task", "Task")
        ]


def _placeholder(work_item_id: str, layout: int = 0) -> str:
    suffix = f"|layout={layout}" if layout else ""
    return (
        f'<div id="polarion_wiki macro name=module-workitem;'
        f'params=id={work_item_id}{suffix}">{work_item_id}</div>'
    )


class TestUpdateDocumentLayoutPositions:
    """Dropping a type must not re-point body work items (live 2026-12-25)."""

    _SERVED: ClassVar[list[dict[str, object]]] = [
        {"type": "task", "layouter": "section"},
        {"type": "requirement", "layouter": "title"},
    ]

    def _serve(self, mock_client: AsyncMock, body: str) -> None:
        mock_client.get.side_effect = [
            _enum_get_response(["task", "requirement"]),
            {
                "data": {
                    "attributes": {
                        "renderingLayouts": self._SERVED,
                        "homePageContent": {"type": "text/html", "value": body},
                    }
                }
            },
        ]

    @pytest.mark.parametrize(
        ("body", "keep"),
        [
            (_placeholder("W-1", 1), "requirement"),
            (_placeholder("W-1", 1), "task"),
            (_placeholder("W-1"), "requirement"),
        ],
    )
    async def test_drop_that_moves_used_layout_blocked(
        self, mock_ctx: MagicMock, mock_client: AsyncMock, body: str, keep: str
    ) -> None:
        self._serve(mock_client, body)

        with pytest.raises(ValueError, match="use a layout entry by position"):
            await _call_update_doc(mock_ctx, rendering_layout_types=[keep])

        mock_client.patch.assert_not_called()

    async def test_drop_of_unused_trailing_type_allowed(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        self._serve(mock_client, _placeholder("W-1"))

        await _call_update_doc(mock_ctx, rendering_layout_types=["task"])

        body = mock_client.patch.call_args.kwargs["json"]
        assert body["data"]["attributes"]["renderingLayouts"] == self._SERVED[:1]

    async def test_new_body_in_same_call_decides(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        # Served body use entry 1, replacing body does not.
        self._serve(mock_client, _placeholder("W-1", 1))

        await _call_update_doc(
            mock_ctx,
            rendering_layout_types=["task"],
            home_page_content_html=_placeholder("W-1"),
        )

        mock_client.patch.assert_awaited_once()


class TestRenderingLayoutTypesFieldValidation:
    """``min_length=1`` on the new parameter — no silent clear."""

    @staticmethod
    def _adapter_for(tool: Callable[..., object]) -> TypeAdapter[object]:
        param_name = "rendering_layout_types"
        hints = get_type_hints(tool)
        sig = inspect.signature(tool)
        field_info = sig.parameters[param_name].default
        return TypeAdapter(Annotated[hints[param_name], field_info])

    @pytest.mark.parametrize("tool", [create_document, update_document])
    def test_rejects_empty_list(self, tool: Callable[..., object]) -> None:
        with pytest.raises(ValidationError):
            self._adapter_for(tool).validate_python([])

    @pytest.mark.parametrize("tool", [create_document, update_document])
    def test_accepts_none_and_non_empty_list(self, tool: Callable[..., object]) -> None:
        adapter = self._adapter_for(tool)
        assert adapter.validate_python(None) is None
        assert adapter.validate_python(["task"]) == ["task"]


class TestGetDocumentStructureLinkRole:
    """``structureLinkRole`` surfaced so callers know the server-owned role."""

    @pytest.mark.parametrize(
        ("attributes", "expected"),
        [({"structureLinkRole": "parent"}, "parent"), ({"title": "D"}, "")],
    )
    async def test_role_surfaced(
        self,
        mock_ctx: MagicMock,
        mock_client: AsyncMock,
        attributes: dict[str, object],
        expected: str,
    ) -> None:
        mock_client.get.return_value = {"data": {"attributes": attributes}}

        detail = await get_document(
            mock_ctx, project_id="MyProj", space_id="Design", document_name="D"
        )

        assert detail.structure_link_role == expected
        assert "structureLinkRole" not in detail.custom_fields


class TestGetDocumentRenderingLayoutTypes:
    """``renderingLayouts`` parsed into ``DocumentDetail``."""

    async def test_types_surfaced_in_order(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.get.return_value = {
            "data": {
                "attributes": {
                    "title": "D",
                    "renderingLayouts": [
                        {"type": "softwarerequirement", "layouter": "section"},
                        {"type": "task", "layouter": "paragraph"},
                    ],
                }
            }
        }

        detail = await get_document(
            mock_ctx, project_id="MyProj", space_id="Design", document_name="D"
        )

        assert detail.rendering_layout_types == ["softwarerequirement", "task"]

    async def test_absent_attribute_yields_empty_list(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.get.return_value = {"data": {"attributes": {"title": "D"}}}

        detail = await get_document(
            mock_ctx, project_id="MyProj", space_id="Design", document_name="D"
        )

        assert detail.rendering_layout_types == []

    async def test_repeated_type_surfaced_once(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        # Undeduped read hand back value write guard refuse.
        mock_client.get.return_value = {
            "data": {
                "attributes": {
                    "renderingLayouts": [
                        {"type": "task", "layouter": "section"},
                        {"type": "task", "layouter": "paragraph"},
                    ]
                }
            }
        }

        detail = await get_document(
            mock_ctx, project_id="MyProj", space_id="Design", document_name="D"
        )

        assert detail.rendering_layout_types == ["task"]

    @pytest.mark.parametrize(
        "layouts",
        [
            "not-a-list",
            ["not-a-dict"],
            [{"layouter": "section"}],
            [{"type": ""}],
            [{"type": 7}],
        ],
    )
    async def test_malformed_entries_skipped(
        self, mock_ctx: MagicMock, mock_client: AsyncMock, layouts: object
    ) -> None:
        mock_client.get.return_value = {
            "data": {"attributes": {"title": "D", "renderingLayouts": layouts}}
        }

        detail = await get_document(
            mock_ctx, project_id="MyProj", space_id="Design", document_name="D"
        )

        assert detail.rendering_layout_types == []

    async def test_layout_types_stay_out_of_custom_fields(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.get.return_value = {
            "data": {
                "attributes": {
                    "title": "D",
                    "renderingLayouts": [{"type": "task", "layouter": "section"}],
                }
            }
        }

        detail = await get_document(
            mock_ctx, project_id="MyProj", space_id="Design", document_name="D"
        )

        assert detail.custom_fields == {}
