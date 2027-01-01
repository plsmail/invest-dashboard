"""OpenDART XBRL 주석에서 사업부별·지역별 실적을 추출한다."""
import io
import re
import zipfile

import pandas as pd
import requests
from lxml import etree

API = "https://opendart.fss.or.kr/api"
NS = {"xbrli": "http://www.xbrl.org/2003/instance", "xbrldi": "http://xbrl.org/2006/xbrldi",
      "link": "http://www.xbrl.org/2003/linkbase", "xlink": "http://www.w3.org/1999/xlink"}
SEG_AXIS = "ifrs-full:SegmentsAxis"
GEO_AXIS = "ifrs-full:GeographicalAreasAxis"
PROD_AXIS = "ifrs-full:ProductsAndServicesAxis"
KIND = {SEG_AXIS: "사업부", PROD_AXIS: "제품·서비스", GEO_AXIS: "지역"}
CONS_AXIS = "ifrs-full:ConsolidatedAndSeparateFinancialStatementsAxis"
SEG_ITEMS_AXIS = "ifrs-full:SegmentConsolidationItemsAxis"
# 본 항목 외에 허용하는 축(값이 이 멤버일 때만)
NEUTRAL = {CONS_AXIS: "ifrs-full:ConsolidatedMember", SEG_ITEMS_AXIS: "ifrs-full:OperatingSegmentsMember"}
REVENUE = ("Revenue", "RevenueFromContractsWithCustomers", "RevenueFromSaleOfGoods", "SalesRevenue")
OP_INCOME = ("OperatingIncomeLoss", "ProfitLossFromOperatingActivities")


def corp_codes(key: str) -> dict[str, str]:
    """종목코드 → DART 고유번호."""
    r = requests.get(f"{API}/corpCode.xml", params={"crtfc_key": key}, timeout=60)
    root = etree.fromstring(zipfile.ZipFile(io.BytesIO(r.content)).read("CORPCODE.xml"))
    return {e.findtext("stock_code").strip(): e.findtext("corp_code")
            for e in root.iter("list") if (e.findtext("stock_code") or "").strip()}


def annual_reports(key: str, corp: str, n: int = 3) -> list[dict]:
    """최근 사업보고서 n개 (정정 보고서는 최신 것만)."""
    r = requests.get(f"{API}/list.json", params={
        "crtfc_key": key, "corp_code": corp, "bgn_de": "20180101", "pblntf_detail_ty": "A001",
        "page_count": 40}, timeout=20).json()
    seen, out = set(), []
    for item in r.get("list", []):
        period = re.search(r"\((\d{4})\.\d{2}\)", item["report_nm"])
        if period and period.group(1) not in seen:
            seen.add(period.group(1))
            out.append({"rcept_no": item["rcept_no"], "year": period.group(1)})
    return out[:n]


def _labels(zf: zipfile.ZipFile) -> dict[str, str]:
    name = next((n for n in zf.namelist() if n.endswith("_lab-ko.xml")), None)
    if not name:
        return {}
    root = etree.fromstring(zf.read(name))
    href = "{%s}href" % NS["xlink"]
    lbl = "{%s}label" % NS["xlink"]
    loc = {l.get(lbl): l.get(href).split("#")[-1] for l in root.iter("{%s}loc" % NS["link"])}
    text = {}
    for l in root.iter("{%s}label" % NS["link"]):
        if l.get("{%s}role" % NS["xlink"], "").endswith("/label"):
            text[l.get(lbl)] = (l.text or "").strip()
    out = {}
    for arc in root.iter("{%s}labelArc" % NS["link"]):
        src, dst = arc.get("{%s}from" % NS["xlink"]), arc.get("{%s}to" % NS["xlink"])
        if src in loc and dst in text:
            out.setdefault(loc[src], text[dst])
    return out


STD_LABELS = {"CountryOfDomicileMember": "국내", "ForeignCountriesMember": "해외", "USMember": "미국",
              "CNMember": "중국", "JPMember": "일본", "EuropeMember": "유럽", "AsiaMember": "아시아"}


def _member_label(member: str, labels: dict[str, str]) -> str:
    prefix, local = member.split(":")
    text = labels.get(f"{prefix}_{local}") or labels.get(local) or STD_LABELS.get(local)
    if not text:
        text = re.sub(r"MemberOf.*$|Member$", "", local)
    return re.sub(r"\s*\[.*?\]\s*", "", text).strip()


def parse_xbrl(content: bytes) -> pd.DataFrame:
    """XBRL zip → [구분(사업부/지역), 항목(매출액/영업이익), 이름, 연도, 값(억원)]"""
    zf = zipfile.ZipFile(io.BytesIO(content))
    inst = next(n for n in zf.namelist() if n.endswith(".xbrl"))
    root = etree.fromstring(zf.read(inst))
    labels = _labels(zf)

    contexts = {}
    for c in root.findall("xbrli:context", NS):
        period = c.find("xbrli:period", NS)
        start = period.findtext("xbrli:startDate", namespaces=NS)
        end = period.findtext("xbrli:endDate", namespaces=NS)
        if not start or not end:
            continue
        dims = {m.get("dimension"): m.text.strip() for m in c.iter("{%s}explicitMember" % NS["xbrldi"])}
        kind = next((a for a in KIND if a in dims), None)
        others = {k: v for k, v in dims.items() if k != kind}
        if not kind or any(NEUTRAL.get(k) != v for k, v in others.items()):
            continue
        # 연간(약 1년) 기간만
        if (pd.Timestamp(end) - pd.Timestamp(start)).days < 350:
            continue
        contexts[c.get("id")] = (kind, dims[kind], end[:4], dims.get(CONS_AXIS))

    rows = []
    for el in root:
        ctx = contexts.get(el.get("contextRef"))
        if ctx is None or el.text is None:
            continue
        local = etree.QName(el).localname
        item = "매출액" if local in REVENUE else "영업이익" if local in OP_INCOME else None
        if not item:
            continue
        try:
            value = float(el.text) / 1e8
        except ValueError:
            continue
        kind, member, year, cons = ctx
        rows.append({"구분": KIND[kind], "항목": item, "concept": local, "member": member.split(":")[1],
                     "이름": _member_label(member, labels), "연도": year, "값": value,
                     "연결": cons is not None})
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    # 연결 주석이 있으면 연결만 사용 (별도 주석과 섞이지 않도록)
    if df["연결"].any():
        df = df[df["연결"]]
    # 같은 항목에 여러 concept가 있으면 우선순위가 높은 것 하나만
    order = {c: i for i, c in enumerate(REVENUE + OP_INCOME)}
    df = df.sort_values("concept", key=lambda s: s.map(order))
    df = df.drop_duplicates(["구분", "항목", "이름", "연도"])
    return _clean(df).drop(columns=["concept", "연결", "member"])


TOTAL_MEMBERS = {"ReportableSegmentsMember", "OperatingSegmentsMember", "SegmentsMember",
                 "ProductsAndServicesMember", "GeographicalAreasMember"}
DOMESTIC = {"본사 소재지 국가", "본사소재지국가", "한국", "대한민국", "국내"}


def _clean(df: pd.DataFrame) -> pd.DataFrame:
    """합계·조정 항목 제거, 국내 명칭 통일."""
    df = df[~df["member"].isin(TOTAL_MEMBERS)]
    df = df[~df["이름"].str.contains("조정|제거|합계|내부거래|연결실체|총계")]
    df = df.assign(이름=df["이름"].where(~df["이름"].isin(DOMESTIC), "국내"))
    # 해외(ForeignCountries)는 다른 해외 지역이 있으면 중복 합계이므로 제외
    geo = df["구분"] == "지역"
    if (geo & ~df["member"].isin(["ForeignCountriesMember", "CountryOfDomicileMember"])).any():
        df = df[~(geo & (df["member"] == "ForeignCountriesMember"))]
    return df


def segments(key: str, corp: str, n_reports: int = 3) -> pd.DataFrame:
    """최근 사업보고서 n개의 사업부·지역 실적 (최신 보고서 값 우선)."""
    frames = []
    for rep in annual_reports(key, corp, n_reports):
        r = requests.get(f"{API}/fnlttXbrl.xml", params={
            "crtfc_key": key, "rcept_no": rep["rcept_no"], "reprt_code": "11011"}, timeout=60)
        if not r.content.startswith(b"PK"):
            continue
        df = parse_xbrl(r.content)
        if not df.empty:
            df["보고서"] = rep["year"]
            frames.append(df)
    if not frames:
        return pd.DataFrame()
    df = pd.concat(frames).sort_values("보고서", ascending=False)
    return df.drop_duplicates(["구분", "항목", "이름", "연도"]).drop(columns="보고서")
