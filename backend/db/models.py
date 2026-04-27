import re
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Self

from geojson_pydantic import Point
from pydantic import (
    BaseModel,
    ConfigDict,
    HttpUrl,
    SkipValidation,
    ValidationError,
    model_validator,
)
from sqlmodel import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Enum,
    Field,
    Relationship,
    UniqueConstraint,
    func,
)
from sqlmodel import (
    SQLModel as BaseSQLModel,
)

from ..constants import Brand, Chain, Unit
from .utils import GeometryPoint, SQLType, get_id
from .utils import JSONBType as JSON

# Postgresql naming convention
BaseSQLModel.metadata.naming_convention = {
    "ck": "%(table_name)s_%(constraint_name)s_check",
    "fk": "%(table_name)s_%(column_0_N_name)s_fkey",
    "ix": "%(table_name)s_%(column_0_N_name)s_idx",
    "pk": "%(table_name)s_pkey",
    "uq": "%(table_name)s_%(column_0_N_name)s_key",
}

BrandEnum = Enum(Brand, create_type=False)
ChainEnum = Enum(Chain, create_type=False)
UnitEnum = Enum(Unit, create_type=False)

RE_ID_EXTERNAL = re.compile(r"^[a-z0-9_-]+$", re.IGNORECASE)


class Model(BaseModel):
    model_config = ConfigDict(str_min_length=1, validate_assignment=True, from_attributes=True)


class SQLModel(Model, BaseSQLModel):
    created_at: Annotated[
        datetime | None,
        Field(
            exclude=True,
            nullable=False,
            sa_column_kwargs={"server_default": func.now()},
            sa_type=DateTime(timezone=True),
        ),
    ] = None
    updated_at: Annotated[
        datetime | None,
        SkipValidation,  # allows NOW() as default value
        Field(
            default_factory=lambda: "NOW()",  # func.now() is not always serialized correctly
            nullable=False,
            sa_column_kwargs={
                "onupdate": func.now(),
                "server_default": func.now(),
            },
            sa_type=DateTime(timezone=True),
        ),
    ] = None

    # Option 7: https://github.com/fastapi/sqlmodel/issues/52#issuecomment-3124241267
    def __init__(self, **kwargs):
        cls = self.__class__
        is_table_model = getattr(cls, "__table__", None) is not None
        # If it's a table model (table=True), validate the kwargs before __init__()
        if is_table_model:
            # Find the parent non-table model to perform validation with
            base = next(
                base
                for base in cls.__bases__
                if issubclass(base, SQLModel) and getattr(base, "__table__", None) is None
            )

            # The following validates all non-relationship attributes
            validated = base.model_validate(kwargs).model_dump()

            # Combine validated attributes from the base model
            # with the relationship attributes from the table model.
            kwargs.update(validated)
        super().__init__(**kwargs)


class MediaItem(Model):
    buffer: Annotated[Any | None, Field(exclude=True)] = None
    key: Annotated[str | None, Field(min_length=6)] = None
    url: HttpUrl | None = None

    @model_validator(mode="after")
    def validate_model(self) -> Self:
        assert self.key or self.url, "key or url required"
        return self


class Media(Model):
    items: Annotated[list[MediaItem], Field(min_length=1)]


LocalizationItem = Annotated[str, Field(min_length=1)]


class Localization(Model):
    en: LocalizationItem
    fi: LocalizationItem
    sv: LocalizationItem


class TranslationItem(Model):
    content: str
    translated: bool | None = None


class Translation(Model):
    en: TranslationItem | None = None
    fi: TranslationItem | None = None
    sv: TranslationItem | None = None

    @model_validator(mode="after")
    def validate_model(self) -> Self:
        assert any(self.__class__.model_fields), "At least one language required"
        return self


class ShopToPricing(SQLModel, table=True):
    __tablename__ = "shops_to_pricings"
    __table_args__ = (UniqueConstraint("pricing_id", "shop_id"),)

    pricing_id: Annotated[str, Field(primary_key=True, foreign_key="pricings.id")]
    shop_id: Annotated[str, Field(primary_key=True, foreign_key="shops.id")]


class CategoryBase(SQLModel):
    id: Annotated[str | None, Field(default_factory=get_id, primary_key=True)] = None
    id_external: Annotated[str, Field(index=True, unique=True)]
    title: Annotated[Localization, Field(sa_type=JSON(Localization))]


class Category(CategoryBase, table=True):
    __tablename__ = "categories"

    products: list["Product"] = Relationship(back_populates="category")


class PricingBase(SQLModel):
    id: Annotated[str | None, Field(default_factory=get_id, primary_key=True)] = None
    id_external: Annotated[str, Field(index=True, regex=RE_ID_EXTERNAL)]
    price: Annotated[Decimal, Field(decimal_places=2, ge=0)]
    price_original: Annotated[Decimal | None, Field(decimal_places=2, ge=0)] = None
    price_per_unit: Annotated[Decimal | None, Field(decimal_places=2, ge=0)] = None
    unit: Annotated[Unit, Field(sa_type=UnitEnum)]
    units: Annotated[int | None, Field(ge=1)] = None
    units_per_customer: Annotated[int | None, Field(ge=1)] = None
    unit_price: Annotated[Decimal | None, Field(decimal_places=2, ge=0)]
    unit_price_max: Annotated[Decimal | None, Field(decimal_places=2, ge=1)] = None
    unit_price_measure: Annotated[Unit, Field(sa_type=UnitEnum)]
    discount: Annotated[Decimal | None, Field(decimal_places=2, ge=0)] = None
    discount_max: Annotated[Decimal | None, Field(decimal_places=2, ge=0)] = None
    discount_percent: Annotated[int | None, Field(ge=0, le=100)] = None
    discount_percent_max: Annotated[int | None, Field(ge=0, le=100)] = None
    chain: Annotated[Chain, Field(sa_type=ChainEnum)]
    url_external: Annotated[HttpUrl, Field(sa_type=SQLType)]
    valid_from: Annotated[
        datetime,
        Field(
            sa_type=DateTime(timezone=True),
            index=True,
        ),
    ]
    valid_to: Annotated[
        datetime,
        Field(
            sa_type=DateTime(timezone=True),
            index=True,
        ),
    ]

    product_id: Annotated[str, Field(foreign_key="products.id")]

    @model_validator(mode="after")
    def calculate_fields(self):
        if self.price_original:
            if self.price_original < self.price:
                raise ValidationError("price can not be greater than price_original")

            if self.discount is None:
                self.discount = self.price_original - self.price
            if self.discount_percent is None:
                self.discount_percent = round(self.discount / self.price_original * 100)

        if self.price_per_unit is None and self.units is not None and self.units > 1:
            self.price_per_unit = self.price / self.units

        return self


class Pricing(PricingBase, table=True):
    """
    Pricing model representing product pricing information with various discount constraints.

    This SQLAlchemy ORM model stores pricing data for products, including original prices,
    discounted prices, and percentage-based discounts with strict validation rules.

    Attributes:
        product (Product): Relationship to the Product model that this pricing is associated with.
            Uses back_populates to maintain bidirectional relationship with Product.pricings.
        
        shops (list[Shop]): Many-to-many relationship with Shop model through ShopToPricing
            junction table. Allows a pricing to be associated with multiple shops and vice versa.

    Constraints:
        discount_ge_0: Ensures discount value is non-negative (>= 0).
        
        discount_max_ge_0: Ensures maximum discount value is non-negative (>= 0).
        
        discount_lt_discount_max: Ensures discount is strictly less than discount_max,
            maintaining logical constraint between discount and its maximum value.
        
        discount_percent_0_100: Ensures discount percentage is within valid range [0, 100].
        
        discount_percent_max_0_100: Ensures maximum discount percentage is within valid range [0, 100].
        
        price_le_price_original: Ensures final price does not exceed original price,
            maintaining logical relationship between discounted and original pricing.
    """
    __tablename__ = "pricings"
    __table_args__ = (
        CheckConstraint("discount >= 0", name="discount_ge_0"),
        CheckConstraint("discount_max >= 0", name="discount_max_ge_0"),
        CheckConstraint("discount < discount_max", name="discount_lt_discount_max"),
        CheckConstraint("discount_percent BETWEEN 0 AND 100", name="discount_percent_0_100"),
        CheckConstraint(
            "discount_percent_max BETWEEN 0 AND 100", name="discount_percent_max_0_100"
        ),
        CheckConstraint("price <= price_original", "price_le_price_original"),
    )

    product: "Product" = Relationship(back_populates="pricings")
    shops: list["Shop"] = Relationship(back_populates="pricings", link_model=ShopToPricing)


class ProductBase(SQLModel):
    id: Annotated[str | None, Field(default_factory=get_id, primary_key=True)] = None
    id_external: Annotated[str, Field(index=True, regex=r"^[a-zA-Z0-9_-]+$")]
    gtin: Annotated[
        int | None,
        Field(gt=0, lt=1_000_000_000_000_00, index=True, sa_type=BigInteger, unique=True),
    ] = None
    title: Annotated[Translation, Field(sa_type=JSON(Translation))]
    description: Annotated[Translation | None, Field(sa_type=JSON(Translation))] = None
    media: Annotated[
        Media | None,
        Field(
            sa_type=JSON(Media),
        ),
    ] = None
    source: Annotated[Chain, Field(sa_type=ChainEnum)]
    approximate: bool | None = None
    size: Annotated[Decimal | None, Field(decimal_places=2, gt=0)] = None
    size_max: Annotated[Decimal | None, Field(decimal_places=2, gt=0)] = None
    unit: Annotated[Unit, Field(sa_type=UnitEnum)]

    category_id: Annotated[str | None, Field(foreign_key="categories.id", nullable=False)] = None

    @model_validator(mode="after")
    def validate_gtin_and_id_external(self) -> Self:
        if self.gtin:
            self.__dict__["id_external"] = str(self.gtin)
        return self


class Product(ProductBase, table=True):
    __tablename__ = "products"
    __table_args__ = (
        CheckConstraint("size > 0", name="size_gt_0"),
        CheckConstraint("size_max > 0", name="size_max_gt_0"),
        CheckConstraint("size < size_max", name="size_lt_size_max"),
        CheckConstraint("gtin < 100000000000000 AND gtin > 0", name="gtin_le_14_digits"),
        UniqueConstraint("id_external", "source"),
    )

    category: "Category" = Relationship(back_populates="products")
    pricings: list["Pricing"] = Relationship(back_populates="product")


class ShopBase(SQLModel):
    id: Annotated[str | None, Field(default_factory=get_id, primary_key=True)] = None
    id_external: Annotated[str, Field(index=True, regex=RE_ID_EXTERNAL)]
    title: str
    brand: Annotated[Brand, Field(sa_type=BrandEnum)]
    locality: str
    # https://github.com/geoalchemy/geoalchemy2/issues/137
    location: Annotated[
        Point,
        Field(
            sa_type=GeometryPoint(geometry_type="POINT"),
        ),
    ]


class Shop(ShopBase, table=True):
    __tablename__ = "shops"
    __table_args__ = (UniqueConstraint("id_external", "brand"),)

    pricings: list["Pricing"] = Relationship(back_populates="shops", link_model=ShopToPricing)
