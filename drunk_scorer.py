import difflib
import unicodedata

try:
    import pykakasi
    _kakasi = pykakasi.kakasi()
    HAS_KAKASI = True
except ImportError:
    _kakasi = None
    HAS_KAKASI = False


def _to_hiragana(text: str) -> str:
    """テキストを全てひらがなに変換する（漢字の表記揺れを吸収）"""
    if not HAS_KAKASI:
        return text
    result = _kakasi.convert(text)
    return "".join(item["hira"] for item in result)


def _clean(text: str) -> str:
    """比較用にテキストをクリーニング"""
    text = unicodedata.normalize("NFKC", text)
    # 空白・句読点を除去
    for ch in " 　、。,.!！?？・":
        text = text.replace(ch, "")
    return text


def _calc_similarity(target: str, actual: str) -> dict:
    """
    文字ベースとひらがなベースの2種類の類似度を計算し、
    より高い方を採用する（漢字↔ひらがな表記揺れに強い）
    """
    clean_target = _clean(target)
    clean_actual = _clean(actual)

    # 文字レベルの類似度
    char_ratio = difflib.SequenceMatcher(None, clean_target, clean_actual).ratio()

    # ひらがなレベルの類似度（pykakasi があれば）
    if HAS_KAKASI:
        hira_target = _to_hiragana(clean_target)
        hira_actual = _to_hiragana(clean_actual)
        hira_ratio = difflib.SequenceMatcher(None, hira_target, hira_actual).ratio()
    else:
        hira_ratio = char_ratio

    return {
        "char_ratio": char_ratio,
        "hira_ratio": hira_ratio,
        "best_ratio": max(char_ratio, hira_ratio),
    }


def _analyze_confidence(items: list) -> dict:
    """
    単語レベルの confidence を分析
    - 平均だけでなく最低値も見て、ろれつが回っていない箇所を検出
    """
    confidences = []
    for item in items:
        if item.get("type") == "pronunciation":
            alts = item.get("alternatives", [])
            if alts and "confidence" in alts[0]:
                confidences.append(float(alts[0]["confidence"]))

    if not confidences:
        return {"avg": 0, "min": 0, "count": 0}

    return {
        "avg": sum(confidences) / len(confidences),
        "min": min(confidences),
        "count": len(confidences),
    }


def _calc_speaking_speed(items: list) -> dict:
    """
    発話速度を分析（早口言葉なので速すぎ・遅すぎを判定）
    """
    pronunciations = [
        item for item in items
        if item.get("type") == "pronunciation"
        and "start_time" in item
        and "end_time" in item
    ]

    if len(pronunciations) < 2:
        return {"duration": 0, "chars_per_sec": 0, "speed_score": 50}

    start = float(pronunciations[0]["start_time"])
    end = float(pronunciations[-1]["end_time"])
    duration = end - start

    if duration <= 0:
        return {"duration": 0, "chars_per_sec": 0, "speed_score": 50}

    # 発話された文字数を概算
    total_chars = sum(
        len(p.get("alternatives", [{}])[0].get("content", ""))
        for p in pronunciations
    )
    chars_per_sec = total_chars / duration

    # 早口言葉の理想的な速度: 3〜6文字/秒
    # 遅すぎ(< 2) → 減点、速すぎ(> 8) → 少し減点、適度(3〜6) → 満点
    if 3 <= chars_per_sec:
        speed_score = 100
    elif 2 <= chars_per_sec < 3:
        speed_score = 70
    elif chars_per_sec < 2:
        speed_score = 40
    else:
        speed_score = 60

    return {
        "duration": round(duration, 2),
        "chars_per_sec": round(chars_per_sec, 2),
        "speed_score": speed_score,
    }


def calculate_drunk_score_from_dict(data: dict, target_text: str) -> dict:
    """
    Transcribe の結果から酔っ払い判定スコアを計算する

    """
    transcripts = data.get("results", {}).get("transcripts", [])
    if not transcripts:
        return {"error": "No transcript found"}

    actual_text = transcripts[0].get("transcript", "")
    items = data.get("results", {}).get("items", [])

    # 1. 文字の正確性（ひらがなベース類似度）
    similarity = _calc_similarity(target_text, actual_text)

    # 2. Confidence 分析
    confidence = _analyze_confidence(items)

    # 3. 発話速度分析
    speed = _calc_speaking_speed(items)

    # 4. 総合スコア
    accuracy_score = similarity["best_ratio"] * 100
    avg_confidence_score = confidence["avg"] * 100
    min_confidence_score = confidence["min"] * 100
    speed_score = speed["speed_score"]

    final_score = (
        accuracy_score * 0.50
        + avg_confidence_score * 0.15
        + min_confidence_score * 0.10
        + speed_score * 0.25
    )

    # ステータスの決定
    if final_score > 65:
        status = "不合格"
    else:
        status = "合格"

    return {
        "target_text": target_text,
        "actual_text": actual_text,
        "avg_confidence": round(confidence["avg"], 2),
        "min_confidence": round(confidence["min"], 2),
        "accuracy": round(similarity["best_ratio"], 2),
        "accuracy_method": "hiragana" if similarity["hira_ratio"] >= similarity["char_ratio"] else "char",
        "speaking_speed": speed["chars_per_sec"],
        "speaking_duration": speed["duration"],
        "final_score": round(final_score, 1),
        "status": status,
    }


def calculate_drunk_score(json_path: str, target_text: str) -> dict:
    """JSONファイルの読み込み（後方互換・テスト用）"""
    import json
    with open(json_path, 'r', encoding='utf-8') as f:
        data = json.load(f)
    return calculate_drunk_score_from_dict(data, target_text)


if __name__ == "__main__":
    import json
    tongue_twister = "ゾウとドジョウの銅像どうぞ"
    result = calculate_drunk_score("dummy_transcribe.json", tongue_twister)
    print("=== 酔っ払い判定結果 ===")
    print(json.dumps(result, ensure_ascii=False, indent=2))
