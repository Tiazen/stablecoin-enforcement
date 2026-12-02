#!/usr/bin/env python3
"""Operation-indexed control-path evidence for the surveyed deployments.

Offline and pure. Reads the frozen cross-issuer artefacts, resolves every provenance
pointer in the audit spec against them, and writes `results/coalition_audit.json`.

The spec below is the audit: for each surveyed deployment and each operation o in
{transfer, redeem, withdraw}, recorded authorization requirements and their evidence.
Key-level requirements are separate from unresolved organizational attribution;
an optimistic entity lower bound is never a verified single-organization coalition.
A cell whose claim cannot be
resolved to a quoted declaration or an on-chain read inside a frozen artefact is
recorded with status "unbacked" and contributes no coalition.

State reads are dated. Every survey record and holder must carry the pinned Ethereum
block of `results/authority_pinned_reads.json`, and the Tron reading its recorded bracket
and the proof that ties it to the event snapshot; otherwise the audit is rejected. Each
deployment's transfer cell exports that block and its UTC date as `state_read`.

Provenance pointer syntax
    survey:<KEY>.<path>     results/cross_issuer_survey.json, record with that `key`
    aux:<KEY>.<path>        results/cross_issuer_aux.json
    windows:<path>          results/cross_issuer_windows.json
    tron:<path>             results/cross_issuer_tron.json
    pinned:<path>           results/authority_pinned_reads.json
    report:<substring>      results/cross_issuer.md must contain the substring
    doc:<KEY>#<excerpt>     data/terms/snapshots.json must hold the excerpt for that document

    <path> segments: `.field`, `[i]`, `[k=v]` (first element whose k equals v),
    `[k~v]` (first element whose k contains v), `` `literal key` ``.

Evidence tiers, kept strictly distinct because the paper's argument turns on the
difference between an operation governed by code and one governed by contract
    A  on-chain read: a quoted declaration or state read in a frozen JSON artefact
    R  reconstructed: the owner, signer set and threshold at a stated block, replayed from
       the creation transactions and every governance event up to it, equal to a later
       read of current state; and the gating function shown to be owner-only by
       simulation at head state on the code the creation transaction deployed. Used
       where no read of past state was obtained. The gate's declaration is read from
       verified source that compiles to the deployed code
    B  on-chain read quoted only in the frozen report results/cross_issuer.md
    D  documentary: a clause of the issuer's published terms, held as a short excerpt
       with the address, date and checksum of the snapshot it was taken from; the full
       texts are not redistributed. NEVER equivalent to tier A or B: a term records
       what the issuer says it may do, not a capability readable from the chain
    none of these  unbacked; the cell supports no claim

    python3 scripts/coalition_audit.py           verify pointers and write the audit
    python3 scripts/coalition_audit.py --check   verify only; exit 1 on any failure
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
SURVEY = ROOT / "results/cross_issuer_survey.json"
AUXF = ROOT / "results/cross_issuer_aux.json"
WINDOWS = ROOT / "results/cross_issuer_windows.json"
TRON = ROOT / "results/cross_issuer_tron.json"
REPORT = ROOT / "results/cross_issuer.md"
PINNED = ROOT / "results/authority_pinned_reads.json"
OUT = ROOT / "results/coalition_audit.json"

# Documentary sources: published issuer terms. The full snapshots stay with the authors;
# TERMS holds, per document, its address, dates, checksum and the excerpts the audit cites.
TERMS = ROOT / "data/terms/snapshots.json"
ARCHIVED = "data/terms/archived"  # raw pages of an independent archive, kept with the texts
WAYBACK = "https://archive.org/wayback/available"
# Set by the command line: resolve against the full texts, or ignore them as a public tree must.
MODE = {"full_text_pointers": False, "excerpts_only": False}
DOCS = {
    "circle-usdc-terms": {
        "issuer": "Circle",
        "path": "data/terms/usdc_terms_20260909.txt",
        "title": "Circle, USDC Terms",
        "url": "https://www.circle.com/legal/usdc-terms",
        "document_date": "last updated 12 December 2025",
        "accessed": "2026-09-09",
        "bib_key": "circle25",
    },
    "circle-eurc-terms": {
        "issuer": "Circle",
        "path": "data/terms/eurc_terms_20260909.txt",
        "title": "Circle, EURC Terms",
        "url": "https://www.circle.com/legal/eurc-terms",
        "document_date": "last updated 12 December 2025",
        "accessed": "2026-09-09",
        "bib_key": "circleeurc25",
    },
    "tether-tos": {
        "issuer": "Tether",
        "path": "data/terms/tether_tos_20260909.txt",
        "title": "Tether, Token Terms of Sale and Service",
        "url": "https://tether.to/en/legal/",
        "document_date": "last updated 26 February 2026",
        "accessed": "2026-09-09",
        "bib_key": "tetherterms26",
    },
}
BIB = ROOT / "latex/references.bib"

# --------------------------------------------------------------------- pointers


def _load():
    survey = json.loads(SURVEY.read_text())
    aux = json.loads(AUXF.read_text())
    docs = {}
    for key, meta in DOCS.items():
        pth = ROOT / meta["path"]
        # newline="" keeps the bytes' line ends, so recorded offsets hold on any platform.
        docs[key] = pth.open(newline="").read() if pth.exists() else None
    return {
        "survey": {r["key"]: r for r in survey},
        "aux": {r["key"]: r for r in aux},
        "windows": json.loads(WINDOWS.read_text()),
        "tron": json.loads(TRON.read_text()),
        "pinned": json.loads(PINNED.read_text()),
        "report": REPORT.read_text(),
        "docs": docs,
        "terms": json.loads(TERMS.read_text()) if TERMS.exists() else None,
    }


ART = _load()


def _step(node, seg):
    """One path segment: `name`, `` `literal key` ``, `[3]`, `[k=v]`, `[k~v]`."""
    if seg.startswith("`"):
        return node[seg[1:-1]]
    if seg.startswith("["):
        body = seg[1:-1]
        if "=" in body:
            k, v = body.split("=", 1)
            for el in node:
                if str(el.get(k)) == v:
                    return el
            raise KeyError(f"no element with {k}={v}")
        if "~" in body:
            k, v = body.split("~", 1)
            for el in node:
                if v in str(el.get(k, "")):
                    return el
            raise KeyError(f"no element whose {k} contains {v!r}")
        return node[int(body)]
    return node[seg]


def _split(path):
    """Path segments. A segment wrapped in backticks is a literal dict key, which is
    how `role_views` entries such as `ASSET_PROTECTION_ROLE[0]` are addressed."""
    segs, buf = [], ""
    i = 0
    while i < len(path):
        c = path[i]
        if c == "`":
            if buf:
                segs.append(buf)
                buf = ""
            j = path.index("`", i + 1)
            segs.append(path[i:j + 1])
            i = j + 1
            if i < len(path) and path[i] == ".":
                i += 1
            continue
        if c == "." and buf and not buf.startswith("["):
            segs.append(buf)
            buf = ""
        elif c == "[":
            if buf:
                segs.append(buf)
            depth, j = 1, i + 1
            while depth:
                if path[j] == "[":
                    depth += 1
                elif path[j] == "]":
                    depth -= 1
                j += 1
            segs.append(path[i:j])
            buf = ""
            i = j
            if i < len(path) and path[i] == ".":
                i += 1
            continue
        elif c == "." and not buf:
            pass
        else:
            buf += c
        i += 1
    if buf:
        segs.append(buf)
    return segs


def resolve(ref: str):
    """Resolve a pointer to a value, or raise."""
    kind, rest = ref.split(":", 1)
    if kind == "report":
        return rest if rest in ART["report"] else None
    if kind == "doc":
        key, _, clause = rest.partition("#")
        if key not in DOCS:
            raise KeyError(f"unknown document {key!r}")
        if MODE["full_text_pointers"]:
            return clause if clause in ART["docs"][key] else None
        if ART["terms"] is None:
            raise FileNotFoundError(f"excerpts missing: {TERMS.relative_to(ROOT)}")
        held = {e["text"] for e in ART["terms"]["documents"][key]["excerpts"]}
        return clause if clause in held else None
    if kind in ("survey", "aux"):
        key, _, path = rest.partition(".")
        node = ART[kind][key]
    elif kind in ("windows", "tron", "pinned"):
        node, path = ART[kind], rest
    else:
        raise ValueError(f"unknown artefact {kind!r} in {ref!r}")
    for seg in _split(path):
        node = _step(node, seg)
    return node


FAILURES: list[str] = []
CHECKED: list[str] = []


def p(ref: str, expect=None):
    """A checked provenance entry. `expect`: scalar equality, {'len': n},
    {'contains': s}, {'null': True}, or None for 'resolves and is not null'."""
    CHECKED.append(ref)
    try:
        got = resolve(ref)
    except Exception as exc:  # noqa: BLE001 - the message is the report
        FAILURES.append(f"{ref}: unresolvable ({exc})")
        return {"ref": ref, "expect": expect, "ok": False}
    ok = True
    if isinstance(expect, dict) and expect.get("null"):
        ok = got is None
    elif expect is None:
        ok = got is not None
    elif isinstance(expect, dict) and "len" in expect:
        ok = hasattr(got, "__len__") and len(got) == expect["len"]
    elif isinstance(expect, dict) and "contains" in expect:
        ok = expect["contains"] in str(got)
    elif isinstance(expect, str) and isinstance(got, str):
        ok = got.strip().lower() == expect.strip().lower()
    else:
        ok = got == expect
    if not ok:
        FAILURES.append(f"{ref}: expected {expect!r}, artefact holds {got!r}")
    return {"ref": ref, "expect": expect, "ok": ok}


def rep(substr: str):
    """Tier-B provenance: the frozen report must carry this exact substring."""
    return p("report:" + substr, substr)


def dq(doc_key: str, clause: str):
    """Tier-D provenance: the excerpts of record must hold this clause verbatim."""
    return p(f"doc:{doc_key}#{clause}", clause)


def bib_ok(key: str) -> bool:
    return BIB.exists() and ("{" + key + ",") in BIB.read_text()


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _plain(text: str) -> str:
    """Text as compared across copies: entities decoded, every run of white space one space."""
    import html
    return " ".join(html.unescape(text).replace("\u00a0", " ").split())


def _page_readings(raw: bytes):
    """Visible text of an archived HTML page, with tags dropped and with tags as spaces."""
    import gzip
    page = (gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw).decode("utf-8", "replace")
    body = re.sub(r"(?s)<(script|style)\b.*?</\1>", " ", page)
    return [_plain(re.sub(r"<[^>]+>", gap, body)) for gap in ("", " ")]


def check_terms():
    """Verify the excerpts of record: each against its own checksum and against the pointers
    that cite it; and, where the full snapshot is on this machine, the snapshot's checksum
    and each excerpt at its recorded place. Returns what could be verified."""
    terms = ART["terms"]
    if terms is None:
        FAILURES.append(f"terms: {TERMS.relative_to(ROOT)} is missing")
        return {"excerpts": 0, "full_texts_verified": 0, "documents": len(DOCS)}
    cited = {ref for ref in CHECKED if ref.startswith("doc:")}
    held, full = set(), 0
    for key, doc in terms["documents"].items():
        text = None if MODE["excerpts_only"] else ART["docs"].get(key)
        if text is not None:
            full += 1
            raw = text.encode()
            if (hashlib.sha256(raw).hexdigest(), len(raw)) != (
                    doc["snapshot"]["sha256"], doc["snapshot"]["bytes"]):
                FAILURES.append(f"terms: the snapshot of {key} on this machine is not the one "
                                "the excerpts were taken from")
        for excerpt in (*doc["excerpts"], doc["document_date_line"]):
            if _sha(excerpt["text"]) != excerpt["sha256"]:
                FAILURES.append(f"terms: an excerpt of {key} does not match its checksum")
            start, end = excerpt["characters"]
            if text is not None and (
                    text[start:end] != excerpt["text"] or excerpt["lines"] != [
                        text.count("\n", 0, start) + 1, text.count("\n", 0, end) + 1]):
                FAILURES.append(f"terms: an excerpt of {key} is not at its recorded place")
        held |= {f"doc:{key}#{e['text']}" for e in doc["excerpts"]}
    if held != cited:
        FAILURES.append(f"terms: {len(held ^ cited)} excerpts are held without a pointer or "
                        "cited without being held")
    return {"excerpts": len(held), "full_texts_verified": full,
            "documents": len(terms["documents"])}


def _archived_copy(key, meta, texts, old, lookup):
    """The independent archive's copy nearest the fetch date, and whether each excerpt occurs
    in it. Read-only: nothing is submitted for archiving. Without `lookup` the recorded
    answer is kept and, if the page is still on this machine, checked again."""
    import time
    import urllib.parse
    import urllib.request

    def get(url):
        request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(request, timeout=90) as response:
            data = response.read()
        time.sleep(1)
        return data
    copy = dict(old or {})
    if lookup:
        wanted = meta["accessed"].replace("-", "")
        query = f"{WAYBACK}?url={urllib.parse.quote(meta['url'], safe='')}&timestamp={wanted}"
        answer = json.loads(get(query))
        closest = (answer.get("archived_snapshots") or {}).get("closest")
        copy = {"archive": "Internet Archive", "lookup": query,
                "looked_up_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "found": bool(closest and closest.get("available"))}
        if copy["found"]:
            stamp = closest["timestamp"]
            copy |= {"url": closest["url"].replace("http://", "https://", 1),
                     "timestamp": stamp, "http_status": closest["status"],
                     "utc": f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}T{stamp[8:10]}:{stamp[10:12]}"
                            f":{stamp[12:14]}Z",
                     "page_file": f"{ARCHIVED}/{key}_{stamp}.raw"}
            page = ROOT / copy["page_file"]
            if not page.exists():
                page.parent.mkdir(parents=True, exist_ok=True)
                page.write_bytes(get(f"https://web.archive.org/web/{stamp}id_/{meta['url']}"))
    if copy.get("found") and (ROOT / copy["page_file"]).exists():
        raw = (ROOT / copy["page_file"]).read_bytes()
        readings = _page_readings(raw)
        copy |= {"page_sha256": hashlib.sha256(raw).hexdigest(), "page_bytes": len(raw),
                 "page_redistributed": False,
                 "comparison": "the excerpt, with white space collapsed, occurs in the page's "
                 "text after markup is removed and entities are decoded",
                 "excerpts_found": {_sha(text): any(_plain(text) in r for r in readings)
                                    for text in texts}}
    return copy


def write_excerpts(deps, lookup):
    """Rebuild TERMS from the full snapshots on this machine and the clauses the audit cites."""
    old = (ART["terms"] or {}).get("documents", {})
    cited = {}
    for dep in deps:
        for operation, cell in dep["operations"].items():
            for ref in _refs(cell):
                if ref.startswith("doc:"):
                    key, _, clause = ref[4:].partition("#")
                    cited.setdefault(key, {}).setdefault(clause, set()).add(
                        f"{dep['id']}.{operation}")

    def located(text, passage, start=None):
        if start is None:
            start = text.index(passage)
            if text.count(passage) != 1:
                raise SystemExit(f"an excerpt is not unique in its snapshot: {passage[:60]!r}")
        end = start + len(passage)
        return {"text": passage, "sha256": _sha(passage), "characters": [start, end],
                "lines": [text.count("\n", 0, start) + 1, text.count("\n", 0, end) + 1]}
    documents = {}
    for key, meta in DOCS.items():
        text = ART["docs"][key]
        if text is None:
            raise SystemExit(f"{meta['path']} is not on this machine: the excerpts are rebuilt "
                             "from the full snapshots only")
        header = dict(line[2:].split(": ", 1) for line in text.splitlines()[:6] if ": " in line)
        fetched, _, method = header["fetched"].partition(" (")
        if (header["source"], fetched) != (meta["url"], meta["accessed"]):
            raise SystemExit(f"{meta['path']}: its header names another address or date")
        body = text.index("\n---")  # our header ends here; the date line is the document's
        dated = re.search(r"Last [Uu]pdated:\s*[A-Z][a-z]+ \d{1,2}, \d{4}", text[body:])
        excerpts = [located(text, clause) | {"cited_by": sorted(where)}
                    for clause, where in cited.get(key, {}).items()]
        excerpts.sort(key=lambda e: e["characters"])
        date_line = located(text, dated.group(0), body + dated.start())
        raw = text.encode()
        documents[key] = {
            "issuer": meta["issuer"], "title": meta["title"], "url": meta["url"],
            "document_date": meta["document_date"], "document_date_line": date_line,
            "fetched": fetched, "fetch_method": method.rstrip(")"),
            "bib_key": meta["bib_key"],
            "snapshot": {"file": meta["path"], "redistributed": False,
                         "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw),
                         "lines": text.count("\n"),
                         "locations": "characters are offsets in the UTF-8 decoded file, end "
                         "exclusive; lines are numbered from 1"},
            "excerpts": excerpts,
            "archived_copy": _archived_copy(
                key, meta, [e["text"] for e in (*excerpts, date_line)],
                (old.get(key) or {}).get("archived_copy"), lookup),
        }
    TERMS.write_text(json.dumps({
        "what_this_is": "references to the issuer terms the audit cites as documentary "
        "evidence: address, dates, checksum and length of each snapshot as held by the "
        "authors, and each cited clause as a short verbatim excerpt with its place in the "
        "snapshot and its own checksum. The full texts are not redistributed",
        "generated_by": "scripts/coalition_audit.py --excerpts",
        "documents": documents}, indent=1, ensure_ascii=False) + "\n")
    print(f"wrote {TERMS.relative_to(ROOT)}")


def tron_rebuilt():
    """(equals the head read, event list complete) for the replayed Tron configuration."""
    rebuilt = ART["pinned"]["tron"]["reconstruction"]
    checks = rebuilt["event_completeness"]
    return (all(rebuilt["equals_head_read"].values()),
            all(c["returned"] for c in checks["canaries"])
            and checks["full_node_receipts_match"] and checks["earlier_capture_match"]
            and checks["wallet_call_ledger"]["holds"]
            and all(g["as_signer"]["reverted"] and not g["as_wallet"]["reverted"]
                    for g in checks["self_call_gate"])
            and checks["event_emission_sites"]["equal"])


def tron_gate_shown():
    """addBlackList is owner-only in simulation, called by the replayed owner, on the code
    the creation transaction deployed, with the token not deprecated."""
    tron = ART["pinned"]["tron"]
    gate, token = tron["blacklist_gate"], tron["reconstruction"]["token"]
    return (gate["holds"] and gate["calls"][0]["caller"] == token["owner"]
            and gate["contract"] == token["address"]
            and token["code_at_head"]["is_in_creation_code"] and not token["deprecated"])


def tron_transfer_tier():
    """R only while everything its definition states holds; otherwise the report tier."""
    return "R" if all(tron_rebuilt()) and tron_gate_shown() and tron_source_closed() else "B"


def tron_source_closed():
    """Outside the constructors, every write of the wallet's owners and quorum and of the
    token's owner and forwarding flag is gated and logs its governance event, in held source
    that compiles to the deployed code, which holds no opcode that could replace it."""
    closure = ART["pinned"]["tron"]["source_closure"]
    ok = closure["holds"]
    for where in ("wallet", "token"):
        row = closure[where]
        texts = {}
        for name, held in row["files"].items():
            raw = (ROOT / held["path"]).read_bytes()
            ok &= hashlib.sha256(raw).hexdigest() == held["sha256"]
            texts[name] = raw.decode().splitlines()
        outside = [w for w in row["writes"] if not w["constructor"] and w["required_events"]]
        ok &= bool(outside) and all(row["checks"].values())
        ok &= row["compilation"]["identical_up_to_metadata_hash"]
        ok &= not any(row["opcodes"][op] for op in (
            "CALLCODE", "DELEGATECALL", "CREATE", "CREATE2", "SELFDESTRUCT"))
        for w in row["writes"]:
            # The recorded line of the held file must carry the recorded statement.
            ok &= "".join(w["statement"].split()) in "".join(texts[w["file"]][w["line"] - 1].split())
            if w in outside:
                ok &= w["gated"] and bool(set(w["required_events"]) & set(w["always_emits"]))
        ok &= all(w["constructor"] for w in row["writes"]
                  if w["required_events"] and w not in outside)
    return bool(ok)


def tron_read_dated():
    """The unpinned capture's counter lies between two consecutive submissions that follow
    the reconstruction block, and its values are the derived configuration."""
    tron = ART["pinned"]["tron"]
    read, rebuilt = tron["earlier_state_read"], tron["reconstruction"]
    low, high, span = read["lower_bound"], read["upper_bound"], read["read_interval"]
    capture = json.loads((ROOT / read["capture"]["file"]).read_text())
    counter = tron["source_closure"]["wallet"]["counter"]
    return bool(
        read["holds"] and all(read["checks"].values())
        and low["submission"] + 1 == high["submission"] == capture["transaction_count"]
        and (span["first_block"], span["last_block"]) == (low["number"], high["number"] - 1)
        and rebuilt["block"]["number"] < low["number"] < high["number"]
        <= read["governance_event_search_reached_block"]
        and not read["governance_events_between_reconstruction_and_upper_bound"]
        and (capture["owner"], capture["required"], capture["signers"]) == (
            rebuilt["token"]["owner"], rebuilt["wallet"]["required"], rebuilt["wallet"]["owners"])
        and counter["only_increments_by_one"] and counter["logged_with"] == ["Submission"])


# --------------------------------------------------------------- audit spec


def C(entities, mechanism, quoted, scope, notice, key_level, prov, tier="A", note=None,
      unverified_reason=None):
    """One evidenced control path, not a proved minimal organizational coalition."""
    documentary = tier == "D"
    upgrade_path = any(term in mechanism for term in (
        "implementation replacement", "implementation swap", "replacing the implementation",
    ))
    key_status = ("not_applicable" if documentary else "unresolved"
                  if key_level["min_keys"] is None else "recorded" if tier == "A"
                  else "reported")
    cell = {
        "operator_labels": entities,
        "entity_coalition": {
            "status": "documentary_party" if documentary else "unresolved",
            "verified_organization_count": None,
            "optimistic_organization_lower_bound": None if documentary else 1,
            "documentary_party_count": len(entities) if documentary else None,
            "scope": ("The terms name the issuer's contractual discretion, not its signing "
                      "arrangement." if documentary else
                      "One organization is an optimistic attribution scenario. Unattributed "
                      "signers may belong to independent organizations, and one signing key "
                      "may itself be jointly controlled. No organizational upper bound or "
                      "legal reach is established by the key count."),
        },
        "mechanism": mechanism,
        "quoted": quoted,
        "scope": scope,
        "notice": notice,
        "key_coalition": dict(key_level, evidence_status=key_status, evidence_tier=tier),
        "tier": tier,
        "provenance": prov,
    }
    if upgrade_path:
        cell["upgrade_scope"] = {
            "path_observed": True,
            "arbitrary_blocking_replacement_proved": False,
            "qualification": "An observed upgrade pointer or replacement function is not "
            "proof that an authorized coalition can install blocking code on every exit "
            "route. Guards, allowed replacements and mandatory dependencies need checking; "
            "a safety-preserving upgrade path need not confer blocking power.",
        }
        unverified_reason = cell["upgrade_scope"]["qualification"]
    if unverified_reason:
        cell["blocking_capability"] = "unverified"
        cell["unverified_reason"] = unverified_reason
    if note:
        cell["note"] = note
    return cell


def K(threshold, signers, arrangement, min_keys=None, kind="authorization"):
    return {
        "threshold": threshold,
        "signers": signers,
        "arrangement": arrangement,
        "min_keys": threshold if min_keys is None else min_keys,
        "kind": kind,
    }


SINGLE = K(1, 1, "single externally owned account, one transaction")
UNBACKED_OFFCHAIN_REDEEM = {
    "status": "unbacked",
    "M": [],
    "why": "primary redemption for this issuer is an off-chain contractual channel; "
    "no frozen artefact records its gate, its parties or its refusal conditions",
}
UNBACKED_NO_CUSTODY_READ = {
    "status": "unbacked",
    "M": [],
    "why": "no read of the custody arrangement holding the settlement asset exists in "
    "any frozen artefact",
}

DOC_KEYS = K(None, None, "not applicable: a contractual power of the issuer, not a "
                        "key-guarded contract function")


AMENDMENT = {
    "circle-usdc-terms":
        "Section 26 of these Terms governs how these Terms may be changed over time",
    "circle-eurc-terms":
        "Section 26 of these Terms governs how these Terms may be changed over time",
    "tether-tos":
        "These Terms may be amended, changed, or updated by Tether at any time and "
        "without prior notice to you",
}


def doc_redeem(entity, doc, clauses, eligibility, exercised=None, note=None):
    """A tier-D redeem cell: the coalition is the issuer as a single entity, and the
    provenance is a clause of its published terms, held as an excerpt of record."""
    cell = {
        "status": "documentary",
        "M": [
            C(
                [entity],
                "contractual refusal or suspension of redemption, reserved to the "
                "issuer's sole discretion by its published terms",
                clauses[0][1],
                "per-holder and global",
                "none: a contractual decision leaves no on-chain record before it "
                "takes effect",
                DOC_KEYS,
                [dq(doc, c) for _, c in clauses],
                tier="D",
                note=note,
            )
        ],
        "document": doc,
        "clauses": [{"locator": loc, "quoted": c} for loc, c in clauses],
        "route_eligibility": eligibility[0],
        "provenance_eligibility": [dq(doc, eligibility[1])],
        "tier_caveat": "documentary, not an on-chain read: the clause records a power "
        "the issuer reserves, so it establishes who may refuse redemption and on what "
        "stated grounds, never a capability verifiable from chain state",
        "issuer_may_amend": "the document itself reserves the power to change it, so a "
        "tier-D cell is evidence about a text the controlling entity can rewrite",
        "provenance_amendment": [dq(doc, AMENDMENT[doc])],
    }
    if exercised:
        cell["exercised"] = exercised[0]
        cell["provenance_exercised"] = [dq(doc, exercised[1])]
    return cell


def tether_redeem():
    return doc_redeem(
        "TETHER",
        "tether-tos",
        [
            ("clause 6, Suspension of Services",
             "Tether may delay or suspend your access to the Site or the Services "
             "(including in respect of purchases and redemptions), and through that "
             "your ability to interact with the Site or the Services at its sole "
             "discretion"),
            ("clause 2, Right to Use the Service",
             "Tether may suspend or terminate your access to the Site or any of the "
             "Services, freeze any Tether Tokens held by you, or terminate your "
             "Tether Token Wallet"),
            ("clause 4.1, Issuances and Redemptions",
             "The right to purchase Tether Tokens or have Tether Tokens redeemed is "
             "a contractual right personal to you"),
        ],
        ("redemption is open only to verified customers, and U.S. persons are "
         "Prohibited Persons, so for most holders of the surveyed token the "
         "redemption route does not exist and the operation is excluded rather than "
         "blocked",
         "In order to cause Tether Tokens to be issued or redeemed by Tether, you "
         "must be a verified customer of Tether"),
        exercised=(
            "the power has been exercised at chain granularity: redemption of the "
            "token was withdrawn on five blockchains with effect from 1 September "
            "2025, which is a documented refusal of a whole redemption channel "
            "rather than a reserved right",
            "on the Omni, Bitcoin Cash SLP, Kusama, EOS, and Algorand blockchains "
            "effective as of September 1, 2025"),
        note="the same terms also reserve the power to freeze tokens held by a "
        "holder, which is the contractual counterpart of the on-chain blacklist "
        "already recorded under transfer",
    )


CIRCLE_REDEEM_CLAUSES = {
    "USDC": (
        "circle-usdc-terms",
        [
            ("section 17, Right to Change/Remove Features or Suspend/Delay "
             "Transactions",
             "decline to process any issuance or redemption without prior notice and "
             "may limit or suspend your use of one or more USDC Services at any "
             "time, in our sole discretion"),
            ("section 13, Blocked Addresses & Forfeited Funds",
             "you may forfeit any rights associated with your USDC, including the "
             "ability to redeem USDC for USD"),
            ("section 13, Claim on funds",
             "no action, pending or otherwise, by a regulator, law enforcement or a "
             "court of competent jurisdiction that would restrict redemption"),
        ],
        ("redemption is open only to holders of a Circle Mint account in good "
         "standing, so for a holder without one the redemption route does not exist "
         "and the operation is excluded rather than blocked",
         "You may not redeem USDC with Circle unless and until you open a Circle "
         "Mint account"),
    ),
    "EURC": (
        "circle-eurc-terms",
        [
            ("section 17, Right to Change/Remove Features or Suspend/Delay "
             "Transactions",
             "decline to process any purchase or sale without prior notice and may "
             "limit or suspend your use of one or more EURC Services at any time, in "
             "our sole discretion"),
            ("section 13, Blocked Addresses & Forfeited Funds",
             "you may forfeit any rights associated with your EURC, including the "
             "ability to redeem EURC for euro"),
            ("section 13, Claim on funds",
             "no action, pending or otherwise, by a regulator, law enforcement or a "
             "court of competent jurisdiction that would restrict redemption"),
        ],
        ("redemption is expressed as a sale back to Circle and is open only to "
         "holders of a Circle Mint account, so for a holder without one the route "
         "does not exist and the operation is excluded rather than blocked",
         "You may not sell EURC to Circle unless and until you open a Circle Mint "
         "account"),
    ),
}


def circle_redeem(key):
    doc, clauses, elig = CIRCLE_REDEEM_CLAUSES[key]
    return doc_redeem("CIRCLE", doc, clauses, elig)


def deployments():
    d = []

    # ---------------------------------------------------------------- USDT ETH
    d.append(
        {
            "id": "USDT-ETH",
            "asset": "USDT (Ethereum)",
            "chain": "ethereum",
            "token": "0xdAC17F958D2ee523a2206206994597C13D831ec7",
            "settlement": "off-chain fiat reserves",
            "entities": {
                "TETHER": {
                    "label": "Tether",
                    "role": "issuer; operator of the owner wallet",
                    "attribution": "assumed: the owner wallet is operated by the issuer",
                    "accountable": True,
                    "accountable_basis": "legal premise: issuer of a fiat-referenced claim, "
                    "obligated on its own terms of service; not an artefact fact",
                    "keys": [
                        {
                            "address": "0xc6cde7c39eb2f0f0095f41570af89efc2c1ea828",
                            "arrangement": "ConsenSys MultiSigWallet, 3-of-6, proposals and "
                            "confirmations in public storage",
                            "provenance": [
                                p("survey:USDT.role_views.owner()",
                                  "0xc6cde7c39eb2f0f0095f41570af89efc2c1ea828"),
                                p("survey:USDT.holders.0xc6cde7c39eb2f0f0095f41570af89efc2c1ea828"
                                  ".probes.required()", 3),
                                p("survey:USDT.holders.0xc6cde7c39eb2f0f0095f41570af89efc2c1ea828"
                                  ".probes.getOwners()", {"len": 6}),
                                p("aux:USDT-multisig.state_declarations[0]",
                                  "mapping (uint => Transaction) public transactions;"),
                            ],
                        }
                    ],
                }
            },
            "operations": {
                "transfer": {
                    "status": "backed",
                    "M": [
                        C(
                            ["TETHER"],
                            "per-address blacklist on the token contract",
                            "function addBlackList (address _evilUser) public onlyOwner",
                            "per-address",
                            window_notice("Ethereum"),
                            K(3, 6, "MultiSigWallet 3-of-6, on-chain proposals"),
                            [
                                p("survey:USDT.freeze_functions[name=addBlackList].decl",
                                  "function addBlackList (address _evilUser) public onlyOwner"),
                                p("windows:gates[issuer=USDT].advance_notice_on_chain", True),
                                p("windows:paired_windows[label~USDT Ethereum].median_s", 14184.0),
                                p("windows:paired_windows[label~USDT Ethereum].n", 3109),
                            ],
                        ),
                        C(
                            ["TETHER"],
                            "global pause on the token contract",
                            "function pause() onlyOwner whenNotPaused public",
                            "global",
                            "on-chain proposal ledger; never exercised (0 Pause events)",
                            K(3, 6, "MultiSigWallet 3-of-6, on-chain proposals"),
                            [
                                p("survey:USDT.freeze_functions[name=pause].decl",
                                  "function pause() onlyOwner whenNotPaused public"),
                                p("survey:USDT.event_counts.Pause", 0),
                            ],
                        ),
                    ],
                    "no_upgrade_route": {
                        "claim": "the inspected standard proxy pointers do not identify an "
                        "upgrade route; absence of all blocking upgrade paths is not proved",
                        "absence_proved": False,
                        "provenance": [
                            p("survey:USDT.implementation_used",
                              "0xdac17f958d2ee523a2206206994597c13d831ec7"),
                            p("survey:USDT.eip1967_implementation", {"null": True}),
                            p("survey:USDT.proxy_admin", {"null": True}),
                        ],
                    },
                },
                "redeem": tether_redeem(),
                "withdraw": dict(UNBACKED_NO_CUSTODY_READ),
            },
        }
    )

    # --------------------------------------------------------------- USDT Tron
    d.append(
        {
            "id": "USDT-TRON",
            "asset": "USDT (Tron)",
            "chain": "tron",
            "token": "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t",
            "settlement": "off-chain fiat reserves",
            "entities": {
                "TETHER": {
                    "label": "Tether",
                    "role": "issuer; operator of the owner wallet",
                    "attribution": "assumed: the owner wallet is operated by the issuer",
                    "accountable": True,
                    "accountable_basis": "legal premise, as USDT-ETH",
                    "keys": [
                        {
                            "address": "TBPxhVAsuzoFnKyXtc1o2UySEydPHgATto",
                            "arrangement": "MultiSigWallet 2-of-3, proposals in public storage",
                            "provenance": [
                                p("tron:owner", "TBPxhVAsuzoFnKyXtc1o2UySEydPHgATto"),
                                p("tron:required", 2),
                                p("tron:signer_count", 3),
                                p("tron:proposal_state_is_public", True),
                            ],
                        }
                    ],
                }
            },
            "operations": {
                "transfer": {
                    "status": "backed",
                    "M": [
                        C(
                            ["TETHER"],
                            "per-address blacklist on the token contract",
                            "addBlackList, onlyOwner (same contract family as Ethereum)",
                            "per-address",
                            window_notice("Tron"),
                            K(2, 3, "MultiSigWallet 2-of-3, on-chain proposals"),
                            [
                                p("tron:required", 2),
                                p("windows:paired_windows[label~USDT Tron].median_s", 4878.0),
                                p("windows:paired_windows[label~USDT Tron].n", 8273),
                                rep("`addBlackList` `onlyOwner` (same contract family)"),
                            ],
                            tier=tron_transfer_tier(),
                            note="the Tron implementation source was not scanned by the survey; "
                            "the declaration is quoted from the frozen report, the owner "
                            "wallet and its 2-of-3 threshold are first-party reads; that "
                            "addBlackList runs only for the owner is shown by simulation at "
                            "head state (pinned:tron.blacklist_gate)",
                        )
                    ],
                },
                "redeem": tether_redeem(),
                "withdraw": dict(UNBACKED_NO_CUSTODY_READ),
            },
        }
    )

    # ------------------------------------------------------------ USDC / EURC
    for key, name, token, blacklister, pauser, owner, admin in (
        (
            "USDC",
            "USD Coin",
            "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48",
            "0x0a06be16275b95a7d2567fbdae118b36c7da78f9",
            "0x4914f61d25e5c567143774b76edbf4d5109a8566",
            "0xfcb19e6a322b27c06842a71e8c725399f049ae3a",
            "0x807a96288a1a408dbc13de2b1d087d10356395d2",
        ),
        (
            "EURC",
            "Euro Coin",
            "0x1aBaEA1f7C830bD89Acc67eC4af516284b1bC33c",
            "0x601c97ed567253bf09a51998d53c5aa73290bd73",
            "0x2c576cfc9612541eb827b5c52479f364ddfafeb7",
            "0x3101386a38bef8b79e49f12dea12938a30e8af96",
            "0x9ed85723c5c55b746eb2c4b7e2a359b2091b8fe7",
        ),
    ):
        d.append(
            {
                "id": key,
                "asset": f"{name} ({key})",
                "chain": "ethereum",
                "token": token,
                "settlement": "off-chain fiat reserves",
                "entities": {
                    "CIRCLE": {
                        "label": "Circle",
                        "role": "issuer; holder of blacklister, pauser, owner and proxy-admin keys",
                        "attribution": "assumed: the four role keys are operated by the issuer. "
                        "Chain data gives the addresses, not their operator",
                        "accountable": True,
                        "accountable_basis": "legal premise: regulated issuer of a fiat-referenced "
                        "claim; not an artefact fact",
                        "keys": [
                            {
                                "address": blacklister,
                                "arrangement": "externally owned account (code size 0)",
                                "provenance": [
                                    p(f"survey:{key}.role_views.blacklister()", blacklister),
                                    p(f"survey:{key}.holders.{blacklister}.kind", "EOA"),
                                    p(f"survey:{key}.holders.{blacklister}.code_size", 0),
                                ],
                            },
                            {
                                "address": pauser,
                                "arrangement": "externally owned account (code size 0)",
                                "provenance": [
                                    p(f"survey:{key}.role_views.pauser()", pauser),
                                    p(f"survey:{key}.holders.{pauser}.kind", "EOA"),
                                ],
                            },
                            {
                                "address": owner,
                                "arrangement": "externally owned account; may reassign the "
                                "blacklister and pauser roles",
                                "provenance": [
                                    p(f"survey:{key}.role_views.owner()", owner),
                                    p(f"survey:{key}.holders.{owner}.kind", "EOA"),
                                    p(f"survey:{key}.freeze_functions[name=updateBlacklister].decl",
                                      "function updateBlacklister(address _newBlacklister) "
                                      "external onlyOwner"),
                                ],
                            },
                            {
                                "address": admin,
                                "arrangement": "externally owned account in the proxy admin slot; "
                                "may replace the implementation",
                                "provenance": [
                                    p(f"survey:{key}.proxy_admin", admin),
                                    p(f"survey:{key}.holders.{admin}.kind", "EOA"),
                                ],
                            },
                        ],
                    }
                },
                "operations": {
                    "transfer": {
                        "status": "backed",
                        "M": [
                            C(
                                ["CIRCLE"],
                                "per-address blacklist on the implementation",
                                "function blacklist(address _account) external onlyBlacklister",
                                "per-address",
                                "atomic: authorisation is decided inside the effecting call, "
                                "no pre-execution record exists",
                                SINGLE,
                                [
                                    p(f"survey:{key}.freeze_functions[name=blacklist].decl",
                                      "function blacklist(address _account) external "
                                      "onlyBlacklister"),
                                    p(f"survey:{key}.role_views.blacklister()", blacklister),
                                    p(f"survey:{key}.holders.{blacklister}.kind", "EOA"),
                                ],
                            ),
                            C(
                                ["CIRCLE"],
                                "global pause on the implementation",
                                "function pause() external onlyPauser",
                                "global",
                                "atomic; never exercised (0 Pause events)",
                                SINGLE,
                                [
                                    p(f"survey:{key}.freeze_functions[name=pause].decl",
                                      "function pause() external onlyPauser"),
                                    p(f"survey:{key}.event_counts.Pause", 0),
                                ],
                            ),
                            C(
                                ["CIRCLE"],
                                "implementation replacement from the proxy admin slot",
                                "EIP-1967 / ZeppelinOS admin slot read directly",
                                "global",
                                "atomic, no delay floor",
                                SINGLE,
                                [
                                    p(f"survey:{key}.proxy_admin", admin),
                                    p(f"survey:{key}.holders.{admin}.kind", "EOA"),
                                ],
                                note="the upgrade route makes the absence of a confiscation "
                                "primitive a property of the current implementation only",
                            ),
                        ],
                    },
                    "redeem": circle_redeem(key),
                    "withdraw": dict(UNBACKED_NO_CUSTODY_READ),
                },
            }
        )

    # ------------------------------------------------- Paxos family + PAXG
    paxos_entity = {
        "PAXOS": {
            "label": "Paxos",
            "role": "issuer; holder of the asset-protection role of four assets",
            "attribution": "assumed: the shared asset-protection key is operated by the issuer. "
            "That one key holds the role of PYUSD, USDP, PAXG and BUSD is a read",
            "accountable": True,
            "accountable_basis": "legal premise: regulated issuer; not an artefact fact",
            "keys": [
                {
                    "address": "0x3af3e85f4f97de7ad0f000b724fb77fe5ffc024b",
                    "arrangement": "externally owned account holding ASSET_PROTECTION_ROLE on "
                    "PYUSD, USDP, PAXG and BUSD",
                    "provenance": [
                        p("survey:PYUSD.accesscontrol_roles.ASSET_PROTECTION_ROLE.members",
                          ["0x3af3e85f4f97de7ad0f000b724fb77fe5ffc024b"]),
                        p("survey:USDP.accesscontrol_roles.ASSET_PROTECTION_ROLE.members",
                          ["0x3af3e85f4f97de7ad0f000b724fb77fe5ffc024b"]),
                        p("survey:BUSD.role_views.assetProtectionRole()",
                          "0x3af3e85f4f97de7ad0f000b724fb77fe5ffc024b"),
                        p("survey:PAXG.role_views.`ASSET_PROTECTION_ROLE[0]`",
                          "0x3af3e85f4f97de7ad0f000b724fb77fe5ffc024b"),
                        p("survey:PYUSD.holders.0x3af3e85f4f97de7ad0f000b724fb77fe5ffc024b.kind",
                          "EOA"),
                    ],
                }
            ],
        }
    }

    for key, name, token, freeze_ptr, freeze_txt, admin_ptr, admin_val, admin_kind in (
        (
            "PYUSD",
            "PayPal USD",
            "0x6c3ea9036406852006290770BEdFcAbA0e23A0e8",
            "survey:PYUSD.freeze_functions[name=freeze].decl",
            "function freeze(address addr) public onlyRole(ASSET_PROTECTION_ROLE)",
            "survey:PYUSD.proxy_admin",
            "0xc94bcf6e1d8b3558e3b62e743630d50497e3851c",
            "EOA",
        ),
        (
            "USDP",
            "Pax Dollar",
            "0x8E870D67F660D95d5be530380D0eC0bd388289E1",
            "survey:USDP.freeze_functions[name=freeze].decl",
            "function freeze(address addr) public onlyRole(ASSET_PROTECTION_ROLE)",
            "survey:USDP.proxy_admin",
            "0xc94bcf6e1d8b3558e3b62e743630d50497e3851c",
            "EOA",
        ),
        (
            "BUSD",
            "Binance USD (historical)",
            "0x4Fabb145d64652a948d72533023f6E7A623C7C53",
            "survey:BUSD.freeze_functions[name=freeze].decl",
            "function freeze(address _addr) public onlyAssetProtectionRole",
            "survey:BUSD.proxy_admin",
            "0xc94bcf6e1d8b3558e3b62e743630d50497e3851c",
            "EOA",
        ),
    ):
        d.append(
            {
                "id": key,
                "asset": f"{name} ({key})",
                "chain": "ethereum",
                "token": token,
                "settlement": "off-chain fiat reserves",
                "entities": json.loads(json.dumps(paxos_entity)),
                "operations": {
                    "transfer": {
                        "status": "backed",
                        "M": [
                            C(
                                ["PAXOS"],
                                "per-address freeze on the implementation",
                                freeze_txt,
                                "per-address",
                                "atomic: single role key, one transaction",
                                SINGLE,
                                [p(freeze_ptr, freeze_txt)],
                            ),
                            C(
                                ["PAXOS"],
                                "implementation replacement from the proxy admin slot "
                                "(one account, shared by PYUSD, USDP and BUSD)",
                                "EIP-1967 / ZeppelinOS admin slot read directly",
                                "global",
                                "atomic, no delay floor",
                                SINGLE,
                                [
                                    p(admin_ptr, admin_val),
                                    p(f"survey:{key}.holders.{admin_val}.kind", admin_kind),
                                ],
                            ),
                        ],
                        "historical_route": {
                            "claim": "before the AccessControl migration the same capability sat "
                            "behind a 3-of-20 SimpleMultiSig that emits no events at all",
                            "provenance": [
                                p("survey:PYUSD.role_views.assetProtectionRoleDeprecated()",
                                  "0x0644bd0248d5f89e4f6e845a91d15c23591e5d33"),
                                p("survey:PYUSD.holders.0x0644bd0248d5f89e4f6e845a91d15c23591e5d33"
                                  ".probes.threshold()", 3),
                                p("survey:PYUSD.holders.0x0644bd0248d5f89e4f6e845a91d15c23591e5d33"
                                  ".signers", 20),
                                p("windows:gates[address=0x0644Bd0248d5F89e4F6E845a91D15c23591e5D33]"
                                  ".total_pre_execution_records", 0),
                            ],
                        },
                    },
                    "redeem": dict(UNBACKED_OFFCHAIN_REDEEM),
                    "withdraw": dict(UNBACKED_NO_CUSTODY_READ),
                },
            }
        )

    paxg_entities = json.loads(json.dumps(paxos_entity))
    d.append(
        {
            "id": "PAXG",
            "asset": "Pax Gold (PAXG)",
            "chain": "ethereum",
            "token": "0x45804880De22913dAFE09f4980848ECE6EcbAf78",
            "settlement": "allocated physical gold held off chain",
            "entities": paxg_entities,
            "operations": {
                "transfer": {
                    "status": "backed",
                    "M": [
                        C(
                            ["PAXOS"],
                            "per-address freeze on the token admin facet",
                            "function freeze(address addr) public "
                            "onlyRole(Roles.ASSET_PROTECTION_ROLE)",
                            "per-address",
                            "atomic: single role key, one transaction",
                            SINGLE,
                            [
                                p("survey:PAXG.freeze_functions[decl~Roles.ASSET_PROTECTION_ROLE)]"
                                  ".decl",
                                  "function freeze(address addr) public "
                                  "onlyRole(Roles.ASSET_PROTECTION_ROLE)"),
                                p("survey:PAXG.role_views.`ASSET_PROTECTION_ROLE[0]`",
                                  "0x3af3e85f4f97de7ad0f000b724fb77fe5ffc024b"),
                            ],
                        ),
                        C(
                            ["PAXOS"],
                            "implementation replacement, admin slot held by a TimelockController",
                            "getMinDelay() = 86,400 s",
                            "global",
                            "timelock: 2 CallScheduled / 2 CallExecuted, minimum observed "
                            "88,416 s against an 86,400 s floor",
                            K(None, None, "TimelockController, 86,400 s minimum delay; the "
                                          "proposer set behind it is not read"),
                            [
                                p("survey:PAXG.proxy_admin",
                                  "0x4a515afe11581fd87ba90d6459dc93db6591f5e3"),
                                p("survey:PAXG.holders.0x4a515afe11581fd87ba90d6459dc93db6591f5e3"
                                  ".probes.getMinDelay()", 86400),
                                p("windows:gates[issuer=PAXG].timelock_schedule_to_execute_s.min",
                                  88416),
                            ],
                            note="the sharpest within-issuer contrast in the sample: the freeze "
                            "path is atomic and single-key, the upgrade path is timelocked",
                        ),
                    ],
                },
                "redeem": {
                    "status": "unbacked",
                    "M": [],
                    "why": "redemption into allocated gold runs through an off-chain channel; "
                    "no frozen artefact records its gate or its parties",
                },
                "withdraw": dict(UNBACKED_NO_CUSTODY_READ),
            },
        }
    )

    # ------------------------------------------------------------------- TUSD
    d.append(
        {
            "id": "TUSD",
            "asset": "TrueUSD (TUSD)",
            "chain": "ethereum",
            "token": "0x0000000000085d4780B73119b644AE5ecd22b376",
            "settlement": "off-chain fiat reserves",
            "entities": {
                "TUSD_OP": {
                    "label": "operator of the TrueUSD controller Safe",
                    "role": "owner of TokenControllerV3, which owns the token",
                    "attribution": "unresolved: the Safe's three owner keys are not "
                    "attributable to organisations from chain data. If they are three "
                    "independent organisations the minimal coalitions are the three "
                    "2-subsets, not a single organization",
                    "accountable": True,
                    "accountable_basis": "legal premise: named issuer of a fiat-referenced claim",
                    "keys": [
                        {
                            "address": "0x93fde11c8107127a80ce95100df611790e4413c9",
                            "arrangement": "Gnosis Safe 2-of-3, signatures aggregated off chain",
                            "provenance": [
                                p("aux:TUSD-owner.holders.0x93fde11c8107127a80ce95100df611790e4413c9"
                                  ".probes.getThreshold()", 2),
                                p("aux:TUSD-owner.holders.0x93fde11c8107127a80ce95100df611790e4413c9"
                                  ".signers", 3),
                                p("windows:gates[issuer=TUSD].total_pre_execution_records", 0),
                                p("windows:gates[issuer=TUSD].total_executions", 42),
                            ],
                        }
                    ],
                }
            },
            "operations": {
                "transfer": {
                    "status": "backed",
                    "M": [
                        C(
                            ["TUSD_OP"],
                            "controller blacklist, delegated to the token's onlyOwner setter",
                            "function addBlacklist(address _evilUser) external "
                            "onlyBlacklistAdminOrOwner -> function setBlacklisted(address account, "
                            "bool _isBlacklisted) external override onlyOwner",
                            "per-address",
                            "none: the Safe aggregates signatures off chain, 0 ApproveHash "
                            "across 42 executions",
                            K(2, 3, "Gnosis Safe 2-of-3, off-chain aggregation"),
                            [
                                p("aux:TUSD-owner.freeze_functions[decl~onlyBlacklistAdminOrOwner]"
                                  ".decl",
                                  "function addBlacklist(address _evilUser) external "
                                  "onlyBlacklistAdminOrOwner"),
                                p("survey:TUSD.freeze_functions"
                                  "[decl~bool _isBlacklisted) external override onlyOwner]"
                                  ".decl",
                                  "function setBlacklisted(address account, bool _isBlacklisted) "
                                  "external override onlyOwner"),
                                p("survey:TUSD.role_views.owner()",
                                  "0x0000000000075efbee23fe2de1bd0b7690883cc9"),
                                p("aux:TUSD-owner.holders.0x0000000000085d4780b73119b644ae5ecd22b376"
                                  ".probes.owner()",
                                  "0x0000000000075efbee23fe2de1bd0b7690883cc9"),
                            ],
                            note="the separate blacklistAdmin pointer named in the modifier is "
                            "not read by the survey; only the owner branch is backed",
                        )
                    ],
                },
                "redeem": dict(UNBACKED_OFFCHAIN_REDEEM),
                "withdraw": dict(UNBACKED_NO_CUSTODY_READ),
            },
        }
    )

    # ------------------------------------------------------------------ FDUSD
    d.append(
        {
            "id": "FDUSD",
            "asset": "First Digital USD (FDUSD)",
            "chain": "ethereum",
            "token": "0xc5f0f7b66764F6ec8C8Dff7BA683102295E16409",
            "settlement": "off-chain fiat reserves",
            "entities": {
                "FDUSD_OP": {
                    "label": "First Digital",
                    "role": "owner of the token and, through ProxyAdmin, of its implementation",
                    "attribution": "unresolved: six Safe owner keys, no attribution "
                    "available from chain data",
                    "accountable": True,
                    "accountable_basis": "legal premise: named issuer",
                    "keys": [
                        {
                            "address": "0xfa771871d3d5c85e156d3d379e2ff7699c4d6a66",
                            "arrangement": "Gnosis Safe 4-of-6, signatures aggregated off chain; "
                            "0 on-chain approvals across 2,175 executions",
                            "provenance": [
                                p("survey:FDUSD.role_views.owner()",
                                  "0xfa771871d3d5c85e156d3d379e2ff7699c4d6a66"),
                                p("survey:FDUSD.holders.0xfa771871d3d5c85e156d3d379e2ff7699c4d6a66"
                                  ".probes.getThreshold()", 4),
                                p("survey:FDUSD.holders.0xfa771871d3d5c85e156d3d379e2ff7699c4d6a66"
                                  ".signers", 6),
                                p("windows:gates[issuer=FDUSD].total_pre_execution_records", 0),
                                p("windows:gates[issuer=FDUSD].total_executions", 2175),
                                p("aux:FDUSD-safe.state_declarations[2]",
                                  "mapping(address => mapping(bytes32 => uint256)) public "
                                  "approvedHashes;"),
                            ],
                        }
                    ],
                }
            },
            "operations": {
                "transfer": {
                    "status": "backed",
                    "M": [
                        C(
                            ["FDUSD_OP"],
                            "per-address freeze on the implementation",
                            "function freeze(address account) external onlyOwner",
                            "per-address",
                            "none: off-chain signature aggregation. The Safe singleton declares "
                            "approveHash and a public approvedHashes map, so the absence of "
                            "notice is a deployment choice, not a contract limitation",
                            K(4, 6, "Gnosis Safe 4-of-6, off-chain aggregation"),
                            [
                                p("survey:FDUSD.freeze_functions[name=freeze].decl",
                                  "function freeze(address account) external onlyOwner"),
                                p("survey:FDUSD.event_counts.Freeze", 0),
                                p("aux:FDUSD-safe.governance_functions[name=approveHash].decl",
                                  "function approveHash(bytes32 hashToApprove) external"),
                            ],
                            note="capability never exercised on Ethereum: 0 Freeze events",
                        ),
                        C(
                            ["FDUSD_OP"],
                            "implementation replacement through ProxyAdmin",
                            "ProxyAdmin owner() equals the same Safe",
                            "global",
                            "none: same off-chain aggregation",
                            K(4, 6, "Gnosis Safe 4-of-6, off-chain aggregation"),
                            [
                                p("survey:FDUSD.proxy_admin",
                                  "0xbb812b978e41929e86ad9ea8c1025710fee85957"),
                                p("survey:FDUSD.holders.0xbb812b978e41929e86ad9ea8c1025710fee85957"
                                  ".probes.owner()",
                                  "0xfa771871d3d5c85e156d3d379e2ff7699c4d6a66"),
                            ],
                        ),
                    ],
                },
                "redeem": dict(UNBACKED_OFFCHAIN_REDEEM),
                "withdraw": dict(UNBACKED_NO_CUSTODY_READ),
            },
        }
    )

    # ------------------------------------------------------------------ RLUSD
    d.append(
        {
            "id": "RLUSD",
            "asset": "Ripple USD (RLUSD)",
            "chain": "ethereum",
            "token": "0x8292Bb45bf1Ee4d140127049757C2E0fF06317eD",
            "settlement": "off-chain fiat reserves",
            "entities": {
                "RIPPLE": {
                    "label": "Ripple",
                    "role": "holder of PAUSER, CLAWBACKER and UPGRADER roles through MultiSign "
                    "contracts",
                    "attribution": "unresolved: the signer set of the MultiSign "
                    "contracts is not attributable from chain data",
                    "accountable": True,
                    "accountable_basis": "legal premise: named issuer",
                    "keys": [
                        {
                            "address": "0x83f7f1c6a1547afe2841943f428cf6ff28541fa9",
                            "arrangement": "Ripple MultiSign, EIP-712 signatures as calldata; "
                            "weighted quorum 2 over 22 signers of weight 1",
                            "provenance": [
                                p("survey:RLUSD.accesscontrol_roles.PAUSER_ROLE.members",
                                  ["0x83f7f1c6a1547afe2841943f428cf6ff28541fa9"]),
                                p("survey:RLUSD.accesscontrol_roles.CLAWBACKER_ROLE.members",
                                  ["0x83f7f1c6a1547afe2841943f428cf6ff28541fa9"]),
                                p("aux:RLUSD-multisign.state_declarations[0]",
                                  "uint256 public quorum;"),
                                p("survey:RLUSD.holders.0x83f7f1c6a1547afe2841943f428cf6ff28541fa9"
                                  ".probes.quorum()", 2),
                                p("survey:RLUSD.holders.0x83f7f1c6a1547afe2841943f428cf6ff28541fa9"
                                  ".signers", 22),
                                p("survey:RLUSD.holders.0x83f7f1c6a1547afe2841943f428cf6ff28541fa9"
                                  ".min_signers_for_quorum", 2),
                                rep("`quorum()` = **2** (weighted), `signers()` = **22**"),
                            ],
                        }
                    ],
                }
            },
            "operations": {
                "transfer": {
                    "status": "backed",
                    "M": [
                        C(
                            ["RIPPLE"],
                            "per-address pause on the implementation",
                            "function pauseAccounts(address[] calldata accounts) public virtual "
                            "override(StablecoinUpgradeable) onlyRole(PAUSER_ROLE)",
                            "per-address, batched (max 151 targets in one transaction)",
                            "none: EIP-712 signatures arrive as calldata and the contract "
                            "declares no pre-execution event at all",
                            K(2, 22, "weighted quorum 2 over 22 signers of weight 1, off-chain "
                                     "aggregation"),
                            [
                                p("survey:RLUSD.freeze_functions[decl~override(StablecoinUpgradeable)]"
                                  ".decl",
                                  "function pauseAccounts(address[] calldata accounts) public "
                                  "virtual override(StablecoinUpgradeable) onlyRole(PAUSER_ROLE)"),
                                p("survey:RLUSD.accesscontrol_roles.PAUSER_ROLE.members",
                                  ["0x83f7f1c6a1547afe2841943f428cf6ff28541fa9"]),
                                p("windows:gates[issuer=RLUSD].total_pre_execution_records", 0),
                            ],
                        ),
                        C(
                            ["RIPPLE"],
                            "clawback: balance destruction with no prior-freeze guard",
                            "function clawback(address from, uint256 value) public virtual "
                            "onlyRole(CLAWBACKER_ROLE)  { _burn(from, value); }",
                            "per-address",
                            "none",
                            K(2, 22, "weighted quorum 2 over 22 signers of weight 1"),
                            [
                                p("survey:RLUSD.freeze_functions[name=clawback].decl",
                                  "function clawback(address from, uint256 value) public virtual "
                                  "onlyRole(CLAWBACKER_ROLE)"),
                                p("survey:RLUSD.freeze_functions[name=clawback].body",
                                  {"contains": "_burn(from, value);"}),
                            ],
                            note="the only surveyed function destroying a named address's "
                            "balance whose body checks no frozen state first "
                            "(confiscation_guards); what the inherited _burn requires is "
                            "not captured",
                        ),
                        C(
                            ["RIPPLE"],
                            "UUPS implementation replacement",
                            "UPGRADER_ROLE held by a second MultiSign",
                            "global",
                            "none",
                            K(7, 11, "second MultiSign, weighted quorum 7 over 11 signers of "
                                     "weight 2 or 3", min_keys=3),
                            [
                                p("survey:RLUSD.accesscontrol_roles.UPGRADER_ROLE.members",
                                  ["0x863c8754c298d3efec3863f2a46f1c71a355ce6c"]),
                                p("survey:RLUSD.eip1967_implementation",
                                  "0x9747a0d261c2d56eb93f542068e5d1e23170fa9e"),
                                p("survey:RLUSD.holders.0x863c8754c298d3efec3863f2a46f1c71a355ce6c"
                                  ".probes.quorum()", 7),
                                p("survey:RLUSD.holders.0x863c8754c298d3efec3863f2a46f1c71a355ce6c"
                                  ".signers", 11),
                                p("survey:RLUSD.holders.0x863c8754c298d3efec3863f2a46f1c71a355ce6c"
                                  ".min_signers_for_quorum", 3),
                            ],
                            note="quorum, signer set and signer weights of this gate are read "
                            "at the pinned block; no fewer than three signers reach the quorum",
                        ),
                    ],
                },
                "redeem": dict(UNBACKED_OFFCHAIN_REDEEM),
                "withdraw": dict(UNBACKED_NO_CUSTODY_READ),
            },
        }
    )

    # ------------------------------------------------------------------- USDY
    d.append(
        {
            "id": "USDY",
            "asset": "Ondo US Dollar Yield (USDY)",
            "chain": "ethereum",
            "token": "0x96F6eF951840721AdBF46Ac996b59E0235CB985C",
            "settlement": "off-chain note, short-term Treasuries",
            "entities": {
                "ONDO": {
                    "label": "Ondo",
                    "role": "owner of the Blocklist, holder of LIST_CONFIGURER and PAUSER roles, "
                    "owner of ProxyAdmin",
                    "attribution": "unresolved across three Safes whose owner sets "
                    "overlap; no organisational attribution from chain data",
                    "accountable": True,
                    "accountable_basis": "legal premise: named issuer",
                    "keys": [
                        {
                            "address": "0x99ca4f54f6bb1c36c662e7c404f517d150fd1173",
                            "arrangement": "Safe 1-of-2, off-chain aggregation — one signature "
                            "suffices",
                            "provenance": [
                                p("aux:USDY-blocklist.holders"
                                  ".0x99ca4f54f6bb1c36c662e7c404f517d150fd1173.probes"
                                  ".getThreshold()", 1),
                                p("aux:USDY-blocklist.holders"
                                  ".0x99ca4f54f6bb1c36c662e7c404f517d150fd1173.signers", 2),
                                p("windows:gates[issuer=USDY].total_pre_execution_records", 0),
                            ],
                        },
                        {
                            "address": "0x1a694a09494e214a3be3652e4b343b7b81a73ad7",
                            "arrangement": "Gnosis Safe 4-of-7; holds DEFAULT_ADMIN and "
                            "LIST_CONFIGURER and owns ProxyAdmin",
                            "provenance": [
                                p("survey:USDY.accesscontrol_roles.LIST_CONFIGURER_ROLE.members",
                                  ["0x1a694a09494e214a3be3652e4b343b7b81a73ad7"]),
                                p("survey:USDY.holders.0x1a694a09494e214a3be3652e4b343b7b81a73ad7"
                                  ".probes.getThreshold()", 4),
                                p("survey:USDY.holders.0x1a694a09494e214a3be3652e4b343b7b81a73ad7"
                                  ".signers", 7),
                                p("survey:USDY.holders.0x3ed61633057da0bc58f84b2b9002845e56f94c19"
                                  ".probes.owner()",
                                  "0x1a694a09494e214a3be3652e4b343b7b81a73ad7"),
                            ],
                        },
                    ],
                }
            },
            "operations": {
                "transfer": {
                    "status": "backed",
                    "M": [
                        C(
                            ["ONDO"],
                            "blocklist entry in the delegated Blocklist contract the token consults",
                            "function addToBlocklist(address[] calldata accounts) external "
                            "onlyOwner",
                            "per-address, batched",
                            "none: off-chain aggregation, 0 ApproveHash across 8 executions",
                            K(1, 2, "Safe 1-of-2, off-chain aggregation"),
                            [
                                p("survey:USDY.role_views.blocklist()",
                                  "0xd8c8174691d936e2c80114ec449037b13421b0a8"),
                                p("aux:USDY-blocklist.freeze_functions[decl~external onlyOwner]"
                                  ".decl",
                                  "function addToBlocklist(address[] calldata accounts) external "
                                  "onlyOwner"),
                                p("survey:USDY.holders.0xd8c8174691d936e2c80114ec449037b13421b0a8"
                                  ".probes.owner()",
                                  "0x99ca4f54f6bb1c36c662e7c404f517d150fd1173"),
                            ],
                        ),
                        C(
                            ["ONDO"],
                            "repointing the token at a different blocklist, or replacing the "
                            "implementation through ProxyAdmin",
                            "function setBlocklist( address blocklist ) external override "
                            "onlyRole(LIST_CONFIGURER_ROLE)",
                            "global",
                            "none",
                            K(4, 7, "Gnosis Safe 4-of-7, off-chain aggregation"),
                            [
                                p("survey:USDY.freeze_functions[decl~LIST_CONFIGURER_ROLE].decl",
                                  {"contains": "onlyRole(LIST_CONFIGURER_ROLE)"}),
                                p("survey:USDY.proxy_admin",
                                  "0x3ed61633057da0bc58f84b2b9002845e56f94c19"),
                            ],
                        ),
                    ],
                },
                "redeem": {
                    "status": "unbacked",
                    "M": [],
                    "why": "USDYManager holds MINTER_ROLE, but no redemption declaration for this "
                    "deployment is captured in any frozen artefact",
                },
                "withdraw": dict(UNBACKED_NO_CUSTODY_READ),
            },
        }
    )

    # ------------------------------------------------------------------- GUSD
    d.append(
        {
            "id": "GUSD",
            "asset": "Gemini Dollar (GUSD)",
            "chain": "ethereum",
            "token": "0x056Fd409E1d7A124BD7017459dFEa2F387b6d5Cd",
            "settlement": "off-chain fiat reserves",
            "entities": {
                "GEMINI": {
                    "label": "operator of the GUSD custodian address",
                    "role": "custodian of the proxy: confirms implementation and custodian changes",
                    "attribution": "assumed: the custodian address is an unverified contract, "
                    "classified from its interface only; its internal authorisation "
                    "arrangement is not readable",
                    "accountable": True,
                    "accountable_basis": "legal premise: named issuer",
                    "keys": [
                        {
                            "address": "0xb983ed57aeaa180bc7a0078ddadf1ea217f2e421",
                            "arrangement": "unverified contract; threshold unknown",
                            "provenance": [
                                p("survey:GUSD.role_views.custodian()",
                                  "0xb983ed57aeaa180bc7a0078ddadf1ea217f2e421"),
                                p("survey:GUSD.holders.0xb983ed57aeaa180bc7a0078ddadf1ea217f2e421"
                                  ".verified", False),
                            ],
                        }
                    ],
                }
            },
            "operations": {
                "transfer": {
                    "status": "unbacked",
                    "why": "An implementation-change mechanism is observed, but the frozen "
                    "evidence does not establish an authorized, reachable replacement that "
                    "blocks transfer. The observations are retained under unverified_paths.",
                    "M": [
                        C(
                            ["GEMINI"],
                            "implementation swap: request (permissionless) then custodian "
                            "confirmation; a recorded upgrade path, not proof that arbitrary "
                            "blocking code can be installed",
                            "function requestImplChange(address _proposedImpl) public returns "
                            "(bytes32 lockId) ; function confirmImplChange(bytes32 _lockId) "
                            "public onlyCustodian",
                            "global",
                            "observable but with no delay floor: the one implementation swap was "
                            "requested and confirmed in the same block (0 s)",
                            K(None, None, "custodian contract, arrangement not readable"),
                            [
                                p("aux:GUSD-proxy.governance_functions[name=requestImplChange].decl",
                                  "function requestImplChange(address _proposedImpl) public "
                                  "returns (bytes32 lockId)"),
                                p("aux:GUSD-proxy.governance_functions[name=confirmImplChange].decl",
                                  "function confirmImplChange(bytes32 _lockId) public "
                                  "onlyCustodian"),
                                p("windows:gates[issuer=GUSD].gemini_impl_request_to_confirm_s.max",
                                  0),
                                p("windows:gates[issuer=GUSD].gemini_impl_request_to_confirm_s.n",
                                  1),
                            ],
                            note="no freeze, blacklist or seizure function exists in either "
                            "deployed contract; the sweep primitive consumes holder "
                            "signatures and so is not unilateral",
                        )
                    ],
                    "no_direct_primitive": {
                        "claim": "no freeze primitive in the proxy or the implementation",
                        "provenance": [
                            p("survey:GUSD.freeze_functions", {"len": 0}),
                            p("aux:GUSD-impl.freeze_functions", {"len": 0}),
                            p("aux:GUSD-impl.governance_functions[name=enableSweep].decl",
                              "function enableSweep(uint8[] _vs, bytes32[] _rs, bytes32[] _ss, "
                              "address _to) public onlySweeper"),
                        ],
                    },
                },
                "redeem": dict(UNBACKED_OFFCHAIN_REDEEM),
                "withdraw": dict(UNBACKED_NO_CUSTODY_READ),
            },
        }
    )

    # ------------------------------------------------------------------- USDe
    d.append(
        {
            "id": "USDe",
            "asset": "Ethena USDe",
            "chain": "ethereum",
            "token": "0x4c9EDD5852cd905f086C759E8383e09bff1E68B3",
            "settlement": "delta-hedged collateral held at custodians (off chain)",
            "entities": {
                "ETHENA": {
                    "label": "Ethena",
                    "role": "holder of GATEKEEPER, DEFAULT_ADMIN, MINTER and REDEEMER roles on "
                    "the minting contract; owner of the token through a timelock",
                    "attribution": "unresolved across the gatekeeper keys, the admin "
                    "key and the timelock",
                    "accountable": True,
                    "accountable_basis": "legal premise: named issuer with an identified "
                    "operating company; not an artefact fact",
                    "keys": [
                        {
                            "address": "0x0f566cc38677239bed459047065925654b6d5bd9",
                            "arrangement": "one of four GATEKEEPER_ROLE holders, all externally "
                            "owned accounts: the global kill switch is single-signature",
                            "provenance": [
                                p("aux:USDe-minting.accesscontrol_roles"
                                  ".GATEKEEPER_ROLE (by keccak of name).count", 4),
                                p("aux:USDe-minting.holders"
                                  ".0x0f566cc38677239bed459047065925654b6d5bd9.kind", "EOA"),
                            ],
                        },
                        {
                            "address": "0x8de54b1cefedeab1766b947c7d9a9963436e8fae",
                            "arrangement": "DEFAULT_ADMIN_ROLE, externally owned account; the "
                            "second admin is the 86,400 s timelock",
                            "provenance": [
                                p("aux:USDe-minting.accesscontrol_roles.DEFAULT_ADMIN_ROLE.members",
                                  ["0x8de54b1cefedeab1766b947c7d9a9963436e8fae",
                                   "0xe8dc0fab349ea169283c48ccfd09d797e6db7c94"]),
                                p("aux:USDe-minting.holders"
                                  ".0x8de54b1cefedeab1766b947c7d9a9963436e8fae.kind", "EOA"),
                            ],
                        },
                        {
                            "address": "0xe8dc0fab349ea169283c48ccfd09d797e6db7c94",
                            "arrangement": "EthenaTimelockController, getMinDelay() = 86,400 s; "
                            "its proposer is a 5-of-10 Safe",
                            "provenance": [
                                p("survey:USDe.role_views.owner()",
                                  "0xe8dc0fab349ea169283c48ccfd09d797e6db7c94"),
                                p("survey:USDe.holders.0xe8dc0fab349ea169283c48ccfd09d797e6db7c94"
                                  ".probes.getMinDelay()", 86400),
                                p("aux:USDe-timelock.holders"
                                  ".0x3b0aaf6e6fcd4a7ceef8c92c32dfea9e64dc1862.probes"
                                  ".getThreshold()", 5),
                                p("aux:USDe-timelock.holders"
                                  ".0x3b0aaf6e6fcd4a7ceef8c92c32dfea9e64dc1862.signers", 10),
                            ],
                        },
                    ],
                }
            },
            "operations": {
                "transfer": {
                    "status": "not_found",
                    "M": [],
                    "why": "no transfer-blocking path was identified by the surveyed "
                    "function vocabulary and standard proxy-slot reads. These checks do "
                    "not prove the absence of every privileged path or bespoke upgrade",
                    "provenance": [
                        p("survey:USDe.freeze_functions", {"len": 0}),
                        p("survey:USDe.all_proxy_slots_read_empty", True),
                        p("survey:USDe.implementation_used",
                          "0x4c9edd5852cd905f086c759e8383e09bff1e68b3"),
                        p("survey:USDe.settlement_functions[name=setMinter].decl",
                          "function setMinter(address newMinter) external onlyOwner"),
                        p("survey:USDe.settlement_functions[name=burnFrom].decl",
                          {"contains": "burnFrom"}),
                        p("aux:USDe-minting.all_proxy_slots_read_empty", True),
                    ],
                    "method_bound": "the survey scans verified source for a freeze/confiscation "
                    "vocabulary and reads five proxy slots; a privileged path expressed only in "
                    "bespoke storage would be missed",
                },
                "redeem": {
                    "status": "backed",
                    "M": [
                        C(
                            ["ETHENA"],
                            "global kill switch on the redemption channel",
                            "function disableMintRedeem() external onlyRole(GATEKEEPER_ROLE)",
                            "global",
                            "atomic, single signature; four role holders, each sufficient alone",
                            SINGLE,
                            [
                                p("aux:USDe-minting.settlement_functions[name=disableMintRedeem]"
                                  ".decl",
                                  "function disableMintRedeem() external "
                                  "onlyRole(GATEKEEPER_ROLE)"),
                                p("aux:USDe-minting.accesscontrol_roles"
                                  ".GATEKEEPER_ROLE (by keccak of name).count", 4),
                            ],
                            note="asymmetric: the gatekeeper who zeroes the cap cannot restore "
                            "it, which is reserved to the admin role",
                        ),
                        C(
                            ["ETHENA"],
                            "per-address withdrawal of the redemption channel",
                            "function removeWhitelistedBenefactor(address benefactor) external "
                            "onlyRole(DEFAULT_ADMIN_ROLE)",
                            "per-address",
                            "two routes: atomic through the admin account, or observable with an "
                            "86,400 s floor through the timelock (n=102, minimum 86,628 s)",
                            SINGLE,
                            [
                                p("aux:USDe-minting.settlement_functions"
                                  "[name=removeWhitelistedBenefactor].decl",
                                  "function removeWhitelistedBenefactor(address benefactor) "
                                  "external onlyRole(DEFAULT_ADMIN_ROLE)"),
                                p("windows:gates[issuer=USDe].timelock_schedule_to_execute_s.min",
                                  86628),
                                p("windows:gates[issuer=USDe].timelock_schedule_to_execute_s.n",
                                  102),
                            ],
                        ),
                        C(
                            ["ETHENA"],
                            "forbearance by the whole redeemer role: primary redemption can only "
                            "be submitted by a REDEEMER_ROLE holder, so all twenty must decline",
                            "function redeem(Order calldata order, Signature calldata signature) "
                            "external override nonReentrant onlyRole(REDEEMER_ROLE)",
                            "global",
                            "none: forbearance leaves no record",
                            K(20, 20, "all twenty REDEEMER_ROLE holders must decline",
                              kind="withholding"),
                            [
                                p("aux:USDe-minting.settlement_functions[name=redeem].decl",
                                  {"contains": "onlyRole(REDEEMER_ROLE)"}),
                                p("aux:USDe-minting.accesscontrol_roles"
                                  ".REDEEMER_ROLE (by keccak of name).count", 20),
                            ],
                            note="the recorded role requires all twenty holders to withhold; "
                            "whether those holders represent one or several organizations "
                            "is unresolved. This is not a twenty-signature transaction",
                        ),
                    ],
                    "scope_limit": "primary redemption was never open to ordinary holders; "
                    "benefactors are whitelisted counterparties, so refusal removes the "
                    "arbitrage that holds the peg rather than directly depriving a retail holder",
                    "provenance_scope_limit": [
                        rep("primary redemption was never available to")
                    ],
                },
                "withdraw": {
                    "status": "unbacked",
                    "M": [],
                    "why": "the settlement base is delta-hedged collateral at custodians; no "
                    "custodian identity, threshold or release condition is read into any "
                    "frozen artefact",
                },
            },
        }
    )

    # ------------------------------------------------------------------- WBTC
    d.append(
        {
            "id": "WBTC",
            "asset": "Wrapped Bitcoin (WBTC)",
            "chain": "ethereum",
            "token": "0x2260FAC5E5542a773Aa44fBCfeDf7C193bc2C599",
            "settlement": "BTC held by a custodian",
            "entities": {
                "WBTC_GOV": {
                    "label": "operator of the WBTC controller wallet",
                    "role": "owner of the Controller, which owns the token",
                    "attribution": "unresolved: ten wallet owner keys, no "
                    "organisational attribution from chain data",
                    "accountable": True,
                    "accountable_basis": "legal premise: the report names BitGo among the sample's "
                    "identified governance regimes",
                    "keys": [
                        {
                            "address": "0x972eed35781f09987a5c40f761f6a24623c570de",
                            "arrangement": "MultiSigWalletWithDailyLimit 6-of-10, on-chain "
                            "proposals (4 Submission, 19 Confirmation, 3 Execution)",
                            "provenance": [
                                p("aux:WBTC-controller.holders"
                                  ".0x972eed35781f09987a5c40f761f6a24623c570de.probes.required()",
                                  6),
                                p("aux:WBTC-controller.holders"
                                  ".0x972eed35781f09987a5c40f761f6a24623c570de.signers", 10),
                                p("windows:gates[issuer=WBTC].total_pre_execution_records", 23),
                                p("windows:gates[issuer=WBTC]"
                                  ".multisig_submission_to_execution_s.median", 1958688.0),
                            ],
                        }
                    ],
                },
                "WBTC_CUSTODIAN": {
                    "label": "operator of the custodian address named by the Members contract",
                    "role": "custodian pointer in the WBTC membership contract",
                    "attribution": "read: Members.custodian(). What the address controls is not "
                    "read; the mechanism is quoted from the frozen report only",
                    "accountable": True,
                    "accountable_basis": "legal premise: a named custodian",
                    "keys": [
                        {
                            "address": "0xb0f42d187145911c2ad1755831aded125619bd27",
                            "arrangement": "not read",
                            "provenance": [
                                p("aux:WBTC-controller.holders"
                                  ".0x3e8640574aa764763291ed733672d3a105107ac5.probes.custodian()",
                                  "0xb0f42d187145911c2ad1755831aded125619bd27"),
                                p("aux:WBTC-controller.role_views.members()",
                                  "0x3e8640574aa764763291ed733672d3a105107ac5"),
                            ],
                        }
                    ],
                },
            },
            "operations": {
                "transfer": {
                    "status": "backed",
                    "M": [
                        C(
                            ["WBTC_GOV"],
                            "global pause on the token, reached through the Controller",
                            "function pause() public onlyOwner whenNotPaused (token) ; "
                            "function pause() external onlyOwner returns (bool) (Controller)",
                            "global",
                            "on-chain proposal ledger, median 22.7 d on n=3 proposals; the "
                            "primitive itself has never been used (0 Pause events)",
                            K(6, 10, "MultiSigWalletWithDailyLimit 6-of-10, on-chain proposals"),
                            [
                                p("survey:WBTC.freeze_functions[name=pause].decl",
                                  "function pause() public onlyOwner whenNotPaused"),
                                p("survey:WBTC.role_views.owner()",
                                  "0xca06411bd7a7296d7dbdd0050dfc846e95febeb7"),
                                p("aux:WBTC-controller.role_views.owner()",
                                  "0x972eed35781f09987a5c40f761f6a24623c570de"),
                                p("aux:WBTC-controller.freeze_functions"
                                  "[decl~function pause() external onlyOwner returns (bool)].decl",
                                  "function pause() external onlyOwner returns (bool)"),
                                p("survey:WBTC.event_counts.Pause", 0),
                            ],
                            note="no standard proxy route was identified for the token; the "
                            "audit does not prove absence of every blocking upgrade path",
                        )
                    ],
                },
                "redeem": {
                    "status": "unbacked",
                    "why": "The custodian pointer is observed, but its asserted control of "
                    "BTC redemption is supported only by report prose. No captured gating "
                    "declaration or custody document establishes that capability.",
                    "M": [
                        C(
                            ["WBTC_CUSTODIAN"],
                            "custodian control of minting and redemption of the underlying BTC",
                            "Members.custodian() read; the gating role is quoted from the frozen "
                            "report, not from a declaration",
                            "global",
                            "not measured",
                            K(None, None, "not read"),
                            [
                                p("aux:WBTC-controller.holders"
                                  ".0x3e8640574aa764763291ed733672d3a105107ac5.probes.custodian()",
                                  "0xb0f42d187145911c2ad1755831aded125619bd27"),
                                rep("which gates minting and"),
                            ],
                            tier="B",
                            unverified_reason="A custodian-address read does not establish "
                            "that address's control of BTC redemption. The report's gating "
                            "assertion has no underlying declaration or custody document "
                            "in the frozen evidence.",
                        )
                    ],
                    "unbacked_components": [
                        "whether the global pause blocks the burn step of redemption: the WBTC "
                        "burn declaration and its modifiers are not captured in any artefact, so "
                        "the ledger-dependency assumption cannot be checked here",
                        "the merchant whitelisting condition on burn requests: the Members "
                        "contract's declarations are not captured, only its pointers",
                    ],
                },
                "withdraw": {
                    "status": "unbacked",
                    "M": [],
                    "why": "the key arrangement holding the BTC collateral is not read into any "
                    "frozen artefact. The three-key arrangement quoted in the manuscript comes "
                    "from a third-party source, not from this project's measurements",
                },
            },
        }
    )

    # -------------------------------------------------------------------- DAI
    d.append(
        {
            "id": "DAI",
            "asset": "Dai (DAI)",
            "chain": "ethereum",
            "token": "0x6B175474E89094C44Da98b954EedeAC495271d0F",
            "settlement": "on-chain collateral, no issuer redemption channel surveyed",
            "entities": {},
            "operations": {
                "transfer": {
                    "status": "not_found",
                    "M": [],
                    "why": "no transfer-blocking path was identified by the survey's "
                    "function vocabulary, standard proxy slots or zero-argument role "
                    "views. In particular, ward-based authorization was not exhaustively "
                    "resolved, so this is not proof of an empty blocking family",
                    "provenance": [
                        p("survey:DAI.freeze_functions", {"len": 0}),
                        p("survey:DAI.role_views", {"len": 0}),
                        p("survey:DAI.implementation_used",
                          "0x6b175474e89094c44da98b954eedeac495271d0f"),
                    ],
                    "method_bound": "the survey follows zero-argument address views and standard "
                    "proxy slots; DAI's ward-based authorisation exposes no such view, so this "
                    "is a limit on the method's reach. No blocking capability over transfer "
                    "was found by those checks; additional source/control-path analysis is "
                    "required before claiming none can exist",
                },
                "redeem": {
                    "status": "unbacked",
                    "M": [],
                    "why": "no issuer or protocol redemption route was surveyed for this "
                    "deployment; an unexamined route is not an inapplicable operation",
                },
                "withdraw": {
                    "status": "unbacked",
                    "M": [],
                    "why": "the relevant settlement and custody routes were not audited; "
                    "their absence is not established",
                },
            },
        }
    )

    for dep in d:
        for entity in dep["entities"].values():
            entity["attribution_status"] = "unresolved"
            entity["attribution_note"] = entity.pop("attribution")
            entity["scope"] = "A role/address label is not verified organizational control."
        for cell in dep["operations"].values():
            # The historical spec used M for assumed entity coalitions. Do not export
            # that symbol: the evidence establishes paths, not a complete minimal family.
            paths = cell.pop("M")
            cell["control_paths"] = [
                path for path in paths if path.get("blocking_capability") != "unverified"
            ]
            unverified = [
                path for path in paths if path.get("blocking_capability") == "unverified"
            ]
            if unverified:
                cell["unverified_paths"] = unverified
            cell["minimal_blocking_family_proved"] = False
            if cell["status"] == "not_found":
                cell["absence_proved"] = False
                cell["upgrade_inspection"] = {
                    "scope": "surveyed function vocabulary and standard proxy slots",
                    "blocking_upgrade_absence_proved": False,
                    "qualification": "Empty standard slots do not rule out bespoke "
                    "delegation, role changes or other privileged transfer conditions.",
                }
        dep["operations"]["transfer"]["state_read"] = gate_read(dep)
    check_pins()
    return d


def _refs(node):
    """Every provenance pointer below a node of the audit."""
    if isinstance(node, dict):
        if "ref" in node:
            yield node["ref"]
        for value in node.values():
            yield from _refs(value)
    elif isinstance(node, list):
        for value in node:
            yield from _refs(value)


def gate_read(dep):
    """Block and UTC date of the state reads behind a deployment's entities and transfer
    cell: the pinned block on Ethereum, the end of the recorded bracket on Tron."""
    stamps = {}
    for ref in _refs([dep["entities"], dep["operations"]["transfer"]]):
        kind, _, rest = ref.partition(":")
        if kind in ("survey", "aux"):
            key = rest.partition(".")[0]
            stamps[f"{kind}:{key}"] = ART[kind][key].get("state_read") or {}
        elif kind == "tron":
            stamps["tron"] = ART["tron"].get("state_read") or {}
    if dep["chain"] == "tron":
        tron = ART["pinned"]["tron"]
        head = tron["block_after"]
        ok = all(s.get("block_after") == head and s.get("unchanged_since_snapshot")
                 for s in stamps.values())
        rebuilt = tron["reconstruction"]
        extra = {"pinned": False, "block_before": tron["block_before"]["number"],
                 "unchanged_since_block": tron["unchanged_since_snapshot"]["snapshot"]["block"],
                 "historical_read_obtained": tron["historical_read_obtained"],
                 "reconstructed_at_block": rebuilt["block"]["number"],
                 "reconstructed_at_utc": rebuilt["block"]["utc"],
                 "reconstruction_equals_head_read": all(rebuilt["equals_head_read"].values())}
    else:
        head = ART["pinned"]["ethereum"]["block"]
        ok = all(s.get("block") == head["number"] for s in stamps.values())
        extra = {"pinned": True}
    if not (stamps and ok):
        FAILURES.append(f"{dep['id']}: a read behind the transfer cell is not at the "
                        "block recorded in the read ledger")
    return {"chain": dep["chain"], **extra, "block": head["number"],
            "block_timestamp": head["timestamp"], "block_utc": head["utc"],
            "block_date": head["utc"][:10], "records": sorted(stamps),
            "ledger": str(PINNED.relative_to(ROOT))}


def check_pins():
    """One block per chain: every stamped record, holder and ledger row is at the gate-log
    cutoff, no endpoint pair disagreed, and the Tron reading is tied to the event snapshot."""
    eth, tron = ART["pinned"]["ethereum"], ART["pinned"]["tron"]
    pin = eth["block"]["number"]
    stamps = [node.get("state_read", {}).get("block")
              for kind in ("survey", "aux") for rec in ART[kind].values()
              for node in (rec, *rec["holders"].values())]
    for ok, why in (
        (pin == ART["windows"]["measured_at_block"], "ledger block is not the gate-log cutoff"),
        ({pin} == set(stamps), "a survey record or holder is not stamped with the pinned block"),
        ({pin} == {r["block"] for r in eth["reads"]}, "ledger reads at more than one block"),
        (eth["agreement"]["disagreements"] == 0 and not eth["third_endpoint_sample"]["differing"],
         "archive endpoints disagree on a read"),
        (tron["unchanged_since_snapshot"]["holds"],
         "the Tron reading is not tied to the event snapshot"),
        (tron_rebuilt()[0],
         "the Tron configuration replayed from the creation transactions is not the head read"),
        (tron_rebuilt()[1], "the Tron governance event list fails a completeness check"),
        (tron_gate_shown(), "addBlackList on the Tron token is not shown to be owner-only"),
        (tron_source_closed(), "a write of the Tron authority state outside the constructors "
         "is not shown to be gated and logged in source that compiles to the deployed code"),
        (tron_read_dated(), "the unpinned Tron capture is not dated by the ledger to an "
         "interval after the reconstruction block with the derived values"),
        (tron["reconstruction"]["observed_behaviour"]["holds"]
         and tron["reconstruction"]["observed_behaviour"]["derived_owner_set"]
         == tron["reconstruction"]["wallet"]["owners"]
         and tron["reconstruction"]["observed_behaviour"]["derived_threshold"]
         == tron["reconstruction"]["wallet"]["required"],
         "the Tron wallet's ledger does not show the derived owners and threshold in use"),
    ):
        if not ok:
            FAILURES.append("pinned reads: " + why)


# ------------------------------------------------------------------ gate workflows
# Deployment whose per-address freeze role is held by a contract -> that gate's log census.
FREEZE_GATE_LOG = {"USDT-ETH": "USDT", "FDUSD": "FDUSD", "TUSD": "TUSD", "USDY": "USDY",
                   "RLUSD": "RLUSD"}
# What the other gates with a pending record govern; none of them is a per-address freeze.
OTHER_GATE = {"WBTC": "global pause", "PAXG": "upgrade and role administration",
              "USDe": "minter administration", "GUSD": "implementation swap"}
EARLIER_GATE = "USDP/PYUSD (historical)"


def gate_workflows(deps):
    """Which workflow gates each deployment's per-address freeze, whether it leaves a pending
    record before the effecting transaction, and which other gates leave one."""
    logged = {gate["issuer"]: gate for gate in ART["windows"]["gates"]}
    shapes = {shape["key"]: shape for shape in ART["windows"]["freeze_transaction_shape"]}
    earlier, rows, freeze_gates = logged[EARLIER_GATE], [], set()
    owners = {h["key"]: h for h in ART["windows"]["freeze_registry_owners"]}
    for dep in deps:
        path = next((c for c in dep["operations"]["transfer"]["control_paths"]
                     if c["scope"].startswith("per-address")), None)
        row = {"deployment": dep["id"], "per_address_freeze": bool(path)}
        rows.append(row)
        if not path:
            continue
        how = path["key_coalition"]["arrangement"]
        family = ("on-chain proposal ledger" if "on-chain proposals" in how else
                  "off-chain signature aggregation" if "off-chain aggregation" in how else
                  "single account, one transaction" if how == SINGLE["arrangement"] else None)
        pending = family == "on-chain proposal ledger"
        gate = logged.get(FREEZE_GATE_LOG.get(dep["id"]))
        # The account or contract that holds the freeze role at the read block.
        holder = dep["entities"][path["operator_labels"][0]]["keys"][0]["address"]
        row |= {"mechanism": path["mechanism"], "gate": how, "gate_address": holder,
                "gate_is_contract": family != "single account, one transaction",
                "threshold": path["key_coalition"]["threshold"],
                "signers": path["key_coalition"]["signers"], "workflow": family,
                "pending_record_before_effect": pending}
        if gate and gate["address"].lower() != holder.lower():
            FAILURES.append(f"{dep['id']}: the censused gate is not the recorded role holder")
        if gate:
            freeze_gates.add(gate["issuer"])
            agrees = gate["advance_notice_on_chain"] == pending == bool(
                gate["total_pre_execution_records"])
            row |= {"gate_contract": gate["address"],
                    "pre_execution_records": gate["total_pre_execution_records"],
                    "executions": gate["total_executions"],
                    "evidence": f"windows:gates[issuer={gate['issuer']}]"}
        elif dep["chain"] == "tron":
            agrees = pending and ART["tron"]["proposal_state_is_public"] and ART["pinned"][
                "tron"]["reconstruction"]["observed_behaviour"]["holds"]
            row["evidence"] = ("tron:proposal_state_is_public; "
                               "pinned:tron.reconstruction.observed_behaviour")
        else:
            agrees = family == "single account, one transaction"
            row["evidence"] = ("the role holder is an externally owned account: no gate "
                               "contract stands before the effecting call")
        if not agrees:
            FAILURES.append(f"{dep['id']}: the freeze gate's workflow class does not follow "
                            "from its recorded arrangement and log census")
        shape = shapes.get(FREEZE_GATE_LOG.get(dep["id"], dep["id"]))
        if shape and dep["chain"] == "ethereum":
            # Through the read-block gate: sent to it if it is a contract, by it if an account.
            counted = "call_targets" if row["gate_is_contract"] else "senders"
            through = shape[counted].get(holder.lower(), 0)
            row |= {"freeze_transactions": shape["transactions"],
                    "freeze_transactions_through_gate_at_read_block": through,
                    "freeze_transactions_otherwise": shape["transactions"] - through,
                    "counted_by": ("destination of the transaction" if row["gate_is_contract"]
                                   else "sender of the transaction")}
            if shape["key"] in owners:
                history = owners[shape["key"]]
                if (history["owner_at_read_block"] != holder.lower() or through
                        != history["freeze_transactions_sent_to_gate_at_read_block"]):
                    FAILURES.append(f"{dep['id']}: the registry's owner history does not end "
                                    "at the recorded gate")
                row["gate_history"] = {
                    key: history[key] for key in (
                        "statement", "registry", "owner_at_read_block", "logs_to_block",
                        "freeze_transactions_under_earlier_owners", "periods")}
            old = earlier["address"].lower()
            through = shape["call_targets"].get(old)
            if through:
                row["earlier_gate"] = {
                    "gate": earlier["gate"], "address": earlier["address"],
                    "freeze_transactions": through,
                    "pending_record_before_effect": earlier["advance_notice_on_chain"],
                    "pre_execution_records": earlier["total_pre_execution_records"]}
            # One class per transaction, so the read-block and earlier gates cannot both count it.
            side = "destination" if row["gate_is_contract"] else "sender"
            pairs = shape["sender_by_destination"]
            first = [p for p in pairs if p[side] == holder.lower()]
            second = [p for p in pairs if p not in first and p["destination"] == old]
            rest = [p for p in pairs if p not in first and p not in second]
            total = lambda part: sum(p["transactions"] for p in part)
            row["freeze_transactions_by_route"] = {
                "rule": "each freeze transaction falls in exactly one class, tested in this "
                "order: at the read-block gate (sent to it if it is a contract, by it if an "
                "account); sent to the earlier gate; neither",
                "read_block_gate": {
                    "transactions": total(first), "matched_on": side,
                    "of_which_sent_to_earlier_gate": total(
                        [p for p in first if p["destination"] == old])},
                "earlier_gate": {"address": old, "transactions": total(second),
                                 "senders": {p["sender"]: p["transactions"] for p in second}},
                "neither": {"transactions": total(rest), "sender_by_destination": rest},
                "sender_by_destination": pairs,
            }
            if (total(first), total(first) + total(second) + total(rest)) != (
                    row["freeze_transactions_through_gate_at_read_block"], shape["transactions"]):
                FAILURES.append(f"{dep['id']}: the route classes do not partition the freeze "
                                "transactions")
    others = []
    for issuer, gate in logged.items():
        if gate["advance_notice_on_chain"] and issuer not in freeze_gates:
            if issuer not in OTHER_GATE:
                FAILURES.append(f"{issuer}: a gate with a pending record is not classified")
                continue
            others.append({"deployment": issuer, "gate": gate["gate"], "address": gate["address"],
                           "governs": OTHER_GATE[issuer], "governs_as_recorded": gate["gates"],
                           "pre_execution_records": gate["total_pre_execution_records"],
                           "executions": gate["total_executions"]})
    names = {flag: [r["deployment"] for r in rows if r.get("pending_record_before_effect") is flag]
             for flag in (True, False)}
    return {
        "rule": "A gate writes a pending record when approval state is committed to the "
        "ledger in a transaction before the one that effects the action. For a gate contract "
        "this is its whole census of pre-execution events up to the cutoff block; a single "
        "externally owned account has no such state. The class describes the gate recorded at "
        "the read block; an earlier gate is listed where freeze transactions were sent to it.",
        "per_address_freeze": rows,
        "other_gates_with_pending_record": others,
        "counts": {
            "deployments": len(rows),
            "with_per_address_freeze": sum(r["per_address_freeze"] for r in rows),
            "freeze_gate_writes_pending_record": names[True],
            "freeze_gate_writes_no_pending_record": names[False],
            "without_per_address_freeze": [r["deployment"] for r in rows
                                           if not r["per_address_freeze"]],
            "other_gates_with_pending_record": len(others),
            "gates_with_pending_record": len(names[True]) + len(others),
            **{key: sum(r.get(key, 0) for r in rows) for key in (
                "freeze_transactions", "freeze_transactions_through_gate_at_read_block",
                "freeze_transactions_otherwise")},
            "freeze_transactions_by_route": {
                route: sum(r["freeze_transactions_by_route"][route]["transactions"]
                           for r in rows if "freeze_transactions_by_route" in r)
                for route in ("read_block_gate", "earlier_gate", "neither")},
        },
    }


def _window(chain):
    """Submission -> Execution summary of the freezes of one USDT wallet."""
    return next(w for w in ART["windows"]["paired_windows"] if f"USDT {chain}" in w["label"])


def window_notice(chain):
    w = _window(chain)
    return (f"on-chain proposal ledger; median {w['median_s'] / 3600:.2f} h "
            f"over n={w['n']:,} freezes")


def confiscation_guards():
    """Whether each surveyed function that destroys the balance of a named address checks,
    in its own body, that the address is frozen first."""
    rows = []
    for key, record in ART["survey"].items():
        for f in record["freeze_functions"]:
            if not (f.get("confiscation") and "body" in f and "address" in f["decl"]
                    and not f["name"].startswith("reclaim")):
                continue
            check = re.search(r"(?:require\s*\(|if\s*\(\s*!)\s*(?:_?is)?(?:Addr)?"
                              r"(?:[Ff]rozen|Black[Ll]isted)\b[^;{]*", f["body"])
            row = {"deployment": key, "function": f["name"],
                   "prior_freeze_check": check and " ".join(check.group(0).split()),
                   "source": f"survey:{key}.freeze_functions[name={f['name']}].body"}
            if not any((r["deployment"], r["function"], bool(r["prior_freeze_check"]))
                       == (key, f["name"], bool(check)) for r in rows):
                rows.append(row)
    return {
        "rule": "a function counts when the vocabulary marks it as confiscation, it takes an "
        "address and its body is captured; the check is read in that body only, so what an "
        "inherited routine such as _burn requires is not captured",
        "functions": rows,
        "without_prior_freeze_check": [f"{r['deployment']}.{r['function']}" for r in rows
                                       if not r["prior_freeze_check"]],
    }


# Conclusions the audit does not support; the report must not state them.
WITHDRAWN = (
    "cannot deprive anyone", "no upgrade path can add one", "cannot be upgraded to",
    'genuine "none" class', "no depriving transition reachable",
    "eleven independent governance regimes", "capability never exercised", "never used",
    "never-used", "unexercised", "writes no log",
    "no interface returns contract state at a past block",
    "no interface serves state at a past block",
)


def report_statements(workflows, deps, summary):
    """The sentences and table cells of the report that carry measured numbers or a conclusion
    the audit bounds, rebuilt from the result fields. The report is written by hand; the audit
    fails if one is absent or if a withdrawn conclusion is still stated."""
    eth, tron = _window("Ethereum"), _window("Tron")
    gates = {gate["issuer"]: gate for gate in ART["windows"]["gates"]}
    shapes = ART["windows"]["freeze_transaction_shape"]
    counts = workflows["counts"]
    quiet = counts["freeze_gate_writes_no_pending_record"]
    silent = [g for g in gates.values() if not g["advance_notice_on_chain"]]
    if any(g["total_pre_execution_records"] for g in silent):
        FAILURES.append("report prose: a gate without advance notice has a pre-execution record")
    # The quorum sentence names the gates with a threshold of two or more.
    single = {FREEZE_GATE_LOG.get(r["deployment"]) for r in workflows["per_address_freeze"]
              if r.get("threshold") == 1}
    safes = [g for g in silent if "Safe" in g["gate"]]
    others = [s for s in shapes if s["key"] not in ("USDT", "USDY")]
    usdy = next(s for s in shapes if s["key"] == "USDY")

    def hours(seconds):
        return f"{seconds / 3600:.2f} h"

    def days(seconds):
        return f"{seconds / 86400:.1f} d"

    def ledger(gate):
        pre, done = gate["pre_execution_events"], gate["execution_events"]
        return (f"**{gate['total_pre_execution_records']:,}** = "
                f"{pre['Submission(uint256)']['count']:,} `Submission` + "
                f"{pre['Confirmation(address,uint256)']['count']:,} `Confirmation` | "
                f"{done['Execution(uint256)']['count']:,} `Execution`")

    out = [
        f"executed **{gates['FDUSD']['total_executions']:,}** transactions and written "
        "**zero** on-chain approval records",
        ledger(gates["USDT"]), ledger(gates["WBTC"]),
        f"**zero** times across **{sum(g['total_executions'] for g in safes):,}** executions",
        f"**{eth['n']:,}** | **{eth['median_s']:,.0f} s = {hours(eth['median_s'])}** | "
        f"{eth['p25_s']:,.0f} s",
        f"{eth['p90_s']:,.0f} s = **{eth['p90_s'] / 3600:.1f} h = {days(eth['p90_s'])}**",
        f"| **{100 * eth['same_block_share']:.2f} %** |",
        f"**{tron['n']:,}** | **{tron['median_s']:,.0f} s = {hours(tron['median_s'])}** | "
        f"{tron['p25_s']:,.0f} s",
        f"Share over 24 h: USDT Ethereum **{100 * eth['share_over_24h']:.2f} %**, USDT Tron "
        f"**{100 * tron['share_over_24h']:.2f} %**. Share under 60 s: "
        f"{100 * eth['share_under_60s']:.2f} % and {100 * tron['share_under_60s']:.2f} %.",
        f"For the {len(quiet)} deployments whose freeze gate writes no pre-execution record",
        f"observable, unbounded: {hours(eth['median_s'])} / {hours(tron['median_s'])} medians, "
        f"{days(eth['p90_s'])} / {days(tron['p90_s'])} p90",
        f"Tether Ethereum (n = {eth['n']:,} freezes), Tether Tron (n = {tron['n']:,} freezes), "
        f"the WBTC controller owner (n = {gates['WBTC']['total_executions']} proposals), the "
        f"PAXG timelock (n = {gates['PAXG']['total_executions']}), the Ethena timelock (n = "
        f"{gates['USDe']['total_executions']}), the Gemini request/confirm path (n = "
        f"{gates['GUSD']['total_executions']}): {counts['gates_with_pending_record']} of "
        f"{counts['gates_with_pending_record']}.",
        f"{', '.join(quiet)} ({len(quiet)} of {len(quiet)}), covering "
        f"{sum(s['events'] for s in others):,} per-address freeze events in "
        f"{sum(s['transactions'] for s in others):,} transactions, plus {usdy['events']:,} "
        f"addresses blocked in {usdy['transactions']:,} Ondo transactions,",
        "across **"
        f"{sum(g['total_executions'] for g in silent if g['issuer'] not in single):,}"
        " executions with 0 on-chain approval records**",
        f"Tether executes in the submission block for **{100 * eth['same_block_share']:.2f} %** "
        "of freezes on Ethereum",
        f"3-of-6 (Ethereum, median {hours(eth['median_s'])}) is slower than 2-of-3 (Tron, "
        f"{hours(tron['median_s'])})",
    ]
    rows = {s["key"]: next(e for e in {**ART["aux"], **ART["survey"]}[s["emitter"]][
        "freeze_events"] if e["name"] == s["event"]) for s in shapes}
    cutoffs = {e["logs_to_block"] for e in rows.values()}
    if len(cutoffs) != 1:
        FAILURES.append("report prose: the freeze censuses do not end at one block")
    later = ", ".join(f"{key} {e['later_events_to_pinned_block']}" for key, e in rows.items()
                      if e["later_events_to_pinned_block"])
    pinned, tron_reads = ART["pinned"]["ethereum"], ART["pinned"]["tron"]
    probes = tron_reads["historical_read_probe_summary"]
    again = pinned["repeated_at"]
    searched = [dep["id"] for dep in deps
                if dep["operations"]["transfer"]["status"] == "not_found"
                and dep["operations"]["transfer"]["absence_proved"] is False]
    attribution = summary["transfer_organization_attribution"]
    freeze = next(e for e in ART["survey"]["FDUSD"]["freeze_events"] if e["name"] == "Freeze")
    guards = confiscation_guards()
    (unguarded,) = guards["without_prior_freeze_check"]
    beyond = [s for s in shapes if s["key"] != "USDT"]
    out += [
        f"Every freeze-event census ends at Ethereum block **{min(cutoffs):,}**",
        f"between that block and the pinned block **{pinned['block']['number']:,}** are "
        f"counted and not added: {later}, none for the other deployments",
        "repeats every read at two earlier blocks, "
        + " and ".join(f"{r['block']['number']:,}" for r in again)
        + f": {again[0]['reads_repeated']:,} reads at each, "
        + f"{sum(len(r['differing']) for r in again)} differing",
        "no historical read was obtained through the documented interface and the tested "
        f"endpoints: {probes['probes']} probes on {probes['hosts']} hosts ("
        + "; ".join(f"{n} {label}" for label, n in probes["outcomes"].items()) + ")",
        f"For {len(searched)} deployments, {' and '.join(searched)}, the search found no "
        "transfer-blocking path; these are bounded negative searches, not proofs of absence",
        "organisational attribution is unresolved for all "
        f"{attribution['unresolved_count']} evidence-bearing transfer cells",
        f"{sum(s['events'] for s in beyond):,} freezes in "
        f"{sum(s['transactions'] for s in beyond):,} transactions in all",
        f"Of the {len(guards['functions'])} surveyed functions that destroy the balance of a "
        f"named address, {len(guards['functions']) - 1} check in their own body that the "
        f"address is frozen; `{unguarded.split('.')[1]}` of {unguarded.split('.')[0]} does not",
    ]
    if attribution["verified_single_organization_count"] or not freeze["emitted_by"] \
            or freeze["count"]:
        FAILURES.append("report prose: a pinned conclusion no longer follows from the fields")
    where = freeze["emitted_by"][0]
    out.append(f"The deployed `{where['function']}` emits `Freeze` (`{where['file']}:"
               f"{where['line']}`) and no `Freeze` log exists up to the census block")
    for s in shapes:
        what = (f"{s['events']:,} addresses in {s['logs']:,} `{s['event']}` logs"
                if s["events"] != s["logs"] else f"{s['events']:,} `{s['event']}`")
        out.append(f"| {s['key']} | {what} | {s['transactions']:,} | "
                   f"{s['targets_per_transaction_max']:,} |")
    read, closure = tron_reads["earlier_state_read"], tron_reads["source_closure"]
    low, high, gap = read["lower_bound"], read["upper_bound"], read["after_reconstruction_block"]
    walls = [w for w in closure["wallet"]["writes"] if w["required_events"]]
    code = closure["wallet"]["compilation"]["runtime_bytes"]["deployed"], closure["token"][
        "compilation"]["runtime_bytes"]["compiled"]
    out += [
        f"returned `transactionCount` = {read['capture']['transaction_count']:,}; Submission "
        f"{low['submission']:,} is in block {low['number']:,} ({low['utc']}) and Submission "
        f"{high['submission']:,} in block {high['number']:,} ({high['utc']})",
        f"between {gap['blocks']['at_least']:,} and {gap['blocks']['at_most']:,} blocks "
        f"({gap['hours']['at_least']:.1f} to {gap['hours']['at_most']:.1f} hours) after the "
        f"reconstruction block {gap['reconstruction_block']:,}",
        f"{len(walls)} statements write the wallet's owner list, owner mapping or threshold: "
        f"{sum(w['constructor'] for w in walls)} in the constructor and "
        f"{sum(not w['constructor'] for w in walls)} in functions that only the wallet itself "
        "may call and that always log",
        f"byte-identical to the deployed code up to the metadata hash ({code[0]:,} bytes for "
        f"the wallet, {code[1]:,} for the token)",
    ]
    report = " ".join(ART["report"].split())
    for statement in out:
        if " ".join(statement.split()) not in report:
            FAILURES.append(f"report prose: {REPORT.relative_to(ROOT)} does not state "
                            f"{statement!r}")
    for phrase in WITHDRAWN:
        if phrase.lower() in report.lower():
            FAILURES.append(f"report prose: {REPORT.relative_to(ROOT)} still states "
                            f"{phrase!r}, which the audit does not support")
    return out


# --------------------------------------------------------------------- summary

# What a backed path below tier A still leaves open; listed beside the unbacked cells.
RESIDUAL = {
    "B": "tier-B (frozen report prose, no machine-readable read)",
    "R": "tier-R (owner, signer set and threshold replayed to a stated block, not read at "
         "it; the owner-only gate declared in verified source that compiles to the deployed "
         "code, and shown by simulation at head state, not at the block)",
}


def summarise(deps):
    ops = ("transfer", "redeem", "withdraw")
    per_op = {}
    for o in ops:
        st = {}
        for dep in deps:
            s = dep["operations"][o]["status"]
            st[s] = st.get(s, 0) + 1
        per_op[o] = st

    unresolved, min_keys = [], {}
    for dep in deps:
        t = dep["operations"]["transfer"]
        if t["status"] != "backed":
            continue
        if any(c["entity_coalition"]["status"] == "unresolved"
               for c in t["control_paths"]):
            unresolved.append(dep["id"])
        mk = [c["key_coalition"]["min_keys"] for c in t["control_paths"]
              if c["key_coalition"]["min_keys"] is not None]
        if mk:
            min_keys[dep["id"]] = min(mk)

    tiers = {}
    for o in ops:
        row = {"A": 0, "R": 0, "B": 0, "D": 0, "none": 0}
        for dep in deps:
            cell = dep["operations"][o]
            ts = {c["tier"] for c in cell["control_paths"]}
            if not ts:
                row["none"] += 1
            else:
                # a cell counts once, at its strongest tier: A beats R beats B beats D
                row[next(t for t in "ARBD" if t in ts)] += 1
        tiers[o] = row

    unbacked = []
    for dep in deps:
        for o in ops:
            cell = dep["operations"][o]
            if cell["status"] in ("unbacked", "partial"):
                unbacked.append({
                    "deployment": dep["id"],
                    "operation": o,
                    "status": cell["status"],
                    "why": cell.get("why") or "; ".join(cell.get("unbacked_components", [])),
                })
        for o in ops:
            for c in dep["operations"][o]["control_paths"]:
                if c["tier"] in RESIDUAL:
                    unbacked.append({
                        "deployment": dep["id"],
                        "operation": o,
                        "status": RESIDUAL[c["tier"]],
                        "why": c["mechanism"],
                    })

    # One unambiguous value per deployment-operation cell, so an outside check counts 48
    # and never the number of paths or statuses found at several depths.
    census = []
    for dep in deps:
        for o in ops:
            cell = dep["operations"][o]
            ts = {c["tier"] for c in cell["control_paths"]}
            cell["cell_tier"] = next((t for t in "ARBD" if t in ts), "none")
            census.append({
                "deployment": dep["id"],
                "operation": o,
                "cell_status": cell["status"],
                "cell_tier": cell["cell_tier"],
                "n_control_paths": len(cell["control_paths"]),
                "n_unverified_paths": len(cell.get("unverified_paths", [])),
            })
    hist = {}
    for row in census:
        hist[row["cell_status"]] = hist.get(row["cell_status"], 0) + 1
    tier_hist = {}
    for row in census:
        tier_hist[row["cell_tier"]] = tier_hist.get(row["cell_tier"], 0) + 1
    n_backed = sum(1 for r in census if r["cell_tier"] != "none")
    n_unbacked = hist.get("unbacked", 0)
    n_empty = hist.get("empty", 0)
    n_not_found = hist.get("not_found", 0)
    n_na = hist.get("not_applicable", 0)

    return {
        "n_deployments": len(deps),
        "per_operation_status": per_op,
        "cell_census": {
            "n_cells": len(census),
            "identity": f"{n_backed} evidence-bearing + {n_unbacked} unbacked "
            f"+ {n_not_found} not found + {n_empty} proved empty "
            f"+ {n_na} not applicable = {len(census)}",
            "backed": n_backed,
            "unbacked": n_unbacked,
            "not_found": n_not_found,
            "proved_empty": n_empty,
            "not_applicable": n_na,
            "by_cell_status": hist,
            "by_cell_tier": tier_hist,
            "n_control_paths": sum(r["n_control_paths"] for r in census),
            "n_unverified_paths": sum(r["n_unverified_paths"] for r in census),
            "how_to_count": "count `cell_tier` or `cell_status` in `rows` below, or the "
            "same two fields on each deployments[].operations[o]. One value per cell, 48 "
            "rows. Do not count tiers on individual control paths: several may occur "
            "in one cell. Evidence-bearing includes partial and documentary cells, "
            "and does not mean a complete minimal blocking family was proved. Observed "
            "mechanisms whose blocking implication is unverified remain in unverified_paths "
            "and do not contribute a positive control path or evidence tier to the cell.",
            "absence_scope": "USDe and DAI transfer are not_found: the surveyed methods "
            "identified no blocking path, but did not prove absence. DAI redemption "
            "and withdrawal are unbacked because unsurveyed is not inapplicable. "
            "No cell currently establishes an exhaustive empty blocking family.",
            "rows": census,
        },
        "per_operation_evidence_tier": tiers,
        "tier_meaning": {
            "A": "on-chain read in a frozen JSON artefact",
            "R": "owner, signer set and threshold at a stated block replayed from the creation "
            "transactions and the governance events up to it, equal to a later read of current "
            "state; the gating function shown to be owner-only by simulation at head state",
            "B": "on-chain read quoted only in the frozen report",
            "D": "documentary: a clause of the issuer's published terms, held as a short "
            "excerpt with the address, dates and checksum of the snapshot it was taken from; "
            "the full text is not redistributed. Establishes control by contract, never by code",
            "none": "no positive control path is backed; consult status to distinguish "
            "an unsurveyed operation from a bounded negative search",
        },
        "transfer_organization_attribution": {
            "unresolved_deployments": unresolved,
            "unresolved_count": len(unresolved),
            "verified_single_organization_count": 0,
            "optimistic_lower_bound_per_deployment": {key: 1 for key in unresolved},
            "scope": "The singleton lower bound is an attribution scenario, not evidence "
            "that one organization controls the required keys. No organizational upper "
            "bound or actual jurisdictional reach is established.",
        },
        "transfer_recorded_min_keys": min_keys,
        "transfer_recorded_min_keys_equal_one": sorted(k for k, v in min_keys.items() if v == 1),
        "key_count_scope": "Smallest requirement among recorded paths, not a proof of "
        "minimality over all possible routes. A signature/key count is not an organization "
        "count. Tier B remains report-only and missing key arrangements remain unresolved.",
        "documentary_cells": [
            {"deployment": dep["id"], "operation": o,
             "document": dep["operations"][o].get("document"),
             "clauses": len(dep["operations"][o].get("clauses", []))}
            for dep in deps for o in ops
            if dep["operations"][o]["status"] == "documentary"
        ],
        "unbacked": unbacked,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true",
                    help="verify provenance pointers only, write nothing")
    ap.add_argument("--excerpts-only", action="store_true",
                    help="verify as a tree without the full terms texts does, even if they "
                         "are on this machine")
    ap.add_argument("--excerpts", action="store_true",
                    help=f"rebuild {TERMS.relative_to(ROOT)} from the full terms texts on "
                         "this machine, then exit")
    ap.add_argument("--lookup", action="store_true",
                    help="with --excerpts: ask the Internet Archive for its copy nearest the "
                         "fetch date (read-only) instead of keeping the recorded answer")
    args = ap.parse_args()
    MODE["excerpts_only"] = args.excerpts_only

    if args.excerpts:
        MODE["full_text_pointers"] = True
        write_excerpts(deployments(), args.lookup)
        return 1 if FAILURES else 0
    deps = deployments()
    terms = check_terms()
    summary = summarise(deps)
    workflows = gate_workflows(deps)
    statements = report_statements(workflows, deps, summary)

    print(f"provenance pointers checked: {len(CHECKED)}")
    if FAILURES:
        print(f"PROVENANCE FAILURES: {len(FAILURES)}")
        for f in FAILURES:
            print("  FAIL", f)
        print("RESULT coalition audit REJECTED — a cell cites an artefact that does not say that")
        return 1

    print("RESULT every provenance pointer resolves and matches the frozen artefacts")
    print(f"  deployments            {summary['n_deployments']}")
    for o, st in summary["per_operation_status"].items():
        print(f"  {o:<9} status        {st}")
    attribution = summary["transfer_organization_attribution"]
    print(f"  organization count    unresolved for {attribution['unresolved_count']} "
          "evidence-bearing transfer cells; no verified single-organization claim")
    print(f"  advisory rows          {len(summary['unbacked'])}"
          " (unbacked cells, partial cells and tier-B paths; NOT a cell count)")
    one_key = summary["transfer_recorded_min_keys_equal_one"]
    print(f"  one-signature paths    {len(one_key)} ({', '.join(one_key)})")
    for o, row in summary["per_operation_evidence_tier"].items():
        print(f"  {o:<9} tiers         {row}")
    print(f"  documentary cells      {len(summary['documentary_cells'])}")
    print(f"  cell census            {summary['cell_census']['identity']}")
    print(f"  by cell tier           {summary['cell_census']['by_cell_tier']}"
          f"  ({summary['cell_census']['n_control_paths']} control paths across "
          f"{summary['cell_census']['n_cells']} cells)")
    print(f"  issuer terms           {terms['excerpts']} excerpts verified by checksum; "
          + (f"full snapshot verified for {terms['full_texts_verified']} of "
             f"{terms['documents']} documents" if terms["full_texts_verified"] else
             "the full texts were not available here and are not redistributed"))

    if args.check:
        return 0

    doc = {
        "schema_version": 2,
        "generated_by": "scripts/coalition_audit.py",
        "what_this_is": "operation-indexed control-path evidence for the surveyed deployments, "
        "with key requirements separated from unresolved organizational attribution. Each "
        "positive path is traced to a frozen artefact or issuer terms and tiered accordingly. "
        "Observed mechanisms without supported blocking implications are retained separately "
        "under unverified_paths. Neither exhaustive minimal families nor single-organization "
        "control are claimed",
        "inputs": {
            str(pth.relative_to(ROOT)): hashlib.sha256(pth.read_bytes()).hexdigest()[:16]
            for pth in (SURVEY, AUXF, WINDOWS, TRON, REPORT, PINNED, TERMS)
        },
        "documents": {
            key: {
                "path": str(TERMS.relative_to(ROOT)), "title": held["title"],
                "url": held["url"], "document_date": held["document_date"],
                "accessed": held["fetched"], "bib_key": held["bib_key"],
                "sha256": held["snapshot"]["sha256"][:16],
                "bib_present": bool(held.get("bib_key")) and bib_ok(held["bib_key"]),
                "issuer": held["issuer"], "snapshot_bytes": held["snapshot"]["bytes"],
                "full_text_redistributed": held["snapshot"]["redistributed"],
                "excerpts": len(held["excerpts"]),
                "archived_copy": {k: held["archived_copy"].get(k)
                                  for k in ("archive", "found", "url", "utc")}
                | {"excerpts_found": sum(
                    held["archived_copy"].get("excerpts_found", {}).get(e["sha256"], False)
                    for e in held["excerpts"])},
            }
            for key, held in ART["terms"]["documents"].items()
        },
        "measured_at_block": ART["windows"]["measured_at_block"],
        "state_reads": {
            "ledger": str(PINNED.relative_to(ROOT)),
            "table_field": "deployments[].operations.transfer.state_read: block, block_utc "
            "and block_date of the reads behind each recorded transfer gate",
            "ethereum": {key: ART["pinned"]["ethereum"][key]
                         for key in ("pinned", "block", "agreement", "third_endpoint_sample",
                                     "etherscan_tag_probe")}
            | {"repeated_at": [{key: row[key] for key in row if key != "differing"}
                               | {"differing": len(row["differing"])}
                               for row in ART["pinned"]["ethereum"]["repeated_at"]]},
            "tron": {key: ART["pinned"]["tron"][key]
                     for key in ("pinned", "why_not_pinned", "historical_read_obtained",
                                 "historical_read_probe_summary",
                                 "block_before", "block_after", "unchanged_since_snapshot")}
            | {"historical_read_probes": len(ART["pinned"]["tron"]["historical_read_probes"]),
               # The replayed events and the completeness evidence stay in the ledger file.
               "reconstruction": {key: ART["pinned"]["tron"]["reconstruction"][key] for key in (
                   "claim", "block", "block_rule", "wallet", "token", "unchanged_from_block",
                   "unchanged_through_block", "equals_head_read", "observed_behaviour")},
               "blacklist_gate": ART["pinned"]["tron"]["blacklist_gate"],
               # The write sites, sources and submissions stay in the ledger file.
               "source_closure": {
                   key: ART["pinned"]["tron"]["source_closure"][key]
                   for key in ("claim", "holds", "remaining_dependency")} | {
                   where: {key: ART["pinned"]["tron"]["source_closure"][where][key] for key in (
                       "contract", "checks", "compilation", "opcodes", "writes_without_an_event",
                       "holds")} for where in ("wallet", "token")},
               "earlier_state_read": {
                   key: ART["pinned"]["tron"]["earlier_state_read"][key] for key in (
                       "claim", "rule", "lower_bound", "upper_bound", "read_interval",
                       "after_reconstruction_block", "equals", "own_clock", "checks", "holds",
                       "shows", "does_not_show")}},
            "differences_from_unpinned_capture":
                ART["pinned"]["comparison_with_unpinned_capture"]["differences"],
        },
        "operations": {
            "transfer": "the holder moves units of the asset on the asset's own ledger to an "
            "address of the holder's choosing",
            "redeem": "the holder exchanges units for the settlement asset through the issuer's "
            "or protocol's primary channel",
            "withdraw": "the settlement asset is released from the custodian that holds it",
        },
        "entity_resolution": {
            "rule": "operator labels do not resolve organizations. Recorded key requirements "
            "are separate from entity_coalition, whose technical organization count remains "
            "unresolved. Unattributed signers are not treated as a verified single entity",
            "consequence": "one controlling organization is an optimistic lower-bound scenario "
            "only. Keys may belong to independent organizations and a single key may itself "
            "be jointly controlled. No finite organizational upper bound follows from key "
            "counts without additional control assumptions",
            "evidence_that_keys_are_not_entities": "one externally owned account holds the "
            "asset-protection role of PYUSD, USDP, PAXG and BUSD, so four token-level roles "
            "resolve to one key; and no Safe owner set in the sample carries an organisational "
            "attribution readable from the chain",
            "legal_reach": "unresolved. A sufficient legally reachable coalition can be "
            "evaluated only after organizational attribution, current authority and ability "
            "to compel action are established; the optimistic count alone implies no reach",
        },
        "status_values": {
            "backed": "the recorded paths resolve to frozen on-chain evidence. This verifies "
            "the stated provenance, not exhaustive route coverage or organizational attribution",
            "documentary": "the cell rests on a clause of the issuer's published terms, quoted "
            "as a short excerpt held with the address, dates and checksum of the snapshot it "
            "was taken from; the full text is not redistributed; control by contract, not by "
            "code",
            "partial": "the cell has at least one backed path and at least one component "
            "that is not backed",
            "not_found": "the specified inspection found no blocking path; absence is not "
            "proved and uninspected privileged mechanisms may remain",
            "empty": "reserved for a proved absence of blocking coalitions under an explicit "
            "complete model; no current cell has this status",
            "unbacked": "the route or its control is not established by the frozen evidence; "
            "the cell supports neither a positive capability claim nor an absence claim. "
            "Related observations may be retained separately under unverified_paths",
            "not_applicable": "reserved for a documented operation outside the defined holder "
            "scope, not merely an operation that was not surveyed",
        },
        "upgrade_scope": {
            "blocking_condition": "an authorized reachable replacement can block a mandatory "
            "step on every valid route for the specified operation",
            "mere_upgrade_presence_is_sufficient": False,
            "standard_slot_absence_proves_no_upgrade": False,
            "examples": "restricted safety-preserving upgrades need not enable blocking; "
            "bespoke delegation may exist despite empty standard proxy slots",
        },
        "provenance_tiers": {
            "A": "on-chain read: machine-readable read or quoted declaration in a frozen JSON "
            "artefact",
            "R": "reconstructed: owner, signer set and threshold at a stated block, replayed "
            "from the creation transactions and every governance event up to it and equal to "
            "a later read of current state (state_reads.tron.reconstruction); and addBlackList "
            "shown to run only for that owner by simulated calls at head state, on runtime "
            "code contained in the creation transaction's code, with the deprecation flag "
            "false and no Deprecate event (state_reads.tron.blacklist_gate). The declaration "
            "of addBlackList as onlyOwner is read from the verified source, which we compiled "
            "to the deployed runtime code (state_reads.tron.source_closure). It is not a read "
            "of past state, and the simulation is at head state and not at the block",
            "B": "on-chain read quoted only in results/cross_issuer.md, no machine-readable read",
            "D": "documentary: a clause of the issuer's published terms, held as a short "
            "verbatim excerpt in data/terms/snapshots.json with the address, the document's "
            "date, our fetch date and the checksum and length of the snapshot it was taken "
            "from, its place in that snapshot and its own checksum; the full texts are not "
            "redistributed. The audit checks each excerpt against its checksum and, where the "
            "snapshot is on the machine, the snapshot's checksum and the excerpt's place. A "
            "tier-D cell MUST NOT be reported as equivalent to a tier-A cell: it establishes "
            "who may refuse an operation by contract, not what the deployed code permits",
        },
        "provenance_checks": {"pointers": len(CHECKED), "failures": 0},
        "gate_workflows": workflows,
        "confiscation_guards": confiscation_guards(),
        "report_prose": {
            "file": str(REPORT.relative_to(ROOT)),
            "rule": "each statement is rebuilt from the result fields and must occur in the "
            "hand-written report, whitespace aside",
            "statements": statements,
            "withdrawn_phrases": list(WITHDRAWN),
        },
        "summary": summary,
        "deployments": deps,
    }
    OUT.write_text(json.dumps(doc, indent=1) + "\n")
    print(f"wrote {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
