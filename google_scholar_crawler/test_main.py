import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

import main


def profile(total="1,234", more=False):
    metrics = "".join(f'<td class="gsc_rsb_std">{value}</td>'
                      for value in (total, "456", "12", "10", "15", "12"))
    return f"""
        <div id="gsc_prf_in">Test Author</div>
        <table id="gsc_rsb_st"><tr>{metrics}</tr></table>
        <table><tr class="gsc_a_tr">
          <td><a class="gsc_a_at" href="/citations?citation_for_view=user%3Apaper">A &amp; B</a></td>
          <td><a class="gsc_a_ac" href="">12</a></td>
          <td class="gsc_a_y">2025</td>
        </tr></table>
        <button id="gsc_bpf_more" {'' if more else 'disabled'}></button>"""


class ScholarTests(unittest.TestCase):
    @patch("main.urlopen")
    def test_profile_and_badge_use_all_time_count(self, urlopen):
        response = urlopen.return_value.__enter__.return_value
        response.headers.get_content_charset.return_value = "iso-8859-1"
        response.read.return_value = profile(more=True).replace(">12</a>", "></a>").encode("iso-8859-1")
        author = main.get_author("user")
        urlopen.assert_called_once()
        self.assertEqual(urlopen.call_args.args[0].full_url,
                         "https://scholar.google.com/citations?user=user&hl=en&pagesize=100")
        self.assertFalse(author["publications_complete"])
        with tempfile.TemporaryDirectory() as tmp:
            main.write_results(author, Path(tmp))
            data = json.loads((Path(tmp) / "gs_data.json").read_text())
            badge = json.loads((Path(tmp) / "gs_data_shieldsio.json").read_text())
        self.assertEqual(data["citedby"], 1234)
        self.assertEqual(data["citedby5y"], 456)
        self.assertEqual(badge, {"schemaVersion": 1, "label": "citations", "message": "1234"})
        self.assertEqual(data["publications"]["user:paper"]["bib"]["title"], "A & B")
        self.assertEqual(data["publications"]["user:paper"]["num_citations"], 0)

    @patch("main.fetch_page")
    def test_reject_incomplete_or_wrong_profiles(self, fetch):
        for html in ("<title>CAPTCHA</title>", profile(""), profile("0"),
                     profile().replace("user%3A", "other%3A"), profile().replace("gsc_a_tr", "missing")):
            with self.subTest(html=html), self.assertRaises(ValueError):
                fetch.return_value = html
                main.get_author("user")

    @patch("main.fetch_page", return_value=profile() + profile().split("</table>", 1)[1])
    def test_reject_duplicate_publications(self, fetch):
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            main.get_author("user")
        fetch.assert_called_once_with("user")

    @patch("main.urlopen", side_effect=HTTPError("", 403, "Forbidden", {}, None))
    def test_stop_on_forbidden(self, urlopen):
        with self.assertRaises(HTTPError):
            main.get_author("user")
        urlopen.assert_called_once()

    @patch("main.time.sleep")
    @patch("main.urlopen")
    def test_retry_server_error_but_stop_on_rate_limit(self, urlopen, sleep):
        urlopen.side_effect = [HTTPError("", status, "", {}, None) for status in (503, 429)]
        with self.assertRaises(HTTPError) as error:
            main.fetch_page("user")
        self.assertEqual(error.exception.code, 429)
        sleep.assert_called_once_with(5)
