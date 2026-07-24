import io
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session, joinedload

from app.core.deps import get_current_user
from app.db.session import get_db
from app.models.models import Client, Invoice, InvoiceLine, Product, Shop, User
from app.schemas.schemas import InvoiceCreate, InvoiceLineCreate, InvoiceListOut, InvoiceOut, InvoiceUpdate

router = APIRouter(prefix="/invoices", tags=["invoices"])


def _generate_invoice_number(db: Session, shop_id: int) -> str:
    count = db.query(Invoice).filter(Invoice.shop_id == shop_id).count()
    return f"FA{datetime.utcnow().strftime('%Y%m%d')}-{count + 1:04d}"


@router.get("", response_model=InvoiceListOut)
def list_invoices(
    page: int = 1,
    page_size: int = 20,
    search: str | None = None,
    date: str | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    page = max(page, 1)
    page_size = min(max(page_size, 1), 100)

    query = db.query(Invoice).filter(Invoice.shop_id == current_user.shop_id)
    if search:
        query = query.filter(
            (Invoice.number.ilike(f"%{search}%")) | (Invoice.client_name.ilike(f"%{search}%"))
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
            product = db.query(Product).filter(Product.id == old_line.product_id).first()
            if product:
                product.quantity += old_line.quantity
            db.delete(old_line)
        db.flush()

    total = 0.0
    for line in lines_payload:
        product = db.query(Product).filter(Product.id == line.product_id, Product.shop_id == current_user.shop_id).first()
        if not product:
            raise HTTPException(status_code=404, detail=f"Article {line.product_id} introuvable")
        if line.quantity <= 0:
            raise HTTPException(status_code=400, detail="La quantité doit être positive")
        if product.quantity < line.quantity:
            raise HTTPException(status_code=400, detail=f"Stock insuffisant pour {product.name}")

        product.quantity -= line.quantity
        unit_price = line.unit_price if line.unit_price is not None else product.unit_price
        line_total = unit_price * line.quantity
        total += line_total

        db.add(InvoiceLine(
            invoice_id=invoice.id,
            product_id=product.id,
            product_name=product.name,
            quantity=line.quantity,
            unit_price=unit_price,
            line_total=line_total,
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

    invoice = Invoice(
        shop_id=current_user.shop_id,
        client_id=payload.client_id,
        client_name=client_name if payload.client_id is None else None,
        number=_generate_invoice_number(db, current_user.shop_id),
        note=payload.note,
        total=0,
    )
    db.add(invoice)
    db.flush()

    _apply_lines(invoice, payload.lines, db, current_user)

    db.commit()
    db.refresh(invoice)
    return invoice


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


@router.get("/export")
def export_invoices(
    date_from: str | None = None,
    date_to: str | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter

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

    wb = openpyxl.Workbook()

    # ── Feuille 1 : Récapitulatif ──────────────────────────────────────────
    ws1 = wb.active
    ws1.title = "Récapitulatif"

    header_fill = PatternFill("solid", fgColor="2563EB")
    header_font = Font(bold=True, color="FFFFFF", size=11)
    total_font = Font(bold=True, size=11)
    thin = Side(style="thin", color="D1D5DB")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    center = Alignment(horizontal="center", vertical="center")

    # Titre
    ws1.merge_cells("A1:F1")
    ws1["A1"] = f"Factures — {shop.name if shop else ''}"
    ws1["A1"].font = Font(bold=True, size=13)
    ws1["A1"].alignment = center

    ws1.merge_cells("A2:F2")
    period = f"Période : {start.strftime('%d/%m/%Y')} → {(end - timedelta(days=1)).strftime('%d/%m/%Y')}"
    ws1["A2"] = period
    ws1["A2"].alignment = center
    ws1["A2"].font = Font(size=10, color="6B7280")

    headers = ["N° Facture", "Date", "Client", "Nb Articles", "Total (FCFA)"]
    col_widths = [22, 18, 28, 14, 18]
    for ci, (h, w) in enumerate(zip(headers, col_widths), start=1):
        cell = ws1.cell(row=4, column=ci, value=h)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = center
        cell.border = border
        ws1.column_dimensions[get_column_letter(ci)].width = w

    ws1.row_dimensions[4].height = 22

    for ri, inv in enumerate(invoices, start=5):
        client_label = ""
        if inv.client_id:
            c = db.query(Client).filter(Client.id == inv.client_id).first()
            client_label = c.name if c else ""
        elif inv.client_name:
            client_label = inv.client_name

        row = [
            inv.number,
            inv.created_at.strftime("%d/%m/%Y %H:%M"),
            client_label,
            sum(l.quantity for l in inv.lines),
            inv.total,
        ]
        for ci, val in enumerate(row, start=1):
            cell = ws1.cell(row=ri, column=ci, value=val)
            cell.border = border
            if ci == 5:
                cell.number_format = "#,##0"
                cell.alignment = Alignment(horizontal="right")
            elif ci == 4:
                cell.alignment = center
        if ri % 2 == 0:
            for ci in range(1, 6):
                ws1.cell(row=ri, column=ci).fill = PatternFill("solid", fgColor="F9FAFB")

    # Ligne total
    total_row = len(invoices) + 5
    ws1.cell(row=total_row, column=4, value="TOTAL").font = total_font
    ws1.cell(row=total_row, column=4).alignment = Alignment(horizontal="right")
    total_val = ws1.cell(row=total_row, column=5, value=sum(i.total for i in invoices))
    total_val.font = total_font
    total_val.number_format = "#,##0"
    total_val.alignment = Alignment(horizontal="right")
    for ci in range(1, 6):
        ws1.cell(row=total_row, column=ci).border = border
        ws1.cell(row=total_row, column=ci).fill = PatternFill("solid", fgColor="EFF6FF")

    # ── Feuille 2 : Détail des lignes ──────────────────────────────────────
    ws2 = wb.create_sheet("Détail lignes")
    headers2 = ["N° Facture", "Date", "Client", "Article", "Qté", "Prix U", "Prix T"]
    widths2 = [22, 18, 24, 30, 10, 15, 15]
    for ci, (h, w) in enumerate(zip(headers2, widths2), start=1):
        cell = ws2.cell(row=1, column=ci, value=h)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = center
        cell.border = border
        ws2.column_dimensions[get_column_letter(ci)].width = w

    ri2 = 2
    for inv in invoices:
        client_label = ""
        if inv.client_id:
            c = db.query(Client).filter(Client.id == inv.client_id).first()
            client_label = c.name if c else ""
        elif inv.client_name:
            client_label = inv.client_name
        for line in inv.lines:
            row2 = [
                inv.number,
                inv.created_at.strftime("%d/%m/%Y %H:%M"),
                client_label,
                line.product_name,
                line.quantity,
                line.unit_price,
                line.line_total,
            ]
            for ci, val in enumerate(row2, start=1):
                cell = ws2.cell(row=ri2, column=ci, value=val)
                cell.border = border
                if ci >= 5:
                    cell.number_format = "#,##0.##"
                    cell.alignment = Alignment(horizontal="right")
            if ri2 % 2 == 0:
                for ci in range(1, 8):
                    ws2.cell(row=ri2, column=ci).fill = PatternFill("solid", fgColor="F9FAFB")
            ri2 += 1

    buffer = io.BytesIO()
    wb.save(buffer)
    buffer.seek(0)

    period_str = f"{start.strftime('%Y-%m-%d')}_{(end - timedelta(days=1)).strftime('%Y-%m-%d')}"
    filename = f"EIP_factures_{period_str}.xlsx"

    return StreamingResponse(
        buffer,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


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
        client_label = client.name + (f" - {client.phone}" if client.phone else "")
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
