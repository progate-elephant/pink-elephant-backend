import os
import time
import uuid
import requests
import boto3
from fastapi import FastAPI, UploadFile, File, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from mangum import Mangum
from drunk_scorer import calculate_drunk_score_from_dict

# ローカル実行時のみ .env を読み込む（Lambda では IAM ロールで認証）
IS_LAMBDA = "AWS_LAMBDA_FUNCTION_NAME" in os.environ
if not IS_LAMBDA:
    from dotenv import load_dotenv
    from pathlib import Path
    env_path = Path(__file__).parent / ".env"
    load_dotenv(dotenv_path=env_path, override=True)

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# AWS設定
AWS_REGION = os.getenv("AWS_REGION", "ap-northeast-1")
BUCKET_NAME = os.getenv("AWS_S3_BUCKET_NAME")

# Boto3クライアントの初期化
s3_client = boto3.client('s3', region_name=AWS_REGION)
transcribe_client = boto3.client('transcribe', region_name=AWS_REGION)

# Transcribeポーリングの最大待機時間（秒）
TRANSCRIBE_TIMEOUT = 90

# カスタム語彙名
VOCABULARY_NAME = "pink-elephant-tongue-twister"

# カスタム語彙のフレーズ (文字列リスト形式)
VOCABULARY_PHRASES = [
    "ゾウ",
    "ドジョウ",
    "銅像",
    "どうぞ",
    "ゾウとドジョウの銅像どうぞ",
]


def _ensure_custom_vocabulary():
    """Transcribeのカスタム語彙が存在しなければ作成する"""
    try:
        resp = transcribe_client.get_vocabulary(VocabularyName=VOCABULARY_NAME)
        if resp["VocabularyState"] == "READY":
            print(f"📖 カスタム語彙 '{VOCABULARY_NAME}' は準備済み")
            return
    except transcribe_client.exceptions.BadRequestException:
        pass  # 存在しない場合

    print(f"📖 カスタム語彙 '{VOCABULARY_NAME}' を作成中...")
    try:
        transcribe_client.create_vocabulary(
            VocabularyName=VOCABULARY_NAME,
            LanguageCode='ja-JP',
            Phrases=VOCABULARY_PHRASES,
        )
        # 語彙が READY になるまで待機
        import time as _time
        for _ in range(30):
            resp = transcribe_client.get_vocabulary(VocabularyName=VOCABULARY_NAME)
            if resp["VocabularyState"] == "READY":
                print(f"📖 カスタム語彙 '{VOCABULARY_NAME}' の作成完了")
                return
            _time.sleep(2)
        print(f"⚠️ カスタム語彙の作成がタイムアウトしました（語彙なしで続行）")
    except Exception as e:
        print(f"⚠️ カスタム語彙の作成に失敗しました: {e}（語彙なしで続行）")


# 起動時にカスタム語彙を確認・作成
_ensure_custom_vocabulary()

@app.post("/api/analyze")
def analyze_audio(audio: UploadFile = File(...)):
    """
    フロントエンドから送信された音声を受け取り、AWS Transcribeで文字起こしをして酔っ払い判定を行うAPI
    """
    if not BUCKET_NAME:
        raise HTTPException(status_code=500, detail="S3バケット名が設定されていません(.envを確認してください)")

    print(f"✅ 音声ファイルを受信しました: {audio.filename} ({audio.content_type})")
    
    # 1. 一意のファイル名とJob名を生成
    job_name = f"drunk_test_{uuid.uuid4().hex}"
    file_extension = "webm" # フロントエンドがwebmで送ってくるため
    s3_key = f"uploads/{job_name}.{file_extension}"
    
    # 2. S3へ音声ファイルをアップロード
    print(f"🚀 S3へアップロード中... (s3://{BUCKET_NAME}/{s3_key})")
    try:
        audio.file.seek(0)  # ファイルポインタを先頭にリセット
        s3_client.upload_fileobj(audio.file, BUCKET_NAME, s3_key)
    except Exception as e:
        print(f"S3アップロードエラー: {type(e).__name__}: {e}")
        raise HTTPException(status_code=500, detail=f"S3へのアップロードに失敗しました: {type(e).__name__}")
        
    s3_uri = f"s3://{BUCKET_NAME}/{s3_key}"

    # 3. Transcribeジョブの開始
    print("🎙️ Transcribe文字起こしジョブを開始します...")
    try:
        transcribe_client.start_transcription_job(
            TranscriptionJobName=job_name,
            Media={'MediaFileUri': s3_uri},
            MediaFormat=file_extension,
            LanguageCode='ja-JP',
            Settings={
                'VocabularyName': VOCABULARY_NAME,
            },
        )
    except Exception as e:
        print(f"Transcribeジョブ開始エラー: {type(e).__name__}: {e}")
        raise HTTPException(status_code=500, detail="Transcribeの実行に失敗しました")

    # 4. ジョブの完了を待機 (ポーリング、タイムアウト付き)
    print("⏳ 文字起こしの完了を待っています...")
    start_time = time.time()
    job_status = "IN_PROGRESS"
    while time.time() - start_time < TRANSCRIBE_TIMEOUT:
        status = transcribe_client.get_transcription_job(TranscriptionJobName=job_name)
        job_status = status['TranscriptionJob']['TranscriptionJobStatus']
        
        if job_status in ['COMPLETED', 'FAILED']:
            break
        
        print(".", end="", flush=True)
        time.sleep(2)

    print()

    if job_status != 'COMPLETED':
        detail = "文字起こしがタイムアウトしました" if job_status != 'FAILED' else "Transcribeでの文字起こしに失敗しました"
        raise HTTPException(status_code=500, detail=detail)

    # 5. 結果(JSON)の取得
    print("✅ 文字起こし完了！結果を取得します...")
    transcript_file_uri = status['TranscriptionJob']['Transcript']['TranscriptFileUri']
    
    response = requests.get(transcript_file_uri)
    if response.status_code != 200:
        raise HTTPException(status_code=500, detail="文字起こし結果の取得に失敗しました")
        
    transcript_data = response.json()

    # 6. 酔っ払いスコアの計算
    tongue_twister = "ゾウとドジョウの銅像どうぞ"
    result = calculate_drunk_score_from_dict(transcript_data, tongue_twister)
    
    print("🎉 判定完了:", result["status"])
    return result

# Lambda ハンドラ (API Gateway HTTP API → Mangum → FastAPI)
handler = Mangum(app)

# ローカル実行用
if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
