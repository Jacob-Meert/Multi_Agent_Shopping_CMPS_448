import re
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints
from pydantic import field_validator, model_validator


def normalize_size(value: str) -> str:
    size = value.strip().upper()
    if not re.fullmatch(r"(?:(?:[2-9]|[1-9][0-9]+)X[SL]|X*[SL]|M|OS|OSFA)", size):
        raise ValueError("Use a letter size such as S, M, XL, or 2XL.")
    return size


Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Category = Annotated[str, StringConstraints(strip_whitespace=True, to_lower=True, min_length=1)]
LetterSize = Annotated[str, AfterValidator(normalize_size)]
Money = Annotated[Decimal, Field(ge=0, decimal_places=2, allow_inf_nan=False)]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ShoppingConstraints(Record):
    categories: dict[Category, Annotated[int, Field(gt=0, strict=True)]] = Field(min_length=1)
    budget: Money
    size: LetterSize

    @field_validator("categories", mode="before")
    @classmethod
    def reject_duplicate_categories(cls, value: object) -> object:
        if isinstance(value, dict):
            names = [key.strip().lower() for key in value if isinstance(key, str)]
            if len(set(names)) != len(names):
                raise ValueError("Category names must be unique.")
        return value


class UserInput(ShoppingConstraints):
    inspiration_images: list[Name] = Field(default_factory=list)
    inspiration_text: Name | None = None

    @model_validator(mode="after")
    def require_inspiration(self) -> "UserInput":
        if not self.inspiration_images and not self.inspiration_text:
            raise ValueError("Provide inspiration photos, a style description, or both.")
        return self

    def constraints(self) -> ShoppingConstraints:
        return ShoppingConstraints(categories=self.categories, budget=self.budget, size=self.size)


class Product(Record):
    id: Name
    name: Name
    description: str
    category: Category
    price: Money
    sizes: list[LetterSize]
    image_urls: list[Name] = Field(default_factory=list)
    product_url: Name
    retailer: Name


class StyleProfile(Record):
    taste_profile: Name
    positive_images: list[Name] = Field(default_factory=list)
    negative_images: list[Name] = Field(default_factory=list)


class InspirationImage(Record):
    image_url: Name
    source_url: Name
    description: str = ""


class ImageFeedback(Record):
    image_url: Name
    approved: bool
    reason: str = ""


class StyleFeedback(Record):
    ratings: list[ImageFeedback]
    confirmed: bool


class Proposal(Record):
    product: Product
    rationale: Name


class CriticDecision(Record):
    approved: bool
    reason: Name


class Appeal(Record):
    product_id: Name
    argument: Name


class CartItem(Record):
    product: Product
    size: LetterSize


class CartReview(Record):
    removed_ids: set[Name]


class UserDecision(Record):
    action: Literal["purchase", "redo_style", "shop_again"]


class ExtendShopping(Record):
    extend: bool


class Verification(Record):
    product: Product | None = None
    can_add: bool


class RetailerCart(Record):
    id: Name
    retailer: Name
    items: list[CartItem]
    simulated: bool


class CheckoutResult(Record):
    retailer_carts: dict[str, RetailerCart] = Field(default_factory=dict)
    checkout_links: dict[str, str] = Field(default_factory=dict)
    unavailable_retailers: list[str] = Field(default_factory=list)
    simulated: bool


class Interaction(Record):
    sender: str
    recipient: str
    event: str
    product_id: str | None = None
    detail: str | None = None
    product: Product | None = None
