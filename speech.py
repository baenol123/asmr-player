"""전사 결과 대조. 점수는 재확인 순서를 정하는 휴리스틱으로만 쓴다."""
import re
import threading
import unicodedata
from difflib import SequenceMatcher
from functools import lru_cache

try:
    from pykakasi import kakasi
except ImportError:  # 이전 설치 환경에서도 가나 대조는 계속한다
    kakasi = None

EMOTIONS = ("neutral", "warm", "playful", "curious", "surprised", "worried", "sad",
            "angry", "embarrassed", "excited", "calm", "serious")
DELIVERIES = ("normal", "whisper", "soft", "raised", "laughing", "crying", "hesitant")
ASTRA_HINTS = (
    "\nFor each line optionally add emotion (" + ", ".join(EMOTIONS) + ") and delivery ("
    + ", ".join(DELIVERIES) + "). Estimate audible tone and vocal delivery only, never speaker identity "
    "or private feelings. If uncertain, omit or use unknown. Never put labels in text."
)
_reader_lock = threading.Lock()


def hints(raw):
    return {k: raw[k] for k, allowed in (("emotion", EMOTIONS), ("delivery", DELIVERIES))
            if raw.get(k) in allowed}


def annotations(row):
    out = hints(row)
    if row.get("channel") in ("left", "right"):
        out["channel"] = row["channel"]
    if type(row.get("score")) is int and 0 <= row["score"] <= 100:
        out["score"] = row["score"]
    return out


def normalize(text):
    return "".join(chr(ord(c) - 96) if "ァ" <= c <= "ヶ" else c
                   for c in unicodedata.normalize("NFKC", text).lower() if c.isalnum() or c == "ー")


def has_dictionary():
    return kakasi is not None


@lru_cache(maxsize=1)
def _reader():
    return kakasi()


@lru_cache(maxsize=2048)
def reading(text):
    if kakasi and re.search(r"[一-鿿]", text):
        try:
            with _reader_lock:
                text = "".join(x["hira"] for x in _reader().convert(text))
        except (OSError, ValueError, KeyError, IndexError):
            pass  # 사전을 못 읽어도 문자 비교와 자막 생성은 계속한다
    return normalize(text)


def overlap(a, b):
    return max(0, min(a["end"], b["end"]) - max(a["start"], b["start"]))


def match(a, b):
    return SequenceMatcher(None, a, b, autojunk=False).ratio() if a and b else 0


def compare(block, checks):
    """같은 시각 MAI 대사가 있어야 비교 가능하다. 대응이 없으면 점수를 만들지 않는다."""
    def coverage(other):
        shorter = min(block["end"] - block["start"], other["end"] - other["start"])
        return overlap(block, other) / max(0.1, shorter)

    best = max(checks, key=coverage, default=None)
    if not best or coverage(best) < 0.35:
        return block
    text, alt = block["text"], best["text"]
    kana = match(reading(text), reading(alt))
    literal = match(normalize(text), normalize(alt))
    timing = overlap(block, best) / (max(block["end"], best["end"]) - min(block["start"], best["start"]))
    rate = len(normalize(text)) / max(0.1, block["end"] - block["start"])
    score = round(45 * kana + 25 * literal + 20 * timing + 10 * min(1, 16 / max(rate, 1)))
    if kana == 1 and timing >= 0.6 and rate <= 20:
        score = max(score, 85)
    return {**block, "score": score, "_reference": best}


def corroborate(blocks, checks):
    """시간순으로 좁혀 비교한다. 양쪽에 같은 구간이 없으면 낮은 점수로 단정하지 않는다."""
    pos = 0
    out = []
    for block in blocks:
        while pos < len(checks) and checks[pos]["end"] <= block["start"]:
            pos += 1
        end = pos
        while end < len(checks) and checks[end]["start"] < block["end"]:
            end += 1
        out.append(compare(block, checks[pos:end]))
    return out


def stitch(chunks):
    """앞뒤 조각이 함께 들은 구간에서만 같은 발화 한 쌍을 합친다."""
    out = []
    for chunk in chunks:
        if not chunk:
            continue
        first = min(b["start"] for b in chunk)
        pending = {i for i, b in enumerate(out) if b["end"] > first}
        for b in chunk:
            def same(i):
                a = out[i]
                if overlap(a, b) < 0.45 * min(a["end"] - a["start"], b["end"] - b["start"]):
                    return False
                x, y = reading(a["text"]), reading(b["text"])
                return match(x, y) >= 0.78 or (min(len(x), len(y)) >= 2 and (x in y or y in x))

            i = max((i for i in pending if same(i)), key=lambda i: overlap(out[i], b), default=None)
            if i is None:
                out.append(b)
            else:
                pending.remove(i)
                out[i] = max((out[i], b), key=lambda x: (len(x["text"]), x.get("score", 0)))
    return sorted(out, key=lambda b: b["start"])
