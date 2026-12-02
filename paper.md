# Measuring Stablecoin Enforcement: Authority, Approval Performance and Post-Freeze Outcomes

Text companion generated from [the LaTeX source](latex/main.tex) by `python3 scripts/export_paper.py`; edit the source, not this file. The PDF built from that source is the authority for diagrams, table layout and equation cross-references.

# Abstract

An executed freeze of Tether’s USDT follows its public multisignature proposal by a median of 3.94 hours on Ethereum and 1.35 on Tron (0.55 and 0.19 for 2026 submissions). We match every blacklist, removal and destruction event in BitOK’s study window, all 18 rows of its window statistics and BlockSec’s calendar-year counts of blacklisted addresses; BlockSec’s Tron frozen total exceeds our subtotal by an unexplained 2.8%. In an exploratory evaluation of seven models, a lognormal baseline using the call type known at submission had the highest pooled score on both wallets at nominal scoring bins; the interval of its difference from the best signer-level model includes zero on Ethereum and excludes it on Tron under weekly, not four-week, blocks. The three leading models underpredict freeze completion: within one hour, 45.2% of Ethereum and 65.5% of Tron freeze proposals reached quorum against at most 38.0% and 36.9% predicted. With a proposal pending, 3.9% of Ethereum and 6.1% of Tron freezes had an outgoing transfer; gross outflow was 4.2% of outflow plus frozen balance on Ethereum and 3.9% on Tron (freezes with an exact balance). Of addresses frozen at least a year before the snapshot, 39.3% on Ethereum and 16.1% on Tron had their balance destroyed within a year and 3.6% and 5.2% were released; both differ strongly by freeze year and size. Destruction and release are ledger events, distinct from legal outcomes. Every data table, the data figure and every reported number regenerate from the shipped inputs (Data and Code Availability).

**Keywords:** asset freezing; blockchain; governance; multisignature wallets; reproducibility; stablecoins; survival analysis

# Introduction

The issuer of a fiat-backed stablecoin can freeze the balance held by an address. For Tether’s dollar-pegged token (USDT) on Ethereum and Tron, each freeze is proposed, approved and executed through a multisignature wallet whose transactions are public, so a proposal that names its target is visible on the ledger before it takes effect. This paper answers two research questions about that process. RQ1: once a freeze proposal is public, how long does authorised execution take, how well can it be forecast, and what leaves the named address in the meantime? RQ2: what is the first recorded outcome for a frozen address, and how fast does it arrive? Fig. <a href="#fig:study" data-reference-type="ref" data-reference="fig:study">1</a> shows how the two questions follow one freeze from proposal to outcome.

Both questions bear on oversight. The stablecoin report of the Financial Action Task Force (FATF) examines controls in the stablecoin ecosystem, and the Markets in Crypto-Assets Regulation (MiCA) of the European Union distinguishes issuance, redemption and custody (Financial Action Task Force 2026b; *<span class="nocase">Regulation (EU) 2023/1114 of the European Parliament and of the Council of 31 May 2023 on markets in crypto-assets (MiCA)</span>* 2023). How fast an issuer acts and what follows a freeze have so far been measured only outside the peer-reviewed literature: Wu et al. analyse commitment before execution in a preprint (Wu et al. 2026), BitOK measures the interval between proposal and execution and the transfers inside it (BitOK 2026a), and BlockSec counts the blacklistings of one calendar year (BlockSec 2026). We build on these measurements and reconcile our data with them.

The paper makes three contributions.

1.  *A validated reconstruction.* We reconstruct 5,693 Ethereum and 10,756 Tron wallet proposals with their confirmations and executions, together with the blacklist, removal and destruction events of both chains up to one stated snapshot block per chain. Applied to BitOK’s period under BitOK’s rules, the reconstruction reproduces all 18 published rows of window statistics and matches every blacklist, removal and destruction event one to one; BlockSec’s calendar-year counts of blacklisted addresses and its destroyed amount are reproduced as well (Section <a href="#sec:validation" data-reference-type="ref" data-reference="sec:validation">4.3</a>).

2.  *An answer to RQ1.* An executed freeze follows its public proposal by a median of 3.94 hours on Ethereum and 1.35 hours on Tron, and by 0.55 and 0.19 hours for proposals submitted in 2026. The gaps between approvals depart from a benchmark of independent, memoryless parallel signers. In an exploratory evaluation of seven models, a lognormal baseline using the call type known at submission had the highest pooled score on both wallets; the interval of its difference from the best-scoring signer-level model includes zero on Ethereum and, on Tron, excludes zero with blocks of 7 days and includes it with blocks of 28 days. At the two deadlines evaluated, the three leading models all underpredict how fast freeze proposals complete. While the proposal was pending, 3.9% of Ethereum and 6.1% of Tron freezes had an outgoing transfer, counted from the transfer logs of the token contract; as a share of outflow plus frozen balance, the gross outflow was 4.2% on Ethereum and 3.9% on Tron (Tron freezes with an exact balance; Section <a href="#sec:timing" data-reference-type="ref" data-reference="sec:timing">5</a>).

3.  *An answer to RQ2.* Among addresses frozen at least a year before the snapshot, 39.3% on Ethereum and 16.1% on Tron had their balance destroyed within a year, and 3.6% and 5.2% were released from the blacklist. Outcomes differ strongly between freeze-year cohorts and between freeze sizes. A decomposition assigns about half of the difference in destruction between the two chains to cohort mix and, among the addresses with an exact balance, 22.5% to the mix of freeze sizes (Section <a href="#sec:lifecycle" data-reference-type="ref" data-reference="sec:lifecycle">6</a>).

Before these answers, Section <a href="#sec:setting" data-reference-type="ref" data-reference="sec:setting">3</a> establishes who can freeze and through which workflow; after them, Section <a href="#sec:oversight" data-reference-type="ref" data-reference="sec:oversight">7</a> states what they change for oversight. The Data and Code Availability section lists what the archive contains and gives the command that regenerates every data table, the data figure and every reported number.

<figure id="fig:study" data-latex-placement="!t">
<p><a href="latex/figures/study-map.tex">Editable diagram source; see the PDF for the rendered figure.</a></p>
<figcaption>Study structure. The setting identifies the gate and its workflow; RQ1 follows a freeze proposal from submission to execution and RQ2 follows the frozen address to its first recorded outcome.</figcaption>
</figure>

# Related Work

Stablecoin research covers economic design and technical risks (Mahrous et al. 2025, 2026), reserve backing and redemption (Gorton and Zhang 2023), the regulation of stablecoin risk (Deng and Zhang 2025), and the intermediaries behind wrapped tokens (Caldarelli 2022). A second line concerns who exercises power. A decentralisation label leaves the matter open (Walch 2019; Aramonte et al. 2021), protocol operation and institutional governance differ (Finck 2018; De Filippi and Wright 2018), and upgradeable contracts can change deployed functionality (Salehi et al. 2023). Measurement studies of deployed token contracts find functions reserved for privileged accounts, among them functions that disable the transfers of other holders (Ma et al. 2023; Yanai et al. 2026). We take from this line the practice of naming the operation and its gate before measuring anything.

Studies of transaction censorship measure inclusion delay and the behaviour of builders, relays and validators (Wahrstätter et al. 2024; Heimbach et al. 2023; Boss and Bodó 2025). Economic studies examine how sanctions change the use of a sanctioned protocol (Brownworth et al. 2024) and how sanctions risk enters the reserve choices of central banks (Ferranti 2025). These works concern the consensus layer and market responses; our clock starts at the confirmed proposal in the issuer’s own wallet.

The closest sources are a preprint and two industry reports. In the preprint, Wu et al. reconstruct failed and reverted attempts and separate commitment from execution (Wu et al. 2026). BitOK’s report, published with its data, measures freeze windows, the transfers inside them, and release and destruction totals (BitOK 2026a, 2026b); BlockSec’s gives blacklisting counts and destroyed amounts for one calendar year (BlockSec 2026). We found no peer-reviewed study that measures the proposal-to-execution window, which is why we cite these sources. Section <a href="#sec:validation" data-reference-type="ref" data-reference="sec:validation">4.3</a> reconciles our reconstruction with BitOK at the level of events and compares it with BlockSec’s aggregates. Beyond them we add the standing-quorum history under changing owner sets, unresolved proposals kept as censored observations, out-of-sample forecasts, and competing-risk estimates of the first outcome with intervals and cohorts.

The statistical tools are standard: product-limit estimation (Kaplan and Meier 1958), competing-risk incidence (Aalen and Johansen 1978; Putter et al. 2007), proper scoring rules (Gneiting and Raftery 2007), rolling-origin evaluation (Tashman 2000) and the block bootstrap (Künsch 1989). Recomputing a result from its artefacts and validating it against external measurements are different checks (Olszewski et al. 2025); this paper reports both.

# Setting: Who Can Freeze and Through Which Workflow

## Notation: routes and blocking families

A holder completes an operation such as a token transfer through one or more routes, each a sequence of steps. Let $`\Pi`$ be a finite set of principals, here signing keys, let $`R(a,o)`$ be the nonempty set of valid routes for asset $`a`$ and operation $`o`$, and let $`\beta(s)\subseteq2^\Pi`$ be the upward-closed family of coalitions able to prevent step $`s`$. The blocking family and its minimal elements are
``` math
\begin{equation}
\mathcal B(a,o)=\bigcap_{r\in R(a,o)}\ \bigcup_{s\in r}\beta(s),
\qquad M(a,o)=\operatorname{Min}\mathcal B(a,o),
\label{eq:coalitions}
\end{equation}
```
so a coalition blocks the operation if it can stop at least one step on every valid route, its members acting together; $`\operatorname{Min}`$ takes the inclusion-minimal members of a family. Hence the blockers of a step common to all routes belong to $`\mathcal B(a,o)`$, and adding an alternative route can only shrink $`\mathcal B(a,o)`$. The identity is the duality between path sets and cut sets in the standard theory of monotone (coherent) systems (Barlow and Proschan 1975), with routes playing the part of path sets and blocking coalitions that of cut sets. It assumes that the blocking actions of a coalition can be exercised jointly, that they persist, and that they leave the set of valid routes unchanged. The audit applies this notation to a single operation, the transfer of the token on its own ledger for a funded and otherwise eligible holder.

## The transfer gate of each deployment

For each of the 16 surveyed deployments, Table <a href="#tab:audit" data-reference-type="ref" data-reference="tab:audit">1</a> gives the gate recorded for the transfer operation: the threshold and signer set of the role that can stop an otherwise valid transfer, the evidence tier, and the block and date, in Coordinated Universal Time (UTC), at which the configuration holds. Deployment labels are token symbols, with the suffixes ETH and TRON distinguishing the two chains of USDT. We read every Ethereum role, owner and threshold from archive state at one block, 25,941,326 of 9 September 2026. Two endpoints returned all 1,709 reads identically and a third agreed on all 40 reads repeated on it. The reads are archived in a JavaScript Object Notation (JSON) file, each with its contract, call, block number, endpoints and result, and the file records the hash of the pinned block once. All 1,709 reads were repeated at two earlier blocks, the Ethereum snapshot block and the census block of Table <a href="#tab:workflows" data-reference-type="ref" data-reference="tab:workflows">2</a> (Section <a href="#sec:data" data-reference-type="ref" data-reference="sec:data">4</a>), and none differed.

The Tron row is different in kind. The documentation of the Tron node interface states that a contract call accepts only the block tag `latest` and rejects a numeric height (TRON Protocol 2026), and none of our 162 probes on 13 hosts returned a read at a past block. We therefore derived the configuration at Tron block 86,077,429 of 8 September 2026, the last wallet event of our data, from the creation transactions of the wallet and the token and from a replay of all three governance events since. This is a derivation at a stated block, not a state read, and Table <a href="#tab:audit" data-reference-type="ref" data-reference="tab:audit">1</a> marks it as tier R.

The contract code supports the derivation (Supplementary Note S1). The verified source of both contracts, compiled with the compiler release named in its verification, reproduces the deployed runtime code up to the metadata hash. In that source the owner list and the threshold of the wallet are written only at creation and by functions that the wallet alone may call and that always log a governance event; the owner and the deprecation flag of the token are written likewise, by functions reserved to its owner. Neither code contains a delegate call, a self-destruct or a contract creation, so the configuration at a block is the creation values updated by those events.

Two state reads agree with the derivation. A read by contract call returned a proposal count that the wallet’s ledger shows only between Tron blocks 86,100,208 and 86,103,912 of 9 September 2026, 19.0 to 22.1 hours after the reconstruction block, with the derived owner, threshold and signers; the read of current state taken between Tron blocks 88,438,155 and 88,438,158 on 29 November 2026 returned the same three.

The event list agrees with the wallet’s transaction ledger at a second indexer. In a simulation at current state a call of the token’s blacklist function succeeds when sent by the owner wallet and reverts in each tested call from another sender. Ledger behaviour since the last governance event is consistent with the derived configuration: every executed proposal had exactly two confirmations standing, the derived threshold; only the three derived owners confirmed or revoked; and every executed freeze proposal carries the token’s blacklist event in its execution transaction.

| Deployment | Recorded gate        | Tier |      Block | Date (UTC) |
|:-----------|:---------------------|:----:|-----------:|-----------:|
| USDT-ETH   | 3/6                  |  A   | 25,941,326 | 2026-09-09 |
| USDT-TRON  | 2/3                  |  R   | 86,077,429 | 2026-09-08 |
| USDC       | 1/1                  |  A   | 25,941,326 | 2026-09-09 |
| EURC       | 1/1                  |  A   | 25,941,326 | 2026-09-09 |
| PYUSD      | 1/1                  |  A   | 25,941,326 | 2026-09-09 |
| USDP       | 1/1                  |  A   | 25,941,326 | 2026-09-09 |
| BUSD       | 1/1                  |  A   | 25,941,326 | 2026-09-09 |
| PAXG       | 1/1                  |  A   | 25,941,326 | 2026-09-09 |
| TUSD       | 2/3                  |  A   | 25,941,326 | 2026-09-09 |
| FDUSD      | 4/6                  |  A   | 25,941,326 | 2026-09-09 |
| RLUSD      | Weight 2; 22 signers |  A   | 25,941,326 | 2026-09-09 |
| USDY       | 1/2                  |  A   | 25,941,326 | 2026-09-09 |
| GUSD       | —                    |  U   | 25,941,326 | 2026-09-09 |
| USDe       | —                    |  N   | 25,941,326 | 2026-09-09 |
| WBTC       | 6/10                 |  A   | 25,941,326 | 2026-09-09 |
| DAI        | —                    |  N   | 25,941,326 | 2026-09-09 |

Transfer gate of each surveyed deployment: recorded threshold and signers, evidence tier, and the block and date, in Coordinated Universal Time (UTC), at which the configuration holds. Tier A is an on-chain read at the stated block, archived in a machine-readable file. Tier R is a configuration reconstructed at the stated block from creation transactions and governance events, used for USDT on Tron, where no historical read was obtained through the documented interface and the tested endpoints. U marks a deployment without sufficient public evidence and N a search that found no blocking path. {#tab:audit}

A transfer gate is recorded for 13 of the 16 deployments, and for 7 of them it needs a single signature. For two deployments the search found no blocking path within the inspected contracts, and for one the public evidence is insufficient. Redemption into a settlement asset and withdrawal from custody are separate operations with weaker evidence (Supplementary Note S1 lists the cells): issuer terms document redemption conditions for four deployments, an on-chain read exists for one, and no public evidence was found for withdrawal.

## The USDT route from quorum to blocked transfer

Fig. <a href="#fig:usdt-route" data-reference-type="ref" data-reference="fig:usdt-route">2</a> traces the route for USDT on Ethereum from the verified contract sources (Tether 2017; Gnosis 2026). The token contract is owned by a multisignature wallet with a threshold of 3 among 6 owners (Table <a href="#tab:audit" data-reference-type="ref" data-reference="tab:audit">1</a>), which counts the confirmations of its current owners and calls the token only after `isConfirmed` succeeds. On the token side the `onlyOwner` guard checks the caller, and `addBlackList(h)` sets the blacklist entry of holder $`h`$. Both outgoing routes of this Ethereum Request for Comments 20 (ERC-20) token, `transfer` and `transferFrom`, reject a blacklisted source before any dispatch. The wallet quorum is therefore a blocker of the transfer operation in the sense of (<a href="#eq:coalitions" data-reference-type="ref" data-reference="eq:coalitions">[eq:coalitions]</a>), and an authorised removal clears the entry.

<figure id="fig:usdt-route" data-latex-placement="!t">
<p><a href="latex/figures/usdt-control-path.tex">Editable diagram source; see the PDF for the rendered figure.</a></p>
<figcaption>The USDT route on Ethereum from wallet quorum to blocked transfer. Solid arrows trace the state-changing call; dashed arrows show the effect of the blacklist entry on outgoing transfer attempts.</figcaption>
</figure>

## Workflow and batching across issuers

Of the 16 surveyed deployments, 12 can freeze a single address; for GUSD, USDe, WBTC and DAI the audit found no per-address freeze. Three mechanisms gate these freezes at the block of the read. An on-chain proposal ledger gates USDT-ETH and USDT-TRON; a single account acting in one transaction gates 6 deployments (USDC, EURC, PYUSD, USDP, BUSD and PAXG); and signatures aggregated off the ledger gate 4 (TUSD, FDUSD, RLUSD and USDY). A freeze window exists only where the gate writes a pending record to the ledger before the transaction that takes effect. Only the proposal ledger does: 2 freeze gates write such a record and 10 write none. The USDT owner wallet on Ethereum records 5,338 executions and, before them on the ledger, 22,082 submissions and confirmations; these earlier records are what make the window of RQ1 observable. FDUSD, by contrast, is gated by a Safe, a multisignature wallet contract that accepts signatures collected off the ledger together with the executing transaction (Safe 2026). It records 2,175 executions and none of the monitored pre-execution event types, and for such gates no public window exists. The two USDT wallets are therefore the only surveyed population with a freeze window.

Table <a href="#tab:audit" data-reference-type="ref" data-reference="tab:audit">1</a> gives the gate at the block of the read, and Table <a href="#tab:workflows" data-reference-type="ref" data-reference="tab:workflows">2</a> counts the freeze transactions that passed through it: 4,179 of the 4,936 observed on Ethereum. The other 757 went through other senders or earlier gates, whose configuration at the time was not read. For the two USDT wallets, the subject of this paper, the recorded gate is the gate of the freezes: all 3,109 Ethereum freeze transactions passed through the owner wallet, and on Tron every freeze since the wallet took control of the token did (Section <a href="#sec:data" data-reference-type="ref" data-reference="sec:data">4</a>). The exceptions belong to USDC, EURC, BUSD, PYUSD, USDP, TUSD and USDY, and Supplementary Note S1 gives the sender or the earlier gate of each.

One transaction can freeze several addresses, so frozen addresses and freeze transactions measure different quantities. Table <a href="#tab:workflows" data-reference-type="ref" data-reference="tab:workflows">2</a> gives both for the 10 surveyed Ethereum deployments with at least one freeze in the logs, 4,936 freeze transactions in all, with the destination of every freeze transaction and the largest batch. All 3,109 USDT freeze transactions were sent to the owner wallet, and all 866 USDC and 604 EURC freeze transactions called the token contract directly. RLUSD batches most: its 213 freezes arrived in 23 transactions, with up to 151 in one.

<table id="tab:workflows">
<caption>Frozen addresses and freeze transactions (Txs) by deployment on Ethereum. A surveyed deployment has a row when its per-address freeze event has at least one log up to the census block; for USDY the event is logged by the blocklist registry that the token consults. Addresses counts one per freeze event, or one per listed address when an event carries a list. The next two columns classify every freeze transaction as a call to the token contract or to another contract. The read-block gate column counts the freeze transactions that passed through the holder of the freeze role at the read block: sent to it when it is a contract, sent by it when it is a single account. Of the 15 surveyed Ethereum deployments, 5 have no row: for DAI, GUSD, USDe and WBTC the scan of the deployed source found no per-address freeze function or event, and the freeze event of FDUSD has no log up to the census block.</caption>
<thead>
<tr>
<th style="text-align: left;"></th>
<th colspan="2" style="text-align: center;">Freezes</th>
<th colspan="2" style="text-align: center;">Call sent to</th>
<th style="text-align: right;">Read-block</th>
<th style="text-align: right;">Largest</th>
</tr>
</thead>
<tbody>
<tr>
<td style="text-align: left;"><span>2-3</span>(lr)<span>4-5</span> Deployment</td>
<td style="text-align: right;">Addresses</td>
<td style="text-align: right;">Txs</td>
<td style="text-align: right;">Token</td>
<td style="text-align: right;">Other</td>
<td style="text-align: right;">gate</td>
<td style="text-align: right;">batch</td>
</tr>
<tr>
<td style="text-align: left;">USDT</td>
<td style="text-align: right;">3,109</td>
<td style="text-align: right;">3,109</td>
<td style="text-align: right;">0</td>
<td style="text-align: right;">3,109</td>
<td style="text-align: right;">3,109</td>
<td style="text-align: right;">1</td>
</tr>
<tr>
<td style="text-align: left;">USDC</td>
<td style="text-align: right;">866</td>
<td style="text-align: right;">866</td>
<td style="text-align: right;">866</td>
<td style="text-align: right;">0</td>
<td style="text-align: right;">557</td>
<td style="text-align: right;">1</td>
</tr>
<tr>
<td style="text-align: left;">EURC</td>
<td style="text-align: right;">604</td>
<td style="text-align: right;">604</td>
<td style="text-align: right;">604</td>
<td style="text-align: right;">0</td>
<td style="text-align: right;">405</td>
<td style="text-align: right;">1</td>
</tr>
<tr>
<td style="text-align: left;">PYUSD</td>
<td style="text-align: right;">144</td>
<td style="text-align: right;">45</td>
<td style="text-align: right;">32</td>
<td style="text-align: right;">13</td>
<td style="text-align: right;">32</td>
<td style="text-align: right;">51</td>
</tr>
<tr>
<td style="text-align: left;">USDP</td>
<td style="text-align: right;">78</td>
<td style="text-align: right;">17</td>
<td style="text-align: right;">15</td>
<td style="text-align: right;">2</td>
<td style="text-align: right;">15</td>
<td style="text-align: right;">51</td>
</tr>
<tr>
<td style="text-align: left;">BUSD</td>
<td style="text-align: right;">246</td>
<td style="text-align: right;">246</td>
<td style="text-align: right;">28</td>
<td style="text-align: right;">218</td>
<td style="text-align: right;">26</td>
<td style="text-align: right;">1</td>
</tr>
<tr>
<td style="text-align: left;">TUSD</td>
<td style="text-align: right;">6</td>
<td style="text-align: right;">6</td>
<td style="text-align: right;">0</td>
<td style="text-align: right;">6</td>
<td style="text-align: right;">4</td>
<td style="text-align: right;">1</td>
</tr>
<tr>
<td style="text-align: left;">RLUSD</td>
<td style="text-align: right;">213</td>
<td style="text-align: right;">23</td>
<td style="text-align: right;">0</td>
<td style="text-align: right;">23</td>
<td style="text-align: right;">23</td>
<td style="text-align: right;">151</td>
</tr>
<tr>
<td style="text-align: left;">PAXG</td>
<td style="text-align: right;">7</td>
<td style="text-align: right;">7</td>
<td style="text-align: right;">7</td>
<td style="text-align: right;">0</td>
<td style="text-align: right;">7</td>
<td style="text-align: right;">1</td>
</tr>
<tr>
<td style="text-align: left;">USDY</td>
<td style="text-align: right;">106</td>
<td style="text-align: right;">13</td>
<td style="text-align: right;">0</td>
<td style="text-align: right;">13</td>
<td style="text-align: right;">1</td>
<td style="text-align: right;">93</td>
</tr>
</tbody>
</table>

# Data, Clocks and Validation

## Proposal, approval and execution

Let $`S`$ be the confirmation of a proposal that names its target, $`A`$ the first standing quorum under the owner set and threshold then in force, and $`E`$ the successful execution. The measured window is $`W_\ell=E-S`$, the interval between two confirmed ledger events. Fig. <a href="#fig:notice" data-reference-type="ref" data-reference="fig:notice">3</a> places it beside a workflow that collects signatures off the ledger, for which the window is undefined.

<figure id="fig:notice" data-latex-placement="!t">
<p><a href="latex/figures/notice-timeline.tex">Editable diagram source; see the PDF for the rendered figure.</a></p>
<figcaption>Two authorisation workflows with the same key threshold. On-chain approval collection produces the measured window <math display="inline" xmlns="http://www.w3.org/1998/Math/MathML"><semantics><msub><mi>W</mi><mi>ℓ</mi></msub><annotation encoding="application/x-tex">W_\ell</annotation></semantics></math> between proposal <math display="inline" xmlns="http://www.w3.org/1998/Math/MathML"><semantics><mi>S</mi><annotation encoding="application/x-tex">S</annotation></semantics></math> and execution <math display="inline" xmlns="http://www.w3.org/1998/Math/MathML"><semantics><mi>E</mi><annotation encoding="application/x-tex">E</annotation></semantics></math>; off-chain signature aggregation leaves no intermediate ledger record.</figcaption>
</figure>

## Cut-off blocks and reconstruction

Each data stream ends at a stated block. The blacklist, removal and destruction logs behind RQ2 end at one snapshot block per chain: Ethereum block 25,936,089 (8 September 2026, 23:59:59 UTC) and Tron block 86,080,021 (8 September 2026, 23:59:57 UTC), in each case the last block of that UTC day. We compared every such log of the USDT contract up to these blocks with our event files on full records, 4,732 Ethereum and 10,442 Tron logs, and found no discrepancy. The wallet logs behind RQ1 (submissions, confirmations and executions) run to the last recorded wallet event, in Ethereum block 25,940,504 (9 September 2026, 14:46:59 UTC) and Tron block 86,077,429 (8 September 2026, 21:50:21 UTC), and follow-up in the forecast evaluation ends at these events. One Ethereum proposal with its five wallet events therefore lies after the Ethereum snapshot block, whereas no Tron wallet event lies after the Tron one. On Ethereum the wallet’s own proposal counter, read at the pinned block of Section <a href="#sec:setting" data-reference-type="ref" data-reference="sec:setting">3</a> (Ethereum block 25,941,326), equals the number of submission logs in our file. The freeze censuses of Table <a href="#tab:workflows" data-reference-type="ref" data-reference="tab:workflows">2</a> all end at Ethereum block 25,940,896; the 38 freeze events between that block and the pinned read block, all of USDC and EURC, are counted and are not added to the table.

The wallet histories hold 5,693 Ethereum and 10,756 Tron proposals. We replay them in block and event order under the semantics of the wallet contract (Gnosis 2026), counting the confirmations of current owners, honouring revocations and applying the threshold in force, so that the removal of an owner or a change of threshold alters a standing quorum. A freeze is an executed proposal whose transaction emits a blacklist event. The transaction hash pairs all 3,109 Ethereum blacklist events and 8,273 of the 8,302 Tron events with their proposals, and only paired events have a window. The same reconciliation covers all three actions. On Ethereum every blacklist, destruction and removal event sits in the execution transaction of a wallet proposal of that type. On Tron this holds for every removal event and for all but 29 blacklist and 31 destruction events. These are direct calls on the token, made between 26 June 2020 and 6 April 2021 by a single address that transferred the token’s ownership to the wallet on 21 April 2021, one of the governance events that the derivation of Section <a href="#sec:setting" data-reference-type="ref" data-reference="sec:setting">3</a> replays; they precede the wallet’s control of the token and so have no proposal by construction. RQ1 uses the paired events, whereas RQ2 follows distinct addresses from their first blacklist event. There are 3,099 such addresses on Ethereum and 8,272 on Tron, the blacklist events of each chain less 10 and 30 repeat events for an address frozen before. The data are public ledger records and published documents; the study involved no intervention in enforcement and no attempt to identify the persons behind addresses.

## External validation

BitOK and BlockSec measured overlapping quantities on the same chains, which permits two like-for-like checks (Table <a href="#tab:validation" data-reference-type="ref" data-reference="tab:validation">3</a>): an event-level reconciliation with BitOK and an aggregate comparison with BlockSec. We applied BitOK’s published rules to our data on its study window, 1 May 2024 to 9 May 2026 (BitOK 2026b). All 2,252 Ethereum and 7,204 Tron blacklist, removal and destruction events in that window match BitOK’s events one to one, and all 18 published rows of window statistics (three actions, three periods, two chains) are reproduced exactly; Table <a href="#tab:validation" data-reference-type="ref" data-reference="tab:validation">3</a> prints the freeze rows and Supplementary Note S2 all of them. On Ethereum the two reconstructions reach the logs by different routes, a block explorer’s log interface in our case and node providers in BitOK’s; on Tron both read the same indexer. The event files we compared were committed before the external data files were retrieved and were not altered for the comparison. We had read BitOK’s article on 9 September 2026, after the last commit of two of these files and before that of the other four. BitOK reports that the median freeze window fell after 1 May 2025, and our data show the same fall, from 3.17 to 1.77 hours on Ethereum (44.2%) and from 1.96 to 1.50 hours on Tron (23.5%).

<div class="tabular">

@llrrrrrr@ & & & &\
(lr)3-4(lr)5-6(l)7-8 Chain & Period & Ours & BitOK$`^{\ast}`$ & Ours & BitOK & Ours & BitOK\
Ethereum & Pre-pivot & 775 & 775 & 3.17 & 3.17 & 41.82 & 41.82\
Ethereum & Post-pivot & 717 & 717 & 1.77 & 1.77 & 20.41 & 20.41\
Ethereum & All & 1,492 & 1,492 & 2.38 & 2.38 & 25.14 & 25.14\
Tron & Pre-pivot & 1,780 & 1,780 & 1.96 & 1.96 & 11.77 & 11.77\
Tron & Post-pivot & 4,289 & 4,289 & 1.50 & 1.50 & 36.26 & 36.26\
Tron & All & 6,069 & 6,069 & 1.64 & 1.64 & 36.08 & 36.08\
& &\
& &\
& &\
& &\

</div>

BlockSec publishes aggregates only. For calendar year 2025 it reports 4,163 unique blacklisted addresses and 698.42 million USDT destroyed (BlockSec 2026). Our counts are equal on each chain, 657 addresses on Ethereum and 3,506 on Tron, and so is the destroyed amount. BlockSec states that its dates are in UTC, and under that convention all 43 cells of its monthly and weekday tables (counts and destroyed amounts) agree with ours. On five further quantities derived from the events BlockSec’s figure and ours differ, and for each our value under a second reading (a definition, a label or an inconsistency within BlockSec’s own figures) equals BlockSec’s figure; Supplementary Note S2 lists them. The median time to removal is the one case in which that reading is an inferred convention. BlockSec gives 18.2 days and our data 16.0 days; the sample has an even size, ours is the mean of the two middle observations, and BlockSec’s figure equals the upper of the two. The page does not state its rule.

BlockSec also reports the balances frozen in 2025, and here the two chains give different results. Its page leaves open at which point around the freeze a balance was read. Of our three balance measures (before the submission block, at the end of the block that froze the address, and the latter plus what was destroyed in that block) we compare on the second, because it is the one that reproduces BlockSec’s Ethereum total; that BlockSec read its balances there is an inference from this equality. On that measure, with one USDT counted as one dollar, our Ethereum total equals BlockSec’s, 402.97 million, and the five largest freezes that BlockSec lists equal ours in amount. Our Tron subtotal is 829.60 million against BlockSec’s 853.08 million, lower by 23.48 million (2.8%), and this difference is unexplained. The subtotal covers the 3,487 of the 3,506 Tron addresses that have an exact balance, each checked against a later on-chain level or, transfer by transfer, against a second provider’s listing (Section <a href="#sec:outflow" data-reference-type="ref" data-reference="sec:outflow">5.4</a>). The addresses without one cannot explain all of the difference, because BlockSec’s monthly frozen amounts, which combine the two chains, exceed ours also in the months in which every address has an exact balance; their contribution to the annual difference is unknown. Supplementary Note S2 gives the comparison quantity by quantity.

The two comparisons cover part of the data. Of the 15,174 blacklist, removal and destruction events in our files, 9,456 lie inside BitOK’s window, among them the 5,259 of calendar year 2025, which lies inside that window; 5,718 lie outside it and have no external counterpart. Within BitOK’s window the reconstruction matches every record in the comparison, and within calendar year 2025 its counts of blacklisted addresses and the destroyed amount equal BlockSec’s, subject to the limits stated in Section <a href="#sec:limits" data-reference-type="ref" data-reference="sec:limits">8</a>.

# RQ1: Approval Delay

An executed freeze follows its public proposal by a median of 3.94 hours on Ethereum and 1.35 hours on Tron, and the window is far shorter in 2026 than in earlier years. The delay can be forecast only roughly: at the two deadlines evaluated, the three leading models of seven predicted less completion of freeze proposals than occurred. During the window, 3.9% of Ethereum and 6.1% of Tron freezes had at least one outgoing transfer.

## Window census by year

Table <a href="#tab:windows-year" data-reference-type="ref" data-reference="tab:windows-year">4</a> gives the window $`W_\ell`$ of executed freezes by submission year. Over all years the median is 3.94 hours for the 3,109 Ethereum freezes and 1.35 hours for the 8,273 Tron freezes. On Ethereum the yearly median fell from 4.62 hours in 2024 to 2.68 hours in 2025 and 0.55 hours in 2026; the Tron medians of the same three years are 1.43, 2.67 and 0.19 hours. The quantity to be forecast therefore changes over time, which the design of Section <a href="#sec:forecast" data-reference-type="ref" data-reference="sec:forecast">5.3</a> takes into account. These medians describe executed freezes only: inside BitOK’s study window, 39 of 1,531 Ethereum and 57 of 6,126 Tron freeze proposals were never executed.

<div class="tabular">

@lrrrr@ & &\
(lr)2-3(l)4-5 Submission year & $`n`$ & Median (h) & $`n`$ & Median (h)\
& 1 & 0.03 & — & —\
2018 & 8 & 2,060.00 & — & —\
2019 & 7 & 9.69 & — & —\
2020 & 235 & 1.25 & — & —\
2021 & 316 & 118.44 & 11 & 332.37\
2022 & 246 & 383.75 & 313 & 383.44\
2023 & 438 & 5.23 & 275 & 3.09\
2024 & 754 & 4.62 & 1,225 & 1.43\
2025 & 657 & 2.68 & 3,509 & 2.67\
2026 & 447 & 0.55 & 2,940 & 0.19\
All years & 3,109 & 3.94 & 8,273 & 1.35\

</div>

## A benchmark: independent parallel signers

The benchmark is a restricted null: a $`k`$-of-$`n`$ quorum whose $`n`$ signers act independently, in parallel and without memory. Under that null the submitter has approved and each of the remaining $`n-1`$ owners approves after an independent exponential wait with common rate $`\mu`$. With a threshold of three, the two outstanding approval gaps satisfy
``` math
\begin{align}
G_1&\sim\mathrm{Exp}((n-1)\mu),\quad G_2\sim\mathrm{Exp}((n-2)\mu),\\
\frac{\operatorname{med}G_2}{\operatorname{med}G_1}&=\frac{n-1}{n-2},
\end{align}
```
so the second gap should be slightly longer than the first. Table <a href="#tab:gaps" data-reference-type="ref" data-reference="tab:gaps">5</a> shows the opposite among completed Ethereum freezes with an unchanged owner set: a long wait for the second approval is followed quickly by the third, and the observed ratios of medians are 0.0145 with five owners and 0.0114 with six, against 1.333 and 1.250 under the benchmark. This departure from the homogeneous exponential benchmark is why one of the forecasting models below adds a frailty shared by all signers of a proposal. The comparison covers only proposals that completed under unchanged governance, a selected set, and conditioning on completion can itself alter the distribution of the gaps. The observed ratios depart from this unconditional benchmark alone: independent signers who all start after a common fixed lag would produce the same shape.

<div class="tabular">

@rrrrrr@ & & & &\
(l)5-6 Owners & $`N`$ & $`G_1`$ (s) & $`G_2`$ (s) & Observed & Independent signers\
& 502 & 51,166.5 & 741.0 & 0.0145 & 1.333\
6 & 2,602 & 12,618.0 & 144.0 & 0.0114 & 1.250\

</div>

## Forecasting the delay: an exploratory evaluation

Seven models of the time to quorum were scored on held-out proposals; the evaluation is retrospective and exploratory. A lognormal baseline fitted by call type, which is public at submission, has the highest pooled score on both wallets. On Tron its pooled score exceeds the untyped baseline’s, with intervals that exclude zero at both resampling block lengths, and the best signer-level model’s, with an interval that excludes zero under weekly blocks and includes it under four-week blocks. On Ethereum the intervals of both differences include zero. The three leading models predict less completion of freeze proposals within an hour and within a day than occurred.

*Target and population.* The forecast target $`T_q`$ is the time from submission to the first standing quorum, forecast once at submission over a horizon of 30 days. The population is every proposal submitted by an owner while the threshold is at least 2. The call is known at submission from the calldata of the submitting transaction, and we group the proposals by it into freezes, destructions, blacklist removals and other calls. The type read at submission agrees with the event emitted at execution for all 5,338 Ethereum and 10,631 Tron executed proposals. Executed freezes reach quorum and execute together, which ties $`T_q`$ to the freeze window $`W_\ell`$: among the held-out proposals, all 656 executed Ethereum freezes and 3,585 of the 3,587 Tron ones were executed in the transaction that completed the quorum. Proposals whose follow-up ends at a change of owners, threshold or confirmations stay in the cohort as censored observations.

<div class="tabular">

@lrrrr@ & &\
(lr)2-3(l)4-5 Model & Score & Rank & Score & Rank\
B0 lognormal & $`-8.3774`$ & 3 & $`-8.7855`$ & 2\
B0-type: lognormal by call type & $`-8.2169`$ & 1 & $`-8.7094`$ & 1\
Q1 homogeneous signers & $`-12.6306`$ & 7 & $`-10.6941`$ & 4\
Q2 signer-specific rates & $`-9.8966`$ & 6 & $`-11.6587`$ & 7\
Q3 calendar effects & $`-9.6789`$ & 4 & $`-11.2722`$ & 6\
Q4 shared Gamma frailty & $`-8.2891`$ & 2 & $`-8.8557`$ & 3\
Q5 sequential stages & $`-9.8857`$ & 5 & $`-10.6941`$ & 4\
Proposals scored & &\

</div>

<div class="table*">

| Wallet | Proposals | $`n`$ | B0$`-`$Q4 | B0$`-`$B0-type | B0-type$`-`$Q4 |
|:---|:---|---:|---:|---:|---:|
| Ethereum | All | 1,059 | $`-0.0883`$ | $`-0.1606`$ | $`+0.0723`$ |
|  |  |  | $`-0.1311`$ to $`-0.0475`$ | $`-0.3207`$ to $`+0.0043`$ | $`-0.0834`$ to $`+0.2092`$ |
|  | Freeze | 678 | $`-0.0662`$ | $`-0.1633`$ | $`+0.0970`$ |
|  |  |  | $`-0.1288`$ to $`+0.0095`$ | $`-0.3589`$ to $`-0.0052`$ | $`-0.0492`$ to $`+0.2526`$ |
|  | Destruction | 216 | $`-0.1463`$ | $`-0.1752`$ | $`+0.0289`$ |
|  |  |  | $`-0.2174`$ to $`-0.0761`$ | $`-0.3041`$ to $`-0.0588`$ | $`-0.0962`$ to $`+0.1579`$ |
|  | Removal | 103 | $`-0.1517`$ | $`+0.2033`$ | $`-0.3549`$ |
|  |  |  | $`-0.2197`$ to $`+0.0387`$ | $`-0.2589`$ to $`+1.7571`$ | $`-1.8940`$ to $`+0.0688`$ |
|  | Other call | 62 | $`-0.0224`$ | $`-0.6845`$ | $`+0.6620`$ |
|  |  |  | $`-0.2152`$ to $`+0.1038`$ | $`-1.3685`$ to $`+0.0965`$ | $`-0.0517`$ to $`+1.2304`$ |
| Tron | All | 4,982 | $`+0.0702`$ | $`-0.0761`$ | $`+0.1463`$ |
|  |  |  | $`-0.0160`$ to $`+0.1684`$ | $`-0.1355`$ to $`-0.0152`$ | $`+0.0371`$ to $`+0.2433`$ |
|  | Freeze | 3,653 | $`+0.1153`$ | $`-0.0348`$ | $`+0.1501`$ |
|  |  |  | $`-0.0010`$ to $`+0.2271`$ | $`-0.0470`$ to $`-0.0218`$ | $`+0.0239`$ to $`+0.2687`$ |
|  | Destruction | 577 | $`-0.0518`$ | $`+0.0160`$ | $`-0.0678`$ |
|  |  |  | $`-0.1024`$ to $`-0.0004`$ | $`-0.1832`$ to $`+0.2899`$ | $`-0.3112`$ to $`+0.1027`$ |
|  | Removal | 725 | $`-0.0373`$ | $`-0.2400`$ | $`+0.2028`$ |
|  |  |  | $`-0.0683`$ to $`+0.0262`$ | $`-0.3422`$ to $`+0.1259`$ | $`-0.1534`$ to $`+0.2996`$ |
|  | Other call | 27 | $`-0.5278`$ | $`-3.2207`$ | $`+2.6929`$ |
|  |  |  | — | — | — |

</div>

*Models.* Two of the seven models are lognormal baselines for $`T_q`$: one fitted to all proposals (B0) and one fitted separately for each call group (B0-type). Five are approval models: homogeneous parallel approval (Q1), signer-specific rates (Q2), calendar effects (Q3), a Gamma frailty shared by all signers of a proposal (Q4), and sequential stages (Q5). B0 models the quorum time of a proposal as a single quantity, and Q1, Q2, Q3 and Q5 build it from separate signer or stage clocks. Q4 adds to such clocks a shared rate multiplier with mean one, which integrates out in closed form (Supplementary Note S3). B0-type gives a call group its own lognormal when the group has at least 30 training proposals and the fit of B0 otherwise. Its rules were written into the result file before any score by call type at submission existed, and after the results for the other six models had been seen.

*Score.* Approvals recorded in the same block defeat a continuous-time likelihood of the signer histories: with such approvals the joint frailty likelihood has no finite maximum (Supplementary Note S4). We therefore score the probability of the observed interval (Gneiting and Raftery 2007): with bin width $`h`$, a quorum reached in $`[l,u)`$ contributes $`\log\{S(l)-S(u)\}`$ and follow-up is rounded down to a bin boundary. These are nominal block-time scoring bins of 12 seconds on Ethereum and 3 on Tron. Scores are mean log probabilities per proposal in natural units of information (nats), and higher is better.

*Fitting.* All seven models are fitted to this interval target, B0 and B0-type by unconstrained maximum likelihood and Q1, Q2, Q3, Q4 and Q5 by maximum likelihood inside a finite numerical box. Every fit to the interval target converged, and each estimate is the best converged fit found within its bounds. Supplementary Note S3 specifies each model, its bounds and its fallbacks.

*Design.* For each wallet, 4 non-overlapping submission cohorts of 90 days are each forecast by models trained on the preceding 365 days (Tashman 2000). Paired score differences receive two nominal 95% intervals from calendar blocks of 7 days: a percentile interval from a bootstrap over blocks with 2,000 replicates (Künsch 1989) and a delete-one-block $`t`$ interval. Both describe variation over resampled calendar blocks of the evaluated history, given the fitted forecasts; neither is a forecast interval for later proposals. A period has 13 or 14 blocks, for which a percentile interval has a reference coverage of 0.916 to 0.919 under normal block means, below the nominal level; for the pooled periods the reference coverage is 0.942. Blocks of 28 days give a second length for the pooled intervals. The design was fixed after an initial single-split comparison had been examined, and every primary held-out proposal had entered that comparison, in its held-out window or its training year (Supplementary Note S4).

*Earlier history.* To reach periods outside that comparison, we stepped the same design back one cohort at a time for as long as the training window lay inside the wallet’s history and held at least 30 proposals. This gives 25 Ethereum and 14 Tron roll-back periods, of which the earliest 20 and 12 end before the training year of the initial split and are scored here for the first time as held-out forecasts. Their results are reported as observed pooled scores. Adjacent blocks are correlated there, so the ranges beside them are resampling sensitivity ranges without demonstrated 95% coverage (Supplementary Note S4).

<div class="table*">

<div class="tabular">

@lrrrrrr@ & & & & & Runs of\
(lr)5-6 Cohort start & $`n`$ & Blocks & B0$`-`$Q4 & Percentile & Delete-one-block $`t`$ & blocks$`^{\dagger}`$\
\
2025-08-15 & 294 & 13 & $`-0.0657`$ & $`-0.1234`$ to $`-0.0060`$ & $`-0.1333`$ to $`+0.0019`$ & —\
2025-11-13 & 200 & 13 & $`-0.0498`$ & $`-0.1016`$ to $`+0.0176`$ & $`-0.1210`$ to $`+0.0213`$ & —\
2026-02-11 & 315 & 13 & $`-0.1430`$ & $`-0.2126`$ to $`-0.0527`$ & $`-0.2727`$ to $`-0.0132`$ & —\
2026-05-12 & 250 & 14 & $`-0.0768`$ & $`-0.1510`$ to $`+0.0074`$ & $`-0.1643`$ to $`+0.0108`$ & —\
Pooled, 4 periods & 1,059 & 52 & $`-0.0883`$ & $`-0.1311`$ to $`-0.0475`$ & $`-0.1356`$ to $`-0.0410`$ & —\
Roll-back, all 25$`^{\dagger}`$ & 4,480 & 284 & $`+0.0775`$ & $`+0.0178`$ to $`+0.1372`$ & $`+0.0150`$ to $`+0.1401`$ & $`-0.0018`$ to $`+0.1695`$\
Roll-back, earliest 20$`^{\dagger}`$ & 2,899 & 219 & $`+0.1165`$ & $`+0.0281`$ to $`+0.2148`$ & $`+0.0225`$ to $`+0.2105`$ & $`-0.0005`$ to $`+0.2502`$\
\
2025-08-14 & 940 & 13 & $`-0.0556`$ & $`-0.1345`$ to $`+0.0059`$ & $`-0.1372`$ to $`+0.0261`$ & —\
2025-11-12 & 670 & 14 & $`+0.0588`$ & $`-0.0267`$ to $`+0.1269`$ & $`-0.0334`$ to $`+0.1509`$ & —\
2026-02-10 & 1,721 & 14 & $`+0.2380`$ & $`+0.0371`$ to $`+0.3812`$ & $`+0.0046`$ to $`+0.4714`$ & —\
2026-05-11 & 1,651 & 14 & $`-0.0284`$ & $`-0.1040`$ to $`+0.0514`$ & $`-0.1073`$ to $`+0.0506`$ & —\
Pooled, 4 periods & 4,982 & 52 & $`+0.0702`$ & $`-0.0160`$ to $`+0.1684`$ & $`-0.0342`$ to $`+0.1747`$ & —\
Roll-back, all 14$`^{\dagger}`$ & 5,271 & 165 & $`+0.2259`$ & $`+0.0862`$ to $`+0.4064`$ & $`+0.0609`$ to $`+0.3910`$ & $`+0.0610`$ to $`+0.4118`$\
Roll-back, earliest 12$`^{\dagger}`$ & 2,620 & 140 & $`+0.2032`$ & $`+0.0930`$ to $`+0.3163`$ & $`+0.0663`$ to $`+0.3400`$ & $`+0.0600`$ to $`+0.3802`$\
\
\
\
\

</div>

</div>

<figure id="fig:rolling" data-latex-placement="t">
<p><a href="latex/figures/rolling-scores.tex">Editable diagram source; see the PDF for the rendered figure.</a></p>
<figcaption>B0 minus Q4 in mean log score, nats per proposal, with percentile ranges from calendar blocks of 7 days. Circles are the primary periods, labelled by the start of the submission cohort, and the diamond is their pooled value; their bars are nominal 95% intervals. The open square is the pooled value over the earliest roll-back periods with its resampling sensitivity range (Table <a href="#tab:periods" data-reference-type="ref" data-reference="tab:periods">8</a>). Negative values favour Q4.</figcaption>
</figure>

Table <a href="#tab:sixmodel" data-reference-type="ref" data-reference="tab:sixmodel">6</a> ranks the seven models: the pooled order is B0-type, Q4, B0, Q3, Q5, Q2, Q1 on Ethereum and B0-type, B0, Q4, Q1 = Q5, Q3, Q2 on Tron. The four models that build the quorum time from separate signer or stage clocks each score at least 1.3014 nats per proposal below B0 on Ethereum and at least 1.9087 nats below it on Tron (from unrounded scores). They rank below B0 under every fitting objective and scoring bin examined (Supplementary Note S4).

Table <a href="#tab:calltype" data-reference-type="ref" data-reference="tab:calltype">7</a> gives the paired differences among the three leading models. On Tron, B0 minus B0-type is $`-0.0761`$, with intervals that exclude zero over blocks of 7 days ($`-0.1355`$ to $`-0.0152`$) and of 28 days ($`-0.1407`$ to $`-0.0076`$). B0-type minus Q4 is $`+0.1463`$ there; its interval excludes zero over blocks of 7 days ($`+0.0371`$ to $`+0.2433`$) and includes it over blocks of 28 days ($`-0.0124`$ to $`+0.2872`$). On Ethereum B0 minus B0-type is $`-0.1606`$ ($`-0.3207`$ to $`+0.0043`$) and B0-type minus Q4 is $`+0.0723`$ ($`-0.0834`$ to $`+0.2092`$), and both intervals include zero. Within the freeze and destruction groups the Ethereum intervals of B0 minus B0-type lie below zero; these are exploratory subgroup results.

<div class="table*">

<div class="tabular">

@llrrrrrrrrr@ & & & &\
(lr)4-7(l)8-11 Wallet & Proposals & $`n`$ & Kaplan–Meier & B0 & B0-type & Q4 & Kaplan–Meier & B0 & B0-type & Q4\
Ethereum & All & 1,059 & 36.9 & 29.8 & 29.6 & 26.3 & 88.5 & 79.0 & 81.4 & 82.0\
& Freeze & 678 & 45.2 & 29.3 & 38.0 & 25.8 & 91.0 & 79.0 & 84.7 & 82.0\
& Destruction & 216 & 25.1 & 29.9 & 13.8 & 26.4 & 94.9 & 79.0 & 88.2 & 82.0\
& Removal & 103 & 23.3 & 35.3 & 24.4 & 30.4 & 96.1 & 79.0 & 82.6 & 82.7\
& Other call & 62 & 9.7 & 26.1 & 1.2 & 23.6 & 25.8 & 79.1 & 18.9 & 81.5\
Tron & All & 4,982 & 54.4 & 36.2 & 35.1 & 36.6 & 96.8 & 84.5 & 86.6 & 86.2\
& Freeze & 3,653 & 65.5 & 35.5 & 36.8 & 36.9 & 96.9 & 84.3 & 84.6 & 86.4\
& Destruction & 577 & 32.6 & 34.4 & 26.0 & 30.7 & 99.1 & 84.1 & 95.1 & 85.1\
& Removal & 725 & 17.9 & 41.0 & 35.3 & 40.0 & 98.1 & 85.5 & 93.1 & 86.0\
& Other call & 27 & 0.0 & 34.2 & 0.2 & 29.5 & 0.0 & 84.1 & 6.5 & 85.1\

</div>

</div>

Against the untyped baseline, Q4 scores higher on Ethereum over the primary periods (Table <a href="#tab:periods" data-reference-type="ref" data-reference="tab:periods">8</a>, Fig. <a href="#fig:rolling" data-reference-type="ref" data-reference="fig:rolling">4</a>). B0 minus Q4 is $`-0.0883`$ nats per proposal there (percentile interval $`-0.1311`$ to $`-0.0475`$, $`t`$ interval $`-0.1356`$ to $`-0.0410`$), and Q4 is ahead on the point estimate in all four periods. On Tron the pooled difference is $`+0.0702`$, and both of its intervals include zero, as do the intervals for freeze proposals alone on both wallets (Table <a href="#tab:calltype" data-reference-type="ref" data-reference="tab:calltype">7</a>). On Ethereum the order is reversed over the earlier history; over the earliest roll-back periods B0 had the higher observed pooled score on both wallets, with B0 minus Q4 at $`+0.1165`$ on Ethereum and $`+0.2032`$ on Tron.

Two checks qualify these differences (Supplementary Note S4). Refitting B0, Q4 and B0-type at bins of one second and of 60 seconds gives every difference the sign it has when the nominal fits are rescored at that bin; whether an interval includes zero differs in 2 Ethereum cells, both at 60 seconds. On Ethereum B0 minus Q4 is negative at all three bins, and B0-type minus Q4 is negative at one-second bins and positive at the other two, so the first place of B0-type on that wallet depends on the scoring bin. The target is also not stationary: the median window fell from 2025 to 2026 on both chains (Table <a href="#tab:windows-year" data-reference-type="ref" data-reference="tab:windows-year">4</a>). B0 minus Q4 is associated descriptively with the delay: over the 29 scored Ethereum periods, primary and roll-back together, it is higher in periods of slower approval (Spearman correlation $`+0.61`$; $`+0.42`$ over 17 Tron periods).

Freeze proposals completed more often by each deadline than the three leading models predicted. Table <a href="#tab:calibration" data-reference-type="ref" data-reference="tab:calibration">9</a> sets the mean predicted probability of quorum against the Kaplan–Meier (KM) estimate of observed completion. Within one hour the KM estimate for freeze proposals is 45.2% on Ethereum against at most 38.0% predicted, and 65.5% against at most 36.9% on Tron. Within one day the KM estimate exceeds all three predictions on both wallets. These figures are pooled over the primary periods and vary by period.

Compliance desks and counterparties of a named address need to estimate how long its funds remain movable, and auditors can benchmark the response time an issuer states against the wallet history. Two results carry over to them. First, the call type is public at submission, and the baseline that used it had the highest pooled score on both wallets. Second, the three leading models predicted less completion of freeze proposals than occurred at both deadlines, so their probabilities give no deadline. Beyond that the evaluation supports nothing operational, and the yearly windows of Table <a href="#tab:windows-year" data-reference-type="ref" data-reference="tab:windows-year">4</a> remain the plain description of typical delay.

## What moves during the window

While a proposal is pending, the named address can still send its tokens. For every paired freeze on both chains we rebuilt the outgoing USDT transfers of the address from the Transfer logs of the token contract, filtered by sender. The Ethereum logs come from the log interface of one block explorer, one request per freeze, and have no second source. The Tron logs come from the log filter of one provider’s node interface, where a request was accepted only if it returned transfers already known from node receipts at both ends of its block range. A second provider’s listing of token transfers, read for all 8,273 paired Tron freezes, agrees with these logs transfer by transfer: all 7,662 transfers in the block ranges of the freezes appear in both sources, and no transfer appears in one source only. Each transfer is placed by its ledger position (block, transaction index and log index) strictly between the submission log and the blacklist log (Table <a href="#tab:outflows" data-reference-type="ref" data-reference="tab:outflows">10</a>). On Ethereum, 122 of the 3,109 freezes (3.9%) had at least one outgoing transfer inside the window, and the gross amount sent was 89.07 million USDT; the Tron figures are 504 of 8,273 freezes (6.1%) and 169.27 million USDT.

<div class="tabular">

@lrrrrr@ Window & Freezes & Movers & Share (%) & Million USDT & Transfers\
\
$`<`$<!-- -->1 min & 120 & 1 & 0.8 & 3.83 & 1\
1 min–1 h & 715 & 15 & 2.1 & 50.42 & 19\
1–24 h & 1,600 & 72 & 4.5 & 5.55 & 144\
1–7 d & 305 & 32 & 10.5 & 29.19 & 161\
$`>`$<!-- -->7 d & 369 & 2 & 0.5 & 0.07 & 5\
All windows & 3,109 & 122 & 3.9 & 89.07 & 330\
\
$`<`$<!-- -->1 min & 149 & 1 & 0.7 & 0.00 & 14\
1 min–1 h & 3,638 & 102 & 2.8 & 67.05 & 174\
1–24 h & 3,302 & 350 & 10.6 & 93.89 & 1,011\
1–7 d & 970 & 51 & 5.3 & 8.34 & 6,382\
$`>`$<!-- -->7 d & 214 & 0 & 0.0 & 0.00 & 0\
All windows & 8,273 & 504 & 6.1 & 169.27 & 7,581\

</div>

Block timestamps leave the order of the logs inside a block open, so we also placed the transfers of each boundary block by timestamp, in each of the four possible ways. The mover counts are identical under every placement, while the gross amount changes by at most 1,193.00 USDT on Ethereum (0.001% of the chain total) and 102,250.00 USDT on Tron (0.060%), and the number of transfers by at most one on either chain.

To measure how much of what a freeze aimed at had left by the time it executed, we define the funds at stake of a freeze as its outflow inside the window plus its balance at the freeze, and the gross outflow share as the outflow over the funds at stake, taken as a ratio of sums over freezes (Table <a href="#tab:atstake" data-reference-type="ref" data-reference="tab:atstake">11</a>). This share is a gross accounting ratio: units that leave an address and return, or that pass between frozen addresses, count each time they move, and the share does not measure a fraction of distinct principal. The balance at the freeze is the balance at the end of the block that froze the address, plus the amount destroyed in that same block where a destruction followed the freeze in it, as it did for 17 Ethereum and 2 Tron freezes; it therefore includes anything the address received after the blacklist log within that block. The balance before the submission block is the state at the end of the preceding block. The Ethereum balances are reads of archive state at these two blocks, each answered identically by two endpoints. For every one of the 3,109 Ethereum freezes the balance at the freeze, less the balance before the submission block, plus the logged outflows of the address in the blocks from submission to execution and any amount destroyed there before the freeze, is non-negative, as a ledger with no outflow missing requires. On Tron no historical read was obtained through the documented interface and the tested endpoints (Section <a href="#sec:setting" data-reference-type="ref" data-reference="sec:setting">3</a>), and no balance read at a past block was attempted, so the balance is reconstructed from the complete transfer history of the address. Such a history exists for 98.1% of the paired Tron freezes, which hold 95.2% of the movers and 91.4% of the outflow, and the Tron column of Table <a href="#tab:atstake" data-reference-type="ref" data-reference="tab:atstake">11</a> covers these freezes. On Ethereum the gross outflow was 4.2% of the 2,107.87 million USDT of outflow plus frozen balance (95% interval 1.9 to 7.5). Among the Tron freezes with an exact balance it was 3.9% of 3,970.69 million USDT (2.4 to 6.2); over all paired Tron freezes the funds at stake are at least 4,026.49 million USDT, so the gross outflow share is at most 4.2%. The intervals come from resampling the freezes of this historical population, singly or by whole first-freeze block; they show how far a share depends on a few freezes and are no forecast for later ones. They are wide because a few freezes dominate: the ten largest outflows make up 75.8% of the Ethereum outflow and 41.9% of the outflow among Tron freezes with an exact balance. Most frozen addresses sent nothing, but those that sent anything sent a large part of what they held. Among movers the gross outflow share is 77.2% on Ethereum (59.8 to 88.0) and 56.8% on Tron (42.8 to 69.8), and 29 Ethereum and 99 Tron movers moved everything. A further 373 Ethereum and 1,720 Tron freezes hit an address that was already empty before the submission block.

The Tron balances were checked against a second provider’s listing of transfers. A blacklisted address cannot send, so a later on-chain level of its balance (the amount destroyed later, or the current balance of an address still blacklisted) exceeds the balance at the freeze only by what the address received in between. For every one of the 2,210 freezes with an exact balance whose later level is higher, the balance plus the transfers received after the freeze in that listing equals the level. The histories behind 673 freezes agree with the listing transfer by transfer: a sample stratified by history length and, among the 2025 freezes with an exact balance, all of at least a million USDT and all 190 without a later level. Balances counted back from the later level for 78 further paired freezes would put the gross outflow share at 3.9% overall and 51.1% among movers; they rest on that one listing and are not used.

| Quantity                        |            Ethereum | Tron, exact balance |
|:--------------------------------|--------------------:|--------------------:|
| Paired freezes                  |               3,109 |               8,273 |
| With an exact balance           |               3,109 |               8,118 |
| Movers among them               |                 122 |                 480 |
| Funds at stake (million USDT)   |            2,107.87 |            3,970.69 |
| Left in the window              |               89.07 |              154.77 |
| Gross outflow share (%)         |    4.2 (1.9 to 7.5) |    3.9 (2.4 to 6.2) |
| by first-freeze block           |          1.9 to 7.5 |          2.4 to 6.2 |
| Gross outflow share, movers (%) | 77.2 (59.8 to 88.0) | 56.8 (42.8 to 69.8) |
| by first-freeze block           |        59.3 to 87.9 |        43.3 to 70.4 |
| Movers that moved everything    |                  29 |                  99 |
| Zero balance                    |                     |                     |
| before the submission block     |                 373 |               1,720 |
| at the freeze                   |                 398 |               1,808 |
| at both                         |                 370 |               1,710 |

Funds at stake and the gross outflow share during the window, by chain. The funds at stake of a freeze are its outflow inside the window plus its balance at the freeze, which is the balance at the end of the freezing block plus any amount destroyed in that block after the freeze; the gross outflow share is the outflow over the funds at stake as a ratio of sums. Intervals are 95% intervals from resampling freezes and, in the rows labelled by first-freeze block, whole first-freeze blocks. The Tron column covers the paired freezes with an exact balance, 98.1% of all paired Tron freezes. {#tab:atstake}

# RQ2: After Freezing

For most frozen addresses no later outcome has been recorded: 51.1% of Ethereum and 74.7% of Tron first-freeze addresses had neither been released nor had their balance destroyed by the snapshot block. Where an outcome is recorded within a year, it is more often destruction. Among addresses frozen at least a year before the snapshot, 39.3% on Ethereum and 16.1% on Tron had their balance destroyed within a year, and 3.6% and 5.2% were released. The outcome depends strongly on the year of the freeze (Section <a href="#sec:cohort" data-reference-type="ref" data-reference="sec:cohort">6.2</a>) and on its size (Section <a href="#sec:size" data-reference-type="ref" data-reference="sec:size">6.4</a>).

## Estimand

Follow-up starts at the first blacklist event of an address and ends at its first removal from the blacklist (release) or the first destruction of its balance, whichever comes first (Fig. <a href="#fig:first-outcome" data-reference-type="ref" data-reference="fig:first-outcome">5</a>). The two outcomes compete, so the incidence of each is estimated in the presence of the other (Aalen and Johansen 1978; Putter et al. 2007), and an address with neither is censored at the snapshot block of its chain (Section <a href="#sec:data" data-reference-type="ref" data-reference="sec:data">4</a>). Destruction is a token-balance operation and release is a blacklist removal. Both are ledger events, distinct from legal outcomes such as restitution or a court-ordered recovery, which the ledger does not record. The population is 3,099 Ethereum addresses, of which 335 were released first and 1,179 had their balance destroyed first, and 8,272 Tron addresses with 964 and 1,129.

<figure id="fig:first-outcome" data-latex-placement="!t">
<p><a href="latex/figures/first-freeze-outcomes.tex">Editable diagram source; see the PDF for the rendered figure.</a></p>
<figcaption>Follow-up of an address after its first freeze. Release and destruction are competing first outcomes; an address with neither is censored at the snapshot block.</figcaption>
</figure>

## Outcomes by freeze-year cohort

Table <a href="#tab:cohorts" data-reference-type="ref" data-reference="tab:cohorts">12</a> gives one-year incidence by the calendar year of the first freeze. On Ethereum one-year destruction ranges from 15.8% to 73.2% across cohorts and one-year release from 1.4% to 10.1%. On Tron the ranges are 8.5% to 70.1% and 1.6% to 13.7%. Cohorts with fewer than 50 addresses receive counts only, and the 2026 cohort is too recent for a one-year estimate.

<div class="tabular">

@lrrr@ Freeze year & $`n`$ & Release (%) & Destruction (%)\
\
2017 & 1 & — & —\
2018 & 8 & — & —\
2019 & 7 & — & —\
2020 & 232 & 2.2 (0.8 to 4.7) & 47.0 (40.4 to 53.2)\
2021 & 308 & 10.1 (7.0 to 13.7) & 65.6 (60.0 to 70.6)\
2022 & 250 & 3.2 (1.5 to 5.9) & 73.2 (67.2 to 78.2)\
2023 & 438 & 1.4 (0.6 to 2.8) & 15.8 (12.5 to 19.3)\
2024 & 754 & 2.3 (1.4 to 3.5) & 33.8 (30.5 to 37.2)\
2025 & 656 & 4.5 (3.1 to 6.4)$`^{\dagger}`$ & 24.7 (21.4 to 28.0)$`^{\dagger}`$\
2026 & 445 & — & —\
\
2020 & 14 & — & —\
2021 & 21 & — & —\
2022 & 311 & 1.6 (0.6 to 3.5) & 70.1 (64.7 to 74.9)\
2023 & 271 & 13.7 (9.9 to 18.0) & 8.5 (5.6 to 12.2)\
2024 & 1,223 & 4.7 (3.7 to 6.0) & 10.5 (8.9 to 12.3)\
2025 & 3,506 & 5.2 (4.5 to 6.0)$`^{\dagger}`$ & 14.7 (13.6 to 15.9)$`^{\dagger}`$\
2026 & 2,926 & — & —\

</div>

Two tests compare the cohorts at each horizon of 30, 90, 180, 365 and 730 days. The address-level test is a Wald chi-square test on the cohort estimates that treats addresses as independent. It rejects equality at the 5% level in all 9 tests that can be computed on Ethereum and in all 10 on Tron; 7 and 8 of these tests include a cohort only part of which had been followed to the horizon, and Ethereum has one test fewer because a cohort without any release by the shortest horizon leaves that comparison without a test statistic. The block-level test uses fully followed cohorts only and treats the first-freeze block as the unit; it is computed when every cohort has at least 30 such blocks of which at least 10 carry the outcome. For destruction it can be computed at 5 of the horizons on Ethereum and 3 on Tron, and it rejects equality at every one of them. For release few blocks carry the outcome: the test can be computed at no horizon on Ethereum and at one on Tron, where it rejects equality. The tests are exploratory and carry no correction for their number; Supplementary Note S5 gives the statistic, its degrees of freedom and the cohorts of each.

The proportions that need no censoring assumption come from the addresses frozen at least a year before the snapshot: 2,444 on Ethereum (78.9% of the chain) and 4,481 on Tron (54.2%); the lower panel of Table <a href="#tab:lifecycle" data-reference-type="ref" data-reference="tab:lifecycle">13</a> gives them. Among these addresses, one-year destruction was observed for 39.3% (95% interval 37.4 to 41.3) on Ethereum and 16.1% (15.1 to 17.2) on Tron, and one-year release for 3.6% (3.0 to 4.4) and 5.2% (4.5 to 5.8).

<div class="tabular">

@lrr@ Quantity & Ethereum & Tron\
Snapshot block & 25,936,089 & 86,080,021\
\
Addresses & 3,099 & 8,272\
First release & 335 & 964\
First destruction & 1,179 & 1,129\
Censored at snapshot & 1,585 & 6,179\
One-year release (%) & 5.7 (4.9 to 6.6) & 11.8 (11.1 to 12.5)\
by first-freeze block & 4.1 to 7.5 & 10.4 to 13.3\
One-year destruction (%) & 34.8 (33.1 to 36.6) & 14.4 (13.6 to 15.3)\
by first-freeze block & 32.9 to 36.9 & 13.5 to 15.4\
\
Addresses & 2,444 & 4,481\
One-year release (%) & 3.6 (3.0 to 4.4) & 5.2 (4.5 to 5.8)\
by first-freeze block & 2.9 to 4.5 & 4.5 to 5.8\
One-year destruction (%) & 39.3 (37.4 to 41.3) & 16.1 (15.1 to 17.2)\
by first-freeze block & 37.2 to 41.5 & 15.0 to 17.3\

</div>

## Pooled and full-year estimates

A single pooled incidence per chain mixes cohorts. Censoring here is administrative, so the censoring time of an address is fixed by its freeze date. When incidence also depends on the freeze date, the pooled Aalen–Johansen estimate (Aalen and Johansen 1978) averages its early days over all cohorts and its later days only over the cohorts old enough to be observed. The pooled one-year release on Tron is 11.8% (11.1 to 12.5), while 5.2% was observed among the Tron addresses frozen at least a year before the snapshot; for Ethereum destruction the pooled estimate is 34.8% (33.1 to 36.6) against 39.3% observed. We therefore take as the headline numbers of this section the proportions observed among addresses frozen at least a year before the snapshot and the cohort table; the upper panel of Table <a href="#tab:lifecycle" data-reference-type="ref" data-reference="tab:lifecycle">13</a> gives the pooled estimates for comparison.

All intervals are 95% intervals. Each describes how an estimate would vary under a sampling model for this historical population, in which single addresses or whole first-freeze blocks are drawn independently; none is a forecast interval for addresses frozen after the snapshot. For the Aalen–Johansen estimates the variance is the delta-method estimator of Marubini and Valsecchi (Marubini and Valsecchi 1995), and the interval is formed on the complementary log-log scale. Among the addresses frozen at least a year before the snapshot no address is censored within the year, so the estimate is the simple proportion and the same interval formula applies. The lifelines implementation (Davidson-Pilon 2019) returns the same estimates and intervals once durations are offset by one second, an offset needed because the package discards events at time zero, and a bootstrap over addresses gives closely matching intervals.

Addresses frozen in one block may share a cause, so Table <a href="#tab:lifecycle" data-reference-type="ref" data-reference="tab:lifecycle">13</a> adds intervals from a bootstrap that resamples whole first-freeze blocks, 2,650 on Ethereum and 6,631 on Tron. The headline proportions barely change under it: the block-level standard error is 1.13 and 1.10 times the address-level one for observed one-year destruction on Ethereum and Tron, and 1.08 and 0.99 times for observed release. For the pooled one-year release it is about twice as large, 2.01 times on each chain.

## Outcomes by freeze size

Table <a href="#tab:bysize" data-reference-type="ref" data-reference="tab:bysize">14</a> gives the one-year outcomes by the size of the freeze, among addresses frozen at least a year before the snapshot. The size is the balance of the address at its first freeze, in five classes fixed before any outcome was computed. On Ethereum one-year destruction falls with size across the classes with a positive balance, and release concentrates in the largest class; on Tron destruction is flat across the same classes. An address frozen with a zero balance is almost never destroyed within a year on either chain, and such addresses are a larger share of the Tron addresses than of the Ethereum ones (Supplementary Note S5 gives the weights and the intervals by first-freeze block). Every Ethereum first-freeze address has an exact balance. On Tron 8,093 of the 8,272 addresses have one; the remaining 80 addresses frozen at least a year before the snapshot have a one-year destruction of 33.8%, and leaving them out moves the Tron figure from 16.1% to 15.8%.

<div class="tabular">

@lrrr@ Frozen balance (USDT) & $`n`$ & Release (%) & Destruction (%)\
\
Zero & 331 & 3.3 (1.8 to 5.7) & 0.0 (0.0 to 1.1)$`^{\ddagger}`$\
$`<10^3`$ & 303 & 0.7 (0.1 to 2.2) & 68.6 (63.1 to 73.5)\
$`10^3`$–$`10^5`$ & 899 & 1.6 (0.9 to 2.5) & 54.5 (51.2 to 57.7)\
$`10^5`$–$`10^6`$ & 631 & 3.8 (2.5 to 5.5) & 30.7 (27.2 to 34.4)\
$`\geq 10^6`$ & 280 & 13.6 (9.9 to 17.9) & 24.6 (19.8 to 29.8)\
All sizes & 2,444 & 3.6 (3.0 to 4.4) & 39.3 (37.4 to 41.3)\
\
Zero & 1,348 & 2.6 (1.8 to 3.5) & 0.4 (0.2 to 0.9)\
$`<10^3`$ & 683 & 5.0 (3.5 to 6.8) & 22.0 (18.9 to 25.1)\
$`10^3`$–$`10^5`$ & 1,080 & 6.8 (5.4 to 8.4) & 22.2 (19.8 to 24.7)\
$`10^5`$–$`10^6`$ & 931 & 6.9 (5.4 to 8.6) & 23.6 (21.0 to 26.4)\
$`\geq 10^6`$ & 359 & 4.7 (2.9 to 7.3) & 22.0 (17.9 to 26.4)\
All sizes & 4,401 & 5.1 (4.4 to 5.7) & 15.8 (14.7 to 16.9)\
No exact balance & 80 & 10.0 (4.7 to 17.7) & 33.8 (23.7 to 44.1)\

</div>

## Ethereum versus Tron: freeze year and freeze size

Among the addresses frozen at least a year before the snapshot, one-year destruction is 23.2 percentage points higher on Ethereum than on Tron. A decomposition assigns about half of that gap to cohort mix; among the addresses with an exact balance, where the gap is 23.5 points, it assigns under a quarter to the mix of freeze sizes. The chains differ in when their addresses were frozen. Among all first-freeze addresses, 17.9% of Ethereum addresses were first frozen in 2021 or earlier against 0.4% on Tron, while 77.8% of Tron addresses were first frozen in 2025 or 2026 against 35.5% on Ethereum.

A Kitagawa decomposition with average weights (Kitagawa 1955) splits a gap exactly into a part from the mix of groups and a part from differences within groups, and we apply it three times, each time to a stated population and its own gap (Supplementary Note S5 lists the terms). The first split uses five freeze-year groups (2021 or earlier, 2022, 2023, 2024 and 2025) over all addresses frozen at least a year before the snapshot: it assigns 10.2 of the 23.2 points to cohort mix, a composition share of 43.9% (95% interval 34.2 to 54.4 when addresses are resampled, 33.0 to 55.2 when first-freeze blocks are). The second repeats the split by freeze year on the subset of these addresses with an exact balance, where the gap is 23.5 points and the earliest freeze-year group holds 8 Tron addresses, and gives a share of 47.6% (28.7 to 63.2). The third is by freeze size over the same subset: it assigns 5.3 of the 23.5 points to the mix of size classes, a share of 22.5% (19.2 to 25.7). The shares by year and by size come from separate splits and cannot be added. Both splits by year rest on few early Tron addresses (Supplementary Note S5 gives the count of every group). A joint split by freeze year and size is unsupported under the rule fixed beforehand, which requires 20 addresses in every cell on each chain: the earliest freeze-year group holds 556 Ethereum addresses and 8 Tron addresses even with all size classes merged. Among all first-freeze addresses the pooled estimates are consistent with the first split. Their gap is 20.4 points, of which giving Ethereum the cohort mix of Tron removes 45.3% (95% interval 37.1 to 53.7 when addresses are resampled) and giving Tron the mix of Ethereum removes 57.3% (41.1 to 72.8 when addresses are resampled). The decompositions are descriptive: they locate the gap and leave its causes open.

# Implications for Oversight

The two answers change what an overseer can ask of an issuer. For RQ1, a statement of response time can be checked against a public record: the window distribution by year (Table <a href="#tab:windows-year" data-reference-type="ref" data-reference="tab:windows-year">4</a>) is the benchmark, and a forecast offered as an operational promise should first show calibration on later proposals, by call type (Table <a href="#tab:calibration" data-reference-type="ref" data-reference="tab:calibration">9</a>). For RQ2, counts of freezes, releases and destructions need a common denominator and a stated follow-up time; the proportion among addresses frozen at least a year before the snapshot and the tables by freeze year and by freeze size are reporting formats that meet this need. Who controls a gate is a further question. FATF’s guidance considers control or sufficient influence over an arrangement, alongside the activity undertaken, when deciding who is a virtual asset service provider (VASP) (paragraphs 67 to 69) (Financial Action Task Force 2021), and its report on decentralised finance (DeFi) updates that discussion for DeFi arrangements (Financial Action Task Force 2026a). The transfer gates of Table <a href="#tab:audit" data-reference-type="ref" data-reference="tab:audit">1</a> tell an overseer which keys to ask about when assessing VASP status.

MiCA, whose design Zetzsche et al. analyse (Zetzsche et al. 2021), regulates the operations of Section <a href="#sec:setting" data-reference-type="ref" data-reference="sec:setting">3</a> in different provisions (*<span class="nocase">Regulation (EU) 2023/1114 of the European Parliament and of the Council of 31 May 2023 on markets in crypto-assets (MiCA)</span>* 2023). Article 39 gives holders of asset-referenced tokens a right of redemption, and Article 49 gives holders of e-money tokens a claim on the issuer and redemption at par. Article 37 covers the custody of reserve assets, and Article 75 the custody and administration of crypto-assets for clients. A successful ERC-20 transfer therefore shows nothing about redemption or custody, which is why the audit keeps the operation in its notation.

=@M Legal reach is likewise specific to the statute. In *Van Loon* the Fifth Circuit held that the immutable Tornado Cash contracts at issue lay outside the blocking authority of the Office of Foreign Assets Control (OFAC) under the International Emergency Economic Powers Act (IEEPA) (**Van Loon v. Department of the Treasury*, 122 F.4th 549 (5th Cir. 2024)*, n.d.). Unlike those contracts, each of the two USDT contracts has an owner whose wallet can change its state (Fig. <a href="#fig:usdt-route" data-reference-type="ref" data-reference="fig:usdt-route">2</a> for Ethereum). Which legal power applies and who stands behind the keys must be established separately, and ledger observations alone do not settle attribution (Fröwis et al. 2020).

# Limitations

*Scope.* Both timing wallets and both lifecycle populations belong to one issuer, so nothing here generalises to other issuers. The surveyed deployments share issuers and infrastructure and are not independent, and a threshold counts keys: which organisations hold them is unresolved throughout.

*Clocks.* The window $`W_\ell`$ is an interval between ledger events. The issuer’s decision time, off-ledger preparation, mempool visibility and the target’s awareness are unobserved, and the window is undefined for workflows without an on-chain proposal.

*Outflows.* A transfer inside the window shows that funds moved; it is not evidence that the holder reacted to the proposal, and the gross outflow of Section <a href="#sec:outflow" data-reference-type="ref" data-reference="sec:outflow">5.4</a> measures neither intent nor loss. The Ethereum transfer logs have no second source, and the non-negativity check would expose a missing outflow only where it exceeds what the address received in the same blocks. The two Tron providers serve the same network, their independence upstream was not established, and an empty answer from the second cannot be told from a silently failed one. On Tron the funds at stake cover the freezes with an exact balance, and a Tron balance is exact only as far as the transfer history of the address is complete. The remaining freezes are not a random subset: most belong to the most active addresses, whose histories were cut at the page cap of the fetch. The Tron share therefore describes the freezes it covers, and for the rest only the one-sided bound holds.

*Validation.* Both external comparisons set one reconstruction of the public logs beside another. They show that our collection and pairing match every record of BitOK’s window in the comparison and BlockSec’s yearly counts of blacklisted addresses and destroyed amount; they validate no source against off-chain facts. The events outside BitOK’s window and the replay of standing quorums behind the forecast target have no external counterpart. On Tron both reconstructions read the same indexer endpoint, and the snapshot comparison uses the indexers that supplied the event files, so an event omitted by the endpoint itself would go unnoticed. The repository records that the compared files were committed before the external copies were retrieved, and no independently timestamped record establishes that order. Its commit dates come from the committing machine’s clock, and it had no remote when they were recorded, so no third party holds a timestamp for them; they leave open whether the reconstruction was made with knowledge of either source.

*Benchmark.* The gap benchmark uses completed freezes with an unchanged owner set, and conditioning on completion can alter the distribution of the gaps. The departure from independent memoryless signers is descriptive and identifies no mechanism behind the clustering of approvals.

*Forecasts.* Section <a href="#sec:forecast" data-reference-type="ref" data-reference="sec:forecast">5.3</a> states how the design, the typed baseline and the roll-back came about; further limits apply. The model classes were chosen with the whole history in view, and no typed version of Q4 was fitted, so whether signer-level structure helps once the call type is known is untested. The intervals assume exchangeable calendar blocks and carry no correction for the number of models, periods, groups and bins examined. In all four primary Ethereum fits of Q4 a parameter lies on the numerical box, and no wider box was tried. Censoring at governance changes may be informative. The calibration is marginal and pooled within each row of Table <a href="#tab:calibration" data-reference-type="ref" data-reference="tab:calibration">9</a>, covers two deadlines and says nothing about individual proposals. The model order therefore describes the scored history of these two wallets.

*Lifecycle.* The pooled incidence estimates assume censoring independent of the outcome, and cohort heterogeneity makes independent censoring implausible for the pooled population. The proportions among addresses frozen at least a year before the snapshot avoid the assumption at the price of excluding recent freezes. The address-level intervals and tests treat addresses as independent and the block-level ones allow dependence within a first-freeze block; dependence across blocks is not modelled. The cohort tests are exploratory and uncorrected for their number. Only the first freeze of an address is followed, its size is the balance at that freeze, and Tron addresses without an exact balance enter no size class. The reweighting of the pooled estimates depends on its direction and rests on few early Tron addresses in one direction.

*Authority and law.* The role reads establish the Ethereum configuration at the pinned block and at the two earlier blocks where they were repeated, and the freezes cover a longer period (Section <a href="#sec:setting" data-reference-type="ref" data-reference="sec:setting">3</a>). On Tron the configuration is derived from creation transactions and governance events at a stated block; it is no read of past state and rests on the completeness of the event list. The event index must return every governance event, which was checked against node receipts, a second indexer and two state reads and is not proved. The earlier of the two state reads is dated by the wallet’s proposal count to an interval after that block, not to the block, and the dating assumes that the archived file is what was read then. The owner-only gate is declared in the source and simulated at current state for the callers tested. The freeze census counts the logs of each deployment’s freeze event, so a freeze under an earlier implementation that logged another event, or none, would not be covered. These logs include events emitted in internal calls, but the call path is not reconstructed: the destination columns of Table <a href="#tab:workflows" data-reference-type="ref" data-reference="tab:workflows">2</a> identify only the targets of the outer transactions. A freeze is a public precursor of destruction only where the code requires it, which the clawback function of RLUSD does not (Supplementary Note S1). Searches that found no blocking path are bounded by the inspected contracts. All but one of the redemption cells of the audit rest on documentary evidence or on none, and every withdrawal cell is without public evidence. Destruction and release are ledger events, distinct from legal outcomes, and the regulatory discussion classifies no issuer and reaches no legal conclusion.

# Conclusion

RQ1 asked how long authorised execution takes once a freeze proposal is public, how well it can be forecast, and what leaves the named address in the meantime. On the two USDT wallets the median window is 3.94 hours on Ethereum and 1.35 hours on Tron, and 0.55 and 0.19 hours for proposals submitted in 2026. Among completed freezes the approval gaps depart from a benchmark of independent, memoryless parallel signers. In an exploratory evaluation of seven models, the lognormal baseline using the call type known at submission had the highest pooled score on both wallets. The interval of its difference from the best signer-level model includes zero on Ethereum and, on Tron, excludes zero with blocks of 7 days and includes it with blocks of 28 days. The three leading models all underpredict how fast freeze proposals complete: within one hour, 45.2% of Ethereum freeze proposals had reached quorum against at most 38.0% predicted, and 65.5% against at most 36.9% on Tron. The evaluation therefore supports no operational deadline. While proposals were pending, 122 Ethereum and 504 Tron freezes had an outgoing transfer, with gross amounts of 89.07 and 169.27 million USDT. As a share of outflow plus frozen balance, the gross outflow was 4.2% on Ethereum and 3.9% on Tron (Tron freezes with an exact balance).

RQ2 asked what the first recorded outcome for a frozen address is and how fast it arrives. For 51.1% of Ethereum and 74.7% of Tron addresses no outcome had been recorded by the snapshot block. Among addresses frozen at least a year before the snapshot, the balance was destroyed within a year for 39.3% on Ethereum and 16.1% on Tron, and 3.6% and 5.2% were released from the blacklist. Outcomes differ strongly by freeze year and by freeze size; a decomposition assigns about half of the gap in destruction between the chains to cohort mix and, among the addresses with an exact balance, 22.5% to the mix of freeze sizes. Destruction is a token-balance operation and release a blacklist removal, and both are ledger events, distinct from legal outcomes. All numbers regenerate from the archive described in the Data and Code Availability section.

# Data and Code Availability

=@M The code, input data, result files and manuscript source are public at a repository whose uniform resource locator (URL) is ; the release used for this article is archived under the digital object identifier (DOI) . The archive ships the governance, blacklist, removal and destruction event logs of both chains, the outgoing Transfer logs inside the window of every paired freeze with the second provider’s listing of the same transfers on Tron, the balances of the frozen addresses before the submission block and at the freeze, the role reads of Section <a href="#sec:setting" data-reference-type="ref" data-reference="sec:setting">3</a> with their raw responses, the external comparison files of Section <a href="#sec:validation" data-reference-type="ref" data-reference="sec:validation">4.3</a> and the raw responses that fix each snapshot block. From these inputs, once the Python packages are installed, the command `bash scripts/run_all.sh --offline` regenerates, without network access, the reconstruction, the external validation, the forecast evaluation, the in-window outflows, the lifecycle estimates and every data table, the data figure (Fig. <a href="#fig:rolling" data-reference-type="ref" data-reference="fig:rolling">4</a>) and every reported number in this article and in the Supplementary Note; result files are written in JSON with a manifest of input hashes. Figs. <a href="#fig:study" data-reference-type="ref" data-reference="fig:study">1</a>, <a href="#fig:usdt-route" data-reference-type="ref" data-reference="fig:usdt-route">2</a>, <a href="#fig:notice" data-reference-type="ref" data-reference="fig:notice">3</a> and <a href="#fig:first-outcome" data-reference-type="ref" data-reference="fig:first-outcome">5</a> and the figure of the Supplementary Note are schematic drawings, and Table <a href="#tab:verification" data-reference-type="ref" data-reference="tab:verification">15</a> is text. Some raw inputs lie outside that offline run, and the archive’s `DATA.md` lists them all. The raw provider responses behind the outflow fetch are not shipped; the transfer logs parsed from them and the fetch script are. The transfer histories of the Tron addresses, from which the Tron balances at the freeze were derived, are too large to ship in raw form; the archive ships the balance derived for each freeze with its exactness class, the fetch records and the fetch script. The file `DATA.md` of the archive lists every input with its source and everything the offline run does not rebuild. Fetching any input again needs network access. Lifecycle follow-up ends at Ethereum block 25,936,089 and Tron block 86,080,021 (Table <a href="#tab:lifecycle" data-reference-type="ref" data-reference="tab:lifecycle">13</a>), and the wallet logs end at Ethereum block 25,940,504 and Tron block 86,077,429. The role reads use Ethereum block 25,941,326, the Tron configuration is derived at Tron block 86,077,429, and Table <a href="#tab:audit" data-reference-type="ref" data-reference="tab:audit">1</a> lists the block and date of each.

| Part | Verified by the authors |
|:---|:---|
| Design | Conceived the research question, the study design and the choice of deployments. |
| Data and reconstruction | Re-ran the reproduction pipeline end to end on their own machine and compared its outputs with the manuscript tables; hand-checked a sample of reconstructed proposals and freezes against block-explorer records. |
| Authority audit | Checked contract roles, owners and thresholds manually on a block explorer. |
| Models and mathematics | Re-derived the benchmark ratio, the frailty integration and the likelihood divergence by hand; read and reviewed the analysis code and tests. |
| Tables and figures | Checked every number in every table and figure against the result files. |
| Regulatory discussion | Checked the FATF, MiCA and case-law statements against the primary texts. |
| References | Read every cited source and checked that each citation supports its sentence. |
| Text | Read and approved every sentence of the final text. |

What the authors verified by hand, by part of the paper. {#tab:verification}

# Acknowledgment

*Use of generative artificial intelligence (AI).* [OpenAI Codex](https://openai.com/codex/) assisted with grammar and structural review to improve the coherence of presentation. Assistance also covered drafting and revision of the abstract, Sections <a href="#sec:intro" data-reference-type="ref" data-reference="sec:intro">1</a>–<a href="#sec:conclusion" data-reference-type="ref" data-reference="sec:conclusion">9</a>, the Data and Code Availability statement, the Supplementary Note and the biographies; analysis-code development and testing; mathematical checks; and preparation of Figs. <a href="#fig:study" data-reference-type="ref" data-reference="fig:study">1</a>–<a href="#fig:first-outcome" data-reference-type="ref" data-reference="fig:first-outcome">5</a> and layout. The AI tool is not an author; the human authors retain full responsibility for the accuracy, originality and integrity of the research, references, code, figures and final manuscript. Table <a href="#tab:verification" data-reference-type="ref" data-reference="tab:verification">15</a> states, part by part, what the authors verified by hand.

<div id="refs" class="references csl-bib-body hanging-indent">

<div id="ref-aalen78" class="csl-entry">

Aalen, O. O., and S. Johansen. 1978. “<span class="nocase">An Empirical Transition Matrix for Non-Homogeneous Markov Chains Based on Censored Observations</span>.” *Scandinavian Journal of Statistics* 5 (3): 141–50. <https://www.jstor.org/stable/4615704>.

</div>

<div id="ref-bis21" class="csl-entry">

Aramonte, S., W. Huang, and A. Schrimpf. 2021. “<span class="nocase">DeFi risks and the decentralisation illusion</span>.” *BIS Quarterly Review*, December, 21–36. <https://www.bis.org/publ/qtrpdf/r_qt2112b.htm>.

</div>

<div id="ref-barlow75" class="csl-entry">

Barlow, R. E., and F. Proschan. 1975. *<span class="nocase">Statistical Theory of Reliability and Life Testing: Probability Models</span>*. Holt, Rinehart; Winston.

</div>

<div id="ref-bitok26" class="csl-entry">

BitOK. 2026a. *<span class="nocase">Tether Blacklisting, One Year Later: Is the Freeze Window Any Safer?</span>* Industry report. <https://bitok.org/blog/tether-blacklisting-one-year-later>.

</div>

<div id="ref-bitokdata26" class="csl-entry">

BitOK. 2026b. *Tether-Blacklist-Research: Data and Code*. GitHub repository, commit feb98a4c08ff3b85434d978266c0df811d1b2223. <https://github.com/BitOKorg/tether-blacklist-research/tree/feb98a4c08ff3b85434d978266c0df811d1b2223>.

</div>

<div id="ref-blocksec26" class="csl-entry">

BlockSec. 2026. *<span class="nocase">USDT Blacklisting in 2025: \$1.26B Frozen on Ethereum & Tron</span>*. Industry report. <https://blocksec.com/blog/1-26-billion-frozen-usdt-blacklisting-on-ethereum-and-tron-in-2025>.

</div>

<div id="ref-boss25" class="csl-entry">

Boss, S., and B. Bodó. 2025. “<span class="nocase">Censorship-Resistance and Compliance Behavior in the Ethereum Consensus Mechanism</span>.” *Proc. IEEE International Conference on Blockchain and Cryptocurrency (ICBC)*, 109–13.

</div>

<div id="ref-nyfed24" class="csl-entry">

Brownworth, A., J. Durfee, M. J. Lee, and A. Martin. 2024. *<span class="nocase">Regulating Decentralized Systems: Evidence from Sanctions on Tornado Cash</span>*. Staff Report No. 1112. Federal Reserve Bank of New York. <https://www.newyorkfed.org/research/staff_reports/sr1112.html>.

</div>

<div id="ref-caldarelli22" class="csl-entry">

Caldarelli, G. 2022. “<span class="nocase">Wrapping Trust for Interoperability: A Preliminary Study of Wrapped Tokens</span>.” *Information* 13 (1): 6.

</div>

<div id="ref-davidsonpilon19" class="csl-entry">

Davidson-Pilon, C. 2019. “<span class="nocase">lifelines: Survival Analysis in Python</span>.” *Journal of Open Source Software* 4 (40): 1317.

</div>

<div id="ref-filippi18" class="csl-entry">

De Filippi, P., and A. Wright. 2018. *<span class="nocase">Blockchain and the Law: The Rule of Code</span>*. Harvard University Press.

</div>

<div id="ref-deng25" class="csl-entry">

Deng, J., and X. Zhang. 2025. “<span class="nocase">How to Regulate Stablecoin Risk: An Analysis based on Stable Asset Framework and Judicial Practice</span>.” *The Journal of FinTech* 5 (1): 2550006.

</div>

<div id="ref-ferranti25" class="csl-entry">

Ferranti, M. 2025. “<span class="nocase">Hedging Sanctions Risk: Cryptocurrency in Central Bank Reserves</span>.” *Journal of International Money and Finance* 159: 103433.

</div>

<div id="ref-fatf21" class="csl-entry">

Financial Action Task Force. 2021. *<span class="nocase">Updated Guidance for a Risk-Based Approach to Virtual Assets and Virtual Asset Service Providers</span>*. FATF. <https://www.fatf-gafi.org/en/publications/Fatfrecommendations/Guidance-rba-virtual-assets-2021.html>.

</div>

<div id="ref-fatfdefi26" class="csl-entry">

Financial Action Task Force. 2026a. *<span class="nocase">Targeted Report on Regulatory Challenges from Decentralised Finance (DeFi)</span>*. FATF. <https://www.fatf-gafi.org/en/publications/Virtualassets/targeted-report-decentralised-finance-2026.html>.

</div>

<div id="ref-fatfstable26" class="csl-entry">

Financial Action Task Force. 2026b. *<span class="nocase">Targeted Report on Stablecoins and Unhosted Wallets: Peer-to-Peer Transactions</span>*. FATF. <https://www.fatf-gafi.org/en/publications/Virtualassets/targeted-report-stablecoins-unhosted-wallets.html>.

</div>

<div id="ref-finck18" class="csl-entry">

Finck, M. 2018. *<span class="nocase">Blockchain Regulation and Governance in Europe</span>*. Cambridge University Press.

</div>

<div id="ref-frowis20" class="csl-entry">

Fröwis, M., T. Gottschalk, B. Haslhofer, C. Rückert, and P. Pesch. 2020. “<span class="nocase">Safeguarding the Evidential Value of Forensic Cryptocurrency Investigations</span>.” *Forensic Science International: Digital Investigation* 33: 200902.

</div>

<div id="ref-gneiting07" class="csl-entry">

Gneiting, T., and A. E. Raftery. 2007. “<span class="nocase">Strictly Proper Scoring Rules, Prediction, and Estimation</span>.” *Journal of the American Statistical Association* 102 (477): 359–78.

</div>

<div id="ref-multisigsource" class="csl-entry">

Gnosis. 2026. *<span class="nocase">MultiSigWallet: deployed owner-wallet source, Ethereum 0xC6CDe7C39eB2f0F0095F41570af89eFC2C1Ea828</span>*. Solidity v0.4.16; verified source retrieved via Etherscan. [https://etherscan.io/address/0xC6CDe7C39eB2f0F0095F41570af89eFC2C1Ea828\\#code](https://etherscan.io/address/0xC6CDe7C39eB2f0F0095F41570af89eFC2C1Ea828\#code).

</div>

<div id="ref-gorton23" class="csl-entry">

Gorton, G. B., and J. Y. Zhang. 2023. “Taming Wildcat Stablecoins.” *University of Chicago Law Review* 90 (3): 909–71. <https://chicagounbound.uchicago.edu/uclrev/vol90/iss3/3/>.

</div>

<div id="ref-heimbach23" class="csl-entry">

Heimbach, L., L. Kiffer, C. Ferreira Torres, and R. Wattenhofer. 2023. “<span class="nocase">Ethereum’s Proposer-Builder Separation: Promises and Realities</span>.” *Proc. ACM Internet Measurement Conference (IMC ’23)*, 406–20.

</div>

<div id="ref-kaplan58" class="csl-entry">

Kaplan, E. L., and P. Meier. 1958. “<span class="nocase">Nonparametric Estimation from Incomplete Observations</span>.” *Journal of the American Statistical Association* 53 (282): 457–81.

</div>

<div id="ref-kitagawa55" class="csl-entry">

Kitagawa, E. M. 1955. “<span class="nocase">Components of a Difference Between Two Rates</span>.” *Journal of the American Statistical Association* 50 (272): 1168–94.

</div>

<div id="ref-kunsch89" class="csl-entry">

Künsch, H. R. 1989. “<span class="nocase">The Jackknife and the Bootstrap for General Stationary Observations</span>.” *The Annals of Statistics* 17 (3): 1217–41.

</div>

<div id="ref-ma23" class="csl-entry">

Ma, F., M. Ren, L. Ouyang, et al. 2023. “<span class="nocase">Pied-Piper: Revealing the Backdoor Threats in Ethereum ERC Token Contracts</span>.” *ACM Transactions on Software Engineering and Methodology* 32 (3): 1–24.

</div>

<div id="ref-mahrous25" class="csl-entry">

Mahrous, A., M. Caprolu, and R. Di Pietro. 2025. “<span class="nocase">SoK: A Structured Analysis of Economic and Technical Stablecoin-Related Research</span>.” *Proc. IEEE International Conference on Blockchain and Cryptocurrency (ICBC)*, 1–21.

</div>

<div id="ref-mahrous26" class="csl-entry">

Mahrous, A., M. Caprolu, and R. Di Pietro. 2026. “<span class="nocase">Stablecoins: Fundamentals, Emerging Issues, and Open Challenges</span>.” *International Review of Economics & Finance* 111: 105665.

</div>

<div id="ref-marubini95" class="csl-entry">

Marubini, E., and M. G. Valsecchi. 1995. *<span class="nocase">Analysing Survival Data from Clinical Trials and Observational Studies</span>*. Wiley.

</div>

<div id="ref-olszewski25" class="csl-entry">

Olszewski, D., T. Tucker, K. R. B. Butler, and P. Traynor. 2025. “<span class="nocase">SoK: Towards a Unified Approach to Applied Replicability for Computer Security</span>.” *Proc. 34th USENIX Security Symposium*, 469–88. <https://www.usenix.org/conference/usenixsecurity25/presentation/olszewski>.

</div>

<div id="ref-putter07" class="csl-entry">

Putter, H., M. Fiocco, and R. B. Geskus. 2007. “<span class="nocase">Tutorial in Biostatistics: Competing Risks and Multi-State Models</span>.” *Statistics in Medicine* 26 (11): 2389–430.

</div>

<div id="ref-mica23" class="csl-entry">

*<span class="nocase">Regulation (EU) 2023/1114 of the European Parliament and of the Council of 31 May 2023 on markets in crypto-assets (MiCA)</span>*. 2023. Official Journal of the European Union, L 150, pp. 40–205. <https://eur-lex.europa.eu/eli/reg/2023/1114/oj>.

</div>

<div id="ref-safesignatures" class="csl-entry">

Safe. 2026. *<span class="nocase">Gas-less Signatures</span>*. Official documentation. <https://help.safe.global/articles/4956631541-gas-less-signatures>.

</div>

<div id="ref-salehi23" class="csl-entry">

Salehi, M., J. Clark, and M. Mannan. 2023. “<span class="nocase">Not So Immutable: Upgradeability of Smart Contracts on Ethereum</span>.” In *Financial Cryptography and Data Security. FC 2022 International Workshops*. Lecture Notes in Computer Science. Springer.

</div>

<div id="ref-tashman00" class="csl-entry">

Tashman, L. J. 2000. “<span class="nocase">Out-of-sample tests of forecasting accuracy: An analysis and review</span>.” *International Journal of Forecasting* 16 (4): 437–50.

</div>

<div id="ref-tethercontract" class="csl-entry">

Tether. 2017. *<span class="nocase">TetherToken deployed contract source, Ethereum 0xdAC17F958D2ee523a2206206994597C13D831ec7</span>*. Solidity v0.4.18; verified source retrieved via Etherscan. [https://etherscan.io/address/0xdAC17F958D2ee523a2206206994597C13D831ec7\\#code](https://etherscan.io/address/0xdAC17F958D2ee523a2206206994597C13D831ec7\#code).

</div>

<div id="ref-tronethcall" class="csl-entry">

TRON Protocol. 2026. *Eth_call: Java-Tron JSON-RPC Documentation*. Online documentation. <https://tronprotocol.github.io/documentation-en/api/json-rpc/smart-contract/eth_call/>.

</div>

<div id="ref-vanloon24" class="csl-entry">

**Van Loon v. Department of the Treasury*, 122 F.4th 549 (5th Cir. 2024)*. n.d. <https://www.ca5.uscourts.gov/opinions/pub/23/23-50669-CV0.pdf>.

</div>

<div id="ref-wahrstatter24" class="csl-entry">

Wahrstätter, A., J. Ernstberger, A. Yaish, et al. 2024. “Blockchain Censorship.” *Proc. ACM Web Conference (WWW ’24)*, 1632–43.

</div>

<div id="ref-walch19" class="csl-entry">

Walch, A. 2019. “<span class="nocase">Deconstructing ‘Decentralization’: Exploring the Core Claim of Crypto Systems</span>.” In *Cryptoassets: Legal, Regulatory, and Monetary Perspectives*, edited by C. Brummer. Oxford University Press.

</div>

<div id="ref-wu26" class="csl-entry">

Wu, D., Y. Bai, S. Ren, et al. 2026. *<span class="nocase">Ordering Power is Sanctioning Power: Sanction-Evasion MEV and the Limits of On-Chain Enforcement</span>*. arXiv:2603.27739. <https://arxiv.org/abs/2603.27739>.

</div>

<div id="ref-yanai26" class="csl-entry">

Yanai, N., N. Nishida, and Y. Unagami. 2026. “<span class="nocase">The Backdoor Injures Its Cryptocurrency: An Empirical Study of Backdoor Attacks on Ethereum Smart Contracts</span>.” *Distributed Ledger Technologies: Research and Practice*.

</div>

<div id="ref-zetzsche21" class="csl-entry">

Zetzsche, D. A., F. Annunziata, D. W. Arner, and R. P. Buckley. 2021. “<span class="nocase">The Markets in Crypto-Assets regulation (MiCA) and the EU digital finance strategy</span>.” *Capital Markets Law Journal* 16 (2): 203–25.

</div>

</div>
