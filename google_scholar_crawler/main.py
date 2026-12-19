"""Read the public Google Scholar profile and generate the site's two JSON files."""

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen

from bs4 import BeautifulSoup


def fetch_page(scholar_id):
    # Scholar permits public profiles but excludes cstart pagination, even on page 1.
    query = urlencode(dict(user=scholar_id, hl="en", pagesize=100))
    request = Request(
        f"https://scholar.google.com/citations?{query}",
        headers={"User-Agent": "YushenZuoHomepage/1.0 (+https://yushenzuo.github.io/)"},
    )
    for attempt in range(3):
        try:
            with urlopen(request, timeout=25) as response:
                return response.read().decode(response.headers.get_content_charset() or "utf-8")
        except HTTPError as exc:
            if exc.code not in (500, 502, 503, 504) or attempt == 2:
                raise
        except (URLError, TimeoutError):
            if attempt == 2:
                raise
        time.sleep(5 * (attempt + 1))


def number(cell):
    text = cell.get_text(strip=True).replace(",", "")
    if not text.isdecimal():
        raise ValueError(f"Invalid Scholar count: {text!r}")
    return int(text)


def parse_author(page, scholar_id):
    name = page.select_one("#gsc_prf_in")
    metrics = page.select("#gsc_rsb_st tr .gsc_rsb_std")
    if not name or not name.get_text(strip=True) or len(metrics) != 6:
        raise ValueError("Missing Scholar profile or metrics. Check for a private profile or CAPTCHA.")
    # Scholar lists all-time and recent counts side by side for each metric.
    fields = ("citedby", "citedby5y", "hindex", "hindex5y", "i10index", "i10index5y")
    author = dict(zip(fields, map(number, metrics)))
    if author["citedby"] < author["citedby5y"]:
        raise ValueError("All-time citations cannot be lower than recent citations")
    author.update(
        scholar_id=scholar_id,
        name=name.get_text(strip=True),
        container_type="Author",
        source="AUTHOR_PROFILE_PAGE",
        filled=["basics", "publications", "indices", "counts"],
        interests=[a.get_text(strip=True) for a in page.select("#gsc_prf_int a")],
        cites_per_year={
            year.get_text(strip=True): number(count)
            for year, count in zip(page.select(".gsc_g_t"), page.select(".gsc_g_al"))
        },
        publications={},
    )
    if picture := page.select_one("#gsc_prf_pup-img"):
        author["url_picture"] = picture.get("src", "")
    if affiliation := page.select_one("#gsc_prf_i .gsc_prf_il:not([id])"):
        author["affiliation"] = affiliation.get_text().strip()
        if link := affiliation.select_one("a[href*='org=']"):
            author["organization"] = int(parse_qs(urlsplit(link["href"]).query)["org"][0])
    if info := page.select_one("#gsc_prf_ivh"):
        domain = info.get_text().partition("Verified email at ")[2].split()
        if domain:
            author["email_domain"] = "@" + domain[0]
        if link := info.select_one("a[href]"):
            author["homepage"] = link["href"]
    return author


def parse_publication(row, scholar_id):
    title = row.select_one("a.gsc_a_at")
    citations = row.select_one("a.gsc_a_ac")
    if not title or not citations:
        raise ValueError("Incomplete Scholar publication row")
    paper_id = parse_qs(urlsplit(title["href"]).query)["citation_for_view"][0]
    if not paper_id.startswith(scholar_id + ":"):
        raise ValueError("Publication belongs to a different Scholar profile")
    paper = {
        "author_pub_id": paper_id,
        "container_type": "Publication",
        "source": "AUTHOR_PUBLICATION_ENTRY",
        "filled": False,
        "bib": {"title": title.get_text(strip=True)},
        "num_citations": number(citations) if citations.get_text(strip=True) else 0,
    }
    if year := row.select_one(".gsc_a_y"):
        paper["bib"]["pub_year"] = year.get_text(strip=True)
    if link := citations.get("href"):
        paper["citedby_url"] = link
        paper["cites_id"] = parse_qs(urlsplit(link).query).get("cites", [])
    return paper


def get_author(scholar_id):
    if not scholar_id:
        raise ValueError("Set GOOGLE_SCHOLAR_ID to your public Google Scholar profile ID")
    page = BeautifulSoup(fetch_page(scholar_id), "html.parser")
    author = parse_author(page, scholar_id)
    # The metrics table covers the whole profile, even if only some papers are listed.
    for row in page.select("tr.gsc_a_tr"):
        paper = parse_publication(row, scholar_id)
        key = paper["author_pub_id"]
        if key in author["publications"]:
            raise ValueError("Duplicate Scholar publication")
        author["publications"][key] = paper
    if not author["publications"]:
        raise ValueError("No publications returned by Scholar. Refusing to replace the previous data.")
    author["publications_complete"] = not page.select_one("#gsc_bpf_more:not([disabled])")
    author["updated"] = datetime.now(timezone.utc).isoformat()
    return author


def write_results(author, directory):
    badge = {"schemaVersion": 1, "label": "citations", "message": str(author["citedby"])}
    directory.mkdir(exist_ok=True, parents=True)
    for filename, data in [("gs_data.json", author), ("gs_data_shieldsio.json", badge)]:
        (directory / filename).write_text(json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8")


def write_snapshot(author, path):
    """Provide a dated fallback for Jekyll when the stats branch is stale or offline."""
    snapshot = {key: author[key] for key in ("citedby", "updated")}
    path.write_text(json.dumps(snapshot, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    profile = get_author(os.environ.get("GOOGLE_SCHOLAR_ID", "").strip())
    write_results(profile, Path(__file__).parent / "results")
    if not os.environ.get("GITHUB_ACTIONS"):
        write_snapshot(profile, Path(__file__).resolve().parent.parent / "_data" / "scholar.json")
    print(f"{profile['name']}: {profile['citedby']} citations, {len(profile['publications'])} publications")
