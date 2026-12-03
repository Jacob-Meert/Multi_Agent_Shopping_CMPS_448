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
    """What the Curator has learned from the chat. None means the user has not said."""

    categories: dict[Category, Annotated[int, Field(gt=0, strict=True)]] = Field(default_factory=dict)
    budget: Money | None = None
    size: LetterSize | None = None
    request: str = ""  # specifics in the user's words, for the Shopper's query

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
        return ShoppingConstraints(categories=self.categories, budget=self.budget, size=self.size,
                                   request=self.request)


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
    selected: dict[str, str] = Field(default_factory=dict)  # the exact options that would be bought
    seller_domain: str = ""


class StyleReference(Record):
    """A clothing image as text. The URL is only for display; agents read the description."""

    image_url: str
    description: Name


class StyleProfile(Record):
    taste_profile: Name
    liked: list[StyleReference] = Field(default_factory=list)


class InspirationImage(Record):
    image_url: Name
    source_url: Name
    thumbnail_url: str = ""  # used when the site blocks the full image
    caption: str = ""
    summary: str = ""  # written by the Curator when it views the image
    description: str = ""


class Proposal(Record):
    product: Product
    rationale: Name
    appearance: str = ""  # from the single view of the product photo


class CriticDecision(Record):
    approved: bool
    reason: Name


class Appeal(Record):
    product_id: Name
    argument: Name


class CartItem(Record):
    product: Product
    size: LetterSize | None
    appearance: str = ""


class Message(Record):
    role: Literal["user", "curator", "tool"]
    text: Name


class UserMessage(Record):
    """One user turn. The UI may attach photos X'd off the board or cart removals to the chat text."""

    text: str = ""
    removed_images: list[Name] = Field(default_factory=list)  # image URLs
    removed_ids: list[Name] = Field(default_factory=list)
    style_confirmed: bool = False  # the Go shopping button

    @model_validator(mode="after")
    def require_content(self) -> "UserMessage":
        if not (self.text.strip() or self.removed_images or self.removed_ids or self.style_confirmed):
            raise ValueError("Send a message, or remove a photo or cart item.")
        return self


# The Curator picks exactly one action per step. Each type is a node in graph.py.
class Reply(Record):
    type: Literal["reply"]


class SearchInspiration(Record):
    type: Literal["search_inspiration"]
    query: Name


class RemoveImages(Record):
    type: Literal["remove_images"]
    numbers: list[Annotated[int, Field(ge=1)]] = Field(min_length=1)  # positions on the board


class UpdateProfile(Record):
    type: Literal["update_profile"]
    note: Name


class RemoveItems(Record):
    type: Literal["remove_items"]
    product_ids: list[Name] = Field(min_length=1)


class ItemRequest(Record):
    category: Category
    count: Annotated[int, Field(gt=0)]


class Shop(Record):
    type: Literal["shop"]
    # Items to find in addition to the cart. None continues the outstanding request.
    items: list[ItemRequest] | None = None
    request: str = ""  # specifics such as "black oversized hoodie, no logo"
    budget: Money | None = None  # the user's total for the whole cart; None keeps the current budget
    size: LetterSize | None = None


class SetConstraints(Record):
    """Record a total budget or letter size the user stated, without shopping."""
    type: Literal["set_constraints"]
    budget: Money | None = None  # the total for the whole cart
    size: LetterSize | None = None

    @model_validator(mode="after")
    def require_a_value(self) -> "SetConstraints":
        if self.budget is None and self.size is None:
            raise ValueError("Give a budget, a size, or both.")
        return self


class Purchase(Record):
    type: Literal["purchase"]


class Finish(Record):
    type: Literal["finish"]


CuratorAction = (Reply | SearchInspiration | RemoveImages | UpdateProfile | RemoveItems | SetConstraints | Shop
                  | Purchase | Finish)


class CuratorTurn(Record):
    message: str = ""
    action: CuratorAction


class Verification(Record):
    product: Product | None = None
    can_add: bool


class RetailerCart(Record):
    id: Name
    retailer: Name
    items: list[CartItem]
    simulated: bool
    checkout_url: str = ""  # the store's page where the user reviews and pays
    warnings: list[str] = Field(default_factory=list)


class CheckoutResult(Record):
    retailer_carts: dict[str, RetailerCart] = Field(default_factory=dict)
    checkout_links: dict[str, str] = Field(default_factory=dict)
    unavailable_retailers: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)  # merchant notices the user must see
    simulated: bool


class Interaction(Record):
    sender: str
    recipient: str
    event: str
    product_id: str | None = None
    detail: str | None = None
    product: Product | None = None
