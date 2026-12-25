"""``utils/html.py`` — HTML ↔ Markdown conversion edge cases."""

from __future__ import annotations

import pytest

from mcp_server_polarion.utils.html import (
    ALLOWED_ATTRS,
    ALLOWED_TAGS,
    first_anchorless_block,
    html_to_markdown,
    markdown_to_html,
    polarionify_html,
    sanitize_html,
    stamp_block_ids,
    used_layout_indexes,
)


class TestHtmlToMarkdown:
    """HTML → Markdown conversion."""

    def test_simple_paragraph(self) -> None:
        result = html_to_markdown("<p>Hello world</p>")
        assert "Hello world" in result

    def test_multiple_paragraphs(self) -> None:
        html = "<p>First</p><p>Second</p>"
        result = html_to_markdown(html)
        assert "First" in result
        assert "Second" in result

    def test_bold_preserved(self) -> None:
        html = "<p><strong>Bold text</strong></p>"
        result = html_to_markdown(html)
        assert "**Bold text**" in result

    def test_italic_preserved(self) -> None:
        html = "<p><em>italic text</em></p>"
        result = html_to_markdown(html)
        assert "*italic text*" in result

    def test_heading_preserved(self) -> None:
        html = "<h1>Title</h1><p>Body text</p>"
        result = html_to_markdown(html)
        assert "# Title" in result
        assert "Body text" in result

    def test_h2_preserved(self) -> None:
        html = "<h2>Subtitle</h2>"
        result = html_to_markdown(html)
        assert "## Subtitle" in result

    def test_unordered_list_preserved(self) -> None:
        html = "<ul><li>Item 1</li><li>Item 2</li></ul>"
        result = html_to_markdown(html)
        assert "Item 1" in result
        assert "Item 2" in result
        # List markers (*, -, or +).
        lines = [line.strip() for line in result.splitlines() if line.strip()]
        assert any(line.startswith(("* ", "- ", "+ ")) for line in lines)

    def test_ordered_list_preserved(self) -> None:
        html = "<ol><li>First</li><li>Second</li></ol>"
        result = html_to_markdown(html)
        assert "First" in result
        assert "Second" in result

    def test_table_preserved(self) -> None:
        html = (
            "<table><thead><tr><th>A</th><th>B</th></tr></thead>"
            "<tbody><tr><td>1</td><td>2</td></tr></tbody></table>"
        )
        result = html_to_markdown(html)
        assert "A" in result
        assert "B" in result
        assert "|" in result

    def test_link_preserved(self) -> None:
        html = '<p>See <a href="https://example.com">this link</a></p>'
        result = html_to_markdown(html)
        assert "[this link](https://example.com)" in result

    def test_code_preserved(self) -> None:
        html = "<p>Use <code>print()</code> function</p>"
        result = html_to_markdown(html)
        assert "`print()`" in result

    def test_br_tags(self) -> None:
        html = "<p>Line one<br/>Line two</p>"
        result = html_to_markdown(html)
        assert "Line one" in result
        assert "Line two" in result

    def test_empty_string(self) -> None:
        assert html_to_markdown("") == ""

    def test_whitespace_only(self) -> None:
        assert html_to_markdown("   \n\t  ") == ""

    def test_plain_text_passthrough(self) -> None:
        result = html_to_markdown("No HTML here")
        assert "No HTML here" in result

    def test_special_characters_preserved(self) -> None:
        html = "<p>Price: $100 &amp; tax &lt; 10%</p>"
        result = html_to_markdown(html)
        assert "$100" in result
        assert "&" in result

    def test_empty_alt_filled_from_title(self) -> None:
        """``<img title="X">`` (no alt) → ``![X](src)``; ``title`` dropped so
        label appear once.
        """
        html = '<img src="attachment:1-shot.png" title="shot.png"/>'
        result = html_to_markdown(html)
        assert "![shot.png](attachment:1-shot.png)" in result
        assert '"shot.png"' not in result

    def test_empty_alt_filled_from_src_filename(self) -> None:
        """No alt, no title → alt from post-``:`` src segment (clipboard-pasted
        attachments carry no title; filename = only readable label).
        """
        html = (
            '<img src="attachment:1-screenshot-20260512-142738-1.png" '
            'style="max-width: 650px;"/>'
        )
        result = html_to_markdown(html)
        assert (
            "![1-screenshot-20260512-142738-1.png]"
            "(attachment:1-screenshot-20260512-142738-1.png)" in result
        )

    def test_existing_alt_preserved(self) -> None:
        """Img already carrying non-empty alt left alone."""
        html = '<img alt="My picture" src="workitemimg:1-foo.png" title="foo.png"/>'
        result = html_to_markdown(html)
        assert "![My picture](workitemimg:1-foo.png" in result

    def test_non_attachment_img_passes_through(self) -> None:
        """External imgs render verbatim — no attachment-prefix filtering."""
        html = '<p>Before <img src="https://example.com/pic.jpg"/> After</p>'
        result = html_to_markdown(html)
        assert "Before" in result
        assert "After" in result
        # No alt/title to promote — src stay in bare ![](src).
        assert "![](https://example.com/pic.jpg)" in result

    def test_nested_formatting(self) -> None:
        html = "<p><strong><em>bold italic</em></strong></p>"
        result = html_to_markdown(html)
        assert "bold italic" in result


class TestHtmlToMarkdownMergedCells:
    """Tables with ``colspan``/``rowspan`` must produce rectangular GFM."""

    @staticmethod
    def _table_rows(markdown: str) -> list[list[str]]:
        rows: list[list[str]] = []
        for line in markdown.splitlines():
            stripped = line.strip()
            if not stripped.startswith("|"):
                continue
            inner = stripped.strip("|")
            if set(inner.replace("|", "").strip()) <= {"-", " ", ":"}:
                continue  # GFM separator row
            rows.append([cell.strip() for cell in inner.split("|")])
        return rows

    def test_table_colspan_duplicates_value(self) -> None:
        html = (
            "<table><thead><tr><th>A</th><th>B</th><th>C</th></tr></thead>"
            '<tbody><tr><td colspan="2">Merged</td><td>Z</td></tr>'
            "<tr><td>1</td><td>2</td><td>3</td></tr></tbody></table>"
        )
        result = html_to_markdown(html)
        rows = self._table_rows(result)
        assert len(rows) == 3, result
        assert all(len(r) == 3 for r in rows), result
        assert rows[1] == ["Merged", "Merged", "Z"]
        assert rows[2] == ["1", "2", "3"]

    def test_table_rowspan_duplicates_value(self) -> None:
        html = (
            "<table><thead><tr><th>A</th><th>B</th></tr></thead>"
            '<tbody><tr><td rowspan="2">Merged</td><td>X</td></tr>'
            "<tr><td>Y</td></tr></tbody></table>"
        )
        result = html_to_markdown(html)
        rows = self._table_rows(result)
        assert len(rows) == 3, result
        assert all(len(r) == 2 for r in rows), result
        assert rows[1] == ["Merged", "X"]
        assert rows[2] == ["Merged", "Y"]

    def test_table_colspan_and_rowspan(self) -> None:
        html = (
            "<table><thead><tr><th>H1</th><th>H2</th><th>H3</th></tr></thead>"
            "<tbody>"
            '<tr><td colspan="2" rowspan="2">Big</td><td>A</td></tr>'
            "<tr><td>B</td></tr>"
            "<tr><td>1</td><td>2</td><td>3</td></tr>"
            "</tbody></table>"
        )
        result = html_to_markdown(html)
        rows = self._table_rows(result)
        assert len(rows) == 4, result
        assert all(len(r) == 3 for r in rows), result
        assert rows[1] == ["Big", "Big", "A"]
        assert rows[2] == ["Big", "Big", "B"]
        assert rows[3] == ["1", "2", "3"]

    def test_table_rowspan_after_normal_cell(self) -> None:
        html = (
            "<table><thead><tr><th>A</th><th>B</th></tr></thead>"
            "<tbody>"
            '<tr><td>P</td><td rowspan="2">Tall</td></tr>'
            "<tr><td>Q</td></tr>"
            "</tbody></table>"
        )
        result = html_to_markdown(html)
        rows = self._table_rows(result)
        assert len(rows) == 3, result
        assert all(len(r) == 2 for r in rows), result
        assert rows[1] == ["P", "Tall"]
        assert rows[2] == ["Q", "Tall"]

    def test_table_no_merge_unchanged(self) -> None:
        html = (
            "<table><thead><tr><th>A</th><th>B</th></tr></thead>"
            "<tbody><tr><td>1</td><td>2</td></tr></tbody></table>"
        )
        result = html_to_markdown(html)
        rows = self._table_rows(result)
        assert rows == [["A", "B"], ["1", "2"]], result

    def test_table_invalid_span_falls_back_to_one(self) -> None:
        html = (
            '<table><tbody><tr><td colspan="abc" rowspan="">X</td>'
            "<td>Y</td></tr></tbody></table>"
        )
        result = html_to_markdown(html)
        rows = self._table_rows(result)
        assert rows == [["X", "Y"]], result

    def test_table_rowspan_overflow_silently_clipped(self) -> None:
        # rowspan claim 5 rows but only 2 exist — extra reservations dropped.
        html = (
            "<table><thead><tr><th>A</th><th>B</th></tr></thead>"
            '<tbody><tr><td rowspan="5">Tall</td><td>X</td></tr>'
            "<tr><td>Y</td></tr></tbody></table>"
        )
        result = html_to_markdown(html)
        rows = self._table_rows(result)
        assert len(rows) == 3, result
        assert all(len(r) == 2 for r in rows), result
        assert rows[2] == ["Tall", "Y"]

    def test_table_colspan_skips_rowspan_reservation(self) -> None:
        """Colspan cell pushed past previous row's rowspan must not overwrite
        the reservation — land at non-contiguous columns (match browser).
        """
        # Row 0: A | B(rowspan=2) | C
        # Row 1: D(colspan=2) — should occupy cols 0 and 2 (col 1 reserved)
        # Row 2: E | F | G
        html = (
            "<table><tbody>"
            '<tr><td>A</td><td rowspan="2">B</td><td>C</td></tr>'
            '<tr><td colspan="2">D</td></tr>'
            "<tr><td>E</td><td>F</td><td>G</td></tr>"
            "</tbody></table>"
        )
        result = html_to_markdown(html)
        rows = self._table_rows(result)
        assert len(rows) == 3, result
        assert all(len(r) == 3 for r in rows), result
        assert rows[0] == ["A", "B", "C"]
        # B's rowspan clone sits between D and D's duplicate.
        assert rows[1] == ["D", "B", "D"]
        assert rows[2] == ["E", "F", "G"]

    def test_table_merged_cell_preserves_inline_formatting(self) -> None:
        """deepcopy must replicate inline formatting tags into duplicates."""
        html = (
            "<table><tbody>"
            '<tr><td colspan="2"><strong>bold</strong></td><td>X</td></tr>'
            "<tr><td>1</td><td>2</td><td>3</td></tr>"
            "</tbody></table>"
        )
        result = html_to_markdown(html)
        # Markdownify render <strong> as **bold**; both duplicates carry it.
        assert result.count("**bold**") == 2, result

    def test_nested_table_each_rectangularized(self) -> None:
        """Outer and inner tables expand merges independently."""
        html = (
            "<table><tbody>"
            "<tr><td>"
            "<table><tbody>"
            '<tr><td colspan="2">INNER</td></tr>'
            "<tr><td>x</td><td>y</td></tr>"
            "</tbody></table>"
            "</td>"
            '<td colspan="2">OUTER</td></tr>'
            "<tr><td>p</td><td>q</td><td>r</td></tr>"
            "</tbody></table>"
        )
        result = html_to_markdown(html)
        assert result.count("INNER") >= 2, result
        assert result.count("OUTER") >= 2, result

    def test_table_pathological_span_product_bounded(self) -> None:
        """colspan*rowspan clamped — keep worst-case allocation bounded."""
        # Without product clamp, 1000*1000 spans materialise 1M clones.
        html = (
            '<table><tbody><tr><td colspan="1000" rowspan="1000">M</td>'
            "<td>Z</td></tr></tbody></table>"
        )
        result = html_to_markdown(html)
        rows = self._table_rows(result)
        # Returned at all (no OOM/hang) and first cell is M.
        assert rows, result
        assert rows[0][0] == "M"


class TestHtmlToMarkdownPolarionRteLinks:
    """``polarion-rte-link`` spans must surface as Markdown links."""

    def test_rich_page_link_uses_item_name_label(self) -> None:
        html = (
            '<p>See <span class="polarion-rte-link" data-type="richPage" '
            'data-item-name="Software Requirement Coverage" '
            'data-space-name="Design"></span>.</p>'
        )
        result = html_to_markdown(html)
        assert (
            "[Software Requirement Coverage]"
            "(polarion:Design/Software%20Requirement%20Coverage)"
        ) in result

    def test_rich_page_link_prefers_inner_text(self) -> None:
        html = (
            '<p><span class="polarion-rte-link" data-type="richPage" '
            'data-item-name="Coverage" data-space-name="Design">'
            "Click here</span></p>"
        )
        result = html_to_markdown(html)
        assert "[Click here](polarion:Design/Coverage)" in result

    def test_work_item_link_uses_item_id_label(self) -> None:
        html = (
            '<p>Linked: <span class="polarion-rte-link" '
            'data-item-id="MCPT-7"></span>.</p>'
        )
        result = html_to_markdown(html)
        assert "[MCPT-7](polarion:workitem/MCPT-7)" in result

    def test_work_item_link_with_inner_text(self) -> None:
        html = (
            '<p><span class="polarion-rte-link" data-item-id="MCPT-7">'
            "see ticket</span></p>"
        )
        result = html_to_markdown(html)
        assert "[see ticket](polarion:workitem/MCPT-7)" in result

    def test_non_ascii_item_name_is_url_encoded(self) -> None:
        html = (
            '<p><span class="polarion-rte-link" data-type="richPage" '
            'data-item-name="schéma détaillé" data-space-name="Design"></span></p>'
        )
        result = html_to_markdown(html)
        # sch%C3%A9ma%20d%C3%A9taill%C3%A9 == "schéma détaillé"
        assert "polarion:Design/sch%C3%A9ma%20d%C3%A9taill%C3%A9" in result

    def test_span_without_target_metadata_does_not_crash(self) -> None:
        # Span carry no usable target metadata — surrounding text must still render.
        html = '<p>Prefix <span class="polarion-rte-link">visible</span> suffix.</p>'
        result = html_to_markdown(html)
        assert "Prefix" in result
        assert "suffix." in result

    def test_no_rte_link_short_circuits(self) -> None:
        html = '<p><a href="https://example.com">x</a></p>'
        result = html_to_markdown(html)
        assert "[x](https://example.com)" in result

    def test_work_item_link_with_scope_uses_project_segment(self) -> None:
        """``data-scope`` become ``project/<scope>/`` URI segment."""
        html = (
            '<p><span class="polarion-rte-link" '
            'data-item-id="MCPT-7" data-scope="OtherProj"></span></p>'
        )
        result = html_to_markdown(html)
        assert "[MCPT-7](polarion:project/OtherProj/workitem/MCPT-7)" in result

    def test_work_item_link_without_scope_keeps_bare_uri(self) -> None:
        """No ``data-scope`` keep bare ``polarion:workitem/<id>`` URI."""
        html = '<p><span class="polarion-rte-link" data-item-id="MCPT-7"></span></p>'
        result = html_to_markdown(html)
        assert "[MCPT-7](polarion:workitem/MCPT-7)" in result
        assert "project/" not in result

    def test_label_brackets_are_md_escaped(self) -> None:
        """``[`` / ``]`` inside label must not collapse link syntax."""
        html = (
            '<p><span class="polarion-rte-link" data-item-id="MCPT-1">'
            "see [draft]</span></p>"
        )
        result = html_to_markdown(html)
        assert "[see \\[draft\\]](polarion:workitem/MCPT-1)" in result

    def test_label_backslash_is_md_escaped(self) -> None:
        """Trailing ``\\`` in label must double to stay literal."""
        html = (
            '<p><span class="polarion-rte-link" data-item-id="MCPT-1">a\\b</span></p>'
        )
        result = html_to_markdown(html)
        assert "[a\\\\b](polarion:workitem/MCPT-1)" in result

    def test_rich_page_label_brackets_escaped(self) -> None:
        """Bracket escaping applies to richPage labels too."""
        html = (
            '<p><span class="polarion-rte-link" data-type="richPage" '
            'data-item-name="Bracket [Doc]" data-space-name="Design"></span></p>'
        )
        result = html_to_markdown(html)
        assert "[Bracket \\[Doc\\]]" in result
        assert "polarion:Design/Bracket%20%5BDoc%5D" in result


class TestMarkdownToHtml:
    """Markdown → HTML conversion."""

    def test_single_paragraph(self) -> None:
        result = markdown_to_html("Hello world")
        assert "<p>Hello world</p>" in result

    def test_multiple_paragraphs(self) -> None:
        text = "First paragraph\n\nSecond paragraph"
        result = markdown_to_html(text)
        assert "<p>First paragraph</p>" in result
        assert "<p>Second paragraph</p>" in result

    def test_heading(self) -> None:
        result = markdown_to_html("# Title")
        assert "<h1>Title</h1>" in result

    def test_h2(self) -> None:
        result = markdown_to_html("## Subtitle")
        assert "<h2>Subtitle</h2>" in result

    def test_bold(self) -> None:
        result = markdown_to_html("**bold text**")
        assert "<strong>bold text</strong>" in result

    def test_italic(self) -> None:
        result = markdown_to_html("*italic text*")
        assert "<em>italic text</em>" in result

    def test_unordered_list(self) -> None:
        text = "- Item 1\n- Item 2"
        result = markdown_to_html(text)
        assert "<ul>" in result
        assert "<li>Item 1</li>" in result
        assert "<li>Item 2</li>" in result

    def test_ordered_list(self) -> None:
        text = "1. First\n2. Second"
        result = markdown_to_html(text)
        assert "<ol>" in result
        assert "<li>First</li>" in result

    def test_nested_list_with_2_space_indent(self) -> None:
        """Critical test: LLMs produce 2-space indented nested lists."""
        text = "- Parent\n  - Child 1\n  - Child 2"
        result = markdown_to_html(text)
        # Nested <ul>, not flat list.
        assert result.count("<ul>") == 2

    def test_table(self) -> None:
        text = "| A | B |\n|---|---|\n| 1 | 2 |"
        result = markdown_to_html(text)
        assert "<table>" in result
        assert "<th>A</th>" in result
        assert "<td>1</td>" in result

    def test_code_inline(self) -> None:
        result = markdown_to_html("Use `print()` function")
        assert "<code>print()</code>" in result

    def test_code_block(self) -> None:
        text = "```\ncode here\n```"
        result = markdown_to_html(text)
        assert "<code>" in result
        assert "code here" in result

    def test_link(self) -> None:
        result = markdown_to_html("[click](https://example.com)")
        assert 'href="https://example.com"' in result
        assert "click" in result

    def test_empty_string(self) -> None:
        assert markdown_to_html("") == ""

    def test_whitespace_only(self) -> None:
        assert markdown_to_html("   \n\t  ") == ""

    def test_plain_text_wrapped_in_p(self) -> None:
        result = markdown_to_html("Just plain text")
        assert "<p>Just plain text</p>" in result

    def test_only_newlines(self) -> None:
        assert markdown_to_html("\n\n\n") == ""

    def test_html_block_not_passed_through(self) -> None:
        """Raw HTML blocks in Markdown escaped, not injected live."""
        text = "<script>alert('xss')</script>\n\nSafe"
        result = markdown_to_html(text)
        # html_block rule disabled → tag HTML-escaped, never live element.
        assert "<script>" not in result  # no executable script tag
        assert "&lt;script&gt;" in result  # tag is safely encoded as text

    def test_html_inline_not_passed_through(self) -> None:
        """Inline raw HTML in Markdown escaped, not injected live."""
        text = 'Click <a onclick="evil()">here</a>'
        result = markdown_to_html(text)
        # html_inline rule disabled → inline HTML escaped, not live.
        assert "<a onclick=" not in result  # no executable attribute
        assert "&lt;a" in result  # tag is safely encoded as text


class TestSanitizeHtml:
    """Disallowed tag removal while preserving content."""

    def test_allowed_tags_preserved(self) -> None:
        html = "<p>Hello <strong>world</strong></p>"
        assert sanitize_html(html) == html

    def test_script_tag_and_content_removed(self) -> None:
        """script content (JS) fully discarded, not leaked as text."""
        html = "<p><script>alert('xss')</script>Safe text</p>"
        result = sanitize_html(html)
        assert "<script>" not in result
        assert "alert" not in result  # JS code must not appear as visible text
        assert "Safe text" in result

    def test_style_tag_and_content_removed(self) -> None:
        """style content (CSS) fully discarded, not leaked as text."""
        html = "<style>.red{color:red}</style><p>Visible</p>"
        result = sanitize_html(html)
        assert "<style>" not in result
        assert "color:red" not in result  # CSS must not appear as visible text
        assert "Visible" in result

    def test_nested_disallowed_tags(self) -> None:
        html = "<div><section><p>Content</p></section></div>"
        result = sanitize_html(html)
        assert "<section>" not in result
        assert "<div>" in result
        assert "<p>Content</p>" in result

    def test_decompose_with_nested_disallowed_child_no_error(self) -> None:
        """decompose() remove script subtree; loop must not crash when it later
        hit the already-detached child tag (font inside script).
        """
        html = "<p><script><font>nested</font></script>After</p>"
        # No ValueError; script + child silently dropped.
        result = sanitize_html(html)
        assert "<script>" not in result
        assert "nested" not in result
        assert "After" in result

    def test_empty_string(self) -> None:
        assert sanitize_html("") == ""

    def test_whitespace_only(self) -> None:
        assert sanitize_html("   \n\t  ") == ""

    def test_all_allowed_tags_accepted(self) -> None:
        # BS4 render self-closing tags like <br> as <br/>.
        self_closing = {"br"}
        for tag in ALLOWED_TAGS:
            if tag in self_closing:
                html = f"<{tag}/>"
                result = sanitize_html(html)
                assert f"<{tag}/>" in result
            else:
                html = f"<{tag}>content</{tag}>"
                result = sanitize_html(html)
                assert f"<{tag}>" in result

    def test_img_tag_unwrapped(self) -> None:
        html = '<p>Before <img src="pic.jpg"/> After</p>'
        result = sanitize_html(html)
        assert "<img" not in result
        assert "Before" in result
        assert "After" in result

    def test_iframe_tag_unwrapped(self) -> None:
        html = '<iframe src="https://evil.com"></iframe><p>OK</p>'
        result = sanitize_html(html)
        assert "<iframe" not in result
        assert "OK" in result

    def test_preserves_link_attributes(self) -> None:
        html = '<a href="https://example.com">Click</a>'
        result = sanitize_html(html)
        assert 'href="https://example.com"' in result
        assert "Click" in result

    def test_event_handler_stripped_from_allowed_tag(self) -> None:
        """on* event handlers must be removed even from allowed tags."""
        html = '<a href="https://example.com" onclick="evil()">Click</a>'
        result = sanitize_html(html)
        assert 'href="https://example.com"' in result  # safe attr kept
        assert "onclick" not in result  # event handler removed

    def test_disallowed_attr_stripped_from_allowed_tag(self) -> None:
        """Arbitrary non-allowlisted attrs removed from allowed tags."""
        html = '<p class="red" style="color:red">Text</p>'
        result = sanitize_html(html)
        assert "class" not in result
        assert "style" not in result
        assert "Text" in result

    def test_allowed_attrs_constant_covers_a_href(self) -> None:
        """ALLOWED_ATTRS must permit 'href' on anchor tags."""
        assert "href" in ALLOWED_ATTRS.get("a", frozenset())

    def test_table_cell_span_attributes_preserved(self) -> None:
        """colspan/rowspan on td/th preserved — control table layout."""
        html = '<table><tr><td colspan="2">Cell</td></tr></table>'
        result = sanitize_html(html)
        assert 'colspan="2"' in result

    def test_javascript_href_stripped(self) -> None:
        """javascript: URIs in href removed — prevent stored XSS."""
        html = "<a href=\"javascript:alert('xss')\">Click</a>"
        result = sanitize_html(html)
        assert "javascript:" not in result
        assert "Click" in result  # anchor text preserved

    def test_data_href_stripped(self) -> None:
        """data: URIs in href must be removed."""
        html = '<a href="data:text/html,<script>evil()</script>">Link</a>'
        result = sanitize_html(html)
        assert "data:" not in result
        assert "Link" in result

    def test_vbscript_href_stripped(self) -> None:
        """vbscript: URIs in href must be removed."""
        html = '<a href="vbscript:MsgBox">Link</a>'
        result = sanitize_html(html)
        assert "vbscript:" not in result

    def test_safe_http_href_preserved(self) -> None:
        """http:// and https:// hrefs must be preserved."""
        html = '<a href="https://example.com">Safe</a>'
        result = sanitize_html(html)
        assert 'href="https://example.com"' in result

    def test_mailto_href_preserved(self) -> None:
        """mailto: hrefs must be preserved."""
        html = '<a href="mailto:user@example.com">Email</a>'
        result = sanitize_html(html)
        assert 'href="mailto:user@example.com"' in result

    def test_relative_href_preserved(self) -> None:
        """Relative URLs (no scheme) must be preserved."""
        html = '<a href="/docs/readme">Docs</a>'
        result = sanitize_html(html)
        assert 'href="/docs/readme"' in result

    def test_multiple_disallowed_tags(self) -> None:
        html = "<font><marquee>Text</marquee></font>"
        result = sanitize_html(html)
        assert "<font>" not in result
        assert "<marquee>" not in result
        assert "Text" in result


class TestRoundTrip:
    """Markdown → HTML → Markdown round-trips preserve content."""

    @pytest.mark.parametrize(
        "text",
        [
            "Simple line",
            "First paragraph\n\nSecond paragraph",
            "- Item 1\n- Item 2",
            "## Heading\n\nBody text",
        ],
    )
    def test_roundtrip_preserves_content(self, text: str) -> None:
        html = markdown_to_html(text)
        recovered = html_to_markdown(html)
        # All original words must appear in round-tripped text.
        for word in text.split():
            word_clean = word.strip("#-*")
            if word_clean:
                assert word_clean in recovered


class TestStampBlockIds:
    """``stamp_block_ids`` cover what Polarion ``/parts`` derivation require:
    every top-level element + nested block tags; headings left alone.
    """

    @pytest.mark.parametrize(
        ("markup", "tag"),
        [
            ("<hr/>", "hr"),
            ('<img src="x.png"/>', "img"),
            ("<br/>", "br"),
            ("<span>s</span>", "span"),
            ("<b>bold</b>", "b"),
        ],
    )
    def test_top_level_element_of_any_tag_is_stamped(
        self, markup: str, tag: str
    ) -> None:
        # Live: any id-less top-level element 500s /parts; with id it parses.
        result = stamp_block_ids(f'<p id="a">x</p>{markup}')
        assert f'<{tag} id="polarion_mcp_0"' in result

    def test_top_level_heading_still_not_stamped(self) -> None:
        result = stamp_block_ids("<hr/><h2>Spawn me</h2>")
        assert "<h2>Spawn me</h2>" in result
        assert '<hr id="polarion_mcp_0"/>' in result

    def test_anchored_top_level_inline_returned_verbatim(self) -> None:
        html = '<span id="s">a&nbsp;b</span><hr id="h"/>'
        assert stamp_block_ids(html) == html

    def test_each_block_tag_gets_unique_sequential_id(self) -> None:
        html = (
            "<p>p</p><ul><li>x</li></ul><ol><li>y</li></ol>"
            "<table><tbody><tr><td>c</td></tr></tbody></table>"
            "<div>d</div><blockquote>q</blockquote><pre>code</pre>"
        )
        result = stamp_block_ids(html)
        for i, tag in enumerate(["p", "ul", "ol", "table", "div", "blockquote", "pre"]):
            assert f'<{tag} id="polarion_mcp_{i}"' in result

    def test_headings_are_not_stamped(self) -> None:
        result = stamp_block_ids("<h1>a</h1><h2>b</h2><h3>c</h3><h4>d</h4>")
        for level in (1, 2, 3, 4):
            assert f"<h{level}>" in result
            assert f"<h{level} id=" not in result

    def test_existing_id_is_preserved(self) -> None:
        html = '<p id="existing">a</p><p>b</p>'
        result = stamp_block_ids(html)
        assert '<p id="existing">a</p>' in result
        # Counter start at 0 even when prior block had caller-provided id.
        assert '<p id="polarion_mcp_0">b</p>' in result

    def test_existing_polarion_mcp_id_avoids_collision(self) -> None:
        """Pre-existing ``polarion_mcp_N`` anchor (e.g. raw HTML embedded in
        Markdown) must not be duplicated by counter — Polarion reject the
        PATCH with HTTP 400.
        """
        html = (
            '<p id="polarion_mcp_0">manual0</p>'
            "<p>auto-a</p>"
            '<p id="polarion_mcp_2">manual2</p>'
            "<p>auto-b</p>"
        )
        result = stamp_block_ids(html)
        assert '<p id="polarion_mcp_0">manual0</p>' in result
        assert '<p id="polarion_mcp_1">auto-a</p>' in result
        assert '<p id="polarion_mcp_2">manual2</p>' in result
        assert '<p id="polarion_mcp_3">auto-b</p>' in result

    def test_inline_elements_are_not_stamped(self) -> None:
        result = stamp_block_ids("<p>x <span>y</span> <strong>z</strong></p>")
        assert "<span>y</span>" in result
        assert "<strong>z</strong>" in result
        assert "<span id=" not in result
        assert "<strong id=" not in result

    def test_custom_prefix(self) -> None:
        result = stamp_block_ids("<p>x</p><p>y</p>", prefix="anchor")
        assert '<p id="anchor_0">x</p>' in result
        assert '<p id="anchor_1">y</p>' in result

    def test_clean_input_returned_verbatim(self) -> None:
        """Every target block already carrying non-blank id → input returned
        byte-for-byte — no BeautifulSoup reserialization, so ``&nbsp;``/
        ``&copy;`` and quote style survive anchored round-trip.
        """
        html = '<p id="a">x&nbsp;y</p><table id="t"><tr><td>&copy;</td></tr></table>'
        assert stamp_block_ids(html) == html

    def test_heading_only_input_returned_verbatim(self) -> None:
        # No target block at all -> nothing to stamp -> verbatim passthrough.
        html = "<h1>a</h1><h2>b&nbsp;c</h2>"
        assert stamp_block_ids(html) == html

    def test_whitespace_only_id_is_stamped(self) -> None:
        # Blank id not anchor block (mirror first_anchorless_block) —
        # restamped, not skipped.
        result = stamp_block_ids('<p id="   ">x</p>')
        assert '<p id="polarion_mcp_0">x</p>' in result

    @pytest.mark.parametrize("value", ["", "   ", "\n\t"])
    def test_empty_or_whitespace_input_returns_empty(self, value: str) -> None:
        assert stamp_block_ids(value) == ""


class TestFirstAnchorlessBlock:
    """``first_anchorless_block`` = write-side reject predicate; every
    top-level non-heading element and every nested block in
    ``_BLOCK_TAGS_NEEDING_IDS`` must carry non-empty id.
    """

    @pytest.mark.parametrize(
        ("markup", "tag"),
        [("<hr/>", "hr"), ("<span>s</span>", "span"), ('<img src="x"/>', "img")],
    )
    def test_top_level_element_of_any_tag_without_id_is_flagged(
        self, markup: str, tag: str
    ) -> None:
        assert first_anchorless_block(f'<p id="a">x</p>{markup}') == tag

    def test_top_level_element_with_id_passes(self) -> None:
        assert first_anchorless_block('<hr id="h"/><span id="s">s</span>') is None

    @pytest.mark.parametrize("value", ["", "   ", "\n\t"])
    def test_empty_or_whitespace_input_is_none(self, value: str) -> None:
        assert first_anchorless_block(value) is None

    def test_headings_are_exempt(self) -> None:
        html = "<h1>a</h1><h2>b</h2><h3>c</h3><h4>d</h4><h5>e</h5><h6>f</h6>"
        assert first_anchorless_block(html) is None

    @pytest.mark.parametrize(
        "tag", ["p", "ul", "ol", "table", "div", "blockquote", "pre"]
    )
    def test_each_block_tag_without_id_is_flagged(self, tag: str) -> None:
        assert first_anchorless_block(f"<{tag}>x</{tag}>") == tag

    def test_block_with_id_passes(self) -> None:
        assert first_anchorless_block('<p id="a">x</p>') is None

    def test_all_blocks_anchored_passes(self) -> None:
        html = '<p id="a">x</p><ul id="b"><li>y</li></ul><div id="c">z</div>'
        assert first_anchorless_block(html) is None

    def test_returns_first_offender_in_document_order(self) -> None:
        # <p> anchored; <ul> not — <ul> reported.
        html = '<p id="a">x</p><ul><li>y</li></ul>'
        assert first_anchorless_block(html) == "ul"

    def test_empty_id_is_anchorless(self) -> None:
        assert first_anchorless_block('<p id="">x</p>') == "p"

    def test_whitespace_only_id_is_anchorless(self) -> None:
        # Stricter than stamp_block_ids: blank id not anchor block.
        assert first_anchorless_block('<p id="   ">x</p>') == "p"

    def test_nested_anchorless_block_is_caught(self) -> None:
        # Anchored outer block not excuse anchorless inner block.
        html = '<div id="outer"><p>inner</p></div>'
        assert first_anchorless_block(html) == "p"

    def test_mixed_anchored_and_anchorless_reports_the_gap(self) -> None:
        html = '<p id="a">ok</p><table><tr><td>x</td></tr></table>'
        assert first_anchorless_block(html) == "table"

    def test_inline_elements_do_not_count(self) -> None:
        # <span>/<strong> not in block set — anchored <p> wrapping them
        # pass even though inline tags lack ids.
        assert first_anchorless_block('<p id="a">x <span>y</span></p>') is None


class TestPolarionifyTables:
    """Bare-table styling injection."""

    def test_bare_table_gets_polarion_class(self) -> None:
        result = polarionify_html("<table><tr><td>x</td></tr></table>")
        assert 'class="polarion-Document-table"' in result

    def test_bare_table_gets_table_style(self) -> None:
        result = polarionify_html("<table><tr><td>x</td></tr></table>")
        assert "border-collapse: collapse" in result
        assert "max-width: 1280px" in result

    def test_th_and_td_get_cell_styles(self) -> None:
        html = "<table><tr><th>h</th></tr><tr><td>d</td></tr></table>"
        result = polarionify_html(html)
        assert 'th style="' in result and "background-color: #F0F0F0" in result
        assert 'td style="' in result and "padding: 5px" in result

    def test_classed_table_untouched(self) -> None:
        html = '<table class="custom"><tr><td>x</td></tr></table>'
        assert polarionify_html(html) == html

    def test_cell_with_existing_style_kept(self) -> None:
        html = '<table><tr><td style="color: red;">x</td></tr></table>'
        result = polarionify_html(html)
        assert 'style="color: red;"' in result

    def test_colspan_rowspan_survive(self) -> None:
        html = '<table><tr><td colspan="2" rowspan="3">x</td></tr></table>'
        result = polarionify_html(html)
        assert 'colspan="2"' in result and 'rowspan="3"' in result

    def test_no_table_returns_input_verbatim(self) -> None:
        html = "<p>no&nbsp;tables here</p>"
        assert polarionify_html(html) is html

    def test_empty_input_returns_empty(self) -> None:
        assert polarionify_html("") == ""
        assert polarionify_html("   ") == ""

    def test_thead_structure_preserved(self) -> None:
        html = (
            "<table><thead><tr><th>h</th></tr></thead>"
            "<tbody><tr><td>d</td></tr></tbody></table>"
        )
        result = polarionify_html(html)
        assert "<thead>" in result and "<tbody>" in result

    def test_no_macro_id_added(self) -> None:
        result = polarionify_html("<table><tr><td>x</td></tr></table>")
        assert "polarion_wiki" not in result


class TestPolarionifyCaptions:
    """Table:/Figure: paragraph → native caption widget."""

    def test_table_caption_converted(self) -> None:
        html = "<table><tr><td>x</td></tr></table><p>Table: résultats fusionnés</p>"
        result = polarionify_html(html)
        assert 'class="polarion-rte-caption-paragraph"' in result
        assert 'data-sequence="Table"' in result
        assert 'class="polarion-rte-caption"' in result
        assert "résultats fusionnés" in result
        assert "Table:" not in result

    def test_caption_paragraph_shape(self) -> None:
        html = "<table><tr><td>x</td></tr></table><p>Table: cap</p>"
        result = polarionify_html(html)
        # BS4 serialize class before data-*; Polarion accept either order.
        assert (
            '<p class="polarion-rte-caption-paragraph" style="text-align: left;">'
            'Table <span class="polarion-rte-caption" data-sequence="Table">#</span>'
            " cap</p>" in result
        )

    def test_figure_caption_after_image_paragraph(self) -> None:
        html = '<p><img src="x.png" alt="x"/></p><p>Figure: schéma détaillé</p>'
        result = polarionify_html(html)
        assert 'data-sequence="Figure"' in result
        assert "schéma détaillé" in result

    def test_non_adjacent_table_paragraph_untouched(self) -> None:
        html = "<p>Table: just prose</p><p>other</p>"
        assert polarionify_html(html) is html

    def test_paragraph_between_table_and_caption_blocks_conversion(self) -> None:
        html = "<table><tr><td>x</td></tr></table><p>gap</p><p>Table: cap</p>"
        result = polarionify_html(html)
        assert "polarion-rte-caption" not in result

    def test_figure_prefix_after_table_not_converted(self) -> None:
        html = "<table><tr><td>x</td></tr></table><p>Figure: wrong kind</p>"
        result = polarionify_html(html)
        assert "polarion-rte-caption" not in result

    def test_inline_formatting_in_caption_preserved(self) -> None:
        html = "<table><tr><td>x</td></tr></table><p>Table: with <b>bold</b> text</p>"
        result = polarionify_html(html)
        assert "<b>bold</b>" in result
        assert 'data-sequence="Table"' in result

    def test_whitespace_between_table_and_caption_skipped(self) -> None:
        html = "<table><tr><td>x</td></tr></table>\n  <p>Table: cap</p>"
        result = polarionify_html(html)
        assert 'data-sequence="Table"' in result


class TestPolarionifyPipeline:
    """Markdown → sanitize → polarionify full greenfield chain."""

    def test_markdown_table_with_caption_end_to_end(self) -> None:
        markdown = (
            "intro\n\n| outil | résultat |\n| --- | --- |\n| a | b |\n\n"
            "Table: tableau résumé\n"
        )
        result = polarionify_html(sanitize_html(markdown_to_html(markdown)))
        assert 'class="polarion-Document-table"' in result
        assert 'data-sequence="Table"' in result
        assert "tableau résumé" in result

    def test_markdown_image_stripped_so_figure_caption_stays_prose(self) -> None:
        # sanitize_html drop <img> — Figure: paragraph lose anchor.
        markdown = "![alt](https://example.com/x.png)\n\nFigure: légende de figure\n"
        result = polarionify_html(sanitize_html(markdown_to_html(markdown)))
        assert "polarion-rte-caption" not in result
        assert "Figure: légende de figure" in result


class TestUsedLayoutIndexes:
    """Layout positions read from body work item placeholders (live shape)."""

    _MACRO = "polarion_wiki macro name=module-workitem;params=id="

    def test_positions_collected_and_missing_param_is_zero(self) -> None:
        html = (
            f'<div id="{self._MACRO}W-1">W-1</div>'
            f'<div id="{self._MACRO}W-2|layout=1">W-2</div>'
            f'<div id="{self._MACRO}W-3|layout=2|external=true">W-3</div>'
        )
        assert used_layout_indexes(html) == {0, 1, 2}

    def test_headings_plain_blocks_and_bad_values_ignored(self) -> None:
        html = (
            f'<h1 id="{self._MACRO}W-1"></h1><p id="p">x</p>'
            f'<div id="{self._MACRO}W-2|layout=x">W-2</div>'
        )
        assert used_layout_indexes(html) == frozenset()

    def test_empty_body(self) -> None:
        assert used_layout_indexes("") == frozenset()
