from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.deps import get_current_user
from app.db.session import get_db
from app.models.models import AMOUNT_EPSILON, Invoice, Payment, User
from app.schemas.schemas import PaymentCreate, PaymentOut, PaymentVoidRequest

router = APIRouter(prefix="/invoices", tags=["payments"])


def _get_owned_invoice(invoice_id: int, db: Session, current_user: User) -> Invoice:
    invoice = (
        db.query(Invoice)
        .filter(Invoice.id == invoice_id, Invoice.shop_id == current_user.shop_id)
        .first()
    )
    if not invoice:
        raise HTTPException(status_code=404, detail="Facture introuvable")
    return invoice


def _get_owned_invoice_locked(invoice_id: int, db: Session, current_user: User) -> Invoice:
    """Comme `_get_owned_invoice`, mais pose un verrou SELECT ... FOR UPDATE.

    Deux paiements simultanés sur la même facture se sérialisent ainsi sur
    cette ligne : le second attend que la transaction du premier se termine
    (commit ou rollback) avant de lire `amount_paid`, ce qui élimine le
    "lost update" (une des deux écritures qui écrase l'autre).
    """
    invoice = (
        db.query(Invoice)
        .filter(Invoice.id == invoice_id, Invoice.shop_id == current_user.shop_id)
        .with_for_update()
        .first()
    )
    if not invoice:
        raise HTTPException(status_code=404, detail="Facture introuvable")
    return invoice


def _recompute_amount_paid(invoice: Invoice, db: Session) -> None:
    """Recalcule `amount_paid` à partir de la somme des paiements non annulés.

    `payments` reste la seule source de vérité : plutôt que d'incrémenter/
    décrémenter `amount_paid` en Python (ce qui peut diverger en cas de race
    condition ou de bug applicatif), on le recalcule intégralement à chaque
    changement, pendant que la ligne invoice est verrouillée (FOR UPDATE).
    """
    total_paid = (
        db.query(func.coalesce(func.sum(Payment.amount), 0.0))
        .filter(Payment.invoice_id == invoice.id, Payment.voided_at.is_(None))
        .scalar()
    )
    invoice.amount_paid = float(total_paid)


def _find_by_idempotency_key(shop_id: int, idempotency_key: str, db: Session) -> Payment | None:
    return (
        db.query(Payment)
        .filter(Payment.shop_id == shop_id, Payment.idempotency_key == idempotency_key)
        .first()
    )


def _get_owned_payment(invoice: Invoice, payment_id: int, db: Session) -> Payment:
    payment = (
        db.query(Payment)
        .filter(Payment.id == payment_id, Payment.invoice_id == invoice.id)
        .first()
    )
    if not payment:
        raise HTTPException(status_code=404, detail="Paiement introuvable")
    return payment


@router.post("/{invoice_id}/payments", response_model=PaymentOut, status_code=201)
def create_payment(
    invoice_id: int,
    payload: PaymentCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    # Verrou FOR UPDATE : bloque les autres transactions qui tenteraient de
    # payer/annuler un paiement sur la même facture tant que celle-ci n'est
    # pas commitée/rollback, pour éviter tout dépassement concurrent du solde.
    invoice = _get_owned_invoice_locked(invoice_id, db, current_user)

    # Idempotence : si cette tentative d'encaissement a déjà abouti (retry
    # réseau, double soumission), on renvoie le paiement existant plutôt que
    # d'en créer un second. Le verrou ci-dessus sérialise déjà les requêtes
    # concurrentes sur cette même facture, donc cette vérification suffit dans
    # l'immense majorité des cas ; l'index unique partiel en base
    # (uq_payments_shop_id_idempotency_key) reste le filet de sécurité si deux
    # requêtes portant la même clé visaient deux factures différentes.
    if payload.idempotency_key:
        existing = _find_by_idempotency_key(current_user.shop_id, payload.idempotency_key, db)
        if existing:
            return existing

    balance_due = invoice.balance_due
    if balance_due <= AMOUNT_EPSILON:
        raise HTTPException(status_code=400, detail="Cette facture est déjà payée")
    if payload.amount > balance_due + AMOUNT_EPSILON:
        raise HTTPException(
            status_code=400,
            detail=f"Le montant dépasse le solde restant ({balance_due:,.0f} FCFA)",
        )

    payment = Payment(
        shop_id=current_user.shop_id,
        invoice_id=invoice.id,
        amount=payload.amount,
        amount_received=payload.amount_received,
        note=payload.note,
        created_by_id=current_user.id,
        idempotency_key=payload.idempotency_key,
    )
    db.add(payment)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        if payload.idempotency_key:
            existing = _find_by_idempotency_key(current_user.shop_id, payload.idempotency_key, db)
            if existing:
                return existing
        raise
    _recompute_amount_paid(invoice, db)

    db.commit()
    db.refresh(payment)
    return payment


@router.get("/{invoice_id}/payments", response_model=list[PaymentOut])
def list_payments(
    invoice_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    invoice = _get_owned_invoice(invoice_id, db, current_user)
    return (
        db.query(Payment)
        .filter(Payment.invoice_id == invoice.id)
        .order_by(Payment.created_at)
        .all()
    )


@router.post("/{invoice_id}/payments/{payment_id}/void", response_model=PaymentOut)
def void_payment(
    invoice_id: int,
    payment_id: int,
    payload: PaymentVoidRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    invoice = _get_owned_invoice_locked(invoice_id, db, current_user)
    payment = _get_owned_payment(invoice, payment_id, db)

    if payment.is_voided:
        raise HTTPException(status_code=400, detail="Ce paiement est déjà annulé")

    payment.voided_at = datetime.utcnow()
    payment.voided_by_id = current_user.id
    payment.void_reason = payload.reason
    db.flush()
    _recompute_amount_paid(invoice, db)

    db.commit()
    db.refresh(payment)
    return payment
