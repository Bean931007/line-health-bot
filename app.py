import logging

from dotenv import load_dotenv

load_dotenv()  # 要在 import ai 之前執行，ai.py 載入時就會讀 GEMINI_API_KEY

import os  # noqa: E402

from flask import Flask, abort, request  # noqa: E402
from linebot.v3 import WebhookHandler  # noqa: E402
from linebot.v3.exceptions import InvalidSignatureError  # noqa: E402
from linebot.v3.messaging import (  # noqa: E402
    ApiClient,
    Configuration,
    MessageAction,
    MessagingApi,
    QuickReply,
    QuickReplyItem,
    ReplyMessageRequest,
    ShowLoadingAnimationRequest,
    TextMessage,
)
from linebot.v3.webhooks import FollowEvent, MessageEvent, TextMessageContent  # noqa: E402

import ai  # noqa: E402
import store  # noqa: E402

logging.basicConfig(level=logging.INFO)

app = Flask(__name__)
configuration = Configuration(access_token=os.environ["LINE_CHANNEL_ACCESS_TOKEN"])
handler = WebhookHandler(os.environ["LINE_CHANNEL_SECRET"])
store.init_db()

# ---- 固定回覆文字（不讓模型自由發揮）----
WELCOME_TEXT = (
    "嗨！我是健康小幫手，可以回答飲食、運動、睡眠、症狀等一般健康問題。\n\n"
    "⚠️ 我提供的是一般健康資訊，不能取代醫師診斷；身體有緊急狀況請直接撥打 119。\n\n"
    "輸入「清除紀錄」可以刪除你的對話紀錄。"
)
OFF_TOPIC_TEXT = (
    "抱歉，我是健康小幫手，只能回答健康相關的問題，"
    "例如飲食、運動、睡眠、身體症狀或該看哪一科。換個健康問題問我吧！"
)
EMERGENCY_TEXT = (
    "你現在的狀況可能需要立即協助，請不要一個人承受。\n"
    "・有立即危險或身體緊急狀況：請撥 119\n"
    "・情緒很難受、想找人聊聊：1925 安心專線（24 小時）\n"
    "・生命線 1995、張老師 1980\n"
    "也可以先聯絡身邊信任的家人或朋友陪著你。"
)
BUSY_TEXT = "目前詢問的人比較多，請稍等一下再試一次。"
ERROR_TEXT = "系統暫時出了點問題，請稍後再試一次。"
CLEARED_TEXT = "已刪除你的對話紀錄。"
NON_TEXT_TEXT = "目前只看得懂文字訊息喔，請用文字描述你的健康問題。"
TOO_LONG_TEXT = "訊息有點長，請精簡到 {limit} 字以內再傳一次。"

MAX_INPUT_CHARS = 500  # 限制輸入長度，避免單則訊息吃掉大量 token

# 快速按鈕（點了會直接送出 text）
# 健康回答：顯示 Gemini 依對話內容產生的延伸問題；其他情況：顯示這組預設按鈕
DEFAULT_QUICK_REPLIES = [
    ("🥗 飲食建議", "怎麼吃比較健康？"),
    ("🏃 運動建議", "上班族適合什麼運動？"),
    ("😴 睡眠問題", "最近常失眠怎麼辦？"),
]
CLEAR_BUTTON = ("🗑 清除紀錄", "清除紀錄")
QUICK_LABEL_LIMIT = 20  # LINE 按鈕文字上限 20 字

# 明確的危機字眼直接回固定訊息，不經過模型（API 掛掉時也能運作）
EMERGENCY_KEYWORDS = ["自殺", "想死", "不想活", "輕生", "自殘", "割腕", "跳樓", "結束生命"]
CLEAR_COMMANDS = {"清除紀錄", "清除記錄"}
LINE_TEXT_LIMIT = 4900  # LINE 單則文字上限 5000 字


@app.route("/", methods=["GET"])
def health():
    return "alive"


@app.route("/callback", methods=["POST"])
def callback():
    signature = request.headers.get("X-Line-Signature", "")
    body = request.get_data(as_text=True)
    try:
        handler.handle(body, signature)
    except InvalidSignatureError:
        abort(400)
    return "OK"


def make_quick_reply(suggestions):
    if suggestions:
        pairs = [(s[:QUICK_LABEL_LIMIT], s) for s in suggestions]
    else:
        pairs = list(DEFAULT_QUICK_REPLIES)
    pairs.append(CLEAR_BUTTON)
    return QuickReply(
        items=[QuickReplyItem(action=MessageAction(label=label, text=text)) for label, text in pairs]
    )


def reply(api, reply_token, text, suggestions=None, quick=True):
    message = TextMessage(
        text=text[:LINE_TEXT_LIMIT],
        quick_reply=make_quick_reply(suggestions) if quick else None,
    )
    api.reply_message(ReplyMessageRequest(reply_token=reply_token, messages=[message]))


def show_loading(api, user_id):
    # 讓使用者看到「輸入中」動畫；失敗也不影響主流程
    try:
        api.show_loading_animation(ShowLoadingAnimationRequest(chat_id=user_id, loading_seconds=20))
    except Exception:
        app.logger.warning("loading animation failed", exc_info=True)


def build_reply(api, user_id, text):
    """回傳 (回覆文字, 延伸問題清單或 None, 是否顯示快速按鈕)"""
    if text in CLEAR_COMMANDS:
        store.clear_history(user_id)
        return CLEARED_TEXT, None, True

    if len(text) > MAX_INPUT_CHARS:
        return TOO_LONG_TEXT.format(limit=MAX_INPUT_CHARS), None, True

    if any(k in text for k in EMERGENCY_KEYWORDS):
        app.logger.info("user=%s category=emergency(keyword)", user_id)
        return EMERGENCY_TEXT, None, False  # 緊急訊息不放輕鬆的按鈕

    show_loading(api, user_id)
    try:
        category, answer, suggestions = ai.ask(store.get_history(user_id), text)
    except ai.BusyError as e:
        app.logger.warning("Gemini busy or quota exceeded: %s", e)
        return BUSY_TEXT, None, True
    except Exception:
        app.logger.exception("Gemini call failed")
        return ERROR_TEXT, None, True

    app.logger.info("user=%s category=%s", user_id, category)
    if category == "emergency":
        return EMERGENCY_TEXT, None, False
    if category == "off_topic":
        return OFF_TOPIC_TEXT, None, True  # 不存進紀錄，避免干擾之後的對話
    if not answer:
        return ERROR_TEXT, None, True

    store.add_exchange(user_id, text, answer)
    return answer, suggestions, True


@handler.add(MessageEvent, message=TextMessageContent)
def handle_text(event):
    if event.source.type != "user":
        return  # 不支援群組／多人聊天室

    user_id = event.source.user_id
    text = event.message.text.strip()
    with ApiClient(configuration) as api_client:
        api = MessagingApi(api_client)
        answer, suggestions, quick = build_reply(api, user_id, text)
        reply(api, event.reply_token, answer, suggestions=suggestions, quick=quick)


@handler.add(MessageEvent)
def handle_other_message(event):
    # 貼圖、圖片、語音等非文字訊息（文字訊息由 handle_text 處理）
    if event.source.type != "user":
        return
    with ApiClient(configuration) as api_client:
        reply(MessagingApi(api_client), event.reply_token, NON_TEXT_TEXT)


@handler.add(FollowEvent)
def handle_follow(event):
    with ApiClient(configuration) as api_client:
        reply(MessagingApi(api_client), event.reply_token, WELCOME_TEXT)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
