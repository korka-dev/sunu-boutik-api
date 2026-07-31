import io
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.core.deps import get_current_user
from app.db.session import get_db
from app.models.models import AMOUNT_EPSILON, Client, Invoice, InvoiceLine, InvoiceStatus, Product, Shop, User
from app.schemas.schemas import InvoiceCreate, InvoiceLineCreate, InvoiceListOut, InvoiceOut, InvoiceUpdate

router = APIRouter(prefix="/invoices", tags=["invoices"])


def _generate_invoice_number(db: Session, shop_id: int) -> str:
    count = db.query(Invoice).filter(Invoice.shop_id == shop_id).count()
    return f"FA{datetime.utcnow().strftime('%Y%m%d')}-{count + 1:04d}"


def _lock_shop_for_numbering(db: Session, shop_id: int) -> None:
    """Verrouille la ligne shop le temps de générer+insérer le numéro de facture.

    Deux créations de facture simultanées se sérialisent ainsi sur cette ligne :
    la seconde attend que la transaction de la première se termine (commit ou
    rollback) avant de recompter les factures existantes, ce qui élimine la race
    condition du COUNT()+1 (double clic, deux onglets, etc.). La contrainte
    UNIQUE(shop_id, number) en base reste le filet de sécurité ultime, voir
    `create_invoice` ci-dessous.
    """
    db.query(Shop).filter(Shop.id == shop_id).with_for_update().first()


@router.get("", response_model=InvoiceListOut)
def list_invoices(
    page: int = 1,
    page_size: int = 20,
    search: str | None = None,
    date: str | None = None,
    status_filter: str | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    page = max(page, 1)
    page_size = min(max(page_size, 1), 100)

    query = db.query(Invoice).filter(Invoice.shop_id == current_user.shop_id)
    if search:
        # Le nom du client n'est stocké dans invoices.client_name que pour les
        # factures sans client enregistré (saisie libre) : quand la facture est
        # liée à un Client (client_id renseigné), ce champ est laissé vide (voir
        # create_invoice/update_invoice), donc la recherche doit aussi taper
        # dans clients.name via une jointure pour retrouver ces factures-là.
        query = query.outerjoin(Client, Invoice.client_id == Client.id).filter(
            (Invoice.number.ilike(f"%{search}%"))
            | (Invoice.client_name.ilike(f"%{search}%"))
            | (Client.name.ilike(f"%{search}%"))
        )
    if status_filter:
        try:
            status_enum = InvoiceStatus(status_filter)
        except ValueError:
            raise HTTPException(status_code=400, detail="Statut invalide")
        # Reproduit exactement la logique de Invoice.status (propriété Python non
        # stockée en base) pour que le filtre reste toujours cohérent avec elle.
        if status_enum == InvoiceStatus.UNPAID:
            query = query.filter(Invoice.amount_paid <= AMOUNT_EPSILON)
        elif status_enum == InvoiceStatus.PAID:
            query = query.filter(Invoice.amount_paid >= Invoice.total - AMOUNT_EPSILON)
        else:
            query = query.filter(
                Invoice.amount_paid > AMOUNT_EPSILON,
                Invoice.amount_paid < Invoice.total - AMOUNT_EPSILON,
            )
    if date:
        try:
            day_start = datetime.strptime(date, "%Y-%m-%d")
        except ValueError:
            raise HTTPException(status_code=400, detail="Date invalide, format attendu AAAA-MM-JJ")
        day_end = day_start + timedelta(days=1)
        query = query.filter(Invoice.created_at >= day_start, Invoice.created_at < day_end)

    total = query.count()
    items = (
        query.options(joinedload(Invoice.lines))
        .order_by(Invoice.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    total_pages = max((total + page_size - 1) // page_size, 1)

    return InvoiceListOut(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
    )


def _apply_lines(
    invoice: Invoice,
    lines_payload: list[InvoiceLineCreate],
    db: Session,
    current_user: User,
    revert_existing: bool = False,
) -> None:
    if revert_existing:
        for old_line in list(invoice.lines):
            # FOR UPDATE : verrouille la ligne produit le temps de créditer son
            # stock, pour rester cohérent avec le verrou posé lors du
            # décrément ci-dessous et éviter tout lost update concurrent.
            product = db.query(Product).filter(Product.id == old_line.product_id).with_for_update().first()
            if product:
                if old_line.form == "secondaire":
                    product.quantity_secondaire += old_line.quantity
                else:
                    product.quantity += old_line.quantity
            db.delete(old_line)
        db.flush()

    total = 0.0
    for line in lines_payload:
        # FOR UPDATE : bloque toute autre transaction qui tenterait de lire/
        # décrémenter ce même produit tant que celle-ci n'est pas commitée,
        # pour empêcher la survente en cas de factures concurrentes sur le
        # même article (double clic, deux onglets, etc.).
        product = (
            db.query(Product)
            .filter(Product.id == line.product_id, Product.shop_id == current_user.shop_id)
            .with_for_update()
            .first()
        )
        if not product:
            raise HTTPException(status_code=404, detail=f"Article {line.product_id} introuvable")
        if line.quantity <= 0:
            raise HTTPException(status_code=400, detail="La quantité doit être positive")

        product_name = product.name
        if product.is_transformable:
            form = line.form or "principale"
            if form == "secondaire":
                available, default_price, label = product.quantity_secondaire, product.unit_price_secondaire, product.unit_secondaire
            else:
                available, default_price, label = product.quantity, product.unit_price, product.unit
            if available < line.quantity:
                raise HTTPException(status_code=400, detail=f"Stock insuffisant pour {product.name} ({label})")
            if form == "secondaire":
                product.quantity_secondaire -= line.quantity
            else:
                product.quantity -= line.quantity
            # Distingue la forme vendue sur la facture imprimée (ex: "SEAU
            # Chocopain 5kg"), car un même article peut apparaître en
            # principale et en secondaire sur des lignes différentes.
            product_name = f"{label.upper()} {product.name}"
        else:
            form = None
            default_price = product.unit_price
            if product.quantity < line.quantity:
                raise HTTPException(status_code=400, detail=f"Stock insuffisant pour {product.name}")
            product.quantity -= line.quantity

        unit_price = line.unit_price if line.unit_price is not None else default_price
        line_total = unit_price * line.quantity
        total += line_total

        db.add(InvoiceLine(
            invoice_id=invoice.id,
            product_id=product.id,
            product_name=product_name,
            quantity=line.quantity,
            unit_price=unit_price,
            line_total=line_total,
            form=form,
        ))

    invoice.total = total


@router.post("", response_model=InvoiceOut, status_code=201)
def create_invoice(payload: InvoiceCreate, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    if not payload.lines:
        raise HTTPException(status_code=400, detail="La facture doit contenir au moins un article")

    if payload.client_id is not None:
        client = db.query(Client).filter(Client.id == payload.client_id, Client.shop_id == current_user.shop_id).first()
        if not client:
            raise HTTPException(status_code=404, detail="Client introuvable")

    client_name = (payload.client_name or "").strip() or None

    _lock_shop_for_numbering(db, current_user.shop_id)

    invoice = Invoice(
        shop_id=current_user.shop_id,
        client_id=payload.client_id,
        client_name=client_name if payload.client_id is None else None,
        number=_generate_invoice_number(db, current_user.shop_id),
        note=payload.note,
        total=0,
    )
    db.add(invoice)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Conflit lors de la génération du numéro de facture, veuillez réessayer",
        )

    _apply_lines(invoice, payload.lines, db, current_user)

    db.commit()
    db.refresh(invoice)
    return invoice


@router.get("/export")
def export_invoices_zip(
    date_from: str | None = None,
    date_to: str | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    import zipfile
    from pathlib import Path
    from reportlab.lib import colors as rl_colors
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, HRFlowable
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.enums import TA_CENTER

    now = datetime.utcnow()
    if date_from:
        try:
            start = datetime.strptime(date_from, "%Y-%m-%d")
        except ValueError:
            raise HTTPException(400, "Format date_from invalide (AAAA-MM-JJ)")
    else:
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    if date_to:
        try:
            end = datetime.strptime(date_to, "%Y-%m-%d") + timedelta(days=1)
        except ValueError:
            raise HTTPException(400, "Format date_to invalide (AAAA-MM-JJ)")
    else:
        if now.month == 12:
            end = now.replace(year=now.year + 1, month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
        else:
            end = now.replace(month=now.month + 1, day=1, hour=0, minute=0, second=0, microsecond=0)

    invoices = (
        db.query(Invoice)
        .options(joinedload(Invoice.lines))
        .filter(Invoice.shop_id == current_user.shop_id, Invoice.created_at >= start, Invoice.created_at < end)
        .order_by(Invoice.created_at.asc())
        .all()
    )

    shop = db.query(Shop).filter(Shop.id == current_user.shop_id).first()
    base_styles = getSampleStyleSheet()

    def _make_pdf(inv: Invoice) -> bytes:
        client = db.query(Client).filter(Client.id == inv.client_id).first() if inv.client_id else None
        client_label = None
        if client:
            client_label = client.name
            if client.phone:
                client_label += f" - {client.phone}"
            if client.address:
                client_label += f" - {client.address}"
        elif inv.client_name:
            client_label = inv.client_name

        buf = io.BytesIO()
        W = 76 * mm
        H = (55 + len(inv.lines) * 8 + (6 if inv.note else 0) + 20) * mm
        margin = 3 * mm

        center_s = ParagraphStyle("c", parent=base_styles["Normal"], alignment=TA_CENTER, fontSize=8, leading=10)
        bold_c = ParagraphStyle("bc", parent=center_s, fontName="Helvetica-Bold", fontSize=9)
        small = ParagraphStyle("s", parent=base_styles["Normal"], fontSize=7, leading=9)

        doc = SimpleDocTemplate(buf, pagesize=(W, H),
                                topMargin=margin, bottomMargin=margin,
                                leftMargin=margin, rightMargin=margin)
        els = []

        if shop:
            if shop.logo_path and Path(shop.logo_path).exists():
                from reportlab.platypus import Image
                els.append(Image(shop.logo_path, width=15*mm, height=15*mm, kind="proportional"))
            els.append(Paragraph(f"<b>{shop.name}</b>", bold_c))
            if shop.address:
                els.append(Paragraph(shop.address, center_s))
            phones = " - ".join(p for p in [shop.phone, shop.phone2, shop.phone3] if p)
            if phones:
                els.append(Paragraph(f"Tél: {phones}", center_s))
            if shop.ninea:
                els.append(Paragraph(f"NINEA: {shop.ninea}", center_s))

        els.append(HRFlowable(width="100%", thickness=0.5, color=rl_colors.black, spaceAfter=2, spaceBefore=2))
        els.append(Paragraph(f"<b>Facture N° {inv.number}</b>", bold_c))
        els.append(Paragraph(inv.created_at.strftime("%d/%m/%Y %H:%M"), center_s))
        if client_label:
            els.append(Paragraph(f"Client: {client_label}", small))
        els.append(HRFlowable(width="100%", thickness=0.5, color=rl_colors.black, spaceAfter=2, spaceBefore=2))

        inner_w = W - 2 * margin
        data = [["Qté", "Article", "Prix U", "Prix T"]]
        for line in inv.lines:
            data.append([f"{line.quantity:g}", line.product_name, f"{line.unit_price:,.0f}", f"{line.line_total:,.0f}"])
        data.append(["", "", "TOTAL", f"{inv.total:,.0f} F"])

        tbl = Table(data, colWidths=[inner_w*0.15, inner_w*0.45, inner_w*0.20, inner_w*0.20])
        tbl.setStyle(TableStyle([
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, -1), 7),
            ("LEADING", (0, 0), (-1, -1), 9),
            ("ALIGN", (0, 0), (0, -1), "RIGHT"),
            ("ALIGN", (2, 0), (-1, -1), "RIGHT"),
            ("LINEABOVE", (0, 0), (-1, 0), 0.5, rl_colors.black),
            ("LINEBELOW", (0, 0), (-1, 0), 0.5, rl_colors.black),
            ("LINEABOVE", (0, -1), (-1, -1), 0.5, rl_colors.black),
            ("TOPPADDING", (0, 0), (-1, -1), 1),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
        ]))
        els.append(tbl)

        if inv.note:
            els.append(HRFlowable(width="100%", thickness=0.5, color=rl_colors.black, spaceAfter=2, spaceBefore=2))
            els.append(Paragraph(inv.note, small))

        els.append(HRFlowable(width="100%", thickness=0.5, color=rl_colors.black, spaceAfter=2, spaceBefore=2))
        els.append(Paragraph("Merci de votre confiance !", center_s))
        doc.build(els)
        return buf.getvalue()

    zip_buffer = io.BytesIO()
    with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for inv in invoices:
            pdf_bytes = _make_pdf(inv)
            safe_num = inv.number.replace("/", "-").replace("\\", "-")
            zf.writestr(f"{safe_num}.pdf", pdf_bytes)

    zip_buffer.seek(0)
    period_str = f"{start.strftime('%Y-%m-%d')}_{(end - timedelta(days=1)).strftime('%Y-%m-%d')}"
    filename = f"EIP_factures_{period_str}.zip"

    return StreamingResponse(
        zip_buffer,
        media_type="application/zip",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@router.get("/{invoice_id}", response_model=InvoiceOut)
def get_invoice(invoice_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    invoice = (
        db.query(Invoice)
        .options(joinedload(Invoice.lines))
        .filter(Invoice.id == invoice_id, Invoice.shop_id == current_user.shop_id)
        .first()
    )
    if not invoice:
        raise HTTPException(status_code=404, detail="Facture introuvable")
    return invoice


@router.patch("/{invoice_id}", response_model=InvoiceOut)
def update_invoice(invoice_id: int, payload: InvoiceUpdate, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    invoice = (
        db.query(Invoice)
        .options(joinedload(Invoice.lines))
        .filter(Invoice.id == invoice_id, Invoice.shop_id == current_user.shop_id)
        .first()
    )
    if not invoice:
        raise HTTPException(status_code=404, detail="Facture introuvable")

    if invoice.amount_paid > AMOUNT_EPSILON:
        raise HTTPException(
            status_code=400,
            detail="Impossible de modifier une facture ayant déjà reçu un paiement. "
            "Annulez d'abord le ou les paiements associés.",
        )

    if not payload.lines:
        raise HTTPException(status_code=400, detail="La facture doit contenir au moins un article")

    if payload.client_id is not None:
        client = db.query(Client).filter(Client.id == payload.client_id, Client.shop_id == current_user.shop_id).first()
        if not client:
            raise HTTPException(status_code=404, detail="Client introuvable")

    client_name = (payload.client_name or "").strip() or None

    invoice.client_id = payload.client_id
    invoice.client_name = client_name if payload.client_id is None else None
    invoice.note = payload.note

    _apply_lines(invoice, payload.lines, db, current_user, revert_existing=True)

    db.commit()
    db.refresh(invoice)
    return invoice




@router.get("/{invoice_id}/pdf")
def get_invoice_pdf(
    invoice_id: int,
    format: str = "ticket",
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from pathlib import Path

    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, Image, HRFlowable
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.enums import TA_CENTER, TA_RIGHT

    invoice = (
        db.query(Invoice)
        .options(joinedload(Invoice.lines))
        .filter(Invoice.id == invoice_id, Invoice.shop_id == current_user.shop_id)
        .first()
    )
    if not invoice:
        raise HTTPException(status_code=404, detail="Facture introuvable")

    shop = db.query(Shop).filter(Shop.id == current_user.shop_id).first()
    client = db.query(Client).filter(Client.id == invoice.client_id).first() if invoice.client_id else None
    client_label = None
    if client:
        client_label = client.name
        if client.phone:
            client_label += f" - {client.phone}"
        if client.address:
            client_label += f" - {client.address}"
    elif invoice.client_name:
        client_label = invoice.client_name

    buffer = io.BytesIO()
    base = getSampleStyleSheet()

    if format == "ticket":
        # 80mm thermal receipt format
        W = 76 * mm
        n_lines = len(invoice.lines)
        H = (55 + n_lines * 8 + (6 if invoice.note else 0) + 20) * mm
        page_size = (W, H)
        margin = 3 * mm

        center = ParagraphStyle("center", parent=base["Normal"], alignment=TA_CENTER, fontSize=8, leading=10)
        bold_center = ParagraphStyle("bold_center", parent=center, fontName="Helvetica-Bold", fontSize=9)
        small = ParagraphStyle("small", parent=base["Normal"], fontSize=7, leading=9)
        small_right = ParagraphStyle("small_right", parent=small, alignment=TA_RIGHT)
        bold_small = ParagraphStyle("bold_small", parent=small, fontName="Helvetica-Bold", fontSize=8)
        bold_right = ParagraphStyle("bold_right", parent=bold_small, alignment=TA_RIGHT)

        doc = SimpleDocTemplate(buffer, pagesize=page_size,
                                topMargin=margin, bottomMargin=margin,
                                leftMargin=margin, rightMargin=margin)
        els = []

        if shop.logo_path and Path(shop.logo_path).exists():
            els.append(Image(shop.logo_path, width=15 * mm, height=15 * mm, kind="proportional"))
        els.append(Paragraph(f"<b>{shop.name}</b>", bold_center))
        if shop.address:
            els.append(Paragraph(shop.address, center))
        phones = " - ".join(p for p in [shop.phone, shop.phone2, shop.phone3] if p)
        if phones:
            els.append(Paragraph(f"Tél: {phones}", center))
        if shop.ninea:
            els.append(Paragraph(f"NINEA: {shop.ninea}", center))
        els.append(HRFlowable(width="100%", thickness=0.5, color=colors.black, spaceAfter=2, spaceBefore=2))

        els.append(Paragraph(f"<b>Facture N° {invoice.number}</b>", bold_center))
        els.append(Paragraph(invoice.created_at.strftime("%d/%m/%Y %H:%M"), center))
        if client_label:
            els.append(Paragraph(f"Client: {client_label}", small))
        els.append(HRFlowable(width="100%", thickness=0.5, color=colors.black, spaceAfter=2, spaceBefore=2))

        inner_w = W - 2 * margin
        col1 = inner_w * 0.15
        col2 = inner_w * 0.45
        col3 = inner_w * 0.20
        col4 = inner_w * 0.20

        data = [["Qté", "Article", "Prix U", "Prix T"]]
        for line in invoice.lines:
            data.append([f"{line.quantity:g}", line.product_name, f"{line.unit_price:,.0f}", f"{line.line_total:,.0f}"])
        data.append(["", "", "TOTAL", f"{invoice.total:,.0f} F"])

        tbl = Table(data, colWidths=[col1, col2, col3, col4])
        tbl.setStyle(TableStyle([
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, -1), 7),
            ("LEADING", (0, 0), (-1, -1), 9),
            ("ALIGN", (0, 0), (0, -1), "RIGHT"),
            ("ALIGN", (2, 0), (-1, -1), "RIGHT"),
            ("LINEABOVE", (0, 0), (-1, 0), 0.5, colors.black),
            ("LINEBELOW", (0, 0), (-1, 0), 0.5, colors.black),
            ("LINEABOVE", (0, -1), (-1, -1), 0.5, colors.black),
            ("TOPPADDING", (0, 0), (-1, -1), 1),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
        ]))
        els.append(tbl)

        if invoice.note:
            els.append(HRFlowable(width="100%", thickness=0.5, color=colors.black, spaceAfter=2, spaceBefore=2))
            els.append(Paragraph(invoice.note, small))

        els.append(HRFlowable(width="100%", thickness=0.5, color=colors.black, spaceAfter=2, spaceBefore=2))
        els.append(Paragraph("Merci pour votre achat !", center))

    else:
        # A4 format (original)
        doc = SimpleDocTemplate(buffer, pagesize=A4, topMargin=20 * mm, bottomMargin=20 * mm)
        els = []

        if shop.logo_path and Path(shop.logo_path).exists():
            els.append(Image(shop.logo_path, width=30 * mm, height=30 * mm, kind="proportional"))
            els.append(Spacer(1, 4 * mm))

        els.append(Paragraph(f"<b>{shop.name}</b>", base["Title"]))
        if shop.address:
            els.append(Paragraph(shop.address, base["Normal"]))
        phones = " - ".join(p for p in [shop.phone, shop.phone2, shop.phone3] if p)
        if phones:
            els.append(Paragraph(f"Tél: {phones}", base["Normal"]))
        if shop.ninea:
            els.append(Paragraph(f"NINEA: {shop.ninea}", base["Normal"]))
        els.append(Spacer(1, 10 * mm))

        els.append(Paragraph(f"<b>Facture N° {invoice.number}</b>", base["Heading2"]))
        els.append(Paragraph(f"Date: {invoice.created_at.strftime('%d/%m/%Y %H:%M')}", base["Normal"]))
        if client_label:
            els.append(Paragraph(f"Client: {client_label}", base["Normal"]))
        els.append(Spacer(1, 6 * mm))

        data = [["Qté", "Article", "Prix U", "Prix T"]]
        for line in invoice.lines:
            data.append([f"{line.quantity:g}", line.product_name, f"{line.unit_price:,.0f}", f"{line.line_total:,.0f}"])
        data.append(["", "", "Total", f"{invoice.total:,.0f} FCFA"])

        tbl = Table(data, colWidths=[20 * mm, 90 * mm, 35 * mm, 30 * mm])
        tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#2563eb")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
            ("ALIGN", (0, 0), (0, -1), "RIGHT"),
            ("ALIGN", (2, 0), (-1, -1), "RIGHT"),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
            ("ROWBACKGROUNDS", (0, 1), (-1, -2), [colors.white, colors.HexColor("#f3f4f6")]),
        ]))
        els.append(tbl)

        if invoice.note:
            els.append(Spacer(1, 6 * mm))
            els.append(Paragraph(f"Note: {invoice.note}", base["Normal"]))

    doc.build(els)
    buffer.seek(0)
    return StreamingResponse(
        buffer,
        media_type="application/pdf",
        headers={"Content-Disposition": f"inline; filename=facture-{invoice.number}.pdf"},
    )
