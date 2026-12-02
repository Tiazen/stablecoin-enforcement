"""Publication-boundary invariants: every printed number traces to an artefact field."""
import csv
import importlib.util
import itertools
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections import Counter
from copy import deepcopy
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("paper_assets", ROOT / "scripts/make_paper_assets.py")
assets = importlib.util.module_from_spec(spec)
spec.loader.exec_module(assets)

PAPER_FLOATS = {"table-transfer-gates.tex", "table-workflows.tex", "table-outflows.tex", "table-atstake.tex", "table-bysize.tex", "table-calltype.tex", "table-validation.tex", "table-windows-year.tex", "table-gaps.tex", "table-sixmodel.tex",
                "table-periods.tex", "table-calibration.tex", "table-lifecycle.tex", "table-cohorts.tex",
                "figures/rolling-scores.tex"}
SUPPLEMENT_TABLES = {"table-supp-models.tex", "table-supp-authority-matrix.tex", "table-supp-native-rolling.tex",
                     "table-supp-fit-resolution.tex", "table-supp-decomposition.tex", "table-supp-blocksec-differences.tex",
                     "table-supp-bysize-blocks.tex", "table-supp-calltype-periods.tex",
                     "table-supp-bitok-windows.tex", "table-supp-cohort-tests.tex",
                     "table-supp-refit-eth.tex", "table-supp-refit-tron.tex", "table-supp-tron-write-sites.tex"}
SIGNED = re.compile(r"[-+]\d+\.\d{3,4}(?!\d)")


def resolve(node, path):
    """Path resolver written apart from the generator's, so a shared bug cannot hide a wrong field."""
    if not path:
        return node
    head, _, rest = path.partition(".")
    if head == "*":
        return [resolve(child, rest) for child in (node.values() if isinstance(node, dict) else node)]
    if head.startswith("["):
        # A selector value may itself contain dots; it ends at the closing bracket.
        selector, _, rest = path[1:].partition("]")
        wanted = dict(pair.split("=", 1) for pair in selector.split("&"))
        matches = [item for item in node if all(str(item[k]) == v for k, v in wanted.items())]
        assert len(matches) == 1, path
        return resolve(matches[0], rest.lstrip("."))
    return resolve(node[int(head)] if isinstance(node, list) else node[head], rest)


def scores(node, wanted, found=None):
    """Every float under keys named in `wanted`, at any depth."""
    found = set() if found is None else found
    if isinstance(node, dict):
        for key, value in node.items():
            if key in wanted:
                found.update(x for x in (value if isinstance(value, list) else [value]) if isinstance(x, float))
            scores(value, wanted, found)
    elif isinstance(node, list):
        for value in node:
            scores(value, wanted, found)
    return found


def subtrees(node, key, found=None):
    found = [] if found is None else found
    if isinstance(node, dict):
        for name, value in node.items():
            if name == key:
                found.append(value)
            subtrees(value, key, found)
    elif isinstance(node, list):
        for value in node:
            subtrees(value, key, found)
    return found


def printed(values):
    return {text for x in values for text in (f"{x:+.3f}", f"{x:+.4f}")}


class PublicationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = assets.render()
        cls.artefacts = {key: json.loads((ROOT / "results" / name).read_text()) for key, name in assets.ARTEFACTS.items()}
        cls.artefacts["WE"] = assets.wallet_events(cls.artefacts["LS"])
        cls.artefacts["GR"] = assets.gate_routes(cls.artefacts["CS"], cls.artefacts["CA"])
        cls.macros = {m.name: m for m in assets.macros(cls.artefacts)}

    @unittest.skipUnless(shutil.which("pandoc"), "optional Markdown export requires Pandoc")
    def test_markdown_export_retains_full_width_abstract(self):
        import sys
        sys.path.insert(0, str(ROOT / "scripts"))
        import export_paper
        content = export_paper.render()
        self.assertIn("# Abstract", content)
        self.assertLess(content.index("# Abstract"), content.index("# Introduction"))

    def test_offline_guard_cannot_query_with_credentials(self):
        import sys
        sys.path.insert(0, str(ROOT / "scripts"))
        import verify_event_coverage
        with patch.dict("os.environ", {"ETHERSCAN_API_KEY": "test-not-a-real-key"}), \
                patch.object(verify_event_coverage, "logs_in_block", side_effect=AssertionError("network called")):
            self.assertEqual(verify_event_coverage.main(["--offline"]), 0)

    def test_generated_files_are_current_and_deterministic(self):
        self.assertEqual(self.files, assets.render())
        self.assertEqual(set(self.files), PAPER_FLOATS | SUPPLEMENT_TABLES | {"generated-results.tex", "supp-model-specification.tex"})
        for name, text in self.files.items():
            self.assertEqual((ROOT / "latex" / name).read_text(), text, name)

    def test_every_table_file_has_a_generator(self):
        on_disk = {p.name for p in (ROOT / "latex").glob("table-*.tex")}
        self.assertEqual(on_disk, {n for n in self.files if n.startswith("table-")})

    def test_every_macro_resolves_to_its_artefact_field(self):
        defined = re.findall(r"\\newcommand\{\\(\w+)\}\{([^{}]*)\}\n", self.files["generated-results.tex"])
        self.assertEqual(defined, [(m.name, m.value) for m in self.macros.values()])
        self.assertEqual(len(defined), self.files["generated-results.tex"].count("\\newcommand"))
        for m in self.macros.values():
            field = resolve(self.artefacts[m.artefact], m.path)
            self.assertIsNotNone(field, m.name)
            self.assertEqual(m.fmt(field), m.value, m.name)
            self.assertTrue(m.value.strip(), m.name)

    def test_macro_values_follow_the_formatting_rule(self):
        robustness, survival = self.artefacts["TR"], self.artefacts["LS"]
        pooled = robustness["chains"]["eth"]["rolling"]["pooled"]["interval_target_refit"]["7"]
        low, high = pooled["percentile_interval_95"]
        self.assertEqual(self.macros["EthRollingDifference"].value, f'${pooled["b0_minus_q4"]:+.4f}$')
        self.assertEqual(self.macros["EthRollingInterval"].value, f"${low:+.4f}$ to ${high:+.4f}$")
        year = survival[0]["destruction"]["cif_ci"]["365"]
        self.assertEqual(survival[0]["chain"], "Ethereum")
        self.assertEqual(self.macros["EthDestructionYear"].value, f'{100 * year["estimate"]:.1f}')
        self.assertEqual(self.macros["EthDestructionYearInterval"].value,
                         f'{100 * year["lower"]:.1f} to {100 * year["upper"]:.1f}')
        self.assertEqual(self.macros["EthSnapshotBlock"].value, f'{survival[0]["snapshot_block"]:,}')
        expected = {"EthRollingN": "1,059", "EthRollingDifference": "$-0.0883$",
                    "EthRollingInterval": "$-0.1311$ to $-0.0475$", "TronRollingInterval": "$-0.0160$ to $+0.1684$",
                    "EthRollbackDifference": "$+0.1165$", "TronRollbackInterval": "$+0.0930$ to $+0.3163$",
                    "EthPeriodsPointQFour": "4", "EthPeriodsClearQFour": "2", "EthSixModelOrder": "Q4, B0, Q3, Q5, Q2, Q1",
                    "TronSixModelOrder": "B0, Q4, Q1 = Q5, Q3, Q2", "EthIndependentModelsGap": "1.3014",
                    "EthDestructionYearInterval": "33.1 to 36.6", "TronReleaseYearObserved": "5.2",
                    "EthFullYearN": "2,444", "EthSnapshotBlock": "25,936,089", "TronSnapshotBlock": "86,080,021",
                    "DestructionGapShareEthMix": "45.3", "ObservedDestructionCompositionShare": "43.9",
                    "BitOKRows": "18", "BitOKRowsEqual": "18", "BitOKUnexplained": "0", "BlockSecDestroyedMillions": "698.42",
                    "EthBlockSecAddresses": "657", "TronBlockSecAddresses": "3,506",
                    "EthRollbackFirstStart": "18 June 2019",
                    "EthSnapshotTime": "8 September 2026, 23:59:59 UTC", "AuthorityPinBlock": "25,941,326",
                    "AuthorityPinDate": "9 September 2026", "AuthorityPinReads": "1,709", "AuthorityPinReadsAgreeing": "1,709",
                    "TronHeadReadBlock": "88,438,158", "TronGovernanceChangesSinceSnapshot": "0", "AuditCells": "48",
                    "AuditSupported": "18", "AuditUnbacked": "28", "AuditNotFound": "2", "AuditTransferGates": "13",
                    "AuditOneSignatureGates": "7", "AuditProvenancePointers": "203", "USDTGateExecutions": "5,338",
                    "USDTFreezesViaWallet": "3,109", "RLUSDMaxBatch": "151", "WorkflowDeployments": "10", "WorkflowTransactions": "4,936", "WorkflowFreezeEvents": "5,379",
                    "WorkflowSurveyedDeployments": "15", "WorkflowWithoutFreezeEventNames": "DAI, GUSD, USDe and WBTC",
                    "WorkflowFreezeWithoutLogNames": "FDUSD", "USDYFreezeAddresses": "106", "USDYMaxBatch": "93",
                    "GatePerAddressFreeze": "12", "GateFreezePendingRecord": "2", "GateFreezeNoPendingRecord": "10",
                    "GateOtherPendingRecord": "4", "GatePendingRecord": "6", "GateSingleAccount": "6", "GateOffChainAggregation": "4",
                    "GateOnChainLedger": "2", "BUSDEarlierGateFreezes": "218", "GateFreezesThroughReadBlockGate": "4,179",
                    "GateFreezesOtherwise": "757",
                    "GateFreezeTransactions": "4,936", "USDCFreezesThroughGate": "557", "BUSDFreezesOtherwise": "220",
                    "USDYFreezesThroughGate": "1", "USDYFreezeDestinations": "4", "USDYFreezesUnderEarlierOwners": "12",
                    "USDYOwnerOneFromDate": "11 July 2023", "USDYOwnerOneThreshold": "4", "USDYOwnerOneSigners": "7",
                    "USDYOwnerOneFreezeAddresses": "98", "USDYOwnerThreeThreshold": "1", "USDYOwnerPeriods": "4",
                    "USDeOtherGatePreRecords": "136",
                    "EthOutflowMovers": "122", "EthOutflowMoverShare": "3.9", "EthOutflowGrossMillions": "89.07",
                    "TronOutflowMovers": "504", "TronOutflowGrossMillions": "169.27", "EthOutflowPublishedMovers": "115",
                    "EthOutflowChangedFreezes": "7", "TronOutflowChangedFreezes": "2", "EthOutflowChangedByTruncation": "7",
                    "TronOutflowChangedByTruncation": "2", "OutflowBoundaryRuleChanges": "0", "EthOutflowCappedHistories": "73",
                    "EthOutflowCappedFlagged": "40", "TronOutflowSecondSourceAgreeing": "144",
                    "EthWalletLastBlock": "25,940,504", "EthWalletLastTime": "9 September 2026, 14:46:59 UTC",
                    "TronWalletLastBlock": "86,077,429", "EthWalletEventsAfterSnapshot": "5", "EthProposalsAfterSnapshot": "1",
                    "TronWalletEventsAfterSnapshot": "0", "EthProposalsAtSnapshot": "5,692", "WorkflowCensusBlock": "25,940,896",
                    "TronForecastCutoffTime": "8 September 2026, 21:50:21 UTC", "EthRollbackAllPeriods": "25",
                    "TronRollbackAllPeriods": "14", "EthRollbackPeriods": "20", "EthRollbackAllN": "4,480",
                    "EthRollbackAllDifference": "$+0.0775$", "EthRollbackAllInterval": "$+0.0178$ to $+0.1372$",
                    "TronRollbackAllInterval": "$+0.0862$ to $+0.4064$", "RollbackMinTrainingProposals": "30",
                    "TronRollbackBlockCorrelation": "$+0.66$", "EthScoredPeriods": "29", "TronScoredPeriods": "18",
                    "TronDelayTrackingExcluded": "1", "TronDelayTrackingPeriods": "17", "EthPeriodsClearQFourT": "1",
                    "NativePeriods": "8", "NativeBZeroFirstPeriods": "8", "NativeFailedFits": "1",
                    "CohortTestHorizons": "30, 90, 180, 365 and 730", "EthCohortTests": "9", "EthCohortTestsUntestable": "1",
                    "EthCohortTestCombinations": "10", "CohortSupportShare": "50", "CohortMinAtRisk": "20",
                    "EthBitOKProposals": "1,531", "EthBitOKUnexecuted": "39", "TronBitOKProposals": "6,126",
                    "TronBitOKUnexecuted": "57"}
        self.assertEqual({name: self.macros[name].value for name in expected}, expected)

    def test_third_round_macros_follow_their_artefacts(self):
        expected = {"ForecastMinThreshold": "2", "EthHeldoutFreezes": "656", "EthHeldoutFreezesShare": "61.9",
                    "EthHeldoutDestructions": "215", "EthHeldoutRemovals": "103", "EthHeldoutOtherCalls": "56",
                    "EthHeldoutNotExecuted": "29", "EthHeldoutOther": "403", "TronHeldoutFreezes": "3,587",
                    "TronHeldoutOther": "1,395", "TronFreezeSameTransaction": "3,585", "TronFreezeSeparateTransaction": "2",
                    "EthFreezeOnlyDifference": "$-0.0492$", "EthFreezeOnlyInterval": "$-0.1139$ to $+0.0323$",
                    "TronFreezeOnlyInterval": "$+0.0047$ to $+0.2398$", "TronFreezeOnlyIntervalT": "$-0.0060$ to $+0.2606$",
                    "TronFreezeOnlyIntervalLongBlocks": "$-0.0222$ to $+0.2906$", "EthOtherOnlyIntervalT": "$-0.2125$ to $-0.0913$",
                    "TronOtherOnlyDifference": "$-0.0764$",
                    "EthFreezeObservedOneHour": "46.6", "EthFreezeQFourOneDay": "82.0", "EthCalibrationCensoredOneHour": "3",
                    "TronCalibrationCensoredOneDay": "2", "EthRollingIntervalT": "$-0.1356$ to $-0.0410$",
                    "TronRollbackAllIntervalT": "$+0.0609$ to $+0.3910$", "PeriodBlocksMin": "13", "PeriodBlocksMax": "14",
                    "PeriodIntervalCoverageMin": "0.916", "PooledIntervalCoverage": "0.942", "CoarseBinSeconds": "60",
                    "EthCoarseBinDifference": "$-0.0288$", "EthCoarseBinInterval": "$-0.0739$ to $+0.0208$",
                    "EthNativeRollingDifference": "$+0.6662$", "EthNativeRollingN": "809",
                    "EthPrimaryInsideInitial": "1,059", "TronPrimaryInsideInitial": "2,325",
                    "TronPrimaryInsideInitialTraining": "2,657", "TronPrimaryInsideNeither": "0",
                    "BoxConstrainedModels": "Q1, Q2, Q3, Q4 and Q5", "RateBoxLowerExponent": "-12", "RateBoxUpperExponent": "3",
                    "ShapeBoxLowerExponent": "-4", "CalendarBoxUpperExponent": "6", "QFourStartingPoints": "3",
                    "BZeroStartingPoints": "1", "QFourFits": "102", "QFourFitsOnBox": "65", "FittedPeriods": "47",
                    "TargetFailedFits": "0", "PeriodsLostToFailedFits": "0", "EthDelayTrackingShiftP": "$p=0.034$",
                    "TronDelayTrackingShiftP": "$p=0.176$", "EthDelayTrackingShifts": "29",
                    "EthDelayTrackingDifferenceRho": "$+0.18$", "TronDelayTrackingDifferenceN": "16",
                    "EthFirstFreezeBlocks": "2,650", "TronFullYearBlocks": "4,030", "EthReleaseYearBlockSERatio": "2.01",
                    "EthDestructionYearObservedBlockInterval": "37.2 to 41.5", "ClusterTestMinBlocks": "30",
                    "ClusterTestMinOutcomeBlocks": "10", "EthClusterTestsRelease": "0", "EthClusterTestsReleaseNotComputable": "5",
                    "EthClusterTestsDestructionRejected": "5", "TronClusterTestsRelease": "1", "TronClusterTestsDestruction": "3",
                    "TronClusterTestsDestructionNotComputable": "2", "EthCohortTestsWithPartialCell": "7",
                    "TronCohortTestsWithPartialCell": "8", "ObservedDestructionCompositionShareInterval": "34.2 to 54.4",
                    "ObservedDestructionCompositionShareBlockInterval": "33.0 to 55.2",
                    "DestructionGapShareEthMixBlockInterval": "35.0 to 56.0", "EthOutflowLogsOutsideWindow": "1",
                    "OutflowPlacements": "4", "EthOutflowPlacementMoverChanges": "0", "TronOutflowPlacementMoverChanges": "0",
                    "EthOutflowPlacementMaxAmount": "1,193.00", "TronOutflowPlacementMaxAmount": "102,250.00",
                    "TronOutflowPlacementMaxTransfers": "1", "BlockSecDifferences": "5", "BlockSecDifferencesUnexplained": "0",
                    "BlockSecCellsEqualUTC": "43", "BlockSecCellsEqualUTCPlusEight": "26", "BlockSecCellsEqualUTCMinusFive": "26",
                    "ValidationEventsTotal": "15,174", "ValidationEventsBitOKWindow": "9,456",
                    "ValidationEventsBlockSecYear": "5,259", "ValidationEventsOutside": "5,718",
                    "EthBitOKUnexecutedAllActions": "43", "EthBitOKUnexecutedOtherActions": "4",
                    "TronBitOKUnexecutedAllActions": "58", "TronBitOKUnexecutedOtherActions": "1",
                    "TronReconstructionBlock": "86,077,429", "TronReconstructionDate": "8 September 2026",
                    "TronHistoricalReadProbes": "162", "TronHistoricalReadHosts": "13", "TronWalletCreationBlock": "27,502,154",
                    "TronTokenCreationBlock": "8,418,292", "TronGovernanceEventsReplayed": "3",
                    "TronWalletLedgerTransactions": "21,812", "TronWalletLedgerSubmissions": "10,756",
                    "EthUnpairedEvents": "0", "TronUnpairedEvents": "29", "EthRepeatBlacklistEvents": "10",
                    "TronRepeatBlacklistEvents": "30", "EthFreezeAddresses": "3,099", "TronFreezeAddresses": "8,246"}
        self.assertEqual({name: self.macros[name].value for name in expected}, expected)
        # The t-approximation p-value assumes independent periods; nothing printed may rest on it.
        self.assertFalse([m.name for m in self.macros.values() if "p_value_t_approximation" in m.path])
        removed = ("Placebo", "CP", "NYT")
        self.assertFalse([name for name in self.macros if name.startswith(removed) or name.endswith("DelayTrackingP")])
        self.assertNotIn("TP", assets.ARTEFACTS)
        for note in ("OutflowTransfersNote", "OutflowRoundingNote"):
            self.assertRegex(self.macros[note].value, r"^[A-Z][^0-9]*\.$")
        rebuilt = self.artefacts["XO"]
        for _, c, _ in assets.CHAINS:
            partition = rebuilt["chains"][c]["log_partition"]
            self.assertEqual(self.macros[("Eth" if c == "eth" else "Tron") + "OutflowTransfers"].value,
                             f'{partition["inside_window_positive_value"]["logs"]:,}')
        for chain in self.artefacts["TR"]["chains"].values():
            for subset in chain["freeze_only"]["pooled"].values():
                self.assertTrue(all(score["percentile_interval_supported"] for score in subset["interval_target_refit"].values()))
        events = self.artefacts["TM"]["meta"]["freeze_join"]["tron"]
        self.assertEqual(events["blacklist_events"] - events["events_unpaired"], events["proposals_matched"])

    @unittest.skipUnless(hasattr(time, "tzset"), "needs a switchable local time zone")
    def test_dates_do_not_depend_on_the_local_time_zone(self):
        for zone in ("Pacific/Auckland", "America/Los_Angeles"):
            with patch.dict(os.environ, {"TZ": zone}):
                time.tzset()
                try:
                    self.assertEqual(assets.day("2019-06-18"), "18 June 2019")
                    self.assertEqual(assets.second("2026-09-08T23:59:59+00:00"), "8 September 2026, 23:59:59 UTC")
                finally:
                    os.environ.pop("TZ", None)
                    time.tzset()

    def test_external_agreement_macro_refuses_a_difference(self):
        validation = deepcopy(self.artefacts["EV"])
        comparison = validation["blocksec"]["comparisons"][0]
        comparison["ours"] += 1
        comparison["difference"] = 1
        with self.assertRaises(AssertionError):
            assets.macros({**self.artefacts, "EV": validation})
        comparison["explanation"] = ""
        self.assertEqual(assets.unexplained_differences(validation), "1")

    def test_no_table_mixes_native_and_target_matched_scores(self):
        robustness, timing = self.artefacts["TR"], self.artefacts["TM"]
        names = {"mean_log_score", "b0_mean", "q4_mean", "b0_minus_q4", "mean_difference", "percentile_interval_95",
                 "jackknife_t_interval_95"}
        native, matched = set(), set()
        for chain in robustness["chains"].values():
            for tree in subtrees(chain, "native_density") + [chain["primary"]["density"]]:
                scores(tree, names, native)
            for key in ("target_refit_density", "target_refit_interval", "interval_target_refit",
                        "density_target_refit", "target_refitted"):
                for tree in subtrees(chain, key):
                    scores(tree, names, matched)
            # Evidence summaries repeat the interval-target contrasts.
            scores([design["pooled"] for design in chain["evidence"].values()], names, matched)
            for fit in chain["rolling"]["pooled"]["fit_and_resolution"]:
                scores(fit, names, native if fit["fit"] == "native_objective" else matched)
            # Bin-width refits and the second roll-back range are computed on interval-target fits.
            scores(chain["resolution_sensitivity"], names, matched)
            scores(chain["rollback"]["moving_block_ranges"], names | {"range_95"}, matched)
            # The call-type cells are target refits too; the seven pooled scores sit in a dictionary by model.
            scores(chain["call_type"], names, matched)
            matched.update(chain["call_type"]["seven_model_order_primary_pooled"]["interval"]["mean_log_score"].values())
        scores(timing["models"], {"loglik_per_proposal"}, native)
        # B0 has one fit under both labels; a value printed identically under both identifies neither.
        only_native, only_matched = printed(native) - printed(matched), printed(matched) - printed(native)
        families = {}
        for name, text in self.files.items():
            if not name.startswith("table-"):
                continue
            tokens = set(SIGNED.findall(text))
            families[name] = (bool(tokens & only_native), bool(tokens & only_matched))
            # Only the table built to compare fitting targets may show both families.
            self.assertEqual(all(families[name]), name == "table-supp-fit-resolution.tex", name)
            self.assertEqual(tokens - printed(native) - printed(matched), set(), name)
        self.assertEqual(families["table-sixmodel.tex"], (False, True))
        self.assertEqual(families["table-periods.tex"], (False, True))
        self.assertEqual(families["table-calltype.tex"], (False, True))
        self.assertEqual(families["table-supp-calltype-periods.tex"], (False, True))
        self.assertEqual(families["table-supp-models.tex"], (True, False))

    def test_model_rank_table_is_one_target_matched_ranking_of_seven(self):
        text = self.files["table-sixmodel.tex"]
        for _, c, _ in assets.CHAINS:
            chain = self.artefacts["TR"]["chains"][c]
            ranking = chain["rolling"]["pooled"]["six_model"]["target_refit_interval"]
            for model in assets.MODELS:
                self.assertIn(f'${ranking["models"][model]["mean_log_score"]:.4f}$', text)
            seven = chain["call_type"]["seven_model_order_primary_pooled"]["interval"]
            ranks = assets.seven_model_ranks(ranking, seven)
            self.assertEqual(sorted(ranks, key=lambda m: (ranks[m], seven["order"].index(m))), seven["order"])
            self.assertEqual(len(ranks), 7)
        for row in ("B0 lognormal & $-8.3774$ & 3 & $-8.7855$ & 2", "B0-type: lognormal by call type & $-8.2169$ & 1 & $-8.7094$ & 1",
                    "Q4 shared Gamma frailty & $-8.2891$ & 2 & $-8.8557$ & 3", "Q1 homogeneous signers & $-12.6306$ & 7 & $-10.6941$ & 4",
                    "Q5 sequential stages & $-9.8857$ & 5 & $-10.6941$ & 4", "Q3 calendar effects & $-9.6789$ & 4 & $-11.2722$ & 6",
                    "Q2 signer-specific rates & $-9.8966$ & 6 & $-11.6587$ & 7"):
            self.assertIn(row, text)
        self.assertEqual(text.count("Rank"), 2)
        expected = {"EthBZeroTypeScore": "$-8.2169$", "EthBZeroScore": "$-8.3774$", "EthQFourScore": "$-8.2891$",
                    "TronBZeroTypeScore": "$-8.7094$", "TronBZeroScore": "$-8.7855$", "TronQFourScore": "$-8.8557$",
                    "EthBZeroTypeRank": "1", "TronBZeroTypeRank": "1", "EthSevenModelOrder": "B0-type, Q4, B0, Q3, Q5, Q2, Q1",
                    "TronSevenModelOrder": "B0-type, B0, Q4, Q1 = Q5, Q3, Q2", "EthSixModelOrder": "Q4, B0, Q3, Q5, Q2, Q1"}
        self.assertEqual({name: self.macros[name].value for name in expected}, expected)
        behind = deepcopy(self.artefacts["TR"]["chains"]["eth"])
        typed = behind["call_type"]["seven_model_order_primary_pooled"]["interval"]
        typed["mean_log_score"]["b0_type"] = -9.0
        self.assertEqual(assets.seven_model_order(behind), "Q4, B0, B0-type, Q3, Q5, Q2, Q1")
        with self.assertRaises(AssertionError):
            assets.seven_model_ranks(behind["rolling"]["pooled"]["six_model"]["target_refit_interval"], typed)

    def test_period_table_reports_seven_day_block_intervals_and_rollback(self):
        text = self.files["table-periods.tex"]
        for row in ("2025-08-15 & 294 & 13 & $-0.0657$ & $-0.1234$ to $-0.0060$",
                    "2025-11-13 & 200 & 13 & $-0.0498$ & $-0.1016$ to $+0.0176$",
                    "2026-05-12 & 250 & 14 & $-0.0768$ & $-0.1510$ to $+0.0074$",
                    "Pooled, 4 periods & 1,059 & 52 & $-0.0883$ & $-0.1311$ to $-0.0475$",
                    r"Roll-back, all 25$^{\dagger}$ & 4,480 & 284 & $+0.0775$ & $+0.0178$ to $+0.1372$ & $+0.0150$ to $+0.1401$ "
                    r"& $-0.0018$ to $+0.1695$\\",
                    r"Roll-back, earliest 20$^{\dagger}$ & 2,899 & 219 & $+0.1165$ & $+0.0281$ to $+0.2148$ & $+0.0225$ to $+0.2105$ "
                    r"& $-0.0005$ to $+0.2502$\\",
                    r"Roll-back, all 14$^{\dagger}$ & 5,271 & 165 & $+0.2259$ & $+0.0862$ to $+0.4064$",
                    "2026-02-10 & 1,721 & 14 & $+0.2380$ & $+0.0371$ to $+0.3812$",
                    "Pooled, 4 periods & 4,982 & 52 & $+0.0702$ & $-0.0160$ to $+0.1684$ & $-0.0342$ to $+0.1747$ & ---",
                    r"Roll-back, earliest 12$^{\dagger}$ & 2,620 & 140 & $+0.2032$ & $+0.0930$ to $+0.3163$"):
            self.assertIn(row, text)
        # Only roll-back rows carry the mark and the second range, and the note says what the mark means.
        self.assertEqual((text.count(r"$^{\dagger}$ &"), text.count("& ---")), (4, 10))
        note = " ".join(re.findall(r"\\multicolumn\{7\}\{@\{\}l@\{\}\}\{(.*)\}\\\\", text))
        self.assertIn(r"resampling sensitivity ranges without demonstrated 95\% coverage, not 95\% intervals", note)
        self.assertIn("of 7 blocks on Ethereum and 6 blocks on Tron", note)
        # Coverage of the block intervals is not demonstrated for any row, so the heads call them nominal.
        for name in ("table-periods.tex", "table-supp-calltype-periods.tex", "table-supp-fit-resolution.tex"):
            self.assertEqual(len(re.findall(r"(?<!Nominal )95\\% interval\b(?!s)", self.files[name])), 0, name)
            self.assertEqual(self.files[name].count(r"Nominal 95\% interval"), 1, name)
        mislabelled = deepcopy(self.artefacts["TR"])
        mislabelled["rollback_interval_label"] = "95% interval"
        with self.assertRaises(AssertionError):
            assets.periods_table(mislabelled)
        shifted = deepcopy(self.artefacts["TR"])
        shifted["chains"]["eth"]["rollback"]["moving_block_ranges"]["pooled_all"]["b0_minus_q4"]["mean_difference"] += 0.01
        with self.assertRaises(AssertionError):
            assets.periods_table(shifted)
        # The 28-day per-period intervals are flagged unsupported and must not be printed.
        self.assertNotIn("-0.1546", text)
        self.assertNotIn("-0.1838", text)
        for row in ("$-0.1234$ to $-0.0060$ & $-0.1333$ to $+0.0019$", "$-0.1311$ to $-0.0475$ & $-0.1356$ to $-0.0410$",
                    "$+0.0862$ to $+0.4064$ & $+0.0609$ to $+0.3910$"):
            self.assertIn(row, text)
        scored = sum(len(assets.period_rows(self.artefacts["TR"], c)) for _, c, _ in assets.CHAINS)
        self.assertEqual(len(re.findall(r"\$ to \$[-+]\d\.\d{4}\$ & \$[-+]\d\.\d{4}\$ to \$[-+]\d\.\d{4}\$ & (?:---|\$.*\$)\\\\$", text, re.M)),
                         scored)

    def test_unsupported_interval_is_refused(self):
        robustness = deepcopy(self.artefacts["TR"])
        robustness["chains"]["eth"]["rolling"]["folds"][0]["interval_target_refit"]["7"]["percentile_interval_supported"] = False
        with self.assertRaises(AssertionError):
            assets.periods_table(robustness)
        with self.assertRaises(AssertionError):
            assets.rolling_plot(robustness)

    def test_rolling_figure_plots_the_table_rows(self):
        figure = self.files["figures/rolling-scores.tex"]
        for _, c, _ in assets.CHAINS:
            rows = assets.period_rows(self.artefacts["TR"], c)
            self.assertEqual([r.kind for r in rows], ["period"] * 4 + ["pooled", "rollback_all", "rollback_early"])
            # The figure shows the early roll-back pool only; the table carries both.
            for position, r in enumerate([r for r in rows if r.kind != "rollback_all"], 1):
                (low, high), value = r.bounds, r.difference
                self.assertIn(f"({value:.9f},{position}) += ({high - value:.9f},0) -= ({value - low:.9f},0)", figure)
            everything = [r for r in rows if r.kind == "rollback_all"][0]
            self.assertNotIn(f"({everything.difference:.9f},", figure)
        self.assertEqual(figure.count("mark=square"), 2)
        self.assertEqual(figure.count("mark=diamond*"), 2)
        self.assertEqual(figure.count("Roll-back"), 2)

    def test_deadline_table_reports_four_columns_by_call_type_at_submission(self):
        text = self.files["table-calibration.tex"]
        self.assertIn("Kaplan--Meier & B0 & B0-type & Q4 & Kaplan--Meier & B0 & B0-type & Q4", text)
        self.assertNotIn("KM", text)
        for row in ("Ethereum & All & 1,059 & 36.9 & 29.8 & 29.6 & 26.3 & 88.5 & 79.0 & 81.4 & 82.0",
                    " & Freeze & 678 & 45.2 & 29.3 & 38.0 & 25.8 & 91.0 & 79.0 & 84.7 & 82.0",
                    " & Destruction & 216 & 25.1 & 29.9 & 13.8 & 26.4 & 94.9 & 79.0 & 88.2 & 82.0",
                    " & Other call & 62 & 9.7 & 26.1 & 1.2 & 23.6 & 25.8 & 79.1 & 18.9 & 81.5",
                    "Tron & All & 4,982 & 54.4 & 36.2 & 35.1 & 36.6 & 96.8 & 84.5 & 86.6 & 86.2",
                    " & Freeze & 3,653 & 65.5 & 35.5 & 36.8 & 36.9 & 96.9 & 84.3 & 84.6 & 86.4",
                    " & Removal & 725 & 17.9 & 41.0 & 35.3 & 40.0 & 98.1 & 85.5 & 93.1 & 86.0",
                    " & Other call & 27 & 0.0 & 34.2 & 0.2 & 29.5 & 0.0 & 84.1 & 6.5 & 85.1"):
            self.assertIn(row, text)
        # The rows are typed at submission; the execution-defined subset survives only as macros.
        self.assertNotIn("Executed freezes", text)
        expected = {"EthHeldoutSubmittedFreezes": "678", "EthHeldoutFreezes": "656", "EthHeldoutSubmittedFreezesCensored": "22",
                    "TronHeldoutSubmittedFreezes": "3,653", "TronHeldoutFreezes": "3,587", "TronHeldoutSubmittedFreezesCensored": "66",
                    "EthFreezeObservedOneHour": "46.6", "EthFreezeProposalsObservedOneHour": "45.2",
                    "EthFreezeProposalsBZeroTypeOneHour": "38.0", "EthFreezeProposalsQFourOneDay": "82.0",
                    "EthBZeroTypeOneHour": "29.6", "TronBZeroTypeOneDay": "86.6", "TronFreezeProposalsBZeroOneHour": "35.5"}
        self.assertEqual({name: self.macros[name].value for name in expected}, expected)
        for _, c, _ in assets.CHAINS:
            population = self.artefacts["TR"]["chains"][c]["population"]["primary_pooled"]
            by_type = self.artefacts["TR"]["chains"][c]["freeze_only"]["pooled"]
            self.assertEqual((by_type["freeze"]["n"], by_type["other"]["n"]), (population["freeze_n"], population["other_n"]))
            submitted = self.artefacts["TR"]["chains"][c]["call_type"]["by_group"]["freeze"]["primary_pooled"]
            self.assertEqual(submitted["completed_n"], population["freeze_n"])

    def test_call_type_tables_report_three_paired_differences(self):
        text, robustness = self.files["table-calltype.tex"], self.artefacts["TR"]
        for rows in (("Ethereum & All & 1,059 & $-0.0883$ & $-0.1606$ & $+0.0723$",
                      " &  &  & $-0.1311$ to $-0.0475$ & $-0.3207$ to $+0.0043$ & $-0.0834$ to $+0.2092$"),
                     (" & Freeze & 678 & $-0.0662$ & $-0.1633$ & $+0.0970$",
                      " &  &  & $-0.1288$ to $+0.0095$ & $-0.3589$ to $-0.0052$ & $-0.0492$ to $+0.2526$"),
                     ("Tron & All & 4,982 & $+0.0702$ & $-0.0761$ & $+0.1463$",
                      " &  &  & $-0.0160$ to $+0.1684$ & $-0.1355$ to $-0.0152$ & $+0.0371$ to $+0.2433$"),
                     (" & Freeze & 3,653 & $+0.1153$ & $-0.0348$ & $+0.1501$",
                      " &  &  & $-0.0010$ to $+0.2271$ & $-0.0470$ to $-0.0218$ & $+0.0239$ to $+0.2687$"),
                     (" & Other call & 27 & $-0.5278$ & $-3.2207$ & $+2.6929$", " &  &  & --- & --- & ---")):
            self.assertIn("\\\\\n".join(rows), text)
        # Only the Tron group with too few blocks goes without an interval.
        unsupported = sum(not chain["call_type"]["by_group"][group]["primary_pooled"]["interval"][key]["7"]["percentile_interval_supported"]
                          for chain in robustness["chains"].values() for group, _, _ in assets.CALL_GROUPS for key, _ in assets.COMPARISONS)
        self.assertEqual((text.count("---"), unsupported), (3, 3))
        periods = self.files["table-supp-calltype-periods.tex"]
        first = periods.split(r"\addlinespace")[0]
        for line in self.files["table-periods.tex"].splitlines():
            if line.startswith(("2025-08-15", "Pooled, 4 periods & 1,059", "Roll-back, earliest 20", "Roll-back, all 25")):
                self.assertIn(line, first)
        for row in ("2025-11-13 & 200 & 13 & $+0.1430$ & $-0.0806$ to $+0.5159$ & $-0.2669$ to $+0.5529$",
                    r"Roll-back, all 25$^{\dagger}$ & 4,480 & 284 & $+0.1232$ & $+0.0607$ to $+0.1891$ & $+0.0583$ to $+0.1881$ "
                    r"& $+0.0507$ to $+0.2051$\\",
                    "Pooled, 4 periods & 4,982 & 52 & $-0.0761$ & $-0.1355$ to $-0.0152$ & $-0.1446$ to $-0.0075$",
                    r"Roll-back, earliest 12$^{\dagger}$ & 2,620 & 140 & $+0.2075$ & $+0.0483$ to $+0.3389$ & $+0.0449$ to $+0.3700$ "
                    r"& $+0.0483$ to $+0.3748$\\"):
            self.assertIn(row, periods)
        self.assertEqual(periods.count(r"\textit{"), 6)
        # The table fills a page of the Supplementary Note: one note line, tighter rows, and the caption carries the rest.
        self.assertEqual(re.findall(r"\\multicolumn\{7\}\{@\{\}l@\{\}\}\{(.*)\}\\\\", periods),
                         [r"$^{\dagger}$ Roll-back: sensitivity ranges (see caption). Blocks per run, last column: "
                          "7 on Ethereum and 6 on Tron."])
        self.assertIn(r"\renewcommand{\arraystretch}{0.94}", periods)
        self.assertEqual((periods.count(r"\addlinespace[2pt]"), periods.count("\\addlinespace\n")), (5, 0))
        expected = {"EthRollingBZeroMinusTypeDifference": "$-0.1606$", "EthRollingBZeroMinusTypeInterval": "$-0.3207$ to $+0.0043$",
                    "EthRollingBZeroMinusTypeIntervalLongBlocks": "$-0.3431$ to $+0.0261$",
                    "EthRollingBZeroMinusTypeIntervalT": "$-0.3453$ to $+0.0242$", "EthRollingTypeMinusQFourDifference": "$+0.0723$",
                    "TronRollingBZeroMinusTypeInterval": "$-0.1355$ to $-0.0152$", "TronRollingTypeMinusQFourDifference": "$+0.1463$",
                    "TronRollingTypeMinusQFourIntervalLongBlocks": "$-0.0124$ to $+0.2872$",
                    "EthRollbackAllTypeMinusQFourInterval": "$+0.0607$ to $+0.1891$", "EthRollbackTypeMinusQFourDifference": "$+0.1599$",
                    "EthRollbackBZeroMinusTypeIntervalT": "$-0.1190$ to $+0.0323$", "TronRollbackAllBZeroMinusTypeDifference": "$+0.0028$",
                    "EthFreezeProposalsDifference": "$-0.0662$", "EthFreezeProposalsInterval": "$-0.1288$ to $+0.0095$",
                    "EthFreezeProposalsIntervalLongBlocks": "$-0.1374$ to $+0.0255$", "EthFreezeProposalsIntervalT": "$-0.1440$ to $+0.0116$",
                    "TronFreezeProposalsDifference": "$+0.1153$", "TronFreezeProposalsInterval": "$-0.0010$ to $+0.2271$",
                    "TronFreezeProposalsBZeroMinusTypeInterval": "$-0.0470$ to $-0.0218$", "EthPeriodsTypeAboveBZero": "3",
                    "EthPeriodsTypeAboveQFour": "3", "TronPeriodsTypeAboveBZero": "3", "TronPeriodsTypeAboveQFour": "3",
                    "EthSubmittedFreezes": "3,204", "EthSubmittedDestructions": "1,426", "EthSubmittedRemovals": "353",
                    "EthSubmittedOther": "710", "TronSubmittedFreezes": "8,363", "EthUnexecuted": "355", "EthUnexecutedFreezes": "95",
                    "EthUnexecutedDestructions": "150", "EthUnexecutedRemovals": "6", "EthUnexecutedOther": "104",
                    "TronUnexecuted": "125", "TronUnexecutedFreezes": "90", "EthCallTypeCompared": "5,338",
                    "EthCallTypeAgreeing": "5,338", "EthCallTypeDisagreeing": "0", "TronCallTargetCompared": "8,273",
                    "TronCallTargetAgreeing": "8,273", "TronCallTargetDisagreeing": "0", "EthProposalsWithoutCall": "0",
                    "CallTypeMinTrainingProposals": "30", "CallGroups": "4"}
        self.assertEqual({name: self.macros[name].value for name in expected}, expected)
        self.assertEqual(self.macros["EthSubmittedFreezes"].value, f'{robustness["chains"]["eth"]["call_type"]["validation"]["proposals_by_group"]["freeze"]:,}')
        assets.checked_call_types(robustness)
        stale = deepcopy(robustness)
        stale["input_sha256"]["data/eth_submission_calls.csv"] = "0" * 64
        with self.assertRaisesRegex(AssertionError, "eth_submission_calls"):
            assets.checked_call_types(stale)
        miscounted = deepcopy(robustness)
        miscounted["chains"]["tron"]["call_type"]["validation"]["type_agreements"] -= 1
        with self.assertRaises(AssertionError):
            assets.checked_call_types(miscounted)

    def test_fit_and_resolution_table_sets_both_families_side_by_side(self):
        text = self.files["table-supp-fit-resolution.tex"]
        for row in (r"Own objective$^{\ast}$ & --- & --- & No & 809 & $+0.6662$ & $+0.0655$ to $+1.4830$ & B0, Q5, Q3, Q1, Q2",
                    "Density & --- & --- & Yes & 1,059 & $-0.1603$ & $-0.2723$ to $-0.0712$ & Q4, B0, Q3, Q2, Q5, Q1",
                    "Interval & 12 & 1 & No & 1,059 & $-0.2816$ & $-0.5522$ to $-0.0820$ & Q4, B0, Q3, Q5, Q2, Q1",
                    "Interval & 12 & 12 & Yes & 1,059 & $-0.0883$ & $-0.1311$ to $-0.0475$ & Q4, B0, Q3, Q5, Q2, Q1",
                    "Interval & 12 & 60 & No & 1,059 & $-0.0288$ & $-0.0739$ to $+0.0208$",
                    "Own objective & --- & --- & No & 4,982 & $+0.2178$ & $+0.0376$ to $+0.5362$ & B0, Q4, Q1 = Q5, Q3, Q2",
                    "Interval & 3 & 3 & Yes & 4,982 & $+0.0702$ & $-0.0160$ to $+0.1684$",
                    "Interval & 3 & 60 & No & 4,982 & $+0.0691$ & $-0.0173$ to $+0.1664$"):
            self.assertIn(row, text)
        rows = sum(len(chain["rolling"]["pooled"]["fit_and_resolution"]) for chain in self.artefacts["TR"]["chains"].values())
        self.assertEqual((len(re.findall(r" & (?:Yes|No) & ", text)), text.count(" & Yes & "), text.count(r"$^{\ast}$")), (rows, 4, 1))
        # A row scored at another bin than it was fitted at may not be called a fit to that score.
        relabelled = deepcopy(self.artefacts["TR"])
        relabelled["chains"]["eth"]["rolling"]["pooled"]["fit_and_resolution"][2]["refit"] = True
        with self.assertRaises(AssertionError):
            assets.fit_resolution_table(relabelled)

    def test_tron_write_sites_and_earlier_read_follow_the_ledger(self):
        pins, text = self.artefacts["AP"], self.files["table-supp-tron-write-sites.tex"]
        for row in (r"\texttt{MultiSigWallet} & \texttt{isOwner}, \texttt{owners}, \texttt{required} & 3 & Constructor & ---",
                    r"\texttt{removeOwner} & \texttt{isOwner}, \texttt{owners} & 3 & \texttt{onlyWallet} & \texttt{OwnerRemoval}",
                    r"\texttt{replaceOwner} & \texttt{owners}, \texttt{isOwner} & 3 & \texttt{onlyWallet} & "
                    r"\texttt{OwnerAddition}, \texttt{OwnerRemoval}",
                    r"\texttt{addTransaction} & \texttt{transactionCount} & 1 & Internal & \texttt{Submission}",
                    r"\texttt{submitTransaction}; it is not part of the configuration.",
                    r"\texttt{transferOwnership} & \texttt{owner} & 1 & \texttt{onlyOwner} & \texttt{OwnershipTransferred}",
                    r"\texttt{deprecate} & \texttt{deprecated}, \texttt{upgradedAddress} & 2 & \texttt{onlyOwner} & \texttt{Deprecate}"):
            self.assertIn(row, text)
        self.assertEqual((text.count("& Constructor & ---"), text.count(r"\texttt{onlyWallet}"), text.count(r"\texttt{onlyOwner}")), (3, 4, 4))
        expected = {"TronEarlierReadCounter": "10,776", "TronEarlierReadLowerSubmission": "10,775", "TronEarlierReadLowerBlock": "86,100,208",
                    "TronEarlierReadLowerTime": "9 September 2026, 16:50:00 UTC", "TronEarlierReadUpperBlock": "86,103,913",
                    "TronEarlierReadUpperTime": "9 September 2026, 19:55:21 UTC", "TronEarlierReadFirstBlock": "86,100,208",
                    "TronEarlierReadLastBlock": "86,103,912", "TronEarlierReadBlocks": "3,705", "TronEarlierReadDate": "9 September 2026",
                    "TronEarlierReadBlocksAfterMin": "22,779", "TronEarlierReadBlocksAfterMax": "26,483",
                    "TronEarlierReadHoursAfterMin": "19.0", "TronEarlierReadHoursAfterMax": "22.1", "TronEarlierReadGovernanceEvents": "0",
                    "TronEarlierReadChecks": "12", "TronWalletGovernanceEvents": "OwnerAddition, OwnerRemoval and RequirementChange",
                    "TronTokenGovernanceEvents": "OwnershipTransferred and Deprecate", "TronCompilerRelease": r"0.4.25\_Odyssey\_v3.2.3",
                    "TronCompilerVersion": "0.4.25+commit.d2936a3b.mod.Linux.g++",
                    "TronAbsentOpcodes": "CALLCODE, DELEGATECALL, CREATE, CREATE2 and SELFDESTRUCT", "TronWritesWithoutEvent": "5",
                    "TronWalletRuntimeBytes": "9,165", "TronWalletCompiledBytes": "9,165", "TronTokenRuntimeBytes": "14,945",
                    "TronTokenCompiledBytes": "14,689", "TronTokenBytesAfterCompiled": "256", "TronWalletWriteStatements": "12",
                    "TronWalletWriteFunctions": "5", "TronWalletConstructorWrites": "3", "TronWalletGatedWrites": "9",
                    "TronTokenWriteStatements": "7", "TronTokenWriteFunctions": "6", "TronTokenConstructorWrites": "2",
                    "TronTokenGatedWrites": "5"}
        self.assertEqual({name: self.macros[name].value for name in expected}, expected)
        assets.checked_tron_source(pins)
        # The table and the macros stand on the two claims holding; a write outside a constructor needs its gate and event.
        for path in (("earlier_state_read", "holds"), ("source_closure", "holds"), ("source_closure", "token", "holds")):
            broken = deepcopy(pins)
            node = broken["tron"]
            for key in path[:-1]:
                node = node[key]
            node[path[-1]] = False
            with self.assertRaises(AssertionError):
                assets.checked_tron_source(broken)
        silent = deepcopy(pins)
        silent["tron"]["source_closure"]["wallet"]["writes"][3]["always_emits"] = []
        with self.assertRaises((AssertionError, ValueError)):
            assets.write_sites_table(silent)
        ungated = deepcopy(pins)
        for write in ungated["tron"]["source_closure"]["token"]["writes"]:
            if write["function"] == "deprecate":
                write["gated"] = False
        with self.assertRaises(AssertionError):
            assets.write_sites_table(ungated)
        moved = deepcopy(pins)
        moved["tron"]["earlier_state_read"]["read_interval"]["last_block"] += 1
        with self.assertRaises(AssertionError):
            assets.checked_tron_source(moved)

    def test_refit_tables_set_refits_beside_the_rescored_fits(self):
        robustness = self.artefacts["TR"]
        ethereum, tron = self.files["table-supp-refit-eth.tex"], self.files["table-supp-refit-tron.tex"]
        for row in (r"\textit{Primary periods, pooled} (4 periods, $n$ = 1,059)",
                    "12 & 12 & Nominal & Difference & $-0.0883$ & $-0.1606$ & $+0.0723$",
                    "12 & 60 & Rescored & Difference & $-0.0288$ & $-0.1417$ & $+0.1129$",
                    " &  &  & 7-day blocks & $-0.0739$ to $+0.0208$ & $-0.2633$ to $-0.0200$ & $-0.0345$ to $+0.2731$",
                    " &  &  & 28-day blocks & $-0.0839$ to $+0.0264$ & $-0.2721$ to $-0.0019$ & $-0.0673$ to $+0.2925$",
                    "60 & 60 & Refit & Difference & $-0.0312$ & $-0.1417$ & $+0.1105$",
                    " &  &  & 7-day blocks & $-0.0625$ to $-0.0019$ & $-0.2655$ to $-0.0175$ & $-0.0289$ to $+0.2547$",
                    " &  &  & 28-day blocks & $-0.0636$ to $-0.0039$ & $-0.2775$ to $+0.0010$ & $-0.0557$ to $+0.2669$",
                    "1 & 1 & Refit & Difference & $-0.2103$ & $-0.1878$ & $-0.0225$",
                    r"\textit{Roll-back, all periods}$^{\dagger}$ (25 periods, $n$ = 4,480)",
                    r"\textit{Roll-back, periods before the initial training year}$^{\dagger}$ (20 periods, $n$ = 2,899)"):
            self.assertIn(row, ethereum)
        for row in ("3 & 3 & Nominal & Difference & $+0.0702$ & $-0.0761$ & $+0.1463$",
                    "1 & 1 & Refit & Difference & $+0.1263$ & $+0.0028$ & $+0.1235$",
                    "3 & 1 & Rescored & Difference & $+0.2259$ & $+0.0029$ & $+0.2230$",
                    r"\textit{Roll-back, all periods}$^{\dagger}$ (14 periods, $n$ = 5,271)"):
            self.assertIn(row, tron)
        for text in (ethereum, tron):
            self.assertEqual((text.count("& Nominal &"), text.count("& Rescored &"), text.count("& Refit &"), text.count("-day blocks &")),
                             (3, 6, 6, 30))
            self.assertIn(r"resampling sensitivity ranges without demonstrated 95\% coverage", text)
        expected = {"EthRefitCells": "18", "EthRefitSameSign": "18", "EthRefitSameZeroStatus": "16", "EthRefitZeroStatusDiffers": "2",
                    "TronRefitCells": "18", "TronRefitSameSign": "18", "TronRefitSameZeroStatus": "18", "TronRefitZeroStatusDiffers": "0",
                    "EthRescoredCoarseBZeroMinusQFourDifference": "$-0.0288$",
                    "EthRescoredCoarseBZeroMinusQFourInterval": "$-0.0739$ to $+0.0208$",
                    "EthRescoredCoarseBZeroMinusQFourIntervalLongBlocks": "$-0.0839$ to $+0.0264$",
                    "EthRefitCoarseBZeroMinusQFourDifference": "$-0.0312$", "EthRefitCoarseBZeroMinusQFourInterval": "$-0.0625$ to $-0.0019$",
                    "EthRefitCoarseBZeroMinusQFourIntervalLongBlocks": "$-0.0636$ to $-0.0039$",
                    "EthRescoredCoarseBZeroMinusTypeIntervalLongBlocks": "$-0.2721$ to $-0.0019$",
                    "EthRefitCoarseBZeroMinusTypeIntervalLongBlocks": "$-0.2775$ to $+0.0010$",
                    "EthRescoredFineTypeMinusQFourDifference": "$-0.0887$", "EthRefitFineTypeMinusQFourDifference": "$-0.0225$",
                    "EthRefitFineTypeMinusQFourInterval": "$-0.2284$ to $+0.1181$",
                    "TronRollbackAllRescoredFineBZeroMinusQFourDifference": "$+0.2259$",
                    "TronRollbackAllRefitFineBZeroMinusQFourDifference": "$+0.1263$",
                    "EthRefitFineQFourBoundaryFits": "2", "EthRefitFineQFourBoundaryFitsNominal": "4", "EthRefitCoarseQFourBoundaryFits": "4",
                    "EthRollbackAllRefitCoarseStartsNotConverged": "2", "EthRollbackAllRefitCoarseStartsRun": "100",
                    "EthRollbackRefitCoarseStartsNotConverged": "2", "EthRefitCoarseStartsNotConverged": "0",
                    "TronRollbackAllRefitCoarseStartsNotConverged": "0", "EthRollbackAllRefitFineFitFailures": "0",
                    "EthRollbackAllMovingBlockRange": "$-0.0018$ to $+0.1695$", "EthRollbackMovingBlockRange": "$-0.0005$ to $+0.2502$",
                    "TronRollbackAllMovingBlockRange": "$+0.0610$ to $+0.4118$", "TronRollbackMovingBlockRange": "$+0.0600$ to $+0.3802$",
                    "EthRollbackAllTypeMinusQFourMovingBlockRange": "$+0.0507$ to $+0.2051$",
                    "EthRollbackRunLength": "7", "TronRollbackRunLength": "6", "EthCoarseBinDifference": "$-0.0288$"}
        self.assertEqual({name: self.macros[name].value for name in expected}, expected)
        # The two cells whose zero status differs are the ones the macros above print.
        differing = [(key, width, comparison) for key, refits in robustness["chains"]["eth"]["resolution_sensitivity"]["sets"].items()
                     for width, cells in refits["agreement"].items() for comparison, cell in cells.items() if not cell["same_zero_status"]]
        self.assertEqual(differing, [("primary_pooled", "60", "b0_minus_b0_type"), ("primary_pooled", "60", "b0_minus_q4")])
        # A period dropped from a refit row, or rows out of order, would make the set title or the Kind column wrong.
        dropped = deepcopy(robustness)
        dropped["chains"]["tron"]["resolution_sensitivity"]["sets"]["rollback_all"]["rows"][2]["periods_without_a_converged_refit"] = 1
        with self.assertRaises(AssertionError):
            assets.checked_refits(dropped)
        reordered = deepcopy(robustness)
        rows = reordered["chains"]["eth"]["resolution_sensitivity"]["sets"]["primary_pooled"]["rows"]
        rows[1], rows[2] = rows[2], rows[1]
        with self.assertRaises(AssertionError):
            assets.checked_refits(reordered)

    def test_decomposition_table_adds_up_to_the_observed_gap(self):
        text = self.files["table-supp-decomposition.tex"]
        by_year, _, rest = text.partition("By freeze year, addresses with an exact balance")
        by_year_exact, _, by_balance = rest.partition("By frozen balance")
        for row in (r"$\leq$2021 & 556 & 22.7 & 58.6 & 8 & 0.2 & 75.0 & $+15.08$ & $-1.88$",
                    "2025 & 446 & 18.2 & 28.7 & 2,626 & 59.7 & 12.4 & $-8.51$ & $+6.34$",
                    "All groups & 2,444 & 100.0 & 39.3 & 4,401 & 100.0 & 15.8 & $+11.20$ & $+12.33$"):
            self.assertIn(row, by_year_exact)
        self.assertEqual((text.count("All groups"), text.count(r"\textit{")), (3, 3))
        # The third panel and the size panel split the same gap; the macros carry the same terms.
        self.assertEqual((self.macros["ExactCohortDestructionComposition"].value, self.macros["ExactCohortDestructionWithin"].value,
                          self.macros["ExactCohortDestructionGap"].value, self.macros["SizeDestructionGap"].value),
                         ("11.2", "12.3", "23.5", "23.5"))
        for row in (r"$\leq$2021 & 556 & 22.7 & 58.6 & 35 & 0.8 & 68.6 & $+13.97$ & $-1.17$",
                    "2025 & 446 & 18.2 & 28.7 & 2,641 & 58.9 & 12.4 & $-8.37$ & $+6.28$",
                    "All groups & 2,444 & 100.0 & 39.3 & 4,481 & 100.0 & 16.1 & $+10.19$ & $+13.02$"):
            self.assertIn(row, by_year)
        for row in ("Zero & 331 & 13.5 & 0.0 & 1,348 & 30.6 & 0.4 & $-0.04$ & $-0.10$",
                    "$10^3$--$10^5$ & 899 & 36.8 & 54.5 & 1,080 & 24.5 & 22.2 & $+4.70$ & $+9.90$",
                    "All groups & 2,444 & 100.0 & 39.3 & 4,401 & 100.0 & 15.8 & $+5.28$ & $+18.25$"):
            self.assertIn(row, by_balance)
        terms = self.artefacts["BC"]["decomposition"]["observed_one_year_by_cohort"]["outcomes"]["destruction"]
        self.assertEqual(self.macros["ObservedDestructionGap"].value, f'{100 * (terms["composition"] + terms["within_stratum"]):.1f}')
        broken = deepcopy(self.artefacts["BC"])
        broken["decomposition"]["observed_one_year_by_cohort"]["outcomes"]["destruction"]["by_stratum"][0]["composition_contribution"] += 0.01
        with self.assertRaises(AssertionError):
            assets.decomposition_table(broken)
        broken = deepcopy(self.artefacts["BC"])
        broken["decomposition"]["by_size"]["decompositions"]["by_cohort"]["outcomes"]["destruction"]["by_stratum"][2]["tron_share"] += 0.01
        with self.assertRaises(AssertionError):
            assets.decomposition_table(broken)

    def test_funds_at_stake_table_follows_the_balance_artefact(self):
        text, balances = self.files["table-atstake.tex"], self.artefacts["BF"]
        for row in ("Paired freezes & 3,109 & 8,273", "With an exact balance & 3,109 & 8,118",
                    r"\quad Movers among them & 122 & 480", "Funds at stake (million USDT) & 2,107.87 & 3,970.69",
                    r"\quad Left in the window & 89.07 & 154.77",
                    r"Gross outflow share (\%) & 4.2 (1.9 to 7.5) & 3.9 (2.4 to 6.2)\\" + "\n" + r"\quad by first-freeze block & 1.9 to 7.5 & 2.4 to 6.2",
                    r"Gross outflow share, movers (\%) & 77.2 (59.8 to 88.0) & 56.8 (42.8 to 69.8)\\" + "\n"
                    + r"\quad by first-freeze block & 59.3 to 87.9 & 43.3 to 70.4",
                    "Movers that moved everything & 29 & 99", "Quantity & Ethereum & Tron, exact balance",
                    r"Zero balance &  & \\" + "\n" + r"\quad before the submission block & 373 & 1,720",
                    r"\quad at the freeze & 398 & 1,808", r"\quad at both & 370 & 1,710"):
            self.assertIn(row, text)
        # Ethereum is complete, so its totals are the exact-outflow table's; Tron is a stated subset.
        self.assertEqual(self.macros["EthAtStakeOutflowMillions"].value, self.macros["EthOutflowGrossMillions"].value)
        self.assertEqual(self.macros["EthAtStakeMovers"].value, self.macros["EthOutflowMovers"].value)
        self.assertLess(balances["results"]["tron"]["freezes"], balances["coverage"]["tron"]["paired_freezes"])
        for c in ("eth", "tron"):
            result = balances["results"][c]
            self.assertAlmostEqual(result["outflow_raw"] / result["funds_at_stake_raw"], result["share_left_overall"], places=6)
        expected = {"EthShareLeft": "4.2", "TronShareLeft": "3.9", "EthShareLeftAmongMovers": "77.2",
                    "TronShareLeftAmongMoversBlockInterval": "43.3 to 70.4", "EthVariantShareLeft": "4.3",
                    "EthVariantShareLeftAmongMovers": "85.3", "TronVariantShareLeftAmongMoversInterval": "47.6 to 78.0",
                    "EthVariantMoversExceeding": "9", "TronVariantMoversExceeding": "94", "EthMedianShareLeftAmongMovers": "54.4",
                    "TronMedianShareLeftAmongMovers": "84.4", "EthMoversMovedHalf": "63", "TronMoversMovedUnderOnePercent": "34",
                    "EthAtStakeBlocks": "2,650", "TronAtStakeBlocks": "6,539", "EthAtStakeFrozenMillions": "2,018.80",
                    "TronAtStakeOfMoversMillions": "272.66", "EthLargestTenOutflowShare": "75.8", "TronLargestTenAtStakeShare": "20.9",
                    "EthInflowFreezes": "97", "TronInflowMillions": "47.13", "AtStakeBootstrapReplicates": "2,000",
                    "TronExactBalanceShare": "98.1", "TronExactBalanceMoverShare": "95.2", "TronExactBalanceOutflowShare": "91.4",
                    "TronExcludedMovers": "24", "TronBalanceBounded": "57", "TronBalanceUnknown": "98",
                    "TronAtStakeAtLeastMillions": "4,026.49", "TronShareLeftAtMost": "4.2", "EthBalanceReads": "11,358",
                    "EthBalanceBlocks": "5,141", "EthBalanceReadEndpoints": "2", "EthBalanceReadDisagreements": "0",
                    "EthBalanceReadsUnconfirmed": "0", "EthLedgerIdentityFreezes": "3,109", "EthLedgerIdentityHolding": "3,109",
                    "TronLedgerIdentityFailing": "0", "EthDestroyedCompared": "1,163", "EthDestroyedEqual": "927",
                    "EthDestroyedEqualShare": "79.7", "EthDestroyedLarger": "236", "EthDestroyedSmaller": "0",
                    "TronDestroyedCompared": "1,096", "TronDestroyedEqual": "665", "TronDestroyedLarger": "431",
                    "TronOutflowProviderFreezes": "8,273", "TronOutflowProviderAgreeing": "8,273", "TronOutflowProviderDiffering": "0",
                    "TronOutflowProviderTransfers": "7,662", "TronOutflowProviderTransfersMatched": "7,662",
                    "TronOutflowProviderOnlyOurs": "0", "TronOutflowProviderOnlyTheirs": "0",
                    "TronOutflowProviderBoundaryFreezes": "2"}
        self.assertEqual({name: self.macros[name].value for name in expected}, expected)
        # Who runs the provider was not established, so no macro reads its description.
        described = ("provider", "endpoint", "independence")
        self.assertFalse([m.name for m in self.macros.values()
                          if "independent_provider" in m.path and (m.path.rsplit(".", 1)[-1] in described or "operator" in m.meaning)])

    def test_balance_artefacts_must_match_the_files_on_disk(self):
        balances, cohorts, outflows, survival = (self.artefacts[key] for key in ("BF", "BC", "XO", "LS"))
        assets.checked_balances(balances, cohorts, outflows, survival)
        self.assertGreaterEqual(len(balances["inputs"]), 15)
        stale = deepcopy(balances)
        path = "data/exact_outflows_tron.csv"
        stale["inputs"][path] = "0" * 64
        with self.assertRaisesRegex(AssertionError, path):
            assets.checked_balances(stale, cohorts, outflows, survival)
        # The cohort artefact must be built from the balance artefact on disk, its two files and its class rules.
        for path in ("results/balance_at_freeze.json", "data/tron_balance_at_freeze.csv"):
            relinked = deepcopy(cohorts)
            relinked["decomposition"]["by_size"]["inputs"][path] = "0" * 64
            with self.assertRaisesRegex(AssertionError, path):
                assets.checked_balances(balances, relinked, outflows, survival)
        relinked = deepcopy(cohorts)
        relinked["decomposition"]["by_size"]["rules"]["size_classes"]["classes"][1]["rule"] = "0 < frozen_balance < 10 USDT"
        with self.assertRaises(AssertionError):
            assets.checked_balances(balances, relinked, outflows, survival)
        supported = deepcopy(cohorts)
        supported["decomposition"]["by_size"]["decompositions"]["by_cohort_and_size"]["supported"] = True
        with self.assertRaises(AssertionError):
            assets.checked_balances(balances, supported, outflows, survival)
        fewer = deepcopy(balances)
        fewer["results"]["eth"]["movers"] -= 1
        with self.assertRaises(AssertionError):
            assets.checked_balances(fewer, cohorts, outflows, survival)

    def test_size_tables_report_both_intervals_and_the_excluded_addresses(self):
        body, supplement = self.files["table-bysize.tex"], self.files["table-supp-bysize-blocks.tex"]
        for row in (r"Zero & 331 & 3.3 (1.8 to 5.7) & 0.0 (0.0 to 1.1)$^{\ddagger}$", "$<10^3$ & 303 & 0.7 (0.1 to 2.2) & 68.6 (63.1 to 73.5)",
                    r"$\geq 10^6$ & 280 & 13.6 (9.9 to 17.9) & 24.6 (19.8 to 29.8)",
                    "All sizes & 2,444 & 3.6 (3.0 to 4.4) & 39.3 (37.4 to 41.3)",
                    "Zero & 1,348 & 2.6 (1.8 to 3.5) & 0.4 (0.2 to 0.9)",
                    "All sizes & 4,401 & 5.1 (4.4 to 5.7) & 15.8 (14.7 to 16.9)",
                    "No exact balance & 80 & 10.0 (4.7 to 17.7) & 33.8 (23.7 to 44.1)"):
            self.assertIn(row, body)
        for row in (r"Zero & 331 & 325 & 3.3 (0.9 to 6.3) & 0.0 (0.0 to 1.1)$^{\ddagger}$",
                    "All sizes & 2,444 & 2,198 & 3.6 (2.9 to 4.5) & 39.3 (37.2 to 41.5)",
                    "$10^5$--$10^6$ & 931 & 901 & 6.9 (5.2 to 8.6) & 23.6 (20.9 to 26.6)",
                    "No exact balance & 80 & 80 & 10.0 (3.8 to 17.5) & 33.8 (23.8 to 45.0)"):
            self.assertIn(row, supplement)
        self.assertEqual((body.count("No exact balance"), body.count("All sizes")), (1, 2))
        # The first panel of the lifecycle table and the Ethereum size table describe the same addresses.
        self.assertIn(r"\quad One-year destruction (\%) & 39.3 (37.4 to 41.3)", self.files["table-lifecycle.tex"])
        expected = {"EthSizeClassAddresses": "3,099", "EthNoSizeClassAddresses": "0", "TronSizeClassAddresses": "8,093",
                    "TronNoSizeClassAddresses": "179", "EthSizeClassFullYearN": "2,444", "TronSizeClassFullYearN": "4,401",
                    "TronNoSizeClassFullYearN": "80", "TronNoSizeClassReleased": "80", "TronNoSizeClassDestroyed": "32",
                    "TronNoSizeClassCensored": "67", "TronNoSizeClassReleaseYearObserved": "10.0",
                    "TronNoSizeClassDestructionYearObserved": "33.8", "TronSizeClassReleaseYearObserved": "5.1",
                    "TronSizeClassDestructionYearObserved": "15.8", "TronDestructionYearObserved": "16.1",
                    "ObservedDestructionGap": "23.2", "ObservedDestructionCompositionShare": "43.9",
                    "ExactCohortDestructionGap": "23.5", "ExactCohortDestructionComposition": "11.2",
                    "ExactCohortDestructionWithin": "12.3", "ExactCohortDestructionCompositionShare": "47.6",
                    "ExactCohortDestructionCompositionShareInterval": "28.7 to 63.2",
                    "ExactCohortDestructionCompositionShareBlockInterval": "29.7 to 64.8", "SizeDestructionGap": "23.5",
                    "SizeDestructionComposition": "5.3", "SizeDestructionWithin": "18.2", "SizeDestructionCompositionShare": "22.5",
                    "SizeDestructionCompositionShareInterval": "19.2 to 25.7",
                    "SizeDestructionCompositionShareBlockInterval": "19.2 to 25.9", "JointSplitMinCell": "20",
                    "JointSplitFailingGroups": "1", "JointSplitFailingTronN": "8", "JointSplitFailingEthN": "556",
                    "EthSizeClassCompared": "2,499", "EthSizeClassChanged": "4", "EthNoEarlierBalance": "600",
                    "TronSizeClassChanged": "0", "TronNoEarlierBalance": "172"}
        self.assertEqual({name: self.macros[name].value for name in expected}, expected)
        tron = self.artefacts["BC"]["decomposition"]["by_size"]["coverage"]["Tron"]
        self.assertEqual(tron["n"] - tron["n_exact_class"], sum(o["n"] - o["n_exact_class"] for o in tron["by_first_outcome"].values()))
        uneven = deepcopy(self.artefacts["BC"])
        uneven["decomposition"]["by_size"]["observed_one_year"]["Tron"][0]["n"] += 1
        with self.assertRaises(AssertionError):
            assets.by_size_table(uneven)

    def test_zero_event_cells_and_shared_estimands(self):
        cohorts = self.artefacts["BC"]
        marked = {name: text.count(assets.EXACT_MARK) for name, text in self.files.items() if assets.EXACT_MARK in text}
        self.assertEqual(marked, {"table-bysize.tex": 1, "table-supp-bysize-blocks.tex": 1})
        for name in ("table-bysize.tex", "table-supp-bysize-blocks.tex", "table-cohorts.tex"):
            # No cell may stand without an interval, and none may show an interval of zero width.
            self.assertNotRegex(self.files[name], r"& \d+\.\d(?: &|\\\\)")
            self.assertNotIn("(0.0 to 0.0)", self.files[name])
        (zero,) = [r for r in cohorts["decomposition"]["by_size"]["observed_one_year"]["Ethereum"] if r["size_class"] == "zero"]
        exact = zero["destruction"]["exact_binomial"]
        self.assertEqual((exact["events"], exact["zero_events"], f'{100 * exact["upper"]:.1f}'), (0, True, "1.1"))
        observed = dict(zero["release"], estimate=0.0)
        with self.assertRaises(AssertionError):
            assets.outcome_cell(observed)
        # The Ethereum row of the size tables is the second panel of the lifecycle table.
        lifecycle = self.files["table-lifecycle.tex"].partition("Frozen at least one year before the snapshot")[2]
        for interval, block in (("3.6 (3.0 to 4.4)", "2.9 to 4.5"), ("39.3 (37.4 to 41.3)", "37.2 to 41.5")):
            self.assertIn(interval + " & ", lifecycle)
            self.assertIn(" & " + block + " & ", lifecycle)
            self.assertIn(interval, self.files["table-bysize.tex"])
            self.assertIn(f'{interval.split(" (")[0]} ({block})', self.files["table-supp-bysize-blocks.tex"])
        assets.checked_shared_estimands(cohorts)
        drifted = deepcopy(cohorts)
        (everyone,) = [r for r in drifted["decomposition"]["by_size"]["observed_one_year"]["Ethereum"] if r["size_class"] == "all sizes"]
        everyone["destruction"]["block_bootstrap"]["upper"] += 0.002
        with self.assertRaisesRegex(AssertionError, "different intervals"):
            assets.checked_shared_estimands(drifted)

    def test_sixth_round_macros_and_guards(self):
        expected = {"EthFreezesDestroyedInOwnBlock": "17", "TronFreezesDestroyedInOwnBlock": "2",
                    "EthDestroyedInOwnBlockWithBalanceLeft": "0", "TronDestroyedInOwnBlockWithBalanceLeft": "0",
                    "TronBehaviourOwners": "3", "TronBehaviourThreshold": "2", "TronBehaviourProposals": "10,751",
                    "TronBehaviourExecuted": "10,628", "TronBehaviourExecutedAtThreshold": "10,628",
                    "TronBehaviourExecutedBelowThreshold": "0", "TronBehaviourExecutedAboveThreshold": "0",
                    "TronBehaviourActorsOutsideOwners": "0", "TronBehaviourFreezesExecuted": "8,273",
                    "TronBehaviourFreezesWithTokenEvent": "8,273", "TronBehaviourLastFreezeBlock": "86,077,429",
                    "TronReconstructionBlock": "86,077,429", "EthRollbackBlockCorrelation": "$+0.10$",
                    "EthRollbackBlockCorrelationLongBlocks": "$+0.35$", "EthRollbackEarlyBlockCorrelation": "$+0.10$",
                    "EthRollbackEarlyBlockCorrelationLongBlocks": "$+0.34$", "TronRollbackBlockCorrelation": "$+0.66$",
                    "TronRollbackBlockCorrelationLongBlocks": "$+0.54$", "TronRollbackEarlyBlockCorrelation": "$+0.73$",
                    "TronRollbackEarlyBlockCorrelationLongBlocks": "$+0.77$"}
        self.assertEqual({name: self.macros[name].value for name in expected}, expected)
        audit, pins, survival = (self.artefacts[key] for key in ("CA", "AP", "LS"))
        for change in (lambda since: since["add_blacklist"]["last"].update(block=since["add_blacklist"]["last"]["block"] - 1),
                       lambda since: since.update(executed_below_threshold=1),
                       lambda since: since.update(actors_equal_derived_owner_set=False)):
            moved = deepcopy(pins)
            change(moved["tron"]["reconstruction"]["observed_behaviour"]["ranges"]["since_last_governance_event"])
            with self.assertRaises(AssertionError):
                assets.checked_authority(audit, moved, survival)

    def test_token_events_reconcile_with_executed_wallet_proposals(self):
        robustness, pins, timing = (self.artefacts[key] for key in ("TR", "AP", "TM"))
        assets.checked_token_events(robustness, pins, timing)
        expected = {"EthTokenFreezeEvents": "3,109", "EthTokenFreezeProposalsExecuted": "3,109", "EthTokenFreezeEventsInWallet": "3,109",
                    "EthTokenFreezeEventsOutsideWallet": "0", "EthTokenDestructionEvents": "1,276",
                    "EthTokenDestructionEventsOutsideWallet": "0", "EthTokenRemovalEvents": "347",
                    "EthTokenRemovalEventsOutsideWallet": "0", "TronTokenFreezeEvents": "8,302",
                    "TronTokenFreezeProposalsExecuted": "8,273", "TronTokenFreezeEventsInWallet": "8,273",
                    "TronTokenFreezeEventsOutsideWallet": "29", "TronUnpairedEvents": "29", "TronTokenDestructionEvents": "1,174",
                    "TronTokenDestructionProposalsExecuted": "1,143", "TronTokenDestructionEventsOutsideWallet": "31",
                    "TronTokenRemovalEvents": "966", "TronTokenRemovalEventsOutsideWallet": "0", "TronTokenOutsideSenders": "1",
                    "TronTokenOutsideFirstDate": "26 June 2020", "TronTokenOutsideLastDate": "6 April 2021",
                    "TronTokenOwnershipTransferBlock": "29,525,861", "TronTokenOwnershipTransferDate": "21 April 2021",
                    "EthBlacklistEvents": "3,109", "TronBlacklistEvents": "8,302"}
        self.assertEqual({name: self.macros[name].value for name in expected}, expected)
        changes = (lambda chains: chains["eth"]["token_event_reconciliation"]["actions"]["removeBlackList"].update(
                       events=348, events_outside_a_wallet_execution=1,
                       outside_by_cause=[{"events": 1, "last_utc": "2020-01-01T00:00:00Z"}]),
                   lambda chains: chains["tron"]["token_event_reconciliation"]["ownership_transfers_in_that_window"][0].update(block=29525862),
                   lambda chains: chains["tron"]["token_event_reconciliation"]["actions"]["addBlackList"].update(events=8303))
        for change in changes:
            moved = deepcopy(robustness)
            change(moved["chains"])
            with self.assertRaises(AssertionError):
                assets.checked_token_events(moved, pins, timing)

    def test_cohort_test_table_lists_every_test_at_both_levels(self):
        text, cohorts = self.files["table-supp-cohort-tests.tex"], self.artefacts["BC"]
        # Only the block-level test resamples; the address-level one uses analytic variances and is headed so.
        self.assertIn(r"\multicolumn{5}{c}{Address-level analytic variance} & \multicolumn{4}{c@{}}{First-freeze blocks resampled}", text)
        self.assertEqual(text.count("resampled"), 1)
        for row in (r"Release & 30 & 7 & Yes & --- & --- & --- & 6 & \multicolumn{3}{l@{}}{not computable (a)}",
                    " & 180 & 6 & No & 39.1 & 5 & $<$0.001 & 6 & ", "Destruction & 30 & 7 & Yes & 852.5 & 6 & $<$0.001 & 6 & 730.5 & 5 & $<$0.001",
                    " & 730 & 3 & Yes & 48.4 & 2 & $<$0.001 & 2 & 50.0 & 1 & $<$0.001",
                    " & 365 & 4 & Yes & 491.0 & 3 & $<$0.001 & 3 & 453.8 & 2 & $<$0.001",
                    "Exploratory tests, not corrected for multiplicity.",
                    "(a) A cohort has fewer than 10 first-freeze blocks carrying the outcome by the horizon."):
            self.assertIn(row, text)
        tests = [t for chain in cohorts["chains"].values() for t in chain["heterogeneity"]]
        computed = sum(t["block_level"]["computed"] for t in tests)
        self.assertEqual((len(re.findall(r"^(?:Release|Destruction)? & \d+ & ", text, re.M)), text.count("not computable (a)")),
                         (len(tests), len(tests) - computed))
        # The table and the macros count the same tests.
        for prefix, chain in (("Eth", "Ethereum"), ("Tron", "Tron")):
            mine = cohorts["chains"][chain]["heterogeneity"]
            self.assertEqual(int(self.macros[prefix + "CohortTests"].value), sum(t["p_value"] is not None for t in mine))
            self.assertEqual(int(self.macros[prefix + "ClusterTestsRelease"].value) + int(self.macros[prefix + "ClusterTestsDestruction"].value),
                             sum(t["block_level"]["computed"] for t in mine))
        self.assertEqual(int(self.macros["ClusterTestMinOutcomeBlocks"].value), 10)
        self.assertEqual((assets.tail_probability(0.0004), assets.tail_probability(0.0342)), ("$<$0.001", "0.034"))
        other = deepcopy(cohorts)
        other["chains"]["Tron"]["heterogeneity"][0]["block_level"]["reason"] = "another reason"
        self.assertIn("(b) Another reason.", assets.cohort_tests_table(other))
        wrong = deepcopy(cohorts)
        wrong["chains"]["Tron"]["heterogeneity"][1]["df"] += 1
        with self.assertRaises(AssertionError):
            assets.cohort_tests_table(wrong)
        expected = {"EthDelayTrackingShiftFraction": "$0.034$", "TronDelayTrackingShiftFraction": "$0.176$",
                    "EthDelayTrackingShiftFractionMin": "$0.034$", "TronDelayTrackingShiftFractionMin": "$0.059$",
                    "EthDelayTrackingShiftP": "$p=0.034$", "EthDelayTrackingShifts": "29", "TronDelayTrackingShifts": "17",
                    "EthBitOKExecutedProposals": "2,251", "TronBitOKExecutedProposals": "7,204",
                    "EthBitOKExecutedBeforeWindowSubmitted": "1", "TronBitOKExecutedBeforeWindowSubmitted": "0"}
        self.assertEqual({name: self.macros[name].value for name in expected}, expected)
        unequal = deepcopy(self.artefacts["EV"])
        unequal["bitok"]["windows"]["eth"]["executed"]["theirs"] += 1
        with self.assertRaises(AssertionError):
            assets.macros({**self.artefacts, "EV": unequal})

    def test_model_specification_prints_every_field_and_typesets(self):
        text, specification = self.files["supp-model-specification.tex"], self.artefacts["TR"]["model_specification"]
        fields = len(specification["common"]) + sum(len(model) for model in specification["models"].values())
        self.assertEqual((text.count(r"\textit{"), text.count(r"\par\smallskip\noindent\textbf{")), (fields, 1 + len(specification["models"])))
        for heading in ("Common definitions.", "B0 lognormal.", "B0-type: lognormal by call type.", "Q4 shared Gamma frailty."):
            self.assertIn(r"\textbf{" + heading + "}", text)
        # Maths is passed through as the artefact has it; code names are escaped for text mode.
        self.assertIn(specification["models"]["q4"]["interval_target"], text)
        self.assertIn(r"\texttt{approval\_model.fit\_b0}", text)
        self.assertEqual(text.count("$") % 2, 0)
        for broken in ("an odd $x dollar", "50% of proposals", "a_b outside {braces}", "$\\left( x$"):
            with self.assertRaises(AssertionError):
                assets.specification_text(broken)
        self.assertEqual(assets.specification_text("fit by `mod_a.fit_b` and x_y.z, $a_b$"),
                         r"fit by \texttt{mod\_a.fit\_b} and \texttt{x\_y.z}, $a_b$")
        unlabelled = deepcopy(self.artefacts["TR"])
        unlabelled["model_specification"]["models"]["q1"]["extra"] = "text"
        with self.assertRaises(AssertionError):
            assets.model_specification(unlabelled)
        pdflatex = shutil.which("pdflatex")
        if not pdflatex:
            self.skipTest("no pdflatex to typeset the specification with")
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "supp-model-specification.tex").write_text(text)
            Path(folder, "check.tex").write_text(
                "\\documentclass[11pt,a4paper]{article}\\usepackage[T1]{fontenc}\\usepackage[margin=0.9in]{geometry}"
                "\\usepackage{amsmath,amssymb}\\begin{document}{\\footnotesize\\input{supp-model-specification}}\\end{document}\n")
            run = subprocess.run([pdflatex, "-interaction=nonstopmode", "-halt-on-error", "check.tex"], cwd=folder,
                                 capture_output=True, text=True, timeout=120)
            log = Path(folder, "check.log").read_text(errors="replace")
        self.assertEqual(run.returncode, 0, log[-2000:])
        self.assertNotIn("Overfull", log)
        self.assertLessEqual(int(re.search(r"\((\d+) pages?", log).group(1)), 3)

    def test_blocksec_difference_table_lists_every_classified_difference(self):
        text, validation = self.files["table-supp-blocksec-differences.tex"], self.artefacts["EV"]
        for row in (r"Time to removal, median (days)$^{\ast}$ & 18.2 & 18.2 & 16.0 & Definition",
                    "Quantity & BlockSec & BlockSec's reading & our definition & Class of difference",
                    r"Quantity & BlockSec & inferred measure$^{\ast}$ & our definition & Difference & Class of difference",
                    "Addresses removed in 2025 & 383 & 383 & 382 & Labelling",
                    "Blacklisting events in 2025 against unique addresses & 4,163 & 4,163 & 4,166 & Definition"):
            self.assertIn(row, text)
        events, _, frozen = text.partition(r"\par\medskip")
        differences = validation["blocksec"]["differences"]
        self.assertEqual(len(re.findall(r" & [A-Z][a-z ]+\\\\$", events, re.M)) - 1, len(differences))
        self.assertEqual(validation["blocksec"]["differences_unexplained"], 0)
        self.assertIn(r"\textit{Event counts}", events)
        self.assertNotIn("Unexplained", events)
        for row in (r"\textit{Frozen balances}", "Total frozen, Ethereum (million USD) & 402.97 & 402.97 & 435.00 & 0.00 & None",
                    "Total frozen, Tron (million USD) & 853.08 & 829.60 & 829.62 & $-$23.48 & Unexplained",
                    "Total frozen, both chains (billion USD) & 1.26 & 1.23 & 1.26 & $-$0.03 & Unexplained",
                    "Average balance, Tron (USD) & 243,319 & 237,912 & 237,919 & $-$5,407 & Unexplained",
                    "Addresses with zero balance & 1,404 & 1,388 & 1,380 & $-$16 & Unexplained",
                    "Largest Tron freeze (million USD) & 15.21 & 15.21 & 15.21 & 0.00 & None"):
            self.assertIn(row, frozen)
        balances = validation["blocksec"]["frozen_balances"]
        self.assertEqual((frozen.count("& Unexplained"), frozen.count("& None")), (4, 3))
        self.assertEqual(len(balances["comparisons"]), 7)
        expected = {"BlockSecDifferences": "5", "BlockSecDifferencesUnexplained": "0", "BitOKUnexplained": "0",
                    "BlockSecFrozenQuantities": "7", "BlockSecFrozenEqual": "3", "BlockSecFrozenQuantitiesUnexplained": "4",
                    "BlockSecFrozenUnexplained": "6", "BlockSecFrozenMonths": "12", "BlockSecFrozenMonthsEqual": "0",
                    "BlockSecFrozenBands": "8", "BlockSecFrozenBandsEqualAddresses": "1", "BlockSecFrozenBandsEqualAmount": "3",
                    "BlockSecTopFive": "5", "BlockSecTopFiveEqual": "5", "EthBlockSecFrozenMillions": "402.97",
                    "EthFrozenMillionsBlockSecMeasure": "402.97", "EthFrozenMillionsOurDefinition": "435.00",
                    "EthBlockSecFrozenGapMillions": "0.00", "EthBlockSecFrozenGapShare": "0.0",
                    "TronBlockSecFrozenMillions": "853.08", "TronFrozenMillionsBlockSecMeasure": "829.60",
                    "TronFrozenMillionsOurDefinition": "829.62", "TronBlockSecFrozenGapMillions": "23.48",
                    "TronBlockSecFrozenGapShare": "2.8", "EthBlockSecCohortExact": "657", "EthBlockSecAddresses": "657",
                    "TronBlockSecCohortExact": "3,487", "TronBlockSecAddresses": "3,506", "TronBlockSecCohortNotExact": "19",
                    "EthDestroyedInFreezingBlock": "7", "EthDestroyedInFreezingBlockMillions": "32.02",
                    "TronDestroyedInFreezingBlock": "1", "TronDestroyedInFreezingBlockMillions": "0.02",
                    "BitOKArticleReadDate": "9 September 2026", "BitOKCalldataFetchDate": "29 November 2026",
                    "BitOKCalldataItems": "124", "BitOKMemoCommitTime": "9 September 2026, 15:28:34 UTC",
                    "BitOKEventFilesCommittedBeforeMemo": "2", "BitOKEventFilesCommittedAfterMemo": "4"}
        self.assertEqual({name: self.macros[name].value for name in expected}, expected)
        # The amount destroyed in the freezing block is the whole difference between the two columns of ours.
        ethereum = balances["ours_by_chain"]["eth"]["by_exactness"]["exact_archive"]
        destroyed = sum(r["destroyed_usd"] for r in balances["destroyed_in_the_freezing_block"] if r["chain"] == "eth")
        self.assertAlmostEqual(ethereum["with_same_block_destruction_usd"] - ethereum["end_of_block_usd"], destroyed, places=3)
        surplus = deepcopy(validation)
        (tron,) = [c for c in surplus["blocksec"]["frozen_balances"]["comparisons"] if c["quantity"] == "Total frozen, Tron"]
        tron["difference"] = 1.0
        with self.assertRaises(AssertionError):
            assets.macros({**self.artefacts, "EV": surplus})
        mislabelled = deepcopy(validation)
        mislabelled["blocksec"]["frozen_balances"]["comparisons"][1]["class"] = "none"
        with self.assertRaises(AssertionError):
            assets.blocksec_differences_table(mislabelled)
        # One event reading is inferred and marked; a balance row may not claim more than the artefact confirms.
        self.assertEqual((self.macros["BlockSecDifferencesInferred"].value, events.count(r"$^{\ast}$"), frozen.count(r"$^{\ast}$")), ("1", 2, 2))
        self.assertNotIn("BlockSec's definition", text)
        self.assertNotIn("BlockSec's measure", text)
        confirmed = deepcopy(validation)
        confirmed["blocksec"]["frozen_balances"]["comparisons"][1]["definition_matched"] = "inferred from equality"
        with self.assertRaises(AssertionError):
            assets.blocksec_differences_table(confirmed)

    def test_tron_balance_verification_macros_follow_the_artefact(self):
        validation, balances = self.artefacts["EV"], self.artefacts["BF"]
        assets.checked_frozen_balances(validation, balances)
        expected = {"TronInflowIdentityFreezes": "2,210", "TronInflowIdentityHolding": "2,210", "TronInflowIdentityFailing": "0",
                    "TronInflowIdentityTransfers": "9,536", "TronInflowIdentityMillions": "193.77",
                    "TronHistoryComparedFreezes": "673", "TronHistoryComparedIdentical": "673",
                    "TronHistoryComparedTransfers": "346,214", "TronHistoryOnlyOurs": "0", "TronHistoryOnlyListing": "0",
                    "TronHistorySampleFreezes": "300", "TronHistorySamplePerStratum": "60", "TronHistoryLargeFreezes": "203",
                    "TronHistoryUntestedFreezes": "190", "TronCohortWithLaterLevel": "3,297", "TronCohortHistoryCompared": "190",
                    "TronCohortEqualLaterLevel": "2,391", "TronCohortReachLaterLevel": "906",
                    "TronReceivedByDayEndMillions": "17.62", "TronReceivedWithinDayMillions": "32.68",
                    "TronReceivedToLaterLevelMillions": "96.87", "TronCohortCountedBack": "16",
                    "TronCohortCountedBackMillions": "1.00", "TronCohortNotResolved": "3", "TronNotExactFreezes": "181",
                    "TronCountedBackResolved": "99", "TronCountedBackFreezesAdded": "78", "TronCountedBackFreezes": "8,196",
                    "TronCountedBackMovers": "498", "TronCountedBackAtStakeMillions": "4,022.98",
                    "TronCountedBackShareLeft": "3.9", "TronCountedBackShareLeftAmongMovers": "51.1",
                    "TronShareLeft": "3.9", "TronShareLeftAmongMovers": "56.8", "TronAtStakeFreezes": "8,118"}
        self.assertEqual({name: self.macros[name].value for name in expected}, expected)
        # The sensitivity is reported beside the results and never replaces them.
        self.assertIn("not applied", balances["results"]["tron"]["if_balances_counted_back_were_used"]["status"])
        self.assertNotIn("8,196", self.files["table-atstake.tex"])
        failing = deepcopy(balances)
        failing["checks"]["tron"]["inflows_after_the_freeze"]["not_testable"] = 1
        with self.assertRaises(AssertionError):
            assets.checked_frozen_balances(validation, failing)
        other_cohort = deepcopy(balances)
        other_cohort["checks"]["tron"]["external_total_candidates"]["exact_cohort_verification"]["equal_a_later_level"] -= 1
        with self.assertRaises(AssertionError):
            assets.checked_frozen_balances(validation, other_cohort)
        assets.checked_validation(validation)
        shifted = deepcopy(validation)
        shifted["bitok"]["windows"]["eth"]["unexecuted"]["reconciliation"]["difference"]["n"] += 1
        with self.assertRaises(AssertionError):
            assets.checked_validation(shifted)
        self.assertNotIn("assum", self.files["table-validation.tex"].lower())

    def test_benchmark_table_names_its_null(self):
        text = self.files["table-gaps.tex"]
        self.assertNotIn("Null", text)
        self.assertIn("Observed & Independent signers", text)
        self.assertIn("5 & 502 & 51,166.5 & 741.0 & 0.0145 & 1.333", text)
        self.assertIn("6 & 2,602 & 12,618.0 & 144.0 & 0.0114 & 1.250", text)

    def test_validation_table_follows_the_external_comparison(self):
        text = self.files["table-validation.tex"]
        for row in ("Ethereum & Pre-pivot & 775 & 775 & 3.17 & 3.17 & 41.82 & 41.82",
                    "Ethereum & Post-pivot & 717 & 717 & 1.77 & 1.77 & 20.41 & 20.41",
                    "Tron & All & 6,069 & 6,069 & 1.64 & 1.64 & 36.08 & 36.08"):
            self.assertIn(row, text)
        for cells in ("{657} & \\multicolumn{2}{r@{}}{657}", "{3,506} & \\multicolumn{2}{r@{}}{3,506}",
                      "{698.42} & \\multicolumn{2}{r@{}}{698.42}"):
            self.assertIn(cells, text)
        self.assertIn(r"Ours & BitOK$^{\ast}$ & Ours & BitOK & Ours & BitOK", text)
        self.assertIn("USDT destroyed (million USDT)", text)
        self.assertNotIn("USD million", text)
        # A disagreement must surface in the table, not be overwritten by our value.
        validation = deepcopy(self.artefacts["EV"])
        validation["bitok"]["windows"]["eth"]["rows"][0]["theirs"]["median_h"] = 9.99
        self.assertIn("Ethereum & Pre-pivot & 775 & 775 & 3.17 & 9.99", assets.validation_table(validation))

    def test_bitok_window_table_lists_every_row_with_both_sides(self):
        text, validation = self.files["table-supp-bitok-windows.tex"], self.artefacts["EV"]
        for pair in (("Freeze & Pre-pivot & Ours & 792 & 775 & 3.17 & 9.58 & 41.82 & 55.31 & 103.60",
                      " &  & BitOK & 792 & 775 & 3.17 & 9.58 & 41.82 & 55.31 & 103.60"),
                     ("Destruction & Pre-pivot & Ours & 280 & 278 & 12.09 & 21.24 & 41.97 & 75.29 & 380.04",
                      " &  & BitOK & 280 & 278 & 12.09 & 21.24 & 41.97 & 75.29 & 380.04"),
                     (" & All & Ours & 6,126 & 6,069 & 1.64 & 7.87 & 36.08 & 36.58 & 166.81",
                      " &  & BitOK & 6,126 & 6,069 & 1.64 & 7.87 & 36.08 & 36.58 & 166.81")):
            self.assertIn("\\\\\n".join(pair), text)
        rows = int(self.macros["BitOKRows"].value)
        self.assertEqual((text.count("& Ours &"), text.count("& BitOK &"), rows, self.macros["BitOKRowsEqual"].value), (rows, rows, 18, "18"))
        # The body table shows the freeze rows of the same comparison.
        for line in self.files["table-validation.tex"].splitlines()[:13]:
            if line.startswith(("Ethereum &", "Tron &")):
                ours = line.rstrip("\\").split(" & ")[2::2]
                self.assertTrue(all(value in text for value in ours), line)
        differing = deepcopy(validation)
        differing["bitok"]["windows"]["tron"]["rows"][4]["theirs"]["p99_h"] += 0.01
        with self.assertRaises(AssertionError):
            assets.bitok_windows_table(differing)
        shorter = deepcopy(validation)
        del shorter["bitok"]["windows"]["eth"]["rows"][-1]
        with self.assertRaises(AssertionError):
            assets.bitok_windows_table(shorter)

    def test_window_table_covers_every_submission_year(self):
        text, by_year = self.files["table-windows-year.tex"], self.artefacts["OUT"]["by_year"]
        self.assertEqual(len(re.findall(r"^20\d\d & ", text, re.M)), len(set(by_year["eth_n"]) | set(by_year["tron_n"])))
        for row in ("2024 & 754 & 4.62 & 1,225 & 1.43", "2026 & 447 & 0.55 & 2,940 & 0.19", "2018 & 8 & 2,060.00 & --- & ---",
                    "All years & 3,109 & 3.94 & 8,273 & 1.35"):
            self.assertIn(row, text)
        validated = self.artefacts["EV"]["bitok"]["decline"]["eth"]["by_submission_year"]["2025"]["ours_full_calendar_year"]
        self.assertEqual((validated["n"], validated["median_h"]), (by_year["eth_n"]["2025"], by_year["eth_median_h"]["2025"]))

    def test_lifecycle_table_reports_intervals_and_observed_incidence(self):
        text = self.files["table-lifecycle.tex"]
        everyone, _, early = text.partition("Frozen at least one year before the snapshot")
        self.assertIn("Snapshot block & 25,936,089 & 86,080,021", everyone)
        self.assertIn(r"\textit{All first-freeze addresses}", everyone)
        for row in (r"\quad Addresses & 3,099 & 8,272", r"\quad First destruction & 1,179 & 1,129",
                    r"\quad Censored at snapshot & 1,585 & 6,179",
                    r"\quad One-year release (\%) & 5.7 (4.9 to 6.6) & 11.8 (11.1 to 12.5)",
                    r"\quad One-year destruction (\%) & 34.8 (33.1 to 36.6) & 14.4 (13.6 to 15.3)"):
            self.assertIn(row, everyone)
        for row in (r"\quad Addresses & 2,444 & 4,481", r"\quad One-year release (\%) & 3.6 (3.0 to 4.4) & 5.2 (4.5 to 5.8)",
                    r"\quad One-year destruction (\%) & 39.3 (37.4 to 41.3) & 16.1 (15.1 to 17.2)"):
            self.assertIn(row, early)
        self.assertNotIn("follow-up", text)
        block = r"\qquad by first-freeze block"
        for rows, part in (((r"(4.9 to 6.6) & 11.8 (11.1 to 12.5)\\" + "\n" + block + " & 4.1 to 7.5 & 10.4 to 13.3",
                             r"(33.1 to 36.6) & 14.4 (13.6 to 15.3)\\" + "\n" + block + " & 32.9 to 36.9 & 13.5 to 15.4"), everyone),
                           ((r"(3.0 to 4.4) & 5.2 (4.5 to 5.8)\\" + "\n" + block + " & 2.9 to 4.5 & 4.5 to 5.8",
                             r"(37.4 to 41.3) & 16.1 (15.1 to 17.2)\\" + "\n" + block + " & 37.2 to 41.5 & 15.0 to 17.3"), early)):
            for row in rows:
                self.assertIn(row, part)

    def test_wallet_cutoffs_follow_the_committed_event_files(self):
        snapshots = {s["chain"]: s["snapshot_block"] for s in self.artefacts["LS"]}
        for (name, block_column), chain in ((("data/eth_multisig_events.csv", "block"), "Ethereum"),
                                            (("data/tron_multisig_events.csv", "block"), "Tron")):
            with (ROOT / name).open(newline="") as handle:
                rows = list(csv.DictReader(handle))
            summary = self.artefacts["WE"]["eth" if chain == "Ethereum" else "tron"]
            last = max(rows, key=lambda r: (int(r[block_column]), int(float(r["ts"]))))
            later = [r for r in rows if int(r[block_column]) > snapshots[chain]]
            self.assertEqual(summary["file"], name)
            self.assertEqual(summary["last_block"], int(last[block_column]))
            self.assertEqual(assets.utc(summary["last_utc"]).timestamp(), int(float(last["ts"])))
            self.assertEqual(summary["events_after_snapshot"], len(later))
            self.assertEqual(summary["proposals_after_snapshot"], sum(r["event"] == "Submission" for r in later))
            self.assertEqual(summary["proposals"], sum(r["event"] == "Submission" for r in rows))
            self.assertEqual(summary["proposals_at_snapshot"] + summary["proposals_after_snapshot"], summary["proposals"])
        self.assertEqual({c: (w["events_after_snapshot"], w["proposals_after_snapshot"]) for c, w in self.artefacts["WE"].items()},
                         {"eth": (5, 1), "tron": (0, 0)})
        timing, robustness = self.artefacts["TM"], self.artefacts["TR"]
        assets.checked_cutoffs(self.artefacts["WE"], timing, robustness)
        shifted = deepcopy(self.artefacts["WE"])
        shifted["eth"]["proposals"] -= 1
        with self.assertRaises(AssertionError):
            assets.checked_cutoffs(shifted, timing, robustness)

    def test_native_rolling_table_ranks_every_period(self):
        text, robustness = self.files["table-supp-native-rolling.tex"], self.artefacts["TR"]
        for row in ("B0 lognormal & 1 & 1 & 1 & 1 & 1 & 1 & 1 & 1", "Q4 shared Gamma frailty & 2 & 2 & 2 & --- & 2 & 2 & 2 & 2",
                    "Q1 homogeneous signers & 6 & 5 & 5 & 4 & 3 & 3 & 5 & 5", "Q5 sequential stages & 3 & 3 & 3 & 2 & 3 & 3 & 5 & 5"):
            self.assertIn(row, text)
        failures = [(c, fold["start_utc"], sorted(fold["six_model"]["native_fit_failures"]))
                    for c in ("eth", "tron") for fold in robustness["chains"][c]["rolling"]["folds"]
                    if fold["six_model"]["native_fit_failures"]]
        self.assertEqual(failures, [("eth", "2026-05-12", ["q4"])])
        self.assertEqual(text.count("---"), sum(len(models) for *_, models in failures))
        # Ranks only: a score here would put native values beside the target-matched tables' audience.
        self.assertEqual(SIGNED.findall(text), [])
        unranked = deepcopy(robustness)
        unranked["chains"]["tron"]["rolling"]["folds"][0]["six_model"]["native_density"]["order"].remove("q3")
        with self.assertRaises(AssertionError):
            assets.native_rolling_table(unranked)
        self.assertEqual(assets.shared_ranks({"order": ["a", "b", "c", "d"], "tied_with_next": [False, True, False]}),
                         {"a": 1, "b": 2, "c": 2, "d": 4})

    def test_cohort_table_prints_only_supported_horizons(self):
        text, cohorts = self.files["table-cohorts.tex"], self.artefacts["BC"]
        for row in ("2017 & 1 & --- & ---", "2022 & 250 & 3.2 (1.5 to 5.9) & 73.2 (67.2 to 78.2)",
                    r"2025 & 656 & 4.5 (3.1 to 6.4)$^{\dagger}$ & 24.7 (21.4 to 28.0)$^{\dagger}$",
                    "2026 & 445 & --- & ---", "2023 & 271 & 13.7 (9.9 to 18.0) & 8.5 (5.6 to 12.2)",
                    r"2025 & 3,506 & 5.2 (4.5 to 6.0)$^{\dagger}$ & 14.7 (13.6 to 15.9)$^{\dagger}$"):
            self.assertIn(row, text)
        rows = sum(len(chain["cohorts"]) for chain in cohorts["chains"].values())
        self.assertEqual(len(re.findall(r"^20\d\d & ", text, re.M)), rows)
        partial = sum(c["estimated"] and c["horizons"].get("365", {}).get("support") == "partial"
                      for chain in cohorts["chains"].values() for c in chain["cohorts"])
        self.assertEqual(text.count(r"$^{\dagger}$"), 2 * partial)

    def test_supplement_tables_follow_artefacts(self):
        models = self.files["table-supp-models.tex"]
        self.assertIn("B0 lognormal & $-11.393$ & 19.4 & $-9.661$ & 42.2", models)
        self.assertIn("Held-out proposals & 1,424 &  & 2,691 & ", models)

    def test_authority_matrix_preserves_all_48_cell_states(self):
        audit = assets.load("coalition_audit.json")
        rows = assets.authority_rows(audit)
        self.assertEqual(len(rows), 16)
        self.assertEqual([row[0] for row in rows], [d["id"] for d in audit["deployments"]])
        counts = Counter(cell.replace(r"$^{\dagger}$", "") for row in rows for cell in row[1:4])
        self.assertEqual(counts, {"A": 13, "R": 1, "D": 4, "U": 28, "N": 2})
        self.assertEqual(sum(r"$^{\dagger}$" in cell for row in rows for cell in row[1:4]), 11)
        by_id = {row[0]: row for row in rows}
        self.assertEqual(by_id["USDT-ETH"], ["USDT-ETH", "A", "D", "U", "3/6"])
        self.assertEqual(by_id["USDT-TRON"], ["USDT-TRON", "R", "D", "U", "2/3"])
        self.assertEqual(audit["summary"]["cell_census"]["by_cell_tier"], {"A": 13, "D": 4, "R": 1, "none": 30})
        unanchored = deepcopy(audit)
        (tron,) = [d for d in unanchored["deployments"] if d["id"] == "USDT-TRON"]
        del tron["operations"]["transfer"]["state_read"]["reconstructed_at_block"]
        with self.assertRaises(AssertionError):
            assets.authority_rows(unanchored)
        self.assertEqual(by_id["RLUSD"][-1], "Weight 2; 22 signers")
        self.assertEqual(by_id["GUSD"][1:], [r"U$^{\dagger}$", "U", "U", "---"])
        self.assertEqual(by_id["USDe"][1:], ["N", "A", "U", "---"])
        self.assertEqual(by_id["WBTC"][2], r"U$^{\dagger}$")
        self.assertEqual(sum(row[-1] in ("1/1", "1/2") for row in rows), 7)

    def test_transfer_gate_table_dates_every_read(self):
        audit, text = self.artefacts["CA"], self.files["table-transfer-gates.tex"]
        for row in ("USDT-ETH & 3/6 & A & 25,941,326 & 2026-09-09", "USDT-TRON & 2/3 & R & 86,077,429 & 2026-09-08",
                    "RLUSD & Weight 2; 22 signers & A & 25,941,326 & 2026-09-09", "GUSD & --- & U & 25,941,326 & 2026-09-09",
                    "DAI & --- & N & 25,941,326 & 2026-09-09"):
            self.assertIn(row, text)
        self.assertEqual(len(re.findall(r" & \d{4}-\d\d-\d\d\\\\$", text, re.M)), len(audit["deployments"]))
        unpinned = sum(not d["operations"]["transfer"]["state_read"]["pinned"] for d in audit["deployments"])
        self.assertEqual((text.count(r"$^{\ast}$"), text.count(" & R & "), unpinned), (0, 1, 1))
        self.assertEqual(self.macros["TronReconstructionBlock"].value, "86,077,429")
        self.assertNotIn(r"\dagger", text)
        self.assertEqual(self.files["table-supp-authority-matrix.tex"].count(r"$^{\dagger}$"), 11)

    def test_audit_with_reads_off_the_pinned_block_is_refused(self):
        audit, pins, survival = (self.artefacts[key] for key in ("CA", "AP", "LS"))
        assets.checked_authority(audit, pins, survival)
        moved = deepcopy(audit)
        moved["deployments"][0]["operations"]["transfer"]["state_read"]["block"] += 1
        with self.assertRaises(AssertionError):
            assets.checked_authority(moved, pins, survival)
        attributed = deepcopy(audit)
        attributed["summary"]["transfer_organization_attribution"]["verified_single_organization_count"] = 1
        with self.assertRaises(AssertionError):
            assets.checked_authority(attributed, pins, survival)
        # A read of past Tron state would replace the reconstruction; the tier must not survive it silently.
        (tron,) = [i for i, d in enumerate(audit["deployments"]) if not d["operations"]["transfer"]["state_read"]["pinned"]]
        obtained = deepcopy(audit)
        obtained["deployments"][tron]["operations"]["transfer"]["state_read"]["historical_read_obtained"] = True
        with self.assertRaises(AssertionError):
            assets.checked_authority(obtained, pins, survival)
        probed = deepcopy(pins)
        probed["tron"]["historical_read_obtained"] = True
        with self.assertRaises(AssertionError):
            assets.checked_authority(audit, probed, survival)
        differing = deepcopy(audit)
        differing["deployments"][tron]["operations"]["transfer"]["state_read"]["reconstruction_equals_head_read"] = False
        with self.assertRaises(AssertionError):
            assets.checked_authority(differing, pins, survival)

    def test_workflow_table_reads_every_destination(self):
        text = self.files["table-workflows.tex"]
        for row in ("USDT & 3,109 & 3,109 & 0 & 3,109 & 3,109 & 1", "PYUSD & 144 & 45 & 32 & 13 & 32 & 51",
                    "RLUSD & 213 & 23 & 0 & 23 & 23 & 151", "BUSD & 246 & 246 & 28 & 218 & 26 & 1", "USDC & 866 & 866 & 866 & 0 & 557 & 1",
                    "USDY & 106 & 13 & 0 & 13 & 1 & 93", "Deployment & Addresses & Txs & Token & Other & gate & batch"):
            self.assertIn(row, text)
        self.assertEqual(self.macros["GateOtherPendingRecordList"].value, "WBTC (global pause), PAXG (upgrade and role "
                         "administration), USDe (minter administration) and GUSD (implementation swap)")
        sampled = deepcopy(self.artefacts["CS"])
        sampled["workflow"]["transaction_shapes"][0]["checked_transactions"] = 400
        with self.assertRaises(AssertionError):
            assets.workflows_table(sampled, self.artefacts["CA"])
        # The gate column must split exactly the transactions the row counts.
        split = deepcopy(self.artefacts["CA"])
        assets.gate_rows(split)["BUSD"]["freeze_transactions_otherwise"] -= 1
        with self.assertRaises(AssertionError):
            assets.workflows_table(self.artefacts["CS"], split)
        # Routes: read-block gate, earlier gate, neither; the last is split by whether the freeze contract was called.
        expected = {"GateFreezesThroughReadBlockGate": "4,179", "GateFreezesAtEarlierGate": "233", "GateFreezesNeitherGate": "524",
                    "BUSDFreezesThroughGate": "26", "BUSDEarlierGateFreezes": "218", "BUSDEarlierGateSenders": "2",
                    "BUSDFreezesByOtherAccount": "2", "BUSDFreezesByOtherAccountSenders": "1", "BUSDFreezesByOtherRoute": "0",
                    "USDCFreezesByOtherAccount": "309", "USDCFreezesByOtherAccountSenders": "2", "EURCFreezesByOtherAccount": "199",
                    "TUSDFreezesByOtherAccount": "0", "TUSDFreezesByOtherRoute": "2", "USDYFreezesByOtherRoute": "12",
                    "PYUSDFreezesByOtherAccount": "0", "USDTFreezesByOtherRoute": "0"}
        self.assertEqual({name: self.macros[name].value for name in expected}, expected)
        relayed = deepcopy(self.artefacts["CA"])
        routes = assets.gate_rows(relayed)["BUSD"]["freeze_transactions_by_route"]
        routes["neither"]["transactions"] += 1
        with self.assertRaises(AssertionError):
            assets.checked_workflows(self.artefacts["CS"], relayed)
        # A threshold that is not a number (an owner that is not a contract) is never formatted as one.
        owners = deepcopy(self.artefacts["CA"])
        history = assets.gate_rows(owners)["USDY"]["gate_history"]
        self.assertEqual([p["threshold"] for p in assets.owner_periods(history["periods"])], [4, 2, 1])
        history["periods"][1]["threshold"] = history["periods"][0]["threshold"]
        with self.assertRaises(AssertionError):
            assets.checked_workflows(self.artefacts["CS"], owners)
        # A deployment with a freeze and no row, or a gate count that its list does not support, stops the build.
        contribution, audit = deepcopy(self.artefacts["CS"]), deepcopy(self.artefacts["CA"])
        assets.checked_workflows(contribution, audit)
        contribution["workflow"]["transaction_shapes"].pop()
        with self.assertRaises(AssertionError):
            assets.checked_workflows(contribution, audit)
        audit["gate_workflows"]["counts"]["gates_with_pending_record"] += 1
        with self.assertRaises(AssertionError):
            assets.checked_workflows(self.artefacts["CS"], audit)

    def test_outflow_table_reports_exact_totals_on_both_chains(self):
        text, outflows = self.files["table-outflows.tex"], self.artefacts["XO"]
        for row in ("All windows & 3,109 & 122 & 3.9 & 89.07 & 330", "All windows & 8,273 & 504 & 6.1 & 169.27 & 7,581",
                    "1 min--1 h & 715 & 15 & 2.1 & 50.42 & 19", "1--24 h & 3,302 & 350 & 10.6 & 93.89 & 1,011",
                    "$>$7 d & 214 & 0 & 0.0 & 0.00 & 0"):
            self.assertIn(row, text)
        self.assertEqual(text.count("\\\\\n"), 1 + sum(2 + len(c["by_window_bucket"]) for c in outflows["chains"].values()))
        # The superseded lower-bound subsets must not come back.
        for retired in ("covered", "Recovered", "Combined observed"):
            self.assertNotIn(retired, text)
        for retired in ("EthMovers", "EthMoverShare", "EthMoverUpper", "EthGrossMillions"):
            self.assertNotIn(retired, self.macros)
        incomplete = deepcopy(outflows)
        incomplete["fetch"]["tron"]["complete"] -= 1
        with self.assertRaises(AssertionError):
            assets.outflows_table(incomplete, self.artefacts["TM"])
        other_reason = deepcopy(outflows["reconciliation"]["eth"]["by_reason"])
        other_reason["window boundary rule"] = other_reason.pop("row cap, flagged as lower bound")
        self.assertEqual(assets.changed_by_truncation(other_reason), "4")
        boundary = deepcopy(outflows["reconciliation"])
        boundary["tron"]["changed_freezes"][0]["transfers_before_submission_log"] = 1
        self.assertEqual(assets.changed_by_boundary(boundary), "1")

    def test_authority_matrix_does_not_promote_unverified_key_gates(self):
        audit = deepcopy(assets.load("coalition_audit.json"))
        cell = audit["deployments"][0]["operations"]["transfer"]
        observation = deepcopy(cell["control_paths"][0])
        observation["key_coalition"].update(threshold=1, signers=1)
        cell["unverified_paths"] = [observation]
        cell["status"] = "partial"
        self.assertEqual(assets.authority_rows(audit)[0][1], r"P(A)$^{\dagger}$")
        self.assertEqual(assets.authority_rows(audit)[0][-1], "3/6")

    def test_route_diagram_minimal_coalitions(self):
        principals = {"C", "G1", "G2"}
        all_sets = [set(c) for n in range(4) for c in itertools.combinations(principals, n)]
        blockers = [c for c in all_sets if c & {"C", "G1"} and c & {"C", "G2"}]
        minimal = [c for c in blockers if not any(d < c for d in blockers)]
        self.assertEqual({frozenset(c) for c in minimal}, {frozenset({"C"}), frozenset({"G1", "G2"})})

    def test_routewise_capabilities_do_not_imply_joint_feasibility(self):
        # A single shared mode can disable either route, never both together.
        modes, routes = ("A", "B"), ("A", "B")
        self.assertTrue(all(any(mode == route for mode in modes) for route in routes))
        self.assertFalse(any(all(mode == route for route in routes) for mode in modes))


if __name__ == "__main__":
    unittest.main()
