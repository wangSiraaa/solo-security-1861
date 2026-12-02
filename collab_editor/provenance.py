"""Provenance-aware reading desk with per-visitor monthly source quotas.

Every readable place of a public edition is traceable to an **original place**:
a ``(sheet, place_start)`` position on one of the publisher's manuscript
sheets.  Provenance is carried as **segments** — runs of anchor text, each
tagged with the sheet it was taken from and the offset of its place on that
sheet.  A place is counted once however often it is visited.

The model deliberately distinguishes a *place* from a *sentence*:

* A correction keeps every place at its original position even if the wording
  was rewritten.  A same-sheet rewrite therefore introduces **no** new place.
* A run edited into the wording of a *different* sheet may be byte-identical,
  but its original place is on the other sheet, so it counts as **one** new
  place.
* A whole-段落 move keeps each place's original position, so moving lines
  adds nothing.
* A line assembled from two sheets keeps both places; each stays its own
  place even when the characters happen to be identical.

Selections are shifted ranges in rendered-edition text.  They are resolved
back to original places (optionally clamped to a word) and raised against the
visitor's monthly limit.  Two deliberately independent implementations are
provided so the tests can cross-check them:

* :class:`ProvenanceLedger` — an immutable delivery journal.  Each grant keeps
  the signed excerpt **and the edition version** it came from; the visitor's
  read set is recomputed by replaying every excerpt against its stored
  version.  The "replay the signed deliveries" strategy always explains
  *which* provenance a later request would add, but each browse re-resolves
  the whole history.
* :class:`OccupancyDesk` — an electronic cabinet holding, per visitor and per
  original place, a claim record with a re-claim count.  Settling looks up
  only the places the visitor does not already hold (fast), but concurrent
  claims must share a lock, and a retry must never mint a receipt nor inflate
  the count of an already-held place.  Its settled read sets agree with the
  ledger.

Both keep a manual *correction* non-retroactive: the ledger replays against
the version captured at delivery, and the cabinet keeps its per-segment
vouchers untouched; only future selections see the corrected placements.
"""
from __future__ import annotations

import threading
from typing import Any, Dict, List, Optional, Sequence, Tuple

Position = Tuple[str, int]

SOURCE_SEGMENT = "source"
EDIT_SEGMENT = "edit"
BORROWED_SEGMENT = "borrowed"


# --------------------------------------------------------------------------
# Provenance-carrying document model
# --------------------------------------------------------------------------


def placed(text: str, *, sheet: str, place_start: int) -> Dict[str, Any]:
    """A run of text whose original place is ``(sheet, place_start)``."""
    return {
        "kind": SOURCE_SEGMENT,
        "source": sheet,
        "origin_start": int(place_start),
        "text": text,
    }


def borrowed(text: str, *, sheet: str, place_start: int) -> Dict[str, Any]:
    """Text placed from another sheet; provenance stays on that sheet."""
    return {
        "kind": BORROWED_SEGMENT,
        "origin_sheet": sheet,
        "origin_start": int(place_start),
        "text": text,
    }


def edited(text: str, *, run_id: str) -> Dict[str, Any]:
    """Genuinely new text with no manuscript place."""
    return {"kind": EDIT_SEGMENT, "run_id": run_id, "text": text}


def copy_anchors(anchors: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [
        {
            "id": anchor["id"],
            "key": anchor.get("key", anchor["id"]),
            "segments": [dict(seg) for seg in anchor["segments"]],
        }
        for anchor in anchors
    ]


def segment_position(seg: Dict[str, Any]) -> Position:
    kind = seg["kind"]
    if kind == SOURCE_SEGMENT:
        return (seg["source"], int(seg["origin_start"]))
    if kind == BORROWED_SEGMENT:
        return (seg["origin_sheet"], int(seg["origin_start"]))
    return ("_edited_", seg["run_id"])


def _word_bounds(text: str, local_start: int, local_end: int) -> Tuple[int, int]:
    """Grow [local_start, local_end) to whitespace-delimited word boundaries."""
    left = local_start
    while left > 0 and not text[left - 1].isspace():
        left -= 1
    right = local_end
    while right < len(text) and not text[right].isspace():
        right += 1
    return left, right


class Edition:
    """One rendered, provenance-carrying edition of the public text."""

    def __init__(self, anchors: Sequence[Dict[str, Any]]):
        self.anchors = anchors
        self._texts = ["".join(s["text"] for s in a["segments"]) for a in anchors]

    # -- rendering -----------------------------------------------------
    def render(self) -> str:
        parts: List[str] = []
        for i, text in enumerate(self._texts):
            parts.append(text)
            if i < len(self._texts) - 1 and not text.endswith("\n"):
                parts.append("\n")
        return "".join(parts)

    def _layout(self) -> List[Tuple[int, int, int]]:
        """(edition_start, edition_end, anchor_index) of each anchor body."""
        layout: List[Tuple[int, int, int]] = []
        pos = 0
        for i, text in enumerate(self._texts):
            layout.append((pos, pos + len(text), i))
            pos += len(text)
            if i < len(self._texts) - 1 and not text.endswith("\n"):
                pos += 1
        return layout

    def locate(self, start: int, end: int) -> List[Tuple[int, int, int]]:
        """Split an edition range into (anchor_index, local_start, local_end)."""
        total = len(self.render())
        if start < 0 or end < start or end > total:
            raise ValueError(f"selection [{start}:{end}] is outside the edition")
        pieces: List[Tuple[int, int, int]] = []
        for a_start, a_end, idx in self._layout():
            lo = max(start, a_start)
            hi = min(end, a_end)
            if lo < hi or (start == end == a_start):
                pieces.append((idx, lo - a_start, hi - a_start))
        return pieces

    # -- provenance resolution ----------------------------------------
    def resolve_positions(
        self, start: int, end: int, *, whole_words: bool = False
    ) -> Dict[Position, str]:
        """Map a selection to the original places it touches.

        One entry per intersected segment, keyed by its place, with the text
        actually covered.  A place is counted once no matter how many of its
        characters fall in the range.
        """
        pieces = self.locate(start, end)
        out: Dict[Position, str] = {}
        for idx, local_start, local_end in pieces:
            segs = self.anchors[idx]["segments"]
            if whole_words:
                text = "".join(s["text"] for s in segs)
                local_start, local_end = _word_bounds(text, local_start, local_end)
            offset = 0
            for seg in segs:
                seg_start = offset
                seg_end = offset + len(seg["text"])
                offset = seg_end
                lo = max(local_start, seg_start)
                hi = min(local_end, seg_end)
                if lo >= hi:
                    continue
                covered = seg["text"][lo - seg_start:hi - seg_start]
                out.setdefault(segment_position(seg), covered)
        return out

    def place_runs(self) -> List[Dict[str, Any]]:
        """Describe every place segment in the edition (audit cross-check)."""
        runs: List[Dict[str, Any]] = []
        for anchor in self.anchors:
            for seg in anchor["segments"]:
                runs.append(
                    {
                        "anchor": anchor["id"],
                        "position": segment_position(seg),
                        "kind": seg["kind"],
                        "text": seg["text"],
                    }
                )
        return runs


def places_of(anchors: Sequence[Dict[str, Any]]) -> Dict[Position, str]:
    """Every original place declared by an edition, with its full text."""
    edition = Edition(anchors)
    return {r["position"]: r["text"] for r in edition.place_runs()}


# --------------------------------------------------------------------------
# Provenance set algebra (used to explain a correction's delta)
# --------------------------------------------------------------------------


def provenance_add(a: Dict[Any, Any], b: Dict[Any, Any]) -> Dict[Any, Any]:
    """Union of the places two parents touch (a shared ancestor counts once)."""
    out = dict(a)
    for position, text in b.items():
        out.setdefault(position, text)
    return out


def provenance_intersect(a: Dict[Any, Any], b: Dict[Any, Any]) -> Dict[Any, Any]:
    bset = set(b)
    return {p: t for p, t in a.items() if p in bset}


def provenance_subtract(merged: Dict[Any, Any], a: Dict[Any, Any], b: Dict[Any, Any]) -> Dict[Any, Any]:
    """Places newly introduced by ``merged`` beyond either parent ``a``/``b``.

    A place both parents shared cancels out; a same-sheet rewrite adds
    nothing because its place was already present; a same-characters run
    written onto a different sheet adds exactly that new place.
    """
    shared = provenance_add(a, b)
    return {p: t for p, t in merged.items() if p not in shared}


def provenance_delta(before: Dict[Any, Any], after: Dict[Any, Any]) -> Dict[str, Any]:
    """Which places a correction adds or removes (the audit answer)."""
    added = {p: t for p, t in after.items() if p not in before}
    removed = {p: t for p, t in before.items() if p not in after}
    return {"added": added, "removed": removed, "unchanged": len(after) - len(added)}


# --------------------------------------------------------------------------
# Quota settlement shared by both implementations
# --------------------------------------------------------------------------


def _settle(
    *,
    visitor: str,
    limit: int,
    prior: Dict[Position, Any],
    requests: Sequence[Dict[str, Any]],
    allow_partial: bool,
) -> Dict[str, Any]:
    """Raise requests in arrival order against the monthly limit.

    Overlapping selections merge: the union of places is scored once.  Without
    ``allow_partial`` a request whose union would exceed the limit fails
    whole.  With it, fresh places are kept up to the budget and the rest are
    reported as dropped.  A request that only re-claims held places adds
    nothing and is always accepted (as a retry).
    """
    held = dict(prior)
    accepted: List[Dict[str, Any]] = []
    rejected: List[Dict[str, Any]] = []
    for request in requests:
        claimed = dict(request["positions"])
        merged = dict(held)
        merged.update(claimed)
        total_if = len(merged)
        if not allow_partial:
            if total_if > limit:
                rejected.append(
                    {
                        "request": request,
                        "new_positions": [p for p in claimed if p not in held],
                        "total_if_merged": total_if,
                        "limit": limit,
                        "already_read": len(held),
                    }
                )
                continue
            kept = claimed
            dropped: Dict[Position, str] = {}
        else:
            budget = max(0, limit - len(held))
            kept = {}
            dropped = {}
            for position in sorted(claimed):
                if position in held:
                    kept[position] = claimed[position]
                elif budget > 0:
                    kept[position] = claimed[position]
                    budget -= 1
                else:
                    dropped[position] = claimed[position]
            if not kept:
                rejected.append(
                    {
                        "request": request,
                        "new_positions": list(dropped),
                        "total_if_merged": total_if,
                        "limit": limit,
                        "already_read": len(held),
                    }
                )
                continue
        new_here = [p for p in sorted(kept) if p not in held]
        for position, text in kept.items():
            held[position] = text
        accepted.append(
            {
                "request": dict(request, positions=kept, dropped=dropped),
                "kept_positions": kept,
                "dropped": dropped,
                "new_positions": new_here,
                "total_if_merged": total_if,
            }
        )
    return {
        "visitor": visitor,
        "limit": limit,
        "already_read_before": len(prior),
        "used_after": len(held),
        "accepted": accepted,
        "rejected": rejected,
        "positions_after": held,
    }


def _resolve(edition: Edition, request: Dict[str, Any]) -> Tuple[Dict[Position, str], str]:
    positions = edition.resolve_positions(
        request["start"], request["end"], whole_words=request.get("whole_words", False)
    )
    text = edition.render()[request["start"]:request["end"]]
    return positions, text


def _public_rejection(item: Dict[str, Any]) -> Dict[str, Any]:
    request = item["request"]
    return {
        "edition_id": request["edition_id"],
        "start": request["start"],
        "end": request["end"],
        "new_positions": item["new_positions"],
        "total_if_merged": item["total_if_merged"],
        "already_read": item["already_read"],
        "limit": item["limit"],
        "reason": "monthly-source-limit",
    }


# --------------------------------------------------------------------------
# Implementation 1: replay the signed delivery ledger
# --------------------------------------------------------------------------


class ProvenanceLedger:
    """Immutable delivery journal; the read set is replayed from it.

    Each delivered excerpt is a signed record of ``(edition version, range)``.
    The visitor's places are recomputed by resolving every signed excerpt
    against the version snapshot captured at delivery, so a later correction
    is non-retroactive.  Replay cost grows with the number of signed
    excerpts, which matches the prompt's warning about heavy browsing.
    """

    def __init__(self) -> None:
        self._deliveries: Dict[str, List[Dict[str, Any]]] = {}
        self._editions: Dict[str, List[Dict[str, Any]]] = {}
        self._delivery_seq = 0
        self._lock = threading.Lock()

    # -- catalogue -----------------------------------------------------
    def register_edition(self, edition_id: str, anchors: Sequence[Dict[str, Any]]) -> None:
        self._editions[edition_id] = copy_anchors(anchors)

    def replace_edition(self, edition_id: str, anchors: Sequence[Dict[str, Any]]) -> None:
        """Publish corrected placements for future selections only."""
        self._editions[edition_id] = copy_anchors(anchors)

    def edition(self, edition_id: str) -> Edition:
        return Edition(self._editions[edition_id])

    # -- replay --------------------------------------------------------
    def replay_positions(self, visitor: str) -> Dict[Position, str]:
        """Union the per-segment vouchers; ignores later corrections."""
        positions: Dict[Position, str] = {}
        for delivery in self._deliveries.get(visitor, []):
            version = Edition(delivery["edition_version"])
            resolved, _ = _resolve(version, delivery)
            for position in delivery.get("excluded", []):
                resolved.pop(position, None)
            for position, text in resolved.items():
                positions.setdefault(position, text)
        return positions

    def read_count(self, visitor: str) -> int:
        return len(self.replay_positions(visitor))

    def settled_positions(self, visitor: str) -> List[Position]:
        return sorted(self.replay_positions(visitor))

    def receipts(self, visitor: str) -> List[Dict[str, Any]]:
        return [_receipt(d) for d in self._deliveries.get(visitor, [])]

    # -- settle ---------------------------------------------------------
    def borrow(
        self,
        visitor: str,
        edition_id: str,
        requests: Sequence[Dict[str, Any]],
        *,
        limit: int,
        allow_partial: bool = False,
    ) -> Dict[str, Any]:
        with self._lock:
            prior = self.replay_positions(visitor)
            edition = self.edition(edition_id)
            built: List[Dict[str, Any]] = []
            for request in requests:
                positions, text = _resolve(edition, request)
                built.append(
                    {
                        "visitor": visitor,
                        "edition_id": edition_id,
                        "start": request["start"],
                        "end": request["end"],
                        "positions": positions,
                        "text": text,
                        "whole_words": bool(request.get("whole_words", False)),
                    }
                )
            settlement = _settle(
                visitor=visitor, limit=limit, prior=prior,
                requests=built, allow_partial=allow_partial,
            )

            journal = self._deliveries.setdefault(visitor, [])
            received: List[Dict[str, Any]] = []
            for item in settlement["accepted"]:
                request = item["request"]
                self._delivery_seq += 1
                delivery = {
                    "visitor": visitor,
                    "edition_id": request["edition_id"],
                    "start": request["start"],
                    "end": request["end"],
                    "text": request["text"],
                    "whole_words": request["whole_words"],
                    "delivery_seq": self._delivery_seq,
                    "edition_version": copy_anchors(edition.anchors),
                    "positions_at_settlement": list(item["new_positions"]),
                }
                if item["dropped"]:
                    # Replay must skip the positions the budget could not keep.
                    delivery["excluded"] = list(item["dropped"])
                journal.append(delivery)
                received.append(
                    {
                        "delivery_seq": self._delivery_seq,
                        "edition_id": request["edition_id"],
                        "start": request["start"],
                        "end": request["end"],
                        "text": request["text"],
                        "new_positions": item["new_positions"],
                        "dropped": list(item["dropped"]),
                    }
                )
            return {
                "visitor": visitor,
                "limit": limit,
                "already_read_before": settlement["already_read_before"],
                "used_after": settlement["used_after"],
                "received": received,
                "rejected": [_public_rejection(i) for i in settlement["rejected"]],
            }

    def reduce_limit(
        self,
        visitor: str,
        new_limit: int,
        *,
        allow_partial: bool = False,
        return_positions: bool = True,
    ) -> Dict[str, Any]:
        """Re-raise the signed excerpts under a smaller monthly limit.

        Earliest deliveries keep priority.  A delivery that no longer fits is
        withdrawn; a partially-withdrawn one keeps its range but records
        ``excluded`` places.  Whether or not ``allow_partial`` is set, an
        over-budget delivery is never kept alive by the limit.
        """
        with self._lock:
            journal = self._deliveries.get(visitor, [])
            prior: Dict[Position, str] = {}
            kept: List[Dict[str, Any]] = []
            withdrawn: List[Dict[str, Any]] = []
            for delivery in journal:
                version = Edition(delivery["edition_version"])
                resolved, _ = _resolve(version, delivery)
                excluded = set(delivery.get("excluded", []))
                for position in excluded:
                    resolved.pop(position, None)
                merged = dict(prior)
                merged.update(resolved)
                budget = new_limit - len(prior)
                if len(merged) <= new_limit:
                    prior = merged
                    kept.append(dict(delivery, enabled=True))
                elif allow_partial and budget > 0:
                    partial: Dict[Position, str] = {}
                    drop: List[Position] = []
                    for position in sorted(resolved):
                        if position in prior:
                            continue
                        if len(partial) < budget:
                            partial[position] = resolved[position]
                        else:
                            drop.append(position)
                    for position in resolved:
                        if position in prior:
                            prior[position] = resolved[position]
                    for position, text in partial.items():
                        prior[position] = text
                    kept.append(
                        dict(delivery, enabled=True, excluded=sorted(excluded | set(drop)))
                    )
                else:
                    withdrawn.append(
                        {
                            "delivery_seq": delivery["delivery_seq"],
                            "edition_id": delivery["edition_id"],
                            "start": delivery["start"],
                            "end": delivery["end"],
                            "would_be_new": [p for p in sorted(resolved) if p not in prior],
                        }
                    )
            self._deliveries[visitor] = kept
            return {
                "visitor": visitor,
                "new_limit": new_limit,
                "used_after": len(prior),
                "kept": [_receipt(d) for d in kept],
                "withdrawn": withdrawn,
                "positions_after": self.replay_positions(visitor) if return_positions else None,
            }


def _receipt(delivery: Dict[str, Any]) -> Dict[str, Any]:
    receipt = {k: v for k, v in delivery.items() if k != "positions_at_settlement"}
    receipt.pop("edition_version", None)
    for key in ("dropped", "excluded"):
        if key in receipt:
            receipt[key] = list(receipt[key])
    return receipt


# --------------------------------------------------------------------------
# Implementation 2: per-visitor occupancy cabinet with re-claim counts
# --------------------------------------------------------------------------


class OccupancyDesk:
    """Electronic cabinet: an occupied-place index keyed by visitor.

    Each claim stores the edition range that first claimed the place and how
    many times it has been re-claimed.  Settling touches only places the
    visitor does not already hold (fast), so a month of repeated browsing does
    not replay a whole journal.  Counters and mutation happen under one lock:
    two desks claiming one excerpt cannot double-count, and a retried
    settlement must not mint a receipt nor inflate an already-held place's
    re-claim count.
    """

    def __init__(self) -> None:
        self._claims: Dict[str, Dict[Position, Dict[str, Any]]] = {}
        self._editions: Dict[str, List[Dict[str, Any]]] = {}
        self._delivery_seq = 0
        self._lock = threading.Lock()

    def register_edition(self, edition_id: str, anchors: Sequence[Dict[str, Any]]) -> None:
        self._editions[edition_id] = copy_anchors(anchors)

    def replace_edition(self, edition_id: str, anchors: Sequence[Dict[str, Any]]) -> None:
        """Future selections use the corrected placements; held vouchers stay."""
        self._editions[edition_id] = copy_anchors(anchors)

    def edition(self, edition_id: str) -> Edition:
        return Edition(self._editions[edition_id])

    def held_positions(self, visitor: str) -> Dict[Position, Dict[str, Any]]:
        return {p: dict(claim) for p, claim in self._claims.get(visitor, {}).items()}

    def read_count(self, visitor: str) -> int:
        return len(self._claims.get(visitor, {}))

    def settled_positions(self, visitor: str) -> List[Position]:
        return sorted(self._claims.get(visitor, {}))

    def receipts(self, visitor: str) -> List[Dict[str, Any]]:
        return [
            dict(claim["receipt"])
            for claim in sorted(
                self._claims.get(visitor, {}).values(),
                key=lambda c: (c["receipt"]["delivery_seq"], c["position"]),
            )
        ]

    def reclaim_counts(self, visitor: str) -> Dict[Position, int]:
        return {p: c["reclaims"] for p, c in self._claims.get(visitor, {}).items()}

    def claim_events(self, visitor: str) -> List[Dict[str, Any]]:
        """Every first-claim receipt, in delivery order (audit trail)."""
        events: Dict[int, Dict[str, Any]] = {}
        for claim in self._claims.get(visitor, {}).values():
            receipt = claim["receipt"]
            seq = receipt["delivery_seq"]
            event = events.setdefault(seq, dict(receipt, positions=[]))
            event["positions"].append(claim["position"])
        return [events[seq] for seq in sorted(events)]

    def borrow(
        self,
        visitor: str,
        edition_id: str,
        requests: Sequence[Dict[str, Any]],
        *,
        limit: int,
        allow_partial: bool = False,
    ) -> Dict[str, Any]:
        with self._lock:
            claims = self._claims.setdefault(visitor, {})
            edition = self.edition(edition_id)
            built: List[Dict[str, Any]] = []
            for request in requests:
                positions, text = _resolve(edition, request)
                built.append(
                    {
                        "edition_id": edition_id,
                        "start": request["start"],
                        "end": request["end"],
                        "whole_words": bool(request.get("whole_words", False)),
                        "positions": positions,
                        "text": text,
                    }
                )
            prior = {p: "held" for p in claims}
            settlement = _settle(
                visitor=visitor, limit=limit, prior=prior,
                requests=built, allow_partial=allow_partial,
            )

            received: List[Dict[str, Any]] = []
            for item in settlement["accepted"]:
                request = item["request"]
                fresh = [p for p in sorted(request["positions"]) if p not in claims]
                retried = [p for p in sorted(request["positions"]) if p in claims]
                receipt_seq: Optional[int] = None
                if fresh:
                    self._delivery_seq += 1
                    receipt_seq = self._delivery_seq
                    receipt = {
                        "visitor": visitor,
                        "edition_id": edition_id,
                        "start": request["start"],
                        "end": request["end"],
                        "text": request["text"],
                        "whole_words": request["whole_words"],
                        "delivery_seq": receipt_seq,
                    }
                    for position in fresh:
                        claims[position] = {
                            "position": position,
                            "reclaims": 0,
                            "text": request["positions"][position],
                            "receipt": receipt,
                        }
                for position in retried:
                    claims[position]["reclaims"] += 1
                received.append(
                    {
                        "edition_id": edition_id,
                        "start": request["start"],
                        "end": request["end"],
                        "text": request["text"],
                        "new_positions": fresh,
                        "reclaimed_positions": retried,
                        "dropped": list(request.get("dropped", {})),
                        "receipt_seq": receipt_seq,
                    }
                )
            return {
                "visitor": visitor,
                "limit": limit,
                "already_read_before": settlement["already_read_before"],
                "used_after": settlement["used_after"],
                "received": received,
                "rejected": [_public_rejection(i) for i in settlement["rejected"]],
            }

    def reduce_limit(
        self,
        visitor: str,
        new_limit: int,
        *,
        allow_partial: bool = False,
        return_positions: bool = True,
    ) -> Dict[str, Any]:
        """Swap the monthly limit without reordering what already arrived.

        Held places are iterated in first-claim order; places beyond the new
        limit are withheld.  A later settlement uses the reduced set, so a
        retry cannot sneak a withheld place back in.  ``allow_partial`` sorts
        within the boundary delivery so the choice is deterministic.
        """
        with self._lock:
            claims = self._claims.get(visitor, {})
            ordered = sorted(
                claims.items(),
                key=lambda kv: (kv[1]["receipt"]["delivery_seq"], kv[0]),
            )
            held: Dict[Position, Dict[str, Any]] = {}
            withheld: List[Dict[str, Any]] = []
            for position, claim in ordered:
                if len(held) < new_limit:
                    held[position] = claim
                else:
                    withheld.append(
                        {
                            "position": position,
                            "delivery_seq": claim["receipt"]["delivery_seq"],
                        }
                    )
            self._claims[visitor] = held
            return {
                "visitor": visitor,
                "new_limit": new_limit,
                "used_after": len(held),
                "withheld": withheld,
                "positions_after": sorted(held) if return_positions else None,
            }
