import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import call, patch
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
    @patch("main.fetch_page")
    def test_profile_and_badge_use_all_time_count(self, fetch):
        fetch.side_effect = [profile(more=True), profile().replace("paper", "other").replace(">12</a>", "></a>")]
        author = main.get_author("user")
        self.assertEqual(fetch.call_args_list, [call("user", 0), call("user", 1)])
        with tempfile.TemporaryDirectory() as tmp:
            main.write_results(author, Path(tmp))
            data = json.loads((Path(tmp) / "gs_data.json").read_text())
            badge = json.loads((Path(tmp) / "gs_data_shieldsio.json").read_text())
        self.assertEqual(data["citedby"], 1234)
        self.assertEqual(data["citedby5y"], 456)
        self.assertEqual(badge, {"schemaVersion": 1, "label": "citations", "message": "1234"})
        self.assertEqual(data["publications"]["user:paper"]["bib"]["title"], "A & B")
        self.assertEqual(data["publications"]["user:other"]["num_citations"], 0)

    @patch("main.fetch_page")
    def test_reject_incomplete_or_wrong_profiles(self, fetch):
        for html in ("<title>CAPTCHA</title>", profile(""), profile("0"),
                     profile().replace("user%3A", "other%3A"), profile().replace("gsc_a_tr", "missing")):
            with self.subTest(html=html), self.assertRaises(ValueError):
                fetch.return_value = html
                main.get_author("user")

    @patch("main.fetch_page", return_value=profile(more=True))
    def test_stop_on_repeated_page(self, fetch):
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            main.get_author("user")
        self.assertEqual(fetch.call_count, 2)

    @patch("main.time.sleep")
    @patch("main.urlopen")
    def test_retry_server_error_but_stop_on_rate_limit(self, urlopen, sleep):
        urlopen.side_effect = [HTTPError("", status, "", {}, None) for status in (503, 429)]
        with self.assertRaises(HTTPError) as error:
            main.fetch_page("user", 0)
        self.assertEqual(error.exception.code, 429)
        sleep.assert_called_once_with(5)
