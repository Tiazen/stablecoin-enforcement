# Cross-issuer survey: does blacklist governance design predict the enforcement window?

Sixteen deployed token contracts (fifteen on Ethereum mainnet, one on Tron), every claim below
traceable to a `getsourcecode` read of the deployed implementation, an `eth_call` to the
contract at a recorded block, or an event-log census. Every freeze-event census ends at Ethereum
block **25,940,896** (`event_census_to_block`, the same value in every survey record;
`workflow.freeze_population.census_block` in `results/contribution_summary.json`); the gate and
window measurement and all role reads are anchored at block
**25,941,326** (`measured_at_block` in `results/cross_issuer_windows.json`), both on 2026-09-09.

**Read snapshot.** The role, storage and code reads were first taken with tag `latest` and no
recorded block. They have been repeated at the gate-and-window block above, each value returned
identically by two archive endpoints, and every read is listed with its contract, selector or
slot, block, block time, endpoints and result in `results/authority_pinned_reads.json`
(`ethereum.reads`; agreement counts in `ethereum.agreement`). The unpinned capture is kept under
`data/authority/unpinned_capture/`; the same file lists what differs from it
(`comparison_with_unpinned_capture.differences`) and repeats every read at two earlier blocks,
25,936,089 and 25,940,896: 1,709 reads at each, 0 differing (`ethereum.repeated_at`). The hash
of the pinned block is recorded once (`ethereum.block.hash`) and in the stamp of each survey
record; a read row carries the block number and block time, not a hash of its own. The
freeze-event censuses under `results/logs/` were first collected at head blocks between
25,940,727 and 25,941,062; each has since been taken again as one paged log census from block 0
to the common census block, which reproduces the collected file byte for byte
(`ethereum.log_queries`, with the row count of every request). Events
between that block and the pinned block **25,941,326** are counted and not added: USDC 18,
EURC 20, none for the other deployments (`later_events_to_pinned_block`).

On Tron no historical read was obtained through the documented interface and the tested
endpoints: 162 probes on 13 hosts (55 HTTP error; 59 refused by the node; 48 returned the head
value, block argument ignored) (`tron.historical_read_probe_summary`). This does not show that
no service could serve such a read. Every candidate was asked for the
wallet's proposal counter at two past blocks, where the correct answer is the number of
`Submission` events up to the block and differs from the head value, so an interface that
ignores the block argument cannot pass (`tron.historical_read_probes`: host, interface, request
shape, expected and returned value, outcome; `tron.historical_read_obtained`). The owner wallet
is therefore read at head state between two recorded blocks (`tron.block_before`,
`tron.block_after`) and tied to the event-data snapshot by the full history of the events that
can change the owner, the signer set or the quorum (`tron.governance_events`,
`tron.unchanged_since_snapshot`). `transactionCount()` is a counter, not an authority value: it
read 10,776 in the unpinned capture and is higher at the later reading
(`results/cross_issuer_tron.json`).

The configuration at a stated Tron block is in addition derived without any state read
(`tron.reconstruction`): the block is that of the last wallet event in the event data
(`.block`: number, hash, time); the wallet's initial owners and quorum are decoded from the
constructor arguments of its creation transaction and the token's initial owner is its deployer
(`.wallet.creation`, `.wallet.constructor`, `.token.creation`); every `OwnerAddition`,
`OwnerRemoval`, `RequirementChange`, `OwnershipTransferred` and `Deprecate` event up to the block
is replayed (`.events_replayed`), giving `.wallet.owners`, `.wallet.required`, `.token.owner` and
`.token.deprecated`, each compared with the head read (`.equals_head_read`). The event list is
checked in independent ways (`.event_completeness`): the event index returns a known event of our data at
each end of each request range (`.canaries`); the full node's transaction receipts carry the
same logs (`.full_node_receipts_match`); the September event capture lists the same wallet
events (`.earlier_capture_match`); each wallet function that logs a governance event runs only
when the wallet calls itself, and the code holds no other place that logs one
(`.self_call_gate`, `.event_emission_sites`); and a second indexer's list of every transaction
sent to the wallet contains every submission of our data and no other, of which the only
executed one that targets a governance function of the wallet is the one behind the replayed
wallet events (`.wallet_call_ledger`). Node-level `eth_getLogs` filters were also tried and are
not relied on: a host that does not return both canaries is rejected (`.node_log_filters[].accepted`).

That `addBlackList` on the Tron token runs only for the token's owner is declared in its verified
source (`onlyOwner`; `tron.source_closure.token.writes`, below) and shown by simulation
(`tron.blacklist_gate`): the same constant call is made with the owner wallet,
one of its signers, the former owner and an unrelated address as caller (`.calls`), between two
recorded head blocks (`.block_before`, `.block_after`); nothing is signed or broadcast
(`.broadcast`). The call logs `AddedBlackList` for the owner wallet and reverts for the others
(`.holds`). The simulation runs at head state, not at the reconstruction block. What ties the two
is recorded separately: the runtime code at head is contained in the code of the creation
transaction (`tron.reconstruction.token.code_at_head`, likewise `.wallet.code_at_head`), the
caller that passes is the token owner replayed at the block (`tron.reconstruction.token.owner`),
and the deprecation flag is false with no `Deprecate` event (`tron.reconstruction.token`).

**A state read dated by the ledger.** The unpinned September capture
(`data/authority/unpinned_capture/cross_issuer_tron.json`) is a read of the owner, the threshold
and the signer set by contract call at head, with no block recorded
(`tron.earlier_state_read.capture.origin.read_by`). The ledger dates it. The capture
returned `transactionCount` = 10,776; Submission 10,775 is in block 86,100,208
(2026-09-09T16:50:00Z) and Submission 10,776 in block 86,103,913 (2026-09-09T19:55:21Z)
(`.lower_bound`, `.upper_bound`: block number, hash, time, transaction, each confirmed by the
full node's receipt and by a second index). The counter is written by one statement,
`transactionCount += 1`, in the internal function that logs `Submission`
(`tron.source_closure.wallet.counter`), so it held that value only from the first of those
blocks to the block before the second (`.read_interval`), that is between 22,779 and 26,483
blocks (19.0 to 22.1 hours) after the reconstruction block 86,077,429
(`.after_reconstruction_block`). Every value of the capture equals the derived configuration
and the later head read (`.equals`), and no governance event lies between the reconstruction
block and the upper bound (`.governance_events_between_reconstruction_and_upper_bound`, from the
event search that reaches `.governance_event_search_reached_block`). This is a state read in a
ledger-dated interval shortly after the reconstruction block, not a read at that block. Its
dating rests on the counter only incrementing and on the file being what was read then; the
commit date of the file comes from our own clock and is not used (`.own_clock`).

**Where the deployed code writes the authority state.** The verified source of the wallet and
of the token is held under `data/authority/tron_source/` with its hashes
(`tron.source_closure.wallet.files`, `.token.files`). Compiled with the compiler release its
verification names, in a container without network, it gives runtime code
byte-identical to the deployed code up to the metadata hash (9,165 bytes for the wallet, 14,689
for the token) (`.compilation`; the token's deployed code carries a further 256 bytes, which are
the end of its creation code). The metadata hash covers source paths and settings and is not
executed. In that source,
12 statements write the wallet's owner list, owner mapping or threshold: 3 in the constructor
and 9 in functions that only the wallet itself may call and that always log `OwnerAddition`,
`OwnerRemoval` or `RequirementChange` (`.wallet.writes`: state, function, file, line, guards,
events). The token's `owner` is written by the constructor and by `transferOwnership`, which is
`onlyOwner` and logs `OwnershipTransferred`; its `deprecated` flag by the constructor, to false,
and with the forwarding address by `deprecate`, which is `onlyOwner` and logs `Deprecate`; its
blacklist by `addBlackList` and `removeBlackList`, both `onlyOwner` (`.token.writes`). The only
writes that log no event are those of the two constructors, and the creation transactions cover
them (`.writes_without_an_event`). Neither runtime code contains `DELEGATECALL`, `CALLCODE`,
`SELFDESTRUCT`, `CREATE` or `CREATE2` (`.opcodes`), and the runtime code at head is contained in
the creation code. So in
the deployed code the owner set, the threshold, the token owner and the forwarding flag change
only through functions that log the governance events, and the configuration at a block is the
creation values updated by those events up to it. What remains is that the event index returns
every such event, which the checks above and the two state reads address
(`tron.source_closure.remaining_dependency`).

The derived owners and threshold are also the ones the wallet's own ledger shows in use up to
that block (`tron.reconstruction.observed_behaviour`, rule in `.rule`), over two ranges
(`.ranges.last_executed`, `.ranges.since_last_governance_event`). In each, every address that
submitted, confirmed or revoked is a derived owner (`.actors`,
`.actors_outside_derived_owner_set`), and each such signer is the sender of the transaction that
logged the event in the second indexer's transaction list (`.signer_is_transaction_sender` of
`.signer_actions`). Every executed proposal executed with exactly the derived threshold of
confirmations standing (`.confirmations_standing_at_execution`, `.executed_at_threshold`,
`.executed_below_threshold`, `.executed_above_threshold`), including those executed after a
failed execution (`.executed_after_a_failed_execution`). For every executed `addBlackList`
proposal the token's `AddedBlackList` event for the proposed address is in the wallet's execution
transaction (`.add_blacklist.executed`, `.token_event_in_execution_transaction`), the last of
them in the reconstruction block itself (`.add_blacklist.last`). This is behaviour consistent
with the derived configuration, not a read of it: the ledger shows which owners acted and at
what count executions happened, not the stored owner list or threshold.

Pipeline: `scripts/survey_issuers.py` (four modes: token survey, `--aux`, `--windows`, `--tron`).
Machine-readable outputs: `results/cross_issuer_survey.json`, `results/cross_issuer_aux.json`,
`results/cross_issuer_windows.json`, `results/cross_issuer_tron.json`,
`results/authority_pinned_reads.json`, event censuses in `results/logs/<KEY>_<Event>.csv`.

---

## 0. The finding in one paragraph

In this sample, the variable that goes with an observable enforcement window is **not** whether the
freeze is protected by a quorum. It is whether the deployed approval workflow **writes
intermediate approval state to public storage in a transaction that precedes the transaction
effecting the freeze**. Tether's owner is a 2017-era ConsenSys `MultiSigWallet`, which stores
every proposal and every confirmation on chain; that design, not the existence of
a quorum, is what makes its window public and measurable. Four other gates in this sample
put a k-of-n quorum in front of a freeze function and leave **no** observable window: their
wallets take the signatures as calldata of one completed transaction. One example is First
Digital USD: a **4-of-6 Gnosis Safe** that has
executed **2,175** transactions and written **zero** on-chain approval records; none of those
transactions is a recorded freeze (§3).

---

## 1. Method

For each token address:

1. `contract/getsourcecode`; the EIP-1967 implementation slot
   (`0x360894…bbc`), admin slot (`0xb53127…6103`), beacon slot, and the legacy ZeppelinOS slots
   (`keccak256("org.zeppelinos.proxy.implementation")` = `0x7050c9e0…f8c3`, and the matching
   admin slot) are read directly with `eth_getStorageAt`, so proxy resolution does not depend on
   Etherscan's own proxy flag. Implementation source is then fetched and scanned.
2. Every function declaration in the verified source whose name matches a freeze/confiscation
   vocabulary is captured verbatim from `function` to the opening brace — that string is what is
   quoted below, including the access modifier. Bodies are captured for confiscation functions so
   the prior-freeze guard can be read rather than assumed.
3. Every zero-argument `view` function in the live ABI returning an `address` is called through
   `eth_call`, which enumerates role holders without guessing names.
4. OpenZeppelin `AccessControl` roles are resolved two ways: `getRoleMember` where the enumerable
   extension is deployed, otherwise by replaying the full `RoleGranted` / `RoleRevoked` log
   history net of revocations. Roles declared in a library have no getter (PAXG's
   `Roles.ASSET_PROTECTION_ROLE`); those are matched by `keccak256` of the conventional name
   (`ASSET_PROTECTION_ROLE` = `0xe3e4f9d7569515307c0cdec302af069a93c9e33f325269bac70e6e22465a9796`)
   against the role hashes that actually appear in the grant log.
5. Each role holder is classified by `eth_getCode` (EOA iff empty) and by probing
   `required()`/`getOwners()` (ConsenSys `MultiSigWallet`), `getThreshold()`/`VERSION()` (Safe),
   `threshold()`/`ownersArr(uint256)` (SimpleMultiSig), `getMinDelay()` (OZ `TimelockController`).
6. For each gate contract, the **full log history of both its pre-execution and its execution
   events** is counted. An absence is therefore a measured absence of the monitored events, not
   an inference; it does not exclude notice given off the ledger.
7. For each issuer that has ever frozen an address, every freeze event is fetched and the
   transaction that carried it is resolved with `eth_getTransactionByHash`, giving the actual
   `to` and `from` of the freeze transaction. Every freeze transaction of every issuer is
   resolved; none is sampled.

Percentiles use linear interpolation (numpy convention), so an even-*n* median is the mean of the
two central order statistics. USDT-Ethereum no longer needs that caveat: with the pairing
corrected to *n* = 3,109 the count is odd and the median 14,184 s is an order statistic outright.
It read 14,106 s while *n* was 3,102, which was the interpolated mean of the two central values
of a series that was seven freezes short — see the page-boundary note in §7.

---

## 2. The freeze primitive as deployed

Function text and modifiers are quoted verbatim from the verified source of the implementation
actually being delegated to.

| Issuer | Token address | Implementation | Freeze function, quoted from deployed source | Role holder | Holder type (`eth_getCode`) |
|---|---|---|---|---|---|
| **USDT** (Ethereum) | `0xdAC17F958D2ee523a2206206994597C13D831ec7` | none (not a proxy), `TetherToken` | `function addBlackList (address _evilUser) public onlyOwner` | `owner()` = `0xc6cde7c39eb2f0f0095f41570af89efc2c1ea828` | `MultiSigWallet`, `required()` = **3**, `getOwners()` = **6** |
| **USDT** (Tron) | `TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t` | none | `addBlackList` `onlyOwner` (same contract family) | `owner()` = `TBPxhVAsuzoFnKyXtc1o2UySEydPHgATto` | `MultiSigWallet`, `required()` = **2**, 3 signers |
| **USDC** | `0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48` | `0x43506849D7C04F9138D1A2050bbF3A0c054402dd` `FiatTokenV2_2` | `function blacklist(address _account) external onlyBlacklister` (`Blacklistable.sol:71`) | `blacklister()` = `0x0a06be16275b95a7d2567fbdae118b36c7da78f9` | **EOA** (code size 0) |
| **EURC** | `0x1aBaEA1f7C830bD89Acc67eC4af516284b1bC33c` | `0x43506849D7C04F9138D1A2050bbF3A0c054402dd` (same bytecode as USDC) | `function blacklist(address _account) external onlyBlacklister` | `blacklister()` = `0x601c97ed567253bf09a51998d53c5aa73290bd73` | **EOA** (code size 0) |
| **PYUSD** | `0x6c3ea9036406852006290770BEdFcAbA0e23A0e8` | `0x8c35caa5fd5bdc64b6b11344ad57594a3676256a` `PYUSD` | `function freeze(address addr) public onlyRole(ASSET_PROTECTION_ROLE)` (`PaxosTokenV2.sol:292`); also `freezeBatch(address[] calldata addresses)` | `ASSET_PROTECTION_ROLE` = `0x3af3e85f4f97de7ad0f000b724fb77fe5ffc024b` | **EOA** (code size 0) |
| **USDP** | `0x8E870D67F660D95d5be530380D0eC0bd388289E1` | `0xf459ff5ec7d1f371cb34754bda5fe5fce2c9054d` `USDP` | same text, same file/line | `ASSET_PROTECTION_ROLE` = `0x3af3e85f…24b` | **EOA** |
| **BUSD** (historical) | `0x4Fabb145d64652a948d72533023f6E7A623C7C53` | `0x2a3f1a37c04f82aa274f5353834b2d002db91015` `BUSDImplementation` | `function freeze(address _addr) public onlyAssetProtectionRole` | `assetProtectionRole()` = `0x3af3e85f…24b` | **EOA** |
| **PAXG** (gold, not a stablecoin) | `0x45804880De22913dAFE09f4980848ECE6EcbAf78` | `0x7da4c5d9eca180a03765a6d27196f2a0380fa543` `PAXG` | `function freeze(address addr) public onlyRole(Roles.ASSET_PROTECTION_ROLE)` (`TokenAdminFacet.sol:85`) | `ASSET_PROTECTION_ROLE` = `0x3af3e85f…24b` | **EOA** |
| **TUSD** | `0x0000000000085d4780B73119b644AE5ecd22b376` | `0xdbc97a631c2fee80417d5d69f32b198c8c39c27e` `TrueUSD` | `function setBlacklisted(address account, bool _isBlacklisted) external override onlyOwner` | `owner()` = `TokenControllerV3` `0x0000000000075EFBeE23fe2de1bd0b7690883cc9`, whose `function addBlacklist(address _evilUser) external onlyBlacklistAdminOrOwner` is owned by Safe `0x93fde11c8107127a80ce95100df611790e4413c9` | **Gnosis Safe**, `getThreshold()` = **2**, `getOwners()` = **3** |
| **FDUSD** | `0xc5f0f7b66764F6ec8C8Dff7BA683102295E16409` | `0xa6b2c3d2910246fb0adb02e5f6b39e29026e6d50` `StablecoinV2` | `function freeze(address account) external onlyOwner` (`Stablecoin.sol:62`) | `owner()` = `0xfa771871d3d5c85e156d3d379e2ff7699c4d6a66` | **Gnosis Safe**, `getThreshold()` = **4**, `getOwners()` = **6** |
| **RLUSD** | `0x8292Bb45bf1Ee4d140127049757C2E0fF06317eD` | `0x9747a0d261c2d56eb93f542068e5d1e23170fa9e` `StablecoinUpgradeableV2` | `function pauseAccounts(address[] calldata accounts) public virtual override(StablecoinUpgradeable) onlyRole(PAUSER_ROLE)` | `PAUSER_ROLE` = `0x83f7f1c6a1547afe2841943f428cf6ff28541fa9` | **Ripple `MultiSign`**, `quorum()` = **2** (weighted), `signers()` = **22** |
| **USDY** (yield note, not a stablecoin) | `0x96F6eF951840721AdBF46Ac996b59E0235CB985C` | `0xea0f7eebdc2ae40edfe33bf03d332f8a7f617528` `USDY` | delegated: `blocklist()` = `0xd8c8174691D936e2c80114eC449037B13421B0a8`, `function addToBlocklist(address[] calldata accounts) external onlyOwner` (`Blocklist.sol:43`) | Blocklist `owner()` = `0x99ca4f54f6bb1c36c662e7c404f517d150fd1173` | **Gnosis Safe**, `getThreshold()` = **1**, `getOwners()` = **2** |
| **GUSD** | `0x056Fd409E1d7A124BD7017459dFEa2F387b6d5Cd` `ERC20Proxy` | `erc20Impl()` = `0x6704Ba24B8640BCcEe6BF2fd276a6a1b8EDf4Ade` `ERC20Impl` | **none found** — the vocabulary scan of both contracts finds no freeze or blacklist function | — | — |
| **WBTC** (wrapped BTC, not a stablecoin) | `0x2260FAC5E5542a773Aa44fBCfeDf7C193bc2C599` | none, `WBTC` | **no per-address freeze found**; only `function pause() public onlyOwner whenNotPaused` (global) | `owner()` = `Controller` `0xca06411bd7a7296d7dBdd0050DFc846E95fEBEB7`, whose `owner()` = `0x972eed35781f09987a5c40f761f6a24623c570de` | **`MultiSigWalletWithDailyLimit`**, `required()` = **6**, `getOwners()` = **10** |
| **USDe** | `0x4c9EDD5852cd905f086C759E8383e09bff1E68B3` | none, `USDe` | **none found** — the vocabulary scan finds no freeze, blacklist or seizure function | `owner()` = `0xe8DC0FAB349Ea169283C48CcFD09d797E6dB7C94` | **OZ `TimelockController`**, `getMinDelay()` = 86,400 s |
| **DAI** | `0x6B175474E89094C44Da98b954EedeAC495271d0F` | none, `Dai` | **none found** by the vocabulary scan; ward-based authorisation was not resolved | no `owner()`/admin resolvable | — |

Notes on the table. `0x3af3e85f4f97de7ad0f000b724fb77fe5ffc024b` is a **single EOA holding the
asset-protection role of four separate assets** (PYUSD, USDP, PAXG, BUSD), and USDC and EURC
delegate to the **same implementation contract address**. The deployments are therefore not
independent observations. Which organisation controls each of these accounts is not established
by the reads: organisational attribution is unresolved for all 13 evidence-bearing transfer cells
(`summary.transfer_organization_attribution` in `results/coalition_audit.json`).

---

## 3. Does the approval workflow leave an on-chain trace before the effect?

For every gate contract the complete log history of its pre-execution
and execution events was counted.

| Gate contract | Family | Threshold | Pre-execution records on chain | Executions | Advance notice? |
|---|---|---|---|---|---|
| Tether `MultiSigWallet` `0xC6CDE7…Ea828` (USDT-ETH) | on-chain proposal ledger | 3 of 6 | **22,082** = 5,693 `Submission` + 16,389 `Confirmation` | 5,338 `Execution` | **yes** |
| Tether `MultiSigWallet` `TBPxhVAsuzoFnKyXtc1o2UySEydPHgATto` (USDT-Tron) | on-chain proposal ledger | 2 of 3 | 10,776 proposals stored (`transactionCount()` in the unpinned capture); 10,756 `Submission` / 21,391 `Confirmation` per `data/tron_multisig_events.csv` | 10,631 `Execution` | **yes** |
| WBTC Controller owner `0x972eed…70de` | on-chain proposal ledger | 6 of 10 | **23** = 4 `Submission` + 19 `Confirmation` | 3 `Execution` | **yes** (but gates a global pause that has no `Pause` log) |
| **FDUSD owner Safe `0xfa7718…6a66`** | **Safe, off-chain signature aggregation** | **4 of 6** | **0** `ApproveHash` | **2,175** `ExecutionSuccess` | **no** |
| TrueUSD controller owner Safe `0x93fde1…13c9` | Safe, off-chain aggregation | 2 of 3 | **0** `ApproveHash` | 42 `ExecutionSuccess` | **no** |
| Ondo Blocklist owner Safe `0x99ca4f…1173` | Safe, off-chain aggregation | 1 of 2 | **0** `ApproveHash` | 8 `ExecutionSuccess` | **no** |
| Ripple `MultiSign` `0x83f7f1…3fa9` (RLUSD) | EIP-712, off-chain aggregation | quorum 2, 22 weighted signers | **0** — the ABI declares no pre-execution event at all | 61 `DestinationCalled` | **no** |
| Paxos `SimpleMultiSig` `0x0644Bd…5D33` | off-chain aggregation | 3 of 20 | **0** — **the contract emits no events whatsoever** | n/a (no event) | **no** |
| PAXG `TimelockController` `0x6d8B8f…3acC` | timelock | `getMinDelay()` = 86,400 s | 2 `CallScheduled` | 2 `CallExecuted` | **yes** (upgrade/roles, **not** freeze) |
| Ethena `TimelockController` `0xe8DC0F…7C94` | timelock | `getMinDelay()` = 86,400 s | 136 `CallScheduled` | 102 `CallExecuted` | **yes** (no freeze primitive was found for it to gate) |
| Gemini `ERC20Proxy` `0x056Fd4…d5Cd` | on-chain request/confirm | custodian confirms | 13 = 3 `ImplChangeRequested` + 10 `CustodianChangeRequested` | 3 = 1 `ImplChangeConfirmed` + 2 `CustodianChangeConfirmed` | **yes** (implementation swap, the only control path recorded for GUSD) |

**Why the off-chain gates produce no window, from source.** Signatures arrive as function
arguments, and the wallets keep no pending-approval state. Declarations below are captured in
`results/cross_issuer_aux.json` (`governance_functions`, `state_declarations`).

- Paxos `SimpleMultiSig`:
  `function execute(uint8[] sigV, bytes32[] sigR, bytes32[] sigS, address destination, uint value, bytes data, address executor, uint gasLimit) public`.
  Its entire declared storage is `uint public nonce;` — the source comment on that line reads
  `// (only) mutable state` — plus the immutable `threshold`, `isOwner`, `ownersArr`. There is no
  proposal map and the contract declares no events at all.
- Ripple `MultiSign`:
  `function execute( uint8[] memory sigV, bytes32[] memory sigR, bytes32[] memory sigS, address executor, address destination, uint256 gasLimit, bytes calldata data ) external`.
  Storage: `uint256 public quorum;`, `uint256 public nonce;`, `mapping (address => bool) private isSigner;`,
  `mapping (address => uint8) private weights;`. No proposal map. Its only events are
  `DestinationCalled` (at execution) and `SignersChanged`.
- Gnosis Safe is the interesting case, because it **could**: the deployed singleton declares
  `function approveHash(bytes32 hashToApprove) external` and
  `mapping(address => mapping(bytes32 => uint256)) public approvedHashes;`, an on-chain approval
  path that emits `ApproveHash`. Signatures may instead be passed in the `bytes signatures`
  argument of `execTransaction`. All three Safes in this sample have used the on-chain path
  **zero** times across **2,225** executions. The absence of notice here follows from how these
  Safes were used, not from a limit of the contract.

**Why Tether's does.** `MultiSigWallet` declares
`mapping (uint => Transaction) public transactions;` and
`mapping (uint => mapping (address => bool)) public confirmations;`, with
`submitTransaction`, `confirmTransaction`, `revokeConfirmation` and `executeTransaction` as four
separate external entry points. The pending order is public state, readable by anyone, from the
moment of submission. The WBTC controller's owner is the same design
(`MultiSigWalletWithDailyLimit`, identical proposal and confirmation maps).

### The freeze transaction itself

Resolved from `eth_getTransactionByHash` for every freeze transaction of every issuer
(`results/cross_issuer_windows.json`, `freeze_transaction_shape`). A row exists for every
surveyed Ethereum deployment whose per-address freeze event has at least one log up to the
census block, whether the token logs it or a registry the token consults does (USDY); an event
that carries an array counts one freeze per address
(`results/contribution_summary.json`, `workflow.freeze_population`).

| Issuer | Freeze events | Transactions | Max targets in one tx | Where the freeze tx was sent | Distinct senders | Coverage |
|---|---|---|---|---|---|---|
| USDT | 3,109 `AddedBlackList` | 3,109 | 1 | **3,109/3,109 → the MultiSigWallet**, none direct to the token | 6 | 2017-11-28 … 2026-09-08 (census) |
| USDC | 866 `Blacklisted` | 866 | 1 | 866/866 → **direct to the token** | 3 | 2020-06-16 … 2026-09-09 (census) |
| EURC | 604 `Blacklisted` | 604 | 1 | 604/604 → **direct to the token** | 3 | 2022-06-28 … 2026-09-09 (census) |
| PYUSD | 144 `FreezeAddress` | 45 | 51 | 32 direct to the token, 13 via Paxos `SimpleMultiSig` | 3 | 2024-11-11 … 2026-08-21 (census) |
| USDP | 78 `FreezeAddress` | 17 | 51 | 15 direct, 2 via `SimpleMultiSig` | 2 | 2025-02-28 … 2026-08-21 (census) |
| BUSD | 246 `AddressFrozen` | 246 | 1 | 218 via `SimpleMultiSig`, 28 direct | 4 | 2020-04-06 … 2026-08-21 (census) |
| PAXG | 7 `FreezeAddress` | 7 | 1 | 7 direct from the AP EOA | 1 | 2026-07-16 … 2026-08-21 (census) |
| TUSD | 6 `Blacklisted` | 6 | 1 | 4 via the 2-of-3 Safe, 2 direct to the controller | 2 | 2023-07-07 … 2024-09-12 (census) |
| RLUSD | 213 `AccountPaused` | 23 | 151 | 23/23 via Ripple `MultiSign` | 2 | 2024-08-09 … 2026-08-27 (census) |
| USDY | 106 addresses in 13 `BlockedAddressesAdded` logs | 13 | 93 | none direct to the `Blocklist` registry. By owner period of the registry (`freeze_registry_owners[key=USDY].periods`): 6 while the Safe `0x1a694a09…3ad7` owned it (5 sent to that Safe, 1 to `0x40a2accb…130d`), 6 to the Safe `0xae8224d6…5416` while it owned it, 1 to the Safe `0x99ca4f54…1173` that owns it at the read block. Thresholds read at the read block: 4 of 7, 2 of 6, 1 of 2; they are not reads at the time of each period | 4 | 2023-09-21 … 2026-05-15 (census); 6 `BlockedAddressesRemoved` logs |
| FDUSD | **0** `Freeze` | 0 | — | no freeze recorded on Ethereum. The deployed `freeze` emits `Freeze` (`src/Stablecoin.sol:64`) and no `Freeze` log exists up to the census block, so no freeze through that function is recorded (`workflow.freeze_population.freeze_event_without_a_log`); an earlier implementation of the proxy that logged differently is not covered | — | — |
| WBTC | **0** `Pause` | 0 | — | no `Pause` log up to the census block; `pause` is global, not per address | — | — |
| GUSD / USDe / DAI | no event of the freeze vocabulary in the interface | — | — | — | — | — |

Every deployment other than USDT applies the freeze inside a **single transaction**: the log that
records the restriction and the transaction that authorises it are the same state transition.
For USDT the authorising transaction is a `submitTransaction` that happened earlier, at a
separately observable time.

---

## 4. Measured windows, only where a pre-execution record exists

| Gate / issuer | Definition | n | median | p25 | p75 | p90 | max | same block |
|---|---|---|---|---|---|---|---|---|
| **USDT Ethereum, freezes** | `Submission` → `Execution` of the proposal that carries the `AddedBlackList` | **3,109** | **14,184 s = 3.94 h** | 3,120 s (52 min) | 62,616 s (17.4 h) | 1,288,553 s = **357.9 h = 14.9 d** | 58,572,252 s = 677.9 d | **3.83 %** |
| **USDT Tron, freezes** | same | **8,273** | **4,878 s = 1.35 h** | 651 s (10.9 min) | 25,041 s (7.0 h) | 130,127 s = **36.1 h** | 5,034,426 s = 58.3 d | under 60 s: 1.80 % |
| Tether Ethereum wallet, all proposal types | `Submission` → `Execution` | 5,338 | 21,222 s = 5.90 h | — | — | 1,981,101 s = 22.9 d | 677.9 d | 2.45 % |
| WBTC Controller owner, 6-of-10 | `Submission` → `Execution` | **3** | 1,958,688 s = 22.7 d | — | — | — | 1,959,012 s = 22.7 d | 0 % |
| PAXG timelock (upgrades) | `CallScheduled` → `CallExecuted` | **2** | 88,428 s = 24.6 h | — | — | — | 88,440 s | 0 % |
| Ethena timelock (USDe owner ops) | `CallScheduled` → `CallExecuted` | **102** | 168,036 s = 46.7 h | — | — | 627,120 s = 7.3 d | 694,464 s = 8.0 d | 0 % |
| Gemini implementation swap | `ImplChangeRequested` → `ImplChangeConfirmed` | **1** | **0 s (same block)** | — | — | — | 0 s | 100 % |
| Gemini custodian swap | `CustodianChangeRequested` → `CustodianChangeConfirmed` | **2** | 1,084,518 s | — | — | — | 2,169,036 s = 25.1 d | 50 % |

Share over 24 h: USDT Ethereum **21.68 %**, USDT Tron **14.31 %**. Share under 60 s: 3.86 % and
1.80 %. These USDT figures reproduce the project's published window series (`results/outputs.json`)
and are **not** a first measurement — BitOK and the BlockSec tracker published the USDT window
first; the contribution here is the cross-issuer comparison, not the USDT series.

For the 10 deployments whose freeze gate writes no pre-execution record
(`results/coalition_audit.json`, `gate_workflows.counts`), the window is not "short" — it is
**undefined**: there is no earlier public event from which to measure. The correct table entry is
"—", not "0 s". A zero would assert that the approval happened at execution time, which the chain
cannot show; any approval that preceded the transaction happened off the ledger, where the logs
do not show it.

**The one class with a guaranteed floor is the timelock**, and it is empirically respected:
Ethena's 102 executed operations have a minimum delay of **86,628 s** against a declared
`getMinDelay()` of 86,400 s, and PAXG's two are 88,416 s and 88,440 s. Not one operation
undershot the floor.

---

## 5. Confiscation, and whether it is gated on prior freezing

| Issuer | Confiscation primitive, quoted | Gate on prior freeze (from the deployed body) | Uses |
|---|---|---|---|
| USDT | `function destroyBlackFunds (address _blackListedUser) public onlyOwner` | **yes** — `require(isBlackListed[_blackListedUser]);` | 1,276 events |
| TUSD | `function destroyBlackFunds(address _blackListedUser) external override onlyOwner` | **yes** — `require(isBlacklisted[_blackListedUser]);` | 2 events |
| PYUSD / USDP | `function wipeFrozenAddress(address addr) public onlyRole(ASSET_PROTECTION_ROLE)` | **yes** — `if (!_isAddrFrozen(addr)) revert AddressNotFrozen();` | 1 each |
| BUSD | `function wipeFrozenAddress(address _addr) public onlyAssetProtectionRole` | **yes** — `require(frozen[_addr], "address is not frozen");` | 1 |
| PAXG | `function wipeFrozenAddress(address addr) external onlyRole(Roles.ASSET_PROTECTION_ROLE)` | **yes** — `if (!_isFrozen(addr)) revert AddressNotFrozen();` | 10 |
| **RLUSD** | `function clawback(address from, uint256 value) public virtual onlyRole(CLAWBACKER_ROLE)` | **no** — the entire body is `{ _burn(from, value); }` | — |
| USDC, EURC, FDUSD, USDY, GUSD, WBTC, USDe, DAI | none found in the deployed implementation by the vocabulary scan | — | — |

Of the 7 surveyed functions that destroy the balance of a named address, 6 check in their own
body that the address is frozen; `clawback` of RLUSD does not (`confiscation_guards` in
`results/coalition_audit.json`, each with its source pointer). In those six the freeze is a
public precursor of the destruction as far as the function body shows. For RLUSD the body is
`{ _burn(from, value); }`: it names no paused state, so the body does not require a prior
public freeze. What the inherited `_burn` itself requires is not captured, and the
`CLAWBACKER_ROLE` holder is the same 2-of-22 off-chain-aggregating `MultiSign` that holds
`PAUSER_ROLE`.

---

## 6. The second control channel: upgrade authority

A "no freeze function found" reading of a proxy is incomplete: an implementation replacement may
add one. Whether a given upgrade path permits that was not verified; the audit keeps these as
unverified paths, and the presence of an upgrade mechanism is not counted as a blocking path.

| Issuer | Upgradeable? | Upgrade authority | Type | Advance notice on the upgrade path |
|---|---|---|---|---|
| USDT, USDe, DAI, WBTC | **none found** (implementation == token; the five standard proxy slots read empty, which does not rule out bespoke delegation) | — | — | n/a |
| USDC | yes | admin slot = `0x807a96288a1a408dbc13de2b1d087d10356395d2` | **EOA** | none |
| EURC | yes | admin slot = `0x9ed85723c5c55b746eb2c4b7e2a359b2091b8fe7` | **EOA** | none |
| PYUSD, USDP, BUSD | yes | admin slot = `0xc94bcf6e1d8b3558e3b62e743630d50497e3851c` (shared) | **EOA** | none |
| PAXG | yes | admin slot = `0x4a515afe11581fd87ba90d6459dc93db6591f5e3` | **`TimelockController`**, 86,400 s floor | **yes** |
| FDUSD | yes | `ProxyAdmin` `0xbb812b97…5957`, owned by the same **4-of-6 Safe** | Safe | none |
| USDY | yes | `ProxyAdmin` `0x3ed61633…c19`, owned by `0x1a694a09…3ad7` | contract | none measured |
| RLUSD | yes (UUPS) | `UPGRADER_ROLE` = `MultiSign` `0x863c8754…ce6c` | quorum **7 of 11**, off-chain aggregation | none |
| GUSD | yes, by a bespoke path | `requestImplChange` (anyone) then `confirmImplChange(bytes32) onlyCustodian` | custodian `0xb983ed57…e421` (unverified contract) | **yes**, but no delay floor |

Two observations. First, **no confiscation function was found in USDC's current implementation**,
and its admin slot holds a single EOA; that this account could install an implementation with
one was not verified. Second, **PAXG shows a within-token contrast**: its freeze role is a single
account acting in one transaction, while its admin slot is a timelock with a one-day floor.

**GUSD footnote.** `ERC20Impl` also exposes
`function enableSweep(uint8[] _vs, bytes32[] _rs, bytes32[] _ss, address _to) public onlySweeper`
and `replaySweep(address[] _froms, address _to) public onlySweeper`, a mass-transfer capability.
It is not a freeze: it consumes holder signatures (`_vs`/`_rs`/`_ss`) and so is not unilateral.
No unilateral per-address control primitive was found in GUSD's active implementation.

---

## 6b. Mechanism classification, all sixteen deployments

| Class | Definition | Issuers | Window |
|---|---|---|---|
| **On-chain proposal accumulation** | authorisation state written in transaction *t*, effect in transaction *t'* > *t*, both public | **USDT Ethereum** (3-of-6), **USDT Tron** (2-of-3); **WBTC** global pause (6-of-10, no `Pause` log) | observable, unbounded: 3.94 h / 1.35 h medians, 14.9 d / 1.5 d p90 |
| **On-chain request/confirm** | pending record, no quorum, no delay floor | **GUSD** (implementation swap, custodian confirms) | observable but may be 0 s — the one impl swap was same-block |
| **Timelock** | pending record with an enforced minimum delay | **PAXG** upgrade path, **USDe** owner ops | observable and bounded below: min 88,416 s / 86,628 s against an 86,400 s floor |
| **Off-chain signature aggregation** | k-of-n quorum, signatures are calldata, one transaction | **FDUSD** (4-of-6 Safe), **TUSD** (2-of-3 Safe), **USDY** (1-of-2 Safe), **RLUSD** (2-of-22 weighted), **BUSD/PYUSD/USDP** historically (3-of-20 SimpleMultiSig) | **none** — undefined, not zero |
| **Single role, immediate** | one EOA, one transaction | **USDC**, **EURC**, **PYUSD**, **USDP**, **BUSD**, **PAXG** (freeze path) | **none** |
| **No transfer-blocking path found; a redemption gate recorded** | the bounded search (function vocabulary, five standard proxy slots) found no blocking path in the token contract; a redemption gate is recorded in the minting contract | **USDe** | **none** observed at the token; the recorded redemption controls are atomic (`disableMintRedeem`) or 24 h-timelocked (`removeWhitelistedBenefactor`) |
| **No transfer-blocking path found** | the same bounded search found no freeze, blacklist or seizure function and no standard upgrade slot; ward-based authorisation was not resolved | **DAI** | n/a |

PYUSD, USDP and BUSD appear twice because their freeze history spans both an off-chain-aggregating
multisig and the current single EOA; both configurations are atomic, so the *window* class is
unchanged. PAXG appears twice because its freeze path and its upgrade path are governed
differently. WBTC appears in the first class on the strength of its gate's architecture, with the
caveat that the primitive it gates has no `Pause` log and is a global pause rather than a
targeted freeze. The last two rows are bounded negative searches, not proofs of absence.

### 6c. USDe: a recorded redemption gate, and no transfer-blocking path found

This is the one deployment in the survey for which an on-chain read records a control on
redemption while the search found no control on transfer. WBTC is not a second instance: a
global pause is recorded for it (§7 exception 5). Captured in
`results/cross_issuer_survey.json` (`USDe`) and `results/cross_issuer_aux.json`
(`USDe-minting`).

**No transfer-blocking path was found in the token contract.** USDe
`0x4c9EDD5852cd905f086C759E8383e09bff1E68B3`. For 2 deployments, USDe and DAI, the search found
no transfer-blocking path; these are bounded negative searches, not proofs of absence
(`transfer.status` = `not_found`, `absence_proved` = false in `results/coalition_audit.json`).
The privileged functions the vocabulary scan returned, with bodies quoted from the deployed
source:

| Function, as declared | Body | Can it deprive a holder? |
|---|---|---|
| `function setMinter(address newMinter) external onlyOwner` | `{ emit MinterUpdated(newMinter, minter); minter = newMinter; }` | no — reassigns a pointer |
| `function mint(address to, uint256 amount) external` | `{ if (msg.sender != minter) revert OnlyMinter(); _mint(to, amount); }` | no — supply-increasing only |
| `function burn(uint256 amount) public virtual` | `{ _burn(_msgSender(), amount); }` | no — caller's own balance |
| `function burnFrom(address account, uint256 amount) public virtual` | `{ _spendAllowance(account, _msgSender(), amount); _burn(account, amount); }` | no — allowance-gated, so holder-authorised |

The scan returned no pause, blacklist, transfer hook or seizure function; `freeze_functions` is
empty for this record. The scan matches a fixed vocabulary of names and does not trace inherited
or internal routines. Ownership cannot be dropped:
`function renounceOwnership() public view override onlyOwner` has the body
`{ revert CantRenounceOwnership(); }`.

**No standard upgrade slot is set.** "No depriving function found" is weaker than "no depriving
function reachable", and the reads below narrow the gap without closing it
(`upgrade_inspection.blocking_upgrade_absence_proved` = false). All five proxy slots were read
directly and returned the zero word — recorded raw in the artefact as `proxy_slot_reads`, with
`all_proxy_slots_read_empty: true`, so an empty read is distinguishable from a failed one:

```
eip1967.proxy.implementation         0x0000…0000
eip1967.proxy.admin                  0x0000…0000
eip1967.proxy.beacon                 0x0000…0000
org.zeppelinos.proxy.implementation  0x0000…0000
org.zeppelinos.proxy.admin           0x0000…0000
```

`implementation_used` equals the token address. No standard proxy slot is set, so the owner — the
Ethena `TimelockController` `0xe8DC0FAB349Ea169283C48CcFD09d797E6dB7C94`, `getMinDelay()` =
86,400 s — has no standard upgrade path by which to replace the code; delegation through
bespoke storage is not excluded by these reads. The same five slot reads on `EthenaMinting`
also return the zero word.

**A redemption gate is recorded.** `EthenaMinting`
`0xe3490297a08d6fc8DA46EDb7B6142E4F461b62D3`, quoted from deployed source:

| Function, as declared | Effect |
|---|---|
| `function redeem(Order calldata order, Signature calldata signature) external override nonReentrant onlyRole(REDEEMER_ROLE) ...` | primary redemption is role-gated and benefactor-whitelisted |
| `function disableMintRedeem() external onlyRole(GATEKEEPER_ROLE)` | unilateral global kill switch on redemption |
| `function removeWhitelistedBenefactor(address benefactor) external onlyRole(DEFAULT_ADMIN_ROLE)` | **per-address** refusal |
| `function addWhitelistedBenefactor(address benefactor) public onlyRole(DEFAULT_ADMIN_ROLE)` | admission to the redemption channel |

Live role membership, replayed from `RoleGranted` / `RoleRevoked` net of revocations:

| Role | Members | Composition |
|---|---|---|
| `GATEKEEPER_ROLE` | **4** | all EOAs — the global kill switch is atomic and single-signature |
| `DEFAULT_ADMIN_ROLE` | **2** | one EOA `0x8de54b1c…8fae` plus the 86,400 s `EthenaTimelockController` |
| `REDEEMER_ROLE` | 20 | — |
| `MINTER_ROLE` | 20 | — |
| `COLLATERAL_MANAGER_ROLE` | 1 | — |

So the recorded refusal controls are stratified: the **global** one is immediate and needs one
signature, while the **per-address** one is reachable either atomically through an EOA or
observably through a one-day timelock. Neither route goes through the token contract.

**Two limits on what this instance shows.** First, primary redemption was never available to
ordinary holders — benefactors are whitelisted counterparties — so if exit includes
secondary-market sale, refusal removes the arbitrage that holds the peg rather than directly
depriving a retail holder. Whether that counts as deprivation is a definitional choice about the
exit criterion and should be made explicitly, not inherited. Second, USDe's settlement base is
delta-hedged collateral held at custodians, not an unfreezable native asset, so no claim of a
*strict* increase in control over the base is made here.

---

## 7. The regularity, stated precisely

> **R.** Among the gates surveyed, an enforcement window is observable for a control action
> exactly where the deployed authorisation workflow commits intermediate approval state to
> public storage in a transaction strictly preceding the transaction that effects the action.
> Within this sample, quorum size does not separate the two groups.

Evidence, across the sixteen deployments:

- **Sufficiency direction.** Every gate that writes a pending record has a measurable window:
  Tether Ethereum (n = 3,109 freezes), Tether Tron (n = 8,273 freezes), the WBTC controller owner
  (n = 3 proposals), the PAXG timelock (n = 2), the Ethena timelock (n = 102), the Gemini
  request/confirm path (n = 3): 6 of 6. Only the two Tether wallets gate a per-address freeze;
  the other four gate a global pause, an upgrade, minter administration and an implementation
  swap (`results/coalition_audit.json`, `gate_workflows.other_gates_with_pending_record`).
- **Necessity direction.** Every deployment whose freeze gate writes nothing has no measurable
  window: USDC, EURC, PYUSD, USDP, BUSD, PAXG, TUSD, FDUSD, RLUSD, USDY (10 of 10), covering
  2,164 per-address freeze events in 1,814 transactions, plus 106 addresses blocked in 13 Ondo
  transactions, 2,270 freezes in 1,827 transactions in all. For PAXG this is the freeze path, not
  the timelocked upgrade path.
- **Quorum is not the variable.** Four gates with a quorum of two or more produce no notice at
  all — FDUSD 4-of-6, TUSD 2-of-3, RLUSD 2-of-22, Paxos 3-of-20 — across **2,278 executions with
  0 on-chain approval records** (the Paxos contract logs no event, so it adds none to that
  count; the 1-of-2 Ondo Safe adds 8 more executions without a record). Meanwhile Tether's
  2-of-3 on Tron, the *smallest* quorum among the multi-party gates, produces a 1.35 h median
  window. The largest signer set in the sample (Ripple's 22 signers, weighted quorum 2) writes no
  approval record either.

### Exceptions and qualifications, stated rather than smoothed

1. **A pending record does not guarantee a positive window.** Tether executes in the submission
   block for **3.83 %** of freezes on Ethereum, and Gemini's one implementation change was
   requested and confirmed **in the same block (0 s)**. On-chain proposal storage makes the
   window *observable*; it does not make it *long*. Only a timelock bounds it below, and the two
   timelocks in this sample gate upgrades, not freezes.
2. **Threshold plausibly predicts window length inside the on-chain-proposal class, but the
   sample is two gates.** 3-of-6 (Ethereum, median 3.94 h) is slower than 2-of-3 (Tron, 1.35 h),
   and the 6-of-10 WBTC gate is slower still (median 22.7 d) — but on n = 3 proposals for a
   different primitive. Report the ordering; do not fit a curve to it.
3. **For two deployments the search found no control on transfer, and they differ.** For DAI the
   vocabulary scan found no freeze function, no confiscation function and no resolvable admin;
   its ward-based authorisation was not resolved. For USDe the scan found none in the token and
   no standard upgrade slot (§6c), while a redemption gate is recorded in the minting contract,
   per address or global. Neither result is a proof of absence. The two are kept apart because
   one has a recorded control on redemption and the other has none recorded: merging them into
   a single "no capability" row would conflate transfer control with redemption control.
4. **No freeze primitive was found for GUSD, yet a control path is recorded.** Its
   implementation swap is a two-transaction on-chain protocol, so that gate lands in the
   *observable* class with no blacklist found. Whether a swapped implementation could block
   transfers was not verified; the audit keeps it as an unverified path and the transfer cell
   as unbacked.
5. **WBTC does not fit a mutually exclusive taxonomy.** It has contract-layer transfer control
   (global `pause`, gated by an on-chain-proposal 6-of-10 multisig; 0 `Pause` events up to the
   census block) **and** a custody role (the `Members` contract at
   `0x3e8640574aa764763291ed733672d3a105107ac5` names `custodian()` =
   `0xb0f42d187145911c2ad1755831aded125619bd27`, which gates minting and redemption of the
   underlying BTC as an earlier version of this report described it; that description was not
   verified against the deployed bodies and is an unverified path in the audit).
6. **No FDUSD freeze is recorded on Ethereum.** The deployed `freeze` emits `Freeze` and the
   census holds 0 such logs, so no freeze through the current function is recorded up to the
   census block; a freeze under an earlier implementation that logged differently is not
   covered. Its classification rests on the deployed source and the Safe's 2,175 executions,
   not on freeze behaviour. Its BNB Chain deployment is out of scope here.
7. **The deployments are not independent observations.** One EOA holds the asset-protection
   role of PYUSD, USDP, PAXG and BUSD; USDC and EURC share an implementation address and an
   identical single-EOA workflow. Treating tokens as independent observations overstates the
   effective sample size. How many independent governance regimes the sixteen deployments
   represent is not established: the reads identify accounts, not the organisations that
   control them.
8. **Paxos migrated across classes mid-history.** 218 of 246 BUSD freezes and 13 of 45 PYUSD
   freeze transactions were routed through the 3-of-20 `SimpleMultiSig`; current freezes go
   directly from the EOA. Both configurations are atomic, so the class did not change — but the
   role-holder type did, which is why the table reports the current holder and the transaction
   census separately.

---

## 8. What this does **not** show

- **Not that atomic issuers are faster.** A 4-of-6 Safe may take days to collect signatures. The
  claim is only that this delay is **invisible on chain**, so no third party — including an
  address about to be frozen — can act on it. Invisibility is the finding; speed is not measured
  and cannot be from public data.
- **Not causation.** Nothing here shows that issuers chose `MultiSigWallet` *in order to* publish,
  or Safe *in order to* conceal. Tether's wallet predates Safe's dominance. The regularity is a
  structural implication (a multi-transaction protocol necessarily has an observable intermediate
  state) plus a measured association across sixteen deployments.
- **Not a complete population.** Ethereum mainnet plus one Tron deployment. BNB Chain, Solana,
  Arbitrum and the other L2 deployments of these same issuers are excluded; FDUSD in particular
  is mostly used elsewhere.
- **Not exhaustive on control paths.** The survey follows role pointers named in the ABI and the
  standard proxy slots. A privileged path expressed only in bespoke storage, or in an unverified
  contract, could be missed. GUSD's custodian `0xb983ed57aeaa180bc7a0078ddadf1ea217f2e421` is
  unverified and was classified from its interface only.
- **Small n where stated.** WBTC n = 3, PAXG timelock n = 2, Gemini n = 1 and n = 2. These are
  reported as counts, never as distributions.
- **Destination, not call path.** Transaction-shape figures cover every freeze transaction of
  every issuer. A destination is the `to` address of the outer transaction, so a freeze reached
  through a nested call is attributed to the outermost contract called.

### Independent corroboration of the Ethereum event census

This survey's log census was collected with an independent paginator — it resumes from the last
block seen and de-duplicates on `(tx_hash, log_index)`, rather than resuming from
`last_block + 1`, which silently drops the remainder of any block straddling a page boundary.
It returns **3,109** `AddedBlackList` and **1,276** `DestroyedBlackFunds` events, matching the
published counts in `results/outputs.json`. The concrete instance: block 25,400,387 contains
seven `AddedBlackList` logs, one of which — tx
`0xf7fd67c452899e0815568d2ac8f727758cd4a60f0943c7422a6c531fb98da232`, target
`0x50716fc69c64be50eb122d162ebb65d09835791e` — sits past a page boundary and was absent from the
earlier extract; re-verified by querying blocks 25,400,380–395 directly. A window statistic DID
depend on it, contrary to what this paragraph previously claimed. The paired-window table is
built from the multisig events, and the fetcher that collected those — `scripts/derive_eth_windows.py`
— carried the *same* `last_block + 1` defect, dropping 16 `Submission` and 8 `Execution` logs and
with them seven freezes from the pairing. That target was one of them: it is paired at
`tx_id` 5534 with a 35,724 s window, and its execution sits in block 25,400,387 — the very block
named above. One address was therefore lost twice over, by two instances of one defect in two
fetchers, and the second instance survived the first being fixed. The pairing now reads
**n = 3,109**, every `AddedBlackList` event pairs, and the previously published "99.8 % complete,
7 unmatched" was our paginator rather than a property of the chain.

---

## 9. Reproduction

```bash
# ETHERSCAN_API_KEY and TRONGRID_API_KEY: from the environment, else read from .env.local
python3 scripts/survey_issuers.py                 # tokens  -> results/cross_issuer_survey.json, results/logs/*
python3 scripts/survey_issuers.py --aux           # delegates -> results/cross_issuer_aux.json
python3 scripts/survey_issuers.py --windows       # gates + windows -> results/cross_issuer_windows.json
python3 scripts/survey_issuers.py --tron          # -> results/cross_issuer_tron.json
```

Every mode also rewrites `results/authority_pinned_reads.json`. State reads use the block in
`measured_at_block` unless `--block` is given, and freeze-event censuses stop at the cutoff
already recorded in the survey record unless `--events-to-block` is given. Raw provider responses
are cached under `data/authority/pinned/`; with that cache present each mode replays without the
network, and `--offline` makes an uncached request fail instead of fetching. Deleting
`data/authority/pinned/tron.jsonl.gz` takes a new Tron reading.

Idempotent and resumable: each mode merges per issuer key, so a partial run can be repeated with
`--key`. `data/tx_cache.json` holds the `from` and `to` of every freeze transaction; deleting it
forces those lookups again. Requires `pycryptodome` (keccak) and `base58` (Tron addresses). A
first run without the cache is dominated by the two-endpoint state reads and by the limit of two
keyed requests per second.
