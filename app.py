import streamlit as st
import yfinance as yf
import pandas as pd
import plotly.graph_objects as go

st.set_page_config(page_title="ステージ×ダーバス", layout="wide")

# ---------- データ取得 ----------
@st.cache_data(ttl=3600)
def load_daily(ticker: str, years: int = 3) -> pd.DataFrame:
    df = yf.download(ticker, period=f"{years}y", interval="1d",
                     auto_adjust=True, progress=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    return df.dropna()

def to_weekly(df: pd.DataFrame) -> pd.DataFrame:
    w = df.resample("W-FRI").agg(
        {"Open": "first", "High": "max", "Low": "min",
         "Close": "last", "Volume": "sum"})
    return w.dropna()

# ---------- ステージ判定（ワインスタイン） ----------
def judge_stage(weekly: pd.DataFrame) -> dict:
    w = weekly.copy()
    w["MA30"] = w["Close"].rolling(30).mean()
    w["slope"] = w["MA30"].diff(4)  # 4週間での傾き
    last = w.iloc[-1]
    if pd.isna(last["MA30"]):
        return {"stage": 0, "label": "データ不足", "weekly": w}
    above = last["Close"] > last["MA30"]
    flat_band = last["MA30"] * 0.005  # 傾きが±0.5%以内なら横ばい
    rising = last["slope"] > flat_band
    falling = last["slope"] < -flat_band
    if above and rising:
        stage, label = 2, "ステージ2（上昇）"
    elif above and not rising and not falling:
        # 横ばいの上: 底固め完了間近か天井圏か、直前の動きで分ける
        prev = w["MA30"].iloc[-13]
        if last["MA30"] >= prev:
            stage, label = 3, "ステージ3（天井圏）"
        else:
            stage, label = 1, "ステージ1（底固め）"
    elif not above and falling:
        stage, label = 4, "ステージ4（下降）"
    elif not above and not falling:
        stage, label = 1, "ステージ1（底固め）"
    else:
        stage, label = 3, "ステージ3（天井圏）"
    return {"stage": stage, "label": label, "weekly": w}

# ---------- ダーバス・ボックス検出 ----------
def find_darvas_box(daily: pd.DataFrame, lookback: int = 250,
                    confirm_days: int = 3):
    """直近の確定済みボックスを返す。なければ None。"""
    d = daily.tail(lookback).reset_index()
    n = len(d)
    for i in range(n - confirm_days - 1, 0, -1):
        top = d.loc[i, "High"]
        # i日目の高値が、それ以前の期間の最高値（新高値）
        if top < d.loc[:i, "High"].max():
            continue
        # その後 confirm_days 日間、高値が更新されない
        after = d.loc[i + 1:i + confirm_days]
        if len(after) < confirm_days or (after["High"] >= top).any():
            continue
        # 箱の下限: 上限確定後の安値（確定日以降の最安値）
        bottom = d.loc[i + 1:i + confirm_days, "Low"].min()
        # 下限も confirm_days 日間動かなければ確定
        j = i + confirm_days
        later = d.loc[j + 1:j + confirm_days]
        if len(later) < confirm_days:
            continue
        if (later["Low"] < bottom).any():
            continue
        return {"top": float(top), "bottom": float(bottom),
                "start": d.loc[i, "Date"], "end": d.loc[n - 1, "Date"]}
    return None

# ---------- ブレイク判定 ----------
def check_breakout(daily: pd.DataFrame, box: dict, vol_mult: float = 1.5):
    last = daily.iloc[-1]
    avg_vol = daily["Volume"].tail(50).mean()
    broke_up = last["Close"] > box["top"]
    vol_ok = last["Volume"] >= avg_vol * vol_mult
    broke_down = last["Close"] < box["bottom"]
    return {"broke_up": broke_up, "vol_ok": vol_ok,
            "broke_down": broke_down,
            "vol_ratio": float(last["Volume"] / avg_vol) if avg_vol else 0}

# ---------- 地合いチェック ----------
@st.cache_data(ttl=3600)
def market_check(index_ticker: str) -> bool:
    d = load_daily(index_ticker, years=2)
    w = to_weekly(d)
    ma = w["Close"].rolling(30).mean()
    return bool(w["Close"].iloc[-1] > ma.iloc[-1])

# ---------- 画面 ----------
st.title("ステージ理論 × ダーバス")

market = st.radio("市場", ["日本株", "米国株"], horizontal=True)
raw = st.text_input(
    "ティッカー",
    value="7203" if market == "日本株" else "NVDA",
    help="日本株は4桁コード（例: 7203）。自動で .T を付けます。")
ticker = raw.strip().upper()
if market == "日本株" and not ticker.endswith(".T"):
    ticker += ".T"

index_ticker = "^N225" if market == "日本株" else "^GSPC"
vol_mult = st.slider("ブレイク時の出来高倍率", 1.0, 3.0, 1.5, 0.1)

if st.button("分析する", type="primary"):
    daily = load_daily(ticker)
    if daily.empty:
        st.error("データが取得できませんでした。ティッカーを確認してください。")
        st.stop()
    weekly = to_weekly(daily)
    stage = judge_stage(weekly)
    mkt_ok = market_check(index_ticker)
    box = find_darvas_box(daily)

    c1, c2 = st.columns(2)
    c1.metric("地合い（指数が30週線の上）", "強い" if mkt_ok else "弱い")
    c2.metric("ステージ", stage["label"])

    verdict = "見送り"
    if not mkt_ok:
        reason = "地合いが弱いので見送り"
    elif stage["stage"] != 2:
        reason = "ステージ2ではないので見送り"
    elif box is None:
        reason = "確定したボックスがまだないので待機"
    else:
        r = check_breakout(daily, box, vol_mult)
        if r["broke_up"] and r["vol_ok"]:
            verdict, reason = "買いシグナル", "終値で上限を出来高を伴って突破"
        elif r["broke_up"]:
            reason = "上限は抜けたが出来高が足りない（ダマシ注意）"
        elif r["broke_down"]:
            reason = "下限割れ。ボックス崩壊"
        else:
            verdict, reason = "待機", "ボックス内。上限突破を待つ"
    st.subheader(f"判定: {verdict}")
    st.write(reason)
    if box:
        st.write(f"ボックス上限 {box['top']:.2f} / 下限 {box['bottom']:.2f}")

    # チャート（週足＋30週線）
    w = stage["weekly"]
    fig = go.Figure()
    fig.add_trace(go.Candlestick(x=w.index, open=w["Open"], high=w["High"],
                                 low=w["Low"], close=w["Close"], name="週足"))
    fig.add_trace(go.Scatter(x=w.index, y=w["MA30"], name="30週線"))
    fig.update_layout(height=450, xaxis_rangeslider_visible=False,
                      margin=dict(l=10, r=10, t=10, b=10))
    st.plotly_chart(fig, use_container_width=True)
