from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
import torch
from transformers import AutoModelForSequenceClassification, AutoTokenizer

from controller.controller import (
    get_all_posts,
    get_a_post,
    create_post,
    update_post,
    delete_post,
)
from models import Post

router = APIRouter(
    prefix="/posts",
    tags=["Posts"],
)

# posts_router.py: SikayetRadar/routers/posts_router.py
# bert_model klasoru: SikayetRadar/bert_model
BASE_DIR = Path(__file__).resolve().parents[1]
MODEL_PATH = BASE_DIR / "bert_model"
model_save_path = str(MODEL_PATH)

device = torch.device("cuda" if torch.cuda.is_available() else "cpu")

print(f"Model klasoru: {MODEL_PATH}")
print(f"Kullanilan cihaz: {device}")

# Tokenizer ve model AYNI yerel klasorden yuklenir.
# Yeni egitim model+vokabulari birlikte kaydettigi icin ikisi de bert_model altinda olmalidir.
tokenizer = AutoTokenizer.from_pretrained(str(MODEL_PATH))
model = AutoModelForSequenceClassification.from_pretrained(str(MODEL_PATH))
model.to(device)
model.eval()

MAX_LEN = 125
LABELS = {0: "Şikayet değil", 1: "Şikayet"}


def infer_text(text: str):
    encoded = tokenizer(
        text,
        add_special_tokens=True,
        max_length=MAX_LEN,
        padding="max_length",
        truncation=True,
        return_attention_mask=True,
        return_tensors="pt",
    )

    # Yeni transformers surumlerinde encode_plus yok, tokenizer(...) kullanilir.
    input_ids = encoded["input_ids"].to(device)
    attention_mask = encoded["attention_mask"].to(device)

    # Yedek koruma: id sinir disindaysa modeli patlatma, UNK kabul et (1).
    # Dogru model+tokenizer ciftinde bu dal calismamalidir.
    if hasattr(model.config, "vocab_size") and model.config.vocab_size:
        vocab_size = int(model.config.vocab_size)
        if input_ids.max().item() >= vocab_size:
            print(
                f"UYARI: tokenizer vocab/model uyumsuzlugu var, en buyuk id={input_ids.max().item()}, vocab_size={vocab_size}"
            )
            input_ids = input_ids.clamp(max=vocab_size - 1)

    with torch.no_grad():
        outputs = model(input_ids=input_ids, attention_mask=attention_mask)
        probs = torch.softmax(outputs.logits, dim=1).cpu().tolist()[0]

    prediction = int(torch.argmax(outputs.logits, dim=1).item())
    return {
        "prediction": LABELS.get(prediction, "Şikayet değil"),
        "label_id": prediction,
        "sikayet_probability": round(float(probs[1]), 4) if len(probs) > 1 else None,
        "sikayet_degil_probability": round(float(probs[0]), 4) if probs else None,
    }


class PostCreate(BaseModel):
    post: str
    like_count: int = 0
    comment: str = ""


@router.get("/allposts/")
async def all_posts():
    return await get_all_posts()


@router.get("/posts/{post_id}")
async def get_post_by_id(post_id: int):
    return await get_a_post(post_id)


@router.post("/create_post/{post_id}", response_model=Post)
async def create_post_endpoint(post: PostCreate, post_id: int):
    # post_id burada user_id olarak kullaniliyor (frontend bunu boyle gonderiyor).
    # Post modeli user_id zorunlu istedigi icin PostCreate semasi kullanildi.
    db_post = Post(
        post=post.post,
        like_count=post.like_count,
        comment=post.comment,
        user_id=post_id,
    )
    return await create_post(db_post, post_id)


@router.put("/update_post/{post_id}", response_model=Post)
async def update_post_endpoint(post_id: int, post: Post):
    return await update_post(post_id, post)


@router.delete("/delete_post/{post_id}")
async def delete_user_endpoint(post_id: int):
    return await delete_post(post_id)


@router.get("/post_predict/{post_id}")
async def predict(post_id: int):
    try:
        post = await get_a_post(post_id)
    except HTTPException as exc:
        # controller HTTPException(404) firlatirsa old block olmesin
        return {"error": exc.detail, "prediction": "Şikayet değil"}

    if post is None:
        return {"error": "Gönderi bulunamadı.", "prediction": "Şikayet değil"}

    result = infer_text(post.post)

    # Frontend prediction alanini bekliyor; eski API bozulmasin diye aynen korundu.
    return {
        "prediction": result["prediction"],
        "label_id": result["label_id"],
        "sikayet_probability": result["sikayet_probability"],
        "sikayet_degil_probability": result["sikayet_degil_probability"],
    }