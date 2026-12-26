import json
import unittest

from solin.features.yeartext.wol import parse


class YearTextContentTests(unittest.TestCase):
    def test_preserves_localized_reference_and_nonempty_paragraphs(self) -> None:
        html = (
            '<p class="sb"> First <em>line</em>  </p><P>Second\nline</P>'
            '<p>— <strong>Isaías 41:10.</strong></p><p class="sb"></p>'
        )
        body = json.dumps({"exists": True, "content": html}).encode()
        self.assertEqual(parse(body), ("First line\nSecond line", "— Isaías 41:10."))

    def test_single_paragraph_and_unwrapped_text_need_no_reference(self) -> None:
        for html in ("<p>A   quote</p>", "<em>A</em>\nquote", "A quote"):
            with self.subTest(html=html):
                body = json.dumps({"exists": True, "content": html}).encode()
                self.assertEqual(parse(body), ("A quote", ""))

    def test_unavailable_and_malformed_responses_do_not_produce_text(self) -> None:
        for body in (
            b"\xff",
            b"{",
            b"[]",
            b'{"exists":false,"content":"invalid"}',
            b'{"exists":true}',
            b'{"exists":true,"content":[]}',
            b'{"exists":true,"content":"<p><b></b> </p>"}',
        ):
            with self.subTest(body=body):
                self.assertEqual(parse(body), ("", ""))
