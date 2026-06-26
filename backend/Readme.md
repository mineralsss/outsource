# SalesBot - Integrated_Chatbot

SalesBot là bot tư vấn bán hàng đồ gia dụng sử dụng LangGraph/DeepSeek cho chế độ console và FastAPI cho server tích hợp backend.

## Tính năng

- **Tư vấn sản phẩm gia dụng**: Tìm sản phẩm trong KB theo nhu cầu khách hỏi
- **Báo giá và trạng thái**: Ưu tiên giá sau giảm, trạng thái `Còn hàng`, tồn kho và metadata sản phẩm
- **Handoff bán hàng**: Nhận diện ý định đặt hàng, số điện thoại, khiếu nại, mặc cả và chuyển tư vấn viên
- **Nhận diện sản phẩm từ ảnh**: Dùng Gemini embeddings + Gemini Vision rerank, có chặn ảnh nhiều sản phẩm / collage / screenshot để tránh nhận diện nhầm

## Cài đặt

```bash
cd /home/minerals/Intergrated_Chatbot/backend
pip install -r requirements.txt
```

## Cấu hình môi trường

Tạo file `backend/.env` với nội dung:

```env
DEEPSEEK_API_KEY=your-deepseek-api-key-here
GEMINI_API_KEY=your-gemini-api-key-here
GEMINI_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai
GEMINI_VISION_MODEL=gemini-2.5-flash
GEMINI_EMBED_MODEL=gemini-embedding-2
GEMINI_EMBED_DIM=768
GEMINI_VISION_MAX_TOKENS=2048
GEMINI_VISION_HTTP_RETRIES=2
IMAGE_SEARCH_METHOD=vision
IMAGE_SEARCH_VISION_CANDIDATES=10
IMAGE_SEARCH_VISION_CATALOG_LIMIT=0
IMAGE_EMBED_THROTTLE_SECONDS=15
```

## Chế độ chạy

### AI Integration Server

Server REST tuân thủ `AI_INTEGRATION_CONTRACT.md`:

```bash
cd /home/minerals/Intergrated_Chatbot/backend
uvicorn ai_server:app --host 0.0.0.0 --port 8000
```

Endpoints:

- `GET /health`
- `POST /v1/kb/products/sync`
- `POST /v1/chat`
- `POST /v1/chat/image`

Biến môi trường chính:

```env
AI_API_KEY=shared-key-with-backend
AI_PUBLIC_BASE_URL=http://127.0.0.1:8000
PRODUCT_KB_JSON=data/products_kb.json
PRODUCT_CHUNKS_JSON=data/chunks.json
PRODUCT_IMAGES_DIR=data/images
IMAGE_SEARCH_METHOD=vision
IMAGE_SEARCH_VISION_CANDIDATES=10
IMAGE_SEARCH_VISION_CATALOG_LIMIT=0
```

After importing products, build or resume the product image embedding cache:

```bash
cd /home/minerals/Intergrated_Chatbot/backend
IMAGE_EMBED_THROTTLE_SECONDS=15 python build_image_embeddings.py
```

For large product catalogs, keep `IMAGE_SEARCH_VISION_CATALOG_LIMIT=0`. The backend embeds only the uploaded image at chat time, searches `data/image_embeddings.json` locally for `IMAGE_SEARCH_VISION_CANDIDATES` candidates, then Gemini Vision reranks only that shortlist. A separate scene-gate rejects collage/list/multi-product images before rerank. This keeps image API cost bounded as the catalog grows and reduces false positives on screenshot-style uploads.

### Chế độ Console (CLI)

```bash
cd /home/minerals/Intergrated_Chatbot/backend
python agent.py
```

Bot tư vấn bán hàng sẽ chạy trong terminal, bạn có thể nhập tin nhắn tương tác trực tiếp. Gõ `quit` để thoát.

## Cấu trúc dự án

```
Intergrated_Chatbot/
├── backend/
│   ├── agent.py              # LangGraph SalesBot console
│   ├── ai_server.py          # REST server theo AI_INTEGRATION_CONTRACT.md
│   ├── product_kb.py         # Product KB sync/search và contract field mapping
│   ├── tools.py              # Tools: search_products, identify_product_from_image và tools cũ
│   ├── image_search.py       # Product image search (Gemini Vision + pHash)
│   ├── build_image_embeddings.py # Build/resume product image vector cache
│   ├── xlsx_ingest.py        # Script ingest dữ liệu sản phẩm từ Excel
│   ├── chunking.py           # Chunking văn bản cho RAG
│   ├── system_prompt.txt     # System prompt cho agent
│   ├── test_results.md       # Các test case
│   ├── privacy_policy.html   # Privacy policy template
│   ├── .env                  # File cấu hình (tạo thủ công)
│   ├── .env.example          # Mẫu file cấu hình
│   └── requirements.txt      # Python dependencies
└── frontend/
    └── package.json
```

## Development

- Thêm tool mới: chỉnh sửa `tools.py` và reload
- Thay đổi system prompt: chỉnh sửa `system_prompt.txt`
- Ingest dữ liệu sản phẩm từ Excel: xem `xlsx_ingest.py`

## Notes

- Demo console chạy local; server REST dùng cho backend Messenger giả lập theo contract.
