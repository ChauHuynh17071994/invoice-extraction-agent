"""HTTP API: ``POST /extract`` takes a PDF upload and returns the extraction record.

    uvicorn invoice_agent.api:app --reload
    curl -F file=@invoice.pdf http://127.0.0.1:8000/extract

Configuration via env vars: ``INVOICE_AGENT_EXTRACTOR`` (``regex`` default, or
``claude``), ``INVOICE_AGENT_MODEL``, ``INVOICE_AGENT_REVIEW_QUEUE`` (path of
the JSONL review queue), ``INVOICE_AGENT_SUPPLIERS`` (supplier register CSV) and
``INVOICE_AGENT_PURCHASE_ORDERS`` (open purchase order lines CSV) with
``INVOICE_AGENT_PO_LEDGER`` (units billed so far, from ``export-csv --po-ledger``)
and ``INVOICE_AGENT_GOODS_RECEIPTS`` (received quantities, for a three-way match).
Needs the ``api`` extra.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, UploadFile

from . import __version__
from .cli import make_extractor
from .extractors import Extractor
from .goods_receipts import GoodsReceiptRegister
from .pdf_text import NoTextLayerError, pdf_to_text
from .purchase_orders import BilledLedger, PurchaseOrderRegister
from .review import ReviewQueue
from .service import build_record
from .suppliers import SupplierRegister

MAX_UPLOAD_BYTES = 10 * 1024 * 1024


def create_app(
    extractor_factory: Callable[[], Extractor] | None = None,
    review_queue: str | Path | None = None,
    suppliers: str | Path | None = None,
    purchase_orders: str | Path | None = None,
) -> FastAPI:
    name = os.environ.get("INVOICE_AGENT_EXTRACTOR", "regex")
    factory = extractor_factory or (lambda: make_extractor(name))
    queue_path = review_queue or os.environ.get("INVOICE_AGENT_REVIEW_QUEUE")
    queue = ReviewQueue(Path(queue_path)) if queue_path else None
    # Loaded once at start-up, so a broken register stops the service instead of
    # silently letting every bank account through.
    register_path = suppliers or os.environ.get("INVOICE_AGENT_SUPPLIERS") or None
    register = SupplierRegister.load(register_path) if register_path else None
    orders_path = purchase_orders or os.environ.get("INVOICE_AGENT_PURCHASE_ORDERS") or None
    orders = PurchaseOrderRegister.load(orders_path) if orders_path else None
    billed_path = os.environ.get("INVOICE_AGENT_PO_LEDGER") or None
    billed_path = billed_path if orders is not None else None
    receipts_path = os.environ.get("INVOICE_AGENT_GOODS_RECEIPTS") or None
    receipts_path = receipts_path if orders is not None else None
    if receipts_path:
        GoodsReceiptRegister.load(receipts_path)  # fail at start-up, not on the first upload
    app = FastAPI(title="invoice-extraction-agent", version=__version__)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    @app.post("/extract")
    async def extract(file: UploadFile) -> dict[str, Any]:
        data = await file.read(MAX_UPLOAD_BYTES + 1)
        if len(data) > MAX_UPLOAD_BYTES:
            raise HTTPException(413, "file larger than 10 MB")
        if not data.startswith(b"%PDF"):
            raise HTTPException(415, "upload a PDF file")
        try:
            text = pdf_to_text(data).text
        except NoTextLayerError as exc:
            raise HTTPException(422, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        record = build_record(
            file.filename or "upload.pdf",
            text,
            factory(),
            queue=queue,
            register=register,
            orders=orders,
            # Re-read per request: export-csv appends to it while the service runs.
            billed=BilledLedger(billed_path) if billed_path else None,
            # Also re-read: the warehouse books deliveries in during the day.
            receipts=GoodsReceiptRegister.load(receipts_path) if receipts_path else None,
        )
        if "error" in record:
            raise HTTPException(422, record["error"])
        return record

    return app


app = create_app()
