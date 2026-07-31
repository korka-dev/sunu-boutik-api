from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session, joinedload

from app.core.deps import get_current_user
from app.db.session import get_db
from app.models.models import Product, TransformationDirection, TransformationLog, User
from app.routers.products import _to_product_out
from app.schemas.schemas import (
    TransformationExecuteRequest,
    TransformationLogListOut,
    TransformationLogOut,
    TransformationResultOut,
)

router = APIRouter(prefix="/transformations", tags=["transformations"])


def _to_log_out(log: TransformationLog) -> TransformationLogOut:
    return TransformationLogOut(
        id=log.id,
        product_id=log.product_id,
        product_name=log.product_name,
        direction=log.direction,
        unit_from=log.unit_from,
        unit_to=log.unit_to,
        quantity_from=log.quantity_from,
        quantity_to=log.quantity_to,
        note=log.note,
        created_by_id=log.created_by_id,
        created_by_name=log.created_by.full_name if log.created_by else None,
        created_at=log.created_at,
    )


@router.post("/execute", response_model=TransformationResultOut, status_code=201)
def execute_transformation(
    payload: TransformationExecuteRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    # FOR UPDATE : verrouille l'article le temps de déplacer le stock entre
    # ses deux compteurs, pour empêcher deux transformations concurrentes sur
    # le même article de se marcher dessus (même logique que le décrément de
    # stock dans invoices.py::_apply_lines).
    product = (
        db.query(Product)
        .filter(Product.id == payload.product_id, Product.shop_id == current_user.shop_id)
        .with_for_update()
        .first()
    )
    if not product:
        raise HTTPException(status_code=404, detail="Article introuvable")
    if not product.is_transformable:
        raise HTTPException(status_code=400, detail="Cet article n'est pas transformable")

    if payload.direction == TransformationDirection.TO_SECONDAIRE:
        if product.quantity < payload.quantity:
            raise HTTPException(status_code=400, detail=f"Stock insuffisant en {product.unit} pour cette transformation")
        quantity_to = payload.quantity * product.conversion_ratio
        product.quantity -= payload.quantity
        product.quantity_secondaire += quantity_to
        unit_from, unit_to = product.unit, product.unit_secondaire
    else:
        if product.quantity_secondaire < payload.quantity:
            raise HTTPException(status_code=400, detail=f"Stock insuffisant en {product.unit_secondaire} pour cette transformation")
        quantity_to = payload.quantity / product.conversion_ratio
        product.quantity_secondaire -= payload.quantity
        product.quantity += quantity_to
        unit_from, unit_to = product.unit_secondaire, product.unit

    log = TransformationLog(
        shop_id=current_user.shop_id,
        product_id=product.id,
        product_name=product.name,
        direction=payload.direction,
        unit_from=unit_from,
        unit_to=unit_to,
        quantity_from=payload.quantity,
        quantity_to=quantity_to,
        note=payload.note,
        created_by_id=current_user.id,
    )
    db.add(log)
    db.commit()
    db.refresh(product)
    db.refresh(log)

    return TransformationResultOut(log=_to_log_out(log), product=_to_product_out(product))


@router.get("/history", response_model=TransformationLogListOut)
def list_history(
    page: int = 1,
    page_size: int = 20,
    product_id: int | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    page = max(page, 1)
    page_size = min(max(page_size, 1), 100)

    query = (
        db.query(TransformationLog)
        .options(joinedload(TransformationLog.created_by))
        .filter(TransformationLog.shop_id == current_user.shop_id)
    )
    if product_id is not None:
        query = query.filter(TransformationLog.product_id == product_id)

    total = query.count()
    items = (
        query.order_by(TransformationLog.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    total_pages = max((total + page_size - 1) // page_size, 1)

    return TransformationLogListOut(
        items=[_to_log_out(log) for log in items],
        total=total,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
    )
