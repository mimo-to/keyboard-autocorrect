import unittest

from corrector import spell


@unittest.skipUnless(spell.is_available(), "symspellpy not installed")
class SpellHintsTest(unittest.TestCase):
    def test_hints_catch_typos_and_joined_words(self) -> None:
        hints = dict(spell.build_hints("wtf hwose tilingmanagers gamesinstalled alawys CHAGEND asuprise"))
        self.assertEqual(hints["hwose"][0], "whose")
        self.assertEqual(hints["tilingmanagers"][0], "tiling managers")
        self.assertEqual(hints["gamesinstalled"][0], "games installed")
        self.assertIn("always", hints["alawys"])
        self.assertEqual(hints["CHAGEND"][0], "changed")
        self.assertEqual(hints["asuprise"][0], "surprise")

    def test_hints_protect_slang_tools_contractions_and_placeholders(self) -> None:
        text = (
            "ig paru herder opencode wordwrap ades bruhh nah dont cant ⟦0⟧ "
            "doesn't didn't can't Please save the file before closing the terminal window."
        )
        self.assertEqual(spell.build_hints(text), [])

    def test_hints_protect_tech_terms_and_identifier_boundaries(self) -> None:
        text = (
            "ghostty konsole vulkan pydantic zoxide stdout uinput rsync socat "
            "KRunner EndeavourOS figma foo_stdout ghostty.conf figma.com non-prefill"
        )
        self.assertEqual(spell.build_hints(text), [])
        hints = dict(spell.build_hints("fix teh. ...hwose"))
        self.assertEqual(hints["teh"][0], "the")
        self.assertEqual(hints["hwose"][0], "whose")

    def test_never_touch_does_not_poison_suggestions(self) -> None:
        hints = spell.build_hints("bruhzz")
        for _, cands in hints:
            self.assertNotIn("bruhh", cands)

    def test_format_hints_block_empty_when_no_hints(self) -> None:
        self.assertEqual(spell.format_hints_block([]), "")
        block = spell.format_hints_block([("hwose", ["whose", "hose"])])
        self.assertIn("- hwose: whose, hose", block)


if __name__ == "__main__":
    unittest.main()
