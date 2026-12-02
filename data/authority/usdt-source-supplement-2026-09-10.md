# USDT Ethereum: bounded source-level control-route supplement

This is a separately dated source inspection, not a reconstruction of state at an
earlier block. It supplements the declaration-level survey with the specific
function bodies needed to follow one blacklist authorization route and the two
ordinary ERC-20 transfer entry points. It does not change the audit census or
certify that all possible routes have been enumerated.

## Acquisition and source identity

The source text was decoded from `editor_contractJsonData` on the two deployments'
Etherscan pages. Both pages displayed **Source Code Verified — Exact Match**. This
is Etherscan's verification claim; no independent compilation/bytecode comparison
was performed here. Full-source hashes below refer to the decoded UTF-8 source
text before selection, not the HTML page. The full HTML and source are not
included; the excerpts retain their spelling and indentation, with CRLF changed
to LF. Source line numbers are one-based in the decoded source. Code-fence hashes
in the regression fixture exclude the final newline before the closing fence.

### Token source identity

- Chain: Ethereum mainnet (chain ID 1).
- Address: `0xdAC17F958D2ee523a2206206994597C13D831ec7`.
- URL: <https://etherscan.io/address/0xdAC17F958D2ee523a2206206994597C13D831ec7#code>.
- Retrieved: `2026-09-10T10:20:24.983738+00:00` (download completion time).
- Contract/source: `TetherToken` / `TetherToken.sol`.
- Compiler: `v0.4.18+commit.9cf6e910`; optimization disabled, 0 runs.
- Etherscan license field: `-NA-`; no source license header was present. The
  excerpts are not relicensed by this project; redistribution permission is not
  inferred from public availability or from another repository's license.
- HTML SHA-256: `90f1b504d7ef4c4bae642fdeea8ed3eaac073e0c72868e119cf181484738944d`.
- Full decoded source SHA-256 (CRLF): `36bf0b5747dfe7f79a03c9bc09af63e93e352d3c61199fbf025fd2c962b485f8`.
- Full decoded source SHA-256 (LF): `5429f8d3269ea4d70a3f35fc59ef765da3acfd9bd8c91d3c1829aca583bbc786`.
- Inheritance declaration: `contract TetherToken is Pausable, StandardToken, BlackList`.

### Recorded owner-wallet source identity

- Chain: Ethereum mainnet (chain ID 1).
- Address: `0xC6CDE7C39eB2f0F0095F41570af89eFC2C1Ea828`.
- URL: <https://etherscan.io/address/0xC6CDE7C39eB2f0F0095F41570af89eFC2C1Ea828#code>.
- Retrieved: `2026-09-10T10:20:25.573761+00:00` (download completion time).
- Contract/source: `MultiSigWallet` / `MultiSigWallet.sol`.
- Compiler: `v0.4.16+commit.d7661dd9`; optimization enabled, 200 runs.
- Source attribution: `Stefan George - <stefan.george@consensys.net>`.
- Etherscan license field: `-NA-`; no source license header was present. The
  upstream wallet family has public licensing information, but this inspection
  does not establish a license for this exact deployed-source version.
- HTML SHA-256: `2a9da8b8cb9491c912e315ae91b86b27308ae79eeb70ade18047a787783c8fee`.
- Full decoded source SHA-256 (CRLF): `d32b36c1e49c5aa7cc6c74e87fe7c94b4529a6ece071b22318beb0d1667d8b20`.
- Full decoded source SHA-256 (LF): `016046603eaa44f2be0c842c56f70f3a91149969a448b38510034ba42003722f`.

## What the source and earlier reads jointly support

The earlier `results/cross_issuer_survey.json` USDT record gives `owner()` as the
wallet above, `required()` as 3, and six distinct `getOwners()` addresses. Its
`addBlackList` declaration starts at source line 277, matching this independently
retrieved source. The wallet declarations in `results/cross_issuer_aux.json`
likewise match the source starts at lines 184, 194, and 219 below.

For a fixed configuration consistent with those role reads, three distinct
recorded owner addresses can confirm a proposal carrying `addBlackList(h)` to the
token. The wallet counts confirmation bits only for its current owner array,
checks the recorded `required` threshold, and makes the external call as the
wallet. The token's `onlyOwner` guard then permits its blacklist assignment.
While the entry remains set, `transfer` by `h` and `transferFrom` with `h` as the
source revert at a blacklist guard **before** either normal or deprecated-route
dispatch. This is outgoing-transfer blocking, not a prohibition on receiving
tokens. It is a bounded source-level explanation, not an executed chain test or
an exhaustive minimal blocking family.

The persistence qualification matters: an authorized `removeBlackList(h)` can
clear the entry. The example assumes the role configuration remains unchanged
long enough to authorize and execute the proposal, adequate execution gas, and
successful execution of the blacklist call. It makes no claim about institutional
ownership of signing keys, other assets, off-chain redemption, successor-token
entry points called directly, or all privileged interventions.

**Snapshot limitation:** role, storage, and code probes in
`scripts/survey_issuers.py` originally used `latest`, with no per-read block
archived, so the September role reads, source retrieval, and gate-log cutoff were
not a common-block snapshot. The role, storage, and code probes have since been
re-read at the gate-log cutoff block, each value returned identically by two
archive endpoints (`results/authority_pinned_reads.json`, fields `ethereum.block`
and `ethereum.reads`). The pinned `owner()`, `required()`, and `getOwners()`
values equal those quoted above. Source retrieval remains separately dated, and
neither read proves that the same configuration held throughout the empirical
cohort.

## Token excerpts

### token.onlyOwner (lines 55-58)

```solidity
modifier onlyOwner() {
        require(msg.sender == owner);
        _;
    }
```

### token.whenNotPaused (lines 234-237)

```solidity
modifier whenNotPaused() {
    require(!paused);
    _;
  }
```

### token.addBlackList (lines 277-280)

```solidity
function addBlackList (address _evilUser) public onlyOwner {
        isBlackListed[_evilUser] = true;
        AddedBlackList(_evilUser);
    }
```

### token.removeBlackList (lines 282-285)

```solidity
function removeBlackList (address _clearedUser) public onlyOwner {
        isBlackListed[_clearedUser] = false;
        RemovedBlackList(_clearedUser);
    }
```

### token.transfer (lines 336-343)

```solidity
function transfer(address _to, uint _value) public whenNotPaused {
        require(!isBlackListed[msg.sender]);
        if (deprecated) {
            return UpgradedStandardToken(upgradedAddress).transferByLegacy(msg.sender, _to, _value);
        } else {
            return super.transfer(_to, _value);
        }
    }
```

### token.transferFrom (lines 346-353)

```solidity
function transferFrom(address _from, address _to, uint _value) public whenNotPaused {
        require(!isBlackListed[_from]);
        if (deprecated) {
            return UpgradedStandardToken(upgradedAddress).transferFromByLegacy(msg.sender, _from, _to, _value);
        } else {
            return super.transferFrom(_from, _to, _value);
        }
    }
```

## Owner-wallet excerpts

### wallet.ownerExists (lines 43-47)

```solidity
modifier ownerExists(address owner) {
        if (!isOwner[owner])
            throw;
        _;
    }
```

### wallet.notConfirmed (lines 61-65)

```solidity
modifier notConfirmed(uint transactionId, address owner) {
        if (confirmations[transactionId][owner])
            throw;
        _;
    }
```

### wallet.submitTransaction (lines 184-190)

```solidity
function submitTransaction(address destination, uint value, bytes data)
        public
        returns (uint transactionId)
    {
        transactionId = addTransaction(destination, value, data);
        confirmTransaction(transactionId);
    }
```

### wallet.confirmTransaction (lines 194-203)

```solidity
function confirmTransaction(uint transactionId)
        public
        ownerExists(msg.sender)
        transactionExists(transactionId)
        notConfirmed(transactionId, msg.sender)
    {
        confirmations[transactionId][msg.sender] = true;
        Confirmation(msg.sender, transactionId);
        executeTransaction(transactionId);
    }
```

### wallet.executeTransaction (lines 219-233)

```solidity
function executeTransaction(uint transactionId)
        public
        notExecuted(transactionId)
    {
        if (isConfirmed(transactionId)) {
            Transaction tx = transactions[transactionId];
            tx.executed = true;
            if (tx.destination.call.value(tx.value)(tx.data))
                Execution(transactionId);
            else {
                ExecutionFailure(transactionId);
                tx.executed = false;
            }
        }
    }
```

### wallet.isConfirmed (lines 238-250)

```solidity
function isConfirmed(uint transactionId)
        public
        constant
        returns (bool)
    {
        uint count = 0;
        for (uint i=0; i<owners.length; i++) {
            if (confirmations[transactionId][owners[i]])
                count += 1;
            if (count == required)
                return true;
        }
    }
```

### wallet.addTransaction (lines 260-274)

```solidity
function addTransaction(address destination, uint value, bytes data)
        internal
        notNull(destination)
        returns (uint transactionId)
    {
        transactionId = transactionCount;
        transactions[transactionId] = Transaction({
            destination: destination,
            value: value,
            data: data,
            executed: false
        });
        transactionCount += 1;
        Submission(transactionId);
    }
```
