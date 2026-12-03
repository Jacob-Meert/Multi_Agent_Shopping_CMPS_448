"""The live-store search vocabulary in shop_keywords.txt: category words, colors, and genders."""

from dataclasses import dataclass
from pathlib import Path

PATH = Path(__file__).with_name("shop_keywords.txt")


@dataclass(frozen=True)
class Vocabulary:
    categories: dict[str, str]  # word -> Shopify category ID
    colors: tuple[str, ...]
    genders: tuple[str, ...]

    def category_id(self, category: str) -> str | None:
        name = category.strip().lower()
        return next((self.categories[form] for form in (name, name.removesuffix("s"), name.removesuffix("es"))
                     if form in self.categories), None)

    def narrows(self, store_category: str, category: str) -> bool:
        """True when store_category is the same as category or inside it, e.g. t-shirt inside shirt."""
        narrow, broad = self.category_id(store_category), self.category_id(category)
        return narrow is not None and (broad is None or narrow == broad or narrow.startswith(broad + "-"))

    @staticmethod
    def _pick(values: list[str], allowed: tuple[str, ...]) -> tuple[str, ...]:
        known = {value.lower(): value for value in allowed}
        return tuple(dict.fromkeys(known[value.strip().lower()] for value in values if value.strip().lower() in known))

    def colors_from(self, values: list[str]) -> tuple[str, ...]:
        return self._pick(values, self.colors)

    def genders_from(self, values: list[str]) -> tuple[str, ...]:
        return self._pick(values, self.genders)

    def prompt_text(self) -> str:
        return (f"Store categories: {', '.join(self.categories)}.\n"
                f"Store colors: {', '.join(self.colors)}.\n"
                f"Store genders: {', '.join(self.genders)}.")


def load(path: Path = PATH) -> Vocabulary:
    sections: dict[str, list[str]] = {}
    section = None
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            section = sections.setdefault(line[1:-1], [])
        elif section is None:
            raise ValueError(f"{path.name}: {line!r} is outside a section.")
        else:
            section.append(line)
    categories = {}
    for line in sections.get("categories", []):
        word, _, category = (part.strip() for part in line.partition("="))
        if not word or not category:
            raise ValueError(f"{path.name}: category line {line!r} needs 'word = ID'.")
        categories[word.lower()] = category
    return Vocabulary(categories, tuple(sections.get("colors", [])), tuple(sections.get("genders", [])))


VOCABULARY = load()
