from langchain_core.tools import tool
from image_search import ProductImageSearcher
from product_kb import IN_STOCK_STATUS, ProductKB, format_vnd
from pathlib import Path
import json
import os
import re


# Lazy-loaded singleton so the tool doesn't pay the pHash cost on every import
_image_searcher: "ProductImageSearcher | None" = None
_product_kb: "ProductKB | None" = None


def _get_product_kb() -> ProductKB:
    global _product_kb
    if _product_kb is None:
        _product_kb = ProductKB(
            store_path=os.getenv("PRODUCT_KB_JSON", "data/products_kb.json"),
            seed_chunks_path=os.getenv("PRODUCT_CHUNKS_JSON", "data/chunks.json"),
            public_base_url=os.getenv("AI_PUBLIC_BASE_URL", "http://127.0.0.1:8000"),
        )
    return _product_kb


@tool
def search_products(query: str, limit: int = 5) -> str:
    """
    Tìm sản phẩm gia dụng trong knowledge base của shop.

    Tham số:
    query: nhu cầu hoặc từ khóa của khách, ví dụ "nồi cơm Toshiba", "máy hút bụi"
    limit: số sản phẩm tối đa cần trả về, mặc định 5

    Trả về danh sách sản phẩm có mã, tên, giá sau giảm, giá gốc, trạng thái,
    tồn kho, thương hiệu, mô tả ngắn, URL sản phẩm và URL ảnh nếu có.
    """
    kb = _get_product_kb()
    hits = kb.search(query, limit=max(1, min(limit, 8)))
    if not hits:
        return (
            "Không tìm thấy sản phẩm phù hợp trong dữ liệu hiện có. "
            "Hãy trả lời khách là shop chưa đủ thông tin và cần nhân viên kiểm tra thêm."
        )

    lines = []
    for index, hit in enumerate(hits, start=1):
        product = hit.product
        availability = (
            "Còn hàng"
            if product.status == IN_STOCK_STATUS
            else f"{product.status} (không được xác nhận là còn hàng)"
        )
        description = re.sub(r"\s+", " ", product.description).strip()
        if len(description) > 180:
            description = description[:177].rstrip() + "..."

        lines.extend(
            [
                f"{index}. {product.name}",
                f"   Mã: {product.productCode}",
                f"   Thương hiệu: {product.brand or 'Không công bố'}",
                f"   Giá sau giảm: {format_vnd(product.finalPrice or product.price)}",
                f"   Giá gốc: {format_vnd(product.price)}",
                f"   Trạng thái: {availability}; Tồn kho: {product.quantity}",
            ]
        )
        if description:
            lines.append(f"   Mô tả: {description}")
        if product.warranty:
            lines.append(f"   Bảo hành: {product.warranty}")
        if product.productUrl:
            lines.append(f"   URL sản phẩm: {product.productUrl}")
        if product.imageUrl:
            lines.append(f"   URL ảnh: {product.imageUrl}")

    return "\n".join(lines)

def _get_image_searcher() -> "ProductImageSearcher":
    global _image_searcher
    if _image_searcher is None:
        chunks_path = os.getenv(
            "PRODUCT_CHUNKS_JSON",
            str(Path(__file__).parent / "data" / "chunks.json"),
        )
        images_dir = os.getenv(
            "PRODUCT_IMAGES_DIR",
            str(Path(chunks_path).parent / "images"),
        )
        _image_searcher = ProductImageSearcher(
            chunks_json_path=chunks_path,
            images_base_dir=images_dir,
        )
    return _image_searcher


@tool
def identify_product_from_image(image_path: str, method: str = "auto") -> str:
    """
    Nhận diện sản phẩm từ hình ảnh.

    Tham số:
    image_path: đường dẫn tuyệt đối tới file ảnh (jpg/png/webp) đã được lưu trên server
    method: phương pháp nhận diện — "auto" (hybrid local + vision rerank nếu có key),
            "vision" (bắt buộc vision rerank), "local" (hybrid local), hoặc
            "phash" (alias cũ của local)

    Trả về thông tin sản phẩm được nhận diện gồm: Mã sản phẩm, Tên sản phẩm,
    Thương hiệu, Giá, Mô tả, mức độ tin cậy (high/medium/low) và danh sách
    top-3 sản phẩm gần nhất.

    Ví dụ: identify_product_from_image("/tmp/user_photo.jpg")
    """
    try:
        if not image_path or not Path(image_path).exists():
            return f"Lỗi: Không tìm thấy file ảnh tại đường dẫn '{image_path}'."

        searcher = _get_image_searcher()
        if not searcher.products:
            return "Lỗi: Chưa có dữ liệu sản phẩm. Hãy chạy python xlsx_ingest.py trước."

        result = searcher.identify(query_image_path=image_path, method=method, top_n=3)

        if result.match_state == "possible_match" and result.product_id:
            lines = [
                "Ảnh có vẻ gần nhất với một sản phẩm trong catalog, nhưng chưa đủ chắc chắn để xác nhận.",
                f"Mã gợi ý: {result.product_id}",
            ]
            if result.product_name:
                lines.append(f"Tên gợi ý: {result.product_name}")
            if result.brand:
                lines.append(f"Thương hiệu: {result.brand}")
            if result.price:
                lines.append(f"Giá: {result.price}đ")
            if result.description:
                lines.append(f"Lý do: {result.description[:200]}")
            lines.append(f"Trạng thái: {result.match_state}")
            lines.append(f"Độ tin cậy: {result.confidence} (score: {result.score:.0%}, method: {result.method})")
            if result.all_matches:
                lines.append("\nCác sản phẩm gần nhất:")
                for i, m in enumerate(result.all_matches[:3], 1):
                    score = m.get("score")
                    score_text = f"{score:.0%}" if isinstance(score, (int, float)) else "n/a"
                    lines.append(
                        f"  {i}. {m['product_id']} — {m['product_name'][:60]} "
                        f"(score: {score_text})"
                    )
            return "\n".join(lines)

        if not result.product_id:
            lines = [
                "Ảnh này chưa đủ rõ để xác định chính xác sản phẩm.",
                "Nếu là ảnh sản phẩm, mình có thể gửi thêm ảnh cận hơn để em kiểm tra lại.",
            ]
            if result.description:
                lines.append(f"Lý do: {result.description[:200]}")
            lines.append(f"Trạng thái: {result.match_state}")
            lines.append(f"Độ tin cậy: {result.confidence} (score: {result.score:.0%}, method: {result.method})")
            if result.all_matches:
                lines.append("\nCác sản phẩm gần nhất nhưng chưa đủ khớp:")
                for i, m in enumerate(result.all_matches[:3], 1):
                    score = m.get("score")
                    score_text = f"{score:.0%}" if isinstance(score, (int, float)) else "n/a"
                    lines.append(
                        f"  {i}. {m['product_id']} — {m['product_name'][:60]} "
                        f"(score: {score_text})"
                    )
            return "\n".join(lines)

        lines = [
            f"Sản phẩm nhận diện: {result.product_name}",
            f"Mã sản phẩm: {result.product_id}",
        ]
        if result.brand:
            lines.append(f"Thương hiệu: {result.brand}")
        if result.price:
            lines.append(f"Giá: {result.price}đ")
        if result.description:
            lines.append(f"Mô tả: {result.description[:200]}")
        lines.append(f"Trạng thái: {result.match_state}")
        lines.append(f"Độ tin cậy: {result.confidence} (score: {result.score:.0%}, method: {result.method})")

        if result.all_matches and len(result.all_matches) > 1:
            lines.append("\nCác sản phẩm gần giống:")
            for i, m in enumerate(result.all_matches[:3], 1):
                score = m.get("score")
                score_text = f"{score:.0%}" if isinstance(score, (int, float)) else "n/a"
                lines.append(
                    f"  {i}. {m['product_id']} — {m['product_name'][:60]} "
                    f"(score: {score_text})"
                )
        return "\n".join(lines)
    except Exception as e:
        return f"Lỗi khi nhận diện ảnh: {e}"
