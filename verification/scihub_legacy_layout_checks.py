"""Compare the legacy page heuristics on synthetic fixtures without browser or network access."""

from dataclasses import dataclass
import json

from lit.download.scihub_native import _check_page_state, _find_pdf_url


@dataclass
class PageFixture:
    html: str
    url: str = "https://example.invalid/paper"

    def content(self) -> str:
        return self.html

    def query_selector(self, _selector: str) -> None:
        return None  # The legacy HTML fallback can read these snapshots without a browser.


def main() -> None:
    pdf = '<embed id="pdf" src="/sample.pdf" type="application/pdf">'
    cases = (
        ("embedded_pdf", "ok", "ok", True, pdf),
        ("explicit_no_result", "not_found", "not_found", False, "<h1>No articles found for your request</h1>"),
        ("english_challenge", "captcha", "captcha", False, "<h1>Are you a robot?</h1>"),
        ("observed_chinese_challenge_title", "captcha", "ok", False, "<title>Sci-Hub: 你是机器人吗？</title>"),
        ("inactive_captcha_script_on_pdf_page", "ok", "captcha", True, f'{pdf}<script src="/captcha.js"></script>'),
    )
    outcomes = []
    for scenario, expected, legacy_expected, has_candidate, html in cases:
        page = PageFixture(html)
        actual = _check_page_state(page)
        candidate = _find_pdf_url(page) is not None
        assert (actual, candidate) == (legacy_expected, has_candidate), scenario
        outcomes.append({
            "scenario": scenario,
            "expected_visible_state": expected,
            "legacy_state": actual,
            "legacy_pdf_candidate": candidate,
            "state_matches": expected == actual,
        })
    print(json.dumps(outcomes, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
