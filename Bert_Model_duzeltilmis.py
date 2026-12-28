r"""
SikayetRadar BERT yeniden egitim scripti - duzeltilmis surum.

Sabitlenen hatalar:
1. max_len artik ezilmiyor; dogru sekilde metin uzunluklarindan hesaplaniyor.
2. Uzunluk hesabinda yanlislikla data satirinin sozluk hali olculmuyor,
   dogrudan Text metinleri olculuyor.
3. Ayrica train / validation / test olarak uc ayri kumeye stratify ile bolunuyor.
4. Validation artik test kumesini kullanmiyor.
5. Veriler egitimden ONCE bir kez tokenize ediliyor; her epoch yeniden tokenize yok.
6. encode_plus yerine guncel tokenizer cagrisi kullaniliyor.
7. En iyi model (en dusuk validation loss) kaydediliyor; son epoch zorunlu degil.
8. Model ve tokenizer AYNI klasore, birlikte kaydediliyor: bert_model/

Calistirma (PowerShell, proje kokunde):
  .\.venv\Scripts\python.exe Bert_Model_duzeltilmis.py

Sonuc:
  Proje kokunde bert_model/ klasoru olusur. Bu klasor SikayetRadar backendinde kullanilacak.
"""

import copy
import datetime
import random
import time

import numpy as np
import pandas as pd
import torch
from datasets import load_dataset
from sklearn.metrics import accuracy_score, classification_report, f1_score, precision_score, recall_score
from sklearn.model_selection import train_test_split
from torch.utils.data import DataLoader, RandomSampler, SequentialSampler, TensorDataset
from transformers import (
    AutoTokenizer,
    BertForSequenceClassification,
    get_linear_schedule_with_warmup,
)

# ------------------------------------------------------------
# Ayarlar
# ------------------------------------------------------------
BASE_MODEL = "dbmdz/bert-base-turkish-128k-uncased"
DATASET_NAME = "nanelimon/complaint-classification-dataset"
SAVE_PATH = "bert_model"

EPOCHS = 10
BATCH_SIZE = 16
LEARNING_RATE = 5e-5
EARLY_STOPPING_PATIENCE = 3
SEED = 42

# ------------------------------------------------------------
# Sabit tohum
# ------------------------------------------------------------
random.seed(SEED)
np.random.seed(SEED)
torch.manual_seed(SEED)
if torch.cuda.is_available():
    torch.cuda.manual_seed_all(SEED)

device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
print(f"Kullanilan cihaz: {device}")

# ------------------------------------------------------------
# Veri seti
# ------------------------------------------------------------
data = load_dataset(DATASET_NAME, split="train")
texts = [str(t) for t in data["Text"]]
labels_list = [int(x) for x in data["Label"]]

print(f"Toplam ornek: {len(texts)}")
print(f"Etiket dagilimi: {pd.Series(labels_list).value_counts().to_dict()}")
# 1 = Sikayet, 0 = Sikayet degil (orijinal scriptle ayni)

x_temp, x_test, y_temp, y_test = train_test_split(
    texts, labels_list, test_size=0.15, random_state=SEED, stratify=labels_list
)
x_train, x_val, y_train, y_val = train_test_split(
    x_temp, y_temp, test_size=0.17647, random_state=SEED, stratify=y_temp
)
print(f"Train: {len(x_train)} | Validation: {len(x_val)} | Test: {len(x_test)}")

# ------------------------------------------------------------
# Tokenizer ve max_len hesabi (DOGRU hal)
# ------------------------------------------------------------
tokenizer = AutoTokenizer.from_pretrained(BASE_MODEL)

# Onceden hataliydi: data uzerinde donulup sozluk metni olculuyordu.
# Simdi dogrudan metinlerin token uzunluklari olculuyor.
lengths = [len(tokenizer.encode(t, truncation=True)) for t in texts]
lengths_series = pd.Series(lengths)
percentile_95 = int(lengths_series.quantile(0.95))
max_len = max(64, min(256, percentile_95))

print(f"Maksimum uzunluk: {lengths_series.max()}")
print(f"Ortalama uzunluk: {lengths_series.mean():.1f}")
print(f"%95 uzunluk: {percentile_95}")
print(f"Kullanilacak max_len: {max_len}")


def tokenize(text_list, label_list):
    enc = tokenizer(
        list(text_list),
        truncation=True,
        padding="max_length",
        max_length=max_len,
        return_tensors="pt",
    )
    return TensorDataset(
        enc["input_ids"],
        enc["attention_mask"],
        torch.tensor(label_list, dtype=torch.long),
    )


print("Veriler tokenize ediliyor...")
train_dataset = tokenize(x_train, y_train)
val_dataset = tokenize(x_val, y_val)
test_dataset = tokenize(x_test, y_test)

train_loader = DataLoader(train_dataset, sampler=RandomSampler(train_dataset), batch_size=BATCH_SIZE)
val_loader = DataLoader(val_dataset, sampler=SequentialSampler(val_dataset), batch_size=BATCH_SIZE)
test_loader = DataLoader(test_dataset, sampler=SequentialSampler(test_dataset), batch_size=BATCH_SIZE)

# ------------------------------------------------------------
# Model
# ------------------------------------------------------------
unique_labels = sorted(set(labels_list))
num_labels = len(unique_labels)
id2label = {i: ("Sikayet" if i == 1 else "Sikayet degil") for i in unique_labels}
label2id = {v: k for k, v in id2label.items()}

model = BertForSequenceClassification.from_pretrained(
    BASE_MODEL,
    num_labels=num_labels,
    id2label=id2label,
    label2id=label2id,
)
model.to(device)

optimizer = torch.optim.AdamW(model.parameters(), lr=LEARNING_RATE, eps=1e-7)
total_steps = len(train_loader) * EPOCHS
scheduler = get_linear_schedule_with_warmup(
    optimizer, num_warmup_steps=0, num_training_steps=total_steps
)


def format_time(elapsed):
    return str(datetime.timedelta(seconds=int(round(elapsed))))


@torch.no_grad()
def evaluate(loader):
    model.eval()
    total_loss = 0.0
    all_preds = []
    all_labels = []
    for batch in loader:
        input_ids, attention_mask, labels = [b.to(device) for b in batch]
        out = model(input_ids=input_ids, attention_mask=attention_mask, labels=labels)
        total_loss += out.loss.item()
        all_preds.extend(torch.argmax(out.logits, dim=-1).cpu().numpy().tolist())
        all_labels.extend(labels.cpu().numpy().tolist())
    avg_loss = total_loss / max(1, len(loader))
    acc = accuracy_score(all_labels, all_preds)
    f1 = f1_score(all_labels, all_preds, average="weighted", zero_division=0)
    return avg_loss, acc, f1, all_preds, all_labels


# ------------------------------------------------------------
# Egitim - en iyi model kaydedilir
# ------------------------------------------------------------
best_val_loss = float("inf")
patience_counter = 0
training_stats = []
total_t0 = time.time()

for epoch in range(1, EPOCHS + 1):
    print(f"\n======== Epoch {epoch} / {EPOCHS} ========")
    t0 = time.time()
    model.train()
    total_train_loss = 0.0

    for step, batch in enumerate(train_loader):
        input_ids, attention_mask, labels = [b.to(device) for b in batch]
        model.zero_grad()
        out = model(input_ids=input_ids, attention_mask=attention_mask, labels=labels)
        loss = out.loss
        loss.backward()
        torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
        optimizer.step()
        scheduler.step()
        total_train_loss += loss.item()
        if step % 50 == 0 and step > 0:
            print(f"  Batch {step:>4,} / {len(train_loader):>4,}  Elapsed: {format_time(time.time() - t0)}")

    avg_train_loss = total_train_loss / len(train_loader)
    val_loss, val_acc, val_f1, _, _ = evaluate(val_loader)
    training_time = format_time(time.time() - t0)

    print(f"Train loss: {avg_train_loss:.4f} | Val loss: {val_loss:.4f} | Val acc: {val_acc:.4f} | Val F1: {val_f1:.4f}")
    print(f"Sure: {training_time}")
    training_stats.append(
        {"epoch": epoch, "Training Loss": avg_train_loss, "Val Loss": val_loss, "Val Acc": val_acc, "Val F1": val_f1}
    )

    # En iyi modeli kaydet (early stopping ile birlikte calisir)
    if val_loss < best_val_loss:
        best_val_loss = val_loss
        patience_counter = 0
        model.save_pretrained(SAVE_PATH)
        tokenizer.save_pretrained(SAVE_PATH)
        print(f"  -> Yeni en iyi model kaydedildi: {SAVE_PATH} (val_loss={val_loss:.4f})")
    else:
        patience_counter += 1
        print(f"  -> Iyilesme yok. Sabir sayaci: {patience_counter}/{EARLY_STOPPING_PATIENCE}")
        if patience_counter >= EARLY_STOPPING_PATIENCE:
            print("Early stopping!")
            break

print(f"\nEgitim bitti. Toplam sure: {format_time(time.time() - total_t0)}")
pd.DataFrame(training_stats).to_csv("training_stats.csv", index=False)
print("training_stats.csv kaydedildi.")

# ------------------------------------------------------------
# En iyi modeli yukle ve test et
# ------------------------------------------------------------
print("\nEn iyi model yukleniyor ve test ediliyor...")
model = BertForSequenceClassification.from_pretrained(SAVE_PATH)
model.to(device)
tokenizer = AutoTokenizer.from_pretrained(SAVE_PATH)

_, test_acc, test_f1, preds, true_labels = evaluate(test_loader)
precision = precision_score(true_labels, preds, average="weighted", zero_division=0)
recall = recall_score(true_labels, preds, average="weighted", zero_division=0)

print(f"\nTEST - Accuracy: {test_acc:.4f}")
print(f"TEST - F1 (weighted): {test_f1:.4f}")
print(f"TEST - Precision: {precision:.4f}")
print(f"TEST - Recall: {recall:.4f}")
print("\nSinif raporu:")
print(classification_report(true_labels, preds, target_names=[id2label[i] for i in unique_labels], digits=4))

# ------------------------------------------------------------
# Ornek tahminler (olasiliklarla)
# ------------------------------------------------------------
new_texts = [
    "bu ne ya kirik dokuk gelmis.",
    "ben small istemistim ama large gelmis",
    "satici cok ilgisiz",
    "tam istedigim ayakkabi",
    "iyi de istedigim sey degil",
    "Daha iyisi olamazdi",
    "Rengi fotografaki gibi degil",
    "Anneme aldim cok begendi",
    "Eksik gondermisler",
    "Urun asiri gec elime ulasti rezillik",
    "Yani kaliteli denemez ama fiyatina gore idare eder",
    "Ayyy bayildim bu zamana kadar neden almamisimki",
]

model.eval()
enc = tokenizer(new_texts, truncation=True, padding=True, max_length=max_len, return_tensors="pt")
with torch.no_grad():
    logits = model(input_ids=enc["input_ids"].to(device), attention_mask=enc["attention_mask"].to(device)).logits
    probs = torch.softmax(logits, dim=-1).cpu().numpy()

print("\nOrnek tahminler:")
for text, p in zip(new_texts, probs):
    label_idx = int(np.argmax(p))
    print(f"{text} -> {id2label[label_idx]} (%{p[label_idx] * 100:.1f})  [Sikayet degil: %{p[0] * 100:.1f} | Sikayet: %{p[1] * 100:.1f}]")

print(f"\nModel hazir: {SAVE_PATH}/ klasorunu SikayetRadar kokune koy.")
