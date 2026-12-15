from pathlib import Path

import pytest

from html_mcp_web.template_content import parse_document_content


def write(tmp_path: Path, body: str, attributes: str = "") -> Path:
    path = tmp_path / "content.html"
    path.write_text(
        f"<!doctype html>\n<title>Memo</title>\n<body {attributes}>\n{body}\n</body>\n",
        encoding="utf-8",
    )
    return path


def test_a_document_is_its_blocks_in_order(tmp_path: Path) -> None:
    path = write(tmp_path, """
<h1>Memo</h1>
<p>Text.</p>
<ol><li>One</li></ol>
<figure><svg width="10" height="10"></svg></figure>
<hr class="page-break">
<p>After the break.</p>
<table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table>
""", 'data-lang="ko" data-author="Ignored" data-meta="x|y" data-sub="Ignored"')

    content = parse_document_content(path)

    assert content.title == "Memo"
    assert content.lang == "ko"
    assert content.tables == ""
    assert content.header is None and content.footer is None
    assert [block.tag for block in content.blocks] == ["h1", "p", "ol", "figure", "hr", "p", "table"]
    table = content.blocks[-1]
    assert [child.tag for child in table.children if not isinstance(child, str)] == ["thead", "tr"]


def test_header_and_footer_stand_apart_from_the_blocks(tmp_path: Path) -> None:
    path = write(tmp_path, """
<header><p>Lab</p></header>
<p>Text.</p>
<footer><p>Page <span class="page-number"></span></p></footer>
""")

    content = parse_document_content(path)

    assert [block.tag for block in content.blocks] == ["p"]
    assert content.header is not None and content.header.tag == "header"
    assert content.footer is not None and "page-number" in content.footer.to_html()
    assert content.lang == "en"


def test_content_in_the_report_shape_says_what_to_write_instead(tmp_path: Path) -> None:
    path = write(tmp_path, '<section data-title="Method"><p>Text.</p></section>')

    with pytest.raises(ValueError) as error:
        parse_document_content(path)

    assert '"Method"' in str(error.value)
    assert "h1 to h6" in str(error.value)
    assert str(error.value) == (
        'a document is a body of blocks in order: write the part "Method" as a heading '
        "(h1 to h6) followed by its blocks, without section"
    )


@pytest.mark.parametrize("body, message", [
    ('<p>Text.</p><aside class="script"><p>Say.</p></aside>', "a document has no speaker script"),
    ('<div><aside class="notes script"><p>Say.</p></aside></div>', "a document has no speaker script"),
    ('<p>As <cite>Someone</cite> said.</p>',
     "a document numbers no references: write a reference in the text, or as the content's own list"),
    ('<ol class="references"><li id="a">A</li></ol>',
     "a document numbers no references: write a reference in the text, or as the content's own list"),
    ('<hr>', 'hr in a document is a page break: write <hr class="page-break">'),
    ('loose text<p>Text.</p>', "text outside a block element"),
])
def test_scripts_citations_and_bare_rules_stop_the_build(tmp_path: Path, body: str, message: str) -> None:
    with pytest.raises(ValueError) as error:
        parse_document_content(write(tmp_path, body))

    assert str(error.value) == message


def test_one_header_and_one_footer(tmp_path: Path) -> None:
    for body in ("<header></header><header></header>", "<footer></footer><footer></footer>"):
        with pytest.raises(ValueError) as error:
            parse_document_content(write(tmp_path, body))
        assert str(error.value) == "a document takes at most one header and one footer"


def test_tables_and_title_checks_match_the_report(tmp_path: Path) -> None:
    assert parse_document_content(write(tmp_path, "<p>x</p>", 'data-tables="plain"')).tables == "plain"
    with pytest.raises(ValueError, match='body data-tables is "plain" or left out, not "grid"'):
        parse_document_content(write(tmp_path, "<p>x</p>", 'data-tables="grid"'))
    path = tmp_path / "two.html"
    path.write_text("<title>a</title><title>b</title><body></body>", encoding="utf-8")
    with pytest.raises(ValueError, match="content requires exactly one title and one body"):
        parse_document_content(path)
