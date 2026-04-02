"""
주문서 이미지 OCR 텔레그램 봇
- 이미지를 받으면 Naver Clova OCR로 텍스트 추출 후 반환
- boundingPoly 좌표로 컬럼·행 순서 재구성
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
NAVER_OCR_SECRET = os.environ["NAVER_OCR_SECRET"].strip()


# ── 좌표 기반 텍스트 재배치 ──────────────────────────────────────────────────
def fields_to_text(fields: list[dict]) -> str:
    """
    OCR fields(각각 inferText + boundingPoly)를
    x·y 좌표 기준으로 컬럼 → 행 순서로 재배치한 뒤 문자열로 반환.
    """
    if not fields:
        return ""

    # 각 field 의 중심 x, y 계산
    items = []
    for f in fields:
        verts = f.get("boundingPoly", {}).get("vertices", [])
        if not verts:
            continue
        xs = [v.get("x", 0) for v in verts]
        ys = [v.get("y", 0) for v in verts]
        cx = (min(xs) + max(xs)) / 2
        cy = (min(ys) + max(ys)) / 2
        items.append({"text": f.get("inferText", ""), "cx": cx, "cy": cy})

    if not items:
        return ""

    # ── 컬럼 경계 자동 감지 ─────────────────────────────────────────────
    # x 좌표를 정렬한 뒤 인접 차이가 큰 지점 = 컬럼 구분선
    sorted_xs = sorted(set(round(it["cx"]) for it in items))

    # 인접 x 차이 목록
    gaps = [(sorted_xs[i + 1] - sorted_xs[i], sorted_xs[i], sorted_xs[i + 1])
            for i in range(len(sorted_xs) - 1)]
    gaps.sort(reverse=True)

    # 평균 gap 의 2배 이상이면 컬럼 구분으로 간주
    if gaps:
        avg_gap = sum(g[0] for g in gaps) / len(gaps)
        col_dividers = sorted(
            mid for gap, left, mid in gaps if gap > avg_gap * 2
        )
    else:
        col_dividers = []

    def get_col(cx: float) -> int:
        for i, div in enumerate(col_dividers):
            if cx < div:
                return i
        return len(col_dividers)

    # 각 item 에 컬럼 번호 부여
    for it in items:
        it["col"] = get_col(it["cx"])

    num_cols = len(col_dividers) + 1

    # ── 컬럼별로 y 정렬 후 텍스트 수집 ────────────────────────────────
    cols: list[list[str]] = [[] for _ in range(num_cols)]
    for col_idx in range(num_cols):
        col_items = [it for it in items if it["col"] == col_idx]
        col_items.sort(key=lambda it: it["cy"])

        # y가 비슷한 항목들(같은 행)은 한 줄로 합치기
        row_threshold = 20  # 픽셀 단위 행 높이 허용 오차
        rows: list[list[str]] = []
        current_row: list[dict] = []
        current_y = None

        for it in col_items:
            if current_y is None or abs(it["cy"] - current_y) <= row_threshold:
                current_row.append(it)
                current_y = it["cy"] if current_y is None else (current_y + it["cy"]) / 2
            else:
                if current_row:
                    rows.append([r["text"] for r in sorted(current_row, key=lambda r: r["cx"])])
                current_row = [it]
                current_y = it["cy"]
        if current_row:
            rows.append([r["text"] for r in sorted(current_row, key=lambda r: r["cx"])])

        cols[col_idx] = [" ".join(row) for row in rows]

    # ── 컬럼이 1개면 그냥 줄 이어붙이기, 여러 개면 나란히 표시 ────────
    if num_cols == 1:
        return "\n".join(cols[0])

    # 컬럼별 최대 줄 수
    max_rows = max(len(c) for c in cols)
    # 각 컬럼 최대 너비
    col_widths = [max((len(r) for r in c), default=0) for c in cols]

    lines = []
    for row_i in range(max_rows):
        parts = []
        for col_i, col in enumerate(cols):
            cell = col[row_i] if row_i < len(col) else ""
            parts.append(cell.ljust(col_widths[col_i]))
        lines.append("  ".join(parts).rstrip())

    return "\n".join(lines)


# ── Naver Clova OCR 호출 ─────────────────────────────────────────────────────
async def call_naver_ocr(image_bytes: bytes, fmt: str = "jpg") -> str:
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

    body = json.dumps(payload).encode("utf-8")
    headers = {
        "X-OCR-SECRET": NAVER_OCR_SECRET,
        "Content-Type": "application/json",
    }

    logger.info("OCR 요청: fmt=%s, 이미지크기=%d bytes", fmt, len(image_bytes))

    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(NAVER_OCR_URL, headers=headers, content=body)

    logger.info("OCR 응답: status=%d", resp.status_code)

    if resp.status_code != 200:
        logger.error("OCR API 오류 응답: %s", resp.text[:1000])
        raise RuntimeError(f"OCR API {resp.status_code}:\n{resp.text[:400]}")

    result = resp.json()

    all_fields = []
    for image_result in result.get("images", []):
        all_fields.extend(image_result.get("fields", []))

    return fields_to_text(all_fields)


# ── 이미지 포맷 감지 ──────────────────────────────────────────────────────────
def guess_format(file_name: str | None) -> str:
    if not file_name:
        return "jpg"
    ext = file_name.rsplit(".", 1)[-1].lower()
    return {"jpg": "jpg", "jpeg": "jpg", "png": "png",
            "gif": "gif", "bmp": "bmp", "tiff": "tiff", "tif": "tiff"}.get(ext, "jpg")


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
        "2. '파일로 보내기'로 전송하면 원본 화질로 더 정확합니다.\n\n"
        "/start - 시작 메시지\n"
        "/help  - 도움말"
    )


async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text("🔍 이미지 인식 중... 잠시만 기다려 주세요.")
    try:
        photo = update.message.photo[-1]
        file = await photo.get_file()
        image_bytes = await file.download_as_bytearray()
        text = await call_naver_ocr(bytes(image_bytes), fmt="jpg")
        if text:
            await update.message.reply_text(f"📋 인식 결과:\n\n{text}")
        else:
            await update.message.reply_text("⚠️ 텍스트를 인식하지 못했습니다.")
    except Exception as e:
        logger.exception("Photo OCR error")
        await update.message.reply_text(f"❌ {e}")


async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    doc = update.message.document
    if not (doc.mime_type or "").startswith("image/"):
        await update.message.reply_text("⚠️ 이미지 파일만 처리할 수 있습니다.")
        return

    await update.message.reply_text("🔍 이미지 인식 중... 잠시만 기다려 주세요.")
    try:
        file = await doc.get_file()
        image_bytes = await file.download_as_bytearray()
        text = await call_naver_ocr(bytes(image_bytes), fmt=guess_format(doc.file_name))
        if text:
            await update.message.reply_text(f"📋 인식 결과:\n\n{text}")
        else:
            await update.message.reply_text("⚠️ 텍스트를 인식하지 못했습니다.")
    except Exception as e:
        logger.exception("Document OCR error")
        await update.message.reply_text(f"❌ {e}")


# ── 메인 ──────────────────────────────────────────────────────────────────────
def main() -> None:
    app = ApplicationBuilder().token(TELEGRAM_TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(MessageHandler(filters.PHOTO, handle_photo))
    app.add_handler(MessageHandler(filters.Document.IMAGE, handle_document))
    logger.info("OCR 봇 시작!")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
