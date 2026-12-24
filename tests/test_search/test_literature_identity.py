"""Scholarly source identities across lookup, search and merged records."""

import pytest

from clio_agent.search.literature import merge, parse_identifier
from clio_agent.search.literature_sources import crossref_record, openalex_record


def test_repository_paths_do_not_supply_preprint_ids() -> None:
    """A repository accession must not merge unrelated works or replace their links."""
    locations = [
        "https://www.osti.gov/biblio/1326044",
        "https://example.org/abs/hep-th/9711200",
        "https://arxiv.org.example.org/pdf/1706.03762v1.pdf",
        "https://example.org/?id=1706.03762",
        "https://arxiv.org/abs/extra/1706.03762",
    ]
    for url in locations:
        with pytest.raises(ValueError):
            parse_identifier(url)
    records = [
        openalex_record(
            {
                "doi": doi,
                "locations": [{"landing_page_url": url} for url in locations],
                "best_oa_location": {"landing_page_url": locations[0]},
            }
        )
        for doi in ("10.1000/one", "10.1000/two")
    ]
    works = merge([records, [crossref_record({"DOI": "10.1000/one"})]])
    assert len(works) == 2
    assert works[0].found_in == ["openalex", "crossref"]
    for work in works:
        assert "arxiv" not in work.ids
        assert work.readable_url == locations[0]
    assert parse_identifier("10.48550/other.1706.03762") == {"doi": "10.48550/other.1706.03762"}


@pytest.mark.parametrize(
    ("identifier", "url"),
    [
        ("1706.03762", "https://arxiv.org/abs/1706.03762v7?ref=search"),
        ("0706.0001", "https://arxiv.org/html/0706.0001v2#section"),
        ("hep-th/9711200", "http://export.arxiv.org/pdf/hep-th/9711200v3.pdf"),
        ("math.GT/0303109", "https://www.arxiv.org/abs/math.GT/0303109"),
    ],
)
def test_arxiv_versions_merge_across_identifier_forms(identifier: str, url: str) -> None:
    """A genuine landing page and a DOI resolve to the same versionless preprint."""
    doi = f"10.48550/arXiv.{identifier}"
    for value in (identifier, f"arXiv:{identifier}v1", url, doi, f"https://doi.org/{doi}"):
        assert parse_identifier(value) == {"arxiv": identifier}
    work = openalex_record(
        {
            "locations": [
                {"landing_page_url": "https://example.org/abs/2301.12345"},
                {"landing_page_url": url},
            ]
        }
    )
    (merged,) = merge([[crossref_record({"DOI": doi})], [work]])
    assert merged.ids["arxiv"] == identifier
    assert merged.readable_url == f"https://arxiv.org/abs/{identifier}"
    assert merged.found_in == ["crossref", "openalex"]
