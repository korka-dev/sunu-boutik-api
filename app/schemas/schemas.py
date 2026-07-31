from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, EmailStr, ConfigDict, Field, field_validator, model_validator

from app.models.models import InvoiceStatus, TransformationDirection


# ---------- Auth ----------

class RegisterRequest(BaseModel):
    shop_name: str
    shop_address: Optional[str] = None
    shop_phone: Optional[str] = None
    full_name: str
    email: EmailStr


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str


class ForgotPasswordCheck(BaseModel):
    phone: str


class ResetPasswordRequest(BaseModel):
    phone: str
    new_password: str


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"


class RegisterResponse(BaseModel):
    message: str


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    full_name: str
    email: str
    role: str
    shop_id: Optional[int] = None
    must_change_password: bool


class ShopOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    address: Optional[str] = None
    phone: Optional[str] = None
    phone2: Optional[str] = None
    phone3: Optional[str] = None
    ninea: Optional[str] = None
    rc: Optional[str] = None
    status: str


class ShopUpdate(BaseModel):
    name: Optional[str] = None
    address: Optional[str] = None
    phone: Optional[str] = None
    phone2: Optional[str] = None
    phone3: Optional[str] = None
    ninea: Optional[str] = None
    rc: Optional[str] = None


class MeOut(BaseModel):
    user: UserOut
    shop: Optional[ShopOut] = None


# ---------- Admin ----------

class ShopAdminOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    address: Optional[str] = None
    phone: Optional[str] = None
    status: str
    created_at: datetime
    reviewed_at: Optional[datetime] = None
    owner_email: Optional[str] = None
    owner_name: Optional[str] = None


class ShopStatsOut(BaseModel):
    shop_id: int
    shop_name: str
    status: str
    products_count: int
    clients_count: int
    invoices_count: int
    total_revenue: float
    users_count: int


class RejectRequest(BaseModel):
    reason: Optional[str] = None


class OverviewOut(BaseModel):
    total_shops: int
    pending_shops: int
    approved_shops: int
    rejected_shops: int
    total_invoices: int
    total_revenue: float


class ShopListOut(BaseModel):
    items: list[ShopAdminOut]
    total: int
    page: int
    page_size: int
    total_pages: int


# ---------- Categories ----------

def _normalize_name(name: Optional[str]) -> Optional[str]:
    if name is None:
        return None
    return name.strip().upper()


class CategoryCreate(BaseModel):
    name: str

    @field_validator("name")
    @classmethod
    def normalize_name(cls, v: str) -> str:
        return _normalize_name(v) or ""


class CategoryUpdate(BaseModel):
    name: Optional[str] = None

    @field_validator("name")
    @classmethod
    def normalize_name(cls, v: Optional[str]) -> Optional[str]:
        return _normalize_name(v)


class CategoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    created_at: datetime


class CategoryListOut(BaseModel):
    items: list[CategoryOut]
    total: int
    page: int
    page_size: int
    total_pages: int


# ---------- Products ----------

class ProductCreate(BaseModel):
    name: str
    category_id: int
    reference: Optional[str] = None
    unit_price: float = Field(ge=0)
    quantity: float = Field(default=0, ge=0)
    unit: str = "unite"
    pack_size: float = Field(default=1, ge=1)
    is_transformable: bool = False
    # Pertinents uniquement si is_transformable=True : `unit` ci-dessus sert
    # alors de nom à la forme principale (ex: "carton"). Validation croisée
    # faite dans le router (comme pour category_id), pas ici.
    unit_secondaire: Optional[str] = None
    conversion_ratio: Optional[float] = Field(default=None, gt=0)
    unit_price_secondaire: Optional[float] = Field(default=None, ge=0)

    @field_validator("name")
    @classmethod
    def normalize_name(cls, v: str) -> str:
        return _normalize_name(v) or ""


class ProductUpdate(BaseModel):
    name: Optional[str] = None
    category_id: Optional[int] = None
    reference: Optional[str] = None
    unit_price: Optional[float] = Field(default=None, ge=0)
    quantity: Optional[float] = Field(default=None, ge=0)
    unit: Optional[str] = None
    pack_size: Optional[float] = Field(default=None, ge=1)
    is_transformable: Optional[bool] = None
    unit_secondaire: Optional[str] = None
    conversion_ratio: Optional[float] = Field(default=None, gt=0)
    unit_price_secondaire: Optional[float] = Field(default=None, ge=0)
    quantity_secondaire: Optional[float] = Field(default=None, ge=0)

    @field_validator("name")
    @classmethod
    def normalize_name(cls, v: Optional[str]) -> Optional[str]:
        return _normalize_name(v)


class ProductOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    category_id: int
    category_name: str
    reference: Optional[str] = None
    unit_price: float
    quantity: float
    unit: str
    pack_size: float
    is_transformable: bool
    unit_secondaire: Optional[str] = None
    conversion_ratio: Optional[float] = None
    unit_price_secondaire: Optional[float] = None
    quantity_secondaire: float
    created_at: datetime


class ProductListOut(BaseModel):
    items: list[ProductOut]
    total: int
    page: int
    page_size: int
    total_pages: int


class ProductStatsOut(BaseModel):
    total_products: int
    total_stock_quantity: float
    total_stock_value: float
    out_of_stock_count: int
    average_price: float


# ---------- Clients ----------

def _validate_phone(phone: Optional[str]) -> Optional[str]:
    if phone is None:
        return None
    phone = phone.strip()
    if not phone:
        return None
    if not phone.isdigit() or len(phone) != 9:
        raise ValueError("Le téléphone doit contenir exactement 9 chiffres")
    return phone


class ClientCreate(BaseModel):
    name: str
    phone: Optional[str] = None
    address: Optional[str] = None

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, v: Optional[str]) -> Optional[str]:
        return _validate_phone(v)


class ClientUpdate(BaseModel):
    name: Optional[str] = None
    phone: Optional[str] = None
    address: Optional[str] = None

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, v: Optional[str]) -> Optional[str]:
        return _validate_phone(v)


class ClientOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    phone: Optional[str] = None
    address: Optional[str] = None
    created_at: datetime


class ClientListOut(BaseModel):
    items: list[ClientOut]
    total: int
    page: int
    page_size: int
    total_pages: int


# ---------- Invoices ----------

class InvoiceLineCreate(BaseModel):
    product_id: int
    quantity: float
    unit_price: Optional[float] = Field(default=None, ge=0)
    # Forme vendue pour un article transformable ("principale" ou
    # "secondaire") ; ignoré pour un article non transformable.
    form: Optional[Literal["principale", "secondaire"]] = None


class InvoiceCreate(BaseModel):
    client_id: Optional[int] = None
    client_name: Optional[str] = None
    note: Optional[str] = None
    lines: list[InvoiceLineCreate]


class InvoiceUpdate(BaseModel):
    client_id: Optional[int] = None
    client_name: Optional[str] = None
    note: Optional[str] = None
    lines: list[InvoiceLineCreate]


class InvoiceLineOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    product_id: int
    product_name: str
    quantity: float
    unit_price: float
    line_total: float
    form: Optional[str] = None


class InvoiceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    number: str
    client_id: Optional[int] = None
    client_name: Optional[str] = None
    total: float
    amount_paid: float
    balance_due: float
    status: InvoiceStatus
    note: Optional[str] = None
    created_at: datetime
    lines: list[InvoiceLineOut] = []


class InvoiceListOut(BaseModel):
    items: list[InvoiceOut]
    total: int
    page: int
    page_size: int
    total_pages: int


# ---------- Paiements / Caisse ----------

class PaymentCreate(BaseModel):
    amount: float = Field(gt=0)
    amount_received: Optional[float] = Field(default=None, ge=0)
    note: Optional[str] = None
    # Généré côté client (un identifiant stable par tentative d'encaissement,
    # réutilisé si la requête est renvoyée) : permet à create_payment de
    # détecter une resoumission (double clic, retry réseau) et de renvoyer le
    # paiement déjà créé au lieu d'en créer un doublon.
    idempotency_key: Optional[str] = Field(default=None, max_length=64)

    @model_validator(mode="after")
    def validate_amount_received(self) -> "PaymentCreate":
        if self.amount_received is not None and self.amount_received < self.amount:
            raise ValueError("Le montant reçu ne peut pas être inférieur au montant encaissé")
        return self


class PaymentVoidRequest(BaseModel):
    reason: str = Field(min_length=1)

    @field_validator("reason")
    @classmethod
    def strip_reason(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Le motif d'annulation est requis")
        return v


class PaymentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    invoice_id: int
    amount: float
    amount_received: Optional[float] = None
    change: Optional[float] = None
    note: Optional[str] = None
    created_by_id: Optional[int] = None
    created_at: datetime
    voided_at: Optional[datetime] = None
    void_reason: Optional[str] = None
    is_voided: bool


class CaisseSummaryOut(BaseModel):
    date: str
    invoices_count: int
    total_invoiced: float
    total_collected: float
    remaining: float


class CaisseEntryOut(BaseModel):
    id: int
    invoice_id: int
    invoice_number: str
    client_name: str
    amount: float
    created_at: datetime


class CaisseJournalOut(BaseModel):
    items: list[CaisseEntryOut]
    total: int
    page: int
    page_size: int
    total_pages: int


# ---------- Transformations ----------

class TransformationExecuteRequest(BaseModel):
    product_id: int
    direction: TransformationDirection
    # Quantité exprimée dans la forme de départ (celle qu'on consomme).
    quantity: float = Field(gt=0)
    note: Optional[str] = None


class TransformationLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    product_id: int
    product_name: str
    direction: TransformationDirection
    unit_from: str
    unit_to: str
    quantity_from: float
    quantity_to: float
    note: Optional[str] = None
    created_by_id: Optional[int] = None
    created_by_name: Optional[str] = None
    created_at: datetime


class TransformationResultOut(BaseModel):
    log: TransformationLogOut
    product: ProductOut


class TransformationLogListOut(BaseModel):
    items: list[TransformationLogOut]
    total: int
    page: int
    page_size: int
    total_pages: int
