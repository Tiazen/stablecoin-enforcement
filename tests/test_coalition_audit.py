"""Regression checks for the audit's evidence boundaries; no network or writes."""

import gzip
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "coalition_audit", ROOT / "scripts" / "coalition_audit.py"
)
audit = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(audit)


class CoalitionEvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.deployments = audit.deployments()
        cls.by_id = {dep["id"]: dep for dep in cls.deployments}
        cls.summary = audit.summarise(cls.deployments)

    def test_unknown_signers_do_not_establish_one_organization(self):
        paths = self.by_id["TUSD"]["operations"]["transfer"]["control_paths"]
        self.assertTrue(paths)
        for path in paths:
            org = path["entity_coalition"]
            self.assertEqual(org["status"], "unresolved")
            self.assertIsNone(org["verified_organization_count"])
            self.assertEqual(org["optimistic_organization_lower_bound"], 1)
        self.assertEqual(paths[0]["key_coalition"]["threshold"], 2)
        self.assertEqual(paths[0]["key_coalition"]["signers"], 3)

    def test_one_eoa_is_not_one_verified_organization(self):
        paths = self.by_id["USDC"]["operations"]["transfer"]["control_paths"]
        self.assertTrue(any(p["key_coalition"]["min_keys"] == 1 for p in paths))
        self.assertTrue(all(p["entity_coalition"]["verified_organization_count"] is None
                            for p in paths))
        org = self.summary["transfer_organization_attribution"]
        self.assertEqual(org["verified_single_organization_count"], 0)
        self.assertEqual(org["unresolved_count"], 13)
        self.assertNotIn("transfer_single_entity_coalition", self.summary)

    def test_absence_of_a_found_path_is_not_proved_emptiness(self):
        for name in ("DAI", "USDe"):
            cell = self.by_id[name]["operations"]["transfer"]
            self.assertEqual(cell["status"], "not_found")
            self.assertFalse(cell["absence_proved"])
            self.assertFalse(cell["minimal_blocking_family_proved"])
            self.assertFalse(cell["upgrade_inspection"]["blocking_upgrade_absence_proved"])
            self.assertEqual(cell["control_paths"], [])
        self.assertIn("ward", self.by_id["DAI"]["operations"]["transfer"]["method_bound"])

    def test_unsurveyed_is_not_not_applicable(self):
        for operation in ("redeem", "withdraw"):
            self.assertEqual(self.by_id["DAI"]["operations"][operation]["status"], "unbacked")

    def test_upgrade_presence_is_not_arbitrary_blocking_authority(self):
        cell = self.by_id["USDC"]["operations"]["transfer"]
        paths = cell["control_paths"]
        upgrades = cell["unverified_paths"]
        self.assertEqual(len(upgrades), 1)
        scope = upgrades[0]["upgrade_scope"]
        self.assertTrue(scope["path_observed"])
        self.assertFalse(scope["arbitrary_blocking_replacement_proved"])
        self.assertIn("safety-preserving", scope["qualification"])
        self.assertNotIn("upgrade_scope", paths[0])

    def test_unread_timelock_proposers_do_not_become_one_signature(self):
        paths = self.by_id["PAXG"]["operations"]["transfer"]["unverified_paths"]
        upgrade = next(p for p in paths if "upgrade_scope" in p)
        self.assertIsNone(upgrade["key_coalition"]["min_keys"])
        self.assertEqual(upgrade["key_coalition"]["evidence_status"], "unresolved")
        self.assertEqual(self.summary["transfer_recorded_min_keys"]["PAXG"], 1)

    def test_upgrade_observation_alone_does_not_back_gusd_transfer(self):
        cell = self.by_id["GUSD"]["operations"]["transfer"]
        self.assertEqual(cell["status"], "unbacked")
        self.assertEqual(cell["cell_tier"], "none")
        self.assertEqual(cell["control_paths"], [])
        self.assertEqual(len(cell["unverified_paths"]), 1)
        observed = cell["unverified_paths"][0]
        self.assertEqual(observed["tier"], "A")
        self.assertTrue(observed["upgrade_scope"]["path_observed"])
        self.assertTrue(all(p["ok"] for p in observed["provenance"]))
        self.assertNotIn("GUSD", self.summary["transfer_recorded_min_keys"])

    def test_wbtc_report_assertion_is_retained_without_backing_redemption(self):
        cell = self.by_id["WBTC"]["operations"]["redeem"]
        self.assertEqual(cell["status"], "unbacked")
        self.assertEqual(cell["cell_tier"], "none")
        self.assertEqual(cell["control_paths"], [])
        observed = cell["unverified_paths"][0]
        refs = [p["ref"] for p in observed["provenance"]]
        self.assertTrue(any("custodian()" in ref for ref in refs))
        self.assertTrue(any(ref.startswith("report:") for ref in refs))
        self.assertIn("custody document", observed["unverified_reason"])

    def test_unverified_mechanisms_never_enter_positive_paths(self):
        preserved = 0
        for dep in self.deployments:
            for cell in dep["operations"].values():
                paths = cell["control_paths"]
                unverified = cell.get("unverified_paths", [])
                preserved += len(paths) + len(unverified)
                self.assertFalse(any(p.get("blocking_capability") == "unverified"
                                     for p in paths))
                self.assertTrue(all(p["blocking_capability"] == "unverified"
                                    for p in unverified))
                if cell["status"] in ("backed", "partial", "documentary"):
                    self.assertTrue(paths)
        self.assertEqual(preserved, 35)

    def test_documentary_discretion_is_not_key_control(self):
        cell = self.by_id["USDC"]["operations"]["redeem"]
        path = cell["control_paths"][0]
        self.assertEqual(cell["status"], "documentary")
        self.assertEqual(path["entity_coalition"]["status"], "documentary_party")
        self.assertEqual(path["entity_coalition"]["documentary_party_count"], 1)
        self.assertIsNone(path["entity_coalition"]["verified_organization_count"])
        self.assertEqual(path["key_coalition"]["evidence_status"], "not_applicable")

    def test_withholding_role_count_is_not_a_signature_threshold(self):
        paths = self.by_id["USDe"]["operations"]["redeem"]["control_paths"]
        withholding = next(p for p in paths if p["key_coalition"]["kind"] == "withholding")
        self.assertEqual(withholding["key_coalition"]["min_keys"], 20)
        self.assertIn("not a twenty-signature", withholding["note"])

    def test_cell_accounting_and_tiers(self):
        census = self.summary["cell_census"]
        self.assertEqual(census["n_cells"], 48)
        self.assertEqual(census["backed"], 18)
        self.assertEqual(census["unbacked"], 28)
        self.assertEqual(census["not_found"], 2)
        self.assertEqual(census["proved_empty"], 0)
        self.assertEqual(census["not_applicable"], 0)
        self.assertEqual(census["by_cell_tier"], {"A": 13, "R": 1, "D": 4, "none": 30})
        per_operation = self.summary["per_operation_evidence_tier"]
        self.assertEqual((per_operation["transfer"]["R"], per_operation["transfer"]["B"]), (1, 0))
        for tier, cells in census["by_cell_tier"].items():
            self.assertEqual(sum(row[tier] for row in per_operation.values()), cells, tier)
        self.assertEqual(len({(r["deployment"], r["operation"]) for r in census["rows"]}), 48)
        for dep in self.deployments:
            for cell in dep["operations"].values():
                self.assertNotIn("M", cell)

    def test_tron_transfer_cell_is_reconstructed_tier_only_while_the_replay_holds(self):
        cell = self.by_id["USDT-TRON"]["operations"]["transfer"]
        (path,) = cell["control_paths"]
        self.assertEqual((cell["cell_tier"], path["tier"]), ("R", "R"))
        self.assertEqual(path["key_coalition"]["evidence_tier"], "R")
        # The head-read bracket stays beside the reconstruction block.
        read = cell["state_read"]
        self.assertFalse(read["pinned"])
        self.assertLess(read["reconstructed_at_block"], read["block_before"])
        self.assertLessEqual(read["block_before"], read["block"])
        # The residual stays listed: a reconstruction, with the gate simulated at head.
        self.assertTrue(any(ref.startswith("report:") for ref in audit._refs(path["provenance"])))
        (residual,) = [row for row in self.summary["unbacked"]
                       if (row["deployment"], row["operation"]) == ("USDT-TRON", "transfer")]
        self.assertEqual(residual["status"], audit.RESIDUAL["R"])
        for phrase in ("not read at it", "simulation at head state, not at the block",
                       "declared in verified source that compiles to the deployed code"):
            self.assertIn(phrase, residual["status"])
        gate = next(w for w in audit.ART["pinned"]["tron"]["source_closure"]["token"]["writes"]
                    if w["function"] == "addBlackList")
        self.assertIn("onlyOwner", gate["declaration"])
        self.assertTrue(gate["gated"] and audit.tron_source_closed())
        self.assertEqual([dep["id"] for dep in self.deployments
                          for cell in dep["operations"].values() if cell["cell_tier"] == "R"],
                         ["USDT-TRON"])
        tron = audit.ART["pinned"]["tron"]
        rebuilt, gate = tron["reconstruction"], tron["blacklist_gate"]
        for holder, key in ((rebuilt["equals_head_read"], "signers"),
                            (rebuilt["event_completeness"], "full_node_receipts_match"),
                            (rebuilt["event_completeness"]["wallet_call_ledger"], "holds"),
                            (gate, "holds"),
                            (rebuilt["token"]["code_at_head"], "is_in_creation_code")):
            holder[key] = False
            try:
                self.assertEqual(audit.tron_transfer_tier(), "B", key)
            finally:
                holder[key] = True
        self.assertEqual(audit.tron_transfer_tier(), "R")

    def test_tron_blacklist_gate_is_owner_only_in_simulation_at_head_state(self):
        tron = audit.ART["pinned"]["tron"]
        gate, token = tron["blacklist_gate"], tron["reconstruction"]["token"]
        self.assertTrue(audit.tron_gate_shown())
        self.assertEqual((gate["contract"], gate["function"]),
                         (token["address"], "addBlackList(address)"))
        self.assertFalse(gate["broadcast"])
        self.assertEqual(gate["state"], "head")
        self.assertLessEqual(gate["block_before"]["number"], gate["block_after"]["number"])
        self.assertLess(tron["reconstruction"]["block"]["number"], gate["block_before"]["number"])
        owner, *others = gate["calls"]
        self.assertEqual(owner["caller"], token["owner"])
        self.assertEqual((owner["reverted"], owner["events"]), (False, ["AddedBlackList"]))
        self.assertEqual(len(others), 3)
        self.assertIn(tron["reconstruction"]["wallet"]["owners"][0], [c["caller"] for c in others])
        self.assertIn(token["constructor_owner"], [c["caller"] for c in others])
        for call in others:
            self.assertNotEqual(call["caller"], token["owner"])
            self.assertEqual((call["reverted"], call["events"]), (True, []), call)
        for where in ("wallet", "token"):
            self.assertTrue(tron["reconstruction"][where]["code_at_head"]["is_in_creation_code"])
        self.assertFalse(token["deprecated"])
        failures = len(audit.FAILURES)
        others[0]["reverted"], gate["holds"] = False, False
        try:
            audit.check_pins()
            self.assertEqual(len(audit.FAILURES), failures + 1, audit.FAILURES)
        finally:
            others[0]["reverted"], gate["holds"] = True, True
            del audit.FAILURES[failures:]

    def test_tron_ledger_shows_the_derived_owners_and_threshold_in_use(self):
        rebuilt = audit.ART["pinned"]["tron"]["reconstruction"]
        seen, block = rebuilt["observed_behaviour"], rebuilt["block"]["number"]
        self.assertTrue(seen["holds"])
        self.assertEqual(seen["derived_owner_set"], rebuilt["wallet"]["owners"])
        self.assertEqual(seen["derived_threshold"], rebuilt["wallet"]["required"])
        self.assertEqual(set(seen["ranges"]), {"last_executed", "since_last_governance_event"})
        self.assertEqual(seen["ranges"]["last_executed"]["executed"], 1000)
        for name, part in seen["ranges"].items():
            self.assertEqual(part["actors_outside_derived_owner_set"], [], name)
            self.assertLessEqual(set(part["actors"]), set(rebuilt["wallet"]["owners"]), name)
            self.assertEqual(part["signer_is_transaction_sender"], part["signer_actions"], name)
            self.assertEqual(part["executed_below_threshold"], 0, name)
            self.assertEqual(part["executed_above_threshold"], [], name)
            self.assertEqual(part["confirmations_standing_at_execution"],
                             {str(rebuilt["wallet"]["required"]): part["executed"]}, name)
            self.assertLessEqual(part["execution_blocks"][1], block, name)
            listed = part["add_blacklist"]
            self.assertGreater(listed["executed"], 0, name)
            self.assertEqual(listed["token_event_in_execution_transaction"], listed["executed"])
            self.assertLessEqual(listed["last"]["block"], block, name)
            self.assertRegex(listed["last"]["transaction"], r"^[0-9a-f]{64}$")
        whole = seen["ranges"]["since_last_governance_event"]
        self.assertGreater(whole["submission_blocks"][0], rebuilt["unchanged_from_block"])
        # The paired-window sample is the same set of executed freeze proposals.
        windows = next(w for w in audit.ART["windows"]["paired_windows"]
                       if "USDT Tron" in w["label"])
        self.assertEqual(whole["add_blacklist"]["executed"], windows["n"])
        shipped = json.loads(audit.OUT.read_text())["state_reads"]["tron"]
        self.assertEqual(shipped["reconstruction"]["observed_behaviour"], seen)
        failures = len(audit.FAILURES)
        seen["holds"] = False
        try:
            audit.check_pins()
            self.assertEqual(len(audit.FAILURES), failures + 1, audit.FAILURES)
        finally:
            seen["holds"] = True
            del audit.FAILURES[failures:]

    def test_all_frozen_provenance_resolves(self):
        self.assertFalse(audit.FAILURES, audit.FAILURES)
        self.assertEqual(len(audit.CHECKED), 203)

    def test_transfer_gate_reads_carry_one_block_per_chain_and_a_date(self):
        pin = audit.ART["windows"]["measured_at_block"]
        for dep in self.deployments:
            read = dep["operations"]["transfer"]["state_read"]
            self.assertTrue(read["records"], dep["id"])
            self.assertRegex(read["block_date"], r"^\d{4}-\d{2}-\d{2}$")
            self.assertTrue(read["block_utc"].startswith(read["block_date"]))
            if dep["chain"] == "ethereum":
                self.assertTrue(read["pinned"])
                self.assertEqual(read["block"], pin)
            else:
                self.assertFalse(read["pinned"])
                self.assertLessEqual(read["block_before"], read["block"])
                self.assertLess(read["unchanged_since_block"], read["block_before"])

    def test_a_read_at_another_block_is_rejected(self):
        record = audit.ART["survey"]["USDT"]
        stamp, failures = record["state_read"], len(audit.FAILURES)
        record["state_read"] = dict(stamp, block=stamp["block"] + 1)
        try:
            audit.gate_read(self.by_id["USDT-ETH"])
            audit.check_pins()
            self.assertEqual(len(audit.FAILURES), failures + 2, audit.FAILURES)
        finally:
            record["state_read"] = stamp
            del audit.FAILURES[failures:]

    def test_every_ledger_read_agrees_across_two_endpoints_in_the_raw_cache(self):
        pinned = audit.ART["pinned"]["ethereum"]
        block, raw = pinned["block"], {}
        with gzip.open(ROOT / "data/authority/pinned/eth_rpc.jsonl.gz", "rt") as cache:
            for line in cache:
                row = json.loads(line)
                raw[row["key"]] = row["value"]["value"]
        tag = hex(block["number"])
        self.assertGreaterEqual(len(pinned["reads"]), 30)
        for read in pinned["reads"]:
            self.assertEqual((read["block"], read["block_timestamp"]),
                             (block["number"], block["timestamp"]))
            self.assertNotEqual(read["endpoint"], read["confirmed_by"])
            if read["method"] == "eth_call":
                data = read["selector"] + read.get("arguments", "0x")[2:]
                params = [{"to": read["contract"], "data": data}, tag]
            elif read["method"] == "eth_getStorageAt":
                params = [read["contract"], read["slot"], tag]
            else:
                params = [read["contract"], tag]
            first, second = (raw[json.dumps([read[who], read["method"], params])]
                             for who in ("endpoint", "confirmed_by"))
            self.assertEqual(first, second, read)
            if read["method"] == "eth_getCode":
                self.assertEqual((len(first) - 2) // 2, read["result"]["code_bytes"])
            else:
                self.assertEqual(first, read["result"])
        self.assertEqual(pinned["agreement"]["reads"], len(pinned["reads"]))
        self.assertEqual(pinned["agreement"]["disagreements"], 0)

    def test_tron_reading_is_bracketed_and_tied_to_the_event_snapshot(self):
        tron = audit.ART["pinned"]["tron"]
        proof = tron["unchanged_since_snapshot"]
        self.assertFalse(tron["pinned"])
        self.assertTrue(proof["holds"])
        self.assertEqual(proof["governance_events_after_snapshot"], 0)
        self.assertGreaterEqual(proof["event_index_reached_block"], tron["block_after"]["number"])
        self.assertLess(proof["last_governance_event"]["block"], proof["snapshot"]["block"])
        self.assertLess(proof["snapshot"]["block"], tron["block_before"]["number"])
        for read in tron["reads"]:
            self.assertEqual((read["block_before"], read["block_after"]),
                             (tron["block_before"]["number"], tron["block_after"]["number"]))

    def test_no_probed_tron_interface_returned_state_at_a_past_block(self):
        tron = audit.ART["pinned"]["tron"]
        probes = tron["historical_read_probes"]
        self.assertGreaterEqual(len({p["host"] for p in probes}), 10)
        self.assertEqual({p["interface"] for p in probes}, {"JSON-RPC", "HTTP API"})
        for probe in probes:
            # A head-state answer cannot pass: the expected value differs from it.
            self.assertNotEqual(probe["expected_at_block"], probe["head_answer"])
            self.assertEqual(probe["outcome"] == "historical value",
                             probe["answer"] == probe["expected_at_block"], probe)
        obtained = any(p["outcome"] == "historical value" for p in probes)
        self.assertEqual(tron["historical_read_obtained"], obtained)
        self.assertEqual(tron["pinned"], obtained)
        self.assertTrue(any(p["outcome"].startswith("head value") for p in probes))
        summary = tron["historical_read_probe_summary"]
        self.assertEqual(summary["probes"], len(probes))
        self.assertEqual(summary["hosts"], len({p["host"] for p in probes}))
        self.assertEqual(sum(summary["outcomes"].values()), len(probes))
        self.assertIn("no historical read was obtained", tron["why_not_pinned"])

    def test_report_conclusions_stay_within_what_the_audit_records(self):
        report = " ".join((ROOT / "results/cross_issuer.md").read_text().split())
        doc = json.loads((ROOT / "results/coalition_audit.json").read_text())
        for phrase in doc["report_prose"]["withdrawn_phrases"]:
            self.assertNotIn(phrase.lower(), report.lower())
        cells = {d["id"]: d["operations"]["transfer"] for d in doc["deployments"]}
        for key in ("USDe", "DAI"):
            self.assertEqual((cells[key]["status"], cells[key]["absence_proved"]),
                             ("not_found", False))
        self.assertIn("bounded negative searches, not proofs of absence", report)
        self.assertEqual(doc["summary"]["transfer_organization_attribution"][
            "verified_single_organization_count"], 0)
        guards = doc["confiscation_guards"]
        self.assertEqual(guards["without_prior_freeze_check"], ["RLUSD.clawback"])
        self.assertTrue(all(g["prior_freeze_check"] for g in guards["functions"]
                            if g["deployment"] != "RLUSD"))
        # A report that drops a pinned conclusion, or restates a withdrawn one, is rejected.
        saved, failures = audit.ART["report"], list(audit.FAILURES)
        try:
            audit.ART["report"] = saved.replace("not proofs of absence", "proofs of absence") \
                + " The token contract cannot deprive anyone."
            audit.report_statements(doc["gate_workflows"], doc["deployments"], doc["summary"])
            added = audit.FAILURES[len(failures):]
            self.assertTrue(any("does not state" in f for f in added))
            self.assertTrue(any("still states 'cannot deprive anyone'" in f for f in added))
        finally:
            audit.ART["report"] = saved
            audit.FAILURES[:] = failures

    def test_tron_authority_state_is_written_only_by_gated_logged_functions(self):
        closure = audit.ART["pinned"]["tron"]["source_closure"]
        self.assertTrue(audit.tron_source_closed())
        for where in ("wallet", "token"):
            row = closure[where]
            unlogged = row["writes_without_an_event"]
            self.assertTrue(unlogged)
            constructors = {w["function"] for w in row["writes"] if w["constructor"]}
            self.assertLessEqual({u["function"] for u in unlogged}, constructors)
        write = next(w for w in closure["wallet"]["writes"] if w["function"] == "addOwner")
        emits, line = write["always_emits"], write["line"]
        try:
            write["always_emits"] = []
            self.assertFalse(audit.tron_source_closed())
            write["always_emits"], write["line"] = emits, line + 1
            self.assertFalse(audit.tron_source_closed())
        finally:
            write["always_emits"], write["line"] = emits, line
        opcodes = closure["wallet"]["opcodes"]
        try:
            opcodes["DELEGATECALL"] = 1
            self.assertFalse(audit.tron_source_closed())
        finally:
            opcodes["DELEGATECALL"] = 0
        shipped = json.loads(audit.OUT.read_text())["state_reads"]["tron"]["source_closure"]
        self.assertTrue(shipped["holds"] and shipped["wallet"]["holds"]
                        and shipped["token"]["holds"])

    def test_unpinned_tron_capture_is_dated_by_two_consecutive_submissions(self):
        tron = audit.ART["pinned"]["tron"]
        read, rebuilt = tron["earlier_state_read"], tron["reconstruction"]
        self.assertTrue(audit.tron_read_dated())
        low, high = read["lower_bound"], read["upper_bound"]
        listed = {s["submission"]: s for s in read["events"]["submissions"]}
        self.assertEqual(sorted(listed), list(range(
            read["events"]["last_submission_in_event_data"] + 1, high["submission"] + 1)))
        for bound in (low, high):
            self.assertEqual(listed[bound["submission"]]["block"], bound["number"])
            self.assertTrue(bound["full_node_receipt_has_the_submission"])
            self.assertTrue(bound["second_index"]["same_block"])
        gap = read["after_reconstruction_block"]
        self.assertEqual(gap["blocks"]["at_least"], low["number"] - rebuilt["block"]["number"])
        self.assertEqual(gap["blocks"]["at_most"],
                         high["number"] - 1 - rebuilt["block"]["number"])
        self.assertEqual(gap["hours"]["at_least"],
                         round((low["timestamp"] - rebuilt["block"]["timestamp"]) / 3600, 2))
        self.assertFalse(read["capture"]["origin"]["read_by"]["reads_from_an_event_index"])
        self.assertIn("not", read["does_not_show"] + read["own_clock"]["note"])
        # A capture whose counter is not the upper bound's id is not dated by these bounds.
        try:
            high["submission"] += 1
            self.assertFalse(audit.tron_read_dated())
        finally:
            high["submission"] -= 1
        shipped = json.loads(audit.OUT.read_text())["state_reads"]["tron"]["earlier_state_read"]
        self.assertEqual(shipped["read_interval"], read["read_interval"])

    def test_tron_configuration_is_replayed_from_creation_to_a_stated_block(self):
        tron = audit.ART["pinned"]["tron"]
        rebuilt, record = tron["reconstruction"], audit.ART["tron"]
        self.assertEqual(rebuilt["block"]["number"],
                         tron["unchanged_since_snapshot"]["snapshot"]["block"])
        self.assertRegex(rebuilt["block"]["hash"], r"^[0-9a-f]{64}$")
        self.assertEqual(rebuilt["wallet"]["owners"], record["signers"])
        self.assertEqual(rebuilt["wallet"]["required"], record["required"])
        self.assertEqual(rebuilt["token"]["owner"], record["owner"])
        self.assertFalse(rebuilt["token"]["deprecated"])
        self.assertEqual(set(rebuilt["equals_head_read"].values()), {True})
        # The replay is not vacuous: the constructor set is not the set at the block.
        self.assertNotEqual(rebuilt["wallet"]["constructor"]["owners"], rebuilt["wallet"]["owners"])
        self.assertNotEqual(rebuilt["token"]["constructor_owner"], rebuilt["token"]["owner"])
        for event in rebuilt["events_replayed"]:
            self.assertLessEqual(event["block"], rebuilt["block"]["number"])
        self.assertEqual(
            sorted((e["event"], e["transaction"]) for e in rebuilt["events_replayed"]),
            sorted((e["event"], e["transaction"]) for e in tron["governance_events"]))

    def test_tron_governance_event_list_passes_every_completeness_check(self):
        checks = audit.ART["pinned"]["tron"]["reconstruction"]["event_completeness"]
        self.assertEqual({(c["contract"], c["end"]) for c in checks["canaries"]},
                         {(c, end) for c in (audit.ART["tron"]["owner"], audit.ART["tron"]["token"])
                          for end in ("low", "high")})
        self.assertTrue(all(c["returned"] for c in checks["canaries"]))
        self.assertTrue(checks["full_node_receipts_match"])
        self.assertTrue(checks["earlier_capture_match"])
        for gate in checks["self_call_gate"]:
            self.assertTrue(gate["as_signer"]["reverted"], gate)
            self.assertFalse(gate["as_wallet"]["reverted"], gate)
            self.assertTrue(gate["as_wallet"]["events"], gate)
            self.assertFalse(gate["as_signer"]["events"], gate)
        sites = checks["event_emission_sites"]
        self.assertTrue(sites["equal"])
        self.assertEqual(sites["in_creation_code"], sites["in_the_gated_functions"])
        self.assertTrue(all(sites["in_creation_code"].values()))
        ledger = checks["wallet_call_ledger"]
        self.assertTrue(ledger["holds"])
        self.assertTrue(all(w["ended_on_empty_page"] for w in ledger["windows"]))
        self.assertEqual(ledger["submissions_found"], ledger["submissions_in_data"])
        self.assertEqual(ledger["event_transactions_found"], ledger["event_transactions_in_data"])
        self.assertEqual(ledger["submissions_only_in_ledger"], 0)
        self.assertEqual(ledger["successful_direct_governance_calls"], 0)
        self.assertEqual(ledger["submissions_changing_token_owner_or_deprecating"], 0)

    def test_a_tron_replay_that_differs_from_the_head_read_is_rejected(self):
        same = audit.ART["pinned"]["tron"]["reconstruction"]["equals_head_read"]
        failures = len(audit.FAILURES)
        same["required"] = False
        try:
            audit.check_pins()
            self.assertEqual(len(audit.FAILURES), failures + 1, audit.FAILURES)
        finally:
            same["required"] = True
            del audit.FAILURES[failures:]

    def test_tron_cache_and_ledger_hold_no_key_material(self):
        scripts = ROOT / "scripts"
        sys.path.insert(0, str(scripts))
        try:
            import survey_issuers
        finally:
            sys.path.remove(str(scripts))
        key = survey_issuers.api_key("TRONGRID_API_KEY")
        with gzip.open(ROOT / "data/authority/pinned/tron.jsonl.gz", "rt") as cache:
            text = cache.read()
        self.assertNotIn("TRON-PRO-API-KEY", text)
        if key:
            self.assertNotIn(key, text)
            self.assertNotIn(key, (ROOT / "results/authority_pinned_reads.json").read_text())

    def test_freeze_censuses_stop_at_their_recorded_cutoff(self):
        pin, later = audit.ART["windows"]["measured_at_block"], {}
        for record in audit.ART["survey"].values():
            self.assertLessEqual(record["event_census_to_block"], pin)
            for event in record["freeze_events"]:
                self.assertEqual(event["logs_to_block"], record["event_census_to_block"])
                if event["later_events_to_pinned_block"]:
                    later[record["key"], event["name"]] = event["later_events_to_pinned_block"]
        self.assertEqual(later, {("USDC", "Blacklisted"): 18, ("EURC", "Blacklisted"): 20})
        for shape in audit.ART["windows"]["freeze_transaction_shape"]:
            self.assertEqual(shape["checked_transactions"], shape["transactions"])
            self.assertEqual(sum(shape["call_targets"].values()), shape["transactions"])

    def test_weighted_quorum_is_a_pinned_read_and_weights_set_the_minimum(self):
        holders = audit.ART["survey"]["RLUSD"]["holders"]
        pauser = holders["0x83f7f1c6a1547afe2841943f428cf6ff28541fa9"]
        upgrader = holders["0x863c8754c298d3efec3863f2a46f1c71a355ce6c"]
        for wallet in (pauser, upgrader):
            self.assertEqual(wallet["state_read"]["block"],
                             audit.ART["windows"]["measured_at_block"])
            self.assertEqual(len(wallet["signer_weights"]), wallet["signers"])
            heaviest = sorted(wallet["signer_weights"], reverse=True)
            enough = wallet["min_signers_for_quorum"]
            self.assertGreaterEqual(sum(heaviest[:enough]), wallet["threshold"])
            self.assertLess(sum(heaviest[:enough - 1]), wallet["threshold"])
        self.assertEqual(self.summary["transfer_recorded_min_keys"]["RLUSD"],
                         pauser["min_signers_for_quorum"])
        upgrade = next(path for path in self.by_id["RLUSD"]["operations"]["transfer"]
                       ["unverified_paths"] if "upgrade_scope" in path)
        self.assertEqual(upgrade["key_coalition"]["min_keys"], upgrader["min_signers_for_quorum"])

    def test_gate_workflows_follow_the_log_census_for_all_sixteen_deployments(self):
        failures = len(audit.FAILURES)
        flows = audit.gate_workflows(self.deployments)
        self.assertEqual(len(audit.FAILURES), failures, audit.FAILURES)
        counts, rows = flows["counts"], {r["deployment"]: r for r in flows["per_address_freeze"]}
        self.assertEqual(counts["deployments"], len(self.deployments))
        self.assertEqual(counts["freeze_gate_writes_pending_record"], ["USDT-ETH", "USDT-TRON"])
        self.assertEqual(len(counts["freeze_gate_writes_pending_record"])
                         + len(counts["freeze_gate_writes_no_pending_record"]),
                         counts["with_per_address_freeze"])
        self.assertEqual(counts["with_per_address_freeze"]
                         + len(counts["without_per_address_freeze"]), counts["deployments"])
        self.assertEqual(sorted(counts["without_per_address_freeze"]),
                         ["DAI", "GUSD", "USDe", "WBTC"])
        self.assertEqual({g["deployment"]: g["governs"]
                          for g in flows["other_gates_with_pending_record"]}, audit.OTHER_GATE)
        self.assertEqual(counts["gates_with_pending_record"], 6)
        logged = {g["issuer"]: g for g in audit.ART["windows"]["gates"]}
        for row in rows.values():
            if "gate_contract" in row:
                self.assertEqual(row["pending_record_before_effect"],
                                 bool(row["pre_execution_records"]), row["deployment"])
                self.assertGreater(row["executions"], 0, row["deployment"])
        for key in ("USDC", "EURC", "PYUSD", "USDP", "BUSD", "PAXG"):
            self.assertEqual(rows[key]["workflow"], "single account, one transaction")
        for key in ("TUSD", "FDUSD", "RLUSD", "USDY"):
            self.assertEqual(rows[key]["workflow"], "off-chain signature aggregation")
            self.assertEqual(rows[key]["pre_execution_records"], 0)
        for key in ("PYUSD", "USDP", "BUSD"):
            self.assertFalse(rows[key]["earlier_gate"]["pending_record_before_effect"])
            self.assertLess(rows[key]["earlier_gate"]["freeze_transactions"],
                            rows[key]["freeze_transactions"])
        # The gate is the one at the read block: every freeze transaction is either through
        # it or counted as otherwise, for each deployment with a freeze.
        shapes = {s["key"]: s for s in audit.ART["windows"]["freeze_transaction_shape"]}
        counted = {r["deployment"]: r for r in rows.values() if "freeze_transactions" in r}
        self.assertEqual(len(counted), len(shapes))
        for name, row in counted.items():
            shape = shapes["USDT" if name == "USDT-ETH" else name]
            self.assertEqual(row["freeze_transactions"], shape["transactions"], name)
            self.assertEqual(row["freeze_transactions_through_gate_at_read_block"]
                             + row["freeze_transactions_otherwise"], shape["transactions"], name)
            side = shape["call_targets"] if row["gate_is_contract"] else shape["senders"]
            self.assertEqual(row["freeze_transactions_through_gate_at_read_block"],
                             side.get(row["gate_address"].lower(), 0), name)
            # The route classes partition the transactions, read from the sender-by-destination
            # cross-count, so no transaction is counted at two gates.
            routes, pairs = row["freeze_transactions_by_route"], shape["sender_by_destination"]
            self.assertEqual(sum(p["transactions"] for p in pairs), shape["transactions"], name)
            self.assertEqual(len({(p["sender"], p["destination"]) for p in pairs}), len(pairs))
            self.assertEqual(routes["read_block_gate"]["transactions"],
                             row["freeze_transactions_through_gate_at_read_block"], name)
            self.assertEqual(routes["earlier_gate"]["transactions"]
                             + routes["neither"]["transactions"],
                             row["freeze_transactions_otherwise"], name)
            self.assertEqual(sum(p["transactions"] for p in routes["neither"][
                "sender_by_destination"]), routes["neither"]["transactions"], name)
            self.assertEqual(sum(routes["earlier_gate"]["senders"].values()),
                             routes["earlier_gate"]["transactions"], name)
            self.assertEqual(
                routes["earlier_gate"]["transactions"]
                + routes["read_block_gate"]["of_which_sent_to_earlier_gate"],
                shape["call_targets"].get(routes["earlier_gate"]["address"], 0), name)
        self.assertEqual(sum(counts["freeze_transactions_by_route"].values()),
                         counts["freeze_transactions"])
        self.assertEqual(counts["freeze_transactions"],
                         sum(s["transactions"] for s in shapes.values()))
        self.assertEqual(counts["freeze_transactions_through_gate_at_read_block"]
                         + counts["freeze_transactions_otherwise"], counts["freeze_transactions"])
        (history,) = audit.ART["windows"]["freeze_registry_owners"]
        usdy, periods = counted["USDY"], history["periods"]
        self.assertEqual(usdy["gate_history"]["statement"], history["statement"])
        self.assertEqual(periods[-1]["owner"], usdy["gate_address"].lower())
        self.assertEqual((periods[-1]["threshold"], periods[-1]["signers"]),
                         (usdy["threshold"], usdy["signers"]))
        self.assertEqual(sum(p["freeze_transactions"] for p in periods),
                         usdy["freeze_transactions"])
        self.assertEqual(history["freeze_transactions_under_earlier_owners"],
                         usdy["freeze_transactions_otherwise"])
        self.assertTrue(history["logs_complete"])
        self.assertEqual(history["later_events_to_pinned_block"], 0)
        for before, after in zip(periods, periods[1:]):
            self.assertEqual(before["until_block"], after["from_block"])
            self.assertEqual(sum(before["destinations"].values()), before["freeze_transactions"])
        for period in periods:
            if not isinstance(period["threshold"], int):
                self.assertRegex(period["threshold"], r"^not (read|applicable): ")
        # A census that contradicts the recorded arrangement is rejected.
        gate = logged["FDUSD"]
        gate["advance_notice_on_chain"] = True
        try:
            audit.gate_workflows(self.deployments)
            self.assertGreater(len(audit.FAILURES), failures)
        finally:
            gate["advance_notice_on_chain"] = False
            del audit.FAILURES[failures:]
        shipped = json.loads(audit.OUT.read_text())
        self.assertEqual(shipped["gate_workflows"], flows)

    def test_report_prose_numbers_are_pinned_to_the_result_fields(self):
        failures = len(audit.FAILURES)
        flows = audit.gate_workflows(self.deployments)
        summary = audit.summarise(self.deployments)
        statements = audit.report_statements(flows, self.deployments, summary)
        self.assertEqual(len(audit.FAILURES), failures, audit.FAILURES)
        self.assertGreaterEqual(len(statements), 25)
        self.assertEqual(json.loads(audit.OUT.read_text())["report_prose"]["statements"],
                         statements)
        window = audit._window("Ethereum")
        self.assertIn(f"median {window['median_s'] / 3600:.2f} h over n={window['n']:,} freezes",
                      self.by_id["USDT-ETH"]["operations"]["transfer"]["control_paths"][0]["notice"])
        # A stale number in the fields' place is caught.
        median = window["median_s"]
        window["median_s"] = median - 78
        try:
            audit.report_statements(flows, self.deployments, summary)
            self.assertGreater(len(audit.FAILURES), failures)
            self.assertTrue(all(f.startswith("report prose:") for f in audit.FAILURES[failures:]))
        finally:
            window["median_s"] = median
            del audit.FAILURES[failures:]

    def test_model_report_ships_without_the_archived_draft(self):
        report = (ROOT / "results/coalition_model.md").read_text()
        self.assertNotRegex(report, r"(?im)^#+ .*archived")
        self.assertNotIn("superseded; not manuscript-ready", report)

    def test_reports_state_the_audit_census_and_the_full_destination_set(self):
        current = (ROOT / "results/coalition_model.md").read_text().split("# Archived draft")[0]
        census = self.summary["cell_census"]
        for label, key in (("Evidence-bearing", "backed"), ("Unbacked", "unbacked"),
                           ("Not found", "not_found"), ("Proved empty", "proved_empty"),
                           ("Not applicable", "not_applicable"), ("Total", "n_cells")):
            self.assertIn(f"| {label} | {census[key]} |", current)
        self.assertIn(f"verifies **{len(audit.CHECKED)}** pointers", current)
        table = audit.ART["report"].split("### The freeze transaction itself")[1].split("\n\n")[2]
        self.assertTrue(table.startswith("| Issuer |"))
        self.assertNotIn("sampled", table)
        for shape in audit.ART["windows"]["freeze_transaction_shape"]:
            if shape["key"] in ("USDT", "USDC", "EURC"):
                count = f"{shape['transactions']:,}"
                self.assertIn(f"{count}/{count} →", audit.ART["report"])

    def test_shipped_audit_has_current_schema_and_summary(self):
        shipped = json.loads(audit.OUT.read_text())
        self.assertEqual(shipped["schema_version"], 2)
        self.assertEqual(shipped["summary"], self.summary)
        self.assertFalse(shipped["upgrade_scope"]["mere_upgrade_presence_is_sufficient"])

    def test_check_mode_does_not_write(self):
        before = hashlib.sha256(audit.OUT.read_bytes()).digest()
        result = subprocess.run([sys.executable, str(ROOT / "scripts" / "coalition_audit.py"),
                                 "--check"], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(hashlib.sha256(audit.OUT.read_bytes()).digest(), before)

    def test_documentary_pointers_rest_on_short_excerpts_with_checksums(self):
        terms = audit.ART["terms"]["documents"]
        failures = len(audit.FAILURES)
        seen = audit.check_terms()
        self.assertEqual(len(audit.FAILURES), failures, audit.FAILURES[failures:])
        cited = {ref for ref in audit.CHECKED if ref.startswith("doc:")}
        self.assertEqual(seen["excerpts"], len(cited))
        for key, doc in terms.items():
            self.assertFalse(doc["snapshot"]["redistributed"])
            total = sum(len(e["text"]) for e in doc["excerpts"])
            # Excerpts are single clauses: a small part of the text, none a section.
            self.assertLess(max(len(e["text"]) for e in doc["excerpts"]), 300)
            self.assertLess(total, doc["snapshot"]["bytes"] // 20)
            for excerpt in doc["excerpts"]:
                self.assertEqual(hashlib.sha256(excerpt["text"].encode()).hexdigest(),
                                 excerpt["sha256"])
                self.assertIn(f"doc:{key}#{excerpt['text']}", cited)
                self.assertTrue(doc["archived_copy"]["excerpts_found"][excerpt["sha256"]])
            self.assertTrue(doc["archived_copy"]["found"])
        shipped = json.loads(audit.OUT.read_text())
        self.assertEqual({d["path"] for d in shipped["documents"].values()},
                         {"data/terms/snapshots.json"})
        self.assertIn("not redistributed", shipped["provenance_tiers"]["D"])

    def test_audit_holds_without_the_full_terms_texts_and_rejects_an_altered_excerpt(self):
        failures, docs = len(audit.FAILURES), dict(audit.ART["docs"])
        present = sum(text is not None for text in docs.values())
        try:
            # A public tree: no full text, the excerpts and their checksums alone.
            audit.ART["docs"].update({key: None for key in docs})
            seen = audit.check_terms()
            self.assertEqual(seen["full_texts_verified"], 0)
            self.assertEqual(len(audit.FAILURES), failures, audit.FAILURES[failures:])
            self.assertIsNotNone(audit.resolve("doc:tether-tos#" + audit.ART["terms"][
                "documents"]["tether-tos"]["excerpts"][0]["text"]))
            excerpt = audit.ART["terms"]["documents"]["tether-tos"]["excerpts"][0]
            text = excerpt["text"]
            excerpt["text"] = text.replace("may", "may not", 1)
            self.assertIsNone(audit.resolve("doc:tether-tos#" + text))
            audit.check_terms()
            self.assertTrue(any("does not match its checksum" in f
                                for f in audit.FAILURES[failures:]))
            excerpt["text"] = text
        finally:
            audit.ART["docs"].update(docs)
            del audit.FAILURES[failures:]
        if present:
            # With the text on the machine, a wrong place or another snapshot is caught too.
            excerpt = audit.ART["terms"]["documents"]["tether-tos"]["excerpts"][0]
            place = list(excerpt["characters"])
            try:
                excerpt["characters"] = [place[0] + 1, place[1] + 1]
                audit.check_terms()
                self.assertTrue(any("not at its recorded place" in f
                                    for f in audit.FAILURES[failures:]))
            finally:
                excerpt["characters"] = place
                del audit.FAILURES[failures:]
        result = subprocess.run([sys.executable, str(ROOT / "scripts" / "coalition_audit.py"),
                                 "--check", "--excerpts-only"], cwd=ROOT, capture_output=True,
                                text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("the full texts were not available here", result.stdout)


if __name__ == "__main__":
    unittest.main()
