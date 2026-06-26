from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
import json
import re
import unicodedata
from urllib.parse import quote

IN_STOCK_STATUS = "Còn hàng"

QUERY_STOP_WORDS = {
    "a",
    "an",
    "and",
    "anh",
    "ban",
    "buy",
    "can",
    "chi",
    "cho",
    "co",
    "do",
    "does",
    "em",
    "for",
    "have",
    "has",
    "hello",
    "hi",
    "i",
    "im",
    "m",
    "me",
    "minh",
    "mua",
    "muon",
    "my",
    "need",
    "please",
    "purchase",
    "shop",
    "the",
    "tim",
    "to",
    "toi",
    "tui",
    "van",
    "want",
    "wanted",
    "wanna",
    "would",
    "xem",
    "you",
}

PRODUCT_CATEGORY_PHRASES = (
    (("noi com", "rice cooker", "electric rice cooker"), "noi com"),
    (("lo vi song", "microwave", "microwave oven"), "lo vi song"),
    (("may xay sinh to", "may xay", "blender", "food blender"), "may xay sinh to"),
    (("may ep", "juicer", "juice extractor"), "may ep"),
    (("may hut bui", "hut bui", "vacuum cleaner", "vacuum"), "may hut bui"),
    (("quat", "electric fan", "ceiling fan", "standing fan", "fan"), "quat"),
)


def normalize_text(text: str | None) -> str:
    value = unicodedata.normalize("NFKD", str(text or ""))
    value = "".join(char for char in value if not unicodedata.combining(char))
    value = value.lower()
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def tokenize(text: str | None) -> list[str]:
    normalized = normalize_text(text)
    return [token for token in normalized.split() if token]


def _contains_phrase(text: str, phrase: str) -> bool:
    return bool(re.search(rf"(?<![a-z0-9]){re.escape(phrase)}(?![a-z0-9])", text))


def canonical_category_query(text: str | None) -> str:
    normalized = normalize_text(text)
    if not normalized:
        return ""

    matches: list[str] = []
    for phrases, canonical in PRODUCT_CATEGORY_PHRASES:
        if any(_contains_phrase(normalized, phrase) for phrase in phrases):
            matches.append(canonical)

    return " ".join(dict.fromkeys(matches))


def meaningful_query_tokens(text: str | None) -> list[str]:
    category_query = canonical_category_query(text)
    source = category_query or normalize_text(text)
    return [token for token in tokenize(source) if token not in QUERY_STOP_WORDS]


def format_vnd(value: int | float | str | None) -> str:
    try:
        number = int(float(value or 0))
    except (TypeError, ValueError):
        number = 0
    return f"{number:,}".replace(",", ".") + "đ"


def resolve_image_url(image_path: str | None, public_base_url: str) -> str | None:
    if not image_path:
        return None
    if re.match(r"^https?://", image_path):
        return image_path
    normalized = str(image_path).replace("\\", "/").lstrip("/")
    if normalized.startswith("images/"):
        normalized = normalized.removeprefix("images/")
    return f"{public_base_url.rstrip('/')}/static/products/{quote(normalized)}"


def _as_int(value, default: int = 0) -> int:
    try:
        if value is None or value == "":
            return default
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _as_float(value, default: float = 0.0) -> float:
    try:
        if value is None or value == "":
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


@dataclass
class ProductRecord:
    productCode: str
    name: str
    imageUrl: str | None = None
    quantity: int = 0
    status: str = ""
    description: str = ""
    price: int = 0
    discountPercent: float = 0
    finalPrice: int | None = None
    brand: str = ""
    warranty: str = ""
    dimensions: str = ""
    color: str = ""
    source: str = ""
    productUrl: str | None = None

    @classmethod
    def from_payload(cls, payload: dict, public_base_url: str = "") -> "ProductRecord":
        image_url = payload.get("imageUrl") or payload.get("image_url") or payload.get("image_path")
        if image_url and public_base_url:
            image_url = resolve_image_url(image_url, public_base_url)
        return cls(
            productCode=str(payload.get("productCode") or payload.get("Mã sản phẩm") or payload.get("product_id") or ""),
            name=str(payload.get("name") or payload.get("Tên sản phẩm") or payload.get("product_name") or ""),
            imageUrl=image_url,
            quantity=_as_int(payload.get("quantity", payload.get("Số lượng", 0))),
            status=str(payload.get("status") or payload.get("Trạng thái") or ""),
            description=str(payload.get("description") or payload.get("Mô tả") or ""),
            price=_as_int(payload.get("price", payload.get("Giá", 0))),
            discountPercent=_as_float(payload.get("discountPercent", payload.get("Giảm giá (%)", 0))),
            finalPrice=_as_int(payload.get("finalPrice", payload.get("Giá sau giảm", 0))) or None,
            brand=str(payload.get("brand") or payload.get("Thương hiệu") or ""),
            warranty=str(payload.get("warranty") or payload.get("Hạn bảo hành") or ""),
            dimensions=str(payload.get("dimensions") or payload.get("Kích thước") or ""),
            color=str(payload.get("color") or payload.get("Màu sắc") or ""),
            source=str(payload.get("source") or payload.get("Nguồn") or ""),
            productUrl=payload.get("productUrl") or payload.get("URL sản phẩm"),
        )

    def to_dict(self) -> dict:
        return asdict(self)

    def to_retrieved_product(self) -> dict:
        return {
            "productCode": self.productCode,
            "name": self.name,
            "price": self.price,
            "finalPrice": self.finalPrice or self.price,
            "imageUrl": self.imageUrl,
            "status": self.status,
            "productUrl": self.productUrl,
        }


@dataclass
class SearchHit:
    product: ProductRecord
    score: float


class ProductKB:
    def __init__(
        self,
        store_path: str | Path = "data/products_kb.json",
        seed_chunks_path: str | Path = "data/chunks.json",
        public_base_url: str = "http://127.0.0.1:8000",
    ) -> None:
        self.store_path = Path(store_path)
        self.seed_chunks_path = Path(seed_chunks_path)
        self.public_base_url = public_base_url
        self.products: list[ProductRecord] = []
        self._load()

    def _load(self) -> None:
        if self.store_path.exists():
            try:
                data = json.loads(self.store_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                data = []
            if isinstance(data, dict):
                data = data.get("products", [])
            self.products = [ProductRecord.from_payload(item, self.public_base_url) for item in data if isinstance(item, dict)]
            return

        if self.seed_chunks_path.exists():
            self.products = self._products_from_chunks(self.seed_chunks_path)

    def _products_from_chunks(self, path: Path) -> list[ProductRecord]:
        try:
            chunks = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return []
        products: list[ProductRecord] = []
        seen: set[str] = set()
        for chunk in chunks if isinstance(chunks, list) else []:
            metadata = chunk.get("metadata", {}) if isinstance(chunk, dict) else {}
            if not isinstance(metadata, dict):
                continue
            columns = metadata.get("columns") or {}
            payload = {**columns, **metadata}
            code = str(payload.get("product_id") or payload.get("Mã sản phẩm") or "")
            if not code or code in seen:
                continue
            seen.add(code)
            products.append(ProductRecord.from_payload(payload, self.public_base_url))
        return products

    def _save(self) -> None:
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        self.store_path.write_text(
            json.dumps([product.to_dict() for product in self.products], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def sync_full(self, products: list[dict], source: str = "product_crm") -> dict:
        indexed: list[ProductRecord] = []
        failed = 0
        for payload in products:
            try:
                record = ProductRecord.from_payload({**payload, "source": payload.get("source") or source}, self.public_base_url)
                if not record.productCode or not record.name:
                    failed += 1
                    continue
                indexed.append(record)
            except Exception:
                failed += 1
        self.products = indexed
        self._save()
        return {
            "received": len(products),
            "indexed": len(indexed),
            "failed": failed,
            "indexName": "products",
            "embeddingModel": "local-keyword-search-v1",
        }

    def search(self, query: str, limit: int = 4) -> list[SearchHit]:
        ordered_query_tokens = meaningful_query_tokens(query)
        query_token_set = set(ordered_query_tokens)
        query_text = " ".join(ordered_query_tokens)
        if not query_token_set and not query_text:
            return []

        hits: list[SearchHit] = []
        for product in self.products:
            fields = " ".join(
                str(value or "")
                for value in (
                    product.productCode,
                    product.name,
                    product.brand,
                    product.description,
                    product.status,
                    product.warranty,
                    product.color,
                )
            )
            blob = normalize_text(fields)
            blob_tokens = set(tokenize(blob))
            if not blob:
                continue

            score = 0.0
            if query_text and query_text in blob:
                score += 8.0
            overlap = query_token_set.intersection(blob_tokens)
            score += len(overlap) * 2.0
            for token in query_token_set:
                if len(token) >= 3 and token in blob:
                    score += 0.5
            if score <= 0:
                continue
            if product.status == IN_STOCK_STATUS:
                score += 0.25
            hits.append(SearchHit(product=product, score=score))

        hits.sort(key=lambda hit: (hit.score, hit.product.status == IN_STOCK_STATUS, hit.product.quantity), reverse=True)
        return hits[: max(1, limit)]

    def confidence_for_hits(self, hits: list[SearchHit]) -> float:
        if not hits:
            return 0.0
        score = hits[0].score
        if score >= 8:
            return 0.9
        if score >= 4:
            return 0.78
        if score >= 2:
            return 0.68
        return 0.55
