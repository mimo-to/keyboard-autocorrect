import json
import unittest
from pathlib import Path

from corrector.pipeline import correct_text

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "real_prompts.json"
LIVE_FIXTURE_PATH = Path(__file__).parent / "fixtures" / "live_regressions.json"


class SmokeTest(unittest.TestCase):
    def test_fixture_loads_all_20_cases(self) -> None:
        cases = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        self.assertEqual(len(cases), 20)
        names = {c["name"] for c in cases}
        self.assertEqual(len(names), 20)
        short_ides = next(c for c in cases if c["name"] == "short_ides")
        self.assertIn("ideas", short_ides["must_not"])

    def test_passthrough_preserves_newlines_and_tokens(self) -> None:
        cases = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        for case in cases:
            out = correct_text(
                case["text"],
                generate_fn=lambda chunk, _no_think: (chunk, "stop"),
            )
            self.assertEqual(out, case["text"])

    def test_live_regressions_fixture_covers_known_misses(self) -> None:
        cases = json.loads(LIVE_FIXTURE_PATH.read_text(encoding="utf-8"))
        self.assertEqual(len(cases), 7)
        tokens = set()
        for case in cases:
            tokens.update(case["must_fix"])
        for token in ("pur", "akk", "nove", "nw", "dig", "soe"):
            self.assertIn(token, tokens)


if __name__ == "__main__":
    unittest.main()
