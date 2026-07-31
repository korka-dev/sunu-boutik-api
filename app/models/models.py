import enum
from datetime import datetime

from sqlalchemy import (
    Column, Integer, String, Float, ForeignKey, DateTime, Enum, Text, Boolean,
    CheckConstraint, Index, UniqueConstraint, text
)
from sqlalchemy.orm import relationship

from app.db.session import Base

# Tolérance utilisée pour comparer des montants Float (évite qu'une erreur
# d'arrondi flottant laisse une facture indéfiniment "partielle").
AMOUNT_EPSILON = 0.01


class UserRole(str, enum.Enum):
    OWNER = "owner"
    EMPLOYEE = "employee"
    ADMIN = "admin"


class ShopStatus(str, enum.Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class InvoiceStatus(str, enum.Enum):
    UNPAID = "unpaid"
    PARTIAL = "partial"
    PAID = "paid"


class Shop(Base):
    __tablename__ = "shops"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(150), nullable=False)
    address = Column(String(255), nullable=True)
    phone = Column(String(50), nullable=True)
    phone2 = Column(String(50), nullable=True)
    phone3 = Column(String(50), nullable=True)
    ninea = Column(String(50), nullable=True)
    rc = Column(String(100), nullable=True)
    status = Column(Enum(ShopStatus), default=ShopStatus.PENDING, nullable=False)
    logo_path = Column(String(500), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    reviewed_at = Column(DateTime, nullable=True)

    users = relationship("User", back_populates="shop", cascade="all, delete-orphan")
    categories = relationship("Category", back_populates="shop", cascade="all, delete-orphan")
    products = relationship("Product", back_populates="shop", cascade="all, delete-orphan")
    clients = relationship("Client", back_populates="shop", cascade="all, delete-orphan")
    invoices = relationship("Invoice", back_populates="shop", cascade="all, delete-orphan")
    payments = relationship("Payment", back_populates="shop", cascade="all, delete-orphan")
    transformation_logs = relationship("TransformationLog", back_populates="shop", cascade="all, delete-orphan")


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    shop_id = Column(Integer, ForeignKey("shops.id"), nullable=True, index=True)
    full_name = Column(String(150), nullable=False)
    email = Column(String(150), unique=True, index=True, nullable=False)
    hashed_password = Column(String(255), nullable=True)
    role = Column(Enum(UserRole), default=UserRole.OWNER, nullable=False)
    is_active = Column(Boolean, default=True)
    must_change_password = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    shop = relationship("Shop", back_populates="users")


class Category(Base):
    __tablename__ = "categories"

    id = Column(Integer, primary_key=True, index=True)
    shop_id = Column(Integer, ForeignKey("shops.id"), nullable=False, index=True)
    name = Column(String(150), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    shop = relationship("Shop", back_populates="categories")
    products = relationship("Product", back_populates="category")


class Product(Base):
    __tablename__ = "products"
    __table_args__ = (
        # Filet de sécurité applicatif doublé ici : un article transformable a
        # forcément une forme secondaire et un taux de conversion positif (la
        # forme principale réutilise `unit`, déjà non-null). Voir la validation
        # côté schémas Pydantic dans app/schemas/schemas.py pour le message
        # d'erreur utilisateur — cette contrainte est le dernier rempart.
        CheckConstraint(
            "NOT is_transformable OR ("
            "unit_secondaire IS NOT NULL AND conversion_ratio > 0 AND unit_price_secondaire >= 0"
            ")",
            name="ck_products_transformable_fields",
        ),
        CheckConstraint("quantity_secondaire >= 0", name="ck_products_quantity_secondaire_non_negative"),
    )

    id = Column(Integer, primary_key=True, index=True)
    shop_id = Column(Integer, ForeignKey("shops.id"), nullable=False, index=True)
    category_id = Column(Integer, ForeignKey("categories.id"), nullable=False, index=True)
    name = Column(String(200), nullable=False)
    reference = Column(String(100), nullable=True)
    unit_price = Column(Float, nullable=False, default=0)
    quantity = Column(Float, nullable=False, default=0)
    unit = Column(String(20), default="unite")
    pack_size = Column(Float, nullable=False, default=1)
    created_at = Column(DateTime, default=datetime.utcnow)

    # ---- Transformation (ex: 1 carton -> 4 seaux) ----
    # `unit` ci-dessus sert de nom à la forme principale (ex: "carton") quand
    # is_transformable est vrai ; `quantity` ci-dessus est le stock dans cette
    # forme principale. Les colonnes suivantes couvrent la forme secondaire.
    is_transformable = Column(Boolean, nullable=False, default=False, server_default="false")
    unit_secondaire = Column(String(20), nullable=True)
    # 1 unité de forme principale (`unit`) = conversion_ratio unité(s) de forme
    # secondaire (`unit_secondaire`).
    conversion_ratio = Column(Float, nullable=True)
    unit_price_secondaire = Column(Float, nullable=True)
    quantity_secondaire = Column(Float, nullable=False, default=0, server_default="0")

    shop = relationship("Shop", back_populates="products")
    category = relationship("Category", back_populates="products")


class Client(Base):
    __tablename__ = "clients"
    __table_args__ = (
        UniqueConstraint("shop_id", "phone", name="uq_clients_shop_phone"),
        # Index unique insensible à la casse : "Jean Diop" et "jean diop" sont
        # considérés comme le même client dans une boutique donnée. Le vrai
        # filet de sécurité contre les doublons de nom, la vérification
        # applicative se trouve dans clients.py (_ensure_name_available).
        Index(
            "uq_clients_shop_id_lower_name",
            "shop_id",
            text("lower(name)"),
            unique=True,
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    shop_id = Column(Integer, ForeignKey("shops.id"), nullable=False, index=True)
    name = Column(String(150), nullable=False)
    phone = Column(String(50), nullable=True)
    address = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    shop = relationship("Shop", back_populates="clients")


class Invoice(Base):
    __tablename__ = "invoices"
    __table_args__ = (
        CheckConstraint("amount_paid >= 0", name="ck_invoices_amount_paid_non_negative"),
        # Tolérance flottante alignée sur AMOUNT_EPSILON : empêche qu'une facture
        # se retrouve avec un montant payé supérieur au total, y compris en cas
        # de bug applicatif (dernier filet de sécurité, la vraie protection contre
        # les accès concurrents est le verrou FOR UPDATE posé dans payments.py).
        CheckConstraint("amount_paid <= total + 0.01", name="ck_invoices_amount_paid_lte_total"),
        # Les stats de caisse journalières filtrent toujours par (shop_id, created_at)
        # (voir app/routers/caisse.py et list_invoices) : un index composite sert ces
        # deux prédicats en un seul scan, plutôt que de combiner deux index simples.
        Index("ix_invoices_shop_id_created_at", "shop_id", "created_at"),
        # Filet de sécurité contre les doublons de numéro de facture : le vrai
        # verrou anti-race-condition est le FOR UPDATE posé sur la ligne shop
        # dans invoices.py (_lock_shop_for_numbering), cette contrainte garantit
        # qu'aucun doublon ne peut être committé même si ce verrou est contourné.
        UniqueConstraint("shop_id", "number", name="uq_invoices_shop_id_number"),
    )

    id = Column(Integer, primary_key=True, index=True)
    shop_id = Column(Integer, ForeignKey("shops.id"), nullable=False, index=True)
    client_id = Column(Integer, ForeignKey("clients.id"), nullable=True, index=True)
    client_name = Column(String(150), nullable=True)
    number = Column(String(50), nullable=False)
    total = Column(Float, nullable=False, default=0)
    # Dénormalisé et mis à jour transactionnellement à chaque paiement créé/annulé
    # (même logique que `total`, recalculé dans _apply_lines). Le statut de la
    # facture n'est jamais stocké : il est dérivé de amount_paid via la propriété
    # `status` ci-dessous, pour garantir qu'il ne peut pas diverger du montant payé.
    amount_paid = Column(Float, nullable=False, default=0, server_default="0")
    note = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    shop = relationship("Shop", back_populates="invoices")
    client = relationship("Client")
    lines = relationship("InvoiceLine", back_populates="invoice", cascade="all, delete-orphan")
    payments = relationship(
        "Payment",
        back_populates="invoice",
        cascade="all, delete-orphan",
        order_by="Payment.created_at",
    )

    @property
    def balance_due(self) -> float:
        return max(self.total - self.amount_paid, 0.0)

    @property
    def status(self) -> InvoiceStatus:
        if self.amount_paid <= AMOUNT_EPSILON:
            return InvoiceStatus.UNPAID
        if self.amount_paid >= self.total - AMOUNT_EPSILON:
            return InvoiceStatus.PAID
        return InvoiceStatus.PARTIAL


class InvoiceLine(Base):
    __tablename__ = "invoice_lines"
    __table_args__ = (
        CheckConstraint("form IN ('principale', 'secondaire')", name="ck_invoice_lines_form"),
    )

    id = Column(Integer, primary_key=True, index=True)
    invoice_id = Column(Integer, ForeignKey("invoices.id"), nullable=False, index=True)
    product_id = Column(Integer, ForeignKey("products.id"), nullable=False, index=True)
    product_name = Column(String(200), nullable=False)
    quantity = Column(Float, nullable=False)
    unit_price = Column(Float, nullable=False)
    line_total = Column(Float, nullable=False)
    # Forme vendue pour un article transformable ("principale" ou
    # "secondaire") : détermine quel compteur de stock du Product a été
    # décrémenté, pour pouvoir le créditer correctement si la ligne est
    # supprimée/modifiée (voir _apply_lines dans invoices.py). Nul pour un
    # article non transformable.
    form = Column(String(20), nullable=True)

    invoice = relationship("Invoice", back_populates="lines")
    product = relationship("Product")


class Payment(Base):
    __tablename__ = "payments"
    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_payments_amount_positive"),
        CheckConstraint(
            "amount_received IS NULL OR amount_received >= amount",
            name="ck_payments_received_gte_amount",
        ),
        Index("ix_payments_shop_id_created_at", "shop_id", "created_at"),
        # Index unique partiel (ignore les NULL) : deux soumissions portant la
        # même clé d'idempotence pour une même boutique ne peuvent pas créer
        # deux paiements, y compris en cas de course entre deux requêtes.
        Index(
            "uq_payments_shop_id_idempotency_key",
            "shop_id",
            "idempotency_key",
            unique=True,
            postgresql_where=text("idempotency_key IS NOT NULL"),
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    shop_id = Column(Integer, ForeignKey("shops.id"), nullable=False, index=True)
    invoice_id = Column(Integer, ForeignKey("invoices.id"), nullable=False, index=True)
    # Montant crédité à la facture.
    amount = Column(Float, nullable=False)
    # Espèces effectivement remises par le client, si différent de `amount`
    # (permet de calculer le rendu monnaie sans le compter comme encaissé).
    amount_received = Column(Float, nullable=True)
    note = Column(Text, nullable=True)
    created_by_id = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    # Annulation "douce" : on garde la ligne pour l'historique de caisse plutôt
    # que de la supprimer physiquement.
    voided_at = Column(DateTime, nullable=True)
    voided_by_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    # Nullable en base (paiements jamais annulés) mais rendu obligatoire par le
    # schéma Pydantic de l'endpoint /void : sert la traçabilité même en
    # environnement mono-utilisateur.
    void_reason = Column(Text, nullable=True)
    # Idempotence : identifiant unique fourni par le client pour un essai
    # d'encaissement donné (voir PaymentCreate.idempotency_key). Permet de
    # rejouer une soumission sans créer de doublon, voir create_payment.
    idempotency_key = Column(String(64), nullable=True)

    shop = relationship("Shop", back_populates="payments")
    invoice = relationship("Invoice", back_populates="payments")
    created_by = relationship("User", foreign_keys=[created_by_id])
    voided_by = relationship("User", foreign_keys=[voided_by_id])

    @property
    def change(self) -> float | None:
        if self.amount_received is None:
            return None
        return self.amount_received - self.amount

    @property
    def is_voided(self) -> bool:
        return self.voided_at is not None


class TransformationDirection(str, enum.Enum):
    TO_SECONDAIRE = "to_secondaire"
    TO_PRINCIPALE = "to_principale"


class TransformationLog(Base):
    __tablename__ = "transformation_logs"
    __table_args__ = (
        Index("ix_transformation_logs_shop_id_created_at", "shop_id", "created_at"),
    )

    id = Column(Integer, primary_key=True, index=True)
    shop_id = Column(Integer, ForeignKey("shops.id"), nullable=False, index=True)
    product_id = Column(Integer, ForeignKey("products.id"), nullable=False, index=True)
    # Dénormalisé (comme InvoiceLine.product_name) : l'historique reste lisible
    # même si l'article est renommé ou supprimé par la suite.
    product_name = Column(String(200), nullable=False)
    direction = Column(Enum(TransformationDirection), nullable=False)
    unit_from = Column(String(20), nullable=False)
    unit_to = Column(String(20), nullable=False)
    quantity_from = Column(Float, nullable=False)
    quantity_to = Column(Float, nullable=False)
    note = Column(Text, nullable=True)
    created_by_id = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    shop = relationship("Shop", back_populates="transformation_logs")
    product = relationship("Product")
    created_by = relationship("User")
