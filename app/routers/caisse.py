from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload

from app.core.deps import get_current_user
from app.db.session import get_db
from app.models.models import Invoice, Payment, User
from app.schemas.schemas import CaisseEntryOut, CaisseJournalOut, CaisseSummaryOut

router = APIRouter(prefix="/caisse", tags=["caisse"])


def _parse_day(date: str | None) -> datetime:
    if not date:
        return datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    try:
        return datetime.strptime(date, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(status_code=400, detail="Date invalide, format attendu AAAA-MM-JJ")


@router.get("/summary", response_model=CaisseSummaryOut)
def get_daily_summary(
    date: str | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    day_start = _parse_day(date)
    day_end = day_start + timedelta(days=1)

    invoices_count, total_invoiced = (
        db.query(
            func.count(Invoice.id),
            func.coalesce(func.sum(Invoice.total), 0),
        )
        .filter(
            Invoice.shop_id == current_user.shop_id,
            Invoice.created_at >= day_start,
            Invoice.created_at < day_end,
        )
        .one()
    )

    # Le total encaissé compte les paiements réellement reçus ce jour-là
    # (Payment.created_at), pas Invoice.amount_paid des factures émises ce
    # jour-là : sinon un paiement tardif sur une vieille facture modifierait
    # rétroactivement le résumé d'une journée déjà clôturée, et ce total
    # divergerait de celui du journal ci-dessous qui filtre déjà ainsi. Les
    # paiements annulés (voided_at renseigné) ne sont jamais des encaissements.
    total_collected = (
        db.query(func.coalesce(func.sum(Payment.amount), 0))
        .filter(
            Payment.shop_id == current_user.shop_id,
            Payment.created_at >= day_start,
            Payment.created_at < day_end,
            Payment.voided_at.is_(None),
        )
        .scalar()
    )

    total_invoiced = float(total_invoiced)
    total_collected = float(total_collected)

    return CaisseSummaryOut(
        date=day_start.strftime("%Y-%m-%d"),
        invoices_count=invoices_count,
        total_invoiced=total_invoiced,
        total_collected=total_collected,
        remaining=max(total_invoiced - total_collected, 0.0),
    )


@router.get("/journal", response_model=CaisseJournalOut)
def get_daily_journal(
    date: str | None = None,
    page: int = 1,
    page_size: int = 20,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    day_start = _parse_day(date)
    day_end = day_start + timedelta(days=1)
    page = max(page, 1)
    page_size = min(max(page_size, 1), 100)

    # Un encaissement compte le jour où il a été reçu (Payment.created_at),
    # pas le jour d'émission de la facture : c'est un journal de caisse
    # (mouvements d'argent réels), pas un suivi de facturation.
    query = db.query(Payment).filter(
        Payment.shop_id == current_user.shop_id,
        Payment.created_at >= day_start,
        Payment.created_at < day_end,
        Payment.voided_at.is_(None),
    )

    total = query.count()
    payments = (
        query.options(joinedload(Payment.invoice).joinedload(Invoice.client))
        .order_by(Payment.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    total_pages = max((total + page_size - 1) // page_size, 1)

    items = [
        CaisseEntryOut(
            id=p.id,
            invoice_id=p.invoice_id,
            invoice_number=p.invoice.number,
            client_name=(p.invoice.client.name if p.invoice.client else p.invoice.client_name)
            or "Client comptant",
            amount=p.amount,
            created_at=p.created_at,
        )
        for p in payments
    ]

    return CaisseJournalOut(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
    )
