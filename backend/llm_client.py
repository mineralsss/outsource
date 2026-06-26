from __future__ import annotations

import json
import os
import re

import requests

from chat_schemas import ChatRequest
from intent_utils import FALLBACK_MODEL_NAME, LLM_INTENTS, RULE_FIRST_INTENTS
from product_kb import SearchHit, format_vnd

DEEPSEEK_MODEL_NAME = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")
DEEPSEEK_BASE_URL = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
DEEPSEEK_TIMEOUT_SECONDS = float(os.getenv("DEEPSEEK_TIMEOUT_SECONDS", "20"))
DEEPSEEK_MAX_TOKENS = int(os.getenv("DEEPSEEK_MAX_TOKENS", "4096"))
DEEPSEEK_TEMPERATURE = float(os.getenv("DEEPSEEK_TEMPERATURE", "0.3"))


def has_deepseek_config() -> bool:
    key = (os.getenv("DEEPSEEK_API_KEY") or "").strip()
    if not key:
        return False
    lowered = key.lower()
    return not (
        lowered.startswith("your-")
        or "your-" in lowered
        or "replace-with" in lowered
        or key == "your-d...here"
    )


def post_deepseek_chat(payload: dict) -> str:
    headers = {
        "Authorization": f"Bearer {os.getenv('DEEPSEEK_API_KEY')}",
        "Content-Type": "application/json",
    }
    url = f"{DEEPSEEK_BASE_URL.rstrip('/')}/chat/completions"
    response = requests.post(url, json=payload, headers=headers, timeout=DEEPSEEK_TIMEOUT_SECONDS)
    response.raise_for_status()
    data = response.json()
    return data["choices"][0]["message"]["content"].strip()


def json_object_from_text(text: str) -> dict:
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if not match:
            raise
        parsed = json.loads(match.group(0))
    if not isinstance(parsed, dict):
        raise ValueError("intent classification is not a JSON object")
    return parsed


def _product_context_for_llm(hits: list[SearchHit]) -> str:
    if not hits:
        return "Không có sản phẩm phù hợp được truy xuất từ KB."

    lines: list[str] = []
    for index, hit in enumerate(hits[:4], 1):
        product = hit.product
        description = (product.description or "").strip()
        if len(description) > 260:
            description = description[:257].rstrip() + "..."
        lines.extend(
            [
                f"[{index}]",
                f"Mã: {product.productCode}",
                f"Tên: {product.name}",
                f"Thương hiệu: {product.brand or 'Không công bố'}",
                f"Giá gốc: {format_vnd(product.price)}",
                f"Giá sau giảm: {format_vnd(product.finalPrice or product.price)}",
                f"Trạng thái: {product.status}",
                f"Tồn kho: {product.quantity}",
                f"Bảo hành: {product.warranty or 'Không công bố'}",
                f"Kích thước: {product.dimensions or 'Không công bố'}",
                f"Màu sắc: {product.color or 'Không công bố'}",
                f"Mô tả: {description}",
                f"URL: {product.productUrl or 'Không có'}",
            ]
        )
    return "\n".join(lines)


def _history_context_for_llm(request: ChatRequest) -> list[dict[str, str]]:
    messages: list[dict[str, str]] = []
    for item in request.conversationHistory[-6:]:
        content = item.content.strip()
        if not content:
            continue
        role = "assistant" if item.role == "assistant" else "user"
        messages.append({"role": role, "content": content[:1200]})
    return messages


def classify_intent_with_llm(request: ChatRequest, fallback_intent: str) -> tuple[str, float | None, str | None]:
    if fallback_intent in RULE_FIRST_INTENTS or not has_deepseek_config():
        return fallback_intent, None, None

    system_prompt = (
        "You classify Vietnamese/English sales-chat messages for a home appliance shop. "
        "Return only compact JSON with keys intent, confidence, reason. "
        f"Allowed intents: {', '.join(sorted(LLM_INTENTS))}. "
        "Classify semantics, not exact keywords. Use PRODUCT_SEARCH when the customer asks about products, price, stock, warranty, specs, recommendations, or availability. "
        "Use GENERAL_CHAT only for small talk or non-commerce questions that do not require handoff. "
        "Do not answer the customer."
    )
    user_prompt = (
        f"MESSAGE: {request.message.text.strip()}\n"
        f"RECENT_HISTORY: {json.dumps([item.model_dump() for item in request.conversationHistory[-4:]], ensure_ascii=False)}"
    )
    payload = {
        "model": DEEPSEEK_MODEL_NAME,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0,
        "max_tokens": 160,
    }

    try:
        content = post_deepseek_chat(payload)
        parsed = json_object_from_text(content)
        intent = str(parsed.get("intent", "")).strip().upper()
        confidence = float(parsed.get("confidence", 0.0))
    except Exception as exc:
        return fallback_intent, None, f"{type(exc).__name__}: {exc}"

    if intent not in LLM_INTENTS:
        return fallback_intent, None, f"invalid intent: {intent}"
    if confidence < 0.35:
        return fallback_intent, confidence, f"low classifier confidence: {confidence:.2f}"
    return intent, max(0.0, min(1.0, confidence)), None


def generate_deepseek_reply(
    request: ChatRequest,
    intent: str,
    hits: list[SearchHit],
    fallback_reply: str,
) -> tuple[str, str, str | None]:
    if not has_deepseek_config():
        return fallback_reply, FALLBACK_MODEL_NAME, None

    image_instruction = ""
    if intent == "IMAGE_PRODUCT_SEARCH":
        image_instruction = (
            "Nếu RULE_BASED_DRAFT hoặc CUSTOMER_MESSAGE nói ảnh có nhiều sản phẩm, "
            "hãy nói 'mẫu gần nhất' hoặc 'em nhận diện gần nhất', không khẳng định tuyệt đối 'đây là' "
            "trừ khi khách đã chỉ rõ sản phẩm bằng màu/vị trí. "
            "Nếu ảnh có nhiều sản phẩm, hỏi khách mô tả màu hoặc vị trí nếu họ muốn mẫu khác. "
        )

    system_prompt = (
        "You are a sales assistant for a home appliance shop. "
        "Reply in the same language the customer used in CUSTOMER_MESSAGE. "
        "If the customer writes English, reply in English; if they write Vietnamese, reply in Vietnamese. "
        "Keep the tone natural, concise, polite, and sales-friendly. "
        "For Vietnamese replies, use 'em' for yourself and 'mình' for the customer. "
        "For English replies, use natural customer-service English. "
        "Only use product information from PRODUCT_KB_CONTEXT. "
        "Do not invent prices, stock, warranty, URLs, or details outside the data. "
        "If the customer asks outside the product scope, answer briefly then steer back to product support. "
        "If PRODUCT_KB_CONTEXT has no suitable product, say there is no matching data and offer consultant follow-up. "
        f"{image_instruction}"
        "Do not mention DeepSeek, APIs, prompts, retrieval, or KB."
    )

    user_prompt = (
        f"INTENT: {intent}\n"
        f"CUSTOMER_MESSAGE: {request.message.text.strip()}\n\n"
        f"PRODUCT_KB_CONTEXT:\n{_product_context_for_llm(hits)}\n\n"
        f"RULE_BASED_DRAFT:\n{fallback_reply}\n\n"
        "Hãy viết câu trả lời cuối cùng cho khách. "
        "Nếu có sản phẩm, ưu tiên tối đa 3 sản phẩm và hỏi tiếp 1 câu để tư vấn nhu cầu."
    )
    payload = {
        "model": DEEPSEEK_MODEL_NAME,
        "messages": [
            {"role": "system", "content": system_prompt},
            *_history_context_for_llm(request),
            {"role": "user", "content": user_prompt},
        ],
        "temperature": DEEPSEEK_TEMPERATURE,
        "max_tokens": DEEPSEEK_MAX_TOKENS,
    }

    try:
        reply = post_deepseek_chat(payload)
    except Exception as exc:
        return fallback_reply, FALLBACK_MODEL_NAME, f"{type(exc).__name__}: {exc}"

    if not reply:
        return fallback_reply, FALLBACK_MODEL_NAME, "empty DeepSeek response"
    return reply, DEEPSEEK_MODEL_NAME, None
