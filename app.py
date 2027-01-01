"""KOSPI 200 · KOSDAQ 150 투자 대시보드 (데이터: KRX via pykrx)"""
import datetime as dt
import warnings

import pandas as pd
import requests
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots
from pykrx import stock

import dart_segments

warnings.filterwarnings("ignore")
st.set_page_config(page_title="K200·KQ150 대시보드", page_icon="📈", layout="wide")

# ── 색상 (한국식: 상승=빨강, 하락=파랑) ─────────────────────────────
DARK = getattr(getattr(st.context, "theme", None), "type", "light") == "dark"
UP, DOWN = ("#e66767", "#3987e5") if DARK else ("#d13b3a", "#2a78d6")
MID = "#383835" if DARK else "#f0efec"
INVESTOR_COLORS = {  # 고정 순서 — 필터와 무관하게 같은 색
    "외국인": "#3987e5" if DARK else "#2a78d6",
    "기관": "#d95926" if DARK else "#eb6834",
    "개인": "#199e70" if DARK else "#1baf7a",
}
INDEX_CODE = {"KOSPI 200": "1028", "KOSDAQ 150": "2203"}
PERIODS = {"1일": 1, "1주": 5, "1개월": 21, "3개월": 63, "6개월": 126, "YTD": None, "1년": 250}
EOK = 1e8


def fmt(d: str) -> str:
    return d.replace("-", "")


# ── 데이터 ─────────────────────────────────────────────────────────
@st.cache_data(ttl=600, show_spinner=False)
def trading_days() -> list[str]:
    """최근 약 400일간 영업일 목록 (KOSPI 200 지수 일자 기준)."""
    end = dt.date.today()
    start = end - dt.timedelta(days=420)
    idx = stock.get_index_ohlcv(start.strftime("%Y%m%d"), end.strftime("%Y%m%d"), "1028")
    return [d.strftime("%Y%m%d") for d in idx.index]


@st.cache_data(ttl=86400, show_spinner=False)
def universe() -> pd.DataFrame:
    rows = []
    for name, code in INDEX_CODE.items():
        for t in stock.get_index_portfolio_deposit_file(code):
            rows.append({"티커": t, "지수": name, "종목명": stock.get_market_ticker_name(t)})
    return pd.DataFrame(rows).set_index("티커")


@st.cache_data(ttl=600, show_spinner=False)
def snapshot(date: str) -> pd.DataFrame:
    return stock.get_market_ohlcv(date, market="ALL")


@st.cache_data(ttl=600, show_spinner=False)
def foreign_rate(date: str) -> pd.Series:
    df = pd.concat([stock.get_exhaustion_rates_of_foreign_investment(date, m) for m in ("KOSPI", "KOSDAQ")])
    return (df["보유수량"] / df["상장주식수"] * 100).rename("외국인지분율")


@st.cache_data(ttl=600, show_spinner=False)
def net_purchases(start: str, end: str) -> pd.DataFrame:
    out = {}
    for label, inv in (("외국인", "외국인"), ("기관", "기관합계"), ("개인", "개인")):
        df = pd.concat([stock.get_market_net_purchases_of_equities(start, end, m, inv) for m in ("KOSPI", "KOSDAQ")])
        out[label] = df["순매수거래대금"] / EOK
    return pd.DataFrame(out)


@st.cache_data(ttl=600, show_spinner="시세 계산 중…")
def build_table(netbuy_days: int) -> tuple[pd.DataFrame, str]:
    days = trading_days()
    latest = days[-1]
    uni = universe()
    cur = snapshot(latest)
    df = uni.join(cur[["종가", "등락률", "시가총액", "거래대금"]], how="left")
    df["시가총액"] = df["시가총액"] / EOK
    df["거래대금"] = df["거래대금"] / EOK

    year_start = max([d for d in days if d[:4] < latest[:4]] or [days[0]])
    for label, n in PERIODS.items():
        if n == 1:
            df[label] = df["등락률"]
            continue
        base = year_start if n is None else days[max(0, len(days) - 1 - n)]
        df[label] = (df["종가"] / snapshot(base)["종가"].reindex(df.index) - 1) * 100

    fr_now = foreign_rate(latest)
    fr_prev = foreign_rate(days[-22])
    df["외국인지분율"] = fr_now.reindex(df.index)
    df["지분율변화(1M)"] = df["외국인지분율"] - fr_prev.reindex(df.index)

    nb = net_purchases(days[-netbuy_days], latest).reindex(df.index).fillna(0)
    for c in nb:
        df[f"{c} 순매수"] = nb[c]
    return df.drop(columns="등락률"), latest


@st.cache_data(ttl=600, show_spinner=False)
def index_ohlcv(code: str, start: str, end: str) -> pd.DataFrame:
    return stock.get_index_ohlcv(start, end, code)


@st.cache_data(ttl=600, show_spinner=False)
def stock_ohlcv(t: str, start: str, end: str) -> pd.DataFrame:
    return stock.get_market_ohlcv(start, end, t)


@st.cache_data(ttl=600, show_spinner=False)
def stock_cap(t: str, start: str, end: str) -> pd.DataFrame:
    return stock.get_market_cap(start, end, t)


@st.cache_data(ttl=600, show_spinner=False)
def stock_investor(t: str, start: str, end: str) -> pd.DataFrame:
    df = stock.get_market_trading_value_by_date(start, end, t)
    return (df.rename(columns={"외국인합계": "외국인", "기관합계": "기관"})[["외국인", "기관", "개인"]] / EOK)


@st.cache_data(ttl=600, show_spinner=False)
def stock_foreign(t: str, start: str, end: str) -> pd.Series:
    df = stock.get_exhaustion_rates_of_foreign_investment(start, end, t)
    return df["보유수량"] / df["상장주식수"] * 100


NAVER_HEADERS = {"User-Agent": "Mozilla/5.0"}


@st.cache_data(ttl=21600, show_spinner=False)
def naver_finance(t: str, kind: str) -> tuple[pd.DataFrame, list[str]]:
    """네이버 증권 요약 실적. kind = annual | quarter. 금액 단위 억원. (표, 컨센서스 기간 목록)"""
    url = f"https://m.stock.naver.com/api/stock/{t}/finance/{kind}"
    info = requests.get(url, headers=NAVER_HEADERS, timeout=10).json()["financeInfo"]
    periods = [(p["key"], p["title"].rstrip(".") + ("(E)" if p["isConsensus"] == "Y" else "")) for p in info["trTitleList"]]
    rows = {}
    for row in info["rowList"]:
        vals = [row["columns"].get(k, {}).get("value") for k, _ in periods]
        rows[row["title"]] = pd.to_numeric(pd.Series(vals).str.replace(",", ""), errors="coerce").values
    df = pd.DataFrame(rows, index=[title for _, title in periods]).T
    return df, [title for _, title in periods if title.endswith("(E)")]


# ── 공통 UI ────────────────────────────────────────────────────────
def style_fig(fig: go.Figure, height: int = 380) -> go.Figure:
    fig.update_layout(height=height, margin=dict(l=8, r=8, t=56, b=8), hovermode="x unified",
                      title=dict(x=0, y=0.98, yanchor="top", font=dict(size=15)),
                      legend=dict(orientation="h", y=1.0, yanchor="bottom", x=1, xanchor="right"))
    fig.update_xaxes(showgrid=False)
    fig.update_yaxes(gridcolor="rgba(128,128,128,0.15)", zeroline=True, zerolinecolor="rgba(128,128,128,0.4)")
    return fig


def kcolor(v: float) -> str:
    """한국식 등락 색: 상승 빨강, 하락 파랑."""
    return "red" if v > 0 else "blue" if v < 0 else "gray"


def range_start(latest: str, label: str) -> str:
    n = {"3개월": 92, "6개월": 183, "1년": 365, "3년": 1095}[label]
    return (dt.datetime.strptime(latest, "%Y%m%d") - dt.timedelta(days=n)).strftime("%Y%m%d")


PCT = st.column_config.NumberColumn(format="%.2f%%")
EOK_COL = st.column_config.NumberColumn(format="%,.0f")
TABLE_CFG = {
    "종가": st.column_config.NumberColumn(format="%,d"),
    "시가총액": st.column_config.NumberColumn("시가총액(억)", format="%,.0f"),
    "거래대금": st.column_config.NumberColumn("거래대금(억)", format="%,.0f"),
    **{p: PCT for p in PERIODS},
    "외국인지분율": PCT,
    "지분율변화(1M)": st.column_config.NumberColumn(format="%+.2f%%p"),
    "외국인 순매수": st.column_config.NumberColumn("외국인 순매수(억)", format="%+,.0f"),
    "기관 순매수": st.column_config.NumberColumn("기관 순매수(억)", format="%+,.0f"),
    "개인 순매수": st.column_config.NumberColumn("개인 순매수(억)", format="%+,.0f"),
}

# ── 사이드바 ───────────────────────────────────────────────────────
st.sidebar.title("📈 K200 · KQ150")
page = st.sidebar.radio("화면", ["시장 개요", "종목 스크리너", "종목 상세", "수익률 비교"])
scope = st.sidebar.segmented_control("지수", ["전체", "KOSPI 200", "KOSDAQ 150"], default="전체")
netbuy_days = st.sidebar.select_slider("순매수 집계 기간(영업일)", [5, 10, 20, 60, 120], value=20)
if st.sidebar.button("🔄 지금 새로고침"):
    st.cache_data.clear()

table, latest = build_table(netbuy_days)
view = table if scope in (None, "전체") else table[table["지수"] == scope]
latest_fmt = f"{latest[:4]}-{latest[4:6]}-{latest[6:]}"
st.sidebar.caption(f"기준일 **{latest_fmt}** · 데이터 KRX · 10분 캐시")


# ── 1. 시장 개요 ───────────────────────────────────────────────────
def page_overview():
    st.header(f"시장 개요 · {latest_fmt}")
    days = trading_days()
    cols = st.columns(4)
    for i, (name, code) in enumerate(INDEX_CODE.items()):
        idx = index_ohlcv(code, days[-260], latest)
        last, prev = idx["종가"].iloc[-1], idx["종가"].iloc[-2]
        chg = (last / prev - 1) * 100
        cols[i * 2].metric(name, f"{last:,.2f}", f"{chg:+.2f}%", delta_color=kcolor(chg))
        sub = table[table["지수"] == name]
        cols[i * 2 + 1].metric(f"외국인 순매수 {netbuy_days}일", f"{sub['외국인 순매수'].sum() / 1e4:+,.2f}조",
                               help=f"{name} 구성 종목 합계")

    st.subheader("시가총액 히트맵")
    period = st.segmented_control("수익률 기간", list(PERIODS), default="1일", key="hm_period") or "1일"
    rng = {"1일": 5, "1주": 10, "1개월": 15}.get(period, 30)
    hm = view.dropna(subset=["시가총액", period]).reset_index()
    roots = hm.groupby("지수", as_index=False)["시가총액"].sum()
    ids = list(roots["지수"]) + list(hm["티커"])
    fig = go.Figure(go.Treemap(
        ids=ids, labels=list(roots["지수"]) + list(hm["종목명"]),
        parents=[""] * len(roots) + list(hm["지수"]),
        values=list(roots["시가총액"]) + list(hm["시가총액"]),
        marker=dict(colors=[0] * len(roots) + list(hm[period]), colorscale=[[0, DOWN], [0.5, MID], [1, UP]],
                    cmin=-rng, cmid=0, cmax=rng, line=dict(width=1),
                    colorbar=dict(title="%", thickness=10)),
        customdata=[[None, v] for v in roots["시가총액"]] + hm[[period, "시가총액"]].values.tolist(),
        texttemplate="%{label}<br>%{customdata[0]:+.2f}%",
        hovertemplate="<b>%{label}</b><br>수익률 %{customdata[0]:+.2f}%<br>시총 %{customdata[1]:,.0f}억<extra></extra>",
        branchvalues="total", tiling=dict(pad=2), pathbar=dict(visible=False),
    ))
    fig.update_layout(height=620, margin=dict(l=0, r=0, t=10, b=0))
    st.plotly_chart(fig, width="stretch")
    st.caption("면적 = 시가총액, 색 = 수익률 (빨강 상승 / 파랑 하락). 지수 블록을 클릭하면 확대됩니다.")

    a, b = st.columns(2)
    cfg = ["종목명", "지수", period, "시가총액"]
    a.markdown(f"**{period} 상승 상위 10**")
    a.dataframe(view.nlargest(10, period)[cfg], hide_index=True, column_config=TABLE_CFG, width="stretch")
    b.markdown(f"**{period} 하락 상위 10**")
    b.dataframe(view.nsmallest(10, period)[cfg], hide_index=True, column_config=TABLE_CFG, width="stretch")

    st.subheader(f"투자자별 순매수 상위 · 최근 {netbuy_days}영업일")
    c = st.columns(3)
    for col, who in zip(c, ["외국인", "기관", "개인"]):
        key = f"{who} 순매수"
        top = pd.concat([view.nlargest(10, key), view.nsmallest(10, key).iloc[::-1]])
        f = go.Figure(go.Bar(x=top[key], y=top["종목명"], orientation="h",
                             marker_color=[UP if v > 0 else DOWN for v in top[key]],
                             hovertemplate="%{y}: %{x:+,.0f}억<extra></extra>"))
        f.update_yaxes(autorange="reversed")
        f.update_layout(title=f"{who} (억원)", hovermode="closest", xaxis_tickformat=",.0f")
        col.plotly_chart(style_fig(f, 560), width="stretch")

    st.subheader("외국인 지분율 변화 상위 · 1개월")
    a, b = st.columns(2)
    cfg = ["종목명", "외국인지분율", "지분율변화(1M)", "1개월"]
    a.markdown("**지분율 증가**")
    a.dataframe(view.nlargest(10, "지분율변화(1M)")[cfg], hide_index=True, column_config=TABLE_CFG)
    b.markdown("**지분율 감소**")
    b.dataframe(view.nsmallest(10, "지분율변화(1M)")[cfg], hide_index=True, column_config=TABLE_CFG)


# ── 2. 스크리너 ────────────────────────────────────────────────────
def page_screener():
    st.header(f"종목 스크리너 · {len(view)}종목")
    q = st.text_input("종목명/티커 검색", placeholder="예: 삼성, 005930")
    df = view.reset_index()
    if q:
        df = df[df["종목명"].str.contains(q, case=False) | df["티커"].str.contains(q)]
    df = df.sort_values("시가총액", ascending=False)
    ev = st.dataframe(df, hide_index=True, width="stretch", height=700,
                      column_config=TABLE_CFG, on_select="rerun", selection_mode="single-row")
    st.caption("행을 선택하면 ‘종목 상세’에서 해당 종목이 열립니다. 수익률은 종가 기준(배당 미반영). "
               f"순매수는 최근 {netbuy_days}영업일 합계.")
    if ev.selection.rows:
        st.session_state["pick"] = df.iloc[ev.selection.rows[0]]["티커"]
        st.success(f"선택: {df.iloc[ev.selection.rows[0]]['종목명']} → 사이드바에서 ‘종목 상세’로 이동하세요.")


# ── 3-1. 실적 (네이버) ─────────────────────────────────────────────
def earnings_bars(df: pd.DataFrame, est: list[str], item: str, title: str) -> go.Figure:
    s = df.loc[item] if item in df.index else pd.Series(dtype=float)
    color = INVESTOR_COLORS["외국인"]
    fig = go.Figure(go.Bar(
        x=s.index, y=s.values, marker_color=color,
        marker_opacity=[0.45 if p in est else 1 for p in s.index],
        marker_pattern_shape=["/" if p in est else "" for p in s.index],
        text=[f"{v:,.0f}" if pd.notna(v) else "" for v in s.values], textposition="outside",
        hovertemplate="%{x}: %{y:,.0f}억<extra></extra>"))
    fig.update_layout(title=title, showlegend=False, hovermode="closest", yaxis_tickformat=",.0f")
    fig.update_xaxes(type="category")
    return style_fig(fig, 320)


def section_naver(t: str):
    kind = st.segmented_control("주기", ["연간", "분기"], default="연간", key="earn_kind") or "연간"
    try:
        df, est = naver_finance(t, "annual" if kind == "연간" else "quarter")
    except Exception as e:  # 네이버 응답 형식 변경·차단 대비
        st.error(f"네이버 증권에서 실적을 불러오지 못했습니다: {e}")
        return
    a, b, c = st.columns(3)
    a.plotly_chart(earnings_bars(df, est, "매출액", "매출액 (억원)"), width="stretch")
    b.plotly_chart(earnings_bars(df, est, "영업이익", "영업이익 (억원)"), width="stretch")
    ni = df.loc["지배주주순이익"].combine_first(df.loc["당기순이익"]) if "지배주주순이익" in df.index else df.loc["당기순이익"]
    c.plotly_chart(earnings_bars(pd.concat([df, ni.rename("순이익").to_frame().T]), est, "순이익",
                                 "지배주주순이익 (억원)"), width="stretch")
    two_dec = {"영업이익률", "순이익률", "ROE", "부채비율", "당좌비율", "유보율", "PER", "PBR"}
    shown = df.apply(lambda row: row.map(
        lambda v: "" if pd.isna(v) else f"{v:,.2f}" if row.name in two_dec else f"{v:,.0f}"), axis=1)
    st.dataframe(shown, width="stretch", height=600)
    st.caption("출처: 네이버 증권(FnGuide). 금액 억원, 비율 %, EPS·BPS·주당배당금 원. "
               "(E)는 증권사 컨센서스 추정치이며 빗금 막대로 표시됩니다(추정 순이익은 당기순이익). IFRS 연결 기준.")


# ── 3-2. 사업부·지역 (DART) ────────────────────────────────────────
CATEGORICAL = (["#3987e5", "#d95926", "#199e70", "#c98500", "#d55181", "#008300", "#9085e9", "#e66767"] if DARK
               else ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#4a3aa7", "#e34948"])


def dart_key() -> str | None:
    try:
        return st.secrets["DART_API_KEY"]
    except Exception:
        return None


@st.cache_data(ttl=7 * 86400, show_spinner=False)
def dart_corp_codes(key: str) -> dict[str, str]:
    return dart_segments.corp_codes(key)


@st.cache_data(ttl=86400, show_spinner=False)
def dart_segment_data(key: str, corp: str) -> pd.DataFrame:
    return dart_segments.segments(key, corp)


def segment_order(d: pd.DataFrame) -> list[str]:
    """최신 연도 매출 규모순. 색은 이 순서로 고정해 매출·영업이익 차트에서 같은 부문이 같은 색을 갖는다."""
    base = d[d["항목"] == "매출액"] if (d["항목"] == "매출액").any() else d
    latest = base.groupby("이름")["연도"].max().max()
    size = base[base["연도"] == latest].groupby("이름")["값"].sum().abs()
    rest = [n for n in d["이름"].unique() if n not in size.index]
    return list(size.sort_values(ascending=False).index) + rest


def segment_chart(d: pd.DataFrame, item: str, title: str, order: list[str]) -> go.Figure:
    """연도별 막대. 매출액은 누적, 영업이익은 묶음(음수 가능). 8개 초과 부문은 기타로 합침."""
    pv = d[d["항목"] == item].pivot_table(index="이름", columns="연도", values="값", aggfunc="sum")
    names = [n for n in order if n in pv.index]
    keep, fold = names[:7] if len(names) > 8 else names, names[7:] if len(names) > 8 else []
    fig = go.Figure()
    for name in keep:
        row = pv.loc[name]
        fig.add_trace(go.Bar(x=row.index, y=row.values, name=name, marker_color=CATEGORICAL[order.index(name)] if order.index(name) < 8 else "#8a8985",
                             marker_line=dict(width=1, color="rgba(255,255,255,0.8)"),
                             hovertemplate=f"{name} %{{x}}: %{{y:,.0f}}억<extra></extra>"))
    if fold:
        row = pv.loc[fold].sum()
        fig.add_trace(go.Bar(x=row.index, y=row.values, name="기타(합산)", marker_color="#8a8985",
                             hovertemplate="기타(합산) %{x}: %{y:,.0f}억<extra></extra>"))
    fig.update_layout(title=title, barmode="stack" if item == "매출액" else "group", hovermode="closest",
                      yaxis_tickformat=",.0f", bargap=0.35, legend_traceorder="normal")
    fig.update_xaxes(type="category")
    return style_fig(fig, 400)


def segment_table(d: pd.DataFrame, item: str, order: list[str]) -> pd.DataFrame:
    pv = d[d["항목"] == item].pivot_table(index="이름", columns="연도", values="값", aggfunc="sum")
    pv = pv.loc[[n for n in order if n in pv.index]]
    latest = pv.columns[-1]
    out = pv.copy()
    if len(pv.columns) > 1:
        out["YoY(%)"] = (pv[latest] / pv[pv.columns[-2]] - 1) * 100
    if item == "매출액":
        out[f"{latest} 비중(%)"] = pv[latest] / pv[latest].sum() * 100
    else:
        rev_pv = d[d["항목"] == "매출액"].pivot_table(index="이름", columns="연도", values="값", aggfunc="sum")
        if latest in rev_pv.columns:
            out[f"{latest} 이익률(%)"] = pv[latest] / rev_pv[latest].reindex(pv.index) * 100
    return out


def section_dart(t: str):
    key = dart_key()
    if not key:
        st.warning("DART API 키가 설정되지 않았습니다. Streamlit 앱 설정 → Secrets에 DART_API_KEY를 추가하세요.")
        return
    with st.spinner("DART 사업보고서(XBRL)에서 부문 정보를 읽는 중…"):
        try:
            corp = dart_corp_codes(key).get(t)
            df = dart_segment_data(key, corp) if corp else pd.DataFrame()
        except Exception as e:
            st.error(f"DART 조회 실패: {e}")
            return
    if df.empty:
        st.info("이 종목은 사업보고서 XBRL 주석에 사업부·지역 정보가 태깅되어 있지 않습니다. "
                "DART 원문 ‘II. 사업의 내용’을 참고하세요.")
        reports = dart_segments.annual_reports(key, corp, 1) if corp else []
        if reports:
            st.link_button(f"DART {reports[0]['year']} 사업보고서 열기",
                           f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={reports[0]['rcept_no']}")
        return

    kinds = [k for k in ("사업부", "제품·서비스", "지역") if k in set(df["구분"])]
    kind = st.segmented_control("구분", kinds, default=kinds[0], key="seg_kind") or kinds[0]
    d = df[df["구분"] == kind]
    has_op = (d["항목"] == "영업이익").any()
    cols = st.columns(2) if has_op else [st.container()]
    order = segment_order(d)
    cols[0].plotly_chart(segment_chart(d, "매출액", f"{kind}별 매출액 (억원)", order), width="stretch")
    if has_op:
        cols[1].plotly_chart(segment_chart(d, "영업이익", f"{kind}별 영업이익 (억원)", order), width="stretch")

    for item in ("매출액", "영업이익") if has_op else ("매출액",):
        tbl = segment_table(d, item, order)
        st.markdown(f"**{kind}별 {item} (억원)**")
        st.dataframe(tbl, width="stretch", column_config={
            c: st.column_config.NumberColumn(format="%,.0f" if str(c).isdigit() else "%.1f") for c in tbl.columns})
    missing = [k for k in ("사업부", "지역") if k not in kinds]
    note = f" 이 종목은 {'·'.join(missing)} 정보가 태깅되어 있지 않습니다." if missing else ""
    st.caption("출처: DART 사업보고서 XBRL 주석(연결 기준, 최근 3개 보고서). 단위 억원. "
               "부문 매출은 내부거래 제거 전 금액이라 합계가 연결 매출보다 클 수 있습니다. "
               "회사가 부문 구분을 바꾼 해에는 일부 연도가 비어 있을 수 있습니다." + note)


# ── 3. 종목 상세 ───────────────────────────────────────────────────
def page_detail():
    options = table.sort_values("시가총액", ascending=False)
    labels = {t: f"{r['종목명']} ({t})" for t, r in options.iterrows()}
    keys = list(labels)
    default = keys.index(st.session_state.get("pick", keys[0])) if st.session_state.get("pick") in keys else 0
    c1, c2 = st.columns([3, 2])
    t = c1.selectbox("종목", keys, index=default, format_func=labels.get)
    rng = c2.segmented_control("기간", ["3개월", "6개월", "1년", "3년"], default="1년") or "1년"
    st.session_state["pick"] = t
    r = table.loc[t]
    start = range_start(latest, rng)

    st.header(f"{r['종목명']} · {r['지수']}")
    m = st.columns(3) + st.columns(3)
    m[0].metric("종가", f"{r['종가']:,.0f}원", f"{r['1일']:+.2f}%", delta_color=kcolor(r['1일']))
    m[1].metric("시가총액", f"{r['시가총액'] / 1e4:,.1f}조")
    m[2].metric("1개월", f"{r['1개월']:+.2f}%")
    m[3].metric("1년", f"{r['1년']:+.2f}%")
    m[4].metric("외국인지분율", f"{r['외국인지분율']:.2f}%", f"{r['지분율변화(1M)']:+.2f}%p (1M)",
                delta_color=kcolor(r['지분율변화(1M)']))
    m[5].metric(f"외국인 순매수 {netbuy_days}일", f"{r['외국인 순매수']:+,.0f}억")

    section = st.segmented_control("보기", ["주가·수급", "실적", "사업부·지역"], default="주가·수급",
                                   key="detail_view") or "주가·수급"
    if section == "실적":
        return section_naver(t)
    if section == "사업부·지역":
        return section_dart(t)

    with st.spinner("차트 불러오는 중…"):
        px = stock_ohlcv(t, start, latest)
        cap = stock_cap(t, start, latest)
        inv = stock_investor(t, start, latest)
        fr = stock_foreign(t, start, latest)

    # 주가 캔들 + 이동평균 + 거래량
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.75, 0.25], vertical_spacing=0.03)
    fig.add_trace(go.Candlestick(x=px.index, open=px["시가"], high=px["고가"], low=px["저가"], close=px["종가"],
                                 increasing_line_color=UP, decreasing_line_color=DOWN,
                                 increasing_fillcolor=UP, decreasing_fillcolor=DOWN, name="주가"), 1, 1)
    for n, color in ((20, INVESTOR_COLORS["기관"]), (60, INVESTOR_COLORS["외국인"])):
        fig.add_trace(go.Scatter(x=px.index, y=px["종가"].rolling(n).mean(), name=f"MA{n}",
                                 line=dict(width=1.5, color=color)), 1, 1)
    fig.add_trace(go.Bar(x=px.index, y=px["거래량"], name="거래량", showlegend=False,
                         marker_color=[UP if c >= o else DOWN for o, c in zip(px["시가"], px["종가"])]), 2, 1)
    fig.update_layout(xaxis_rangeslider_visible=False, title="주가 · 거래량")
    fig.update_xaxes(rangebreaks=[dict(bounds=["sat", "mon"])])
    st.plotly_chart(style_fig(fig, 520), width="stretch")

    a, b = st.columns(2)
    # 누적 순매수
    cum = inv.cumsum()
    f = go.Figure()
    for who in ["외국인", "기관", "개인"]:
        f.add_trace(go.Scatter(x=cum.index, y=cum[who], name=who, line=dict(width=2, color=INVESTOR_COLORS[who]),
                               hovertemplate="%{y:+,.0f}억"))
    f.update_layout(title=f"투자자별 누적 순매수 (억원, {rng})", yaxis_tickformat=",.0f")
    a.plotly_chart(style_fig(f), width="stretch")

    # 외국인 지분율
    f = go.Figure(go.Scatter(x=fr.index, y=fr, name="외국인지분율", line=dict(width=2, color=INVESTOR_COLORS["외국인"]),
                             hovertemplate="%{y:.2f}%"))
    f.update_layout(title="외국인 지분율 (%)", showlegend=False)
    b.plotly_chart(style_fig(f), width="stretch")

    a, b = st.columns(2)
    f = go.Figure(go.Scatter(x=cap.index, y=cap["시가총액"] / 1e12, fill="tozeroy", line=dict(width=2),
                             hovertemplate="%{y:,.1f}조"))
    f.update_layout(title="시가총액 (조원)", showlegend=False)
    b.plotly_chart(style_fig(f), width="stretch")

    # 일별 순매수 (기간 내 최근 60일)
    d = inv.tail(60)
    f = go.Figure()
    for who in ["외국인", "기관", "개인"]:
        f.add_trace(go.Bar(x=d.index, y=d[who], name=who, marker_color=INVESTOR_COLORS[who],
                           hovertemplate="%{y:+,.0f}억"))
    f.update_layout(title="일별 순매수 (억원, 최근 60영업일)", barmode="group", bargap=0.25, yaxis_tickformat=",.0f")
    a.plotly_chart(style_fig(f), width="stretch")


# ── 4. 수익률 비교 ─────────────────────────────────────────────────
def page_compare():
    st.header("수익률 추이 비교")
    options = table.sort_values("시가총액", ascending=False)
    labels = {t: f"{r['종목명']} ({t})" for t, r in options.iterrows()}
    c1, c2 = st.columns([3, 2])
    picks = c1.multiselect("종목 (최대 8개)", list(labels), default=list(labels)[:3],
                           format_func=labels.get, max_selections=8)
    rng = c2.segmented_control("기간", ["3개월", "6개월", "1년", "3년"], default="1년", key="cmp_rng") or "1년"
    start = range_start(latest, rng)
    palette = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#4a3aa7", "#e34948"]
    if DARK:
        palette = ["#3987e5", "#d95926", "#199e70", "#c98500", "#d55181", "#008300", "#9085e9", "#e66767"]

    fig = go.Figure()
    for name, code in INDEX_CODE.items():
        s = index_ohlcv(code, start, latest)["종가"]
        fig.add_trace(go.Scatter(x=s.index, y=(s / s.iloc[0] - 1) * 100, name=name,
                                 line=dict(width=1.5, dash="dot", color="gray" if name == "KOSPI 200" else "silver"),
                                 hovertemplate="%{y:+.1f}%"))
    for i, t in enumerate(picks):  # 색은 선택 순서 고정
        s = stock_ohlcv(t, start, latest)["종가"]
        fig.add_trace(go.Scatter(x=s.index, y=(s / s.iloc[0] - 1) * 100, name=labels[t].split(" (")[0],
                                 line=dict(width=2, color=palette[i]), hovertemplate="%{y:+.1f}%"))
    fig.update_layout(title=f"누적 수익률 (%, {rng}, 종가 기준)")
    st.plotly_chart(style_fig(fig, 560), width="stretch")

    if picks:
        st.dataframe(table.loc[picks, ["종목명", "지수", *PERIODS, "외국인지분율", "외국인 순매수", "기관 순매수"]],
                     hide_index=True, column_config=TABLE_CFG, width="stretch")


{"시장 개요": page_overview, "종목 스크리너": page_screener, "종목 상세": page_detail, "수익률 비교": page_compare}[page]()
