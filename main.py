"""
주문서 이미지 OCR 텔레그램 봇
- 이미지를 받으면 Naver Clova OCR로 텍스트 추출 후 반환
"""

import os
import json
import base64
import uuid
import time
import logging
import httpx
from telegram import Update
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    filters,
    ContextTypes,
)

# ── 로깅 설정 ────────────────────────────────────────────────────────────────
logging.basicConfig(
    format="%(asctime)s [%(levelname)s] %(name)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# ── 환경변수 ──────────────────────────────────────────────────────────────────
TELEGRAM_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
NAVER_OCR_URL = os.environ["NAVER_OCR_URL"]
NAVER_OCR_SECRET = os.environ["NAVER_OCR_SECRET"]


# ── Naver Clova OCR 호출 ─────────────────────────────────────────────────────
async def call_naver_ocr(image_bytes: bytes, fmt: str = "jpg") -> str:
    """
    이미지 바이트를 받아 Naver Clova OCR API를 호출하고
    인식된 텍스트를 줄 단위로 이어 붙여 반환합니다.
    """
    image_b64 = base64.b64encode(image_bytes).decode("utf-8")

    payload = {
        "version": "V2",
        "requestId": str(uuid.uuid4()),
        "timestamp": int(time.time() * 1000),
        "images": [
            {
                "format": fmt,
                "name": "ocr_image",
                "data": image_b64,
            }
        ],
    }

    headers = {
        "X-OCR-SECRET": NAVER_OCR_SECRET,
        "Content-Type": "application/json",
    }

    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(NAVER_OCR_URL, headers=headers, json=payload)
        if resp.status_code != 200:
            logger.error("OCR API 오류 %s: %s", resp.status_code, resp.text)
            resp.raise_for_status()
        result = resp.json()

    lines: list[str] = []
    for image_result in result.get("images", []):
        for field in image_result.get("fields", []):
            text = field.get("inferText", "").strip()
            line_break = field.get("lineBreak", False)
            if text:
                lines.append(text)
                if line_break:
                    lines.append("")  # 줄 바꿈

    return "\n".join(lines).strip()


# ── 이미지 포맷 감지 ──────────────────────────────────────────────────────────
def guess_format(file_name: str | None) -> str:
    """파일명으로 포맷을 추측합니다. 기본값 jpg."""
    if not file_name:
        return "jpg"
    ext = file_name.rsplit(".", 1)[-1].lower()
    mapping = {
        "jpg": "jpg",
        "jpeg": "jpg",
        "png": "png",
        "gif": "gif",
        "bmp": "bmp",
        "tiff": "tiff",
        "tif": "tiff",
    }
    return mapping.get(ext, "jpg")


# ── 핸들러 ────────────────────────────────────────────────────────────────────
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "👋 안녕하세요! 주문서 이미지 OCR 봇입니다.\n\n"
        "📷 주문서 이미지를 전송하면 텍스트로 변환해 드립니다.\n"
        "이미지를 '파일로 보내기'(원본 화질)로 전송하면 더 정확하게 인식됩니다."
    )


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "📖 사용 방법\n\n"
        "1. 주문서 사진을 이 채팅창에 전송하세요.\n"
        "2. 더 정확한 인식을 원하면 이미지를 '파일로 보내기'로 전송하세요.\n"
        "3. OCR 결과 텍스트가 바로 돌아옵니다.\n\n"
        "/start - 시작 메시지\n"
        "/help  - 도움말"
    )


async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """압축 사진 처리 (telegram photo)"""
    await update.message.reply_text("🔍 이미지 인식 중... 잠시만 기다려 주세요.")
    try:
        photo = update.message.photo[-1]  # 가장 고해상도
        file = await photo.get_file()
        image_bytes = await file.download_as_bytearray()
        text = await call_naver_ocr(bytes(image_bytes), fmt="jpg")
        if text:
            await update.message.reply_text(f"📋 인식 결과:\n\n{text}")
        else:
            await update.message.reply_text("⚠️ 텍스트를 인식하지 못했습니다. 더 선명한 이미지를 시도해 보세요.")
    except httpx.HTTPStatusError as e:
        body = e.response.text[:500]
        logger.error("Photo OCR HTTP error %s: %s", e.response.status_code, body)
        await update.message.reply_text(f"❌ OCR API 오류 ({e.response.status_code}):\n{body}")
    except Exception as e:
        logger.exception("Photo OCR error")
        await update.message.reply_text(f"❌ 오류가 발생했습니다: {e}")


async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """파일로 전송된 이미지 처리 (원본 화질)"""
    doc = update.message.document
    mime = doc.mime_type or ""

    # 이미지 파일인지 확인
    if not mime.startswith("image/"):
        await update.message.reply_text("⚠️ 이미지 파일만 처리할 수 있습니다.")
        return

    await update.message.reply_text("🔍 이미지 인식 중... 잠시만 기다려 주세요.")
    try:
        file = await doc.get_file()
        image_bytes = await file.download_as_bytearray()
        fmt = guess_format(doc.file_name)
        text = await call_naver_ocr(bytes(image_bytes), fmt=fmt)
        if text:
            await update.message.reply_text(f"📋 인식 결과:\n\n{text}")
        else:
            await update.message.reply_text("⚠️ 텍스트를 인식하지 못했습니다. 더 선명한 이미지를 시도해 보세요.")
    except httpx.HTTPStatusError as e:
        body = e.response.text[:500]
        logger.error("Document OCR HTTP error %s: %s", e.response.status_code, body)
        await update.message.reply_text(f"❌ OCR API 오류 ({e.response.status_code}):\n{body}")
    except Exception as e:
        logger.exception("Document OCR error")
        await update.message.reply_text(f"❌ 오류가 발생했습니다: {e}")


# ── 메인 ──────────────────────────────────────────────────────────────────────
def main() -> None:
    app = ApplicationBuilder().token(TELEGRAM_TOKEN).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(MessageHandler(filters.PHOTO, handle_photo))
    app.add_handler(
        MessageHandler(filters.Document.IMAGE, handle_document)
    )

    logger.info("OCR 봇 시작!")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
