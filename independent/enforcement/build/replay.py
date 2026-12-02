"""Sequential Gnosis MultiSigWallet replay."""
from __future__ import annotations

from dataclasses import dataclass, field, asdict

from .events import classify, stream


@dataclass
class Proposal:
    chain: str
    pid: int
    s_ts: int
    s_block: int
    s_order: int
    s_tx: str
    submitter: str | None
    destination: str | None
    function: str
    target: str | None
    required_at_s: int
    owners_at_s: list[str]
    confirmations: list[dict] = field(default_factory=list)
    revocations: list[dict] = field(default_factory=list)
    a_ts: int | None = None
    a_block: int | None = None
    a_order: int | None = None
    a_tx: str | None = None
    e_ts: int | None = None
    e_block: int | None = None
    e_tx: str | None = None
    failures: list[dict] = field(default_factory=list)
    gov_change_ts: int | None = None
    gov_change_order: int | None = None
    first_revocation_ts: int | None = None
    first_revocation_order: int | None = None
    submitter_confirmed_at_s: bool = False

    @property
    def n_owners(self) -> int:
        return len(self.owners_at_s)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["n_owners"] = self.n_owners
        return d


def replay(chain: str) -> dict:
    st = stream(chain)
    owners: set[str] = set(o.lower() for o in st["initial_owners"])
    required: int = st["initial_required"]
    props: dict[int, Proposal] = {}
    confirmed: dict[int, set[str]] = {}
    pending: set[int] = set()
    gov_log = [{"ts": st["creation_ts"], "order": -1, "kind": "constructor",
                "owners": sorted(owners), "required": required}]

    def check(pid: int, e: dict) -> None:
        p = props[pid]
        if p.a_ts is None and len(confirmed[pid] & owners) >= required:
            p.a_ts, p.a_block, p.a_order, p.a_tx = e["ts"], e["block"], e["order"], e["tx"]

    for e in st["events"]:
        k = e["kind"]
        pid = e["pid"]
        if k == "Submission":
            pay = st["payloads"].get(pid, {})
            cls = classify(pay.get("data") or "")
            props[pid] = Proposal(
                chain=chain, pid=pid, s_ts=e["ts"], s_block=e["block"], s_order=e["order"],
                s_tx=e["tx"], submitter=pay.get("submitter"),
                destination=pay.get("destination"), function=cls["function"],
                target=cls.get("target"), required_at_s=required,
                owners_at_s=sorted(owners))
            confirmed[pid] = set()
            pending.add(pid)
        elif k == "Confirmation":
            if pid not in props:
                continue
            p = props[pid]
            confirmed[pid].add(e["who"])
            p.confirmations.append({"who": e["who"], "ts": e["ts"], "block": e["block"],
                                    "order": e["order"], "tx": e["tx"]})
            if e["tx"] == p.s_tx and e["who"] == p.submitter:
                p.submitter_confirmed_at_s = True
            check(pid, e)
        elif k == "Revocation":
            if pid not in props:
                continue
            p = props[pid]
            confirmed[pid].discard(e["who"])
            p.revocations.append({"who": e["who"], "ts": e["ts"], "order": e["order"]})
            if p.first_revocation_ts is None:
                p.first_revocation_ts, p.first_revocation_order = e["ts"], e["order"]
        elif k == "Execution":
            if pid not in props:
                continue
            p = props[pid]
            p.e_ts, p.e_block, p.e_tx = e["ts"], e["block"], e["tx"]
            if p.a_ts is None:
                check(pid, e)
            pending.discard(pid)
        elif k == "ExecutionFailure":
            if pid in props:
                props[pid].failures.append({"ts": e["ts"], "tx": e["tx"]})
        else:
            if k == "OwnerAddition":
                owners.add(e["who"])
            elif k == "OwnerRemoval":
                owners.discard(e["who"])
            elif k == "RequirementChange":
                required = e["required"]
            gov_log.append({"ts": e["ts"], "order": e["order"], "kind": k,
                            "who": e["who"], "required": required,
                            "owners": sorted(owners), "tx": e["tx"]})
            for q in pending:
                p = props[q]
                if p.gov_change_ts is None and e["order"] > p.s_order:
                    p.gov_change_ts, p.gov_change_order = e["ts"], e["order"]
                check(q, e)

    return {"chain": chain, "proposals": [props[k] for k in sorted(props)],
            "governance": gov_log, "cutoff_ts": st["cutoff_ts"],
            "final_owners": sorted(owners), "final_required": required}
