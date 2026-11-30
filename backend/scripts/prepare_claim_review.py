"""Prepare a claim-review worksheet from a source-evaluation report without assigning scores."""

import argparse
import copy
import json
import re
from pathlib import Path

MARKER = re.compile(r"(?<!!)\[(\d+)\](?!\()")


def prepare(report):
    result = copy.deepcopy(report)
    for row in result.get("results", []):
        answer = row.get("answer")
        if not isinstance(answer, str) or not answer.strip():
            continue
        # Propose review units only: a reviewer must split/merge clauses and remove nonclaims.
        units = re.split(r"\n\s*\n|(?<=[.!?])\s+(?=[A-Z])", answer.strip())
        citations = {c.get("marker", i + 1): c for i, c in enumerate(row.get("citations", []))}
        proposals = []
        for unit in units:
            unit = unit.strip()
            if not unit:
                continue
            markers = list(dict.fromkeys(int(x) for x in MARKER.findall(unit)))
            proposals.append(
                {
                    "text": unit,
                    "markers": markers,
                    "referenced_sources": [
                        {
                            "marker": m,
                            "document_id": citations[m].get("document_id"),
                            "title": citations[m].get("title"),
                            "page_start": citations[m].get("page_start"),
                            "page_end": citations[m].get("page_end"),
                            "excerpt": citations[m].get("excerpt"),
                        }
                        for m in markers
                        if m in citations
                    ],
                    "invalid_markers": [m for m in markers if m not in citations],
                    "supported": None,
                    "cited": None,
                    "citation_supported": None,
                }
            )
        row.setdefault("review", {}).setdefault("claims", [])
        # Never overwrite existing human review.
        if not row["review"]["claims"]:
            row["review"]["claims"] = proposals
    result.setdefault(
        "review_provenance",
        {
            "reviewer": None,
            "independent_human_review": False,
            "notes": "Proposed units are unreviewed; inspect the original sources and edit all labels.",
        },
    )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.report.resolve() == args.output.resolve():
        parser.error("Use a different output file to preserve the original report")
    args.output.write_text(
        json.dumps(prepare(json.loads(args.report.read_text())), indent=2) + "\n"
    )


if __name__ == "__main__":
    main()
