"""Work item document-membership move tool tests."""

from __future__ import annotations

import inspect
from typing import Annotated, get_type_hints
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import TypeAdapter, ValidationError

from mcp_server_polarion.core.exceptions import (
    PolarionAuthError,
    PolarionError,
    PolarionNotFoundError,
)
from mcp_server_polarion.models import (
    WorkItemMoveResult,
)
from mcp_server_polarion.tools.moves import (
    _build_move_to_document_payload,
    move_work_item_from_document,
    move_work_item_to_document,
)


class TestBuildMoveToDocumentPayload:
    """Private ``_build_move_to_document_payload`` helper."""

    def test_minimal_payload_with_previous_part(self) -> None:
        payload = _build_move_to_document_payload(
            project_id="MyProj",
            target_space_id="Requirements",
            target_document_name="SRS",
            previous_part_id="workitem_MCPT-001",
            next_part_id=None,
        )

        # NOT JSON:API — flat object with two top-level keys.
        assert payload == {
            "targetDocument": "MyProj/Requirements/SRS",
            "previousPart": "MyProj/Requirements/SRS/workitem_MCPT-001",
        }

    def test_minimal_payload_with_next_part(self) -> None:
        payload = _build_move_to_document_payload(
            project_id="MyProj",
            target_space_id="_default",
            target_document_name="My Doc",
            previous_part_id=None,
            next_part_id="heading_MCPT-9",
        )

        assert payload == {
            "targetDocument": "MyProj/_default/My Doc",
            "nextPart": "MyProj/_default/My Doc/heading_MCPT-9",
        }
        # previousPart and nextPart mutually exclusive in body.
        assert "previousPart" not in payload

    def test_document_name_with_slashes_preserved_verbatim(self) -> None:
        # JSON body IDs must NOT be URL-encoded — only URL paths are.
        payload = _build_move_to_document_payload(
            project_id="MyProj",
            target_space_id="Design",
            target_document_name="Folder/Sub Doc",
            previous_part_id="workitem_MCPT-2",
            next_part_id=None,
        )

        assert payload["targetDocument"] == "MyProj/Design/Folder/Sub Doc"
        assert payload["previousPart"] == "MyProj/Design/Folder/Sub Doc/workitem_MCPT-2"

    def test_payload_omits_position_keys_when_both_none(self) -> None:
        # Omit both position keys = append at end of target document.
        payload = _build_move_to_document_payload(
            project_id="MyProj",
            target_space_id="S",
            target_document_name="D",
            previous_part_id=None,
            next_part_id=None,
        )

        assert payload == {"targetDocument": "MyProj/S/D"}
        assert "previousPart" not in payload
        assert "nextPart" not in payload

    def test_helper_rejects_both_positions(self) -> None:
        with pytest.raises(ValueError, match="at most one"):
            _build_move_to_document_payload(
                project_id="MyProj",
                target_space_id="S",
                target_document_name="D",
                previous_part_id="workitem_MCPT-2",
                next_part_id="workitem_MCPT-3",
            )


class TestMoveWorkItemToDocumentPositionValidation:
    """At-most-one-of-position rule."""

    async def test_neither_position_appends_at_end(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        result = await move_work_item_to_document(
            mock_ctx,
            project_id="MyProj",
            work_item_id="MCPT-1",
            target_space_id="S",
            target_document_name="D",
            previous_part_id=None,
            next_part_id=None,
            dry_run=True,
        )
        assert result.dry_run is True
        assert result.payload_preview is not None
        assert "previousPart" not in result.payload_preview
        assert "nextPart" not in result.payload_preview
        mock_client.post.assert_not_called()

    async def test_both_positions_raise_value_error(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        with pytest.raises(ValueError, match="at most one"):
            await move_work_item_to_document(
                mock_ctx,
                project_id="MyProj",
                work_item_id="MCPT-1",
                target_space_id="S",
                target_document_name="D",
                previous_part_id="workitem_MCPT-2",
                next_part_id="workitem_MCPT-3",
                dry_run=False,
            )
        mock_client.post.assert_not_called()

    async def test_previous_only_passes_validation(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        result = await move_work_item_to_document(
            mock_ctx,
            project_id="MyProj",
            work_item_id="MCPT-1",
            target_space_id="S",
            target_document_name="D",
            previous_part_id="workitem_MCPT-2",
            next_part_id=None,
            dry_run=True,
        )
        assert result.dry_run is True

    async def test_next_only_passes_validation(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        result = await move_work_item_to_document(
            mock_ctx,
            project_id="MyProj",
            work_item_id="MCPT-1",
            target_space_id="S",
            target_document_name="D",
            previous_part_id=None,
            next_part_id="workitem_MCPT-2",
            dry_run=True,
        )
        assert result.dry_run is True


class TestMoveWorkItemToDocumentDryRun:
    """``move_work_item_to_document`` with ``dry_run=True``."""

    async def test_dry_run_returns_payload_without_calling_post(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        result = await move_work_item_to_document(
            mock_ctx,
            project_id="MyProj",
            work_item_id="MCPT-42",
            target_space_id="Requirements",
            target_document_name="SRS",
            previous_part_id="workitem_MCPT-1",
            next_part_id=None,
            dry_run=True,
        )

        mock_client.post.assert_not_called()
        assert isinstance(result, WorkItemMoveResult)
        assert result.moved is False
        assert result.dry_run is True
        assert result.payload_preview is not None
        assert isinstance(result.payload_preview, dict)
        assert result.payload_preview["targetDocument"] == "MyProj/Requirements/SRS"


class TestMoveWorkItemToDocumentHappyPath:
    """Successful ``move_work_item_to_document`` call."""

    async def test_returns_moved_true_on_204(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        # client.post return {} on 204 No Content.
        mock_client.post.return_value = {}

        result = await move_work_item_to_document(
            mock_ctx,
            project_id="MyProj",
            work_item_id="MCPT-42",
            target_space_id="Requirements",
            target_document_name="SRS",
            previous_part_id="workitem_MCPT-1",
            next_part_id=None,
            dry_run=False,
        )

        assert isinstance(result, WorkItemMoveResult)
        assert result.moved is True
        assert result.dry_run is False
        assert result.payload_preview is None

    async def test_post_called_with_correct_path_and_body(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.post.return_value = {}

        await move_work_item_to_document(
            mock_ctx,
            project_id="MyProj",
            work_item_id="MCPT-42",
            target_space_id="Requirements",
            target_document_name="My Doc",
            previous_part_id="workitem_MCPT-1",
            next_part_id=None,
            dry_run=False,
        )

        args, kwargs = mock_client.post.call_args
        # Path use work item ID, URL-encoded segments.
        expected_path = "/projects/MyProj/workitems/MCPT-42/actions/moveToDocument"
        assert args == (expected_path,)
        body = kwargs["json"]
        assert body == {
            "targetDocument": "MyProj/Requirements/My Doc",
            "previousPart": "MyProj/Requirements/My Doc/workitem_MCPT-1",
        }

    async def test_path_url_encodes_special_chars_in_project_id(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        # project_id run through encode_path_segment.
        mock_client.post.return_value = {}

        await move_work_item_to_document(
            mock_ctx,
            project_id="My Proj",
            work_item_id="MCPT-1",
            target_space_id="S",
            target_document_name="D",
            previous_part_id="workitem_MCPT-2",
            next_part_id=None,
            dry_run=False,
        )

        args, _ = mock_client.post.call_args
        assert args == ("/projects/My%20Proj/workitems/MCPT-1/actions/moveToDocument",)


class TestMoveWorkItemToDocumentErrorMapping:
    """Domain exceptions mapped at tool layer."""

    async def test_401_raises_permission_error(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.post.side_effect = PolarionAuthError("auth", status_code=401)

        with pytest.raises(PermissionError):
            await move_work_item_to_document(
                mock_ctx,
                project_id="MyProj",
                work_item_id="MCPT-1",
                target_space_id="S",
                target_document_name="D",
                previous_part_id="workitem_MCPT-2",
                next_part_id=None,
                dry_run=False,
            )

    async def test_403_names_target_document_status(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        # Live-verified: reviewed target document 403 move; server detail blame
        # permissions, so status must reach model too.
        mock_client.post.side_effect = PolarionAuthError(
            "Cannot move Work Item(s) to a Document due to limited permissions.",
            status_code=403,
        )
        mock_client.get.return_value = {"data": {"attributes": {"status": "reviewed"}}}

        with pytest.raises(PermissionError) as excinfo:
            await move_work_item_to_document(
                mock_ctx,
                project_id="MyProj",
                work_item_id="MCPT-1",
                target_space_id="S",
                target_document_name="D",
                previous_part_id=None,
                next_part_id=None,
                dry_run=False,
            )

        message = str(excinfo.value)
        assert "due to limited permissions." in message
        assert "'S/D' status is 'reviewed'" in message

    async def test_403_survives_status_lookup_failure(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.post.side_effect = PolarionAuthError("denied", status_code=403)
        mock_client.get.side_effect = PolarionError("lookup down", status_code=500)

        with pytest.raises(PermissionError, match="denied") as excinfo:
            await move_work_item_to_document(
                mock_ctx,
                project_id="MyProj",
                work_item_id="MCPT-1",
                target_space_id="S",
                target_document_name="D",
                previous_part_id=None,
                next_part_id=None,
                dry_run=False,
            )

        assert "lookup down" not in str(excinfo.value)

    async def test_404_raises_value_error(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.post.side_effect = PolarionNotFoundError(
            "not found", status_code=404
        )

        with pytest.raises(ValueError, match="not found"):
            await move_work_item_to_document(
                mock_ctx,
                project_id="MyProj",
                work_item_id="MCPT-ghost",
                target_space_id="S",
                target_document_name="D",
                previous_part_id="workitem_MCPT-2",
                next_part_id=None,
                dry_run=False,
            )

    async def test_other_error_raises_runtime_error(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.post.side_effect = PolarionError("boom", status_code=500)

        with pytest.raises(RuntimeError, match="boom"):
            await move_work_item_to_document(
                mock_ctx,
                project_id="MyProj",
                work_item_id="MCPT-1",
                target_space_id="S",
                target_document_name="D",
                previous_part_id="workitem_MCPT-2",
                next_part_id=None,
                dry_run=False,
            )


class TestMoveWorkItemToDocumentFieldValidation:
    """``min_length=1`` constraints on required parameters."""

    @staticmethod
    def _adapter_for(param_name: str) -> TypeAdapter[object]:
        hints = get_type_hints(move_work_item_to_document)
        sig = inspect.signature(move_work_item_to_document)
        field_info = sig.parameters[param_name].default
        return TypeAdapter(Annotated[hints[param_name], field_info])

    def test_work_item_id_rejects_empty_string(self) -> None:
        with pytest.raises(ValidationError):
            self._adapter_for("work_item_id").validate_python("")

    def test_target_space_id_rejects_empty_string(self) -> None:
        with pytest.raises(ValidationError):
            self._adapter_for("target_space_id").validate_python("")

    def test_target_document_name_rejects_empty_string(self) -> None:
        with pytest.raises(ValidationError):
            self._adapter_for("target_document_name").validate_python("")

    def test_work_item_id_accepts_non_empty(self) -> None:
        assert self._adapter_for("work_item_id").validate_python("MCPT-1") == "MCPT-1"


class TestMoveWorkItemFromDocumentDryRun:
    """``move_work_item_from_document`` with ``dry_run=True``."""

    async def test_dry_run_returns_empty_payload_without_calling_post(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        result = await move_work_item_from_document(
            mock_ctx,
            project_id="MyProj",
            work_item_id="MCPT-42",
            dry_run=True,
        )

        mock_client.post.assert_not_called()
        assert isinstance(result, WorkItemMoveResult)
        assert result.moved is False
        assert result.dry_run is True
        # moveFromDocument has no body — payload preview = empty dict.
        assert result.payload_preview == {}


class TestMoveWorkItemFromDocumentHappyPath:
    """Successful ``move_work_item_from_document`` call."""

    async def test_returns_moved_true_on_204(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.post.return_value = {}

        result = await move_work_item_from_document(
            mock_ctx,
            project_id="MyProj",
            work_item_id="MCPT-42",
            dry_run=False,
        )

        assert isinstance(result, WorkItemMoveResult)
        assert result.moved is True
        assert result.dry_run is False
        assert result.payload_preview is None

    async def test_post_called_with_correct_path_and_no_body(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.post.return_value = {}

        await move_work_item_from_document(
            mock_ctx,
            project_id="MyProj",
            work_item_id="MCPT-42",
            dry_run=False,
        )

        args, kwargs = mock_client.post.call_args
        expected_path = "/projects/MyProj/workitems/MCPT-42/actions/moveFromDocument"
        assert args == (expected_path,)
        # API spec: "send the request without a request body and any parameters".
        assert kwargs.get("json") is None

    async def test_path_url_encodes_special_chars(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.post.return_value = {}

        await move_work_item_from_document(
            mock_ctx,
            project_id="My Proj",
            work_item_id="MCPT-1",
            dry_run=False,
        )

        args, _ = mock_client.post.call_args
        assert args == (
            "/projects/My%20Proj/workitems/MCPT-1/actions/moveFromDocument",
        )


class TestMoveWorkItemFromDocumentErrorMapping:
    """Domain exceptions mapped at tool layer."""

    async def test_401_raises_permission_error(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.post.side_effect = PolarionAuthError("auth", status_code=401)

        with pytest.raises(PermissionError):
            await move_work_item_from_document(
                mock_ctx,
                project_id="MyProj",
                work_item_id="MCPT-1",
                dry_run=False,
            )

    async def test_404_raises_value_error(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.post.side_effect = PolarionNotFoundError(
            "not found", status_code=404
        )

        with pytest.raises(ValueError, match="not found"):
            await move_work_item_from_document(
                mock_ctx,
                project_id="MyProj",
                work_item_id="MCPT-ghost",
                dry_run=False,
            )

    async def test_400_already_detached_raises_runtime_error(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        # Detach already free-floating item 400 → RuntimeError.
        mock_client.post.side_effect = PolarionError(
            "Work item is not in a Document", status_code=400
        )

        with pytest.raises(RuntimeError, match="not in a Document"):
            await move_work_item_from_document(
                mock_ctx,
                project_id="MyProj",
                work_item_id="MCPT-1",
                dry_run=False,
            )

    async def test_other_error_raises_runtime_error(
        self, mock_ctx: MagicMock, mock_client: AsyncMock
    ) -> None:
        mock_client.post.side_effect = PolarionError("boom", status_code=500)

        with pytest.raises(RuntimeError, match="boom"):
            await move_work_item_from_document(
                mock_ctx,
                project_id="MyProj",
                work_item_id="MCPT-1",
                dry_run=False,
            )


class TestMoveWorkItemFromDocumentFieldValidation:
    """``min_length=1`` on required ``work_item_id`` parameter."""

    @staticmethod
    def _adapter_for(param_name: str) -> TypeAdapter[object]:
        hints = get_type_hints(move_work_item_from_document)
        sig = inspect.signature(move_work_item_from_document)
        field_info = sig.parameters[param_name].default
        return TypeAdapter(Annotated[hints[param_name], field_info])

    def test_work_item_id_rejects_empty_string(self) -> None:
        with pytest.raises(ValidationError):
            self._adapter_for("work_item_id").validate_python("")

    def test_work_item_id_accepts_non_empty(self) -> None:
        assert self._adapter_for("work_item_id").validate_python("MCPT-1") == "MCPT-1"


def _doc_text(tool: object) -> str:
    return " ".join((getattr(tool, "__doc__", None) or "").split())


class TestMoveDocstringContracts:
    """Live-probed facts (testdrive, 2026-11-16) the docstrings must keep."""

    def test_from_document_says_headings_cannot_be_detached(self) -> None:
        # Live: moveFromDocument on a heading, placed or orphan = rejected.
        text = _doc_text(move_work_item_from_document)
        assert "Headings cannot be detached" in text
        assert "detachable" not in text

    def test_to_document_warns_structure_role_links_dropped(self) -> None:
        # Live: move-in drop item's links of document structure role.
        text = _doc_text(move_work_item_to_document)
        assert "the move drops the item's existing links of that role" in text
        assert "reports created but is NOT persisted" in text
