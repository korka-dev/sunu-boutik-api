from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload

from app.core.deps import get_current_user
from app.db.session import get_db
from app.models.models import Category, InvoiceLine, Product, TransformationLog, User
from app.schemas.schemas import ProductCreate, ProductListOut, ProductOut, ProductStatsOut, ProductUpdate

router = APIRouter(prefix="/products", tags=["products"])


def _to_product_out(product: Product) -> ProductOut:
    return ProductOut(
        id=product.id,
        name=product.name,
        category_id=product.category_id,
        category_name=product.category.name,
        reference=product.reference,
        unit_price=product.unit_price,
        quantity=product.quantity,
        unit=product.unit,
        pack_size=product.pack_size,
        is_transformable=product.is_transformable,
        unit_secondaire=product.unit_secondaire,
        conversion_ratio=product.conversion_ratio,
        unit_price_secondaire=product.unit_price_secondaire,
        quantity_secondaire=product.quantity_secondaire,
        created_at=product.created_at,
    )


def _validate_transformation_fields(
    is_transformable: bool,
    unit: str | None,
    unit_secondaire: str | None,
    conversion_ratio: float | None,
    unit_price_secondaire: float | None,
) -> tuple[str, str | None, float | None, float | None]:
    """Vérifie la cohérence des champs de transformation et normalise les libellés.

    Retourne (unit, unit_secondaire, conversion_ratio, unit_price_secondaire)
    prêts à être persistés. Lève une HTTPException 400 si l'état demandé est
    incohérent (miroir de la CheckConstraint ck_products_transformable_fields
    côté base, qui reste le dernier filet de sécurité).
    """
    if not is_transformable:
        return (unit or "unite"), None, None, None

    principale = (unit or "").strip()
    secondaire = (unit_secondaire or "").strip()
    if not principale:
        raise HTTPException(status_code=400, detail="La forme principale est requise pour un article transformable")
    if not secondaire:
        raise HTTPException(status_code=400, detail="La forme secondaire est requise pour un article transformable")
    if principale.lower() == secondaire.lower():
        raise HTTPException(status_code=400, detail="La forme principale et la forme secondaire doivent être différentes")
    if conversion_ratio is None or conversion_ratio <= 0:
        raise HTTPException(status_code=400, detail="Le taux de conversion doit être un nombre positif")
    if unit_price_secondaire is None or unit_price_secondaire < 0:
        raise HTTPException(status_code=400, detail="Le prix unitaire de la forme secondaire est requis")
    return principale, secondaire, conversion_ratio, unit_price_secondaire


def _check_owned_category(category_id: int, db: Session, current_user: User) -> None:
    category = db.query(Category).filter(Category.id == category_id, Category.shop_id == current_user.shop_id).first()
    if not category:
        raise HTTPException(status_code=404, detail="Catégorie introuvable")


def _ensure_unique_name(name: str, db: Session, current_user: User, exclude_id: int | None = None) -> None:
    query = db.query(Product).filter(Product.shop_id == current_user.shop_id, Product.name == name)
    if exclude_id is not None:
        query = query.filter(Product.id != exclude_id)
    if query.first():
        raise HTTPException(
            status_code=409,
            detail="Un article portant ce nom existe déjà dans cette boutique.",
        )


@router.get("", response_model=ProductListOut)
def list_products(
    page: int = 1,
    page_size: int = 10,
    search: str | None = None,
    transformable_only: bool = False,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    page = max(page, 1)
    page_size = min(max(page_size, 1), 100)

    query = (
        db.query(Product)
        .join(Category, Product.category_id == Category.id)
        .options(joinedload(Product.category))
        .filter(Product.shop_id == current_user.shop_id)
    )
    if search:
        query = query.filter(
            (Product.name.ilike(f"%{search}%")) | (Category.name.ilike(f"%{search}%"))
        )
    if transformable_only:
        query = query.filter(Product.is_transformable.is_(True))
    total = query.count()
    items = (
        query.order_by(Product.name)
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    total_pages = max((total + page_size - 1) // page_size, 1)

    return ProductListOut(
        items=[_to_product_out(p) for p in items],
        total=total,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
    )


@router.get("/stats", response_model=ProductStatsOut)
def product_stats(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    base_query = db.query(Product).filter(Product.shop_id == current_user.shop_id)

    total_products = base_query.count()
    out_of_stock_count = base_query.filter(Product.quantity <= 0).count()

    aggregates = (
        db.query(
            func.coalesce(func.sum(Product.quantity), 0),
            func.coalesce(func.sum(Product.unit_price * Product.quantity), 0),
            func.coalesce(func.avg(Product.unit_price), 0),
        )
        .filter(Product.shop_id == current_user.shop_id)
        .one()
    )
    total_stock_quantity, total_stock_value, average_price = aggregates

    return ProductStatsOut(
        total_products=total_products,
        total_stock_quantity=float(total_stock_quantity or 0),
        total_stock_value=float(total_stock_value or 0),
        out_of_stock_count=out_of_stock_count,
        average_price=float(average_price or 0),
    )


@router.post("", response_model=ProductOut, status_code=201)
def create_product(payload: ProductCreate, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    name = payload.name
    if not name:
        raise HTTPException(status_code=400, detail="Le nom de l'article est requis")
    _check_owned_category(payload.category_id, db, current_user)
    _ensure_unique_name(name, db, current_user)
    data = payload.model_dump()
    unit, unit_secondaire, conversion_ratio, unit_price_secondaire = _validate_transformation_fields(
        data["is_transformable"], data["unit"], data["unit_secondaire"], data["conversion_ratio"], data["unit_price_secondaire"]
    )
    data.update(
        unit=unit,
        unit_secondaire=unit_secondaire,
        conversion_ratio=conversion_ratio,
        unit_price_secondaire=unit_price_secondaire,
    )
    product = Product(shop_id=current_user.shop_id, **data)
    db.add(product)
    db.commit()
    db.refresh(product)
    return _to_product_out(product)


def _get_owned_product(product_id: int, db: Session, current_user: User) -> Product:
    product = (
        db.query(Product)
        .options(joinedload(Product.category))
        .filter(Product.id == product_id, Product.shop_id == current_user.shop_id)
        .first()
    )
    if not product:
        raise HTTPException(status_code=404, detail="Article introuvable")
    return product


@router.get("/{product_id}", response_model=ProductOut)
def get_product(product_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    return _to_product_out(_get_owned_product(product_id, db, current_user))


@router.patch("/{product_id}", response_model=ProductOut)
def update_product(product_id: int, payload: ProductUpdate, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    product = _get_owned_product(product_id, db, current_user)
    data = payload.model_dump(exclude_unset=True)
    if "name" in data:
        if not data["name"]:
            raise HTTPException(status_code=400, detail="Le nom de l'article est requis")
        _ensure_unique_name(data["name"], db, current_user, exclude_id=product.id)
    if "category_id" in data:
        _check_owned_category(data["category_id"], db, current_user)

    transformation_fields = {"is_transformable", "unit", "unit_secondaire", "conversion_ratio", "unit_price_secondaire"}
    if transformation_fields & data.keys():
        is_transformable = data.get("is_transformable", product.is_transformable)
        effective_quantity_secondaire = data.get("quantity_secondaire", product.quantity_secondaire)
        if not is_transformable and effective_quantity_secondaire > 0:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Impossible de désactiver la transformation : il reste {effective_quantity_secondaire:g} "
                    f"unité(s) en forme secondaire ({product.unit_secondaire}). Transformez-les d'abord."
                ),
            )
        unit, unit_secondaire, conversion_ratio, unit_price_secondaire = _validate_transformation_fields(
            is_transformable,
            data.get("unit", product.unit),
            data.get("unit_secondaire", product.unit_secondaire),
            data.get("conversion_ratio", product.conversion_ratio),
            data.get("unit_price_secondaire", product.unit_price_secondaire),
        )
        data.update(
            is_transformable=is_transformable,
            unit=unit,
            unit_secondaire=unit_secondaire,
            conversion_ratio=conversion_ratio,
            unit_price_secondaire=unit_price_secondaire,
        )

    for field, value in data.items():
        setattr(product, field, value)
    db.commit()
    db.refresh(product)
    return _to_product_out(product)


@router.delete("/{product_id}", status_code=204)
def delete_product(product_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    product = _get_owned_product(product_id, db, current_user)
    has_invoice_lines = db.query(InvoiceLine).filter(InvoiceLine.product_id == product_id).first()
    if has_invoice_lines:
        raise HTTPException(status_code=400, detail="Impossible de supprimer : cet article est déjà utilisé dans une ou plusieurs factures")
    has_transformation_logs = db.query(TransformationLog).filter(TransformationLog.product_id == product_id).first()
    if has_transformation_logs:
        raise HTTPException(status_code=400, detail="Impossible de supprimer : cet article a un historique de transformations")
    db.delete(product)
    db.commit()
