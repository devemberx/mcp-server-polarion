"""JSON:API response -> Pydantic model parsers + relationship/id extractors.
Read side only; description/text values pass through as raw HTML for
unchanged round-trip.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final, Literal, TypedDict

from mcp_server_polarion.models import (
    Attachment,
    Comment,
    EnumOption,
    Hyperlink,
    PaginatedResult,
    TestRecordDetail,
    TestRecordSummary,
    TestRunDetail,
    TestRunSummary,
    WorkItemDetail,
    WorkItemLink,
    WorkItemSummary,
)
from mcp_server_polarion.tools._shared.custom_fields import (
    STANDARD_TEST_RUN_ATTRIBUTES,
    STANDARD_WORK_ITEM_ATTRIBUTES,
    extract_custom_fields,
)
from mcp_server_polarion.tools._shared.helpers import safe_float, safe_str
from mcp_server_polarion.tools._shared.pagination import make_page


class WorkItemSummaryKwargs(TypedDict):
    """Kwargs shape from ``parse_work_item_summary_kwargs``."""

    id: str
    title: str
    type: str
    status: str
    priority: str
    updated: str
    space_id: str
    document_name: str
    author_name: str


def extract_relationship_id(
    relationships: dict[str, object],
    rel_name: str,
) -> str:
    """Named relationship ``data.id``, or ``""`` if absent."""
    rel = relationships.get(rel_name, {})
    if isinstance(rel, dict):
        inner = rel.get("data")
        if isinstance(inner, dict):
            return safe_str(inner.get("id", ""))
    return ""


def extract_relationship_ids(
    relationships: dict[str, object],
    rel_name: str,
) -> list[str]:
    """To-many relationship ``data[].id`` list (declaration order)."""
    rel = relationships.get(rel_name, {})
    if not isinstance(rel, dict):
        return []
    data = rel.get("data")
    if not isinstance(data, list):
        return []
    ids: list[str] = []
    for entry in data:
        if isinstance(entry, dict):
            entry_id = safe_str(entry.get("id", ""))
            if entry_id:
                ids.append(entry_id)
    return ids


def split_module_id(module_full_id: str) -> tuple[str, str]:
    """Split ``{proj}/{space}/{doc}`` into (space_id, document_name); ``doc``
    may contain ``/``. ``("", "")`` if under three segments.
    """
    if not module_full_id:
        return ("", "")
    parts = module_full_id.split("/", 2)
    expected_segments = 3
    if len(parts) < expected_segments:
        return ("", "")
    return (parts[1], parts[2])


def extract_short_id(full_id: str) -> str:
    """Strip path prefix from JSON:API id (``"p/MCPT-001"`` → ``"MCPT-001"``)."""
    if "/" not in full_id:
        return full_id
    return full_id.rsplit("/", maxsplit=1)[-1]


def _collect_created_ids(response: dict[str, object]) -> list[str]:
    """``data[].id`` verbatim, echo order; malformed entries skipped."""
    data = response.get("data")
    if not isinstance(data, list):
        return []
    ids: list[str] = []
    for item in data:
        if isinstance(item, dict):
            full_id = safe_str(item.get("id", ""))
            if full_id:
                ids.append(full_id)
    return ids


def _guard_created_count(
    ids: list[str], *, expected_count: int, list_tool: str
) -> None:
    """201 echo count != submission count = possible partial create --
    silently short id list would hide it. Fail loud, name the verify tool.
    """
    if len(ids) != expected_count:
        raise RuntimeError(
            f"Polarion accepted the bulk create but returned {len(ids)} "
            f"ids for {expected_count} submitted entries. The batch may be "
            f"partially created; verify with {list_tool} before retrying."
        )


def extract_created_short_ids(
    response: dict[str, object], *, expected_count: int, list_tool: str
) -> list[str]:
    """Short resource ids from bulk 201 response; rely on Polarion echoing
    ``data`` in submission order (count guard catch missing ids, not
    reordered).
    """
    ids = [extract_short_id(full_id) for full_id in _collect_created_ids(response)]
    _guard_created_count(ids, expected_count=expected_count, list_tool=list_tool)
    return ids


def extract_created_full_ids(
    response: dict[str, object], *, expected_count: int, list_tool: str
) -> list[str]:
    """Verbatim resource ids from bulk 201 response -- composite ids
    (testrecord project/testRun/testCaseProject/testCaseId/iteration,
    linkedworkitem 5-segment) lose context under
    ``extract_created_short_ids`` rsplit. Collect as-is, never split.
    """
    ids = _collect_created_ids(response)
    _guard_created_count(ids, expected_count=expected_count, list_tool=list_tool)
    return ids


def parse_included_work_item_map(
    response: dict[str, object],
) -> dict[str, dict[str, object]]:
    """Full work-item ID → included resource dict from response."""
    work_item_map: dict[str, dict[str, object]] = {}
    included = response.get("included", [])
    if isinstance(included, list):
        for inc in included:
            if isinstance(inc, dict) and inc.get("type") == "workitems":
                work_item_map[safe_str(inc.get("id", ""))] = inc
    return work_item_map


def parse_included_user_name_map(response: dict[str, object]) -> dict[str, str]:
    """User ID → display name from included ``users`` resources."""
    user_map: dict[str, str] = {}
    included = response.get("included", [])
    if isinstance(included, list):
        for inc in included:
            if isinstance(inc, dict) and inc.get("type") == "users":
                user_id = safe_str(inc.get("id", ""))
                if not user_id:
                    # "" key would join with absent-author "" → phantom editor.
                    continue
                attrs = inc.get("attributes", {})
                name = attrs.get("name", "") if isinstance(attrs, dict) else ""
                user_map[user_id] = safe_str(name)
    return user_map


def parse_work_item_summary_kwargs(
    item: dict[str, object],
    user_names: Mapping[str, str] | None = None,
) -> WorkItemSummaryKwargs:
    """``WorkItemSummary`` kwargs from JSON:API resource; shared base so
    ``WorkItemDetail`` stay superset (author_id/assignee_ids add on detail).
    ``user_names`` map full author id → display name (from included ``users``).
    """
    attributes = item.get("attributes", {})
    if not isinstance(attributes, dict):
        attributes = {}
    relationships = item.get("relationships", {})
    if not isinstance(relationships, dict):
        relationships = {}

    module_id = extract_relationship_id(relationships, "module")
    space_id, document_name = split_module_id(module_id)
    author_full = extract_relationship_id(relationships, "author")

    return {
        "id": extract_short_id(safe_str(item.get("id", ""))),
        "title": safe_str(attributes.get("title", "")),
        "type": safe_str(attributes.get("type", "")),
        "status": safe_str(attributes.get("status", "")),
        "priority": safe_str(attributes.get("priority", "")),
        "updated": safe_str(attributes.get("updated", "")),
        "space_id": space_id,
        "document_name": document_name,
        "author_name": (user_names or {}).get(author_full, ""),
    }


def parse_hyperlinks(value: object) -> list[Hyperlink]:
    """Parse ``attributes.hyperlinks`` into ``Hyperlink`` models (no-uri skipped)."""
    if not isinstance(value, list):
        return []
    links: list[Hyperlink] = []
    for entry in value:
        if not isinstance(entry, dict):
            continue
        uri = safe_str(entry.get("uri", ""))
        if not uri:
            continue
        links.append(
            Hyperlink(
                role=safe_str(entry.get("role", "")),
                title=safe_str(entry.get("title", "")),
                uri=uri,
            )
        )
    return links


def parse_work_item_detail(
    item: dict[str, object],
    *,
    project_id: str,
    fallback_id: str = "",
    user_names: Mapping[str, str] | None = None,
) -> WorkItemDetail:
    """JSON:API work-item resource → ``WorkItemDetail``. Expect
    ``WORK_ITEM_DETAIL_FIELDS`` + ``include=assignee,author``; description
    pass through as raw HTML, round-trip unchanged. ``user_names`` map full
    user id → display name (author + assignee, from included ``users``).
    """
    attributes = item.get("attributes", {})
    if not isinstance(attributes, dict):
        attributes = {}
    relationships = item.get("relationships", {})
    if not isinstance(relationships, dict):
        relationships = {}

    desc_obj = attributes.get("description", {})
    desc_html = ""
    if isinstance(desc_obj, dict):
        desc_html = safe_str(desc_obj.get("value", ""))

    summary_kwargs = parse_work_item_summary_kwargs(item, user_names)
    if not summary_kwargs["id"]:
        summary_kwargs["id"] = fallback_id

    author_full = extract_relationship_id(relationships, "author")
    # user_names keyed full id; resolve name before extract_short_id.
    assignee_full = extract_relationship_ids(relationships, "assignee")
    assignee_ids = [extract_short_id(uid) for uid in assignee_full]
    assignee_names = [(user_names or {}).get(uid, "") for uid in assignee_full]
    return WorkItemDetail(
        **summary_kwargs,
        description_html=desc_html,
        project_id=project_id,
        author_id=extract_short_id(author_full),
        assignee_ids=assignee_ids,
        assignee_names=assignee_names,
        created=safe_str(attributes.get("created", "")),
        resolution=safe_str(attributes.get("resolution", "")),
        severity=safe_str(attributes.get("severity", "")),
        outline_number=safe_str(attributes.get("outlineNumber", "")),
        hyperlinks=parse_hyperlinks(attributes.get("hyperlinks")),
        custom_fields=extract_custom_fields(attributes, STANDARD_WORK_ITEM_ATTRIBUTES),
    )


def summary_to_back_link(summary: WorkItemSummary) -> WorkItemLink:
    """Lift ``linkedWorkItems:`` query result to back link; query expose
    no role/suspect → ``role=None``, ``suspect=False``.
    """
    return WorkItemLink(
        id=summary.id,
        title=summary.title,
        role=None,
        direction="back",
        suspect=False,
        type=summary.type,
        status=summary.status,
        space_id=summary.space_id,
        document_name=summary.document_name,
    )


def parse_work_item_summaries(
    data: object,
    user_names: Mapping[str, str] | None = None,
) -> list[WorkItemSummary]:
    """JSON:API ``data`` array → ``WorkItemSummary`` models. ``user_names``
    map full author id → display name (from included ``users``).
    """
    items: list[WorkItemSummary] = []
    if not isinstance(data, list):
        return items

    for item in data:
        if not isinstance(item, dict):
            continue
        kwargs = parse_work_item_summary_kwargs(item, user_names)
        items.append(WorkItemSummary(**kwargs))
    return items


class TestRecordSummaryKwargs(TypedDict):
    """Kwargs shape from ``parse_test_record_summary_kwargs``."""

    id: str
    test_case_id: str
    iteration: int
    result: str
    executed: str
    duration: float
    executed_by_name: str
    defect_id: str


# record id = projectId/testRunId/testCaseProjectId/testCaseId/iteration.
RECORD_ID_SEGMENTS: Final = 5


def _record_id_iteration(record_id: str) -> int:
    """Last id segment as int, 0 if malformed. Record POSTed without ``result``
    ships no ``attributes`` block — id = only iteration source.
    """
    segments = record_id.split("/")
    # isdecimal, not isdigit: superscript digits pass isdigit, int() reject.
    if len(segments) == RECORD_ID_SEGMENTS and segments[-1].isdecimal():
        return int(segments[-1])
    return 0


def parse_test_record_summary_kwargs(
    item: dict[str, object],
    user_names: dict[str, str],
) -> TestRecordSummaryKwargs:
    """``TestRecordSummary`` kwargs from JSON:API resource; ``user_names``
    map full user id → display name (from included ``users``). Work-item
    targets keep full ids from relationships. Record id read only for
    ``iteration`` when attribute absent (see :func:`_record_id_iteration`).
    """
    attributes = item.get("attributes", {})
    if not isinstance(attributes, dict):
        attributes = {}
    relationships = item.get("relationships", {})
    if not isinstance(relationships, dict):
        relationships = {}

    record_id = safe_str(item.get("id", ""))
    iteration = attributes.get("iteration", _record_id_iteration(record_id))
    executed_by_id = extract_relationship_id(relationships, "executedBy")
    return {
        "id": record_id,
        "test_case_id": extract_relationship_id(relationships, "testCase"),
        # bool is int subclass -- reject as iteration.
        "iteration": iteration
        if isinstance(iteration, int) and not isinstance(iteration, bool)
        else 0,
        "result": safe_str(attributes.get("result", "")),
        "executed": safe_str(attributes.get("executed", "")),
        "duration": safe_float(attributes.get("duration", 0.0)),
        "executed_by_name": user_names.get(executed_by_id, ""),
        "defect_id": extract_relationship_id(relationships, "defect"),
    }


def parse_test_record_summaries(
    response: dict[str, object],
) -> list[TestRecordSummary]:
    """Test-records list response → ``TestRecordSummary`` models. Take whole
    response (not just ``data``) to resolve executedBy names from included
    ``users``.
    """
    user_names = parse_included_user_name_map(response)
    data = response.get("data", [])
    items: list[TestRecordSummary] = []
    if not isinstance(data, list):
        return items

    for item in data:
        if not isinstance(item, dict):
            continue
        items.append(
            TestRecordSummary(**parse_test_record_summary_kwargs(item, user_names))
        )
    return items


class TestRunSummaryKwargs(TypedDict):
    """Kwargs shape from ``parse_test_run_summary_kwargs``."""

    id: str
    title: str
    type: str
    status: str
    finished_on: str
    updated: str
    author_name: str
    is_template: bool
    group_id: str
    template_id: str


def parse_test_run_summary_kwargs(
    item: dict[str, object],
    user_names: dict[str, str],
) -> TestRunSummaryKwargs:
    """``TestRunSummary`` kwargs from JSON:API resource; ``user_names`` map
    full author id → display name (from included ``users``).
    """
    attributes = item.get("attributes", {})
    if not isinstance(attributes, dict):
        attributes = {}
    relationships = item.get("relationships", {})
    if not isinstance(relationships, dict):
        relationships = {}

    author_id = extract_relationship_id(relationships, "author")
    return {
        "id": extract_short_id(safe_str(item.get("id", ""))),
        "title": safe_str(attributes.get("title", "")),
        "type": safe_str(attributes.get("type", "")),
        "status": safe_str(attributes.get("status", "")),
        "finished_on": safe_str(attributes.get("finishedOn", "")),
        "updated": safe_str(attributes.get("updated", "")),
        "author_name": user_names.get(author_id, ""),
        "is_template": bool(attributes.get("isTemplate", False)),
        "group_id": safe_str(attributes.get("groupId", "")),
        "template_id": extract_short_id(
            extract_relationship_id(relationships, "template")
        ),
    }


def parse_test_record_detail(
    item: dict[str, object],
    *,
    project_id: str,
    test_run_id: str,
    user_names: Mapping[str, str] | None = None,
) -> TestRecordDetail:
    """JSON:API testrecord resource → ``TestRecordDetail``. Expect
    ``TEST_RECORD_DETAIL_FIELDS`` + ``include=executedBy``; comment pass
    through as raw HTML, round-trip unchanged. ``user_names`` map full
    user id → display name (from included ``users``).
    """
    attributes = item.get("attributes", {})
    if not isinstance(attributes, dict):
        attributes = {}
    relationships = item.get("relationships", {})
    if not isinstance(relationships, dict):
        relationships = {}

    comment_obj = attributes.get("comment", {})
    comment_html = ""
    if isinstance(comment_obj, dict):
        comment_html = safe_str(comment_obj.get("value", ""))

    summary_kwargs = parse_test_record_summary_kwargs(item, dict(user_names or {}))

    return TestRecordDetail(
        **summary_kwargs,
        project_id=project_id,
        test_run_id=test_run_id,
        # Name lookup (summary kwargs) key full id; output short, parity author_id.
        executed_by_id=extract_short_id(
            extract_relationship_id(relationships, "executedBy")
        ),
        test_case_revision=safe_str(attributes.get("testCaseRevision", "")),
        comment_html=comment_html,
    )


def parse_test_run_summaries(response: dict[str, object]) -> list[TestRunSummary]:
    """Test-runs list response → ``TestRunSummary`` models. Take whole
    response (not just ``data``) to resolve author names from included
    ``users``.
    """
    user_names = parse_included_user_name_map(response)
    data = response.get("data", [])
    items: list[TestRunSummary] = []
    if not isinstance(data, list):
        return items

    for item in data:
        if not isinstance(item, dict):
            continue
        items.append(TestRunSummary(**parse_test_run_summary_kwargs(item, user_names)))
    return items


def parse_test_run_detail(
    item: dict[str, object],
    *,
    project_id: str,
    fallback_id: str = "",
    user_names: Mapping[str, str] | None = None,
) -> TestRunDetail:
    """JSON:API testrun resource → ``TestRunDetail``. Expect
    ``TEST_RUN_DETAIL_FIELDS`` + ``include=author``; homePageContent pass
    through as raw HTML, round-trip unchanged. ``user_names`` map full
    user id → display name (from included ``users``).
    """
    attributes = item.get("attributes", {})
    if not isinstance(attributes, dict):
        attributes = {}
    relationships = item.get("relationships", {})
    if not isinstance(relationships, dict):
        relationships = {}

    body_obj = attributes.get("homePageContent", {})
    body_html = ""
    if isinstance(body_obj, dict):
        body_html = safe_str(body_obj.get("value", ""))

    summary_kwargs = parse_test_run_summary_kwargs(item, dict(user_names or {}))
    if not summary_kwargs["id"]:
        summary_kwargs["id"] = fallback_id

    author_full = extract_relationship_id(relationships, "author")
    space_id, document_name = split_module_id(
        extract_relationship_id(relationships, "document")
    )
    return TestRunDetail(
        **summary_kwargs,
        project_id=project_id,
        author_id=extract_short_id(author_full),
        created=safe_str(attributes.get("created", "")),
        space_id=space_id,
        document_name=document_name,
        query=safe_str(attributes.get("query", "")),
        select_test_cases_by=safe_str(attributes.get("selectTestCasesBy", "")),
        use_report_from_template=bool(attributes.get("useReportFromTemplate", False)),
        content_html=body_html,
        custom_fields=extract_custom_fields(attributes, STANDARD_TEST_RUN_ATTRIBUTES),
    )


def _parse_comment(item: dict[str, object], user_names: Mapping[str, str]) -> Comment:
    """``Comment`` from JSON:API resource (short relationship IDs); ``user_names``
    map full author id → display name (from included ``users``).
    """
    attributes_raw = item.get("attributes")
    attributes: dict[str, object] = (
        attributes_raw if isinstance(attributes_raw, dict) else {}
    )
    relationships_raw = item.get("relationships")
    relationships: dict[str, object] = (
        relationships_raw if isinstance(relationships_raw, dict) else {}
    )

    text_value = ""
    text_format: Literal["text/html", "text/plain"] = "text/html"
    text_attr = attributes.get("text")
    if isinstance(text_attr, dict):
        text_value = safe_str(text_attr.get("value", ""))
        raw_format = safe_str(text_attr.get("type", "text/html"))
        text_format = "text/plain" if raw_format == "text/plain" else "text/html"

    author_full = extract_relationship_id(relationships, "author")
    parent_full = extract_relationship_id(relationships, "parentComment")
    child_full = extract_relationship_ids(relationships, "childComments")

    return Comment(
        id=extract_short_id(safe_str(item.get("id", ""))),
        created=safe_str(attributes.get("created", "")),
        resolved=bool(attributes.get("resolved", False)),
        title=safe_str(attributes.get("title", "")),
        text=text_value,
        text_format=text_format,
        author_name=user_names.get(author_full, ""),
        parent_comment_id=extract_short_id(parent_full) or None,
        child_comment_ids=[extract_short_id(c) for c in child_full],
    )


def parse_comments_page(
    response: dict[str, object], page_number: int, page_size: int
) -> PaginatedResult[Comment]:
    """JSON:API comments response → ``PaginatedResult`` page; shared by
    document- and work-item comment list tools.
    """
    user_names = parse_included_user_name_map(response)
    raw_data = response.get("data", [])
    comment_items: list[Comment] = []
    if isinstance(raw_data, list):
        for entry in raw_data:
            if isinstance(entry, dict):
                comment_items.append(_parse_comment(entry, user_names))

    return make_page(comment_items, response, page_number, page_size)


def _parse_attachment(
    item: dict[str, object], user_names: Mapping[str, str]
) -> Attachment:
    """``Attachment`` from JSON:API resource; ``id`` is ``attributes.id``
    (bare filename token), not the 4-segment resource id. ``user_names`` map
    full author id → display name (from included ``users``).
    """
    attributes_raw = item.get("attributes")
    attributes: dict[str, object] = (
        attributes_raw if isinstance(attributes_raw, dict) else {}
    )
    relationships_raw = item.get("relationships")
    relationships: dict[str, object] = (
        relationships_raw if isinstance(relationships_raw, dict) else {}
    )

    length = attributes.get("length", 0)
    if not isinstance(length, int):
        # length typed object -- non-int payload fall back to 0, not raise.
        length = 0

    author_full = extract_relationship_id(relationships, "author")

    return Attachment(
        id=safe_str(attributes.get("id", "")),
        file_name=safe_str(attributes.get("fileName", "")),
        title=safe_str(attributes.get("title", "")),
        length=length,
        updated=safe_str(attributes.get("updated", "")),
        author_name=user_names.get(author_full, ""),
    )


def parse_attachments_page(
    response: dict[str, object], page_number: int, page_size: int
) -> PaginatedResult[Attachment]:
    """JSON:API document/work-item attachments response → ``PaginatedResult`` page."""
    user_names = parse_included_user_name_map(response)
    raw_data = response.get("data", [])
    attachment_items: list[Attachment] = []
    if isinstance(raw_data, list):
        for entry in raw_data:
            if isinstance(entry, dict):
                attachment_items.append(_parse_attachment(entry, user_names))

    return make_page(attachment_items, response, page_number, page_size)


def parse_option_map(data: object) -> dict[str, str]:
    """``getAvailableOptions`` payload → option id → display name.

    Non-string / empty id skipped: they cannot address an option, and both
    the write guard and the read tool prime one cache entry from here — a
    coerced key would accept a value the other writer reject.
    """
    options: dict[str, str] = {}
    if not isinstance(data, list):
        return options
    for entry in data:
        if not isinstance(entry, dict):
            continue
        opt_id = entry.get("id")
        if isinstance(opt_id, str) and opt_id:
            name = entry.get("name")
            options[opt_id] = name if isinstance(name, str) else ""
    return options


def parse_enum_option(entry: dict[str, object]) -> EnumOption:
    """JSON:API enumeration entry → ``EnumOption``; non-bool flags coerce to False."""

    def _bool(key: str) -> bool:
        value = entry.get(key)
        return value if isinstance(value, bool) else False

    return EnumOption(
        id=safe_str(entry.get("id", "")),
        name=safe_str(entry.get("name", "")),
        description=safe_str(entry.get("description", "")),
        default=_bool("default"),
        hidden=_bool("hidden"),
        terminal=_bool("terminal"),
    )


__all__: list[str] = [
    "RECORD_ID_SEGMENTS",
    "WorkItemSummaryKwargs",
    "extract_created_full_ids",
    "extract_created_short_ids",
    "extract_relationship_id",
    "extract_relationship_ids",
    "extract_short_id",
    "parse_attachments_page",
    "parse_comments_page",
    "parse_enum_option",
    "parse_hyperlinks",
    "parse_included_user_name_map",
    "parse_included_work_item_map",
    "parse_option_map",
    "parse_test_record_detail",
    "parse_work_item_detail",
    "parse_work_item_summaries",
    "parse_work_item_summary_kwargs",
    "split_module_id",
    "summary_to_back_link",
]
