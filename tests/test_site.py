"""Site hygiene: every docs page has a correct canonical, is in the
sitemap, and every internal .html link resolves to a real file."""
import pathlib
import re
import unittest

DOCS = pathlib.Path(__file__).resolve().parent.parent / "docs"
BASE = "https://gunraj20010.github.io/flakeledger/"


class TestSite(unittest.TestCase):
    def pages(self):
        return sorted(DOCS.glob("*.html"))

    def test_every_page_has_correct_canonical(self):
        for p in self.pages():
            text = p.read_text()
            m = re.search(r'<link rel="canonical" href="([^"]+)">', text)
            self.assertIsNotNone(m, f"{p.name} missing canonical")
            expected = BASE if p.name == "index.html" else BASE + p.name
            self.assertEqual(m.group(1), expected, p.name)

    def test_every_page_has_social_share_image(self):
        # No og:image meant every shared link (dev.to, PH, social)
        # rendered as a bare text card. Point at a real shipped asset.
        img = BASE + "assets/ph-1-waste-report.png"
        self.assertTrue((DOCS / "assets/ph-1-waste-report.png").exists())
        for p in self.pages():
            text = p.read_text()
            self.assertIn(f'<meta property="og:image" content="{img}">',
                          text, f"{p.name} missing og:image")
            self.assertIn('name="twitter:card"', text, p.name)

    def test_every_page_has_og_title_description_url(self):
        # og:image alone still renders a bare card on Slack/Discord/
        # LinkedIn: those scrapers need og:title, and og:url must
        # match the canonical or shares split across URLs.
        for p in self.pages():
            text = p.read_text()
            og_title = re.search(
                r'<meta property="og:title" content="([^"]+)">', text)
            self.assertIsNotNone(og_title, f"{p.name} missing og:title")
            self.assertRegex(
                text, r'<meta property="og:description" content="[^"]+">',
                f"{p.name} missing og:description")
            canon = re.search(r'<link rel="canonical" href="([^"]+)">', text)
            og_url = re.search(
                r'<meta property="og:url" content="([^"]*)">', text)
            self.assertIsNotNone(og_url, f"{p.name} missing og:url")
            self.assertEqual(og_url.group(1), canon.group(1),
                             f"{p.name} og:url != canonical")

    def test_sitemap_covers_every_page(self):
        sitemap = (DOCS / "sitemap.xml").read_text()
        for p in self.pages():
            url = BASE if p.name == "index.html" else BASE + p.name
            self.assertIn(url, sitemap, f"{p.name} not in sitemap")

    def test_internal_links_resolve(self):
        names = {p.name for p in self.pages()}
        for p in self.pages():
            for href in re.findall(r'href="([^"]+)"', p.read_text()):
                if href.endswith(".html") and "://" not in href:
                    self.assertIn(href.removeprefix("./"), names,
                                  f"{p.name} -> dead link {href}")

    def test_robots_points_at_sitemap(self):
        self.assertIn(BASE + "sitemap.xml", (DOCS / "robots.txt").read_text())

    def test_landing_conversion_path(self):
        text = (DOCS / "index.html").read_text()
        for needle in ("https://github.com/gunraj20010/flakeledger",
                       "gunraj20010/flakeledger@v1", "copyBtn",
                       "waste-report-example.html", "/discussions",
                       "metrics.html",
                       "pytest --junitxml=test-results/junit.xml",
                       "gotestsum --junitfile"):
            self.assertIn(needle, text, f"landing missing {needle}")


    def test_hosted_pilot_path_exists(self):
        # Hosted upload needs an API key; without a structured request
        # path, interested pilots dead-end. Templates + CTA links on
        # landing, README and the hosted root must stay in sync.
        root = DOCS.parent
        for name in ("hosted-pilot.yml", "install-help.yml", "config.yml"):
            p = root / ".github" / "ISSUE_TEMPLATE" / name
            self.assertTrue(p.exists(), f"missing issue template {name}")
        pilot = (root / ".github/ISSUE_TEMPLATE/hosted-pilot.yml").read_text()
        self.assertIn("never paste a secret", pilot)
        for rel in ("docs/index.html", "site/index.html", "README.md", "server.py"):
            self.assertIn("template=hosted-pilot.yml",
                          (root / rel).read_text(), f"{rel} missing pilot CTA")

    def test_every_install_snippet_runs_on_failure(self):
        # Without if: always() GitHub skips the step after a failing test
        # step — exactly the run FlakeLedger exists to report on.
        root = DOCS.parent
        for p in [root / "README.md", *self.pages()]:
            lines = p.read_text().splitlines()
            for i, line in enumerate(lines):
                if "uses: gunraj20010/flakeledger@" in line:
                    # Next line in a YAML block, or same line in the
                    # landing copy-button JS string ("...\n  if: always()").
                    nxt = lines[i + 1] if i + 1 < len(lines) else ""
                    self.assertIn("if: always()", line + nxt,
                                  f"{p.name}:{i + 1} snippet missing if: always()")

    def test_public_metrics_html_and_json_agree(self):
        # The trust claim is honest numbers; the page and the JSON once
        # drifted behind the traffic API and kept superseded targets.
        import json
        data = json.loads((DOCS / "metrics.json").read_text())
        page = (DOCS / "metrics.html").read_text()
        self.assertIn(f"{data['repo_views']} views / "
                      f"{data['repo_unique_visitors']} unique visitors", page)
        self.assertIn(f"GitHub stars: {data['stars']}", page)
        self.assertIn(f"Revenue: ${data['revenue_usd']}", page)
        self.assertIn(f"{data['pilot_emails_sent']} total", page)
        self.assertNotIn("300 installs, 40 private trials", page)
        self.assertIn("25 Jan 2027", page)

    def test_public_copy_names_native_formats_not_junit_only(self):
        # Native Jest/Playwright/Mocha/Go/.NET/CTRF support shipped, but
        # README/Marketplace/hosted copy still said "JUnit only" — a
        # first-install visitor on those runners would self-disqualify.
        root = DOCS.parent
        for rel in ("README.md", "action.yml", "server.py"):
            text = (root / rel).read_text()
            self.assertNotIn("JUnit test results only", text, rel)
            self.assertNotIn("from JUnit results", text, rel)
            for fmt in ("Jest", "Playwright", "Mocha", "RSpec", "Flutter", "TAP"):
                self.assertIn(fmt, text, f"{rel} missing {fmt}")

    def test_pricing_shows_free_tier_and_does_not_gate_free_features(self):
        # Pricing started at $19 and listed PR comments / quarantine
        # workflow as paid features, but both ship free in the Action —
        # a visitor would read the free product as paywalled.
        root = DOCS.parent
        for rel in ("docs/index.html", "site/index.html"):
            text = (root / rel).read_text()
            self.assertIn("$0", text, rel)
            self.assertIn("Public repos, forever", text, rel)
            self.assertNotIn("90-day history, PR comments", text, rel)
            self.assertNotIn("1-year history, quarantine workflow", text, rel)
            self.assertIn("hosted history", text, rel)

    def test_no_stale_hosted_or_pricing_claims(self):
        # Hosted dashboard is live on Railway, but comparison pages still
        # said "no hosted dashboard yet" and README/guide footers led with
        # $19 as if the Action were paywalled — contradicting the landing.
        root = DOCS.parent
        for rel in ("README.md", "docs/trunk-alternative.html",
                    "docs/datadog-test-optimization-alternative.html"):
            text = (root / rel).read_text()
            self.assertNotIn("no hosted", text, rel)
            self.assertNotIn("dashboard yet", text, rel)
            self.assertIn("Free for public repos", text, rel)
        for p in self.pages():
            self.assertNotIn("Flat pricing $19/$49/$99", p.read_text(), p.name)
            self.assertNotIn("JUnit test results only", p.read_text(), p.name)

    def test_second_landing_copy_is_not_a_dead_end(self):
        # site/index.html is a second landing copy kept in sync for
        # pricing, but it had zero links: no install CTA, example,
        # metrics, pilot or formats — anyone landing there dead-ended.
        text = (DOCS.parent / "site/index.html").read_text()
        for needle in ("https://github.com/gunraj20010/flakeledger",
                       "waste-report-example.html", "metrics.html",
                       "template=hosted-pilot.yml", "/discussions",
                       "Jest", "Playwright", "pytest",
                       'rel="canonical"', 'property="og:image"'):
            self.assertIn(needle, text, f"site/index.html missing {needle}")

    def test_readme_links_discussions(self):
        # Landing + site copy link Discussions; the README (what the
        # Marketplace renders) did not, so installers had no Q&A path.
        readme = (DOCS.parent / "README.md").read_text()
        self.assertIn("https://github.com/gunraj20010/flakeledger/discussions",
                      readme)

    def test_every_page_has_install_snippet(self):
        # metrics.html (linked from README badge + awesome PR bodies) and
        # waste-report-example.html (the shareable viral artifact) were
        # the only pages with no install path — arrivals dead-ended.
        for p in self.pages():
            self.assertIn("gunraj20010/flakeledger@v1", p.read_text(),
                          f"{p.name} missing install snippet")

    def test_every_page_has_favicon(self):
        # No favicon meant /favicon.ico 404ed and every tab, bookmark
        # and search result rendered with a blank generic icon.
        self.assertTrue((DOCS / "assets/logo.svg").exists())
        for p in self.pages():
            self.assertIn('<link rel="icon" href="assets/logo.svg"',
                          p.read_text(), f"{p.name} missing favicon")

    def test_landing_shows_how_to_enable_pr_verdict(self):
        # Landing sells "tells each PR whether a red build is real",
        # but pr-comment is opt-in and needs pull-requests: write —
        # without the snippet a one-line installer never sees the
        # headline feature and assumes it does not work.
        text = (DOCS / "index.html").read_text()
        for needle in ("pull-requests: write", 'pr-comment: "true"',
                       "github-token: ${{ secrets.GITHUB_TOKEN }}",
                       "updated in place"):
            self.assertIn(needle, text, f"landing missing {needle}")

    def test_readme_documents_every_action_input_and_output(self):
        # minute-rate sets the headline $ waste figure and pr-number
        # unblocks workflow_run installs, yet neither was in the README
        # the Marketplace renders. Every action.yml input/output must
        # be documented there so the reference cannot drift again.
        root = DOCS.parent
        action = (root / "action.yml").read_text()
        readme = (root / "README.md").read_text()
        for section in ("inputs", "outputs"):
            block = re.search(rf"^{section}:\n(.*?)(?=^\w)", action,
                              re.M | re.S).group(1)
            names = re.findall(r"^  ([\w-]+):", block, re.M)
            self.assertTrue(names, f"no {section} parsed from action.yml")
            for name in names:
                self.assertIn(f"`{name}`", readme,
                              f"README missing {section[:-1]} {name}")

    def test_internal_notes_are_gitignored(self):
        # Internal operating notes sit in this working copy; a stray
        # `git add .` must never publish checkout/distribution strategy
        # to the public repo. Guard the .gitignore entries.
        root = DOCS.parent
        ignored = (root / ".gitignore").read_text().splitlines()
        for name in ("CHECKOUT.md", "CONTENT-ROUND3.md", "DISTRIBUTION.md",
                     "GROWTH.md", "RESEARCH.md", "launch-devto.md",
                     ".flakeledger/", "flakeledger-quarantine.json"):
            self.assertIn(name, ignored, f".gitignore missing {name}")

    def test_trust_docs_match_shipped_product(self):
        # Hosted upload/dashboard and the metrics page shipped, but the
        # trust docs still called them [planned], SECURITY.md pointed at
        # a fake .example address and a non-existent fail-on-error input,
        # and the repo had no contributing/conduct/PR template (community
        # health 57%). Guard against the docs drifting behind the product.
        root = DOCS.parent
        for name in ("SECURITY.md", "PRIVACY.md", "TRUST.md"):
            text = (root / name).read_text()
            self.assertNotIn(".example", text, name)
            self.assertNotIn("fail-on-error", text, name)
            self.assertIn("upload: true", text, name)
        self.assertNotIn("hosted upload described here is **[planned]**",
                         (root / "PRIVACY.md").read_text())
        self.assertNotIn("Public metrics page spec [planned]",
                         (root / "TRUST.md").read_text())
        for rel in ("CONTRIBUTING.md", "CODE_OF_CONDUCT.md",
                    ".github/pull_request_template.md",
                    ".github/dependabot.yml"):
            self.assertTrue((root / rel).exists(), f"missing {rel}")
        # Install-help form must offer every shipped format family, not
        # just the JUnit-era runners.
        form = (root / ".github/ISSUE_TEMPLATE/install-help.yml").read_text()
        for runner in ("RSpec", "Mocha", ".NET", "TAP", "TestNG", "Allure",
                       "Robot Framework", "Newman", "TeamCity", "CTRF"):
            self.assertIn(runner, form, f"install-help missing {runner}")


if __name__ == "__main__":
    unittest.main()
