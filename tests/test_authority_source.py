"""Regression checks on independently retrieved, bounded source excerpts.

These tests protect source fidelity and the stated guard ordering; they are not
execution tests, a compiler/bytecode verification, or a complete contract audit.
"""
import hashlib
import json
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
SUPPLEMENT = ROOT / "data/authority/usdt-source-supplement-2026-09-10.md"
HASHES = {
    "token.onlyOwner": "dc4bbc5e7fa8ffa988e7c6835c1d6b4c77431724e23344fe73ed3201ebe0b212",
    "token.whenNotPaused": "9b478c93abd7f165a70d5e4b50e60ce2d9e144a61b415c488b38c8b952156575",
    "token.addBlackList": "8f623f781e1f899b94ff70a63d1eddda7396a54c6c4ff995ef5970c42d433d8f",
    "token.removeBlackList": "94b25d44f729506eb5f3968209740b392b17a2b7014b3a11cb4d07f6a0d76de4",
    "token.transfer": "77813a747b6965d149a774dbc6aa66276b7d1a328c01b87fcebb6a24843c10a5",
    "token.transferFrom": "fcff6ba013911c99bbfdb690eacc3081e3f2600fa14be527496fbd5583b991e2",
    "wallet.ownerExists": "2b274fed256b3c2d512766984d14341c959d9e9b21cd209eed2b0480d6775f55",
    "wallet.notConfirmed": "9af6f38dbd2928a46ff5296be13773ac3d9287804093a1ae9b560236f67b55e2",
    "wallet.submitTransaction": "276d0bd59c5c8adb9574656fe1950d3b74e948d0b50a0af72bf0d0fed9bb0fde",
    "wallet.confirmTransaction": "7ff9584b148130a79015f7a514275b97de71351d1d84890df00e2bfad6aca849",
    "wallet.executeTransaction": "86aa6cfc457dbdc79e62ab96a97154161b7363235e3cdae8fd992a35269ff190",
    "wallet.isConfirmed": "487f8d4ac53840a15df9986b7f726f96eec1cb16ae071432f2c2dc54d323a787",
    "wallet.addTransaction": "e34c05c8bdc58f56073fffd04e4cb23afbf56bb46a57567b4d4840fadab3376d",
}


class AuthoritySourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = SUPPLEMENT.read_text()
        cls.snippets = {
            name: (int(start), int(end), code)
            for name, start, end, code in re.findall(
                r"^### ([\w.]+) \(lines (\d+)-(\d+)\)\n\n```solidity\n(.*?)\n```",
                cls.text, re.M | re.S)
        }

    def test_source_excerpts_are_complete_and_byte_identical_after_lf_normalization(self):
        self.assertEqual(set(self.snippets), set(HASHES))
        for name, (start, end, code) in self.snippets.items():
            with self.subTest(name=name):
                self.assertEqual(len(code.splitlines()), end - start + 1)
                self.assertEqual(code.count("{"), code.count("}"))
                self.assertEqual(hashlib.sha256(code.encode()).hexdigest(), HASHES[name])

    def test_frozen_declarations_and_role_reads_match_the_example(self):
        token = next(d for d in json.loads((ROOT / "results/cross_issuer_survey.json").read_text()) if d["key"] == "USDT")
        wallet = next(d for d in json.loads((ROOT / "results/cross_issuer_aux.json").read_text()) if d["key"] == "USDT-multisig")
        for group, functions in (("token", token["freeze_functions"]), ("wallet", wallet["governance_functions"])):
            for function in functions:
                name = group + "." + function["name"]
                if name in self.snippets:
                    start, _, code = self.snippets[name]
                    self.assertEqual(start, function["line"])
                    self.assertEqual(" ".join(code.split("{", 1)[0].split()), function["decl"])
        owner = token["role_views"]["owner()"]
        self.assertEqual(owner, wallet["token"].lower())
        probes = token["holders"][owner]["probes"]
        self.assertEqual(probes["required()"], 3)
        self.assertEqual(len(set(probes["getOwners()"])), 6)

    def test_example_role_reads_are_ledger_rows_at_the_pinned_block(self):
        token = next(d for d in json.loads((ROOT / "results/cross_issuer_survey.json").read_text()) if d["key"] == "USDT")
        pinned = json.loads((ROOT / "results/authority_pinned_reads.json").read_text())["ethereum"]
        owner = token["role_views"]["owner()"]
        rows = {(row["contract"], row.get("function")): row for row in pinned["reads"]}
        wanted = [rows[token["token"].lower(), "owner()"], rows[owner, "required()"], rows[owner, "getOwners()"]]
        for row in wanted:
            self.assertEqual(row["block"], pinned["block"]["number"])
            self.assertEqual(row["block_timestamp"], pinned["block"]["timestamp"])
            self.assertNotEqual(row["endpoint"], row["confirmed_by"])
        words = re.findall("[0-9a-f]{64}", wanted[2]["result"])
        self.assertEqual("0x" + wanted[0]["result"][-40:], owner)
        self.assertEqual(int(wanted[1]["result"], 16), token["holders"][owner]["probes"]["required()"])
        self.assertEqual(["0x" + word[-40:] for word in words[2:]], token["holders"][owner]["probes"]["getOwners()"])
        self.assertEqual(token["state_read"]["block"], pinned["block"]["number"])
        self.assertEqual(token["holders"][owner]["state_read"]["block"], pinned["block"]["number"])

    def test_blacklist_guards_precede_both_dispatch_branches(self):
        for name, sender in (("transfer", "msg.sender"), ("transferFrom", "_from")):
            code = self.snippets["token." + name][2]
            guard = code.index(f"require(!isBlackListed[{sender}]);")
            self.assertLess(guard, code.index("if (deprecated)"))
            self.assertLess(guard, code.index("return super."))
        self.assertIn("isBlackListed[_evilUser] = true;", self.snippets["token.addBlackList"][2])
        self.assertIn("isBlackListed[_clearedUser] = false;", self.snippets["token.removeBlackList"][2])

    def test_quorum_checked_before_external_call_and_snapshot_limit_retained(self):
        code = self.snippets["wallet.executeTransaction"][2]
        self.assertLess(code.index("if (isConfirmed(transactionId))"), code.index("tx.destination.call"))
        self.assertIn("confirmations[transactionId][owners[i]]", self.snippets["wallet.isConfirmed"][2])
        self.assertIn("if (count == required)", self.snippets["wallet.isConfirmed"][2])
        self.assertIn("ownerExists(msg.sender)", self.snippets["wallet.confirmTransaction"][2])
        self.assertIn("notConfirmed(transactionId, msg.sender)", self.snippets["wallet.confirmTransaction"][2])
        self.assertIn("re-read at the gate-log cutoff block", " ".join(self.text.split()))
        self.assertIn("neither read proves that the same configuration held", " ".join(self.text.split()))
        self.assertEqual(self.text.count("Etherscan license field: `-NA-`"), 2)


def _survey():
    import importlib.util
    spec = importlib.util.spec_from_file_location("survey_issuers", ROOT / "scripts/survey_issuers.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TronSourceClosureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.survey = _survey()
        cls.closure = json.loads((ROOT / "results/authority_pinned_reads.json").read_text())[
            "tron"]["source_closure"]
        cls.spec = cls.survey.TRON_AUTHORITY_STATE["wallet"]
        cls.wallet = (ROOT / cls.closure["wallet"]["files"]["MultiSigWallet.sol"]["path"]
                      ).read_bytes().decode()

    def writes(self, text):
        found = self.survey.authority_writes({"MultiSigWallet.sol": text}, self.spec)["writes"]
        return [w for w in found if w["state"] in self.spec["state"]]

    def test_held_sources_are_the_recorded_files_and_writes_are_on_their_lines(self):
        for where in ("wallet", "token"):
            row = self.closure[where]
            for held in row["files"].values():
                self.assertEqual(hashlib.sha256((ROOT / held["path"]).read_bytes()).hexdigest(),
                                 held["sha256"])
            for write in row["writes"]:
                line = (ROOT / row["files"][write["file"]]["path"]).read_bytes().decode(
                ).splitlines()[write["line"] - 1]
                self.assertIn("".join(write["statement"].split()), "".join(line.split()))
            self.assertTrue(row["compilation"]["identical_up_to_metadata_hash"])
            self.assertTrue(row["holds"])

    def test_wallet_writes_are_the_constructor_and_four_wallet_only_functions(self):
        writes = self.writes(self.wallet)
        # The ledger's rows are what the parser finds in the held file, plus three derived flags.
        derived = ("required_events", "gated", "logged")
        self.assertEqual(writes, [{k: v for k, v in w.items() if k not in derived}
                                  for w in self.closure["wallet"]["writes"]
                                  if w["state"] in self.spec["state"]])
        outside = [w for w in writes if not w["constructor"]]
        self.assertEqual({w["function"] for w in outside},
                         {"addOwner", "removeOwner", "replaceOwner", "changeRequirement"})
        for write in outside:
            self.assertIn("onlyWallet", [g["modifier"] for g in write["guards"]])
            self.assertTrue(set(self.spec["state"][write["state"]]) & set(write["always_emits"]))
        self.assertEqual({w["function"] for w in writes if w["constructor"]}, {"MultiSigWallet"})

    def test_an_unlogged_conditional_or_ungated_write_is_found(self):
        silent = self.wallet.replace("        OwnerAddition(owner);\r\n    }", "    }", 1)
        self.assertNotEqual(silent, self.wallet)
        added = [w for w in self.writes(silent) if w["function"] == "addOwner"]
        self.assertTrue(added and all(not w["always_emits"] for w in added))
        maybe = self.wallet.replace("        RequirementChange(_required);",
                                    "        if (_required > 1) RequirementChange(_required);")
        (changed,) = [w for w in self.writes(maybe) if w["function"] == "changeRequirement"]
        self.assertEqual(changed["always_emits"], [])
        back_door = self.wallet.replace(
            "    /// @dev Returns list of owners.",
            "    function reset() public { required = 1; delete owners; }\r\n"
            "    /// @dev Returns list of owners.")
        extra = [w for w in self.writes(back_door) if w["function"] == "reset"]
        self.assertEqual([w["state"] for w in extra], ["owners", "required"])
        self.assertTrue(all(not w["guards"] and not w["always_emits"] for w in extra))

    def test_opcode_census_skips_push_data_and_the_metadata_tail(self):
        mark = self.survey.METADATA_MARK
        census = self.survey.opcode_census("60f4" "f4" "61ffff" "55" + mark + "f4ff")
        self.assertEqual((census["DELEGATECALL"], census["SELFDESTRUCT"], census["SSTORE"]),
                         (1, 0, 1))
        for where in ("wallet", "token"):
            for name in self.survey.CODE_REPLACING:
                self.assertEqual(self.closure[where]["opcodes"][name], 0, (where, name))


if __name__ == "__main__":
    unittest.main()
