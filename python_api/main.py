import base64
import datetime as dt
import io
import os
from contextlib import asynccontextmanager
from statistics import mean, pstdev

import bcrypt
import jwt
from bson import ObjectId
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from matplotlib.figure import Figure
from matplotlib.ticker import FuncFormatter, MultipleLocator
from pydantic import BaseModel, Field
from pymongo import ASCENDING, AsyncMongoClient
from pymongo.errors import DuplicateKeyError

MONGODB_URI = os.environ["MONGODB_URI"]
JWT_SECRET = os.environ["JWT_SECRET"]

TARGET_HOURS = 8  # 프로젝트상 목표 수면시간

client = AsyncMongoClient(MONGODB_URI)
db = client["sleep_balance"]
users = db["users"]
records = db["sleep_records"]


@asynccontextmanager
async def lifespan(app):
    await users.create_index("email", unique=True)
    await records.create_index(
        [("user_id", ASCENDING), ("date", ASCENDING)], unique=True
    )
    yield


app = FastAPI(title="Sleep Balance API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:5500",
        "http://localhost:5500",
        "https://hayhun.github.io",
    ],
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)


# ---------------------------------------------------------------
# 인증
# ---------------------------------------------------------------
class Credentials(BaseModel):
    email: str
    password: str = Field(min_length=6)


def make_token(user_id: str) -> str:
    payload = {
        "sub": user_id,
        "exp": dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=7),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm="HS256")


async def current_user_id(authorization: str = Header(default="")) -> str:
    if not authorization.startswith("Bearer "):
        raise HTTPException(401, "로그인이 필요합니다.")
    try:
        payload = jwt.decode(
            authorization.split(" ", 1)[1], JWT_SECRET, algorithms=["HS256"]
        )
    except jwt.PyJWTError:
        raise HTTPException(401, "로그인이 만료되었거나 유효하지 않습니다.")
    return payload["sub"]


@app.post("/auth/signup")
async def signup(body: Credentials):
    email = body.email.strip().lower()
    hashed = bcrypt.hashpw(body.password.encode(), bcrypt.gensalt())
    try:
        result = await users.insert_one({"email": email, "password_hash": hashed})
    except DuplicateKeyError:
        raise HTTPException(409, "이미 가입된 이메일입니다.")
    return {"token": make_token(str(result.inserted_id)), "email": email}


@app.post("/auth/login")
async def login(body: Credentials):
    email = body.email.strip().lower()
    user = await users.find_one({"email": email})
    if not user or not bcrypt.checkpw(body.password.encode(), user["password_hash"]):
        raise HTTPException(401, "이메일 또는 비밀번호가 올바르지 않습니다.")
    return {"token": make_token(str(user["_id"])), "email": email}


# ---------------------------------------------------------------
# 수면 기록 CRUD
# ---------------------------------------------------------------
class SleepIn(BaseModel):
    date: str          # "YYYY-MM-DD"
    bedtime: str       # "HH:MM"
    wake_time: str     # "HH:MM"
    condition: int | None = Field(default=None, ge=1, le=5)


def to_minutes(t: str) -> int:
    h, m, *_ = t.split(":")
    return int(h) * 60 + int(m)


def serialize(doc) -> dict:
    return {
        "id": str(doc["_id"]),
        "date": doc["date"],
        "bedtime": doc["bedtime"],
        "wake_time": doc["wake_time"],
        "sleep_hours": doc["sleep_hours"],
        "sleep_deficit": doc["sleep_deficit"],
        "condition": doc.get("condition"),
    }


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/records")
async def list_records(user_id: str = Depends(current_user_id)):
    cursor = records.find({"user_id": user_id}).sort("date", -1).limit(30)
    return [serialize(d) async for d in cursor]


@app.put("/records")
async def upsert_record(body: SleepIn, user_id: str = Depends(current_user_id)):
    bed, wake = to_minutes(body.bedtime), to_minutes(body.wake_time)
    if wake <= bed:
        wake += 1440
    hours = round((wake - bed) / 60, 2)
    doc = {
        "bedtime": body.bedtime,
        "wake_time": body.wake_time,
        "sleep_hours": hours,
        "sleep_deficit": round(max(0, TARGET_HOURS - hours), 2),
        "condition": body.condition,
    }
    await records.update_one(
        {"user_id": user_id, "date": body.date},
        {"$set": doc, "$setOnInsert": {"created_at": dt.datetime.now(dt.timezone.utc)}},
        upsert=True,
    )
    return {"ok": True}


@app.delete("/records/{record_id}")
async def delete_record(record_id: str, user_id: str = Depends(current_user_id)):
    if not ObjectId.is_valid(record_id):
        raise HTTPException(400, "잘못된 ID입니다.")
    await records.delete_one({"_id": ObjectId(record_id), "user_id": user_id})
    return {"ok": True}


# ---------------------------------------------------------------
# 분석
# ---------------------------------------------------------------
def unwrap_bedtimes(values):
    """자정을 넘나드는 취침시각(23:50 → 00:10)을 연속된 값으로 펼친다."""
    result = []
    for value in values:
        current = to_minutes(value)
        if result:
            previous = result[-1]
            while current - previous > 720:
                current -= 1440
            while current - previous < -720:
                current += 1440
        result.append(current)
    return result


# 점수 가중치 (컨디션 기록이 없으면 나머지 3개로 다시 정규화)
SCORE_WEIGHTS = {
    "duration": 0.35,    # 평균 수면시간
    "debt": 0.25,        # 최근 7일 수면 부족 누적
    "regularity": 0.20,  # 취침시각 규칙성
    "condition": 0.20,   # 기상 후 컨디션
}


def build_analysis(rows):
    """rows: 최신순 기록 목록. 최근 7일로 지표·점수·조언을 계산한다."""
    recent = sorted(rows[:7], key=lambda r: r["date"])

    hours = [float(r["sleep_hours"]) for r in recent]
    deficits = [max(0.0, TARGET_HOURS - h) for h in hours]
    bedtimes = unwrap_bedtimes([r["bedtime"] for r in recent])
    conditions = [r["condition"] for r in recent if r.get("condition") is not None]

    avg_sleep = mean(hours)
    debt = sum(deficits)
    bedtime_std_min = pstdev(bedtimes) if len(bedtimes) >= 2 else 0.0
    avg_condition = mean(conditions) if conditions else None
    prediction = round(mean(hours[-3:]), 2) if len(hours) >= 3 else None

    parts = {
        "duration": min(100.0, avg_sleep / TARGET_HOURS * 100),
        "debt": max(0.0, 100 - 10 * debt),
        "regularity": max(0.0, 100 - 20 * (bedtime_std_min / 60)),
    }
    if avg_condition is not None:
        parts["condition"] = (avg_condition - 1) / 4 * 100  # 1→0점, 5→100점

    total_weight = sum(SCORE_WEIGHTS[k] for k in parts)
    score = sum(parts[k] * SCORE_WEIGHTS[k] for k in parts) / total_weight

    advice = []
    if avg_sleep < TARGET_HOURS:
        advice.append(
            f"최근 평균 수면시간이 {avg_sleep:.1f}시간으로 목표 8시간보다 짧습니다."
        )
    if bedtime_std_min >= 60:
        advice.append("취침시간의 변동이 커서 일정한 취침시간을 유지하는 것이 좋습니다.")
    if debt >= 3:
        advice.append("최근 7일 동안 수면 부족이 누적된 상태입니다.")
    if avg_condition is not None and avg_condition < 3:
        advice.append("기상 후 컨디션이 낮은 편입니다. 수면 시간과 규칙성을 함께 점검해 보세요.")
    if not advice:
        advice.append("현재 입력된 데이터에서는 비교적 안정적인 수면 패턴입니다.")

    return {
        "days_analyzed": len(recent),
        "average_sleep_hours": round(avg_sleep, 2),
        "sleep_debt_hours": round(debt, 2),
        "bedtime_variation_minutes": round(bedtime_std_min, 1),
        "average_condition": round(avg_condition, 2) if avg_condition is not None else None,
        "next_sleep_estimate_hours": prediction,
        "prediction_method": (
            "최근 3개 기록의 평균" if prediction is not None else "기록 3개 이상 필요"
        ),
        "score": round(score, 1),
        "score_parts": {k: round(v, 1) for k, v in parts.items()},
        "advice": advice,
    }


# ---------------------------------------------------------------
# 그래프 (matplotlib → PNG → base64)
# 서버에는 한글 글꼴이 없을 수 있어 그래프 안의 글자는 영어로 둔다.
# ---------------------------------------------------------------
COLOR_OK = "#3b6fd8"
COLOR_SHORT = "#e0674f"
COLOR_LINE = "#172033"
COLOR_GRID = "#e4e7ef"


def fig_to_b64(fig: Figure) -> str:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=130, bbox_inches="tight")
    return base64.b64encode(buf.getvalue()).decode()


def style_axes(ax):
    ax.grid(axis="y", color=COLOR_GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color("#b9c0d0")


def render_sleep_chart(data, prediction):
    """최근 기록의 수면시간 막대 + 8시간 목표선 + 3일 이동평균 + 다음 수면 추정."""
    labels = [r["date"][5:] for r in data]  # MM-DD
    hours = [float(r["sleep_hours"]) for r in data]
    colors = [COLOR_OK if h >= TARGET_HOURS else COLOR_SHORT for h in hours]
    x = list(range(len(hours)))

    fig = Figure(figsize=(7, 3.4))
    ax = fig.subplots()
    ax.bar(x, hours, color=colors, width=0.62, zorder=2)

    if prediction is not None:
        nx = len(hours)
        ax.bar(nx, prediction, width=0.62, zorder=2, facecolor="white",
               edgecolor="#8a93a8", hatch="///", linestyle="--")
        labels = labels + ["next"]
        ax.text(nx, prediction + 0.15, f"{prediction:.1f}", ha="center",
                fontsize=8, color="#687086")

    if len(hours) >= 3:
        ma = [mean(hours[max(0, i - 2): i + 1]) for i in range(len(hours))]
        ax.plot(x, ma, color=COLOR_LINE, linewidth=1.8, marker="o",
                markersize=3.5, zorder=3, label="3-day average")

    ax.axhline(TARGET_HOURS, color="#2a9d5c", linestyle="--", linewidth=1.3,
               zorder=1, label=f"Target {TARGET_HOURS}h")

    ax.set_xticks(range(len(labels)))
    ax.set_xticklabels(labels, rotation=45 if len(labels) > 8 else 0,
                       ha="right" if len(labels) > 8 else "center", fontsize=8)
    ax.set_ylabel("Sleep (hours)", fontsize=9)
    ax.set_ylim(0, max(10, max(hours + [prediction or 0]) + 1))
    ax.set_title("Sleep duration", fontsize=11, loc="left", color=COLOR_LINE)
    ax.legend(fontsize=8, frameon=False, loc="upper right")
    style_axes(ax)

    return fig_to_b64(fig)


def render_bedtime_chart(data):
    """취침시각 추이 + 평균선. 자정을 넘는 시각도 이어지도록 펼친 값을 쓴다."""
    labels = [r["date"][5:] for r in data]
    values = unwrap_bedtimes([r["bedtime"] for r in data])
    x = list(range(len(values)))
    avg = mean(values)

    def clock(v, _pos=None):
        v = v % 1440
        return f"{int(v // 60):02d}:{int(v % 60):02d}"

    fig = Figure(figsize=(7, 3.4))
    ax = fig.subplots()
    ax.plot(x, values, color=COLOR_OK, linewidth=2, marker="o", markersize=5, zorder=3)
    ax.axhline(avg, color="#8a93a8", linestyle="--", linewidth=1.2, zorder=1,
               label=f"Average {clock(avg)}")

    ax.yaxis.set_major_formatter(FuncFormatter(clock))
    span = max(values) - min(values)
    ax.yaxis.set_major_locator(MultipleLocator(30 if span <= 240 else 60))
    ax.set_xticks(x)
    ax.set_xticklabels(labels, rotation=45 if len(labels) > 8 else 0,
                       ha="right" if len(labels) > 8 else "center", fontsize=8)
    ax.set_ylabel("Bedtime", fontsize=9)
    pad = max(30, (max(values) - min(values)) * 0.25)
    ax.set_ylim(min(values) - pad, max(values) + pad)
    ax.set_title("Bedtime regularity", fontsize=11, loc="left", color=COLOR_LINE)
    ax.legend(fontsize=8, frameon=False, loc="upper right")
    style_axes(ax)

    return fig_to_b64(fig)


def render_charts(rows, prediction):
    data = sorted(rows[:14], key=lambda r: r["date"])  # 최근 14개 기록
    return {
        "sleep": render_sleep_chart(data, prediction),
        "bedtime": render_bedtime_chart(data),
    }


@app.get("/analyze")
async def analyze(user_id: str = Depends(current_user_id)):
    cursor = records.find({"user_id": user_id}).sort("date", -1).limit(30)
    rows = [d async for d in cursor]

    if not rows:
        return {"record_count": 0, "message": "수면 기록을 1개 이상 입력해 주세요."}

    result = build_analysis(rows)
    result["record_count"] = len(rows)
    # 그래프 렌더링은 CPU 작업이라 별도 스레드에서 실행
    result["charts"] = await run_in_threadpool(
        render_charts, rows, result["next_sleep_estimate_hours"]
    )
    return result
