"""Work through the review queue: approve (with corrections) or reject an invoice.

The queue stays append-only. Decisions go to a second file next to it
(``review.jsonl`` -> ``review.decisions.jsonl``), which doubles as the audit
trail: when something was decided and which field changed from what to what
(there are no user accounts, so not by whom). An approved invoice is written as a normal extraction
record, so ``export-csv`` picks it up like any other.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from .review import ReviewQueue
from .schema import Invoice
from .validation import errors, validate_invoice


class ReviewError(ValueError):
    """The decision cannot be applied; nothing was written."""


def _step(node: Any, part: str, path: str) -> Any:
    try:
        return node[int(part)] if isinstance(node, list) else node[part]
    except (KeyError, IndexError, ValueError, TypeError):
        raise ReviewError(f"unknown field {path!r}") from None


def apply_corrections(
    invoice: dict[str, Any], corrections: Mapping[str, str]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Set dotted paths (``total``, ``line_items.0.amount``); an empty value clears the field."""
    fixed = json.loads(json.dumps(invoice))
    changes = []
    for path, value in corrections.items():
        *parents, leaf = path.split(".")
        node = fixed
        for part in parents:
            node = _step(node, part, path)
        old = _step(node, leaf, path)
        if isinstance(old, dict | list):
            raise ReviewError(f"{path!r} is not a single value")
        node[int(leaf) if isinstance(node, list) else leaf] = value or None
        changes.append({"field": path, "from": old, "to": value or None})
    return fixed, changes


def entry_id(entry: dict[str, Any]) -> str:
    """Short content hash. Uploads are often all called ``invoice.pdf``, so the name alone
    would hide one waiting invoice behind another."""
    content = json.dumps([entry["source"], entry["invoice"]], sort_keys=True)
    return hashlib.sha256(content.encode()).hexdigest()[:8]


def _record_path(out: Path, entry: dict[str, Any]) -> Path:
    """Replace the record this entry came from, but never another invoice's record."""
    # The source can be an upload's file name, so never let it choose the folder.
    stem = Path(entry["source"].replace("\\", "/")).stem or "invoice"
    path = out / f"{stem}.json"
    if path.exists():
        existing = json.loads(path.read_text(encoding="utf-8"))
        if existing.get("invoice") != entry["invoice"]:
            return out / f"{stem}-{entry['id']}.json"
    return path


class ReviewDesk:
    def __init__(self, queue: str | Path) -> None:
        self.queue = ReviewQueue(Path(queue))
        self.decisions = ReviewQueue(self.queue.path.with_suffix(".decisions.jsonl"))

    def pending(self) -> list[dict[str, Any]]:
        """Undecided entries with an ``id``; identical re-runs of a file show up once."""
        decided = {d["id"] for d in self.decisions.entries()}
        unique = {entry_id(entry): entry for entry in self.queue.entries()}
        return [{"id": i, **entry} for i, entry in unique.items() if i not in decided]

    def _entry(self, ref: str) -> dict[str, Any]:
        """Find by id, or by file name when only one waiting entry has it."""
        pending = self.pending()
        found = [e for e in pending if e["id"] == ref] or [e for e in pending if e["source"] == ref]
        if not found:
            raise ReviewError(f"{ref!r} is not waiting for review")
        if len(found) > 1:
            ids = ", ".join(e["id"] for e in found)
            raise ReviewError(f"{len(found)} entries are called {ref!r}, use an id: {ids}")
        return found[0]

    def _log(self, entry: dict[str, Any], decision: str, **extra: Any) -> None:
        row = {
            "decided_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "source": entry["source"],
            "id": entry["id"],
            "decision": decision,
            **extra,
        }
        with self.decisions.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    def approve(
        self,
        ref: str,
        out_dir: str | Path,
        corrections: Mapping[str, str] | None = None,
        today: date | None = None,
    ) -> Path:
        """Write the approved record; refuses an invoice that still fails a check."""
        entry = self._entry(ref)
        data, changes = apply_corrections(entry["invoice"], corrections or {})
        try:
            invoice = Invoice.model_validate(data)
        except ValidationError as exc:
            first = exc.errors()[0]
            where = ".".join(str(p) for p in first["loc"])
            raise ReviewError(f"{where}: {first['msg']}") from exc
        issues = validate_invoice(invoice, today=today)
        if failed := errors(issues):
            raise ReviewError("still failing: " + "; ".join(str(i) for i in failed))
        record = {
            "source": entry["source"],
            "extractor": entry["extractor"],
            "ok": True,
            "issues": [str(i) for i in issues],
            "needs_review": False,
            "corrections": changes,
            "invoice": invoice.to_json_dict(),
        }
        path = _record_path(Path(out_dir), entry)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        self._log(entry, "approved", corrections=changes)
        return path

    def reject(self, ref: str, reason: str) -> None:
        self._log(self._entry(ref), "rejected", reason=reason)
