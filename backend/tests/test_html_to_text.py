"""html_to_text: unescape first, then strip tags, keep a little structure."""
from scrapers import utils
from scrapers.utils import html_to_text


def test_unescapes_before_stripping_greenhouse_sample():
    raw = (
        "&lt;p&gt;&lt;strong&gt;About the role&lt;/strong&gt;&lt;/p&gt;"
        "&lt;ul&gt;&lt;li&gt;Build pipelines &amp;amp; things&lt;/li&gt;&lt;/ul&gt;"
    )
    assert html_to_text(raw) == "About the role\n\n- Build pipelines & things"


def test_double_escaped_nbsp_and_amp():
    assert html_to_text("R&amp;amp;D&amp;nbsp;team") == "R&D team"


def test_block_tags_become_newlines_and_li_bullets():
    raw = "<h2>Title</h2><p>One</p><div>Two<br>Three</div><ol><li>a</li><li>b</li></ol>"
    out = html_to_text(raw)
    assert out == "Title\n\nOne\n\nTwo\nThree\n\n- a\n- b"


def test_script_and_style_dropped():
    raw = "<style>p {color: red}</style><p>Hello</p><script>var x = 1;</script>"
    assert html_to_text(raw) == "Hello"


def test_emails_redacted():
    out = html_to_text("<p>Write to jobs@example.com or Bob.Smith+hr@sub.example.org now</p>")
    assert out == "Write to [email] or [email] now"


def test_cap_applied_after_cleaning():
    raw = "<p>" + ("<b></b>" * 50) + "abcdefghij</p>"
    assert html_to_text(raw, cap=4) == "abcd"
    assert html_to_text(raw, cap=None) == "abcdefghij"


def test_none_and_empty_return_empty_string():
    assert html_to_text(None) == ""
    assert html_to_text("") == ""


def test_strip_html_is_alias_of_html_to_text():
    assert utils.strip_html is utils.html_to_text
